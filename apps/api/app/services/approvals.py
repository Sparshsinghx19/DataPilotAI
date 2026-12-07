"""Runtime data binding, review resolutions and execution approvals (M6, docs/execution.md).

An approval is a human decision about one exact configuration. ``approve`` issues one only when
every deterministic precondition holds; ``check_approval`` re-establishes all of them at enqueue
time and again in the worker immediately before execution (``deep=True`` re-reads and re-hashes
the stored package and input file and re-compiles the spec). Nothing here can turn a blocking
finding or a mandatory policy violation into a pass: the only human input that affects
readiness is a recorded resolution of an allowlisted review finding, which the validator itself
evaluates (``app.validation.engine.RESOLVABLE``) and which makes earlier reports stale.

Approval semantics: valid until ``expires_at`` (``EXECUTION_APPROVAL_TTL_HOURS``) or revocation,
reusable for repeated runs of the same configuration while every binding still holds; anything
that changes (spec, artifact, report, validator/compiler version, policy context, dataset
content, membership) invalidates it without rewriting it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.compiler.analysis import COMPILER_VERSION
from app.core.config import Settings
from app.core.context import WRITER_ROLES, WorkspaceContext
from app.core.errors import AppError
from app.db.object_storage import ObjectStorage
from app.execution import bundle
from app.execution.sandbox import Limits, create_sandbox
from app.models.artifact import PipelineArtifact
from app.models.dataset import Dataset
from app.models.execution import PipelineApproval, PipelineReviewResolution
from app.models.identity import WorkspaceMember
from app.models.validation import PipelineValidationReport
from app.pipelines.quality import effective
from app.pipelines.spec import CsvSource, PipelineSpec
from app.services import artifacts, pipelines, validation
from app.validation import VALIDATOR_VERSION
from app.validation.engine import RESOLVABLE

logger = logging.getLogger(__name__)

MANAGED_TARGETS = frozenset({"pandas"})
_COMPATIBLE = {
    ("float", "integer"),
    ("decimal", "integer"),
    ("decimal", "float"),
    ("timestamp", "date"),
}
_RUNTIME_PARSED = {"date", "timestamp", "decimal", "integer", "float", "boolean"}


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _aware(value: datetime) -> datetime:
    # PostgreSQL returns aware datetimes; SQLite (unit tests) returns naive UTC values.
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _not_found(what: str) -> AppError:
    return AppError(f"{what} not found.", code="not_found", status_code=404)


# ------------------------------------------------------------------------------------ binding


def evaluate_binding(spec: PipelineSpec, dataset: Dataset, settings: Settings) -> dict[str, Any]:
    """Compare the plan's declared input schema with a dataset's profiled schema. Never maps or
    coerces: the runtime reads the declared columns, in order, by exact header."""
    expected: list[dict[str, Any]] = [
        {"name": c.name, "type": c.type, "nullable": c.nullable} for c in spec.schema_.columns
    ]
    findings: list[dict[str, str]] = []

    def finding(severity: str, code: str, message: str) -> None:
        findings.append({"severity": severity, "code": code, "message": message})

    source_kind = "dataset" if isinstance(spec.source, CsvSource) else "schema_only"
    if isinstance(spec.source, CsvSource) and spec.source.dataset_id != str(dataset.id):
        finding(
            "blocking",
            "dataset_plan_mismatch",
            "This plan was built for a different registered dataset. Bind the dataset it was "
            "planned from, or create a schema-only plan to run it on other data.",
        )
    actual: list[dict[str, Any]] = []
    try:
        snapshot, _ = pipelines.dataset_snapshot(dataset)
        actual = [{"name": n, "type": t, "nullable": nl} for n, t, nl in snapshot.columns]
    except AppError as exc:
        finding("blocking", "unsupported_dataset_schema", exc.message)
    names = [c["name"] for c in expected]
    actual_names = [c["name"] for c in actual]
    missing = [n for n in names if n not in actual_names]
    additional = [n for n in actual_names if n not in names]
    matched = [n for n in names if n in actual_names]
    if missing:
        finding("blocking", "missing_columns", f"Missing required columns: {', '.join(missing)}.")
    if additional:
        finding(
            "blocking",
            "additional_columns",
            f"The dataset has columns the plan does not declare: {', '.join(additional)}. The "
            "runtime reads exactly the declared columns; columns are never dropped or mapped "
            "automatically.",
        )
    order_matches = not missing and not additional and actual_names == names
    if not missing and not additional and not order_matches:
        finding(
            "blocking",
            "column_order",
            "The dataset's columns are in a different order than the declared schema.",
        )
    types: list[dict[str, str]] = []
    by_name = {c["name"]: c for c in actual}
    for col in expected:
        got = by_name.get(col["name"])
        if got is None:
            continue
        want, have = col["type"], got["type"]
        if want == have or want == "string" or (want, have) in _COMPATIBLE:
            status, message = "compatible", ""
        elif have == "string" and want in _RUNTIME_PARSED:
            status = "runtime_check"
            message = (
                f"Profiled as text; values are parsed as {want} at run time and unparseable "
                "records are rejected (never coerced)."
            )
        else:
            status = "incompatible"
            message = f"Declared {want}, but the dataset holds {have} values."
            finding("blocking", "incompatible_type", f"{col['name']}: {message}")
        if status == "compatible" and not col["nullable"] and got["nullable"]:
            message = "The declared schema says not nullable, but the dataset has missing values."
        types.append(
            {
                "column": col["name"],
                "expected": want,
                "actual": have,
                "status": status,
                "message": message,
            }
        )
    if dataset.file_size_bytes > settings.execution_max_input_bytes:
        finding("blocking", "input_too_large", "The dataset exceeds the execution input limit.")
    if (dataset.row_count or 0) > settings.execution_max_input_rows:
        finding("blocking", "too_many_rows", "The dataset exceeds the execution row limit.")
    if (dataset.column_count or 0) > settings.execution_max_input_columns:
        finding("blocking", "too_many_columns", "The dataset exceeds the execution column limit.")
    return {
        "dataset_id": str(dataset.id),
        "dataset_name": dataset.name,
        "dataset_checksum": dataset.checksum_sha256,
        "dataset_rows": dataset.row_count,
        "dataset_bytes": dataset.file_size_bytes,
        "source_kind": source_kind,
        "expected": expected,
        "actual": actual,
        "matched": matched,
        "missing": missing,
        "additional": additional,
        "order_matches": order_matches,
        "types": types,
        "findings": findings,
        "compatible": not any(f["severity"] == "blocking" for f in findings),
    }


async def _dataset(session: AsyncSession, workspace_id: UUID, dataset_id: UUID) -> Dataset:
    row = await session.scalar(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.workspace_id == workspace_id)
    )
    if row is None:
        raise _not_found("Dataset")
    return row


async def binding_preview(
    session: AsyncSession,
    settings: Settings,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    version: int,
    dataset_id: UUID,
) -> dict[str, Any]:
    compilable = await pipelines.spec_for_compilation(session, ctx, pipeline_id, version)
    dataset = await _dataset(session, ctx.workspace_id, dataset_id)
    return evaluate_binding(compilable.spec, dataset, settings)


async def file_sha256(storage: ObjectStorage, key: str) -> str:
    async with storage.open_local(key) as path:
        return await asyncio.to_thread(_hash_file, path)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


# -------------------------------------------------------------------------------- resolutions


async def _current_report(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, version: int
) -> tuple[PipelineValidationReport | None, dict[str, Any] | None]:
    try:
        body = await validation.latest_report(session, ctx, pipeline_id, version)
    except AppError as exc:
        if exc.code == "validation_not_found":
            return None, None
        raise
    row = await session.get(PipelineValidationReport, body["id"])
    return row, body


async def resolve_finding(
    session: AsyncSession,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    version: int,
    fp: str,
    note: str,
) -> dict[str, Any]:
    """Record a reviewer's confirmation of one allowlisted review finding of the current report.
    The finding stays visible; the validator treats it as resolved on the next validation."""
    await pipelines.spec_for_compilation(session, ctx, pipeline_id, version)
    report_row, body = await _current_report(session, ctx, pipeline_id, version)
    if report_row is None or body is None or body["stale"]:
        raise AppError(
            "Run validation for this version first; findings are resolved on a current report.",
            code="validation_required",
            status_code=409,
        )
    issue = next((i for i in body["report"].get("issues", []) if i.get("fingerprint") == fp), None)
    if issue is None:
        raise _not_found("Finding")
    if issue.get("severity") != "review" or issue.get("code") not in RESOLVABLE:
        raise AppError(
            "This finding cannot be resolved by confirmation. Blocking findings, policy "
            "violations, unresolved policies and weakened constraints require a plan revision.",
            code="finding_not_resolvable",
            status_code=409,
        )
    existing = await session.scalar(
        select(PipelineReviewResolution).where(
            PipelineReviewResolution.workspace_id == ctx.workspace_id,
            PipelineReviewResolution.pipeline_version_id == report_row.pipeline_version_id,
            PipelineReviewResolution.fingerprint == fp,
        )
    )
    if existing is None:
        existing = PipelineReviewResolution(
            workspace_id=ctx.workspace_id,
            pipeline_id=pipeline_id,
            pipeline_version_id=report_row.pipeline_version_id,
            version=version,
            validation_report_id=report_row.id,
            code=issue["code"],
            path=str(issue.get("path") or "")[:255],
            fingerprint=fp,
            evidence={"message": issue.get("message"), "evidence": issue.get("evidence", {})},
            decision="confirmed",
            note=note,
            reviewer_user_id=ctx.user_id,
        )
        session.add(existing)
        await session.commit()
        await session.refresh(existing)
        logger.info(
            "review finding resolved",
            extra={"pipeline_id": str(pipeline_id), "version": version, "code": issue["code"]},
        )
    return _resolution(existing)


def _resolution(row: PipelineReviewResolution) -> dict[str, Any]:
    return {
        "id": row.id,
        "version": row.version,
        "code": row.code,
        "path": row.path,
        "fingerprint": row.fingerprint,
        "decision": row.decision,
        "note": row.note,
        "evidence": row.evidence,
        "reviewer_user_id": row.reviewer_user_id,
        "validation_report_id": row.validation_report_id,
        "created_at": row.created_at,
    }


async def list_resolutions(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, version: int
) -> list[dict[str, Any]]:
    row = await pipelines._version_row(session, ctx, pipeline_id, version)
    if row is None:
        raise _not_found("Pipeline version")
    rows = await session.scalars(
        select(PipelineReviewResolution)
        .where(
            PipelineReviewResolution.workspace_id == ctx.workspace_id,
            PipelineReviewResolution.pipeline_version_id == row.id,
        )
        .order_by(PipelineReviewResolution.created_at)
    )
    return [_resolution(r) for r in rows]


# ---------------------------------------------------------------------------------- approvals


@dataclass
class Verified:
    """What a deep check established (used by the worker)."""

    spec: PipelineSpec
    files: dict[str, str]
    dataset: Dataset
    artifact: PipelineArtifact


def readiness_reasons(body: dict[str, Any] | None, target: str) -> list[str]:
    if body is None:
        return ["advanced validation has not been run for this version"]
    reasons: list[str] = []
    if body["stale"]:
        reasons.append("the validation report is stale (" + ", ".join(body["stale_reasons"]) + ")")
    if body["outcome"] != "ready_for_approval":
        reasons.append(f"the validation outcome is {body['outcome']}, not ready_for_approval")
    report = body["report"]
    if not (report.get("targets", {}).get(target) or {}).get("compatible"):
        reasons.append(f"the {target} target cannot compile this plan")
    runs = {r.get("target"): r for r in report.get("synthetic", {}).get("runs", [])}
    if (runs.get(target) or {}).get("status") != "passed":
        reasons.append(f"synthetic tests did not pass on the {target} target")
    return reasons


async def check_approval(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    approval: PipelineApproval,
    *,
    user_id: UUID | None,
    deep: bool = False,
) -> tuple[list[str], Verified | None]:
    """Every reason this approval cannot authorize a run *now* (empty list: it can). ``deep``
    also re-verifies the stored package, recompiles the spec and re-hashes the input file."""
    reasons: list[str] = []
    now = datetime.now(UTC)
    if approval.revoked_at is not None:
        reasons.append("the approval was revoked")
    if _aware(approval.expires_at) <= now:
        reasons.append("the approval has expired")
    role = None
    if user_id is not None:
        role = await session.scalar(
            select(WorkspaceMember.role).where(
                WorkspaceMember.workspace_id == approval.workspace_id,
                WorkspaceMember.user_id == user_id,
            )
        )
    if role not in WRITER_ROLES:
        reasons.append("the requesting user is no longer allowed to run pipelines here")
        return reasons, None
    ctx = WorkspaceContext(workspace_id=approval.workspace_id, user_id=user_id, role=role)  # type: ignore[arg-type]
    try:
        compilable = await pipelines.spec_for_compilation(
            session, ctx, approval.pipeline_id, approval.version
        )
    except AppError:
        reasons.append("the plan version is no longer valid or available")
        return reasons, None
    if compilable.spec_hash != approval.spec_hash:
        reasons.append("the specification hash changed")
    if compilable.requires_review:
        reasons.append("the plan version requires review")
    if approval.compiler_version != COMPILER_VERSION:
        reasons.append("the compiler was upgraded since approval")
    if approval.validator_version != VALIDATOR_VERSION:
        reasons.append("the validator was upgraded since approval")
    report_row, body = await _current_report(session, ctx, approval.pipeline_id, approval.version)
    if report_row is None or report_row.id != approval.validation_report_id:
        reasons.append("the approved validation report is no longer the current report")
    elif _sha256_json(report_row.report) != approval.report_sha256:
        reasons.append("the validation report failed its integrity check")
    if body is not None and body["policy_context_hash"] != approval.policy_context_hash:
        reasons.append("the policy context changed")
    reasons += readiness_reasons(body, approval.target)
    artifact = (
        await session.get(PipelineArtifact, approval.artifact_id) if approval.artifact_id else None
    )
    if (
        artifact is None
        or artifact.workspace_id != approval.workspace_id
        or artifact.package_sha256 != approval.package_sha256
        or artifact.requires_review
    ):
        reasons.append("the approved artifact is missing or changed")
        artifact = None
    dataset = (
        await session.scalar(
            select(Dataset).where(
                Dataset.id == approval.dataset_id, Dataset.workspace_id == approval.workspace_id
            )
        )
        if approval.dataset_id
        else None
    )
    if dataset is None:
        reasons.append("the bound input dataset was deleted")
    elif dataset.checksum_sha256 != approval.dataset_checksum:
        reasons.append("the bound input dataset changed")
    else:
        binding = evaluate_binding(compilable.spec, dataset, settings)
        if not binding["compatible"]:
            reasons.append("the input dataset is no longer compatible with the plan")
    if reasons or not deep or artifact is None or dataset is None:
        return list(dict.fromkeys(reasons)), None
    try:
        files = bundle.verify_package(
            await artifacts._package_bytes(storage, artifact),
            bundle.Expected(
                package_sha256=approval.package_sha256,
                spec_hash=approval.spec_hash,
                target=approval.target,
                compiler_version=approval.compiler_version,
                files=list(artifact.files),
            ),
        )
        await asyncio.to_thread(
            bundle.verify_against_spec,
            files,
            compilable.spec,
            approval.target,
            artifacts._provenance(compilable),
        )
    except (bundle.BundleError, AppError) as exc:
        message = exc.message if isinstance(exc, AppError) else str(exc)
        return [f"artifact verification failed: {message}"], None
    if await file_sha256(storage, dataset.storage_key) != approval.dataset_checksum:
        return ["the stored input file does not match its recorded checksum"], None
    return [], Verified(spec=compilable.spec, files=files, dataset=dataset, artifact=artifact)


async def approve(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    version: int,
    *,
    target: str,
    dataset_id: UUID,
) -> dict[str, Any]:
    if target not in MANAGED_TARGETS:
        raise AppError(
            f"Managed execution is not available for the {target} target. Download the "
            "package and run it in your own environment (docs/execution.md), or choose pandas.",
            code="managed_execution_unsupported",
            status_code=422,
        )
    sandbox = create_sandbox(settings)
    reason = (
        "Managed execution is not available on this deployment (no isolated container "
        "runner). Download the package to run it on your own infrastructure."
        if sandbox is None
        else await asyncio.to_thread(sandbox.check)
    )
    if reason:
        raise AppError(
            f"Managed execution is unavailable: {reason}",
            code="execution_unavailable",
            status_code=503,
        )
    compilable = await pipelines.spec_for_compilation(session, ctx, pipeline_id, version)
    if compilable.requires_review:
        raise AppError(
            "This version requires review (a revision weakened a policy-backed constraint); "
            "it can never be approved. Revise the plan.",
            code="review_required",
            status_code=409,
        )
    report_row, body = await _current_report(session, ctx, pipeline_id, version)
    reasons = readiness_reasons(body, target)
    if reasons or report_row is None or body is None:
        raise AppError(
            "This version is not ready for approval: " + "; ".join(reasons) + ".",
            code="not_ready_for_approval",
            status_code=409,
        )
    dataset = await _dataset(session, ctx.workspace_id, dataset_id)
    binding = evaluate_binding(compilable.spec, dataset, settings)
    if not binding["compatible"]:
        raise AppError(
            "The input dataset is not compatible with this plan: "
            + " ".join(f["message"] for f in binding["findings"] if f["severity"] == "blocking"),
            code="binding_incompatible",
            status_code=409,
        )
    detail, _ = await artifacts.compile_version(
        session, storage, settings, ctx, pipeline_id, version, target
    )
    artifact = await session.get(PipelineArtifact, detail.id)
    if artifact is None:  # pragma: no cover - just compiled
        raise _not_found("Artifact")
    try:
        files = bundle.verify_package(
            await artifacts._package_bytes(storage, artifact),
            bundle.Expected(
                package_sha256=artifact.package_sha256,
                spec_hash=compilable.spec_hash,
                target=target,
                compiler_version=COMPILER_VERSION,
                files=list(artifact.files),
            ),
        )
        await asyncio.to_thread(
            bundle.verify_against_spec,
            files,
            compilable.spec,
            target,
            artifacts._provenance(compilable),
        )
    except bundle.BundleError as exc:
        raise AppError(
            f"The compiled artifact failed verification: {exc}",
            code="artifact_integrity_error",
            status_code=409,
        ) from None
    if await file_sha256(storage, dataset.storage_key) != dataset.checksum_sha256:
        raise AppError(
            "The stored dataset file does not match its recorded checksum.",
            code="dataset_integrity_error",
            status_code=409,
        )
    row = PipelineApproval(
        workspace_id=ctx.workspace_id,
        pipeline_id=pipeline_id,
        pipeline_version_id=compilable.version_id,
        version=version,
        target=target,
        spec_hash=compilable.spec_hash,
        artifact_id=artifact.id,
        package_sha256=artifact.package_sha256,
        compiler_version=COMPILER_VERSION,
        validator_version=VALIDATOR_VERSION,
        validation_report_id=report_row.id,
        report_sha256=_sha256_json(report_row.report),
        policy_context_hash=body["policy_context_hash"],
        dataset_id=dataset.id,
        dataset_checksum=dataset.checksum_sha256,
        binding=binding,
        limits=Limits.from_settings(settings).as_dict(),
        failure_policy=effective(compilable.spec.quality).runtime_literal(),
        approved_by_user_id=ctx.user_id,
        expires_at=datetime.now(UTC) + timedelta(hours=settings.execution_approval_ttl_hours),
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    logger.info(
        "execution approved",
        extra={"approval_id": str(row.id), "pipeline_id": str(pipeline_id), "version": version},
    )
    return await approval_body(session, storage, settings, row)


async def approval_body(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    row: PipelineApproval,
    *,
    user_id: UUID | None = None,
) -> dict[str, Any]:
    reasons, _ = await check_approval(
        session, storage, settings, row, user_id=user_id or row.approved_by_user_id
    )
    if row.revoked_at is not None:
        state = "revoked"
    elif _aware(row.expires_at) <= datetime.now(UTC):
        state = "expired"
    else:
        state = "valid" if not reasons else "invalid"
    return {
        "id": row.id,
        "pipeline_id": row.pipeline_id,
        "version": row.version,
        "target": row.target,
        "state": state,
        "invalid_reasons": reasons,
        "spec_hash": row.spec_hash,
        "artifact_id": row.artifact_id,
        "package_sha256": row.package_sha256,
        "compiler_version": row.compiler_version,
        "validator_version": row.validator_version,
        "validation_report_id": row.validation_report_id,
        "report_sha256": row.report_sha256,
        "policy_context_hash": row.policy_context_hash,
        "dataset_id": row.dataset_id,
        "dataset_checksum": row.dataset_checksum,
        "binding": row.binding,
        "limits": row.limits,
        "failure_policy": row.failure_policy,
        "approved_by_user_id": row.approved_by_user_id,
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "revoked_at": row.revoked_at,
        "revoked_by_user_id": row.revoked_by_user_id,
        "revocation_reason": row.revocation_reason,
    }


async def approval_or_404(
    session: AsyncSession, ctx: WorkspaceContext, approval_id: UUID
) -> PipelineApproval:
    row = await session.scalar(
        select(PipelineApproval).where(
            PipelineApproval.id == approval_id,
            PipelineApproval.workspace_id == ctx.workspace_id,
        )
    )
    if row is None:
        raise _not_found("Approval")
    return row


async def list_approvals(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    version: int,
) -> list[dict[str, Any]]:
    version_row = await pipelines._version_row(session, ctx, pipeline_id, version)
    if version_row is None:
        raise _not_found("Pipeline version")
    rows = await session.scalars(
        select(PipelineApproval)
        .where(
            PipelineApproval.workspace_id == ctx.workspace_id,
            PipelineApproval.pipeline_version_id == version_row.id,
        )
        .order_by(PipelineApproval.created_at.desc())
        .limit(20)
    )
    return [await approval_body(session, storage, settings, r, user_id=ctx.user_id) for r in rows]


async def revoke(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    approval_id: UUID,
    reason: str,
) -> dict[str, Any]:
    row = await approval_or_404(session, ctx, approval_id)
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        row.revoked_by_user_id = ctx.user_id
        row.revocation_reason = reason
        await session.commit()
        await session.refresh(row)
        logger.info("execution approval revoked", extra={"approval_id": str(row.id)})
    return await approval_body(session, storage, settings, row, user_id=ctx.user_id)
