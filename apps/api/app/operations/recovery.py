"""Retry eligibility and user-requested retries (docs/operations.md §Recovery).

Four different things, never confused:

* **infrastructure retry** — the worker re-queues the *same* execution after a transient
  infrastructure error (Docker/Redis/storage unavailable), with exponential backoff and jitter,
  up to ``EXECUTION_MAX_ATTEMPTS`` (``attempts`` counts them);
* **user retry** — a person starts a *new* execution (``trigger='retry'``,
  ``retry_of_execution_id``) of the same approval, through the normal execution service;
* **scheduled occurrence** — a new run created by a schedule;
* **new execution** — any other run.

A user retry is offered only when the failure could plausibly differ on a re-run with the same
approved configuration and input (infrastructure or interrupted runs). Deterministic failures
(the data, the plan, the limits) recur on unchanged input and need a fix, a new version or a new
approval instead; the reason is always stated.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.db.object_storage import ObjectStorage
from app.execution import states
from app.models.execution import PipelineExecution
from app.services import approvals, executions

RETRYABLE: dict[str, str] = {
    "infrastructure_unavailable": (
        "The execution infrastructure was unavailable; a new run may succeed once it is back."
    ),
    "internal_error": "The run stopped because of an internal error unrelated to the data.",
    "sandbox_error": "The sandbox failed to start or exited unexpectedly.",
    "storage_quota_exceeded": (
        "Results could not be saved within the storage limit; free storage first."
    ),
    "cancelled": "The run was cancelled; it can be started again with the same approval.",
    "execution_unavailable": "Managed execution was unavailable when the run started.",
}
NOT_RETRYABLE: dict[str, str] = {
    "approval_invalid": "The approval is no longer valid. Re-validate if needed and approve again.",
    "input_integrity_error": (
        "The input file no longer matches the approved checksum. Approve the current input."
    ),
    "input_too_large": "The input exceeds the approved limits; it would fail again.",
    "input_rejected": "The input could not be read as declared; fix the data or revise the plan.",
    "failure_policy_triggered": (
        "The plan's failure policy stopped the run; the same input would fail again. Fix "
        "the data or revise the plan's policy (new version and approval)."
    ),
    "pipeline_failed": "The pipeline failed deterministically on this input.",
    "pipeline_crashed": (
        "The generated pipeline exited unexpectedly on this input; investigate before re-running."
    ),
    "review_required": "This version requires review and can never run.",
    "output_contract_violation": (
        "The output did not match the approved plan; investigate before re-running."
    ),
    "output_too_large": "The output exceeds the approved limit; it would fail again.",
    "output_missing": "The pipeline produced no output file; investigate before re-running.",
    "timeout": (
        "The run exceeded its approved time limit; limits change only through "
        "configuration and a new approval."
    ),
    "out_of_memory": (
        "The run exceeded its approved memory limit; limits change only through "
        "configuration and a new approval."
    ),
}


async def _row(
    session: AsyncSession, ctx: WorkspaceContext, execution_id: UUID
) -> PipelineExecution:
    row = await session.scalar(
        select(PipelineExecution).where(
            PipelineExecution.id == execution_id, PipelineExecution.workspace_id == ctx.workspace_id
        )
    )
    if row is None:
        raise AppError("Execution not found.", code="not_found", status_code=404)
    return row


async def attempts_chain(
    session: AsyncSession, ctx: WorkspaceContext, row: PipelineExecution
) -> list[dict[str, Any]]:
    """The original run and every user retry of it (bounded), oldest first."""
    root = row
    for _ in range(20):
        if root.retry_of_execution_id is None:
            break
        parent = await session.get(PipelineExecution, root.retry_of_execution_id)
        if parent is None or parent.workspace_id != ctx.workspace_id:
            break
        root = parent
    chain = [root]
    frontier = [root.id]
    for _ in range(20):
        children = list(
            await session.scalars(
                select(PipelineExecution)
                .where(
                    PipelineExecution.workspace_id == ctx.workspace_id,
                    PipelineExecution.retry_of_execution_id.in_(frontier),
                )
                .order_by(PipelineExecution.created_at)
                .limit(20)
            )
        )
        if not children:
            break
        chain += children
        frontier = [c.id for c in children]
    return [
        {
            "id": r.id,
            "trigger": r.trigger,
            "status": r.status,
            "failure_code": r.failure_code,
            "attempts": r.attempts,
            "created_at": r.created_at,
            "finished_at": r.finished_at,
            "retry_of_execution_id": r.retry_of_execution_id,
        }
        for r in chain[:41]
    ]


async def eligibility(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    execution_id: UUID,
) -> dict[str, Any]:
    row = await _row(session, ctx, execution_id)
    reasons: list[str] = []
    category = "not_applicable"
    if row.status not in states.TERMINAL:
        reasons.append("The run has not finished.")
    elif row.status in {"succeeded", "succeeded_with_warnings"}:
        reasons.append("The run succeeded; start a new run from the pipeline instead.")
    else:
        code = row.failure_code or ("timeout" if row.status == "timed_out" else row.status)
        if code in RETRYABLE:
            category = "transient"
        else:
            category = "deterministic"
            reasons.append(
                NOT_RETRYABLE.get(
                    code,
                    "This failure is not a transient one; investigate it before running again.",
                )
            )
    active_retry = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .where(
            PipelineExecution.retry_of_execution_id == row.id,
            PipelineExecution.status.in_(states.ACTIVE),
        )
    )
    if active_retry:
        reasons.append("A retry of this run is already in progress.")
    approval_reasons: list[str] = []
    if not reasons:
        approval = await approvals.approval_or_404(session, ctx, row.approval_id)
        approval_reasons, _ = await approvals.check_approval(
            session, storage, settings, approval, user_id=ctx.user_id
        )
        if approval_reasons:
            reasons.append(
                "The approval can no longer authorize a run: " + "; ".join(approval_reasons) + "."
            )
    if not ctx.can_write:
        reasons.append("Your role in this workspace is read-only.")
    failure = row.failure_code
    return {
        "execution_id": row.id,
        "eligible": not reasons,
        "category": category,
        "failure_code": failure,
        "explanation": RETRYABLE.get(failure or "", "") if category == "transient" else "",
        "reasons": reasons,
        "approval_reasons": approval_reasons,
        "infrastructure_attempts": row.attempts,
        "max_infrastructure_attempts": settings.execution_max_attempts,
        "attempts": await attempts_chain(session, ctx, row),
    }


async def retry(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    execution_id: UUID,
    idempotency_key: str | None,
) -> tuple[dict[str, Any], bool]:
    verdict = await eligibility(session, storage, settings, ctx, execution_id)
    if not verdict["eligible"]:
        raise AppError(
            "This run cannot be retried: " + " ".join(verdict["reasons"]),
            code="retry_not_allowed",
            status_code=409,
        )
    row = await _row(session, ctx, execution_id)
    existing = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .where(PipelineExecution.retry_of_execution_id == row.id)
    )
    key = idempotency_key or f"retry-of:{row.id}:{int(existing or 0)}"
    return await executions.create(
        session,
        storage,
        settings,
        ctx,
        row.approval_id,
        key,
        trigger="retry",
        schedule_id=row.schedule_id,
        retry_of=row.id,
    )
