"""Compilation and artifact lifecycle (Milestone 4).

Specs are read only through ``pipelines.spec_for_compilation`` (workspace-scoped, valid-only,
hash re-checked). Compilation is pure and deterministic, so an artifact is stored once per
(version, target, compiler version) and re-compiling returns it. Packages live in object storage
under server-generated keys; the per-workspace count and the package size are bounded.
Review-required versions can be compiled for inspection, but their runnable package is never
released.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import tempfile
import zipfile
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.compiler.analysis import CAPABILITIES, COMPILER_VERSION, TARGETS, analyze
from app.compiler.core import LANGUAGES, CompileError, compile_spec
from app.compiler.render import Provenance
from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.db.object_storage import ObjectStorage
from app.models.artifact import PipelineArtifact
from app.models.identity import Workspace
from app.schemas.artifact import (
    ArtifactDetail,
    ArtifactFile,
    ArtifactSummary,
    TargetSupport,
    VersionArtifactsResponse,
)
from app.schemas.errors import ErrorDetail
from app.services.pipelines import CompilableSpec, spec_for_compilation

logger = logging.getLogger(__name__)


def _write_temp(directory: Path, data: bytes) -> Path:
    directory.mkdir(parents=True, exist_ok=True)  # schema-only workspaces never uploaded
    with tempfile.NamedTemporaryFile(dir=directory, suffix=".zip", delete=False) as handle:
        handle.write(data)
        return Path(handle.name)


def _language(path: str) -> str:
    return LANGUAGES.get(Path(path).suffix, "text")


def _summary(row: PipelineArtifact) -> ArtifactSummary:
    return ArtifactSummary(
        id=row.id,
        pipeline_id=row.pipeline_id,
        version=row.version,
        target=row.target,
        compiler_version=row.compiler_version,
        spec_hash=row.spec_hash,
        status=row.status,
        requires_review=row.requires_review,
        package_sha256=row.package_sha256,
        package_bytes=row.package_bytes,
        package_available=not row.requires_review,
        created_at=row.created_at,
    )


def _provenance(compilable: CompilableSpec) -> Provenance:
    return Provenance(
        pipeline_id=str(compilable.pipeline_id),
        version=compilable.version,
        spec_hash=compilable.spec_hash,
        compiler_version=COMPILER_VERSION,
        requires_review=compilable.requires_review,
        source_kind=compilable.source_kind,
    )


async def _existing(
    session: AsyncSession, ctx: WorkspaceContext, version_id: UUID, target: str
) -> PipelineArtifact | None:
    row: PipelineArtifact | None = await session.scalar(
        select(PipelineArtifact).where(
            PipelineArtifact.workspace_id == ctx.workspace_id,
            PipelineArtifact.pipeline_version_id == version_id,
            PipelineArtifact.target == target,
            PipelineArtifact.compiler_version == COMPILER_VERSION,
        )
    )
    return row


async def version_artifacts(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, version: int
) -> VersionArtifactsResponse:
    compilable = await spec_for_compilation(session, ctx, pipeline_id, version)
    rows = list(
        await session.scalars(
            select(PipelineArtifact)
            .where(
                PipelineArtifact.workspace_id == ctx.workspace_id,
                PipelineArtifact.pipeline_version_id == compilable.version_id,
            )
            .order_by(PipelineArtifact.created_at.desc())
        )
    )
    current = {r.target: r.id for r in rows if r.compiler_version == COMPILER_VERSION}
    targets = []
    for target in TARGETS:
        analysis = analyze(compilable.spec, target)
        info = CAPABILITIES["targets"][target]
        targets.append(
            TargetSupport(
                target=target,
                label=info["label"],
                verification=info["verification"],
                supported=not analysis.errors,
                issues=[
                    {"code": i.code, "path": i.path, "message": i.message} for i in analysis.errors
                ],
                artifact_id=current.get(target),
            )
        )
    return VersionArtifactsResponse(
        compiler_version=COMPILER_VERSION,
        requires_review=compilable.requires_review,
        source_kind=compilable.source_kind,
        targets=targets,
        items=[_summary(r) for r in rows],
    )


async def compile_version(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    version: int,
    target: str,
) -> tuple[ArtifactDetail, bool]:
    """Compile (or return the existing artifact). Returns (detail, created)."""
    compilable = await spec_for_compilation(session, ctx, pipeline_id, version)
    existing = await _existing(session, ctx, compilable.version_id, target)
    if existing is not None:
        return await artifact_detail(session, storage, ctx, pipeline_id, existing.id), False
    try:
        output = compile_spec(compilable.spec, target, _provenance(compilable))  # type: ignore[arg-type]
    except CompileError as exc:
        raise AppError(
            f"This plan cannot be compiled to {target}: {exc.issues[0].message}",
            code="compile_unsupported",
            status_code=422,
            details=[
                ErrorDetail(field=i.path or None, message=i.message, type=i.code)
                for i in exc.issues[:20]
            ],
        ) from None
    if len(output.package) > settings.artifact_max_package_bytes:
        raise AppError(
            "The compiled package exceeds the size limit.",
            code="artifact_too_large",
            status_code=413,
        )
    # Bound stored artifacts per workspace; the workspace row lock serialises concurrent compiles.
    await session.scalar(
        select(Workspace.id).where(Workspace.id == ctx.workspace_id).with_for_update()
    )
    count = await session.scalar(
        select(func.count())
        .select_from(PipelineArtifact)
        .where(PipelineArtifact.workspace_id == ctx.workspace_id)
    )
    if (count or 0) >= settings.artifact_max_per_workspace:
        raise AppError(
            f"This workspace already stores {settings.artifact_max_per_workspace} compiled "
            "packages, the maximum.",
            code="artifact_quota_exceeded",
            status_code=409,
        )
    artifact_id = uuid4()
    key = f"ws/{ctx.workspace_id}/artifacts/{pipeline_id}/{artifact_id}.zip"
    temp_path = await asyncio.to_thread(_write_temp, storage.temp_dir, output.package)
    try:
        await storage.put_file(key, temp_path, content_type="application/zip")
    finally:
        await asyncio.to_thread(temp_path.unlink, missing_ok=True)
    row = PipelineArtifact(
        id=artifact_id,
        workspace_id=ctx.workspace_id,
        pipeline_id=pipeline_id,
        pipeline_version_id=compilable.version_id,
        version=version,
        target=target,
        compiler_version=COMPILER_VERSION,
        spec_hash=compilable.spec_hash,
        status=output.status,
        requires_review=compilable.requires_review,
        files=[
            {"path": f["path"], "sha256": f["sha256"], "bytes": f["bytes"]}
            for f in output.manifest["files"]
        ],
        warnings=output.warnings,
        manifest=output.manifest,
        package_key=key,
        package_sha256=output.package_sha256,
        package_bytes=len(output.package),
        created_by_user_id=ctx.user_id,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        # A concurrent request stored the same (version, target, compiler) first.
        await session.rollback()
        await storage.delete(key)
        winner = await _existing(session, ctx, compilable.version_id, target)
        if winner is None:  # pragma: no cover - the unique constraint implies a winner
            raise
        return await artifact_detail(session, storage, ctx, pipeline_id, winner.id), False
    logger.info(
        "Pipeline compiled",
        extra={
            "pipeline_id": str(pipeline_id),
            "version": version,
            "target": target,
            "status": output.status,
            "bytes": len(output.package),
        },
    )
    return _detail(row, output.package_files), True


async def _artifact_or_404(
    session: AsyncSession, ctx: WorkspaceContext, pipeline_id: UUID, artifact_id: UUID
) -> PipelineArtifact:
    row: PipelineArtifact | None = await session.scalar(
        select(PipelineArtifact).where(
            PipelineArtifact.id == artifact_id,
            PipelineArtifact.pipeline_id == pipeline_id,
            PipelineArtifact.workspace_id == ctx.workspace_id,
        )
    )
    if row is None:
        raise AppError("Artifact not found.", code="artifact_not_found", status_code=404)
    return row


def _detail(row: PipelineArtifact, contents: dict[str, str]) -> ArtifactDetail:
    """Generated code files first (as recorded in the manifest), then the package's provenance
    and documentation files (README.md, manifest.json, spec.json, requirements.txt)."""
    files = [
        ArtifactFile(
            path=f["path"],
            language=_language(f["path"]),
            sha256=f["sha256"],
            bytes=f["bytes"],
            content=contents.get(f["path"]),
        )
        for f in row.files
    ]
    recorded = {f["path"] for f in row.files}
    for path in sorted(set(contents) - recorded):
        data = contents[path].encode("utf-8")
        files.append(
            ArtifactFile(
                path=path,
                language=_language(path),
                sha256=hashlib.sha256(data).hexdigest(),
                bytes=len(data),
                content=contents[path],
            )
        )
    return ArtifactDetail(
        **_summary(row).model_dump(), files=files, warnings=row.warnings, manifest=row.manifest
    )


async def _package_bytes(storage: ObjectStorage, row: PipelineArtifact) -> bytes:
    async with storage.open_local(row.package_key) as path:
        data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != row.package_sha256:
        raise AppError(
            "The stored package failed its integrity check.",
            code="artifact_integrity_error",
            status_code=409,
        )
    return data


async def artifact_detail(
    session: AsyncSession,
    storage: ObjectStorage,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    artifact_id: UUID,
) -> ArtifactDetail:
    row = await _artifact_or_404(session, ctx, pipeline_id, artifact_id)
    data = await _package_bytes(storage, row)
    contents: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            contents[name.split("/", 1)[1]] = archive.read(name).decode("utf-8")
    return _detail(row, contents)


async def delete_artifact(
    session: AsyncSession,
    storage: ObjectStorage,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    artifact_id: UUID,
) -> None:
    """Delete a stored artifact and its package (frees quota). The plan version is untouched and
    can be compiled again; compilation is deterministic, so the same package is reproduced."""
    row = await _artifact_or_404(session, ctx, pipeline_id, artifact_id)
    key = row.package_key
    await session.delete(row)
    await session.commit()
    try:
        await storage.delete(key)
    except Exception:  # the row is gone; an orphaned object is logged, never surfaced
        logger.warning("Artifact package delete failed", extra={"artifact_id": str(artifact_id)})
    logger.info(
        "Pipeline artifact deleted",
        extra={"pipeline_id": str(pipeline_id), "artifact_id": str(artifact_id)},
    )


async def artifact_package(
    session: AsyncSession,
    storage: ObjectStorage,
    ctx: WorkspaceContext,
    pipeline_id: UUID,
    artifact_id: UUID,
) -> tuple[str, bytes]:
    row = await _artifact_or_404(session, ctx, pipeline_id, artifact_id)
    if row.requires_review:
        raise AppError(
            "This plan version requires human review. Its runnable package is not released; "
            "review and revise the plan first.",
            code="review_required",
            status_code=409,
        )
    name = f"{row.manifest.get('pipeline_name', 'pipeline')}-v{row.version}-{row.target}.zip"
    return name, await _package_bytes(storage, row)
