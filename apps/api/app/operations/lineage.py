"""Dataset and pipeline lineage from recorded provenance (docs/operations.md §Lineage).

The graph is built only from identifiers the platform recorded — never from matching names:

    dataset ──input──► execution ◄──executes── pipeline version ◄──planned_from┄ dataset
    schedule ──triggered──► execution ──produced──► dataset (saved output; source_execution_id)
                            execution ──output──► output artifact (published, not saved as dataset)
                            execution ──rejected──► rejected-records artifact

``planned_from`` is a *planned* dependency (the version was planned against that dataset), not
materialized data flow. Failed and cancelled runs appear with their status and no outputs.
A deleted input is shown from the approval's recorded binding (name and checksum), marked
deleted; nothing is invented for history that was never recorded.

Traversal is breadth-first from one centre, upstream and/or downstream (each side only expands in
its own direction), bounded by depth, total nodes and per-node fan-out; cut branches report how
many neighbours were not shown so the client can expand them on request.
"""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.models.dataset import Dataset
from app.models.execution import PipelineApproval, PipelineExecution
from app.models.operations import PipelineSchedule
from app.models.pipeline import Pipeline, PipelineVersion

NODE_TYPES = ("dataset", "version", "execution", "output", "rejected", "schedule")
MAX_NODES = 150
MAX_DEPTH = 8


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value.replace(tzinfo=UTC) if value.tzinfo is None else value).isoformat()


def _not_found() -> AppError:
    return AppError("Lineage start node not found.", code="not_found", status_code=404)


class _Graph:
    def __init__(self, session: AsyncSession, ctx: WorkspaceContext, fanout: int) -> None:
        self.session = session
        self.ws = ctx.workspace_id
        self.fanout = fanout
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[str, dict[str, Any]] = {}
        self.truncated: dict[str, dict[str, int]] = {}
        self._pipeline_names: dict[UUID, str] = {}

    # ---------------------------------------------------------------------------- node makers

    async def _pipeline_name(self, pipeline_id: UUID) -> str:
        if pipeline_id not in self._pipeline_names:
            self._pipeline_names[pipeline_id] = (
                await self.session.scalar(select(Pipeline.name).where(Pipeline.id == pipeline_id))
                or "Pipeline"
            )
        return self._pipeline_names[pipeline_id]

    def _dataset_node(self, d: Dataset) -> dict[str, Any]:
        columns = [str(c.get("name")) for c in (d.schema_metadata or {}).get("columns", [])]
        return {
            "id": f"dataset:{d.id}",
            "type": "dataset",
            "label": d.name,
            "status": "available",
            "materialized": True,
            "created_at": _iso(d.created_at),
            "resource_id": str(d.id),
            "meta": {
                "rows": d.row_count,
                "columns": d.column_count,
                "column_names": columns[:12],
                "checksum": d.checksum_sha256,
                "bytes": d.file_size_bytes,
                "source_execution_id": str(d.source_execution_id)
                if d.source_execution_id
                else None,
                "derived": d.source_execution_id is not None,
            },
        }

    def _deleted_dataset_node(self, binding: dict[str, Any]) -> dict[str, Any]:
        ident = binding.get("dataset_id") or binding.get("dataset_checksum") or "unknown"
        return {
            "id": f"dataset:{ident}",
            "type": "dataset",
            "label": binding.get("dataset_name") or "Deleted dataset",
            "status": "deleted",
            "materialized": False,
            "created_at": None,
            "resource_id": None,
            "meta": {
                "rows": binding.get("dataset_rows"),
                "columns": len(binding.get("actual") or []) or None,
                "column_names": [c.get("name") for c in (binding.get("actual") or [])][:12],
                "checksum": binding.get("dataset_checksum"),
                "deleted": True,
            },
        }

    async def _version_node(self, v: PipelineVersion) -> dict[str, Any]:
        ops = [s.get("op") for s in ((v.spec or {}).get("steps") or [])]
        return {
            "id": f"version:{v.id}",
            "type": "version",
            "label": f"{await self._pipeline_name(v.pipeline_id)} v{v.version}",
            "status": v.status,
            "materialized": False,
            "created_at": _iso(v.created_at),
            "resource_id": str(v.pipeline_id),
            "meta": {
                "pipeline_id": str(v.pipeline_id),
                "version": v.version,
                "spec_hash": v.spec_hash,
                "steps": len(ops),
                "operations": ops[:20],
                "requires_review": v.requires_review,
                "source_kind": v.source_kind,
            },
        }

    async def _execution_node(self, e: PipelineExecution) -> dict[str, Any]:
        return {
            "id": f"execution:{e.id}",
            "type": "execution",
            "label": f"Run {str(e.id)[:8]}",
            "status": e.status,
            "materialized": e.status in {"succeeded", "succeeded_with_warnings"},
            "created_at": _iso(e.created_at),
            "resource_id": str(e.id),
            "meta": {
                "pipeline": f"{await self._pipeline_name(e.pipeline_id)} v{e.version}",
                "trigger": e.trigger,
                "input_rows": e.input_rows,
                "output_rows": e.output_rows,
                "rejected_rows": e.rejected_rows,
                "duration_ms": e.duration_ms,
                "failure_code": e.failure_code,
                "output_sha256": e.output_sha256,
                "finished_at": _iso(e.finished_at),
            },
        }

    def _artifact_node(self, e: PipelineExecution, kind: str) -> dict[str, Any]:
        purged = e.outputs_purged_at is not None
        return {
            "id": f"{kind}:{e.id}",
            "type": kind,
            "label": "Output (not saved as dataset)" if kind == "output" else "Rejected records",
            "status": "expired" if purged else "available",
            "materialized": not purged,
            "created_at": _iso(e.finished_at),
            "resource_id": str(e.id),
            "meta": {
                "rows": e.output_rows if kind == "output" else e.rejected_rows,
                "bytes": e.output_bytes if kind == "output" else e.rejected_bytes,
                "sha256": e.output_sha256 if kind == "output" else e.rejected_sha256,
                "retention_expired": purged,
            },
        }

    async def _schedule_node(self, s: PipelineSchedule) -> dict[str, Any]:
        from app.operations.schedule_calc import describe
        from app.operations.schedules import timing_of

        return {
            "id": f"schedule:{s.id}",
            "type": "schedule",
            "label": s.name,
            "status": s.state,
            "materialized": False,
            "created_at": _iso(s.created_at),
            "resource_id": str(s.id),
            "meta": {"description": describe(timing_of(s)), "version": s.version},
        }

    def _edge(self, source: str, target: str, kind: str) -> None:
        self.edges[f"{source}->{target}"] = {
            "id": f"{source}->{target}",
            "source": source,
            "target": target,
            "kind": kind,
            "planned": kind == "planned_from",
        }

    def _cut(self, node_id: str, direction: str, total: int) -> None:
        if total > self.fanout:
            self.truncated.setdefault(node_id, {})[direction] = total - self.fanout

    # ---------------------------------------------------------------------------- neighbours

    async def _executions(self, *where: Any) -> tuple[list[PipelineExecution], int]:
        scope = [PipelineExecution.workspace_id == self.ws, *where]
        total = await self.session.scalar(
            select(func.count()).select_from(PipelineExecution).where(*scope)
        )
        rows = list(
            await self.session.scalars(
                select(PipelineExecution)
                .where(*scope)
                .order_by(PipelineExecution.created_at.desc())
                .limit(self.fanout)
            )
        )
        return rows, int(total or 0)

    async def neighbours(self, node: dict[str, Any], direction: str) -> list[dict[str, Any]]:
        kind, raw = node["id"].split(":", 1)
        out: list[dict[str, Any]] = []
        e: PipelineExecution | None
        v: PipelineVersion | None
        if kind == "dataset" and node["status"] != "deleted":
            ds_id = UUID(raw)
            if direction == "down":
                runs, total = await self._executions(PipelineExecution.dataset_id == ds_id)
                self._cut(node["id"], "down", total)
                for e in runs:
                    n = await self._execution_node(e)
                    self._edge(node["id"], n["id"], "input")
                    out.append(n)
                versions = list(
                    await self.session.scalars(
                        select(PipelineVersion)
                        .where(
                            PipelineVersion.workspace_id == self.ws,
                            PipelineVersion.dataset_id == ds_id,
                        )
                        .order_by(PipelineVersion.created_at.desc())
                        .limit(self.fanout)
                    )
                )
                for v in versions:
                    n = await self._version_node(v)
                    self._edge(node["id"], n["id"], "planned_from")
                    out.append(n)
            else:
                source = node["meta"].get("source_execution_id")
                if source:
                    e = await self.session.scalar(
                        select(PipelineExecution).where(
                            PipelineExecution.id == UUID(source),
                            PipelineExecution.workspace_id == self.ws,
                        )
                    )
                    if e is not None:
                        n = await self._execution_node(e)
                        self._edge(n["id"], node["id"], "produced")
                        out.append(n)
        elif kind == "version":
            v = await self.session.scalar(
                select(PipelineVersion).where(
                    PipelineVersion.id == UUID(raw), PipelineVersion.workspace_id == self.ws
                )
            )
            if v is None:
                return out
            if direction == "down":
                runs, total = await self._executions(PipelineExecution.pipeline_version_id == v.id)
                self._cut(node["id"], "down", total)
                for e in runs:
                    n = await self._execution_node(e)
                    self._edge(node["id"], n["id"], "executes")
                    out.append(n)
            elif v.dataset_id is not None:
                d = await self.session.scalar(
                    select(Dataset).where(
                        Dataset.id == v.dataset_id, Dataset.workspace_id == self.ws
                    )
                )
                if d is not None:
                    n = self._dataset_node(d)
                    self._edge(n["id"], node["id"], "planned_from")
                    out.append(n)
        elif kind == "execution":
            e = await self.session.scalar(
                select(PipelineExecution).where(
                    PipelineExecution.id == UUID(raw), PipelineExecution.workspace_id == self.ws
                )
            )
            if e is None:
                return out
            if direction == "up":
                d = (
                    await self.session.scalar(
                        select(Dataset).where(
                            Dataset.id == e.dataset_id, Dataset.workspace_id == self.ws
                        )
                    )
                    if e.dataset_id
                    else None
                )
                if d is not None:
                    n = self._dataset_node(d)
                else:
                    binding = await self.session.scalar(
                        select(PipelineApproval.binding).where(PipelineApproval.id == e.approval_id)
                    )
                    n = self._deleted_dataset_node(binding or {})
                self._edge(n["id"], node["id"], "input")
                out.append(n)
                v = await self.session.get(PipelineVersion, e.pipeline_version_id)
                if v is not None and v.workspace_id == self.ws:
                    n = await self._version_node(v)
                    self._edge(n["id"], node["id"], "executes")
                    out.append(n)
                if e.schedule_id:
                    s = await self.session.get(PipelineSchedule, e.schedule_id)
                    if s is not None and s.workspace_id == self.ws:
                        n = await self._schedule_node(s)
                        self._edge(n["id"], node["id"], "triggered")
                        out.append(n)
            else:
                saved = await self.session.scalar(
                    select(Dataset).where(
                        Dataset.source_execution_id == e.id, Dataset.workspace_id == self.ws
                    )
                )
                if saved is not None:
                    n = self._dataset_node(saved)
                    self._edge(node["id"], n["id"], "produced")
                    out.append(n)
                elif e.output_key and e.status in {"succeeded", "succeeded_with_warnings"}:
                    n = self._artifact_node(e, "output")
                    self._edge(node["id"], n["id"], "output")
                    out.append(n)
                if (
                    e.rejected_key
                    and e.status in {"succeeded", "succeeded_with_warnings"}
                    and (e.rejected_rows or 0) > 0
                ):
                    n = self._artifact_node(e, "rejected")
                    self._edge(node["id"], n["id"], "rejected")
                    out.append(n)
        elif kind == "schedule" and direction == "down":
            runs, total = await self._executions(PipelineExecution.schedule_id == UUID(raw))
            self._cut(node["id"], "down", total)
            for e in runs:
                n = await self._execution_node(e)
                self._edge(node["id"], n["id"], "triggered")
                out.append(n)
        return out

    # ---------------------------------------------------------------------------------- start

    async def start(self, kind: str, resource_id: UUID) -> list[dict[str, Any]]:
        if kind == "dataset":
            d = await self.session.scalar(
                select(Dataset).where(Dataset.id == resource_id, Dataset.workspace_id == self.ws)
            )
            if d is None:
                raise _not_found()
            return [self._dataset_node(d)]
        if kind == "execution":
            e = await self.session.scalar(
                select(PipelineExecution).where(
                    PipelineExecution.id == resource_id, PipelineExecution.workspace_id == self.ws
                )
            )
            if e is None:
                raise _not_found()
            return [await self._execution_node(e)]
        if kind == "schedule":
            s = await self.session.scalar(
                select(PipelineSchedule).where(
                    PipelineSchedule.id == resource_id, PipelineSchedule.workspace_id == self.ws
                )
            )
            if s is None:
                raise _not_found()
            return [await self._schedule_node(s)]
        if kind == "version":
            v = await self.session.scalar(
                select(PipelineVersion).where(
                    PipelineVersion.id == resource_id, PipelineVersion.workspace_id == self.ws
                )
            )
            if v is None:
                raise _not_found()
            return [await self._version_node(v)]
        if kind == "pipeline":
            versions = list(
                await self.session.scalars(
                    select(PipelineVersion)
                    .where(
                        PipelineVersion.pipeline_id == resource_id,
                        PipelineVersion.workspace_id == self.ws,
                    )
                    .order_by(PipelineVersion.version.desc())
                    .limit(5)
                )
            )
            if not versions:
                raise _not_found()
            return [await self._version_node(v) for v in versions]
        raise AppError("Unknown lineage start type.", code="invalid_request", status_code=422)


async def graph(
    session: AsyncSession,
    ctx: WorkspaceContext,
    *,
    kind: str,
    resource_id: UUID,
    direction: str,
    depth: int,
    fanout: int,
) -> dict[str, Any]:
    g = _Graph(session, ctx, fanout)
    roots = await g.start(kind, resource_id)
    queue: deque[tuple[dict[str, Any], str, int]] = deque()
    for root in roots:
        g.nodes[root["id"]] = root
        for side in ("up", "down"):
            if direction in {"both", "upstream" if side == "up" else "downstream"}:
                queue.append((root, side, 0))
    limited = False
    visited: set[tuple[str, str]] = set()
    while queue:
        node, side, level = queue.popleft()
        if (node["id"], side) in visited:
            continue  # cycle-safe: each node expands at most once per direction
        visited.add((node["id"], side))
        if level >= min(depth, MAX_DEPTH):
            # Depth limit: the client may expand from here (it may or may not have neighbours).
            g.truncated.setdefault(node["id"], {})[f"depth_limited_{side}"] = 1
            continue
        for neighbour in await g.neighbours(node, side):
            if neighbour["id"] not in g.nodes:
                if len(g.nodes) >= MAX_NODES:
                    limited = True
                    continue
                g.nodes[neighbour["id"]] = neighbour
            queue.append((g.nodes[neighbour["id"]], side, level + 1))
    edges = [e for e in g.edges.values() if e["source"] in g.nodes and e["target"] in g.nodes]
    return {
        "center": [r["id"] for r in roots],
        "direction": direction,
        "depth": depth,
        "nodes": list(g.nodes.values()),
        "edges": edges,
        "truncated": [{"node_id": k, **v} for k, v in g.truncated.items() if k in g.nodes],
        "limited": limited,
        "max_nodes": MAX_NODES,
    }


async def columns(
    session: AsyncSession,
    ctx: WorkspaceContext,
    *,
    pipeline_id: UUID,
    version: int,
    execution_id: UUID | None,
) -> dict[str, Any]:
    """Planned column lineage of a version, and (when a run is given) the observed output
    schema: the header the worker verified against the plan, and the saved dataset's profile."""
    from app.operations.column_lineage import column_lineage
    from app.services import pipelines

    compilable = await pipelines.spec_for_compilation(session, ctx, pipeline_id, version)
    planned = column_lineage(compilable.spec)
    observed: dict[str, Any] | None = None
    if execution_id is not None:
        e = await session.scalar(
            select(PipelineExecution).where(
                PipelineExecution.id == execution_id,
                PipelineExecution.workspace_id == ctx.workspace_id,
                PipelineExecution.pipeline_id == pipeline_id,
            )
        )
        if e is None:
            raise AppError("Execution not found.", code="not_found", status_code=404)
        saved = await session.scalar(
            select(Dataset).where(
                Dataset.source_execution_id == e.id, Dataset.workspace_id == ctx.workspace_id
            )
        )
        succeeded = e.status in {"succeeded", "succeeded_with_warnings"}
        observed = {
            "execution_id": e.id,
            "status": e.status,
            # The worker refuses to publish an output whose header differs from the plan.
            "output_header_verified": succeeded,
            "output_columns": [o["column"] for o in planned["outputs"]] if succeeded else None,
            "saved_dataset_id": saved.id if saved else None,
            "saved_dataset_columns": [
                {
                    "name": c.get("name"),
                    "type": c.get("inferred_type"),
                    "nullable": c.get("nullable"),
                }
                for c in (saved.schema_metadata or {}).get("columns", [])
            ]
            if saved
            else None,
            "output_null_counts": (e.metrics or {}).get("output_null_counts"),
        }
    return {
        "pipeline_id": pipeline_id,
        "version": version,
        "spec_hash": compilable.spec_hash,
        "planned": planned,
        "observed": observed,
    }
