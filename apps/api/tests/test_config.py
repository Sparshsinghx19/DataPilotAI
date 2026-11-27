import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.db.postgres import build_database_url
from tests.conftest import make_settings


def test_missing_postgres_password_fails_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)

    with pytest.raises(ValidationError, match="postgres_password"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_cors_origins_parse_from_comma_separated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "x")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000, https://app.example.com/ ,")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.cors_origins == ["http://localhost:3000", "https://app.example.com"]


@pytest.mark.parametrize("origin", ["*", "localhost:3000", "ftp://example.com"])
def test_invalid_cors_origins_are_rejected(origin: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(cors_origins=[origin])


def test_secrets_are_masked_in_repr_and_database_url() -> None:
    settings = make_settings(postgres_password="s3cr3t-value", redis_password="r3dis-value")

    assert "s3cr3t-value" not in repr(settings)
    assert "r3dis-value" not in repr(settings)
    url = build_database_url(settings)
    assert "s3cr3t-value" not in str(url)
    assert url.password == "s3cr3t-value"
    assert url.drivername == "postgresql+asyncpg"


def test_empty_redis_password_is_treated_as_unset() -> None:
    assert make_settings(redis_password="").redis_password is None


def test_production_disables_interactive_docs() -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app

    # model_copy skips validation: a fully valid production configuration needs the P1
    # backends (pgvector, S3), which the production validator demands.
    production = make_settings().model_copy(update={"app_env": "production"})
    with TestClient(create_app(production)) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
