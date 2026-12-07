"""Workspace quotas (Milestone 2.5C).

Usage is always *measured* from the authoritative tables (datasets, knowledge_documents,
document_chunks, llm_usage_events) rather than kept in counters, so deletions, failed uploads
and re-indexing can never leave a counter out of step.

Concurrency: every check that admits new usage first takes ``SELECT ... FOR UPDATE`` on the
workspace row and keeps it until the caller commits the new row(s). Concurrent requests for the
same workspace therefore serialise at the decision point and cannot both pass a limit
("check, then insert under the same lock"). Other workspaces are unaffected.

Framework-agnostic; errors are ``AppError`` with code ``quota_exceeded`` (HTTP 403).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.knowledge.types import IN_PROGRESS_STATUSES
from app.models.dataset import Dataset
from app.models.execution import PipelineExecution
from app.models.identity import Workspace
from app.models.knowledge import DocumentChunk, KnowledgeDocument
from app.models.usage import LLMUsageEvent
from app.schemas.errors import ErrorDetail
from app.schemas.usage import AIUsage, Meter, RateLimitInfo, WorkspaceUsageResponse

UploadKind = Literal["dataset", "document"]


@dataclass(frozen=True)
class WorkspaceUsage:
    datasets: int
    documents: int
    storage_bytes: int
    chunks: int
    ingesting: int
    ai_requests_today: int
    ai_tokens_month: int
    ai_requests_month: int
    ai_requests_without_token_counts_month: int
    ai_in_flight: int


def _gib(value: int) -> str:
    if value >= 1024**3:
        return f"{value / 1024**3:.1f} GB"
    return f"{value / 1024**2:.0f} MB"


def quota_error(resource: str, message: str) -> AppError:
    return AppError(
        message,
        code="quota_exceeded",
        status_code=403,
        details=[ErrorDetail(field=resource, message=message, type="quota_exceeded")],
    )


def day_start(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def month_start(now: datetime) -> datetime:
    return day_start(now).replace(day=1)


async def lock_workspace(session: AsyncSession, workspace_id: UUID) -> None:
    """Serialise quota decisions per workspace until the caller's transaction ends.
    (SQLite, used by unit tests, ignores FOR UPDATE; PostgreSQL enforces it.)"""
    await session.execute(
        select(Workspace.id).where(Workspace.id == workspace_id).with_for_update()
    )


async def _scalar_int(session: AsyncSession, stmt: object) -> int:
    return int(await session.scalar(stmt) or 0)  # type: ignore[call-overload]


async def measure_storage(session: AsyncSession, workspace_id: UUID) -> tuple[int, int, int]:
    """(dataset count, document count, stored bytes: datasets, documents, execution outputs)."""
    datasets = await session.execute(
        select(func.count(), func.coalesce(func.sum(Dataset.file_size_bytes), 0)).where(
            Dataset.workspace_id == workspace_id
        )
    )
    d_count, d_bytes = datasets.one()
    documents = await session.execute(
        select(func.count(), func.coalesce(func.sum(KnowledgeDocument.file_size_bytes), 0)).where(
            KnowledgeDocument.workspace_id == workspace_id
        )
    )
    k_count, k_bytes = documents.one()
    # Retained execution outputs and rejected records (M6) count towards stored bytes.
    e_bytes = await session.scalar(
        select(
            func.coalesce(
                func.sum(
                    func.coalesce(PipelineExecution.output_bytes, 0)
                    + func.coalesce(PipelineExecution.rejected_bytes, 0)
                ),
                0,
            )
        ).where(
            PipelineExecution.workspace_id == workspace_id,
            PipelineExecution.outputs_purged_at.is_(None),
        )
    )
    return int(d_count), int(k_count), int(d_bytes) + int(k_bytes) + int(e_bytes or 0)


async def count_ingesting(session: AsyncSession, workspace_id: UUID) -> int:
    return await _scalar_int(
        session,
        select(func.count())
        .select_from(KnowledgeDocument)
        .where(
            KnowledgeDocument.workspace_id == workspace_id,
            KnowledgeDocument.status.in_(IN_PROGRESS_STATUSES),
        ),
    )


async def count_chunks(session: AsyncSession, workspace_id: UUID) -> int:
    return await _scalar_int(
        session,
        select(func.count())
        .select_from(DocumentChunk)
        .where(DocumentChunk.workspace_id == workspace_id),
    )


async def measure(session: AsyncSession, settings: Settings, workspace_id: UUID) -> WorkspaceUsage:
    now = datetime.now(UTC)
    await expire_stale_ai_reservations(session, settings, workspace_id, now=now)
    datasets, documents, storage = await measure_storage(session, workspace_id)
    scope = LLMUsageEvent.workspace_id == workspace_id
    month = await session.execute(
        select(
            func.count(),
            func.coalesce(
                func.sum(
                    func.coalesce(LLMUsageEvent.prompt_tokens, 0)
                    + func.coalesce(LLMUsageEvent.completion_tokens, 0)
                ),
                0,
            ),
            func.count().filter(LLMUsageEvent.token_source == "unavailable"),  # noqa: S105
        ).where(scope, LLMUsageEvent.created_at >= month_start(now))
    )
    month_requests, month_tokens, unmetered = month.one()
    return WorkspaceUsage(
        datasets=datasets,
        documents=documents,
        storage_bytes=storage,
        chunks=await count_chunks(session, workspace_id),
        ingesting=await count_ingesting(session, workspace_id),
        ai_requests_today=await _scalar_int(
            session,
            select(func.count())
            .select_from(LLMUsageEvent)
            .where(scope, LLMUsageEvent.created_at >= day_start(now)),
        ),
        ai_tokens_month=int(month_tokens),
        ai_requests_month=int(month_requests),
        ai_requests_without_token_counts_month=int(unmetered),
        ai_in_flight=await _scalar_int(
            session,
            select(func.count())
            .select_from(LLMUsageEvent)
            .where(scope, LLMUsageEvent.status == "pending"),
        ),
    )


# --------------------------------------------------------------------------------------------
# Uploads
# --------------------------------------------------------------------------------------------


def _count_limit(settings: Settings, kind: UploadKind) -> int:
    return settings.quota_max_datasets if kind == "dataset" else settings.quota_max_documents


def _size_limit(settings: Settings, kind: UploadKind) -> int:
    return settings.dataset_max_bytes if kind == "dataset" else settings.document_max_bytes


async def upload_allowance(
    session: AsyncSession, settings: Settings, workspace_id: UUID, kind: UploadKind
) -> int:
    """Pre-check before any bytes are stored. Returns the byte cap for the upload stream:
    the smaller of the per-file limit and the workspace's remaining storage."""
    datasets, documents, storage = await measure_storage(session, workspace_id)
    count = datasets if kind == "dataset" else documents
    _check_count(settings, kind, count)
    remaining = settings.quota_max_storage_bytes - storage
    if remaining <= 0:
        raise _storage_error(settings)
    if kind == "document":
        _check_ingestion(settings, await count_ingesting(session, workspace_id))
    return min(_size_limit(settings, kind), remaining)


async def admit_upload(
    session: AsyncSession, settings: Settings, workspace_id: UUID, kind: UploadKind, size: int
) -> None:
    """Authoritative check under the workspace lock. The caller must insert its row and
    commit in the same transaction (the lock is released at commit/rollback)."""
    await lock_workspace(session, workspace_id)
    datasets, documents, storage = await measure_storage(session, workspace_id)
    _check_count(settings, kind, datasets if kind == "dataset" else documents)
    if storage + size > settings.quota_max_storage_bytes:
        raise _storage_error(settings)
    if kind == "document":
        _check_ingestion(settings, await count_ingesting(session, workspace_id))


async def admit_ingestion(session: AsyncSession, settings: Settings, workspace_id: UUID) -> None:
    """Re-index: bounded concurrent ingestion per workspace. Caller commits the status change."""
    await lock_workspace(session, workspace_id)
    _check_ingestion(settings, await count_ingesting(session, workspace_id))


def _check_count(settings: Settings, kind: UploadKind, count: int) -> None:
    limit = _count_limit(settings, kind)
    if count >= limit:
        noun = "datasets" if kind == "dataset" else "documents"
        raise quota_error(
            f"{noun}_count",
            f"This workspace has reached its limit of {limit} {noun}. "
            f"Delete {noun} you no longer need to upload more.",
        )


def _check_ingestion(settings: Settings, ingesting: int) -> None:
    if ingesting >= settings.quota_max_concurrent_ingestion:
        raise AppError(
            f"This workspace already has {ingesting} documents being processed. "
            "Wait for them to finish, then try again.",
            code="too_many_concurrent_operations",
            status_code=429,
            headers={"Retry-After": "10"},
        )


def _storage_error(settings: Settings) -> AppError:
    return quota_error(
        "storage_bytes",
        f"This upload would exceed the workspace storage limit of "
        f"{_gib(settings.quota_max_storage_bytes)}. Delete files to free space.",
    )


async def admit_chunks(
    session: AsyncSession, settings: Settings, workspace_id: UUID, new_chunks: int
) -> bool:
    """Called during indexing, after the document's previous chunks were deleted in the same
    transaction. Returns False when the workspace chunk quota would be exceeded."""
    await lock_workspace(session, workspace_id)
    return await count_chunks(session, workspace_id) + new_chunks <= settings.quota_max_chunks


# --------------------------------------------------------------------------------------------
# AI requests
# --------------------------------------------------------------------------------------------


def stale_after(settings: Settings) -> timedelta:
    """A pending AI reservation older than the longest possible provider call is abandoned
    (process crash or cancellation), so it stops holding concurrency and token quota."""
    worst = settings.llm_timeout_seconds * (settings.llm_max_retries + 1)
    return timedelta(seconds=worst + 60)


async def expire_stale_ai_reservations(
    session: AsyncSession, settings: Settings, workspace_id: UUID, *, now: datetime
) -> None:
    await session.execute(
        update(LLMUsageEvent)
        .where(
            LLMUsageEvent.workspace_id == workspace_id,
            LLMUsageEvent.status == "pending",
            LLMUsageEvent.created_at < now - stale_after(settings),
        )
        .values(
            status="abandoned",
            error_code="reservation_expired",
            reserved_tokens=0,
            token_source="unavailable",  # noqa: S106
            completed_at=now,
        )
    )


async def admit_ai_request(
    session: AsyncSession, settings: Settings, workspace_id: UUID, *, reserve_tokens: int
) -> None:
    """Under the workspace lock: daily request quota, monthly token quota (used + tokens held
    by in-flight calls + this call's reservation) and concurrent AI calls. The caller inserts
    its pending usage row and commits in the same transaction."""
    now = datetime.now(UTC)
    await lock_workspace(session, workspace_id)
    await expire_stale_ai_reservations(session, settings, workspace_id, now=now)
    scope = LLMUsageEvent.workspace_id == workspace_id
    requests_today = await _scalar_int(
        session,
        select(func.count())
        .select_from(LLMUsageEvent)
        .where(scope, LLMUsageEvent.created_at >= day_start(now)),
    )
    if requests_today >= settings.quota_ai_requests_per_day:
        raise quota_error(
            "ai_requests",
            f"This workspace has used its {settings.quota_ai_requests_per_day} AI requests "
            "for today. The limit resets at 00:00 UTC.",
        )
    if settings.global_ai_requests_per_day:
        # Deployment-wide budget (protects a shared provider allowance). Counted from the same
        # durable usage rows; concurrent admissions in different workspaces may overshoot by
        # at most the number of in-flight calls, which the provider's own limits absorb.
        deployment_today = await _scalar_int(
            session,
            select(func.count())
            .select_from(LLMUsageEvent)
            .where(LLMUsageEvent.created_at >= day_start(now)),
        )
        if deployment_today >= settings.global_ai_requests_per_day:
            raise AppError(
                "DataPilot has reached its AI capacity for today. AI features resume at "
                "00:00 UTC; retrieval and other features keep working.",
                code="ai_capacity_reached",
                status_code=503,
            )
    month = await session.execute(
        select(
            func.coalesce(
                func.sum(
                    func.coalesce(LLMUsageEvent.prompt_tokens, 0)
                    + func.coalesce(LLMUsageEvent.completion_tokens, 0)
                    + LLMUsageEvent.reserved_tokens
                ),
                0,
            )
        ).where(scope, LLMUsageEvent.created_at >= month_start(now))
    )
    if int(month.scalar_one()) + reserve_tokens > settings.quota_ai_tokens_per_month:
        raise quota_error(
            "ai_tokens",
            "This workspace has used its AI token allowance for this month. "
            "The limit resets on the 1st (UTC).",
        )
    in_flight = await _scalar_int(
        session,
        select(func.count())
        .select_from(LLMUsageEvent)
        .where(scope, LLMUsageEvent.status == "pending"),
    )
    if in_flight >= settings.quota_max_concurrent_ai:
        raise AppError(
            "Another AI request for this workspace is still running. Try again in a moment.",
            code="too_many_concurrent_operations",
            status_code=429,
            headers={"Retry-After": "5"},
        )


async def usage_report(
    session: AsyncSession, settings: Settings, workspace_id: UUID
) -> WorkspaceUsageResponse:
    usage = await measure(session, settings, workspace_id)
    now = datetime.now(UTC)
    next_day = day_start(now) + timedelta(days=1)
    next_month = (month_start(now) + timedelta(days=32)).replace(day=1)
    return WorkspaceUsageResponse(
        workspace_id=workspace_id,
        storage_bytes=Meter(used=usage.storage_bytes, limit=settings.quota_max_storage_bytes),
        datasets=Meter(used=usage.datasets, limit=settings.quota_max_datasets),
        documents=Meter(used=usage.documents, limit=settings.quota_max_documents),
        indexed_chunks=Meter(used=usage.chunks, limit=settings.quota_max_chunks),
        ingestion_in_progress=Meter(
            used=usage.ingesting, limit=settings.quota_max_concurrent_ingestion
        ),
        ai=AIUsage(
            requests_today=Meter(
                used=usage.ai_requests_today, limit=settings.quota_ai_requests_per_day
            ),
            tokens_this_month=Meter(
                used=usage.ai_tokens_month, limit=settings.quota_ai_tokens_per_month
            ),
            requests_this_month=usage.ai_requests_month,
            requests_without_token_counts=usage.ai_requests_without_token_counts_month,
            in_flight=Meter(used=usage.ai_in_flight, limit=settings.quota_max_concurrent_ai),
            day_resets_at=next_day,
            month_resets_at=next_month,
        ),
        max_dataset_upload_bytes=settings.dataset_max_bytes,
        max_document_upload_bytes=settings.document_max_bytes,
        rate_limits=[
            RateLimitInfo(
                bucket=bucket,
                limit=getattr(settings, f"rate_limit_{bucket}_per_user"),
                window_seconds=getattr(settings, f"rate_limit_{bucket}_window_seconds"),
            )
            for bucket in ("api", "upload", "ai", "reindex")
        ],
    )
