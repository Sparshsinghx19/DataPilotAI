"""Pipeline planning service (Milestone 3): authorisation, snapshots, planner orchestration and
immutable version persistence.

Transaction discipline: the request's read transaction is committed before the planner runs, the
planner uses short sessions of its own, and the new version is written in a separate short
transaction that locks only the pipeline row. No transaction or lock is held during inference.

Concurrency: revisions carry ``base_version``; the write re-checks it under the pipeline row lock,
so two concurrent revisions of the same version cannot both land (the loser gets 409, and its
metered LLM usage still counts). ``UNIQUE (pipeline_id, version)`` is the final backstop.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.db.object_storage import ObjectStorage
from app.intelligence.models import Objective
from app.intelligence.recommend import build_set
from app.knowledge.runtime import KnowledgeRuntime
from app.models.dataset import Dataset
from app.models.knowledge import KnowledgeDocument
from app.models.pipeline import Pipeline, PipelineVersion
from app.pipelines import clarify, prompts
from app.pipelines import quality as quality_policy
from app.pipelines.clarify import ClarificationAnswer
from app.pipelines.planner import (
    PipelinePlanner,
    PlannerConfig,
    PlannerInput,
    PlanResult,
    build_messages,
    gather_policy_sources,
    prompt_sha256,
)
from app.pipelines.privacy import find_credential
from app.pipelines.sources import (
    PolicyNoteInput,
    SchemaSourceInput,
    disclosure,
    fingerprint,
    schema_snapshot,
    snapshot_json,
)
from app.pipelines.spec import PipelineSpec, PostgresOutput, Quality, QualityPolicy
from app.pipelines.validation import (
    DatasetSnapshot,
    Finding,
    mandatory_constraints,
    revision_changes,
    validate_spec,
)
from app.schemas.pipeline import (
    ContextPreviewRequest,
    ContextPreviewResponse,
    IntelligenceResponse,
    PipelineDetailResponse,
    PipelineListResponse,
    PipelineSummary,
    PipelineVersionResponse,
    PlanningProviderResponse,
    PlanRequest,
    PlanResponse,
    PreviewMessage,
    RecommendationsRequest,
    ReviseRequest,
    SchemaColumnOut,
    VersionListResponse,
)
from app.services import ai_consent, intelligence
from app.services.usage import MeteredLLM, UsageMeter, provider_name

logger = logging.getLogger(__name__)

_TYPE_MAP = {
    "integer": "integer",
    "float": "float",
    "boolean": "boolean",
    "datetime": "timestamp",
    "string": "string",
}
_COLUMN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]{0,127}$")


def _not_found() -> AppError:
    return AppError("Pipeline not found.", code="pipeline_not_found", status_code=404)


# --------------------------------------------------------------------------------------------
# Snapshots
# --------------------------------------------------------------------------------------------


def dataset_snapshot(dataset: Dataset) -> tuple[DatasetSnapshot, dict[str, Any]]:
    """Schema snapshot (planning input + stale-schema detection) and a compact profile of
    aggregate statistics. Sample values are deliberately not read: no record content ever
    reaches the model."""
    raw_columns = (dataset.schema_metadata or {}).get("columns", [])
    quality = dataset.quality_metadata or {}
    columns: list[tuple[str, str, bool]] = []
    profile_columns: dict[str, Any] = {}
    unsupported: list[str] = []
    for col in raw_columns:
        name = str(col.get("name", ""))
        if not _COLUMN_RE.fullmatch(name):
            unsupported.append(name)
            continue
        columns.append(
            (
                name,
                _TYPE_MAP.get(str(col.get("inferred_type")), "string"),
                bool(col.get("nullable", True)),
            )
        )
        profile_columns[name] = {
            "null_pct": (quality.get("null_percentages") or {}).get(name),
            "distinct": (quality.get("distinct_counts") or {}).get(name),
        }
    if unsupported or not columns:
        raise AppError(
            "This dataset has column names that pipelines cannot reference yet "
            f"({len(unsupported)} column(s) with characters other than letters, digits, spaces "
            "or underscores). Rename them in the source file and upload it again.",
            code="unsupported_column_names",
            status_code=422,
        )
    snapshot = DatasetSnapshot(
        dataset_id=str(dataset.id),
        name=dataset.name,
        columns=tuple(columns),
        row_count=dataset.row_count,
        fingerprint=fingerprint(tuple(columns)),
        kind="dataset",
    )
    return snapshot, {"columns": profile_columns}


class _Source:
    """The resolved planning source of a request (dataset or schema-only)."""

    def __init__(
        self,
        snapshot: DatasetSnapshot,
        profile: dict[str, Any],
        schema: SchemaSourceInput | None,
        dataset: Dataset | None = None,
    ) -> None:
        self.snapshot = snapshot
        self.profile = profile
        self.schema = schema
        self.dataset = dataset

    @property
    def kind(self) -> str:
        return self.snapshot.kind

    @property
    def dataset_id(self) -> UUID | None:
        return UUID(self.snapshot.dataset_id) if self.snapshot.dataset_id else None


async def _resolve_source(
    session: AsyncSession,
    ctx: WorkspaceContext,
    dataset_id: UUID | None,
    schema: SchemaSourceInput | None,
) -> _Source:
    if schema is not None:
        _reject_credentials(
            schema.description, *(c.description for c in schema.columns), what="schema metadata"
        )
        snapshot, profile = schema_snapshot(schema)
        return _Source(snapshot, profile, schema)
    if dataset_id is None:  # pragma: no cover - enforced by the request models
        raise AppError("A planning source is required.", code="source_required", status_code=422)
    dataset = await _dataset_or_404(session, ctx, dataset_id)
    snapshot, profile = dataset_snapshot(dataset)
    return _Source(snapshot, profile, None, dataset)


def _policy_notes(notes: list[PolicyNoteInput], settings: Settings) -> list[PolicyNoteInput]:
    total = sum(len(n.title) + len(n.text) for n in notes)
    if total > settings.pipeline_policy_max_chars:
        raise AppError(
            f"Policy notes must total at most {settings.pipeline_policy_max_chars} characters.",
            code="policy_notes_too_long",
            status_code=422,
        )
    _reject_credentials(*(f"{n.title}\n{n.text}" for n in notes), what="policy notes")
    return notes


def _reject_credentials(*texts: str | None, what: str) -> None:
    """Planning text the user typed must not carry credentials to the model (422, no echo)."""
    for text in texts:
        kind = find_credential(text)
        if kind is not None:
            raise AppError(
                f"The {what} appear to contain a credential ({kind.replace('_', ' ')}). Remove "
                "passwords, keys, tokens and connection strings; they are never needed for "
                "planning.",
                code="possible_credential",
                status_code=422,
            )


def _disclosure(
    runtime: KnowledgeRuntime,
    settings: Settings,
    source: _Source,
    *,
    notes: int,
    use_policies: bool,
    document_ids: list[UUID] | None,
    revision: bool = False,
    mandatory: int = 0,
) -> dict[str, Any]:
    documents: Literal["all", "selected", "none"] = (
        "none" if not use_policies else ("selected" if document_ids else "all")
    )
    doc = disclosure(
        source.snapshot,
        source.profile,
        max_columns=settings.pipeline_prompt_max_columns,
        policy_notes=notes,
        policy_documents=documents,
        policy_max_chars=settings.pipeline_policy_max_chars,
        provider=provider_name(runtime.llm) if runtime.llm is not None else None,
        model=runtime.llm.model if runtime.llm is not None else None,
        revision=revision,
        mandatory=mandatory,
    )
    doc["endpoint"] = provider_endpoint(settings)
    return doc


def provider_endpoint(settings: Settings) -> dict[str, Any]:
    """Where inference runs, without exposing private hostnames: ``local`` (loopback),
    ``private`` (private network / internal name) or ``external`` (public host, shown)."""
    if settings.llm_base_url is None:
        return {"scope": "none", "host": None}
    host = (urlsplit(settings.llm_base_url).hostname or "").lower()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if host == "localhost" or (address is not None and address.is_loopback):
        return {"scope": "local", "host": None}
    if (address is not None and (address.is_private or address.is_link_local)) or (
        address is None
        and ("." not in host or host.endswith((".local", ".internal", ".lan", ".svc")))
    ):
        return {"scope": "private", "host": None}
    return {"scope": "external", "host": host}


def provider_info(runtime: KnowledgeRuntime, settings: Settings) -> PlanningProviderResponse:
    return PlanningProviderResponse(
        configured=runtime.llm is not None,
        provider=provider_name(runtime.llm) if runtime.llm is not None else None,
        model=runtime.llm.model if runtime.llm is not None else None,
        endpoint=provider_endpoint(settings),
        structured_output=settings.pipeline_structured_output,
        max_inference_attempts=settings.pipeline_max_inference_attempts,
        max_output_tokens=settings.pipeline_llm_max_tokens,
    )


async def _dataset_or_404(
    session: AsyncSession, ctx: WorkspaceContext, dataset_id: UUID
) -> Dataset:
    dataset = await session.scalar(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.workspace_id == ctx.workspace_id)
    )
    if dataset is None:
        raise AppError("Dataset not found.", code="dataset_not_found", status_code=404)
    return dataset


async def _check_documents(
    session: AsyncSession, ctx: WorkspaceContext, document_ids: list[UUID] | None
) -> None:
    if not document_ids:
        return
    rows = await session.execute(
        select(KnowledgeDocument.id, KnowledgeDocument.status).where(
            KnowledgeDocument.workspace_id == ctx.workspace_id,
            KnowledgeDocument.id.in_(set(document_ids)),
        )
    )
    found = {doc_id: status for doc_id, status in rows.all()}
    if len(found) != len(set(document_ids)):
        raise AppError("Document not found.", code="document_not_found", status_code=404)
    if any(status != "indexed" for status in found.values()):
        raise AppError(
            "Only indexed documents can be used as policy sources.",
            code="document_not_indexed",
            status_code=409,
        )


# --------------------------------------------------------------------------------------------
# Planner wiring
# --------------------------------------------------------------------------------------------


def _planner(
    runtime: KnowledgeRuntime, settings: Settings, ctx: WorkspaceContext
) -> PipelinePlanner:
    if runtime.llm is None or runtime.sessions is None:
        raise AppError(
            "Pipeline planning needs a configured language model.",
            code="llm_not_configured",
            status_code=503,
        )
    metered = MeteredLLM(
        runtime.llm,
        UsageMeter(runtime.sessions, settings),
        ctx,
        operation="pipeline_planning",
    )
    return PipelinePlanner(metered, runtime.retriever, runtime.sessions, _config(settings))


def _config(settings: Settings) -> PlannerConfig:
    return PlannerConfig(
        max_attempts=settings.pipeline_max_inference_attempts,
        max_tokens=settings.pipeline_llm_max_tokens,
        temperature=settings.pipeline_llm_temperature,
        policy_top_k=settings.pipeline_policy_top_k,
        policy_max_chars=settings.pipeline_policy_max_chars,
        prompt_max_columns=settings.pipeline_prompt_max_columns,
        structured_output=settings.pipeline_structured_output,
        allowed_connections=tuple(settings.pipeline_destination_connections),
        think=settings.pipeline_llm_think,
        context_tokens=settings.llm_context_tokens,
    )


def _requirement(text: str, settings: Settings, *, what: str = "requirement") -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) > settings.pipeline_requirement_max_chars:
        raise AppError(
            f"The text must be at most {settings.pipeline_requirement_max_chars} characters.",
            code="requirement_too_long",
            status_code=422,
        )
    _reject_credentials(cleaned, what=what)
    return cleaned


def _new_version(
    *,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    version: int,
    result: PlanResult,
    requirement: str,
    instruction: str | None,
    source: _Source,
    document_ids: list[UUID] | None,
    notes: list[PolicyNoteInput],
    extra_findings: list[Finding],
    answers: list[ClarificationAnswer] | None = None,
) -> PipelineVersion:
    snapshot = source.snapshot
    findings = [*extra_findings, *result.findings]
    if result.spec is not None and result.status == "valid":
        spec_doc: dict[str, Any] | None = result.spec.model_dump(mode="json", by_alias=True)
        spec_hash: str | None = result.spec.content_hash()
    elif result.status == "invalid":
        spec_doc, spec_hash = result.draft, None  # rejected draft kept for inspection only
    else:
        spec_doc, spec_hash = None, None  # clarification: no plan
    return PipelineVersion(
        workspace_id=ctx.workspace_id,
        pipeline_id=pipeline_id,
        version=version,
        status=result.status,
        requirement=requirement,
        revision_instruction=instruction,
        source_kind=source.kind,
        dataset_id=source.dataset_id,
        dataset_snapshot=snapshot_json(snapshot, source.schema),
        schema_fingerprint=snapshot.fingerprint,
        document_ids=[str(d) for d in document_ids or []],
        policy_notes=[n.model_dump() for n in notes],
        spec=spec_doc,
        spec_hash=spec_hash,
        findings=[f.model_dump() for f in findings],
        policy_citations=[r.model_dump(mode="json") for r in result.policy_references],
        clarification_questions=[q.model_dump() for q in result.clarification_questions],
        clarification_answers=[a.model_dump() for a in answers or []],
        planning=result.trace,
        requires_review=result.requires_review,
        created_by_user_id=ctx.user_id,
    )


def _summary(pipeline: Pipeline) -> PipelineSummary:
    return PipelineSummary(
        id=pipeline.id,
        name=pipeline.name,
        source_kind="schema" if pipeline.source_kind == "schema" else "dataset",
        dataset_id=pipeline.dataset_id,
        latest_version=pipeline.latest_version,
        latest_status=pipeline.latest_status,
        created_at=pipeline.created_at,
        updated_at=pipeline.updated_at,
    )


def _version(row: PipelineVersion) -> PipelineVersionResponse:
    return PipelineVersionResponse.model_validate(row, from_attributes=True)


def _display_name(result: PlanResult, requirement: str) -> str:
    if result.spec is not None:
        return result.spec.metadata.name
    draft_name = (result.draft or {}).get("name")
    if isinstance(draft_name, str) and draft_name:
        return draft_name[:120]
    words = re.sub(r"[^A-Za-z0-9 ]", " ", requirement).split()[:6]
    return ("_".join(words).lower() or "pipeline")[:120]


# --------------------------------------------------------------------------------------------
# Use cases
# --------------------------------------------------------------------------------------------


async def create_plan(
    session: AsyncSession,
    runtime: KnowledgeRuntime,
    settings: Settings,
    ctx: WorkspaceContext,
    request: PlanRequest,
    storage: ObjectStorage,
) -> PlanResponse:
    started = time.perf_counter()
    requirement = _requirement(request.requirement, settings)
    source = await _resolve_source(session, ctx, request.dataset_id, request.schema_source)
    notes = _policy_notes(request.policy_notes, settings)
    await _check_documents(session, ctx, request.document_ids)
    await ai_consent.require_policy_consent(
        session, settings, ctx, use_policies=request.use_policies, has_policy_notes=bool(notes)
    )
    planner = _planner(runtime, settings, ctx)
    directives = intelligence.explicit_directives(source.snapshot, requirement)
    await session.commit()  # release the connection before analysis and inference

    analysis_started = time.perf_counter()
    rset, ask, intel = await intelligence.planning_context(
        session,
        storage,
        settings,
        ctx,
        source.snapshot,
        source.profile,
        source.dataset,
        requirement,
        request.objective,
        request.target_column,
    )
    analysis_ms = _ms(analysis_started)
    await session.commit()
    result = await planner.plan(
        PlannerInput(
            requirement=requirement,
            snapshot=source.snapshot,
            profile=source.profile,
            workspace_id=ctx.workspace_id,
            document_ids=request.document_ids,
            use_policies=request.use_policies,
            policy_notes=notes,
            recommendations=rset.recommendations if rset is not None else None,
            ask_recommendations=ask,
            directives=directives,
            intelligence=intel,
            failure_policy=request.failure_policy,
        )
    )
    result.trace["llm_context"] = _recorded_context(
        _disclosure(
            runtime,
            settings,
            source,
            notes=len(notes),
            use_policies=request.use_policies,
            document_ids=request.document_ids,
        ),
        result,
    )
    _record_policy_and_timings(result, request.failure_policy, started, analysis_ms)
    assert runtime.sessions is not None  # noqa: S101 - checked in _planner
    return await _persist_new(
        runtime.sessions, ctx, result, requirement, source, request.document_ids, notes
    )


async def _persist_new(
    sessions: async_sessionmaker[AsyncSession],
    ctx: WorkspaceContext,
    result: PlanResult,
    requirement: str,
    source: _Source,
    document_ids: list[UUID] | None,
    notes: list[PolicyNoteInput],
) -> PlanResponse:
    async with sessions() as session:
        now = datetime.now(UTC)
        pipeline = Pipeline(
            workspace_id=ctx.workspace_id,
            created_by_user_id=ctx.user_id,
            source_kind=source.kind,
            dataset_id=source.dataset_id,
            name=_display_name(result, requirement),
            latest_version=1,
            latest_status=result.status,
            created_at=now,
            updated_at=now,
        )
        session.add(pipeline)
        await session.flush()
        version = _new_version(
            ctx=ctx,
            pipeline_id=pipeline.id,
            version=1,
            result=result,
            requirement=requirement,
            instruction=None,
            source=source,
            document_ids=document_ids,
            notes=notes,
            extra_findings=[],
        )
        session.add(version)
        await session.commit()
        logger.info(
            "Pipeline planned",
            extra={
                "pipeline_id": str(pipeline.id),
                "status": result.status,
                "inference_calls": result.trace.get("inference_calls"),
                "duration_ms": result.trace.get("duration_ms"),
            },
        )
        return PlanResponse(pipeline=_summary(pipeline), version=_version(version))


async def _pipeline_or_404(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID
) -> Pipeline:
    pipeline = await session.scalar(
        select(Pipeline).where(
            Pipeline.id == pipeline_id, Pipeline.workspace_id == ctx.workspace_id
        )
    )
    if pipeline is None:
        raise _not_found()
    return pipeline


async def _version_row(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, version: int
) -> PipelineVersion | None:
    row: PipelineVersion | None = await session.scalar(
        select(PipelineVersion).where(
            PipelineVersion.workspace_id == ctx.workspace_id,
            PipelineVersion.pipeline_id == pipeline_id,
            PipelineVersion.version == version,
        )
    )
    return row


def _conflict(latest: int) -> AppError:
    return AppError(
        f"This pipeline has changed (latest version is {latest}). Reload it and try again.",
        code="version_conflict",
        status_code=409,
    )


async def revise_plan(
    session: AsyncSession,
    runtime: KnowledgeRuntime,
    settings: Settings,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    request: ReviseRequest,
    storage: ObjectStorage,
) -> PlanResponse:
    started = time.perf_counter()
    pipeline = await _pipeline_or_404(session, ctx, pipeline_id)
    if pipeline.latest_version != request.base_version:
        raise _conflict(pipeline.latest_version)
    base = await _version_row(session, ctx, pipeline_id, request.base_version)
    if base is None:  # pragma: no cover - latest_version always has a row
        raise _not_found()
    source = await _revision_source(session, ctx, pipeline, base, request.schema_source)
    policy_only = (
        request.failure_policy is not None and request.instruction is None and not request.answers
    )
    snapshot = source.snapshot
    requirement = _requirement(request.requirement or base.requirement, settings)
    instruction = (
        _requirement(request.instruction, settings, what="revision instruction")
        if request.instruction
        else None
    )
    resolution = None
    if request.answers:
        if base.status != "clarification_required":
            raise AppError(
                "This version is not waiting for clarification answers.",
                code="not_awaiting_clarification",
                status_code=409,
            )
        _reject_credentials(
            *(a.custom for a in request.answers),
            *(v for a in request.answers for v in a.values),
            what="answers",
        )
        try:
            resolution = clarify.resolve(
                clarify.as_questions(base.clarification_questions),
                request.answers,
                snapshot,
                requirement,
            )
        except clarify.StaleRecommendationError as exc:
            raise AppError(str(exc), code="stale_recommendation", status_code=409) from None
        except clarify.AnswerError as exc:
            raise AppError(str(exc), code="invalid_clarification_answer", status_code=422) from None
    document_ids = request.document_ids
    if document_ids is None and base.document_ids:
        document_ids = [UUID(d) for d in base.document_ids]
    await _check_documents(session, ctx, document_ids)
    if request.policy_notes is not None:
        notes = _policy_notes(request.policy_notes, settings)
    else:
        notes = [PolicyNoteInput.model_validate(n) for n in base.policy_notes or []]
    await ai_consent.require_policy_consent(
        session, settings, ctx, use_policies=request.use_policies, has_policy_notes=bool(notes)
    )
    extra: list[Finding] = []
    if snapshot.fingerprint != base.schema_fingerprint:
        extra.append(
            Finding(
                severity="warning",
                code="dataset_schema_changed",
                path="schema",
                message=f"The source schema changed since version {base.version}; the plan was "
                "rebuilt against the current schema.",
            )
        )
    previous_spec = base.spec if base.status == "valid" else None
    baseline = await _constraint_baseline(session, ctx, pipeline_id, base)
    mandatory = mandatory_constraints(baseline.spec if baseline is not None else None)
    floor = _quality_floor(baseline.spec if baseline is not None else None)
    # The policy the user chose earlier in this pipeline (kept through clarification rounds).
    requested = request.failure_policy or _requested_policy(base.planning)
    if policy_only:
        assert request.failure_policy is not None  # noqa: S101 - policy_only implies it
        result = _policy_revision(base, source.snapshot, request.failure_policy, floor)
        await session.commit()
        _record_policy_and_timings(result, request.failure_policy, started, None)
        extra.extend(revision_changes(previous_spec, result.spec) if result.spec else [])
        return await _persist_revision(
            runtime,
            ctx,
            pipeline_id,
            request,
            result,
            requirement,
            instruction,
            source,
            document_ids,
            notes,
            extra,
        )
    planner = _planner(runtime, settings, ctx)
    # Decisions: those carried from the base version, then the requirement's and the revision
    # instruction's explicit ones (the instruction wins).
    directives = intelligence.carried_directives(base.planning).merge(
        intelligence.explicit_directives(snapshot, requirement, instruction)
    )
    base_intel = (base.planning or {}).get("intelligence")
    await session.commit()  # no transaction during analysis or inference

    rset = None
    ask = False
    analysis_ms: float | None = None
    intel: dict[str, Any] | None = base_intel if resolution is not None else None
    if resolution is None and previous_spec is None:
        analysis_started = time.perf_counter()
        rset, ask, intel = await intelligence.planning_context(
            session,
            storage,
            settings,
            ctx,
            snapshot,
            source.profile,
            source.dataset,
            requirement,
            None,
            None,
        )
        analysis_ms = _ms(analysis_started)
        await session.commit()
    result = await planner.plan(
        PlannerInput(
            requirement=requirement,
            snapshot=snapshot,
            profile=source.profile,
            workspace_id=ctx.workspace_id,
            document_ids=document_ids,
            use_policies=request.use_policies,
            previous_spec=previous_spec,
            revision_instruction=instruction,
            policy_notes=notes,
            mandatory=mandatory,
            resolution=resolution,
            recommendations=rset.recommendations if rset is not None else None,
            ask_recommendations=ask,
            directives=directives,
            intelligence=intel,
            failure_policy=requested,
            quality_floor=floor,
        )
    )
    result.trace["mandatory_baseline_version"] = baseline.version if baseline else None
    result.trace["llm_context"] = _recorded_context(
        _disclosure(
            runtime,
            settings,
            source,
            notes=len(notes),
            use_policies=request.use_policies,
            document_ids=document_ids,
            revision=previous_spec is not None,
            mandatory=len(mandatory),
        ),
        result,
    )

    if result.spec is not None and result.status == "valid":
        extra.extend(revision_changes(previous_spec, result.spec))
    _record_policy_and_timings(result, requested, started, analysis_ms)
    return await _persist_revision(
        runtime,
        ctx,
        pipeline_id,
        request,
        result,
        requirement,
        instruction,
        source,
        document_ids,
        notes,
        extra,
    )


async def _persist_revision(
    runtime: KnowledgeRuntime,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    request: ReviseRequest,
    result: PlanResult,
    requirement: str,
    instruction: str | None,
    source: _Source,
    document_ids: list[UUID] | None,
    notes: list[PolicyNoteInput],
    extra: list[Finding],
) -> PlanResponse:
    assert runtime.sessions is not None  # noqa: S101
    async with runtime.sessions() as write:
        locked = await write.scalar(
            select(Pipeline)
            .where(Pipeline.id == pipeline_id, Pipeline.workspace_id == ctx.workspace_id)
            .with_for_update()
        )
        if locked is None:
            raise _not_found()
        if locked.latest_version != request.base_version:
            raise _conflict(locked.latest_version)
        next_version = locked.latest_version + 1
        row = _new_version(
            ctx=ctx,
            pipeline_id=pipeline_id,
            version=next_version,
            result=result,
            requirement=requirement,
            instruction=instruction,
            source=source,
            document_ids=document_ids,
            notes=notes,
            extra_findings=extra,
            answers=request.answers,
        )
        write.add(row)
        locked.latest_version = next_version
        locked.latest_status = result.status
        locked.updated_at = datetime.now(UTC)
        if result.spec is not None and result.status == "valid":
            locked.name = result.spec.metadata.name
        try:
            await write.commit()
        except IntegrityError:
            await write.rollback()
            raise _conflict(next_version) from None
        return PlanResponse(pipeline=_summary(locked), version=_version(row))


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)


def _record_policy_and_timings(
    result: PlanResult,
    requested: QualityPolicy | None,
    started: float,
    analysis_ms: float | None,
) -> None:
    """Backend-measured timings (ms, microsecond precision; None = not performed) and the
    failure policy requested for this pipeline, kept so clarification rounds preserve it."""
    trace = result.trace
    trace["failure_policy"] = {
        "requested": requested.model_dump(mode="json") if requested is not None else None,
        "applied": result.spec.quality.model_dump(mode="json") if result.spec else None,
    }
    trace["timings"] = {
        "total_ms": _ms(started),
        "analysis_ms": analysis_ms,
        "planning_ms": trace.get("duration_ms"),
        "inference_ms": trace.get("inference_ms"),
    }


def _requested_policy(planning: dict[str, Any] | None) -> QualityPolicy | None:
    raw = ((planning or {}).get("failure_policy") or {}).get("requested")
    if not isinstance(raw, dict):
        return None
    try:
        return QualityPolicy.model_validate(raw)
    except ValueError:
        return None


def _quality_floor(spec_doc: dict[str, Any] | None) -> Quality | QualityPolicy | None:
    """The baseline's failure policy when a policy source backs it (never weakened)."""
    if spec_doc is None:
        return None
    try:
        spec = PipelineSpec.model_validate(spec_doc)
    except ValueError:
        return None
    return spec.quality if quality_policy.policy_backed(spec) else None


def _policy_revision(
    base: PipelineVersion,
    snapshot: DatasetSnapshot,
    selected: QualityPolicy,
    floor: Quality | QualityPolicy | None,
) -> PlanResult:
    """A new immutable version that only changes the pipeline-level failure policy: no model
    call, no analysis. Steps, decisions, citations and the review flag are carried unchanged;
    a policy-backed policy (this version's or the baseline's) is a floor."""
    if base.status != "valid" or base.spec is None:
        raise AppError(
            "Only a valid plan version can change its failure policy without replanning.",
            code="version_not_valid",
            status_code=409,
        )
    started = time.perf_counter()
    spec = PipelineSpec.model_validate(base.spec)
    findings: list[Finding] = []
    applied: Quality | QualityPolicy = selected
    own_floor = spec.quality if quality_policy.policy_backed(spec) else None
    for limit in (own_floor, floor):
        if limit is not None and not quality_policy.at_least_as_strict(applied, limit):
            findings.append(
                Finding(
                    severity="warning",
                    code="failure_policy_kept_stricter",
                    path="quality",
                    message=f"{quality_policy.describe(selected)} is more permissive than the "
                    f"policy-backed {quality_policy.describe(limit)}; the stricter policy was "
                    "kept.",
                )
            )
            applied = limit
    doc = spec.model_dump(mode="json", by_alias=True)
    doc["quality"] = applied.model_dump(mode="json")
    doc["spec_version"] = "1.1" if isinstance(applied, QualityPolicy) else "1.0"
    new_spec = PipelineSpec.model_validate(doc)
    findings.extend(validate_spec(new_spec, snapshot, allowed_connections=_connections(new_spec)))
    carried = {
        k: v
        for k, v in (base.planning or {}).items()
        if k in {"intelligence", "decisions", "directives", "coverage", "model"}
    }
    trace: dict[str, Any] = {
        **carried,
        "nodes": ["failure_policy_revision"],
        "deterministic": True,
        "inference_calls": 0,
        "calls": [],
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "inference_ms": 0.0,
        "duration_ms": _ms(started),
        "policy_sources": 0,
    }
    status: Literal["valid", "invalid"] = (
        "invalid" if any(f.severity == "error" for f in findings) else "valid"
    )
    return PlanResult(
        status=status,
        spec=new_spec if status == "valid" else None,
        draft=doc if status == "invalid" else None,
        findings=findings,
        clarification_questions=[],
        policy_references=list(new_spec.policy_references),
        trace=trace,
        requires_review=base.requires_review and status == "valid",
    )


def _connections(spec: PipelineSpec) -> list[str]:
    # The connection was accepted when the base version was planned; a policy-only revision
    # changes no destination, so the spec's own connection stays allowed.
    output = spec.output
    return [output.connection_id] if isinstance(output, PostgresOutput) else []


def _recorded_context(context: dict[str, Any], result: PlanResult) -> dict[str, Any]:
    """The disclosure as it applied to this run: how many correction calls (which also carry
    validator feedback and the model's previous output) and the initial prompt digest."""
    calls = result.trace.get("calls", [])
    context["inference_calls"] = len(calls)
    context["correction_calls"] = sum(1 for c in calls if c.get("purpose") == "correction")
    context["prompt_sha256"] = result.trace.get("prompt_sha256")
    context["redacted_credentials"] = result.trace.get("redacted_credentials", 0)
    return context


async def _constraint_baseline(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, base: PipelineVersion
) -> PipelineVersion | None:
    """The most recent version up to ``base`` that is valid and not awaiting review. Its
    policy-backed steps are the constraints a revision must keep, so a weakened constraint
    cannot become the new baseline through further revisions or an invalid intermediate."""
    row: PipelineVersion | None = await session.scalar(
        select(PipelineVersion)
        .where(
            PipelineVersion.workspace_id == ctx.workspace_id,
            PipelineVersion.pipeline_id == pipeline_id,
            PipelineVersion.version <= base.version,
            PipelineVersion.status == "valid",
            PipelineVersion.requires_review.is_(False),
        )
        .order_by(PipelineVersion.version.desc())
        .limit(1)
    )
    return row


async def _revision_source(
    session: AsyncSession,
    ctx: WorkspaceContext,
    pipeline: Pipeline,
    base: PipelineVersion,
    new_schema: SchemaSourceInput | None,
) -> _Source:
    if pipeline.source_kind == "schema":
        schema = new_schema
        if schema is None:
            # Rebuild the exact schema-only input from the stored, normalised source.
            schema = SchemaSourceInput.model_validate((base.dataset_snapshot or {}).get("source"))
        snapshot, profile = schema_snapshot(schema)
        return _Source(snapshot, profile, schema)
    if new_schema is not None:
        raise AppError(
            "This pipeline reads a registered dataset; its schema cannot be replaced.",
            code="source_kind_mismatch",
            status_code=422,
        )
    if pipeline.dataset_id is None:
        raise AppError(
            "The source dataset of this pipeline no longer exists.",
            code="dataset_unavailable",
            status_code=409,
        )
    return await _resolve_source(session, ctx, pipeline.dataset_id, None)


async def preview_context(
    session: AsyncSession,
    runtime: KnowledgeRuntime,
    settings: Settings,
    ctx: WorkspaceContext,
    request: ContextPreviewRequest,
) -> ContextPreviewResponse:
    """Validate a planning source and return exactly what the model would receive.

    No inference and no storage. With a ``requirement`` it runs the same policy gathering
    (workspace-scoped retrieval, credential redaction) and the same prompt builder as planning,
    so ``messages`` and ``prompt_sha256`` equal the first planning request for the same input
    and index state."""
    requirement = _requirement(request.requirement, settings) if request.requirement else None
    source = await _resolve_source(session, ctx, request.dataset_id, request.schema_source)
    notes = _policy_notes(request.policy_notes, settings)
    await _check_documents(session, ctx, request.document_ids)
    await session.commit()
    snapshot = source.snapshot
    messages: list[PreviewMessage] | None = None
    digest: str | None = None
    sent: list[dict[str, Any]] = []
    if requirement is not None and runtime.sessions is not None:
        data = PlannerInput(
            requirement=requirement,
            snapshot=snapshot,
            profile=source.profile,
            workspace_id=ctx.workspace_id,
            document_ids=request.document_ids,
            use_policies=request.use_policies,
            policy_notes=notes,
            directives=intelligence.explicit_directives(snapshot, requirement),
        )
        cfg = _config(settings)
        gathered = await gather_policy_sources(runtime.retriever, runtime.sessions, data, cfg)
        built = build_messages(data, gathered.sources, cfg)
        messages = [PreviewMessage(role=m.role, content=m.content) for m in built]
        digest = prompt_sha256(built)
        sent = [
            {"source_id": s.source_id, "origin": s.origin, "title": s.title[:255]}
            for s in gathered.sources
        ]
    return ContextPreviewResponse(
        messages=messages,
        prompt_sha256=digest,
        policy_sources=sent,
        source_kind=snapshot.kind,
        name=snapshot.name,
        row_count=snapshot.row_count,
        columns=[SchemaColumnOut(name=n, type=t, nullable=nl) for n, t, nl in snapshot.columns],
        schema_fingerprint=snapshot.fingerprint,
        dataset_context=prompts.dataset_block(
            snapshot, source.profile, settings.pipeline_prompt_max_columns
        ),
        disclosure=_disclosure(
            runtime,
            settings,
            source,
            notes=len(notes),
            use_policies=request.use_policies,
            document_ids=request.document_ids,
        ),
    )


# --------------------------------------------------------------------------------------------
# Data intelligence (M4.1)
# --------------------------------------------------------------------------------------------


async def source_intelligence(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    request: RecommendationsRequest,
) -> IntelligenceResponse:
    """Findings and objective-aware recommendations for a dataset or schema-only source. No
    model call; a dataset is analysed once per version and then served from its cache."""
    requirement = _requirement(request.requirement, settings) if request.requirement else ""
    source = await _resolve_source(session, ctx, request.dataset_id, request.schema_source)
    report, cached = await intelligence.source_report(
        session, storage, settings, ctx, source.snapshot, source.profile, source.dataset
    )
    rset = build_set(report, requirement, request.objective, request.target_column)
    return IntelligenceResponse(**rset.model_dump(), cached=cached)


async def dataset_intelligence(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    dataset_id: UUID,
    objective: Objective | None,
    target_column: str | None,
) -> IntelligenceResponse:
    return await source_intelligence(
        session,
        storage,
        settings,
        ctx,
        RecommendationsRequest(
            dataset_id=dataset_id, objective=objective, target_column=target_column
        ),
    )


# --------------------------------------------------------------------------------------------
# Hand-off to code generation (M4)
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CompilableSpec:
    """An immutable, authorised, validated spec version for the M4 compiler. Carries no data
    and needs no model: the compiler works from the spec alone."""

    pipeline_id: UUID
    version: int
    spec: PipelineSpec
    spec_hash: str
    source_kind: str
    requires_review: bool
    version_id: UUID


async def spec_for_compilation(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, version: int
) -> CompilableSpec:
    """Load a version for compilation: workspace-scoped (404 otherwise), ``valid`` only, and the
    stored document must still parse and hash to its recorded ``spec_hash`` (tamper/drift
    check). Reads no dataset rows or files and calls no LLM. ``requires_review`` is passed on:
    compiling is allowed, approval (M6) must refuse it until a reviewer clears it."""
    row = await _version_row(session, ctx, pipeline_id, version)
    if row is None:
        raise AppError("Version not found.", code="version_not_found", status_code=404)
    if row.status != "valid" or row.spec is None or row.spec_hash is None:
        raise AppError(
            "Only valid plan versions can be compiled.",
            code="version_not_valid",
            status_code=409,
        )
    spec = PipelineSpec.model_validate(row.spec)
    if spec.content_hash() != row.spec_hash:
        logger.error(
            "Stored spec hash mismatch",
            extra={"pipeline_id": str(pipeline_id), "version": version},
        )
        raise AppError(
            "This plan version failed its integrity check.",
            code="spec_integrity_error",
            status_code=409,
        )
    return CompilableSpec(
        pipeline_id=pipeline_id,
        version=version,
        spec=spec,
        spec_hash=row.spec_hash,
        source_kind=row.source_kind,
        requires_review=row.requires_review,
        version_id=row.id,
    )


async def list_pipelines(
    session: AsyncSession, ctx: WorkspaceContext, *, limit: int, offset: int
) -> PipelineListResponse:
    scope = Pipeline.workspace_id == ctx.workspace_id
    total = await session.scalar(select(func.count()).select_from(Pipeline).where(scope)) or 0
    rows = await session.scalars(
        select(Pipeline)
        .where(scope)
        .order_by(Pipeline.updated_at.desc(), Pipeline.id)
        .offset(offset)
        .limit(limit)
    )
    return PipelineListResponse(
        items=[_summary(p) for p in rows], total=int(total), limit=limit, offset=offset
    )


async def get_pipeline(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID
) -> PipelineDetailResponse:
    pipeline = await _pipeline_or_404(session, ctx, pipeline_id)
    latest = await _version_row(session, ctx, pipeline_id, pipeline.latest_version)
    return PipelineDetailResponse(
        pipeline=_summary(pipeline), latest=_version(latest) if latest else None
    )


async def list_versions(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID
) -> VersionListResponse:
    await _pipeline_or_404(session, ctx, pipeline_id)
    rows = list(
        await session.scalars(
            select(PipelineVersion)
            .where(
                PipelineVersion.workspace_id == ctx.workspace_id,
                PipelineVersion.pipeline_id == pipeline_id,
            )
            .order_by(PipelineVersion.version.desc())
        )
    )
    return VersionListResponse(items=[_version(r) for r in rows], total=len(rows))


async def get_version(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, version: int
) -> PipelineVersionResponse:
    await _pipeline_or_404(session, ctx, pipeline_id)
    row = await _version_row(session, ctx, pipeline_id, version)
    if row is None:
        raise AppError("Version not found.", code="version_not_found", status_code=404)
    return _version(row)
