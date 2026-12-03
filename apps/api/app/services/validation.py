"""Validation and readiness use cases (Milestone 5).

Workspace-scoped; only valid, hash-verified versions are validated (``spec_for_compilation``).
CPU work and the sandboxed synthetic runs (M6) happen in a worker thread behind a bounded,
non-blocking semaphore (503 ``validation_busy`` when saturated), never on the event loop. No
model call is made. Reports are immutable and bound to the spec hash, validator version,
compiler version and policy-context digest; a report whose bindings differ from the current
state is returned with ``stale: true`` and never counts as ready.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from functools import partial
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.compiler.analysis import COMPILER_VERSION, snapshot_of
from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.execution.sandbox import Limits, create_sandbox
from app.models.artifact import PipelineArtifact
from app.models.execution import PipelineReviewResolution
from app.models.pipeline import PipelineVersion
from app.models.validation import PipelineValidationReport
from app.pipelines.clarify import DECISION_REJECTED
from app.services import pipelines
from app.validation import VALIDATOR_VERSION, engine, synthetic

logger = logging.getLogger(__name__)
_SEMAPHORES: dict[int, threading.BoundedSemaphore] = {}
_LOCK = threading.Lock()


def _semaphore(size: int) -> threading.BoundedSemaphore:
    with _LOCK:
        if size not in _SEMAPHORES:
            _SEMAPHORES[size] = threading.BoundedSemaphore(size)
        return _SEMAPHORES[size]


def clarification_texts(assumptions: list[str]) -> list[str]:
    """The user's clarification answers as requirement text. A rejected recommendation is a
    ``rejected_operation`` directive, never a requirement: its summary ("Rejected: Enforce
    Discount between 0 and 1 (kept as is).") must not be extracted as a range rule."""
    out: list[str] = []
    for a in assumptions:
        if not a.startswith(("Your choice:", "Your instruction:")):
            continue
        text = a.split(":", 1)[1].strip()
        if not text.startswith(DECISION_REJECTED):
            out.append(text)
    return out


async def _history(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, upto: int
) -> list[PipelineVersion]:
    rows = await session.scalars(
        select(PipelineVersion)
        .where(
            PipelineVersion.workspace_id == ctx.workspace_id,
            PipelineVersion.pipeline_id == pipeline_id,
            PipelineVersion.version <= upto,
        )
        .order_by(PipelineVersion.version)
    )
    return list(rows)


def _bindings(row: PipelineValidationReport, current: dict[str, str]) -> list[str]:
    reasons = []
    for key, label in (
        ("spec_hash", "the specification changed"),
        ("validator_version", "the validator was upgraded"),
        ("compiler_version", "the compiler was upgraded"),
        ("policy_context_hash", "the policy context changed"),
    ):
        if getattr(row, key) != current[key]:
            reasons.append(label)
    return reasons


def _response(
    row: PipelineValidationReport, current: dict[str, str], cached: bool
) -> dict[str, Any]:
    stale = _bindings(row, current)
    return {
        "id": row.id,
        "pipeline_id": row.pipeline_id,
        "version": row.version,
        "outcome": row.outcome,
        "ready": row.outcome == "ready_for_approval" and not stale,
        "stale": bool(stale),
        "stale_reasons": stale,
        "cached": cached,
        "spec_hash": row.spec_hash,
        "validator_version": row.validator_version,
        "compiler_version": row.compiler_version,
        "policy_context_hash": row.policy_context_hash,
        "created_at": row.created_at,
        "report": row.report,
    }


async def _current(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, version: int
) -> tuple[pipelines.CompilableSpec, PipelineVersion, dict[str, str]]:
    compilable = await pipelines.spec_for_compilation(session, ctx, pipeline_id, version)
    row = await pipelines._version_row(session, ctx, pipeline_id, version)
    assert row is not None  # noqa: S101 - spec_for_compilation found it
    resolutions = await resolutions_for(session, ctx, row.id)
    current = {
        "spec_hash": compilable.spec_hash,
        "validator_version": VALIDATOR_VERSION,
        "compiler_version": COMPILER_VERSION,
        "policy_context_hash": engine.policy_context_hash(
            compilable.spec, row.policy_notes or [], list(resolutions)
        ),
    }
    return compilable, row, current


async def resolutions_for(
    session: AsyncSession, ctx: WorkspaceContext, version_id: UUID
) -> dict[str, dict[str, Any]]:
    """Reviewer resolutions recorded for a version (fingerprint -> audit record, M6)."""
    rows = await session.scalars(
        select(PipelineReviewResolution)
        .where(
            PipelineReviewResolution.workspace_id == ctx.workspace_id,
            PipelineReviewResolution.pipeline_version_id == version_id,
        )
        .order_by(PipelineReviewResolution.created_at)
    )
    return {
        r.fingerprint: {
            "id": str(r.id),
            "code": r.code,
            "reviewer_user_id": str(r.reviewer_user_id) if r.reviewer_user_id else None,
            "note": r.note,
            "decided_at": r.created_at.isoformat(),
        }
        for r in rows
    }


async def validate_version(
    session: AsyncSession,
    settings: Settings,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    version: int,
    *,
    refresh: bool = False,
) -> tuple[dict[str, Any], bool]:
    compilable, row, current = await _current(session, ctx, pipeline_id, version)
    if not refresh:
        existing = await session.scalar(
            select(PipelineValidationReport)
            .where(
                PipelineValidationReport.workspace_id == ctx.workspace_id,
                PipelineValidationReport.pipeline_version_id == row.id,
            )
            .order_by(PipelineValidationReport.created_at.desc())
            .limit(1)
        )
        if existing is not None and not _bindings(existing, current):
            return _response(existing, current, cached=True), False
    history = await _history(session, ctx, pipeline_id, version)
    baseline = (
        await pipelines._constraint_baseline(session, ctx, pipeline_id, history[-2])
        if len(history) > 1
        else None
    )
    artifacts = list(
        await session.scalars(
            select(PipelineArtifact).where(
                PipelineArtifact.workspace_id == ctx.workspace_id,
                PipelineArtifact.pipeline_version_id == row.id,
            )
        )
    )
    spec = compilable.spec
    data = engine.ValidationInput(
        spec=spec,
        spec_hash_ok=True,  # spec_for_compilation re-hashed the stored document
        version=version,
        version_status=row.status,
        requires_review=row.requires_review,
        requirement=row.requirement,
        instructions=[v.revision_instruction for v in history if v.revision_instruction],
        clarification=clarification_texts(spec.assumptions),
        planning=row.planning or {},
        policy_notes=list(row.policy_notes or []),
        dataset_snapshot={**(row.dataset_snapshot or {}), "kind": row.source_kind},
        baseline_spec=baseline.spec
        if baseline is not None and baseline.version < version
        else None,
        snapshot=snapshot_of(spec),
        resolutions=await resolutions_for(session, ctx, row.id),
        revision_instruction=row.revision_instruction,
    )
    await session.commit()  # no transaction held during the bounded validation work
    gate = _semaphore(settings.validation_max_concurrent)
    if not gate.acquire(blocking=False):
        raise AppError(
            "Validation capacity is busy; try again shortly.",
            code="validation_busy",
            status_code=503,
        )
    try:
        prepared = await asyncio.to_thread(
            partial(
                engine.prepare,
                data,
                sandbox=create_sandbox(settings),
                limits=Limits.from_settings(settings),
            )
        )
        sql_run = None
        if prepared.fixtures:
            dsn = (
                settings.validation_sql_url.get_secret_value()
                if settings.validation_sql_url
                else None
            )
            try:
                sql_run = await asyncio.wait_for(
                    synthetic.run_sql(spec, prepared.fixtures, prepared.expected, dsn), timeout=120
                )
            except (TimeoutError, OSError) as exc:
                sql_run = synthetic.TargetRun(
                    "sql",
                    "unavailable",
                    f"verification database unreachable ({type(exc).__name__})",
                )
        report = await asyncio.to_thread(engine.finish, prepared, sql_run)
    finally:
        gate.release()
    report["version"] = version
    report["artifacts"] = [
        {
            "target": a.target,
            "compiler_version": a.compiler_version,
            "package_sha256": a.package_sha256,
            "covered": a.spec_hash == compilable.spec_hash
            and a.compiler_version == COMPILER_VERSION,
        }
        for a in artifacts
    ]
    saved = PipelineValidationReport(
        workspace_id=ctx.workspace_id,
        pipeline_id=pipeline_id,
        pipeline_version_id=row.id,
        version=version,
        spec_hash=compilable.spec_hash,
        validator_version=VALIDATOR_VERSION,
        compiler_version=COMPILER_VERSION,
        policy_context_hash=current["policy_context_hash"],
        outcome=report["outcome"],
        report=report,
        created_by_user_id=ctx.user_id,
    )
    session.add(saved)
    await session.commit()
    logger.info(
        "Pipeline validated",
        extra={
            "pipeline_id": str(pipeline_id),
            "version": version,
            "outcome": report["outcome"],
            "duration_ms": report["metrics"]["duration_ms"],
        },
    )
    return _response(saved, current, cached=False), True


async def latest_report(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, version: int
) -> dict[str, Any]:
    _, row, current = await _current(session, ctx, pipeline_id, version)
    existing = await session.scalar(
        select(PipelineValidationReport)
        .where(
            PipelineValidationReport.workspace_id == ctx.workspace_id,
            PipelineValidationReport.pipeline_version_id == row.id,
        )
        .order_by(PipelineValidationReport.created_at.desc())
        .limit(1)
    )
    if existing is None:
        raise AppError(
            "This version has not been validated yet.", code="validation_not_found", status_code=404
        )
    return _response(existing, current, cached=True)


async def history(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID
) -> list[dict[str, Any]]:
    await pipelines._pipeline_or_404(session, ctx, pipeline_id)
    rows = await session.scalars(
        select(PipelineValidationReport)
        .where(
            PipelineValidationReport.workspace_id == ctx.workspace_id,
            PipelineValidationReport.pipeline_id == pipeline_id,
        )
        .order_by(PipelineValidationReport.created_at.desc())
        .limit(100)
    )
    versions = {
        v.id: v.spec_hash
        for v in await session.scalars(
            select(PipelineVersion).where(
                PipelineVersion.workspace_id == ctx.workspace_id,
                PipelineVersion.pipeline_id == pipeline_id,
            )
        )
    }
    return [
        {
            "id": r.id,
            "version": r.version,
            "outcome": r.outcome,
            "created_at": r.created_at,
            "validator_version": r.validator_version,
            "compiler_version": r.compiler_version,
            "stale": versions.get(r.pipeline_version_id) != r.spec_hash
            or r.validator_version != VALIDATOR_VERSION
            or r.compiler_version != COMPILER_VERSION,
            "summary": r.report.get("summary", {}),
        }
        for r in rows
    ]
