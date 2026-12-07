"""RQ dispatch (docs/execution.md §Queue reliability).

The queue message is only the execution id (string). PostgreSQL holds the state, so the queue is
a wake-up signal, not the source of truth:

* the API commits the execution row first, then enqueues; if Redis is unavailable the row stays
  ``queued`` with ``enqueued_at`` unset and the worker's maintenance loop dispatches it later
  (durable dispatch, no lost job);
* a message may be delivered more than once (re-dispatch, RQ retries); the worker claims a run
  with a conditional ``queued -> preparing`` update, so duplicates are no-ops.

RQ is never assumed to deliver exactly once.
"""

from __future__ import annotations

from uuid import UUID

from redis import Redis
from rq import Queue

from app.core.config import Settings

JOB_FUNCTION = "app.execution.worker.run_execution_job"


def redis_connection(settings: Settings) -> Redis:
    password = settings.redis_password.get_secret_value() if settings.redis_password else None
    return Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        password=password,
        ssl=settings.redis_ssl,
        ssl_cert_reqs="required",
        socket_connect_timeout=settings.health_check_timeout_seconds,
        socket_timeout=10,
    )


def queue(settings: Settings, connection: Redis | None = None) -> Queue:
    return Queue(
        settings.execution_queue_name,
        connection=connection or redis_connection(settings),
        default_timeout=settings.execution_timeout_seconds + 300,
    )


def enqueue(settings: Settings, execution_id: UUID, connection: Redis | None = None) -> None:
    """Blocking (call from a thread). Raises on Redis errors; the caller records the deferral."""
    queue(settings, connection).enqueue(
        JOB_FUNCTION,
        str(execution_id),
        job_id=f"exec-{execution_id}",
        result_ttl=600,
        failure_ttl=86_400,
        description=f"execution {execution_id}",
    )
