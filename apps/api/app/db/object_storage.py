"""Object storage for uploaded files: local filesystem (development) or private S3-compatible
buckets (production). Architecture decision D28.

Contract:
- Keys are always server-generated (``ws/<workspace>/<kind>/...``; pre-tenancy keys have no
  ``ws/`` prefix) and validated here; client input never becomes a key unchecked.
- Writes take an already-written local temp file (uploads are streamed, size-capped and hashed
  by the caller first), so nothing is buffered in memory and a failed upload leaves nothing.
- Readers that need a filesystem path (pandas, pypdf) use ``open_local``: the local backend
  yields the real path, S3 downloads to a private temp file that is deleted on exit.
- Errors are ``StorageError`` with stable codes; messages never contain keys, bucket names,
  endpoints or credentials.

Framework-agnostic: no FastAPI imports.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from app.core.config import Settings
from app.knowledge.types import StorageError

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

logger = logging.getLogger(__name__)

_T = TypeVar("_T")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")
_MAX_KEY_LENGTH = 512


def validate_key(key: str) -> str:
    """Reject anything that is not a plain relative key of safe segments."""
    if not isinstance(key, str) or not key or len(key) > _MAX_KEY_LENGTH:
        raise StorageError("invalid_storage_key", "Invalid storage key.")
    for segment in key.split("/"):
        if not _SEGMENT_RE.fullmatch(segment) or segment in {".", ".."}:
            raise StorageError("invalid_storage_key", "Invalid storage key.")
    return key


class ObjectStorage(Protocol):
    @property
    def backend(self) -> str: ...

    async def put_file(self, key: str, source: Path, *, content_type: str) -> None:
        """Store ``source`` under ``key`` (the source file is consumed/removed)."""
        ...

    def open_local(self, key: str) -> contextlib.AbstractAsyncContextManager[Path]: ...

    async def delete(self, key: str) -> None:
        """Idempotent."""
        ...

    async def exists(self, key: str) -> bool: ...

    async def list_keys(self, prefix: str) -> list[str]: ...

    @property
    def temp_dir(self) -> Path:
        """Local directory for upload spooling (same filesystem as local objects)."""
        ...


def _remove_quietly(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


class LocalObjectStorage:
    backend = "local"

    def __init__(self, base_dir: Path) -> None:
        self._base = Path(base_dir)

    @property
    def base_dir(self) -> Path:
        return self._base

    @property
    def temp_dir(self) -> Path:
        return self._base / "tmp"

    def path_for(self, key: str) -> Path:
        base = self._base.resolve()
        resolved = (base / validate_key(key)).resolve()
        if not resolved.is_relative_to(base) or resolved == base:
            raise StorageError("invalid_storage_key", "Invalid storage key.")
        return resolved

    async def put_file(self, key: str, source: Path, *, content_type: str) -> None:
        target = self.path_for(key)

        def _move() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)  # atomic within one filesystem

        try:
            await asyncio.to_thread(_move)
        except OSError:
            logger.exception("storage_write_failed")
            raise StorageError("storage_io_error", "The file could not be stored.") from None

    @asynccontextmanager
    async def open_local(self, key: str) -> AsyncIterator[Path]:
        path = self.path_for(key)
        if not await asyncio.to_thread(path.is_file):
            raise StorageError("file_missing", "The stored file is missing.")
        yield path

    async def delete(self, key: str) -> None:
        path = self.path_for(key)
        try:
            await asyncio.to_thread(path.unlink, missing_ok=True)
        except OSError:
            logger.exception("storage_delete_failed")
            raise StorageError("storage_io_error", "The file could not be deleted.") from None
        # Remove now-empty parent directories (never unrelated content), up to the base.
        parent, base = path.parent, self._base.resolve()
        while parent != base and parent.is_relative_to(base):
            try:
                await asyncio.to_thread(parent.rmdir)
            except OSError:
                break
            parent = parent.parent

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self.path_for(key).is_file)

    async def list_keys(self, prefix: str) -> list[str]:
        root = self._base.resolve()
        start = root / prefix if prefix else root

        def _walk() -> list[str]:
            if not start.is_dir():
                return []
            return sorted(p.relative_to(root).as_posix() for p in start.rglob("*") if p.is_file())

        return await asyncio.to_thread(_walk)


class S3ObjectStorage:
    """Private S3-compatible bucket (AWS S3, Cloudflare R2, MinIO). Blocking boto3 calls run in
    worker threads. Objects are never public: no ACLs are set, reads go through the API."""

    backend = "s3"

    def __init__(
        self,
        client: S3Client,
        bucket: str,
        *,
        prefix: str = "",
        temp_dir: Path,
        server_side_encryption: str | None = "AES256",
    ) -> None:
        self._client = client
        self._bucket = bucket
        self._prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        self._temp_dir = Path(temp_dir)
        self._sse = server_side_encryption

    @property
    def temp_dir(self) -> Path:
        return self._temp_dir

    def _object_key(self, key: str) -> str:
        return self._prefix + validate_key(key)

    async def _call(self, operation: str, func: Callable[[], _T]) -> _T:
        try:
            return await asyncio.to_thread(func)
        except StorageError:
            raise
        except Exception as exc:
            code = _client_error_code(exc)
            logger.warning(
                "Object storage operation failed",
                extra={"operation": operation, "error_type": type(exc).__name__, "code": code},
            )
            if code in {"NoSuchKey", "404", "NotFound"}:
                raise StorageError("file_missing", "The stored file is missing.") from None
            raise StorageError("storage_io_error", "Object storage is unavailable.") from None

    async def put_file(self, key: str, source: Path, *, content_type: str) -> None:
        object_key = self._object_key(key)
        extra: dict[str, Any] = {"ContentType": content_type}
        if self._sse:
            extra["ServerSideEncryption"] = self._sse
        try:
            # upload_file streams from disk and switches to multipart for large files.
            await self._call(
                "put",
                lambda: self._client.upload_file(
                    str(source), self._bucket, object_key, ExtraArgs=extra
                ),
            )
        finally:
            await asyncio.to_thread(_remove_quietly, source)

    @asynccontextmanager
    async def open_local(self, key: str) -> AsyncIterator[Path]:
        object_key = self._object_key(key)
        await asyncio.to_thread(self._temp_dir.mkdir, parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=self._temp_dir, suffix=".download")
        os.close(fd)
        path = Path(name)
        try:
            await self._call(
                "get", lambda: self._client.download_file(self._bucket, object_key, str(path))
            )
            yield path
        finally:
            await asyncio.to_thread(_remove_quietly, path)

    async def delete(self, key: str) -> None:
        object_key = self._object_key(key)
        await self._call(
            "delete", lambda: self._client.delete_object(Bucket=self._bucket, Key=object_key)
        )

    async def exists(self, key: str) -> bool:
        object_key = self._object_key(key)
        try:
            await self._call(
                "head", lambda: self._client.head_object(Bucket=self._bucket, Key=object_key)
            )
        except StorageError as exc:
            if exc.code == "file_missing":
                return False
            raise
        return True

    async def list_keys(self, prefix: str) -> list[str]:
        full = self._prefix + prefix

        def _list() -> list[str]:
            keys: list[str] = []
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self._bucket, Prefix=full):
                for item in page.get("Contents", []):
                    keys.append(item["Key"][len(self._prefix) :])
            return keys

        return await self._call("list", _list)


def _client_error_code(exc: BaseException) -> str | None:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code")
        return str(code) if code is not None else None
    return None


def create_object_storage(settings: Settings) -> ObjectStorage:
    if settings.storage_backend == "local":
        return LocalObjectStorage(settings.storage_dir)
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        region_name=settings.s3_region,
        aws_access_key_id=(
            settings.s3_access_key_id.get_secret_value() if settings.s3_access_key_id else None
        ),
        aws_secret_access_key=(
            settings.s3_secret_access_key.get_secret_value()
            if settings.s3_secret_access_key
            else None
        ),
        config=Config(
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=5,
            read_timeout=60,
            s3={"addressing_style": settings.s3_addressing_style},
        ),
    )
    assert settings.s3_bucket is not None  # noqa: S101 - enforced by Settings validation
    return S3ObjectStorage(
        client,
        settings.s3_bucket,
        prefix=settings.s3_prefix,
        temp_dir=settings.storage_dir / "tmp",
        server_side_encryption=settings.s3_server_side_encryption,
    )
