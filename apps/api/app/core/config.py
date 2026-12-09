"""Application settings loaded from environment variables.

Values are read from the process environment first, then from the repository-root
``.env`` file (if present). Secrets are typed as ``SecretStr`` so they are masked in
reprs and never serialised by accident.
"""

import ipaddress
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# apps/api/app/core/config.py -> repository root. A missing file is ignored.
REPO_ROOT = Path(__file__).resolve().parents[4]
REPO_ROOT_ENV_FILE = REPO_ROOT / ".env"

Environment = Literal["development", "test", "production"]
# Values shipped in .env.example / docs; never acceptable in production.
_WEAK_SECRETS = frozenset({"", "datapilot", "datapilot_dev_password_2026", "change-me", "password"})
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
LogFormat = Literal["json", "console"]


def _is_local_host(host: str) -> bool:
    """Loopback or private-network address: TLS is the operator's choice there (e.g. Compose)."""
    if host in {"localhost", "postgres", "redis"}:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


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
    postgres_ssl: bool = Field(
        default=False,
        description="Verified TLS to PostgreSQL (hosted databases such as Neon). Production "
        "refuses plaintext connections to a non-local host.",
    )

    # --- Redis -------------------------------------------------------------
    redis_host: str = "127.0.0.1"
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_password: SecretStr | None = None
    redis_db: int = Field(default=0, ge=0)
    redis_ssl: bool = Field(
        default=False,
        description="Verified TLS to Redis (hosted Redis such as Upstash). Production refuses "
        "plaintext connections to a non-local host.",
    )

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
    # sentence_transformers: PyTorch (local development default). onnx: the same model run with
    # ONNX Runtime via fastembed (identical vectors, ~5x less memory; small hosted instances).
    embedding_backend: Literal["sentence_transformers", "onnx"] = "sentence_transformers"
    embedding_threads: int | None = Field(default=None, ge=1, le=64)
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
    llm_provider: Literal["openai_compatible", "ollama", "gemini"] = Field(
        default="openai_compatible",
        description="openai_compatible: POST {LLM_BASE_URL}/chat/completions (any vendor). "
        "ollama: Ollama's native /api/chat (JSON-schema format, think switch, num_ctx); "
        "LLM_BASE_URL is then the server root, e.g. http://127.0.0.1:11434. "
        "gemini: Google's OpenAI-compatible endpoint "
        "(https://generativelanguage.googleapis.com/v1beta/openai) with the thinking switch "
        "mapped to reasoning_effort; always external (LLM_EXTERNAL=true required).",
    )
    llm_context_tokens: int = Field(
        default=8192, ge=1024, le=262_144, description="Context window (Ollama num_ctx)."
    )
    llm_think: bool | None = Field(
        default=None,
        description="Default thinking switch for reasoning models (Ollama provider) when a "
        "request does not set one; unset keeps the model default.",
    )
    llm_api_key: SecretStr | None = None
    llm_model: str = "qwen2.5:3b"
    llm_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    llm_max_retries: int = Field(default=1, ge=0, le=5)
    llm_temperature: float = Field(default=0.1, ge=0, le=2)
    llm_max_tokens: int = Field(default=800, ge=16, le=8192)
    llm_external: bool = Field(
        default=False,
        description="The LLM endpoint is operated by a third party (e.g. Gemini). Document "
        "excerpts and policy notes are then sent only for workspaces that opted in "
        "(external AI consent); without consent, answers are retrieval-only. Local or private "
        "endpoints (Ollama, self-hosted) leave this false.",
    )
    llm_document_content_allowed: bool = Field(
        default=True,
        description="False: document excerpts and policy notes are never sent to the LLM, and "
        "external AI consent cannot be turned on. Knowledge answers stay retrieval-only and "
        "planning runs without policy content. Use for providers whose terms allow using "
        "prompts for their own purposes (e.g. free tiers).",
    )
    llm_provider_label: str = Field(
        default="the configured AI provider",
        max_length=80,
        description="Provider name shown in the consent disclosure, e.g. Google Gemini.",
    )
    global_ai_requests_per_day: int = Field(
        default=0, ge=0, description="Deployment-wide LLM calls per UTC day; 0 = unlimited."
    )

    # --- Authentication & sessions (Milestone 2.5) -------------------------
    session_cookie_secure: bool | None = Field(
        default=None,
        description="Secure flag on the session cookie. Unset: on in production, off in "
        "development/test (plain-http localhost). Production refuses false.",
    )
    session_idle_days: int = Field(default=14, ge=1, le=90)
    session_absolute_days: int = Field(default=30, ge=1, le=365)
    password_min_length: int = Field(default=12, ge=8, le=64)
    rate_limit_login_per_ip: int = Field(default=10, ge=1)
    rate_limit_login_per_email: int = Field(default=5, ge=1)
    rate_limit_login_window_seconds: int = Field(default=15 * 60, ge=1)
    rate_limit_register_per_ip: int = Field(default=5, ge=1)
    rate_limit_register_window_seconds: int = Field(default=60 * 60, ge=1)

    # --- Rate limits for authenticated APIs (Redis fixed windows) ------------
    rate_limit_api_per_user: int = Field(default=300, ge=1)
    rate_limit_api_window_seconds: int = Field(default=60, ge=1)
    rate_limit_upload_per_user: int = Field(default=30, ge=1)
    rate_limit_upload_window_seconds: int = Field(default=3600, ge=1)
    rate_limit_ai_per_user: int = Field(default=30, ge=1)
    rate_limit_ai_window_seconds: int = Field(default=60, ge=1)
    rate_limit_reindex_per_user: int = Field(default=20, ge=1)
    rate_limit_reindex_window_seconds: int = Field(default=3600, ge=1)
    trusted_proxies: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Comma-separated IPs/CIDRs of reverse proxies whose X-Forwarded-For is "
        "honoured. Empty: the socket peer address is the client IP.",
    )

    # --- Workspace quotas ----------------------------------------------------
    quota_max_datasets: int = Field(default=100, ge=0)
    quota_max_documents: int = Field(default=200, ge=0)
    quota_max_storage_bytes: int = Field(default=1024**3, ge=0)
    quota_max_chunks: int = Field(default=50_000, ge=0)
    quota_ai_requests_per_day: int = Field(default=500, ge=0)
    quota_ai_tokens_per_month: int = Field(default=2_000_000, ge=0)
    quota_max_concurrent_ai: int = Field(default=2, ge=1)
    quota_max_concurrent_ingestion: int = Field(default=3, ge=1)
    dataset_max_bytes: int = Field(default=50 * 1024 * 1024, ge=1024, le=1024**3)

    # --- Pipeline planning (Milestone 3) -------------------------------------
    pipeline_max_inference_attempts: int = Field(
        default=3, ge=1, le=5, description="LLM calls per plan, including corrections."
    )
    pipeline_llm_max_tokens: int = Field(default=2048, ge=256, le=8192)
    pipeline_llm_temperature: float = Field(default=0.0, ge=0, le=1)
    pipeline_llm_think: bool | None = Field(
        default=False,
        description="Thinking for reasoning models (Ollama provider): false = off (measured "
        "faster with equal validity, see docs), true = on, unset = model default.",
    )
    pipeline_requirement_max_chars: int = Field(default=4000, ge=100, le=8000)
    pipeline_policy_top_k: int = Field(default=6, ge=1, le=10)
    pipeline_policy_max_chars: int = Field(default=6000, ge=500, le=20_000)
    pipeline_prompt_max_columns: int = Field(default=200, ge=1, le=500)
    pipeline_structured_output: Literal["json_schema", "json_object", "none"] = Field(
        default="json_schema",
        description="How structured output is requested from the provider; the response is "
        "always validated with Pydantic regardless.",
    )
    pipeline_destination_connections: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Admin-registered Postgres connection ids a plan may write to "
        "(comma-separated). Credentials are resolved by the M6 worker, never stored in specs.",
    )

    # --- Compiled artifacts (Milestone 4) -------------------------------------
    artifact_max_per_workspace: int = Field(
        default=200, ge=1, le=100_000, description="Stored compiled packages per workspace."
    )
    artifact_max_package_bytes: int = Field(default=2 * 1024 * 1024, ge=64 * 1024, le=50 * 1024**2)

    # --- Data intelligence (Milestone 4.1): bounds of the record-level analysis -------------
    intelligence_max_rows: int = Field(default=50_000, ge=100, le=1_000_000)
    intelligence_max_columns: int = Field(default=200, ge=1, le=500)
    intelligence_max_checks: int = Field(default=20_000, ge=100, le=1_000_000)
    intelligence_time_budget_seconds: float = Field(default=10.0, gt=0, le=120)
    intelligence_max_concurrent: int = Field(default=2, ge=1, le=16)

    # --- Validation and readiness (Milestone 5) ---------------------------------------
    validation_max_concurrent: int = Field(default=2, ge=1, le=8)
    # An isolated, disposable PostgreSQL database for synthetic SQL verification (each run uses
    # a throwaway schema). Never the system-of-record or a customer database. Unset: SQL
    # semantics are reported as not executed.
    validation_sql_url: SecretStr | None = None

    # --- Execution (Milestone 6, docs/execution.md) -----------------------------------
    # "docker": every run of generated code (managed execution and M5 synthetic tests) happens
    # in the hardened runner container. "process": a bounded local subprocess, for unit tests and
    # machines without Docker only; it is not a security boundary and production refuses it.
    # "disabled": no code runs; managed execution is unavailable and synthetic evidence is
    # reported as unavailable (never as passed).
    execution_sandbox: Literal["docker", "process", "disabled"] = "docker"
    execution_runner_image: str = Field(
        default="datapilot-runner:1",
        pattern=r"^[a-z0-9][a-z0-9._/-]{0,120}(:[A-Za-z0-9._-]{1,64})?$",
    )
    execution_docker_bin: str = "docker"
    execution_queue_name: str = Field(default="datapilot-executions", pattern=r"^[a-z0-9-]{1,64}$")
    execution_timeout_seconds: int = Field(default=300, ge=5, le=3600)
    execution_memory_mb: int = Field(default=768, ge=128, le=16384)
    execution_cpus: float = Field(default=1.0, gt=0, le=8)
    execution_pids_limit: int = Field(default=64, ge=16, le=1024)
    execution_tmpfs_mb: int = Field(default=256, ge=16, le=8192)
    execution_max_input_bytes: int = Field(default=64 * 1024 * 1024, ge=1024)
    execution_max_input_rows: int = Field(default=1_000_000, ge=1)
    execution_max_input_columns: int = Field(default=500, ge=1)
    execution_max_output_bytes: int = Field(default=64 * 1024 * 1024, ge=1024)
    execution_max_diagnostic_bytes: int = Field(default=16_000, ge=1024, le=1_000_000)
    execution_max_events: int = Field(default=100, ge=10, le=1000)
    execution_max_concurrent_per_workspace: int = Field(default=2, ge=1, le=50)
    execution_max_queued_global: int = Field(default=20, ge=1, le=10_000)
    execution_max_attempts: int = Field(default=3, ge=1, le=10)
    execution_heartbeat_seconds: int = Field(default=5, ge=1, le=60)
    execution_stale_after_seconds: int = Field(default=120, ge=15, le=3600)
    execution_requeue_after_seconds: int = Field(default=300, ge=30, le=86_400)
    execution_approval_ttl_hours: int = Field(default=168, ge=1, le=24 * 90)
    execution_output_retention_days: int = Field(default=30, ge=1, le=3650)
    rate_limit_execute_per_user: int = Field(default=30, ge=1)
    rate_limit_execute_window_seconds: int = Field(default=3600, ge=1)
    # Transient-failure retries wait base * 2^(attempt-1) seconds (+ up to 25% jitter).
    execution_retry_base_seconds: int = Field(default=15, ge=1, le=3600)
    execution_retry_max_delay_seconds: int = Field(default=600, ge=1, le=86_400)

    # --- Operations (Milestone 7, docs/operations.md) ---------------------------------
    # The scheduler process (``python -m app.operations.scheduler``) polls PostgreSQL; schedules
    # are never held only in memory. Granularity is one poll interval.
    scheduler_poll_seconds: float = Field(default=15.0, ge=1, le=300)
    # Shortest allowed gap between two occurrences of one schedule (interval and cron).
    schedule_min_interval_seconds: int = Field(default=300, ge=60, le=86_400)
    # An occurrence more than this late is "missed" (handled by the schedule's misfire policy).
    schedule_misfire_grace_seconds: int = Field(default=300, ge=30, le=86_400)
    # Missed occurrences recorded individually after downtime (the rest are counted, not run).
    schedule_max_missed_recorded: int = Field(default=10, ge=1, le=100)
    schedule_max_per_workspace: int = Field(default=50, ge=1, le=1000)
    # A claimed-but-unfinished occurrence is re-processed after this lease (crash recovery).
    schedule_claim_lease_seconds: int = Field(default=120, ge=15, le=3600)
    # Warn this long before a schedule's approval expires.
    schedule_approval_warning_hours: int = Field(default=24, ge=1, le=24 * 30)
    # A component whose heartbeat is older than this is reported unavailable.
    operations_heartbeat_stale_seconds: int = Field(default=90, ge=15, le=3600)
    # Retention: resolved alerts and finished schedule occurrences older than this are removed.
    operations_retention_days: int = Field(default=180, ge=7, le=3650)
    monitoring_max_rules_per_workspace: int = Field(default=50, ge=1, le=500)

    # --- Registration, email verification and bot protection (M8) -----------
    registration_enabled: bool = Field(
        default=True,
        description="Self-service sign-up. Production requires email verification, an email "
        "sender, bot protection and a global daily cap before it may be enabled.",
    )
    require_email_verification: bool = Field(
        default=False, description="Sign-in requires a verified email address."
    )
    email_backend: Literal["none", "console", "brevo"] = Field(
        default="none",
        description="none: no email (verification and reset unavailable); console: log a "
        "redacted notice (development); brevo: Brevo transactional API.",
    )
    brevo_api_key: SecretStr | None = None
    email_from_address: str | None = None
    email_from_name: str = Field(default="DataPilot AI", max_length=80)
    public_app_url: str = Field(
        default="http://localhost:3000",
        description="Browser origin of the web app, used to build links in emails.",
    )
    email_verification_ttl_hours: int = Field(default=24, ge=1, le=168)
    password_reset_ttl_minutes: int = Field(default=30, ge=5, le=240)
    turnstile_site_key: str | None = None
    turnstile_secret_key: SecretStr | None = None
    global_registrations_per_day: int = Field(
        default=0, ge=0, description="Deployment-wide sign-ups per UTC day; 0 = unlimited."
    )
    global_emails_per_day: int = Field(
        default=0, ge=0, description="Deployment-wide emails per UTC day; 0 = unlimited."
    )
    rate_limit_email_per_address: int = Field(default=3, ge=1)
    rate_limit_email_window_seconds: int = Field(default=3600, ge=60)
    rate_limit_recovery_per_ip: int = Field(default=10, ge=1)
    rate_limit_recovery_window_seconds: int = Field(default=3600, ge=60)

    # --- Trusted frontend proxy (M8) -------------------------------------------
    proxy_shared_secret: SecretStr | None = Field(
        default=None,
        description="Shared secret the web app's same-origin API proxy sends in "
        "X-DataPilot-Proxy-Auth. Only with it is X-DataPilot-Client-IP trusted as the client "
        "address (rate limits). Server-side only; never a NEXT_PUBLIC_ variable.",
    )

    # --- Scheduling availability (M8) -----------------------------------------
    scheduling_enabled: bool = Field(
        default=True,
        description="False when no scheduler process runs (e.g. free hosting): creating or "
        "resuming schedules is refused instead of accepting runs that never happen.",
    )

    # --- Backends (production requires the P1 implementations) -------------
    vector_backend: Literal["chroma", "pgvector"] = "chroma"
    storage_backend: Literal["local", "s3"] = "local"
    s3_bucket: str | None = None
    s3_prefix: str = Field(default="", max_length=200, pattern=r"^[A-Za-z0-9/_.-]*$")
    s3_region: str | None = None
    s3_endpoint_url: str | None = Field(
        default=None, description="Custom endpoint for R2/MinIO; unset for AWS S3."
    )
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_addressing_style: Literal["auto", "virtual", "path"] = "auto"
    s3_server_side_encryption: Literal["AES256", "aws:kms"] | None = "AES256"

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

    @field_validator("pipeline_destination_connections", mode="before")
    @classmethod
    def _parse_connections(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("pipeline_destination_connections")
    @classmethod
    def _validate_connections(cls, values: list[str]) -> list[str]:
        for value in values:
            if not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", value):
                raise ValueError(f"Invalid PIPELINE_DESTINATION_CONNECTIONS id: {value!r}")
        return values

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _parse_trusted_proxies(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("trusted_proxies")
    @classmethod
    def _validate_trusted_proxies(cls, values: list[str]) -> list[str]:
        for value in values:
            try:
                network = ipaddress.ip_network(value, strict=False)
            except ValueError:
                raise ValueError(f"TRUSTED_PROXIES entry is not an IP or CIDR: {value!r}") from None
            if network.prefixlen == 0:
                raise ValueError("TRUSTED_PROXIES must not trust every address")
        return values

    @field_validator(
        "redis_password",
        "llm_api_key",
        "llm_base_url",
        "s3_bucket",
        "s3_region",
        "s3_endpoint_url",
        "s3_access_key_id",
        "s3_secret_access_key",
        "s3_server_side_encryption",
        "brevo_api_key",
        "email_from_address",
        "turnstile_site_key",
        "turnstile_secret_key",
        "proxy_shared_secret",
        mode="before",
    )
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
        if self.session_idle_days > self.session_absolute_days:
            raise ValueError("SESSION_IDLE_DAYS must not exceed SESSION_ABSOLUTE_DAYS")
        if self.email_backend == "brevo" and (
            self.brevo_api_key is None or not self.email_from_address
        ):
            raise ValueError("EMAIL_BACKEND=brevo requires BREVO_API_KEY and EMAIL_FROM_ADDRESS")
        if self.llm_provider == "gemini" and not self.llm_external:
            raise ValueError("LLM_PROVIDER=gemini is a third-party service: set LLM_EXTERNAL=true")
        if self.require_email_verification and self.email_backend == "none":
            raise ValueError("REQUIRE_EMAIL_VERIFICATION needs an EMAIL_BACKEND")
        if (self.turnstile_site_key is None) != (self.turnstile_secret_key is None):
            raise ValueError("Set both TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY, or neither")
        if not self.public_app_url.startswith(("http://", "https://")):
            raise ValueError("PUBLIC_APP_URL must start with http:// or https://")
        if self.storage_backend == "s3":
            if not self.s3_bucket:
                raise ValueError("STORAGE_BACKEND=s3 requires S3_BUCKET")
            if (self.s3_access_key_id is None) != (self.s3_secret_access_key is None):
                raise ValueError(
                    "Set both S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY, or neither "
                    "(to use the platform's credential chain)"
                )
        if self.s3_endpoint_url is not None and not self.s3_endpoint_url.startswith(
            ("http://", "https://")
        ):
            raise ValueError("S3_ENDPOINT_URL must start with http:// or https://")
        return self

    @model_validator(mode="after")
    def _validate_production(self) -> "Settings":
        """Refuse to start production with insecure or single-node-only configuration."""
        if not self.is_production:
            return self
        problems: list[str] = []
        if any(not origin.startswith("https://") for origin in self.cors_origins):
            problems.append("CORS_ORIGINS must all be https://")
        if self.session_cookie_secure is False:
            problems.append("SESSION_COOKIE_SECURE must not be false")
        if self.log_format != "json":
            problems.append("LOG_FORMAT must be json")
        if self.llm_base_url is None:
            problems.append("LLM_BASE_URL must be set")
        elif not self.llm_base_url.startswith("https://"):
            problems.append("LLM_BASE_URL must be https://")
        if self.vector_backend == "chroma":
            problems.append("VECTOR_BACKEND=chroma is single-writer; pgvector is required (P1)")
        if self.storage_backend == "local":
            problems.append("STORAGE_BACKEND=local is not shared storage; use s3")
        if self.s3_endpoint_url is not None and not self.s3_endpoint_url.startswith("https://"):
            problems.append("S3_ENDPOINT_URL must be https://")
        if self.postgres_password.get_secret_value() in _WEAK_SECRETS:
            problems.append("POSTGRES_PASSWORD is a development placeholder")
        if self.redis_password is None or self.redis_password.get_secret_value() in _WEAK_SECRETS:
            problems.append("REDIS_PASSWORD must be set to a non-placeholder value")
        if self.execution_sandbox == "process":
            problems.append("EXECUTION_SANDBOX=process is not an isolation boundary; use docker")
        if not self.postgres_ssl and not _is_local_host(self.postgres_host):
            problems.append("POSTGRES_SSL must be true for a non-local database host")
        if not self.redis_ssl and not _is_local_host(self.redis_host):
            problems.append("REDIS_SSL must be true for a non-local Redis host")
        if not self.public_app_url.startswith("https://"):
            problems.append("PUBLIC_APP_URL must be https://")
        if self.email_backend == "console":
            problems.append("EMAIL_BACKEND=console logs links; use brevo or none")
        if self.llm_external and self.global_ai_requests_per_day == 0:
            problems.append("LLM_EXTERNAL requires GLOBAL_AI_REQUESTS_PER_DAY > 0")
        if self.registration_enabled:
            missing = [
                name
                for name, ok in (
                    ("REQUIRE_EMAIL_VERIFICATION=true", self.require_email_verification),
                    ("EMAIL_BACKEND=brevo", self.email_backend == "brevo"),
                    ("TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY", self.turnstile_configured),
                    ("GLOBAL_REGISTRATIONS_PER_DAY > 0", self.global_registrations_per_day > 0),
                    ("GLOBAL_EMAILS_PER_DAY > 0", self.global_emails_per_day > 0),
                )
                if not ok
            ]
            if missing:
                problems.append(
                    "REGISTRATION_ENABLED requires "
                    + ", ".join(missing)
                    + " (or set REGISTRATION_ENABLED=false)"
                )
        if problems:
            raise ValueError("Insecure production configuration: " + "; ".join(problems))
        return self

    @property
    def turnstile_configured(self) -> bool:
        return bool(self.turnstile_site_key) and self.turnstile_secret_key is not None

    @property
    def email_configured(self) -> bool:
        if self.email_backend == "brevo":
            return self.brevo_api_key is not None and bool(self.email_from_address)
        return self.email_backend == "console"

    @property
    def cookie_secure(self) -> bool:
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return self.is_production

    @property
    def session_cookie_name(self) -> str:
        # The __Host- prefix (Secure, Path=/, no Domain) pins the cookie to the API host.
        return "__Host-dp_session" if self.cookie_secure else "dp_session"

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
