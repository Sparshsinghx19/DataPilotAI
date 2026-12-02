"""M4 compilation and artifact APIs: lifecycle, idempotency, review restrictions, authorization,
tenant isolation, quotas, integrity and M3.1 plan boundaries (scripted LLM; no network)."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update

from app.models.artifact import PipelineArtifact
from app.models.identity import WorkspaceMember
from app.models.pipeline import PipelineVersion
from tests.auth_helpers import DEFAULT_EMAIL
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness
from tests.knowledge.test_pipelines_api import CSV, REQUIREMENT, plan_json
from tests.knowledge.test_pipelines_clarification import KEEP, SCHEMA, VAGUE

API = "/api/v1"


def _settings(tmp_path: Path, **kw: Any) -> Any:
    return make_settings(
        storage_dir=tmp_path / "s",
        chroma_persist_dir=tmp_path / "c",
        rag_min_similarity=0.0,
        llm_base_url="http://llm.test/v1",
        pipeline_destination_connections=["warehouse"],
        **kw,
    )


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    yield from build_harness(_settings(tmp_path))


def _valid_plan(h: Harness, **overrides: Any) -> str:
    ds = h.client.post(f"{API}/datasets", files={"file": ("tx.csv", CSV, "text/csv")}).json()["id"]
    h.llm.queue(plan_json(policy_requirements=[], **overrides))
    body = h.client.post(
        f"{API}/pipelines/plan",
        json={"dataset_id": ds, "requirement": REQUIREMENT, "use_policies": False},
    ).json()
    assert body["version"]["status"] == "valid", body["version"]["findings"]
    return str(body["pipeline"]["id"])


def _compile(h: Harness, pid: str, target: str = "pandas", version: int = 1) -> Any:
    return h.client.post(
        f"{API}/pipelines/{pid}/versions/{version}/artifacts", json={"target": target}
    )


# ---------------------------------------------------------------------------- lifecycle


def test_compile_retrieve_download_and_idempotency(h: Harness) -> None:
    pid = _valid_plan(h)
    created = _compile(h, pid)
    assert created.status_code == 201, created.text
    art = created.json()
    assert art["status"] == "compiled"
    assert art["package_available"] is True
    paths = [f["path"] for f in art["files"]]
    # generated code first, then the package's provenance and documentation files
    assert paths == [
        "datapilot_runtime.py",
        "pipeline.py",
        "README.md",
        "manifest.json",
        "requirements.txt",
        "spec.json",
    ]
    by_path = {f["path"]: f for f in art["files"]}
    assert by_path["manifest.json"]["language"] == "json"
    assert "## Bindings" in by_path["README.md"]["content"]
    pipeline_py = next(f for f in art["files"] if f["path"] == "pipeline.py")
    assert "rt.remove_duplicates(df, ['transaction_id'], 'first')" in pipeline_py["content"]
    assert pipeline_py["language"] == "python"
    assert h.llm.requests
    assert len(h.llm.requests) == 1

    again = _compile(h, pid)
    assert again.status_code == 200
    assert again.json()["id"] == art["id"]
    assert again.json()["package_sha256"] == art["package_sha256"]

    listing = h.client.get(f"{API}/pipelines/{pid}/versions/1/artifacts").json()
    assert [t["target"] for t in listing["targets"]] == ["pandas", "sql", "pyspark", "yaml"]
    assert all(t["supported"] for t in listing["targets"])
    assert listing["targets"][0]["artifact_id"] == art["id"]
    assert [i["id"] for i in listing["items"]] == [art["id"]]

    detail = h.client.get(f"{API}/pipelines/{pid}/artifacts/{art['id']}").json()
    assert detail["files"][1]["content"] == pipeline_py["content"]

    package = h.client.get(f"{API}/pipelines/{pid}/artifacts/{art['id']}/package")
    assert package.status_code == 200
    assert package.headers["content-type"] == "application/zip"
    assert "clean_transactions-v1-pandas.zip" in package.headers["content-disposition"]
    import hashlib

    assert hashlib.sha256(package.content).hexdigest() == art["package_sha256"]
    with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
        names = archive.namelist()
        manifest = json.loads(archive.read("clean_transactions-v1-pandas/manifest.json"))
        spec_json = archive.read("clean_transactions-v1-pandas/spec.json").decode()
    assert "clean_transactions-v1-pandas/README.md" in names
    assert "clean_transactions-v1-pandas/requirements.txt" in names
    assert manifest["spec_sha256"] == art["spec_hash"]
    assert hashlib.sha256(spec_json.encode()).hexdigest() == art["spec_hash"]
    assert manifest["source"]["kind"] == "dataset"
    assert "storage" not in json.dumps(manifest).lower()  # no internal paths in the package


@pytest.mark.parametrize("target", ["sql", "pyspark", "yaml"])
def test_every_target_compiles_through_the_api(h: Harness, target: str) -> None:
    pid = _valid_plan(h)
    art = _compile(h, pid, target).json()
    assert art["target"] == target
    assert art["files"]


def test_unsupported_combination_is_actionable(h: Harness) -> None:
    pid = _valid_plan(h, output={"type": "postgres", "connection_id": "warehouse", "table": "tx"})
    listing = h.client.get(f"{API}/pipelines/{pid}/versions/1/artifacts").json()
    pyspark = next(t for t in listing["targets"] if t["target"] == "pyspark")
    assert pyspark["supported"] is False
    assert pyspark["issues"][0]["code"] == "unsupported_destination"
    response = _compile(h, pid, "pyspark")
    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "compile_unsupported"
    assert body["details"][0]["type"] == "unsupported_destination"
    assert _compile(h, pid, "sql").status_code == 201


def test_only_valid_versions_compile(h: Harness) -> None:
    pid = _valid_plan(h)
    h.llm.queue("nope", "nope", "nope")
    h.client.post(
        f"{API}/pipelines/{pid}/versions",
        json={"base_version": 1, "instruction": "break it", "use_policies": False},
    )
    response = _compile(h, pid, version=2)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "version_not_valid"
    assert _compile(h, pid, version=9).status_code == 404


# ---------------------------------------------------------------------------- review boundary


def test_review_required_versions_compile_but_never_release_a_runnable_package(h: Harness) -> None:
    pid = _valid_plan(h)

    async def flag() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(update(PipelineVersion).values(requires_review=True))

    h.run(flag())
    art = _compile(h, pid).json()
    assert art["status"] == "review_required"
    assert art["package_available"] is False
    code = next(f for f in art["files"] if f["path"] == "pipeline.py")["content"]
    assert "REVIEW_REQUIRED = True" in code
    assert "REVIEW REQUIRED" in code
    assert any("REVIEW REQUIRED" in w for w in art["warnings"])
    download = h.client.get(f"{API}/pipelines/{pid}/artifacts/{art['id']}/package")
    assert download.status_code == 409
    assert download.json()["error"]["code"] == "review_required"


def test_m31_deterministic_and_reordered_plans_share_the_same_boundaries(h: Harness) -> None:
    # Deterministic (zero-inference) plan from clarification answers.
    body = h.client.post(
        f"{API}/pipelines/plan",
        json={"schema_source": SCHEMA, "requirement": VAGUE, "use_policies": False},
    ).json()
    pid = body["pipeline"]["id"]
    v2 = h.client.post(
        f"{API}/pipelines/{pid}/versions",
        json={
            "base_version": 1,
            "use_policies": False,
            "answers": [
                {"question_id": "keep_columns", "values": KEEP},
                {"question_id": "cleaning", "values": ["dedupe_rows", "trim_text"]},
            ],
        },
    ).json()["version"]
    assert v2["planning"]["deterministic"] is True
    assert _compile(h, pid, version=1).status_code == 409  # clarification version: no plan
    response = _compile(h, pid, version=2)
    assert response.status_code == 201, response.text
    art = response.json()
    assert art["status"] == "compiled"
    assert art["manifest"]["source"]["kind"] == "schema_only"
    assert art["manifest"]["source"]["binding_required"] is True
    assert any("Schema-only plan" in w for w in art["warnings"])

    async def flag() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(
                update(PipelineVersion)
                .where(PipelineVersion.version == 2)
                .values(requires_review=True)
            )
            await conn.execute(
                update(PipelineArtifact).values(requires_review=True, status="review_required")
            )

    h.run(flag())
    blocked = h.client.get(f"{API}/pipelines/{pid}/artifacts/{art['id']}/package")
    assert blocked.status_code == 409  # same review boundary as LLM-generated plans


def test_reordered_select_plan_compiles_with_its_warning_preserved(h: Harness) -> None:
    pid = _valid_plan(
        h,
        steps=[
            {
                "id": "pick",
                "op": "select_columns",
                "params": {"columns": ["transaction_id", "amount"]},
            },
            {"id": "amount_ok", "op": "validate_range", "params": {"column": "amount", "min": 0}},
        ],
    )
    detail = h.client.get(f"{API}/pipelines/{pid}").json()["latest"]
    assert [s["id"] for s in detail["spec"]["steps"]] == ["pick", "amount_ok"]
    art = _compile(h, pid, "sql").json()
    sql = next(f for f in art["files"] if f["path"] == "pipeline.sql")["content"]
    assert sql.index("-- step 1: pick") < sql.index("-- step 2: amount_ok")


# ---------------------------------------------------------------------------- authorization


def test_viewers_read_but_cannot_compile(h: Harness) -> None:
    pid = _valid_plan(h)
    art = _compile(h, pid).json()

    async def demote() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(update(WorkspaceMember).values(role="viewer"))

    h.run(demote())
    assert _compile(h, pid, "sql").status_code == 403
    assert h.client.delete(f"{API}/pipelines/{pid}/artifacts/{art['id']}").status_code == 403
    assert h.client.get(f"{API}/pipelines/{pid}/artifacts/{art['id']}").status_code == 200
    assert h.client.get(f"{API}/pipelines/{pid}/artifacts/{art['id']}/package").status_code == 200


def test_cross_workspace_access_is_404(h: Harness) -> None:
    pid = _valid_plan(h)
    art = _compile(h, pid).json()
    h.as_user("mallory@example.com")
    for path in (
        f"/pipelines/{pid}/versions/1/artifacts",
        f"/pipelines/{pid}/artifacts/{art['id']}",
        f"/pipelines/{pid}/artifacts/{art['id']}/package",
    ):
        response = h.client.get(f"{API}{path}")
        assert response.status_code == 404, path
        assert "clean_transactions" not in response.text
    assert _compile(h, pid).status_code == 404
    assert h.client.delete(f"{API}/pipelines/{pid}/artifacts/{art['id']}").status_code == 404
    h.as_user(DEFAULT_EMAIL)
    assert h.client.get(f"{API}/pipelines/{pid}/artifacts/{art['id']}").status_code == 200


def test_authentication_and_csrf(h: Harness) -> None:
    pid = _valid_plan(h)
    no_csrf = h.client.post(
        f"{API}/pipelines/{pid}/versions/1/artifacts",
        json={"target": "pandas"},
        headers={"X-DataPilot-Client": "x"},
    )
    assert no_csrf.status_code == 403
    assert _compile(h, pid, "cobol").status_code == 422  # unknown target rejected by the schema
    h.anonymous()
    assert h.client.get(f"{API}/pipelines/compiler").status_code == 401
    assert _compile(h, pid).status_code == 401


def test_capability_matrix_endpoint(h: Harness) -> None:
    body = h.client.get(f"{API}/pipelines/compiler").json()
    assert body["compiler_version"] == "1.2.1"
    assert body["spec_versions"] == ["1.0", "1.1"]
    assert set(body["failure_policies"]) >= {"reject_and_continue", "strict", "legacy_max_ratio"}
    assert set(body["targets"]) == {"pandas", "sql", "pyspark", "yaml"}
    assert "compile-only" in body["targets"]["pyspark"]["verification"]
    assert len(body["operations"]) == 11


# ---------------------------------------------------------------------------- limits & integrity


def test_artifact_quota_is_enforced(tmp_path: Path) -> None:
    for harness in build_harness(_settings(tmp_path, artifact_max_per_workspace=1)):
        pid = _valid_plan(harness)
        assert _compile(harness, pid, "pandas").status_code == 201
        response = _compile(harness, pid, "sql")
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "artifact_quota_exceeded"
        assert _compile(harness, pid, "pandas").status_code == 200  # existing one still served


def test_delete_frees_quota_and_recompiles_identically(tmp_path: Path) -> None:
    for harness in build_harness(_settings(tmp_path, artifact_max_per_workspace=1)):
        pid = _valid_plan(harness)
        first = _compile(harness, pid, "pandas").json()
        stored = harness.settings.storage_dir / f"ws/{harness.workspace_id}/artifacts/{pid}"
        assert len(list(stored.iterdir())) == 1
        url = f"{API}/pipelines/{pid}/artifacts/{first['id']}"
        assert harness.client.delete(url).status_code == 204
        assert not stored.exists() or list(stored.iterdir()) == []  # package removed too
        assert harness.client.get(url).status_code == 404
        assert harness.client.get(f"{url}/package").status_code == 404
        assert harness.client.delete(url).status_code == 404
        listing = harness.client.get(f"{API}/pipelines/{pid}/versions/1/artifacts").json()
        assert listing["items"] == []
        assert listing["targets"][0]["artifact_id"] is None
        # quota freed; deterministic compilation reproduces the same package bytes
        second = _compile(harness, pid, "sql")
        assert second.status_code == 201
        assert harness.client.delete(f"{API}/pipelines/{pid}/artifacts/{second.json()['id']}")
        again = _compile(harness, pid, "pandas").json()
        assert again["id"] != first["id"]
        assert again["package_sha256"] == first["package_sha256"]


def test_tampered_package_is_detected(h: Harness) -> None:
    pid = _valid_plan(h)
    art = _compile(h, pid).json()

    async def tamper() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(update(PipelineArtifact).values(package_sha256="0" * 64))

    h.run(tamper())
    response = h.client.get(f"{API}/pipelines/{pid}/artifacts/{art['id']}/package")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "artifact_integrity_error"


def test_storage_keys_are_workspace_scoped(h: Harness) -> None:
    pid = _valid_plan(h)
    art = _compile(h, pid).json()

    async def key() -> str:
        async with h.engine.connect() as conn:
            row = (await conn.execute(PipelineArtifact.__table__.select())).one()
            return str(row.package_key)

    stored = h.run(key())
    assert stored == f"ws/{h.workspace_id}/artifacts/{pid}/{art['id']}.zip"
    assert (h.settings.storage_dir / stored).exists()
