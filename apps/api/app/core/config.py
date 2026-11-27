"""Application settings loaded from environment variables.

Values are read from the process environment first, then from the repository-root
``.env`` file (if present). Secrets are typed as ``SecretStr`` so they are masked in
reprs and never serialised by accident.
"""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# apps/api/app/core/config.py -> repository root. A missing file is ignored.
REPO_ROOT = Path(__file__).resolve().parents[4]
REPO_ROOT_ENV_FILE = REPO_ROOT / ".env"

Environment = Literal["development", "test", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
LogFormat = Literal["json", "console"]


class Settings(BaseSettings):
    """Typed runtime configuration. Construct via :func:`get_settings` in application code."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application -------------------------------------------------------
    app_name: str = "DataPilot AI API"
    app_env: Environment = "development"
    api_v1_prefix: str = "/api/v1"
    log_level: LogLevel = "INFO"
    log_format: LogFormat = "json"
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"],
        description="Comma-separated list of browser origins allowed to call the API.",
    )

    # --- PostgreSQL --------------------------------------------------------
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_user: str = "datapilot"
    postgres_password: SecretStr
    postgres_db: str = "datapilot"

    # --- Redis -------------------------------------------------------------
    redis_host: str = "127.0.0.1"
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_password: SecretStr | None = None
    redis_db: int = Field(default=0, ge=0)

    # --- Health checks -----------------------------------------------------
    health_check_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    # --- Knowledge: storage & ingestion (Milestone 2) ----------------------
    storage_dir: Path = Field(
        default=REPO_ROOT / "storage",
        description="Root for uploaded files and local indexes. Relative paths resolve "
        "against the repository root.",
    )
    document_max_bytes: int = Field(default=25 * 1024 * 1024, ge=1024, le=200 * 1024 * 1024)
    pdf_max_pages: int = Field(default=500, ge=1, le=5000)
    extraction_max_chars: int = Field(default=5_000_000, ge=10_000)

    # --- Knowledge: chunking -----------------------------------------------
    chunk_size_tokens: int = Field(default=450, ge=50, le=2000)
    chunk_overlap_tokens: int = Field(default=80, ge=0, le=500)
    chunk_min_tokens: int = Field(default=40, ge=1, le=500)

    # --- Knowledge: embeddings & vector store -------------------------------
    embedding_model_name: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_batch_size: int = Field(default=32, ge=1, le=512)
    embedding_device: str = "cpu"
    chroma_persist_dir: Path = Field(default=REPO_ROOT / "storage" / "chroma")
    chroma_collection_name: str = Field(
        default="datapilot_knowledge", pattern=r"^[a-zA-Z0-9_-]{3,63}$"
    )

    # --- Knowledge: retrieval & generation ----------------------------------
    rag_top_k: int = Field(default=5, ge=1, le=10)
    rag_max_top_k: int = Field(default=10, ge=1, le=10)
    rag_min_similarity: float = Field(
        default=0.40,
        ge=-1,
        le=1,
        description="Cosine-similarity floor for a retrieved chunk to count as evidence. "
        "Calibrated in docs/rag-evaluation.md for the default embedding model.",
    )
    rag_max_context_chars: int = Field(default=12_000, ge=1_000, le=100_000)
    rag_history_messages: int = Field(default=6, ge=0, le=20)
    rag_question_max_chars: int = Field(default=2_000, ge=10, le=10_000)

    # --- Knowledge: LLM provider (OpenAI-compatible chat completions) -------
    llm_base_url: str | None = Field(
        default=None,
        description="e.g. http://localhost:11434/v1 (Ollama) or a hosted OpenAI-compatible URL. "
        "Unset disables answer generation (retrieval still works).",
    )
    llm_api_key: SecretStr | None = None
    llm_model: str = "qwen2.5:3b"
    llm_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    llm_max_retries: int = Field(default=1, ge=0, le=5)
    llm_temperature: float = Field(default=0.1, ge=0, le=2)
    llm_max_tokens: int = Field(default=800, ge=16, le=8192)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors_origins(cls, origins: list[str]) -> list[str]:
        normalised: list[str] = []
        for origin in origins:
            if origin == "*":
                raise ValueError("Wildcard CORS origin is not allowed; list explicit origins.")
            if not origin.startswith(("http://", "https://")):
                raise ValueError(f"CORS origin must start with http:// or https://: {origin!r}")
            normalised.append(origin.rstrip("/"))
        return normalised

    @field_validator("redis_password", "llm_api_key", "llm_base_url", mode="before")
    @classmethod
    def _empty_string_is_none(cls, value: object) -> object:
        if value == "":
            return None
        return value

    @field_validator("storage_dir", "chroma_persist_dir")
    @classmethod
    def _resolve_against_repo_root(cls, value: Path) -> Path:
        return (value if value.is_absolute() else REPO_ROOT / value).resolve()

    @field_validator("llm_base_url")
    @classmethod
    def _validate_llm_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError("LLM_BASE_URL must start with http:// or https://")
        return value.rstrip("/")

    @model_validator(mode="after")
    def _validate_knowledge_limits(self) -> "Settings":
        if self.chunk_overlap_tokens >= self.chunk_size_tokens:
            raise ValueError("CHUNK_OVERLAP_TOKENS must be smaller than CHUNK_SIZE_TOKENS")
        if self.chunk_min_tokens > self.chunk_size_tokens:
            raise ValueError("CHUNK_MIN_TOKENS must not exceed CHUNK_SIZE_TOKENS")
        if self.rag_top_k > self.rag_max_top_k:
            raise ValueError("RAG_TOP_K must not exceed RAG_MAX_TOP_K")
        return self

    @property
    def llm_configured(self) -> bool:
        return self.llm_base_url is not None

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance (validated once, then cached)."""
    # Required fields (e.g. POSTGRES_PASSWORD) come from the environment.
    return Settings()
