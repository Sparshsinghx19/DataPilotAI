"""LangGraph planning workflow (Milestones 3 and 3.1).

    analyze_requirement ─┬─ ambiguous or objective-only (deterministic, schema-aware questions
                         │  and M4.1 evidence-backed recommendations) → finalize (clarification)
                         └─ inspect_dataset → retrieve_policies
        ─┬─ answers fully determine the plan, no policies → deterministic_plan → validate_plan
         └─ generate_plan → validate_plan ─┬─ valid / clarification / unsupported → finalize
                                           ├─ attempts exhausted / repeated output → finalize
                                           └─ errors → prepare_correction → generate_plan

Only ``generate_plan`` uses the LLM; every other node is deterministic. M4.1: confirmed
decisions (accepted/rejected recommendations, explicit "remove column X" instructions) are
applied by code and checked by the accepted-decision coverage check in ``validate_plan``
(``app.intelligence.decisions``); a violated decision is an error the correction loop must fix.
The state is a typed,
bounded dict (requirement and prompts capped, at most ``PIPELINE_MAX_INFERENCE_ATTEMPTS`` model
calls, the prompt checked against the context window before any call, corrections carrying only
the latest output and grouped feedback) and its trace is persisted with the version.

Every model call goes through the injected provider, which callers wrap with ``MeteredLLM``
(quota + metering per call, corrections included). Retrieval opens its own short session; no
database transaction is held while the model runs.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field, replace
from typing import Any, Literal, TypedDict
from uuid import UUID

from langgraph.graph import END, StateGraph
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import AppError
from app.intelligence import decisions
from app.intelligence.decisions import Directives
from app.intelligence.models import Recommendation
from app.knowledge.retrieval import KnowledgeRetriever
from app.knowledge.types import (
    ChatMessage,
    ChatRequest,
    KnowledgeError,
    LLMProvider,
)
from app.pipelines import authorization, clarify, prompts
from app.pipelines.clarify import ClarificationQuestion, Resolution
from app.pipelines.privacy import redact_credentials
from app.pipelines.prompts import PlanDraft, PolicySource
from app.pipelines.quality import at_least_as_strict, describe
from app.pipelines.sources import PolicyNoteInput
from app.pipelines.spec import (
    QUALITY_POLICY_REF,
    ColumnSpec,
    CsvSource,
    InputSchema,
    ManagedDatasetOutput,
    Metadata,
    PipelineSpec,
    PolicyReference,
    Quality,
    QualityPolicy,
    SchemaOnlySource,
    Step,
)
from app.pipelines.validation import (
    DatasetSnapshot,
    Finding,
    MandatoryConstraint,
    constraint_regressions,
    has_errors,
    validate_spec,
)

logger = logging.getLogger(__name__)

PlanStatus = Literal["valid", "invalid", "clarification_required", "unsupported"]
STEP = TypeAdapter(Step)
# Conservative chars-per-token estimate for the pre-flight context check (JSON-heavy prompts
# tokenise denser than prose); the provider's actual prompt token count is recorded as well.
CHARS_PER_TOKEN = 3.0


@dataclass(frozen=True)
class PlannerConfig:
    max_attempts: int
    max_tokens: int
    temperature: float
    policy_top_k: int
    policy_max_chars: int
    prompt_max_columns: int
    structured_output: str
    allowed_connections: tuple[str, ...]
    think: bool | None = None
    context_tokens: int = 8192


@dataclass
class PlannerInput:
    requirement: str
    snapshot: DatasetSnapshot
    profile: dict[str, Any]
    workspace_id: UUID
    document_ids: list[UUID] | None  # None: search all indexed workspace documents
    use_policies: bool
    previous_spec: dict[str, Any] | None = None
    revision_instruction: str | None = None
    policy_notes: list[PolicyNoteInput] = field(default_factory=list)  # sanitized, P1..Pn
    # Revisions: policy-backed steps of the previous valid version (see validation).
    mandatory: list[MandatoryConstraint] = field(default_factory=list)
    # Answers to a previous clarification, resolved to deterministic steps (clarify.resolve).
    resolution: Resolution | None = None
    # M4.1: evidence-backed recommendations (None: no intelligence for this run), whether the
    # requirement is objective-only (then recommendations are asked as decisions), explicit or
    # carried-over decisions, and the trace summary of the analysis.
    recommendations: list[Recommendation] | None = None
    ask_recommendations: bool = False
    directives: Directives = field(default_factory=Directives)
    intelligence: dict[str, Any] | None = None
    # Pipeline-level failure policy chosen by the user for this run (None: keep the previous
    # version's, else the default) and the policy-backed floor from the constraint baseline.
    failure_policy: QualityPolicy | None = None
    quality_floor: Quality | QualityPolicy | None = None

    def all_directives(self) -> Directives:
        if self.resolution is None:
            return self.directives
        return self.directives.merge(self.resolution.directives)


@dataclass
class PlanResult:
    status: PlanStatus
    spec: PipelineSpec | None
    draft: dict[str, Any] | None
    findings: list[Finding]
    clarification_questions: list[ClarificationQuestion]
    policy_references: list[PolicyReference]
    trace: dict[str, Any] = field(default_factory=dict)
    # A structurally valid revision that still removes/weakens a policy-backed constraint after
    # its one correction attempt: kept, but flagged for human review (never silently accepted).
    requires_review: bool = False


@dataclass(frozen=True)
class GatheredSources:
    sources: list[PolicySource]
    notes: list[str]
    redactions: int


def estimate_tokens(messages: list[ChatMessage]) -> int:
    return int(sum(len(m.content) for m in messages) / CHARS_PER_TOKEN) + 8 * len(messages)


async def gather_policy_sources(
    retriever: KnowledgeRetriever,
    sessions: async_sessionmaker[AsyncSession],
    data: PlannerInput,
    cfg: PlannerConfig,
) -> GatheredSources:
    """Policy notes first (P1..Pn), then workspace-scoped retrieved chunks (S1..Sk) with
    suspected credentials redacted. Shared by the planner and the context preview so both see
    exactly the same sources."""
    notes: list[str] = []
    sources: list[PolicySource] = [
        PolicySource(source_id=f"P{i}", origin="provided", title=note.title, content=note.text)
        for i, note in enumerate(data.policy_notes, start=1)
    ]
    redactions = 0
    if data.use_policies:
        try:
            async with sessions() as session:
                result = await retriever.retrieve(
                    session,
                    data.requirement[:2000],
                    workspace_id=data.workspace_id,
                    document_ids=data.document_ids,
                    top_k=cfg.policy_top_k,
                )
                await session.commit()
            for retrieved in result.sources:
                source = prompts.from_retrieved(retrieved)
                content, count = redact_credentials(source.content)
                redactions += count
                sources.append(replace(source, content=content))
        except KnowledgeError as exc:
            notes.append(f"policy_retrieval_unavailable:{exc.code}")
    notes.append(f"policy_sources={len(sources)}")
    if redactions:
        notes.append(f"redacted_credentials={redactions}")
    return GatheredSources(sources, notes, redactions)


def build_messages(
    data: PlannerInput, sources: list[PolicySource], cfg: PlannerConfig
) -> list[ChatMessage]:
    """The initial system + user messages. The only prompt builder: planning and the context
    preview both call it, so the preview is byte-identical to the first request.

    The prompt must leave room for the full output budget inside the context window (Ollama
    would otherwise truncate the prompt silently): policy excerpts shrink first; if the schema
    alone does not fit, planning is refused before any inference."""
    budget = cfg.policy_max_chars
    while True:
        system = prompts.system_prompt(list(cfg.allowed_connections))
        user = prompts.user_prompt(
            data.requirement,
            prompts.dataset_block(data.snapshot, data.profile, cfg.prompt_max_columns),
            prompts.policy_block(sources, budget),
            previous_spec=data.previous_spec,
            revision_instruction=data.revision_instruction,
            mandatory=prompts.mandatory_block(data.mandatory),
            clarifications=_clarifications_block(data),
        )
        messages = [
            ChatMessage(role="system", content=system),
            ChatMessage(role="user", content=user),
        ]
        if estimate_tokens(messages) + cfg.max_tokens <= cfg.context_tokens:
            return messages
        if budget > 0 and sources:
            budget = budget // 2 if budget > 400 else 0
            continue
        raise AppError(
            "The schema and requirement are too large for the model's context window. Plan "
            "from fewer columns or shorten the requirement.",
            code="context_too_large",
            status_code=422,
        )


def _clarifications_block(data: PlannerInput) -> str | None:
    block = data.resolution.prompt_block() if data.resolution is not None else None
    explicit = data.directives
    lines: list[str] = []
    if explicit.drops:
        lines.append(
            f"- Remove these columns (the user's explicit decision, applied by the planner as the "
            f"final select_columns): {', '.join(explicit.drops)}."
        )
    if explicit.retained:
        lines.append(f"- Keep these columns in the output: {', '.join(explicit.retained)}.")
    if not lines:
        return block
    return "\n".join([*([block] if block else []), *lines])


_BLOCK_TAGS = (
    "requirement",
    "dataset",
    "policy_sources",
    "previous_plan",
    "mandatory_constraints",
    "clarifications",
    "validator_feedback",
)


def message_manifest(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    """What each message of a request contained, without storing prompt text again."""
    manifest: list[dict[str, Any]] = []
    for message in messages:
        content = message.content
        manifest.append(
            {
                "role": message.role,
                "chars": len(content),
                "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                # A data block opens on its own line; tag names quoted in the rules do not count.
                "blocks": [t for t in _BLOCK_TAGS if re.search(rf"(?m)^<{t}>$", content)],
            }
        )
    return manifest


def prompt_sha256(messages: list[ChatMessage]) -> str:
    joined = "\x1e".join(f"{m.role}\x1f{m.content}" for m in messages)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


class PlanState(TypedDict, total=False):
    attempts: int
    messages: list[ChatMessage]
    sources: list[PolicySource]
    draft: PlanDraft | None
    raw_draft: dict[str, Any] | None
    spec: PipelineSpec | None
    findings: list[Finding]
    references: list[PolicyReference]
    status: PlanStatus
    clarifications: list[ClarificationQuestion]
    unsupported: list[str]
    last_output: str | None
    feedback: str | None
    signatures: list[str]
    deterministic: bool
    stop_reason: str | None
    calls: list[dict[str, Any]]
    nodes: list[str]
    notes: list[str]
    redactions: int
    regression_retry_used: bool
    requires_review: bool
    coverage: dict[str, Any] | None


class PipelinePlanner:
    def __init__(
        self,
        llm: LLMProvider,
        retriever: KnowledgeRetriever,
        sessions: async_sessionmaker[AsyncSession],
        config: PlannerConfig,
    ) -> None:
        self._llm = llm
        self._retriever = retriever
        self._sessions = sessions
        self._config = config

    async def plan(self, data: PlannerInput) -> PlanResult:
        started = time.perf_counter()
        graph = self._build(data)
        state: PlanState = await graph.ainvoke(
            {
                "attempts": 0,
                "calls": [],
                "nodes": [],
                "notes": [],
                "findings": [],
                "redactions": 0,
                "regression_retry_used": False,
                "requires_review": False,
                "signatures": [],
                "deterministic": False,
            }
        )
        calls = state.get("calls", [])
        trace = {
            "nodes": state.get("nodes", []),
            "notes": state.get("notes", []),
            "inference_calls": len(calls),
            "calls": calls,
            "prompt_tokens": _sum_or_none(calls, "prompt_tokens"),
            "completion_tokens": _sum_or_none(calls, "completion_tokens"),
            "policy_sources": len(state.get("sources", [])),
            "policy_sources_sent": [
                {
                    "source_id": s.source_id,
                    "origin": s.origin,
                    "title": s.title[:255],
                    "chars": len(s.content),
                }
                for s in state.get("sources", [])
            ],
            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
            # Measured wall time of the model calls (0 when none were made).
            "inference_ms": round(sum(float(c.get("latency_ms") or 0) for c in calls), 3),
            "model": self._llm.model,
            "redacted_credentials": state.get("redactions", 0),
            "mandatory_constraints": len(data.mandatory),
            "think": self._config.think,
            "context_tokens": self._config.context_tokens,
            "deterministic": bool(state.get("deterministic")),
            "stop_reason": state.get("stop_reason"),
            "unsupported_reasons": state.get("unsupported", []),
        }
        directives = data.all_directives()
        if data.intelligence is not None:
            trace["intelligence"] = data.intelligence
        if directives.records or not directives.empty():
            trace["decisions"] = directives.records
            trace["directives"] = directives.as_json()
        if state.get("coverage") is not None:
            trace["coverage"] = state.get("coverage")
        if state.get("messages"):
            trace["estimated_prompt_tokens"] = estimate_tokens(state["messages"])
        if calls:
            trace["prompt_sha256"] = calls[0]["prompt_sha256"]
        raw = state.get("raw_draft")
        return PlanResult(
            status=state.get("status", "invalid"),
            spec=state.get("spec"),
            draft=raw,
            findings=state.get("findings", []),
            clarification_questions=state.get("clarifications", []),
            policy_references=state.get("references", []),
            trace=trace,
            requires_review=bool(state.get("requires_review")) and state.get("status") == "valid",
        )

    # ----------------------------------------------------------------------------- graph

    def _build(self, data: PlannerInput) -> Any:
        cfg = self._config

        def visit(state: PlanState, name: str) -> list[str]:
            return [*state.get("nodes", []), name]

        async def analyze_requirement(state: PlanState) -> PlanState:
            notes = list(state.get("notes", []))
            if len(data.requirement.split()) < 3 and data.resolution is None:
                return {
                    "nodes": visit(state, "analyze_requirement"),
                    "status": "clarification_required",
                    "clarifications": [
                        ClarificationQuestion(
                            id="describe",
                            question="Describe what the pipeline should do with this dataset "
                            "(for example which columns to clean, validate or keep, and where to "
                            "load the result).",
                        )
                    ],
                }
            if data.resolution is None and data.previous_spec is None:
                questions = clarify.detect(data.requirement, data.snapshot)
                broad = any(q.id in {"keep_columns", "cleaning"} for q in questions)
                if data.recommendations and (broad or data.ask_recommendations):
                    settled = set(data.directives.drops) | set(data.directives.retained)
                    stated = clarify.stated_operations(
                        [(data.requirement, False)]
                        + [(f"{n.title}. {n.text}", True) for n in data.policy_notes],
                        data.snapshot,
                    )
                    questions += clarify.recommendation_questions(
                        data.recommendations, data.snapshot, questions, settled, stated
                    )
                if questions:
                    notes.append("clarification=deterministic")
                    return {
                        "nodes": visit(state, "analyze_requirement"),
                        "status": "clarification_required",
                        "clarifications": questions,
                        "notes": notes,
                    }
            notes.append(f"requirement_chars={len(data.requirement)}")
            return {"nodes": visit(state, "analyze_requirement"), "notes": notes}

        async def inspect_dataset(state: PlanState) -> PlanState:
            return {"nodes": visit(state, "inspect_dataset")}

        async def retrieve_policies(state: PlanState) -> PlanState:
            gathered = await gather_policy_sources(self._retriever, self._sessions, data, cfg)
            return {
                "nodes": visit(state, "retrieve_policies"),
                "sources": gathered.sources,
                "notes": [*state.get("notes", []), *gathered.notes],
                "redactions": gathered.redactions,
                "messages": build_messages(data, gathered.sources, cfg),
            }

        async def deterministic_plan(state: PlanState) -> PlanState:
            """The user's answers fully determine the plan: no inference."""
            resolution = data.resolution or Resolution()
            summary = [*resolution.summary, *_explicit_summary(data.directives)]
            draft = PlanDraft(
                status="plan",
                name=_pipeline_name(data.snapshot.name),
                description=" ".join(summary)[:2000],
            )
            findings: list[Finding] = []
            if not (resolution.pre_steps or resolution.keep_columns or data.all_directives().drops):
                findings.append(
                    Finding(
                        severity="error",
                        code="nothing_accepted",
                        path="steps",
                        message="No recommendation was accepted and the requirement names no "
                        "concrete change, so there is nothing to plan. Accept a recommendation, "
                        "or describe the transformations you want.",
                    )
                )
            return {
                "nodes": visit(state, "deterministic_plan"),
                "deterministic": True,
                "draft": draft,
                "raw_draft": draft.model_dump(mode="json", by_alias=True),
                "findings": findings,
            }

        async def generate_plan(state: PlanState) -> PlanState:
            attempts = state.get("attempts", 0) + 1
            messages = list(state.get("messages", []))
            # Corrections carry only the latest output and its grouped feedback, so the prompt
            # does not grow with every attempt.
            if state.get("feedback"):
                last_output = state.get("last_output")
                if last_output:
                    messages.append(ChatMessage(role="assistant", content=last_output))
                messages.append(ChatMessage(role="user", content=state["feedback"] or ""))
            request = ChatRequest(
                messages=messages,
                temperature=cfg.temperature,
                max_tokens=cfg.max_tokens,
                response_format=prompts.response_format(cfg.structured_output),
                think=cfg.think,
            )
            started = time.perf_counter()
            result = await self._llm.complete(request)  # LLM/quota errors propagate
            call = {
                "attempt": attempts,
                "purpose": "plan" if attempts == 1 else "correction",
                "model": result.model,
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "thinking_chars": result.thinking_chars,
                "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                "finish_reason": result.finish_reason,
                "prompt_sha256": prompt_sha256(messages),
                "messages": message_manifest(messages),
            }
            used = (result.prompt_tokens or 0) + (result.completion_tokens or 0)
            if result.finish_reason == "length":
                # The output budget ran out: never parse or repair a cut-off plan.
                draft, findings, last = None, [prompts.truncated_finding(cfg.max_tokens)], None
            elif result.prompt_tokens is not None and used >= cfg.context_tokens:
                draft, findings, last = None, [prompts.overflow_finding()], None
            else:
                draft, findings = prompts.parse_draft(result.content)
                last = result.content[: cfg.max_tokens * 4]
            raw: dict[str, Any] | None = None
            if draft is not None:
                raw = draft.model_dump(mode="json", by_alias=True)
            signature = hashlib.sha256(
                (result.content if result.finish_reason != "length" else "<length>").encode()
            ).hexdigest()
            return {
                "nodes": visit(state, "generate_plan"),
                "attempts": attempts,
                "calls": [*state.get("calls", []), call],
                "last_output": last,
                "signatures": [*state.get("signatures", []), signature],
                "draft": draft,
                "raw_draft": raw,
                "findings": findings,
            }

        async def validate_plan(state: PlanState) -> PlanState:
            draft = state.get("draft")
            findings = list(state.get("findings", []))
            if draft is None:
                return {
                    "nodes": visit(state, "validate_plan"),
                    "status": "invalid",
                    "findings": findings,
                    "spec": None,
                }
            if draft.status == "unsupported":
                reasons = [r for r in draft.unsupported_reasons if r.strip()]
                if reasons:
                    return {
                        "nodes": visit(state, "validate_plan"),
                        "status": "unsupported",
                        "unsupported": reasons,
                        "findings": [],
                        "spec": None,
                    }
                findings.append(
                    Finding(
                        severity="error",
                        code="missing_reasons",
                        path="unsupported_reasons",
                        message="status unsupported needs unsupported_reasons.",
                    )
                )
                return {
                    "nodes": visit(state, "validate_plan"),
                    "status": "invalid",
                    "findings": findings,
                    "spec": None,
                }
            if draft.status == "clarification_required":
                questions = [q for q in draft.clarification_questions if q.strip()]
                if questions:
                    return {
                        "nodes": visit(state, "validate_plan"),
                        "status": "clarification_required",
                        "clarifications": [
                            ClarificationQuestion(id=f"q{i}", question=q, source="model")
                            for i, q in enumerate(questions, start=1)
                        ],
                        "findings": [],
                        "spec": None,
                    }
                findings.append(
                    Finding(
                        severity="error",
                        code="missing_questions",
                        path="",
                        message="clarification_required needs questions.",
                    )
                )
                return {
                    "nodes": visit(state, "validate_plan"),
                    "status": "invalid",
                    "findings": findings,
                    "spec": None,
                }
            steps, merge_findings = self._merge_steps(data, list(draft.steps))
            findings.extend(merge_findings)
            draft = _without_steps(
                draft.model_copy(update={"steps": steps}),
                {s.id for s in draft.steps} - {s.id for s in steps},
            )
            spec, references, assembly = self._assemble(
                data,
                draft,
                state.get("sources", []),
                deterministic=bool(state.get("deterministic")),
            )
            findings.extend(assembly)
            coverage: dict[str, Any] | None = None
            if spec is not None:
                structural = validate_spec(
                    spec, data.snapshot, allowed_connections=cfg.allowed_connections
                )
                if not state.get("deterministic") and not has_errors([*findings, *structural]):
                    # Only a structurally valid draft is screened: errors go back to the model
                    # first. Unsupported consequential steps are withheld, never applied.
                    guarded, withheld = authorization.withhold(
                        steps, data.snapshot, self._scope(data, state.get("sources", []))
                    )
                    if withheld:
                        findings.extend(withheld)
                        draft = _without_steps(
                            draft.model_copy(update={"steps": guarded}),
                            {s.id for s in steps} - {s.id for s in guarded},
                        )
                        spec, references, assembly = self._assemble(
                            data, draft, state.get("sources", [])
                        )
                        findings.extend(assembly)
                        structural = (
                            validate_spec(
                                spec, data.snapshot, allowed_connections=cfg.allowed_connections
                            )
                            if spec is not None
                            else []
                        )
                findings.extend(structural)
            if spec is not None:
                directives = data.all_directives()
                if not directives.empty():
                    problems = decisions.verify(spec, data.snapshot, directives)
                    findings.extend(problems)
                    decided = len(directives.accepted_steps) + len(directives.drops)
                    coverage = {
                        "accepted": decided,
                        "retained": len(directives.retained),
                        "rejected": len(directives.rejected),
                        "violations": [f.code for f in problems],
                        "represented": not problems,
                        "corrected": [
                            f.code
                            for f in merge_findings
                            if f.code
                            in {
                                "decision_enforced",
                                "rejected_recommendation_restored",
                                "rejected_recommendation_removed",
                            }
                        ],
                    }
            retry_used = bool(state.get("regression_retry_used"))
            review = False
            if spec is not None and data.mandatory:
                regressions = constraint_regressions(data.mandatory, spec)
                if regressions and not retry_used and state.get("attempts", 0) < cfg.max_attempts:
                    # One correction attempt to restore the constraint (errors drive it).
                    findings.extend(regressions)
                    retry_used = True
                elif regressions:
                    # Still weakened after the correction (or no attempts left): keep the plan
                    # but require human review; never present it as a silent change.
                    review = True
                    findings.extend(
                        f.model_copy(
                            update={
                                "severity": "warning",
                                "message": f.message.split(" Keep it")[0]
                                + " Human review required before approval.",
                            }
                        )
                        for f in regressions
                    )
            status: PlanStatus = "invalid" if spec is None or has_errors(findings) else "valid"
            return {
                "nodes": visit(state, "validate_plan"),
                "status": status,
                "spec": spec,
                "references": references,
                "findings": findings,
                "regression_retry_used": retry_used,
                "requires_review": review,
                "coverage": coverage,
            }

        async def prepare_correction(state: PlanState) -> PlanState:
            errors = [f for f in state.get("findings", []) if f.severity == "error"]
            return {
                "nodes": visit(state, "prepare_correction"),
                "feedback": prompts.correction_prompt(errors),
            }

        async def finalize(state: PlanState) -> PlanState:
            stop: str | None = None
            if state.get("status") == "invalid" and not state.get("deterministic"):
                signatures = state.get("signatures", [])
                if len(signatures) >= 2 and signatures[-1] == signatures[-2]:
                    stop = "repeated_identical_output"
                elif state.get("attempts", 0) >= cfg.max_attempts:
                    stop = "attempts_exhausted"
            return {"nodes": visit(state, "finalize"), "stop_reason": stop}

        def after_analysis(state: PlanState) -> str:
            return "finalize" if state.get("status") == "clarification_required" else "inspect"

        def after_retrieval(state: PlanState) -> str:
            resolution = data.resolution
            decided = bool(data.all_directives().drops) or (
                resolution is not None and bool(resolution.pre_steps or resolution.keep_columns)
            )
            # M4.1: recommendations were the decisions for an objective-only request. If none was
            # accepted, the answer is "nothing to change": the model must not invent other
            # consequential operations in their place.
            declined = resolution is not None and any(
                r.get("source") == "recommendation" for r in resolution.directives.records
            )
            if (
                (decided or declined)
                and (resolution is None or not resolution.needs_model_for_answers)
                and not clarify.residual_intent(data.requirement, data.snapshot)
                and not state.get("sources")
                and data.previous_spec is None
                and not data.revision_instruction
            ):
                return "deterministic"
            return "generate"

        def after_validation(state: PlanState) -> str:
            if state.get("status") in {"valid", "clarification_required", "unsupported"}:
                return "finalize"
            if state.get("deterministic") or state.get("attempts", 0) >= cfg.max_attempts:
                return "finalize"
            signatures = state.get("signatures", [])
            if len(signatures) >= 2 and signatures[-1] == signatures[-2]:
                # The model repeated an output that already failed: more attempts will not help.
                return "finalize"
            return "correct"

        graph = StateGraph(PlanState)
        graph.add_node("analyze_requirement", analyze_requirement)
        graph.add_node("inspect_dataset", inspect_dataset)
        graph.add_node("retrieve_policies", retrieve_policies)
        graph.add_node("deterministic_plan", deterministic_plan)
        graph.add_node("generate_plan", generate_plan)
        graph.add_node("validate_plan", validate_plan)
        graph.add_node("prepare_correction", prepare_correction)
        graph.add_node("finalize", finalize)
        graph.set_entry_point("analyze_requirement")
        graph.add_conditional_edges(
            "analyze_requirement",
            after_analysis,
            {"finalize": "finalize", "inspect": "inspect_dataset"},
        )
        graph.add_edge("inspect_dataset", "retrieve_policies")
        graph.add_conditional_edges(
            "retrieve_policies",
            after_retrieval,
            {"deterministic": "deterministic_plan", "generate": "generate_plan"},
        )
        graph.add_edge("deterministic_plan", "validate_plan")
        graph.add_edge("generate_plan", "validate_plan")
        graph.add_conditional_edges(
            "validate_plan",
            after_validation,
            {"finalize": "finalize", "correct": "prepare_correction"},
        )
        graph.add_edge("prepare_correction", "generate_plan")
        graph.add_edge("finalize", END)
        return graph.compile()

    # ----------------------------------------------------------------------------- assembly

    def _merge_steps(self, data: PlannerInput, steps: list[Any]) -> tuple[list[Any], list[Finding]]:
        """Deterministic step processing around the model's steps:

        * steps resolved from clarification answers run first, the chosen column selection
          last (renames by model steps are followed); model steps that duplicate them, or a
          model ``select_columns`` when the user chose the columns, are dropped;
        * otherwise a model ``select_columns`` placed before steps that use the columns it
          drops is moved to the end (only when no later step renames columns).
        """
        merged, findings = self._merge_choices(data, steps)
        directives = data.all_directives()
        protected = {s["id"] for s in directives.accepted_steps} | {"clarified_keep_columns"}
        if data.resolution is not None:
            protected |= {s["id"] for s in data.resolution.pre_steps}
        if not directives.empty():
            merged, enforced = decisions.enforce(
                merged, data.snapshot, directives, protected=protected
            )
            if not steps:  # deterministic plan: applying the decision is the plan, not a repair
                enforced = [f for f in enforced if f.code != "decision_enforced"]
            findings = [*findings, *enforced]
        merged, removed = drop_noop_projections(
            merged, [c for c, _, _ in data.snapshot.columns], protected
        )
        return merged, [*findings, *removed]

    def _scope(self, data: PlannerInput, sources: list[PolicySource]) -> authorization.Scope:
        """What the user's words, answers, decisions and policy texts authorize (see
        ``app.pipelines.authorization``)."""
        resolution = data.resolution
        texts = [data.requirement, data.revision_instruction or ""]
        texts += [f"{n.title}. {n.text}" for n in data.policy_notes]
        texts += [s.content for s in sources]
        protected = {s["id"] for s in data.all_directives().accepted_steps}
        if resolution is not None:
            # Decision summaries are not authorizing text (see clarify.is_decision_summary):
            # accepted decision steps are protected below; drops are applied by code.
            texts += [*resolution.notes]
            texts += [s for s in resolution.summary if not clarify.is_decision_summary(s)]
            protected |= {s["id"] for s in resolution.pre_steps}
        protected |= {"clarified_keep_columns"}
        return authorization.scope(
            texts,
            data.snapshot,
            protected=protected,
            backed_steps=[m.step for m in data.mandatory],
        )

    def _merge_choices(
        self, data: PlannerInput, steps: list[Any]
    ) -> tuple[list[Any], list[Finding]]:
        findings: list[Finding] = []
        resolution = data.resolution
        if resolution is not None:
            pre = [STEP.validate_python(s) for s in resolution.pre_steps]
            signatures = {(p.op, _params_key(p)) for p in pre}
            used_ids = {p.id for p in pre} | {"clarified_keep_columns"}
            kept: list[Any] = []
            for step in steps:
                signature = (step.op, _params_key(step))
                if signature in signatures or _subsumed(step, pre):
                    continue
                if resolution.keep_columns is not None and step.op == "select_columns":
                    continue
                if step.id in used_ids:
                    step = step.model_copy(update={"id": f"{step.id[:56]}_model"})
                used_ids.add(step.id)
                kept.append(step)
            merged = [*pre, *kept]
            if resolution.keep_columns is not None:
                columns = list(resolution.keep_columns)
                for step in kept:
                    if step.op == "rename_columns":
                        columns = [step.params.mapping.get(c, c) for c in columns]
                merged.append(STEP.validate_python(clarify.select_step(columns)))
            return merged, findings
        for index, step in enumerate(steps):
            if step.op != "select_columns" or index == len(steps) - 1:
                continue
            later = steps[index + 1 :]
            dropped = {c for c, _, _ in data.snapshot.columns} - set(step.params.columns)
            used_later = any(
                any(f'"{c}"' in json.dumps(s.params.model_dump(mode="json")) for c in dropped)
                for s in later
            )
            if used_later and not any(s.op == "rename_columns" for s in later):
                findings.append(
                    Finding(
                        severity="warning",
                        code="select_columns_moved",
                        path=f"steps.{step.id}",
                        message=f"Step '{step.id}' (select_columns) was moved to the end: later "
                        "steps use columns it would have dropped. The output columns are "
                        "unchanged.",
                    )
                )
                steps = [*steps[:index], *later, step]
                break
        return steps, findings

    def _assemble(
        self,
        data: PlannerInput,
        draft: PlanDraft,
        sources: list[PolicySource],
        *,
        deterministic: bool = False,
    ) -> tuple[PipelineSpec | None, list[PolicyReference], list[Finding]]:
        """Build the full spec: provenance, source and schema come from the server, never from
        the model; policy references are resolved against the sources actually retrieved."""
        findings: list[Finding] = []
        by_id = {s.source_id: s for s in sources}
        references: list[PolicyReference] = []
        for i, item in enumerate(draft.policy_requirements):
            source = by_id.get(item.source_id)
            if source is None:
                findings.append(
                    Finding(
                        severity="error",
                        code="invalid_citation",
                        path=f"policy_requirements[{i}].source_id",
                        message=f"Source {item.source_id} was not provided. Cite only the "
                        "sources in <policy_sources>.",
                    )
                )
                continue
            references.append(
                PolicyReference(
                    source_id=source.source_id,
                    origin=source.origin,
                    document_id=source.document_id,
                    document_name=source.title[:255],
                    chunk_id=source.chunk_id,
                    page_number=source.page_number,
                    section=source.section[:500] or None,
                    excerpt=source.content[:1500],
                    requirement=item.requirement,
                    applied_in_steps=item.applied_in_steps,
                )
            )
        if not draft.steps:
            findings.append(
                Finding(
                    severity="error",
                    code="no_steps",
                    path="steps",
                    message="A plan needs at least one step.",
                )
            )
            return None, references, findings
        if draft.name is None:
            findings.append(
                Finding(
                    severity="error",
                    code="missing_name",
                    path="name",
                    message="Provide a snake_case pipeline name.",
                )
            )
            return None, references, findings
        assumptions = [
            *(f"Your choice: {s}" for s in (data.resolution.summary if data.resolution else [])),
            *(f"Your instruction: {s}" for s in _explicit_summary(data.directives)),
            *draft.assumptions,
        ]
        snapshot = data.snapshot
        spec_source: CsvSource | SchemaOnlySource
        if snapshot.kind == "dataset" and snapshot.dataset_id is not None:
            spec_source = CsvSource(type="csv", dataset_id=snapshot.dataset_id)
        else:
            spec_source = SchemaOnlySource(
                type="schema_only",
                schema_name=snapshot.name,
                origin="metadata_file" if snapshot.origin == "metadata_file" else "manual",
            )
        output = draft.output
        if output is None:
            output = ManagedDatasetOutput(
                type="managed_dataset", dataset_name=f"{draft.name}_output"
            )
            assumptions.append(
                "No destination was specified; the result is written as a new dataset in this "
                "workspace."
            )
        quality, quality_findings, quality_note = resolve_quality(data, draft, references)
        findings.extend(quality_findings)
        assumptions.append(quality_note)
        try:
            spec = PipelineSpec.model_validate(
                {
                    "spec_version": "1.1" if isinstance(quality, QualityPolicy) else "1.0",
                    "metadata": Metadata(
                        name=draft.name,
                        description=draft.description,
                        source_requirement=data.requirement,
                        generated_by="user" if deterministic else "llm",
                    ),
                    "source": spec_source,
                    "schema": InputSchema(
                        columns=[
                            ColumnSpec(name=n, type=t, nullable=nl)
                            for n, t, nl in data.snapshot.columns
                        ]
                    ),
                    "steps": draft.steps,
                    "output": output,
                    "quality": quality,
                    "policy_references": references,
                    "assumptions": assumptions[:20],
                    "warnings": draft.warnings,
                }
            )
        except ValidationError as exc:
            findings.extend(
                Finding(
                    severity="error",
                    code="schema_violation",
                    path=".".join(str(p) for p in err["loc"]),
                    message=str(err["msg"])[:300],
                )
                for err in exc.errors()[:25]
            )
            return None, references, findings
        return spec, references, findings


def resolve_quality(
    data: PlannerInput, draft: PlanDraft, references: list[PolicyReference]
) -> tuple[Quality | QualityPolicy, list[Finding], str]:
    """The pipeline-level failure policy of a new version. Base: the user's explicit choice,
    else the previous version's (a v1.0 policy is kept exactly), else reject-and-continue.
    Floors (never weakened): a policy-backed proposal of this run (cited with
    applied_in_steps ["quality"]) and the policy-backed policy of the constraint baseline."""
    findings: list[Finding] = []
    previous: Quality | QualityPolicy | None = None
    if data.previous_spec is not None:
        try:
            previous = PipelineSpec.model_validate(data.previous_spec).quality
        except ValidationError:
            previous = None
    base: Quality | QualityPolicy
    if data.failure_policy is not None:
        base, origin = data.failure_policy, "your selection"
    elif previous is not None:
        base, origin = previous, "kept from the previous version"
    else:
        base, origin = QualityPolicy(), "default for new pipelines"
    cited = any(QUALITY_POLICY_REF in r.applied_in_steps for r in references)
    proposed = draft.quality if isinstance(draft.quality, QualityPolicy) else None
    if draft.quality is not None and not (cited and proposed is not None):
        findings.append(
            Finding(
                severity="warning",
                code="failure_policy_not_policy_backed",
                path="quality",
                message="The model proposed a pipeline failure policy without a policy source "
                "requiring it; it was not applied.",
            )
        )
    final = base
    for floor, why in (
        (proposed if cited else None, "a cited policy source requires"),
        (data.quality_floor, "an earlier policy-backed version requires"),
    ):
        if floor is not None and not at_least_as_strict(final, floor):
            final = floor
            origin = f"{why} it"
            findings.append(
                Finding(
                    severity="warning",
                    code="failure_policy_kept_stricter",
                    path="quality",
                    message=f"{describe(base)} is more permissive than what {why}; "
                    f"{describe(floor)} was applied instead.",
                )
            )
    return final, findings, f"Failure policy: {describe(final)} ({origin})."[:500]


def drop_noop_projections(
    steps: list[Any], columns: list[str], protected: set[str]
) -> tuple[list[Any], list[Finding]]:
    """Remove ``select_columns`` steps that provably change nothing: the columns they keep are
    exactly the columns present at that point, in the same order (for example a second
    projection identical to the one before it, or one added only to name the output). Column
    lists are followed through selections and renames; every other operation keeps column names.
    Protected steps (user decisions and clarified choices) are never removed. Applied to new
    plans only; stored versions are immutable."""
    current = list(columns)
    kept: list[Any] = []
    findings: list[Finding] = []
    for step in steps:
        if step.op == "select_columns":
            wanted = list(step.params.columns)
            if wanted == current and step.id not in protected:
                findings.append(
                    Finding(
                        severity="warning",
                        code="redundant_step_removed",
                        path=f"steps.{step.id}",
                        message=f"Step '{step.id}' (select_columns) was removed: it keeps exactly "
                        "the columns already present, in the same order, so it changes nothing.",
                    )
                )
                continue
            current = wanted
        elif step.op == "rename_columns":
            current = [step.params.mapping.get(c, c) for c in current]
        kept.append(step)
    return kept, findings


def _without_steps(draft: PlanDraft, gone: set[str]) -> PlanDraft:
    """Drop citations of model steps that deterministic processing removed (a duplicate of an
    accepted decision, a withheld unrequested step). The citation itself is kept; ids the model
    invented are left alone so validation still reports them."""
    if not gone:
        return draft
    cited = [
        r.model_copy(update={"applied_in_steps": [x for x in r.applied_in_steps if x not in gone]})
        for r in draft.policy_requirements
    ]
    return draft.model_copy(update={"policy_requirements": cited})


def _explicit_summary(directives: Directives) -> list[str]:
    lines: list[str] = []
    if directives.drops:
        lines.append(f"Remove {', '.join(directives.drops)}.")
    if directives.retained:
        lines.append(f"Keep {', '.join(directives.retained)}.")
    return lines


def _subsumed(step: Any, pre: list[Any]) -> bool:
    """A model step whose effect a user-chosen (clarified) step already has: e.g. trimming a
    column that is already trimmed, or the same deduplication."""
    for p in pre:
        if p.op != step.op:
            continue
        if step.op == "trim_whitespace" and set(step.params.columns) <= set(p.params.columns):
            return True
        if step.op == "remove_duplicates" and step.params.subset == p.params.subset:
            return True
        if (
            step.op == "validate_not_null"
            and set(step.params.columns) <= set(p.params.columns)
            and step.params.on_failure == p.params.on_failure
        ):
            return True
    return False


def _params_key(step: Any) -> str:
    return json.dumps(step.params.model_dump(mode="json"), sort_keys=True)


def _pipeline_name(dataset: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", dataset.lower()).strip("_") or "data"
    return f"clean_{slug}"[:64].rstrip("_")


def _sum_or_none(calls: list[dict[str, Any]], key: str) -> int | None:
    if not calls:
        return 0  # no model call: zero usage (measured), not an unavailable measurement
    values = [c.get(key) for c in calls]
    if any(v is None for v in values):
        return None  # never report partial totals as if complete
    return sum(int(v) for v in values if v is not None)
