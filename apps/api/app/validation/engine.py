"""M5 validation engine: requirement coverage, policy compliance, semantic analysis, synthetic
testing, target compatibility, impact analysis and the execution readiness gate.

``prepare`` + ``finish`` are pure and synchronous (call them from a worker thread); the async
PostgreSQL synthetic run happens in between (service layer). Reports are bound to the version,
spec hash, validator version, compiler version and a digest of the policy context.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any

from app.compiler.analysis import COMPILER_VERSION, TARGETS, Analysis, analyze
from app.intelligence import decisions
from app.intelligence.decisions import Directives
from app.pipelines.spec import PipelineSpec, PostgresOutput, SelectColumnsStep
from app.pipelines.validation import (
    DatasetSnapshot,
    constraint_regressions,
    mandatory_constraints,
    validate_spec,
)
from app.validation import VALIDATOR_VERSION, coverage, impact, semantic, synthetic
from app.validation.extract import extract
from app.validation.models import Constraint, CoverageItem, Issue

OUTCOMES = (
    "ready_for_approval",
    "review_required",
    "validation_failed",
    "insufficient_evidence",
    "unsupported",
)
_DESTRUCTIVE = {
    "filter_rows",
    "remove_duplicates",
    "validate_not_null",
    "validate_range",
    "validate_unique",
    "validate_allowed_values",
    "select_columns",
}
LIMITATIONS = [
    "Requirement and policy extraction is deterministic pattern matching over explicit phrases "
    "and schema column names; statements it cannot parse are reported as not verifiable, never "
    "as satisfied.",
    "Policy compliance covers only the cited excerpts and policy notes of this version, not an "
    "entire policy corpus, organisation or regulation.",
    "Synthetic tests use small generated fixtures and an independent reference oracle; they show "
    "the compiled code implements the plan, not that the plan matches business intent.",
    "PySpark is compile-only (no Spark runtime). PostgreSQL runs only with an isolated "
    "verification database (VALIDATION_SQL_URL).",
    "Readiness is not approval: human approval and real-data execution are M6.",
]


@dataclass
class ValidationInput:
    spec: PipelineSpec
    spec_hash_ok: bool
    version: int
    version_status: str
    requires_review: bool
    requirement: str
    instructions: list[str]  # revision instructions up to this version, oldest first
    clarification: list[str]  # resolved clarification answers (summary lines)
    planning: dict[str, Any]
    policy_notes: list[dict[str, Any]]
    dataset_snapshot: dict[str, Any]
    baseline_spec: dict[str, Any] | None
    snapshot: DatasetSnapshot


@dataclass
class Prepared:
    data: ValidationInput
    analysis: Analysis
    started: float
    fixtures: list[synthetic.Fixture] = field(default_factory=list)
    expected: dict[str, Any] = field(default_factory=dict)
    runs: list[synthetic.TargetRun] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def policy_context_hash(spec: PipelineSpec, notes: list[dict[str, Any]]) -> str:
    doc = {
        "references": [r.model_dump(mode="json") for r in spec.policy_references],
        "notes": notes,
        "quality": spec.quality.model_dump(mode="json"),
    }
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


def prepare(data: ValidationInput, *, run_synthetic: bool = True) -> Prepared:
    started = time.perf_counter()
    analysis = analyze(data.spec, "yaml")
    prepared = Prepared(data=data, analysis=analysis, started=started)
    structural_errors = [
        i for i in analysis.issues if i.severity == "error" and i.code != "compile_unsupported"
    ]
    if run_synthetic and not structural_errors:
        fixtures, expected, runs, issues = synthetic.run(data.spec)
        prepared.fixtures, prepared.expected, prepared.runs, prepared.issues = (
            fixtures,
            expected,
            runs,
            issues,
        )
    return prepared


# ------------------------------------------------------------------------- requirements


def _columns(data: ValidationInput) -> list[tuple[str, str]]:
    return [(c.name, str(c.type)) for c in data.spec.schema_.columns]


def requirement_constraints(data: ValidationInput) -> tuple[list[Constraint], list[Issue]]:
    cols = _columns(data)
    found: list[Constraint] = []
    issues: list[Issue] = []
    texts = [("requirement", data.requirement)] + [("instruction", t) for t in data.instructions]
    texts += [("clarification", t) for t in data.clarification]
    for source, text in texts:
        new = extract(text, cols, source=source)  # type: ignore[arg-type]
        _conflicts_within(new, issues)
        for c in new:  # a later instruction supersedes an earlier one on the same column
            if c.kind in {"drop_column", "keep_column"}:
                found = [
                    x
                    for x in found
                    if not (x.kind in {"drop_column", "keep_column"} and x.columns == c.columns)
                ]
            if c.kind == "cast":
                found = [x for x in found if not (x.kind == "cast" and x.columns == c.columns)]
            if c.kind == "failure_policy":
                found = [x for x in found if x.kind != "failure_policy"]
        found += new
    directives = Directives(
        **{
            k: v
            for k, v in _directives(data.planning).items()
            if k in {"drops", "retained", "rejected"}
        }
    )
    for col in directives.drops:
        if not any(x.kind == "drop_column" and x.columns == [col] for x in found):
            found.append(
                Constraint(
                    id=f"DEC-drop-{col}",
                    kind="drop_column",
                    columns=[col],
                    source="decision",
                    text=f"Accepted decision: remove {col}",
                )
            )
    for col in directives.retained:
        if not any(x.kind == "keep_column" and x.columns == [col] for x in found):
            found.append(
                Constraint(
                    id=f"DEC-keep-{col}",
                    kind="keep_column",
                    columns=[col],
                    source="decision",
                    text=f"Decision: keep {col}",
                )
            )
    for op, col in directives.rejected:
        found.append(
            Constraint(
                id=f"DEC-reject-{op}-{col}",
                kind="rejected_operation",
                columns=[col],
                params={"op": op},
                source="decision",
                text=f"Rejected recommendation: {op} on {col}",
            )
        )
    return found, issues


def _directives(planning: dict[str, Any]) -> dict[str, Any]:
    doc = planning.get("directives") or {}
    return {
        "drops": [str(c) for c in doc.get("drops", [])],
        "retained": [str(c) for c in doc.get("retained", [])],
        "rejected": [(str(op), str(col)) for op, col in doc.get("rejected", [])],
        "accepted_steps": list(doc.get("accepted_steps", [])),
    }


def _accepted_ids(planning: dict[str, Any]) -> set[str]:
    """Ids of accepted decision steps; the trace stores ids (older traces: step documents)."""
    return {
        str(s.get("id")) if isinstance(s, dict) else str(s)
        for s in _directives(planning)["accepted_steps"]
    }


def _conflicts_within(items: list[Constraint], issues: list[Issue]) -> None:
    by_col: dict[tuple[str, str], set[str]] = {}
    for c in items:
        for col in c.columns:
            if c.kind in {"drop_column", "keep_column"}:
                by_col.setdefault(("presence", col), set()).add(c.kind)
            if c.kind == "cast":
                by_col.setdefault(("cast", col), set()).add(str(c.params.get("type")))
    for (what, col), values in by_col.items():
        if len(values) > 1:
            issues.append(
                Issue(
                    layer="requirements",
                    severity="blocking",
                    code="contradictory_instructions",
                    message=f"The same instruction asks for conflicting {what} rules on "
                    f"{col}: {', '.join(sorted(values))}. Clarify which one applies.",
                    path=col,
                )
            )


# ------------------------------------------------------------------------- policies


def policy_constraints(data: ValidationInput) -> list[Constraint]:
    cols = _columns(data)
    out: list[Constraint] = []
    for ref in data.spec.policy_references:
        for text in (ref.requirement, ref.excerpt):
            for c in extract(text, cols, source="policy", source_ref=ref.source_id, policy=True):
                if c.kind == "unparsed" and not c.columns:
                    continue  # statements about nothing in this schema are out of scope
                if c.kind in {"drop_column", "keep_column"} and c.modality != "mandatory":
                    continue
                if not any(_same(c, x) for x in out):
                    out.append(c)
    for i, note in enumerate(data.policy_notes, start=1):
        text = f"{note.get('title', '')}. {note.get('text', '')}"
        for c in extract(text, cols, source="policy", source_ref=f"P{i}", policy=True):
            if c.kind == "unparsed" and not c.columns:
                continue
            if not any(_same(c, x) for x in out):
                out.append(c)
    return out


def _same(a: Constraint, b: Constraint) -> bool:
    return (a.kind, a.columns, a.params) == (b.kind, b.columns, b.params)


# ------------------------------------------------------------------------- assembly


def _traced(step_id: str, op: str, items: list[CoverageItem], data: ValidationInput) -> bool:
    if step_id.startswith("clarified_"):
        return True
    if any(step_id in r.applied_in_steps for r in data.spec.policy_references):
        return True
    accepted = _accepted_ids(data.planning)
    if step_id in accepted:
        return True
    return any(
        step_id in i.evidence and i.status in {"satisfied", "partially_satisfied"} for i in items
    )


def finish(prepared: Prepared, sql_run: synthetic.TargetRun | None) -> dict[str, Any]:
    data, analysis = prepared.data, prepared.analysis
    spec = data.spec
    issues: list[Issue] = list(prepared.issues)
    if not data.spec_hash_ok:
        issues.append(
            Issue(
                layer="integrity",
                severity="blocking",
                code="spec_hash_mismatch",
                message="The stored specification no longer matches its recorded hash.",
            )
        )
    for f in validate_spec(spec, data.snapshot, allowed_connections=_connections(spec)):
        if f.severity == "error":
            issues.append(
                Issue(
                    layer="structural",
                    severity="blocking",
                    code=f.code,
                    message=f.message,
                    path=f.path,
                )
            )
    plan = coverage.Plan(spec, analysis)

    # Requirements and decisions. Preservation rules are checked last: they need to know which
    # changes and row removals the other requirements, decisions and policies authorize.
    req_constraints, req_issues = requirement_constraints(data)
    issues += req_issues
    pol_constraints = policy_constraints(data)
    req_items = [coverage.check(c, plan) for c in req_constraints if c.kind not in _PRESERVE]
    pol_items = [coverage.check(c, plan) for c in pol_constraints if c.kind not in _PRESERVE]
    _authorize(plan, req_items + pol_items, data)
    req_items += [coverage.check(c, plan) for c in req_constraints if c.kind in _PRESERVE]
    pol_items += [coverage.check(c, plan) for c in pol_constraints if c.kind in _PRESERVE]
    raw = _directives(data.planning)
    by_id = {step.id: step for step in spec.steps}
    accepted_docs: list[dict[str, Any]] = []
    for item in raw["accepted_steps"]:
        if isinstance(item, dict):
            accepted_docs.append(item)
        elif str(item) in by_id:
            accepted_docs.append(by_id[str(item)].model_dump(mode="json"))
        else:
            issues.append(
                Issue(
                    layer="requirements",
                    severity="blocking",
                    code="decision_not_represented",
                    message=f"Accepted decision '{item}' is missing from the plan.",
                    path=str(item),
                )
            )
    directives = Directives(**{**raw, "accepted_steps": accepted_docs})
    for f in decisions.verify(spec, data.snapshot, directives):
        if f.severity == "error":
            issues.append(
                Issue(
                    layer="requirements",
                    severity="blocking",
                    code=f.code,
                    message=f.message,
                    path=f.path,
                )
            )
    for item in req_items:
        c = item.constraint
        if item.status == "violated":
            issues.append(
                Issue(
                    layer="requirements",
                    severity="blocking",
                    code=item.code or "requirement_violated",
                    message=f"{c.id}: {item.message}",
                    path=c.id,
                    suggestion=item.suggestion,
                    evidence={"text": c.text, "source": c.source},
                )
            )
        elif item.status in {"ambiguous", "not_verifiable"}:
            issues.append(
                Issue(
                    layer="requirements",
                    severity="review",
                    code=item.code or "requirement_unverified",
                    message=f"{c.id}: {item.message}",
                    path=c.id,
                    evidence={"text": c.text},
                )
            )
        elif item.status == "partially_satisfied":
            issues.append(
                Issue(
                    layer="requirements",
                    severity="review",
                    code=item.code or "partially_satisfied",
                    message=f"{c.id}: {item.message}",
                    path=c.id,
                    suggestion=item.suggestion,
                )
            )

    # Policies.
    for item in pol_items:
        c = item.constraint
        label = f"{c.source_ref} ({c.modality})"
        if item.status == "violated":
            severity = (
                "blocking"
                if c.modality == "mandatory"
                else "review"
                if c.modality in {"exception", "ambiguous"}
                else "warning"
            )
            conflict = next(
                (
                    r
                    for r in req_items
                    if r.status == "satisfied"
                    and set(r.constraint.columns) & set(c.columns)
                    and _opposed(r.constraint, c)
                ),
                None,
            )
            issues.append(
                Issue(
                    layer="policy",
                    severity=severity,
                    code="policy_conflict" if conflict else "policy_violated",
                    message=f"{label}: {item.message}"
                    + (
                        f" This conflicts with your requirement ({conflict.constraint.id}); "
                        "a person must decide which applies."
                        if conflict
                        else ""
                    ),
                    path=c.id,
                    suggestion=item.suggestion,
                    evidence={"text": c.text},
                )
            )
        elif item.status == "partially_satisfied":
            issues.append(
                Issue(
                    layer="policy",
                    severity="review" if c.modality == "mandatory" else "warning",
                    code=item.code or "policy_partially_satisfied",
                    message=f"{label}: {item.message}",
                    path=c.id,
                    suggestion=item.suggestion,
                    evidence={"text": c.text},
                )
            )
        elif item.status in {"not_verifiable", "ambiguous", "unsupported"}:
            issues.append(
                Issue(
                    layer="policy",
                    severity="review" if c.modality == "mandatory" else "info",
                    code="policy_unresolved",
                    message=f"{label}: statement could not be verified deterministically.",
                    path=c.id,
                    evidence={"text": c.text},
                )
            )
    for c in pol_constraints:
        if c.kind == "prohibited_column":
            for r in req_items:
                if r.constraint.kind == "keep_column" and r.constraint.columns == c.columns:
                    issues.append(
                        Issue(
                            layer="policy",
                            severity="blocking",
                            code="policy_conflict",
                            message=f"Your instruction keeps {c.columns[0]}, but {c.source_ref} "
                            "prohibits it in the output. Resolve the conflict explicitly.",
                            path=c.id,
                        )
                    )
    # Baseline (previously established policy-backed constraints).
    for f in constraint_regressions(mandatory_constraints(data.baseline_spec), spec):
        issues.append(
            Issue(
                layer="policy",
                severity="review" if data.requires_review else "blocking",
                code="weakened_constraint",
                message=f.message,
                path=f.path,
            )
        )
    if data.requires_review:
        issues.append(
            Issue(
                layer="policy",
                severity="review",
                code="requires_review",
                message="This version weakened a policy-backed constraint and is flagged "
                "for human review; it cannot be approved until reviewed.",
            )
        )

    # Semantics and traceability.
    issues += semantic.analyse(spec, analysis)
    all_items = req_items + pol_items
    issues += _inferred_scope(all_items)
    issues += _untraced_value_changes(plan, all_items)
    flagged_rows = {
        sid
        for i in all_items
        if i.status == "violated" and i.constraint.kind == "preserve_rows"
        for sid in i.evidence
    }
    for ctx in analysis.steps:
        if isinstance(ctx.step, SelectColumnsStep):
            dropped = set(ctx.before) - set(ctx.after)
            explained = {
                c
                for i in all_items
                if i.status == "satisfied"
                and i.constraint.kind in {"drop_column", "prohibited_column"}
                for c in i.constraint.columns
            }
            if (
                any(
                    i.status == "satisfied" and i.constraint.kind == "output_columns"
                    for i in all_items
                )
                or not dropped - explained
            ):
                continue
        if ctx.step.id in flagged_rows:
            continue  # already reported as an unauthorized row rejection
        if ctx.step.op in _DESTRUCTIVE and not _traced(ctx.step.id, ctx.step.op, all_items, data):
            what = (
                "removes columns"
                if isinstance(ctx.step, SelectColumnsStep)
                else "removes or rejects rows"
            )
            issues.append(
                Issue(
                    layer="semantic",
                    severity="review",
                    code="untraced_destructive_step",
                    path=f"steps.{ctx.step.id}",
                    message=f"{ctx.step.id} ({ctx.step.op}) {what}, but no requirement, "
                    "decision or cited policy asks for it.",
                    suggestion=f"Confirm or remove step {ctx.step.id}.",
                )
            )

    # Targets.
    targets: dict[str, list[str]] = {}
    for t in TARGETS:
        caps = analyze(spec, t)
        targets[t] = list(
            dict.fromkeys(f"{i.path}: {i.message}" for i in caps.issues if i.severity == "error")
        )
    runs = list(prepared.runs) + ([sql_run] if sql_run else [])
    for run in runs:
        if run.status == "failed":
            bad = [f for f in run.fixtures if f.get("passed") is False]
            issues.append(
                Issue(
                    layer="synthetic",
                    severity="blocking",
                    code="synthetic_test_failed",
                    message=f"{run.target}: generated code disagreed with the expected "
                    f"semantics on {len(bad)} fixture(s): "
                    + "; ".join(p for f in bad for p in f.get("problems", []))[:500],
                    evidence={"target": run.target},
                )
            )
    executed_ok = [r.target for r in runs if r.status == "passed"]
    if targets["pandas"] and targets["sql"]:
        reasons = list(dict.fromkeys(targets["pandas"] + targets["sql"]))
        issues.append(
            Issue(
                layer="targets",
                severity="blocking",
                code="no_executable_target",
                message="Neither executable target (pandas, sql) can compile this plan: "
                + " ".join(reasons)[:500],
                suggestion="Remove or change the unsupported operation; the compiler never "
                "approximates it.",
            )
        )

    # Outcome.
    blocking = [i for i in issues if i.severity == "blocking"]
    review = [i for i in issues if i.severity == "review"]
    if data.version_status == "unsupported" or all(targets[t] for t in TARGETS):
        outcome = "unsupported"
    elif data.version_status != "valid" or blocking:
        outcome = "validation_failed"
    elif not executed_ok:
        outcome = "insufficient_evidence"
    elif review:
        outcome = "review_required"
    else:
        outcome = "ready_for_approval"
    counts: dict[str, int] = {}
    for item in req_items:
        counts[item.status] = counts.get(item.status, 0) + 1
    pol_counts: dict[str, int] = {}
    for item in pol_items:
        pol_counts[item.status] = pol_counts.get(item.status, 0) + 1
    checks = {
        "structurally_valid": not any(i.layer in {"structural", "integrity"} for i in blocking),
        "requirements_satisfied": not any(
            i.layer == "requirements" and i.severity in {"blocking", "review"} for i in issues
        ),
        "policy_checks_passed": not any(
            i.layer == "policy" and i.severity in {"blocking", "review"} for i in issues
        ),
        "semantic_checks_passed": not any(
            i.layer == "semantic" and i.severity == "blocking" for i in issues
        ),
        "synthetic_tests_passed": bool(executed_ok) and not any(r.status == "failed" for r in runs),
        "ready_for_human_approval": outcome == "ready_for_approval",
    }
    return {
        "validator_version": VALIDATOR_VERSION,
        "compiler_version": COMPILER_VERSION,
        "spec_hash": spec.content_hash(),
        "policy_context_hash": policy_context_hash(spec, data.policy_notes),
        "outcome": outcome,
        "checks": checks,
        "summary": {
            "blocking": len(blocking),
            "review": len(review),
            "warnings": sum(1 for i in issues if i.severity == "warning"),
            "requirements": {"total": len(req_items), **counts},
            "policies": {"total": len(pol_items), **pol_counts},
        },
        "requirements": [i.model_dump(mode="json") for i in req_items],
        "policies": [i.model_dump(mode="json") for i in pol_items],
        "issues": [i.model_dump(mode="json") for i in issues],
        "synthetic": {
            "fixtures": [
                {"name": f.name, "purpose": f.purpose, "rows": len(f.rows)}
                for f in prepared.fixtures
            ],
            "runs": [
                {
                    "target": r.target,
                    "status": r.status,
                    "detail": r.detail,
                    "duration_ms": r.duration_ms,
                    "fixtures": _jsonable(r.fixtures),
                }
                for r in runs
            ],
            "oracle": "independent reference interpreter (app/validation/oracle.py)",
        },
        "targets": {
            t: {"compatible": not problems, "problems": problems} for t, problems in targets.items()
        },
        "impact": impact.assess(spec, analysis, data.dataset_snapshot, data.planning, targets),
        "metrics": {
            "duration_ms": round((time.perf_counter() - prepared.started) * 1000, 3),
            "model_calls": 0,
            "inference_tokens": 0,
        },
        "limitations": LIMITATIONS,
    }


_PRESERVE = {"preserve_values", "preserve_rows"}
_KIND_OPS = {
    "cast": "cast_types",
    "fill_missing": "handle_missing",
    "not_null": "validate_not_null",
    "range": "validate_range",
    "allowed_values": "validate_allowed_values",
    "unique": "validate_unique",
    "dedupe": "remove_duplicates",
    "filter": "filter_rows",
}


def _authorize(plan: coverage.Plan, items: list[CoverageItem], data: ValidationInput) -> None:
    """Record which value changes and row removals are backed by a requirement, decision or
    policy rule the plan satisfies (fully or partly), by accepted decisions, or by steps built
    from the user's clarification answers. A model citation alone authorizes nothing."""
    for item in items:
        if item.status not in {"satisfied", "partially_satisfied"}:
            continue
        c = item.constraint
        op = _KIND_OPS.get(c.kind)
        if op is None:
            continue
        for col in c.columns:
            plan.authorized.add((op, col))
            if c.kind in {"range", "filter", "allowed_values"}:
                # Comparing or validating a text column needs its conversion first.
                plan.authorized.add(("cast_types", col))
        for sid in item.evidence:
            plan.traced.setdefault(sid, set()).update(c.columns or {"*"})
    accepted = _accepted_ids(data.planning)
    inputs = [n for n, _ in plan.analysis.input_columns]
    for ctx in plan.analysis.steps:
        sid = ctx.step.id
        if sid in accepted or sid.startswith(("clarified_", "decided_")):
            plan.traced.setdefault(sid, set()).add("*")
            cols = coverage._step_columns(ctx.step)
            for col in inputs:
                if plan.alias(col, ctx.index) in cols:
                    plan.authorized.add((ctx.step.op, col))


def _inferred_scope(items: list[CoverageItem]) -> list[Issue]:
    """Preservation rules whose columns were inferred from names: a person confirms the scope,
    so such a rule is never certified on inference alone."""
    seen: dict[tuple[str, str], list[str]] = {}
    for i in items:
        c = i.constraint
        if c.kind == "preserve_values" and c.ambiguity and c.columns:
            seen.setdefault((c.source_ref or c.source, c.text), []).extend(c.columns)
    return [
        Issue(
            layer="policy" if ref.startswith(("P", "S")) else "requirements",
            severity="review",
            code="preservation_scope_inferred",
            message=f'"{text[:160]}" names no columns; {", ".join(cols)} were treated as the '
            "values to preserve because of their names. Confirm the scope.",
            path=ref,
            evidence={"columns": cols},
        )
        for (ref, text), cols in seen.items()
    ]


def _untraced_value_changes(plan: coverage.Plan, items: list[CoverageItem]) -> list[Issue]:
    """Type conversions and fills nobody asked for. Consequential (values, precision and
    nullability can change), so they need review even without a preservation rule; columns
    with a preservation rule are reported by that rule instead."""
    preserved = {
        col for i in items if i.constraint.kind == "preserve_values" for col in i.constraint.columns
    }
    issues: list[Issue] = []
    for col, _ in plan.analysis.input_columns:
        if col in preserved:
            continue
        for sid, op, why in coverage.value_changes(plan, col):
            if (op, col) in plan.authorized:
                continue
            issues.append(
                Issue(
                    layer="semantic",
                    severity="review",
                    code="untraced_value_change",
                    path=f"steps.{sid}",
                    message=f"{sid} {why}, but no requirement, decision or policy asks for it.",
                    suggestion=f"Confirm or remove the change to {col} in {sid}.",
                )
            )
    return issues


def _opposed(req: Constraint, pol: Constraint) -> bool:
    if {req.kind, pol.kind} == {"keep_column", "prohibited_column"}:
        return True
    return req.kind == pol.kind and req.params != pol.params


def _connections(spec: PipelineSpec) -> list[str]:
    return [spec.output.connection_id] if isinstance(spec.output, PostgresOutput) else []


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=synthetic.decimal_safe))
