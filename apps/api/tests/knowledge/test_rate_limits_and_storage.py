"""Rate limits, trusted-proxy client IPs, settings validation and the S3 storage adapter
(moto in-process S3; no network, no real credentials)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from moto import mock_aws

from app.api.deps import client_ip
from app.core.config import Settings
from app.db.object_storage import LocalObjectStorage, S3ObjectStorage, validate_key
from app.knowledge.types import StorageError
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness

API = "/api/v1"
DOC = b"# Treasury\n\nWire transfers above the threshold require dual approval by finance.\n"
QUESTION = "What approval do wire transfers above the threshold require?"
BUCKET = "datapilot-test-private"


def _harness(tmp_path: Path, **overrides: Any) -> Iterator[Harness]:
    settings = make_settings(
        storage_dir=tmp_path / "s",
        chroma_persist_dir=tmp_path / "c",
        rag_min_similarity=0.2,
        llm_base_url="http://llm.test/v1",
        **overrides,
    )
    yield from build_harness(settings)


# ---------------------------------------------------------------------------- rate limits


def test_ai_rate_limit_429_with_retry_after_then_expiry(tmp_path: Path) -> None:
    for h in _harness(tmp_path, rate_limit_ai_per_user=2, rate_limit_ai_window_seconds=1):
        body = {"question": QUESTION}
        time.sleep(1 - (time.time() % 1) + 0.01)  # start of a fresh 1 s window
        codes = [h.client.post(f"{API}/knowledge/query", json=body).status_code for _ in range(3)]
        assert codes == [200, 200, 429]
        limited = h.client.post(f"{API}/knowledge/query", json=body)
        assert limited.json()["error"]["code"] == "rate_limited"
        assert int(limited.headers["retry-after"]) >= 1
        assert "Try again in" in limited.json()["error"]["message"]
        time.sleep(1.05)  # window expired
        assert h.client.post(f"{API}/knowledge/query", json=body).status_code == 200


def test_upload_and_reindex_rate_limits_are_per_user(tmp_path: Path) -> None:
    for h in _harness(tmp_path, rate_limit_upload_per_user=1, rate_limit_reindex_per_user=1):
        doc = h.upload("a.md", DOC).json()
        assert h.upload("b.md", b"# B\n\nOther text here.").status_code == 429
        csv = h.client.post(f"{API}/datasets", files={"file": ("a.csv", b"a\n1\n", "text/csv")})
        assert csv.status_code == 429  # uploads share one bucket
        assert h.client.post(f"{API}/documents/{doc['id']}/reindex").status_code == 202
        assert h.client.post(f"{API}/documents/{doc['id']}/reindex").status_code == 429
        h.as_user("bob@example.com")  # another user has their own budget
        assert h.upload("a.md", DOC).status_code == 202


def test_general_api_limit(tmp_path: Path) -> None:
    for h in _harness(tmp_path, rate_limit_api_per_user=3, rate_limit_api_window_seconds=60):
        codes = [h.client.get(f"{API}/documents").status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]


def test_redis_outage_reads_degrade_open_writes_fail_closed(tmp_path: Path) -> None:
    import logging

    records: list[logging.LogRecord] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = Collect(level=logging.WARNING)
    for h in _harness(tmp_path):
        logging.getLogger("app.core.rate_limit").addHandler(handler)
        h.client.app.state.rate_limiter.unavailable = True  # type: ignore[attr-defined]
        assert h.client.get(f"{API}/documents").status_code == 200
        # Degraded, but never silent.
        assert any(r.getMessage() == "Rate limiter unavailable" for r in records)
        logging.getLogger("app.core.rate_limit").removeHandler(handler)
        for response in (
            h.upload("a.md", DOC),
            h.client.post(f"{API}/knowledge/query", json={"question": QUESTION}),
            h.client.post(f"{API}/knowledge/conversations"),
            h.client.post(f"{API}/datasets", files={"file": ("a.csv", b"a\n1\n", "text/csv")}),
        ):
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "rate_limiter_unavailable"


# ---------------------------------------------------------------------------- client IP


def _request(peer: str, xff: str | None, trusted: list[str]) -> Any:
    headers = {"x-forwarded-for": xff} if xff is not None else {}
    settings = make_settings(trusted_proxies=trusted)
    return SimpleNamespace(
        client=SimpleNamespace(host=peer),
        headers=headers,
        app=SimpleNamespace(state=SimpleNamespace(settings=settings)),
    )


@pytest.mark.parametrize(
    ("peer", "xff", "trusted", "expected"),
    [
        ("203.0.113.9", "1.2.3.4", [], "203.0.113.9"),  # no proxies trusted: header ignored
        ("203.0.113.9", "1.2.3.4", ["10.0.0.0/8"], "203.0.113.9"),  # untrusted peer
        ("10.0.0.5", "198.51.100.7", ["10.0.0.0/8"], "198.51.100.7"),
        ("10.0.0.5", "6.6.6.6, 198.51.100.7", ["10.0.0.0/8"], "198.51.100.7"),  # spoofed left
        ("10.0.0.5", "198.51.100.7, 10.0.0.9", ["10.0.0.0/8"], "198.51.100.7"),  # proxy chain
        ("10.0.0.5", "garbage", ["10.0.0.0/8"], "10.0.0.5"),
        ("10.0.0.5", None, ["10.0.0.0/8"], "10.0.0.5"),
    ],
)
def test_client_ip_trusts_forwarded_header_only_from_trusted_proxies(
    peer: str, xff: str | None, trusted: list[str], expected: str
) -> None:
    assert client_ip(_request(peer, xff, trusted)) == expected


# ---------------------------------------------------------------------------- settings


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"storage_backend": "s3"}, "S3_BUCKET"),
        ({"storage_backend": "s3", "s3_bucket": "b", "s3_access_key_id": "k"}, "S3_ACCESS_KEY_ID"),
        ({"s3_endpoint_url": "ftp://x"}, "S3_ENDPOINT_URL"),
        ({"trusted_proxies": ["0.0.0.0/0"]}, "TRUSTED_PROXIES"),
        ({"trusted_proxies": ["not-an-ip"]}, "TRUSTED_PROXIES"),
    ],
)
def test_settings_reject_invalid_storage_and_proxy_config(
    overrides: dict[str, object], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        make_settings(**overrides)


def test_production_requires_s3_https_and_real_secrets() -> None:
    base: dict[str, object] = {
        "app_env": "production",
        "cors_origins": ["https://app.example.com"],
        "log_format": "json",
        "llm_base_url": "https://llm.example.com/v1",
        "storage_backend": "s3",
        "s3_bucket": "b",
        "s3_endpoint_url": "http://minio.internal",
        "postgres_password": "datapilot_dev_password_2026",
    }
    with pytest.raises(ValueError, match="Insecure production configuration") as excinfo:
        Settings(_env_file=None, **base)  # type: ignore[arg-type]
    message = str(excinfo.value)
    for problem in ("S3_ENDPOINT_URL must be https", "POSTGRES_PASSWORD", "REDIS_PASSWORD"):
        assert problem in message
    assert "STORAGE_BACKEND" not in message  # s3 satisfies the storage requirement
    assert "VECTOR_BACKEND" in message  # pgvector remains a tracked P1 blocker


def test_secrets_are_masked_in_settings_repr() -> None:
    settings = make_settings(
        storage_backend="s3", s3_bucket="b", s3_access_key_id="AKIA123", s3_secret_access_key="sk"
    )
    assert "AKIA123" not in repr(settings)
    assert "sk'" not in repr(settings)


# ---------------------------------------------------------------------------- object storage


@pytest.mark.parametrize(
    "key", ["", "../x", "a/../b", "/abs", "a//b", "ws/./x", ".hidden/x", "a\\b", "x" * 600]
)
def test_validate_key_rejects_unsafe_keys(key: str) -> None:
    with pytest.raises(StorageError) as excinfo:
        validate_key(key)
    assert excinfo.value.code == "invalid_storage_key"


@pytest.fixture
def s3_storage(tmp_path: Path) -> Iterator[tuple[S3ObjectStorage, Any]]:
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        storage = S3ObjectStorage(client, BUCKET, prefix="tenant-data", temp_dir=tmp_path / "tmp")
        yield storage, client


def test_s3_roundtrip_private_encrypted_and_cleaned(
    s3_storage: tuple[S3ObjectStorage, Any], tmp_path: Path
) -> None:
    storage, client = s3_storage
    source = tmp_path / "upload.part"
    source.write_bytes(b"hello,world\n")
    key = "ws/11111111-1111-4111-8111-111111111111/datasets/abc/data.csv"

    async def flow() -> None:
        await storage.put_file(key, source, content_type="text/csv")
        assert not source.exists()  # consumed
        assert await storage.exists(key)
        async with storage.open_local(key) as path:
            assert path.read_bytes() == b"hello,world\n"
            downloaded = path
        assert not downloaded.exists()  # temp download removed
        assert await storage.list_keys("ws/") == [key]
        await storage.delete(key)
        await storage.delete(key)  # idempotent
        assert not await storage.exists(key)

    asyncio.run(flow())
    # Stored under the configured prefix with server-side encryption, never public.
    asyncio.run(_put_again(storage, tmp_path, key))
    head = client.head_object(Bucket=BUCKET, Key=f"tenant-data/{key}")
    assert head["ServerSideEncryption"] == "AES256"
    assert head["ContentType"] == "text/csv"
    grants = client.get_object_acl(Bucket=BUCKET, Key=f"tenant-data/{key}")["Grants"]
    assert all("AllUsers" not in str(g.get("Grantee")) for g in grants)


async def _put_again(storage: S3ObjectStorage, tmp_path: Path, key: str) -> None:
    source = tmp_path / "again.part"
    source.write_bytes(b"x")
    await storage.put_file(key, source, content_type="text/csv")


def test_s3_missing_and_failures_map_to_safe_errors(
    s3_storage: tuple[S3ObjectStorage, Any], tmp_path: Path
) -> None:
    storage, _ = s3_storage

    async def missing() -> None:
        async with storage.open_local("ws/x/documents/none/original.md"):
            pass

    with pytest.raises(StorageError) as excinfo:
        asyncio.run(missing())
    assert excinfo.value.code == "file_missing"
    assert not list((tmp_path / "tmp").glob("*.download"))  # temp removed on failure

    broken = S3ObjectStorage(
        boto3.client("s3", region_name="us-east-1"), "no-such-bucket", temp_dir=tmp_path / "tmp"
    )
    source = tmp_path / "f.part"
    source.write_bytes(b"data")
    with pytest.raises(StorageError) as excinfo:
        asyncio.run(broken.put_file("ws/a/b", source, content_type="text/plain"))
    assert excinfo.value.code == "storage_io_error"
    assert "no-such-bucket" not in excinfo.value.message
    assert "ws/a/b" not in excinfo.value.message
    assert not source.exists()  # spool file never leaks on failure


def test_full_api_flow_on_s3_backend(tmp_path: Path) -> None:
    """Documents and datasets through the real routes with the S3 adapter (moto)."""
    from app.knowledge.runtime import build_knowledge_runtime
    from tests.knowledge.fakes import HashingEmbeddings, InMemoryVectorStore, ScriptedLLM

    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        s3 = S3ObjectStorage(client, BUCKET, temp_dir=tmp_path / "s" / "tmp")
        settings = make_settings(
            storage_dir=tmp_path / "s",
            chroma_persist_dir=tmp_path / "c",
            rag_min_similarity=0.2,
            llm_base_url="http://llm.test/v1",
        )
        import tests.knowledge.conftest as harness_module

        original = harness_module.build_knowledge_runtime

        def with_s3(*args: Any, **kwargs: Any) -> Any:
            kwargs["object_storage"] = s3
            return build_knowledge_runtime(*args, **kwargs)

        harness_module.build_knowledge_runtime = with_s3  # type: ignore[assignment]
        try:
            for h in build_harness(settings, llm=ScriptedLLM("Dual approval [S1].")):
                doc = h.upload("t.md", DOC).json()
                assert doc["status"] == "indexed"  # extracted from an S3 temp download
                ds = h.client.post(
                    f"{API}/datasets", files={"file": ("ledger.csv", b"a,b\n1,2\n", "text/csv")}
                ).json()
                assert h.client.get(f"{API}/datasets/{ds['id']}/preview").json()["rows"] == [
                    {"a": 1, "b": 2}
                ]
                keys = [o["Key"] for o in client.list_objects_v2(Bucket=BUCKET)["Contents"]]
                assert len(keys) == 2
                assert all(k.startswith(f"ws/{h.workspace_id}/") for k in keys)
                assert "storage_key" not in str(doc)
                assert keys[0] not in str(doc) + str(ds)
                answer = h.client.post(f"{API}/knowledge/query", json={"question": QUESTION})
                assert answer.json()["status"] == "answered"
                assert h.client.delete(f"{API}/documents/{doc['id']}").status_code == 204
                keys = [o["Key"] for o in client.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
                assert keys == [k for k in keys if "/datasets/" in k]
                # Nothing is kept on local disk besides the (empty) temp directory.
                local = [p for p in (tmp_path / "s").rglob("*") if p.is_file()]
                assert local == []
        finally:
            harness_module.build_knowledge_runtime = original  # type: ignore[assignment]
        _ = (HashingEmbeddings, InMemoryVectorStore)


def test_local_storage_delete_prunes_only_empty_dirs(tmp_path: Path) -> None:
    storage = LocalObjectStorage(tmp_path)
    keep = tmp_path / "ws" / "w" / "keep.txt"
    keep.parent.mkdir(parents=True)
    keep.write_text("x")
    source = tmp_path / "src"
    source.write_text("y")
    asyncio.run(storage.put_file("ws/w/datasets/d/f.csv", source, content_type="text/csv"))
    asyncio.run(storage.delete("ws/w/datasets/d/f.csv"))
    assert keep.exists()
    assert not (tmp_path / "ws" / "w" / "datasets").exists()
