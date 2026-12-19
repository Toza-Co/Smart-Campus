"""Centralized, fail-fast application configuration.

All runtime configuration for the Smart Campus backend is declared here as a
strictly typed ``pydantic-settings`` model. Values are read from (in order of
increasing priority):

1. Field defaults declared below
2. The repository-root ``.env`` (useful for native runs from ``backend/``)
3. A ``.env`` in the current working directory
4. Real process environment variables (e.g. injected by Docker Compose)

The module instantiates a single global ``settings`` object at import time.
If any value is missing or invalid, a detailed ``pydantic.ValidationError`` is
raised and the application refuses to start.

Usage::

    from app.core.config import settings

    settings.DATABASE_URL
    settings.OPENAI_API_KEY.get_secret_value()
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Any, List, Literal, Optional
from urllib.parse import quote

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# backend/app/core/config.py -> parents[3] == repository root
_REPO_ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"

EnvironmentName = Literal["development", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LLMProviderName = Literal["fake", "openai_compatible"]
EmbeddingBackend = Literal["local", "fake"]
AuthMode = Literal["dev", "none"]
RouterMode = Literal["llm", "passthrough"]
TeamsQaRetrievalMode = Literal["auto", "on", "off"]

# Substrings that identify template / placeholder secrets from .env.example
_PLACEHOLDER_MARKERS = ("placeholder", "your_", "changeme", "change_me")
# Default DB password shipped in .env.example - must never reach production
_DEFAULT_DB_PASSWORD = "campus_secret_2026"
_ASYNC_PG_SCHEME = "postgresql+asyncpg"


class Settings(BaseSettings):
    """Strictly typed runtime configuration for the Smart Campus API."""

    model_config = SettingsConfigDict(
        env_file=(_REPO_ROOT_ENV, ".env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        str_strip_whitespace=True,
        # Never echo raw input values in errors: they may contain secrets/DSNs
        hide_input_in_errors=True,
    )

    # ------------------------------------------------------------------ #
    # Application metadata (static; not expected to come from the env)
    # ------------------------------------------------------------------ #
    PROJECT_NAME: str = Field(
        "Smart Campus API", description="Human-readable API title."
    )
    PROJECT_DESCRIPTION: str = Field(
        "Unified backend for the Smart Campus platform: smart parking, "
        "virtual advising, internships and AI-powered services.",
        description="Description shown in the OpenAPI docs.",
    )
    VERSION: str = Field("0.1.0", description="API version.")
    SERVICE_NAME: str = Field("smart-campus-api", description="Service identifier.")
    API_V1_PREFIX: str = Field("/api/v1", description="Route prefix for v1 endpoints.")

    # ------------------------------------------------------------------ #
    # Environment & logging
    # ------------------------------------------------------------------ #
    ENVIRONMENT: EnvironmentName = Field(
        "development",
        description="Runtime environment: development | staging | production.",
    )
    DEBUG: bool = Field(
        False, description="Enable FastAPI debug mode. Forbidden in production."
    )
    LOG_LEVEL: LogLevel = Field("INFO", description="Root log level.")

    # ------------------------------------------------------------------ #
    # Database (PostgreSQL + pgvector)
    # ------------------------------------------------------------------ #
    POSTGRES_USER: str = Field(
        ..., min_length=1, description="Database user (required)."
    )
    POSTGRES_PASSWORD: SecretStr = Field(
        ..., description="Database password (required)."
    )
    POSTGRES_SERVER: str = Field(
        "postgres",
        min_length=1,
        description="DB host: 'postgres' in Docker, 'localhost' natively.",
    )
    POSTGRES_PORT: int = Field(5432, ge=1, le=65535, description="Database TCP port.")
    POSTGRES_DB: str = Field(..., min_length=1, description="Database name (required).")
    DATABASE_URL: Optional[str] = Field(
        None,
        repr=False,  # contains the password; keep it out of repr()/logs
        description="Async DSN. Auto-built from POSTGRES_* when omitted or empty.",
    )
    DB_POOL_SIZE: int = Field(
        5, ge=1, description="Connections kept open in the shared database pool."
    )
    DB_MAX_OVERFLOW: int = Field(
        10,
        ge=0,
        description="Extra connections allowed above DB_POOL_SIZE under load.",
    )

    # ------------------------------------------------------------------ #
    # AI & LLM services
    # ------------------------------------------------------------------ #
    OPENAI_API_KEY: SecretStr = Field(SecretStr(""), description="OpenAI API key.")
    HUGGINGFACE_API_KEY: SecretStr = Field(
        SecretStr(""), description="Hugging Face access token."
    )
    DEFAULT_EMBEDDING_MODEL: str = Field(
        "text-embedding-3-small",
        min_length=1,
        description="Default embedding model id.",
    )
    DEFAULT_LLM_MODEL: str = Field(
        "gpt-4o-mini", min_length=1, description="Default chat/LLM model id."
    )
    LLM_PROVIDER: LLMProviderName = Field(
        "fake",
        description="LLM backend: 'fake' (deterministic, offline) or "
        "'openai_compatible' (OpenAI, Gemini, Groq, OpenRouter, Ollama...).",
    )
    LLM_BASE_URL: str = Field(
        "https://api.openai.com/v1",
        min_length=1,
        description="Base URL of an OpenAI-compatible API (without /chat/completions).",
    )
    LLM_API_KEY: SecretStr = Field(
        SecretStr(""),
        description="API key for LLM_BASE_URL (may be empty for local Ollama).",
    )
    LLM_TIMEOUT_SECONDS: float = Field(
        30.0,
        gt=0,
        description="Per-request timeout (connect/read/write) for LLM calls.",
    )
    LLM_MAX_RETRIES: int = Field(
        2,
        ge=0,
        le=10,
        description="Retries after the first attempt on transient errors.",
    )
    LLM_RETRY_BACKOFF_SECONDS: float = Field(
        0.5,
        ge=0,
        description="Base delay for exponential backoff between retries.",
    )
    LLM_RETRY_MAX_BACKOFF_SECONDS: float = Field(
        8.0,
        ge=0,
        description="Upper bound for a single backoff / Retry-After wait.",
    )
    LLM_TEMPERATURE: float = Field(0.2, ge=0, le=2, description="Sampling temperature.")
    LLM_MAX_TOKENS: int = Field(1024, ge=1, description="Max tokens per completion.")

    # ------------------------------------------------------------------ #
    # RAG ingestion: chunking & embedding
    # ------------------------------------------------------------------ #
    EMBEDDING_MODEL: str = Field(
        "BAAI/bge-m3",
        min_length=1,
        description="Embedding model id used by the ingestion pipeline (bge-m3).",
    )
    EMBEDDING_MODEL_REVISION: Optional[str] = Field(
        # Commit of BAAI/bge-m3 "main" on the Hugging Face Hub (unchanged since
        # 2024-07-03, verified 2026-11-30). Pinning it keeps the cached snapshot
        # and the stored vectors on the same weights. Empty = follow "main".
        "5617a9f61b028005a4858fdac845db406aefb181",
        description="Hugging Face revision (commit hash) of EMBEDDING_MODEL.",
    )
    EMBEDDING_DIM: int = Field(
        1024, ge=1, description="Dense embedding dimensionality produced by the model."
    )
    EMBED_BATCH_SIZE: int = Field(
        16, ge=1, description="Number of texts embedded in a single model batch."
    )
    CHUNK_TOKENS: int = Field(
        500, ge=1, description="Target token count per knowledge chunk."
    )
    CHUNK_OVERLAP_TOKENS: int = Field(
        50, ge=0, description="Token overlap between consecutive chunks of a file."
    )
    CHUNK_MAX_TOKENS: int = Field(
        600,
        ge=1,
        description=(
            "Hard upper bound per chunk (content budget, not the model "
            "window); the embedder window is larger to leave room for the "
            "hoisted label sentence and <s>/</s>. Overlap and oversized "
            "units are trimmed to fit."
        ),
    )

    # ------------------------------------------------------------------ #
    # RAG retrieval service
    # ------------------------------------------------------------------ #
    EMBEDDING_BACKEND: EmbeddingBackend = Field(
        "local",
        description="Query embedding backend: 'local' (BAAI/bge-m3 on CPU) or 'fake'.",
    )
    RETRIEVAL_TOP_K: int = Field(
        20, ge=1, description="Default number of chunks returned by retrieval search."
    )
    RETRIEVAL_MAX_TOP_K: int = Field(
        50, ge=1, description="Maximum allowed top_k per retrieval search request."
    )
    RETRIEVAL_EF_SEARCH: int = Field(
        10,
        ge=1,
        description=(
            "pgvector hnsw.ef_search candidate pool size for retrieval. "
            "See docs/retrieval_tuning.md: 10 is the smallest measured ef "
            "reaching forced-HNSW recall@10 >= 0.95; on the 279-chunk dev "
            "corpus the unforced planner prefers a sequential scan, so this "
            "setting is inert until the corpus grows."
        ),
    )
    RETRIEVAL_DENSE_MIN_SCORE: Optional[float] = Field(
        None,
        description=(
            "Dense-path relevance floor: minimum cosine similarity a chunk needs "
            "when re-ranking is off. None = no floor. Never compared with the "
            "re-ranker's logit threshold. No data-backed value exists yet."
        ),
    )
    RETRIEVAL_MAX_QUERY_CHARS: int = Field(
        2000,
        ge=1,
        description="Maximum allowed character length for a retrieval query.",
    )

    # ------------------------------------------------------------------ #
    # Past internship Q&A from Teams as a retrieval source (Task 2.16)
    # ------------------------------------------------------------------ #
    TEAMS_QA_RETRIEVAL: TeamsQaRetrievalMode = Field(
        "auto",
        description=(
            "Past internship Q&A source (campus_knowledge.source_type='teams_qa'): "
            "'auto' searches it only when such rows exist (checked at most every "
            "TEAMS_QA_AVAILABILITY_TTL_SECONDS), 'on' always, 'off' never. "
            "Changing it needs a restart, not a rebuild."
        ),
    )
    TEAMS_QA_TOP_K: int = Field(
        2,
        ge=1,
        le=10,
        description=(
            "Maximum past Q&A pairs added after the document chunks for an "
            "internships question. They never replace document chunks."
        ),
    )
    TEAMS_QA_MIN_SCORE: float = Field(
        0.6,
        ge=-1.0,
        le=1.0,
        description=(
            "Minimum cosine similarity between the question and a stored past "
            "question for the pair to be used (see docs/teams_qa_ingest.md)."
        ),
    )
    TEAMS_QA_AVAILABILITY_TTL_SECONDS: float = Field(
        300.0,
        ge=0.0,
        description="How long 'auto' caches whether any Teams Q&A rows exist.",
    )

    # ------------------------------------------------------------------ #
    # RAG re-ranking & relevance threshold (Task 3.8)
    # ------------------------------------------------------------------ #
    RERANKER_ENABLED: bool = Field(
        False,
        description=(
            "Enable cross-encoder re-ranking and relevance threshold filtering "
            "after candidate vector retrieval. Off by default: on CPU it cost "
            "40-55 s per question (docs/reranker_evaluation.md). When enabled, "
            "the model is loaded only by the startup warm-up."
        ),
    )
    RERANKER_MODEL: str = Field(
        "BAAI/bge-reranker-v2-m3",
        min_length=1,
        description="Hugging Face model id for the multilingual cross-encoder re-ranker.",
    )
    RERANKER_TOP_K: int = Field(
        5,
        ge=1,
        description="Maximum number of top-ranked chunks passed to answer generation.",
    )
    RERANKER_THRESHOLD: float = Field(
        -1.5,
        description=(
            "Minimum raw BGE cross-encoder relevance logit score required for a "
            "re-ranked chunk to be considered relevant evidence."
        ),
    )
    RERANKER_BATCH_SIZE: int = Field(
        20,
        ge=1,
        description="Batch size used when scoring query-document pairs on CPU.",
    )
    RERANKER_MAX_LENGTH: int = Field(
        512,
        ge=32,
        le=8192,
        description="Maximum token sequence length for cross-encoder pair scoring.",
    )

    # ------------------------------------------------------------------ #
    # ------------------------------------------------------------------ #
    # Chat endpoint & orchestration (Task 7.2)
    # ------------------------------------------------------------------ #
    CHAT_MAX_MESSAGE_CHARS: int = Field(
        4000,
        ge=1,
        description="Maximum allowed character length for a user chat message.",
    )
    CHAT_HISTORY_TURNS: int = Field(
        10,
        ge=0,
        description="Maximum number of recent user/assistant messages loaded as history.",
    )
    CHAT_HISTORY_MAX_CHARS: int = Field(
        6000,
        ge=0,
        description="Maximum total character budget for loaded conversation history.",
    )
    CHAT_CONTEXT_CHUNKS: int = Field(
        5,
        ge=1,
        description="Number of knowledge chunks retrieved per chat turn.",
    )
    SSE_HEARTBEAT_SECONDS: float = Field(
        15.0,
        gt=0,
        description="Idle seconds before sending an SSE ': ping' heartbeat comment.",
    )

    # ------------------------------------------------------------------ #
    # Intent classification & query router (Task 3.4)
    # ------------------------------------------------------------------ #
    ROUTER_MODE: RouterMode = Field(
        "passthrough",
        description=(
            "Active intent router mode: 'passthrough' (default until live eval "
            "sign-off) or 'llm' (Task 3.4 LLM + optional keyword pre-check router)."
        ),
    )
    ROUTER_CONFIDENCE_THRESHOLD: float = Field(
        0.7,
        ge=0.0,
        le=1.0,
        description="Minimum confidence required to route without asking a clarifying question.",
    )
    ROUTER_TIMEOUT_SECONDS: float = Field(
        8.0,
        gt=0,
        description="Per-attempt asyncio timeout in seconds for the router LLM call.",
    )
    ROUTER_HISTORY_TURNS: int = Field(
        4,
        ge=0,
        description="Number of recent user/assistant turns included as router context.",
    )
    ROUTER_MAX_MESSAGE_CHARS: int = Field(
        1000,
        ge=1,
        description="Maximum character length of the user message sent to the intent router.",
    )
    ROUTER_KEYWORD_PRECHECK: bool = Field(
        False,
        description="Enable high-precision keyword pre-check before calling the router LLM.",
    )

    # ------------------------------------------------------------------ #
    # Authentication & student identity (Task 7.3 / Task 7.9 stand-in)
    # ------------------------------------------------------------------ #
    AUTH_MODE: AuthMode = Field(
        "none",
        description=(
            "Authentication mode: 'none' (default, rejects unauthenticated requests) "
            "or 'dev' (accepts X-Student-Id header in development only)."
        ),
    )

    # ------------------------------------------------------------------ #
    # Teams bot (Task 7.16): see docs/teams_bot.md
    # ------------------------------------------------------------------ #
    TEAMS_BOT_ENABLED: bool = Field(
        False,
        description=(
            "Off switch for POST /api/v1/teams/messages. False: the route "
            "returns a fixed response and does no work."
        ),
    )
    BOT_APP_ID: str = Field(
        "", description="Azure Bot (Entra app registration) client id."
    )
    BOT_APP_SECRET: SecretStr = Field(
        SecretStr(""), description="Client secret of the Azure Bot app registration."
    )
    BOT_TENANT_ID: str = Field(
        "", description="Entra tenant id of the single-tenant Azure Bot."
    )
    BOT_AUTH_DISABLED: bool = Field(
        False,
        description=(
            "Skip Azure token verification for the local Agents Playground. "
            "Allowed only when ENVIRONMENT=development; startup fails otherwise."
        ),
    )
    TEAMS_SERVICE_HOURS_TEXT: str = Field(
        "The assistant is available during testing hours only.",
        description="Service hours sentence included in the bot's fallback reply.",
    )
    TEAMS_GUIDELINES_URL: str = Field(
        "",
        description="Link to the official internship guidelines, used in the fallback reply.",
    )
    TEAMS_MAX_QUESTION_CHARS: int = Field(
        1000,
        ge=1,
        description="Longer questions get a 'please shorten' reply, no LLM call.",
    )
    TEAMS_USER_RATE_LIMIT: int = Field(
        5, ge=1, description="Questions allowed per Teams user per rate window."
    )
    TEAMS_GLOBAL_RATE_LIMIT: int = Field(
        20, ge=1, description="Questions allowed across all users per rate window."
    )
    TEAMS_RATE_WINDOW_SECONDS: float = Field(
        60.0, gt=0, description="Sliding window used by both bot rate limits."
    )
    TEAMS_ACK_AFTER_SECONDS: float = Field(
        4.0,
        ge=0,
        description="Send a short 'working on it' note if the answer takes longer.",
    )
    TEAMS_ANSWER_TIMEOUT_SECONDS: float = Field(
        90.0,
        gt=0,
        description="Give up on the answer and send the fallback after this.",
    )
    TEAMS_HEALTH_WAIT_SECONDS: float = Field(
        2.0,
        gt=0,
        description=(
            "How long the bot waits for the LLM health check; a slower check "
            "is treated as unknown and the question goes ahead."
        ),
    )

    # ------------------------------------------------------------------ #
    # Async transcript upload (Task 7.3 Part B)
    # ------------------------------------------------------------------ #
    TRANSCRIPT_UPLOAD_ENABLED: bool = Field(
        False,
        description="Enable POST /api/v1/transcripts/upload (404 feature_disabled when False).",
    )
    TRANSCRIPT_MAX_MB: int = Field(
        10,
        ge=1,
        description="Maximum allowed PDF file size in megabytes for transcript upload.",
    )
    TRANSCRIPT_MAX_PAGES: int = Field(
        30,
        ge=1,
        description="Maximum allowed page count for uploaded transcript PDFs.",
    )
    TRANSCRIPT_WORKER_CONCURRENCY: int = Field(
        2,
        ge=1,
        description="Maximum concurrent background transcript parsing workers.",
    )
    TRANSCRIPT_JOB_TIMEOUT_SECONDS: float = Field(
        120.0,
        gt=0,
        description="Timeout in seconds for a single background transcript upload job.",
    )

    # ------------------------------------------------------------------ #
    # Server & networking
    # ------------------------------------------------------------------ #
    BACKEND_HOST: str = Field(
        "0.0.0.0", min_length=1, description="Backend bind address."
    )
    BACKEND_PORT: int = Field(8000, ge=1, le=65535, description="Backend port.")
    FRONTEND_PORT: int = Field(3000, ge=1, le=65535, description="Frontend port.")
    # NoDecode: read the raw string so we can accept comma-separated values
    # instead of pydantic-settings' default JSON decoding for list fields.
    ALLOWED_ORIGINS: Annotated[List[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"],
        description="CORS allow-list. Comma-separated string or JSON array in the env.",
    )

    # ------------------------------------------------------------------ #
    # Smart parking
    # ------------------------------------------------------------------ #
    PARKING_STREAM_SOURCE: str = Field(
        "test_footage.mp4",
        min_length=1,
        description="Video file, stream URL or camera index.",
    )

    # ================================================================== #
    # Field validators
    # ================================================================== #
    @field_validator("ENVIRONMENT", mode="before")
    @classmethod
    def _normalize_environment(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: Any) -> Any:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("POSTGRES_PASSWORD")
    @classmethod
    def _password_not_empty(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("must not be empty")
        return value

    @field_validator("LLM_PROVIDER", mode="before")
    @classmethod
    def _normalize_llm_provider(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("AUTH_MODE", mode="before")
    @classmethod
    def _normalize_auth_mode(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("ROUTER_MODE", mode="before")
    @classmethod
    def _normalize_router_mode(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("RETRIEVAL_DENSE_MIN_SCORE")
    @classmethod
    def _validate_dense_min_score(cls, value: Optional[float]) -> Optional[float]:
        import math

        if value is not None and not math.isfinite(float(value)):
            raise ValueError("RETRIEVAL_DENSE_MIN_SCORE must be a finite number")
        return value

    @field_validator("RERANKER_THRESHOLD")
    @classmethod
    def _validate_reranker_threshold(cls, value: float) -> float:
        import math

        fval = float(value)
        if not math.isfinite(fval):
            raise ValueError("RERANKER_THRESHOLD must be a finite number")
        return fval

    @field_validator("LLM_BASE_URL")
    @classmethod
    def _validate_llm_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError(
                f"invalid LLM_BASE_URL {value!r}: must start with http:// or https://"
            )
        return cleaned

    @field_validator("ALLOWED_ORIGINS", mode="before")
    @classmethod
    def _parse_allowed_origins(cls, value: Any) -> Any:
        """Accept ``"a,b,c"``, a JSON array string, or an actual list."""
        if isinstance(value, str):
            raw = value.strip()
            if raw.startswith("["):
                value = json.loads(raw)
            else:
                value = raw.split(",")
        if isinstance(value, (list, tuple)):
            # Normalise: trim whitespace, drop empties and trailing slashes
            return [str(o).strip().rstrip("/") for o in value if str(o).strip()]
        return value

    @field_validator("ALLOWED_ORIGINS")
    @classmethod
    def _validate_origins(cls, origins: List[str]) -> List[str]:
        if not origins:
            raise ValueError("must contain at least one origin")
        for origin in origins:
            if origin == "*":
                raise ValueError(
                    "wildcard '*' is not allowed in ALLOWED_ORIGINS when credentials "
                    "are enabled; specify explicit http:// or https:// origins"
                )
            if not origin.startswith(("http://", "https://")):
                raise ValueError(
                    f"invalid origin {origin!r}: must start with http:// or https://"
                )
        return origins

    # ================================================================== #
    # Model validators (cross-field rules)
    # ================================================================== #
    @model_validator(mode="after")
    def _assemble_database_url(self) -> "Settings":
        """Build DATABASE_URL from POSTGRES_* when omitted.

        Validates the scheme otherwise.
        """
        if not self.DATABASE_URL:
            user = quote(self.POSTGRES_USER, safe="")
            password = quote(self.POSTGRES_PASSWORD.get_secret_value(), safe="")
            self.DATABASE_URL = (
                f"{_ASYNC_PG_SCHEME}://{user}:{password}"
                f"@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
            )
        elif not self.DATABASE_URL.startswith(f"{_ASYNC_PG_SCHEME}://"):
            raise ValueError(
                f"DATABASE_URL must use the '{_ASYNC_PG_SCHEME}://' scheme"
            )
        return self

    @model_validator(mode="after")
    def _enforce_auth_mode_safety(self) -> "Settings":
        """Reject dev-only header authentication in staging or production."""
        if self.AUTH_MODE == "dev" and self.ENVIRONMENT in ("staging", "production"):
            raise ValueError(
                f"AUTH_MODE='dev' is forbidden when ENVIRONMENT={self.ENVIRONMENT!r}; "
                "X-Student-Id header stand-in may only be used in development"
            )
        return self

    @model_validator(mode="after")
    def _enforce_teams_bot_safety(self) -> "Settings":
        """Guard the Teams bot settings (Task 7.16).

        ``BOT_AUTH_DISABLED`` (local Agents Playground only) is rejected
        outside development, like ``AUTH_MODE='dev'``. With the bot enabled and
        auth on, the app id, secret and tenant must be set. Messages name the
        missing settings and never include any value.
        """
        if self.BOT_AUTH_DISABLED and self.ENVIRONMENT != "development":
            raise ValueError(
                f"BOT_AUTH_DISABLED=true is forbidden when "
                f"ENVIRONMENT={self.ENVIRONMENT!r}; skipping Azure token "
                "verification is only allowed in development"
            )
        if self.TEAMS_BOT_ENABLED and not self.BOT_AUTH_DISABLED:
            missing = [
                name
                for name, value in (
                    ("BOT_APP_ID", self.BOT_APP_ID),
                    ("BOT_APP_SECRET", self.BOT_APP_SECRET.get_secret_value()),
                    ("BOT_TENANT_ID", self.BOT_TENANT_ID),
                )
                if not value.strip()
            ]
            if missing:
                raise ValueError(
                    "TEAMS_BOT_ENABLED=true needs " + ", ".join(missing) + " "
                    "(see docs/teams_bot.md); set TEAMS_BOT_ENABLED=false to "
                    "run without the bot"
                )
        return self

    @model_validator(mode="after")
    def _require_llm_api_key(self) -> "Settings":
        """A key-protected LLM endpoint needs LLM_API_KEY outside development.

        The Colab server rejects requests without the shared key, so starting
        without one would only break chat later. The ``fake`` provider needs no
        key. Placeholder values are rejected in production by
        :meth:`_enforce_production_safety`. The message never includes the value.
        """
        if (
            self.LLM_PROVIDER == "openai_compatible"
            and self.ENVIRONMENT in ("staging", "production")
            and not self.LLM_API_KEY.get_secret_value()
        ):
            raise ValueError(
                f"LLM_API_KEY is required when LLM_PROVIDER='openai_compatible' "
                f"and ENVIRONMENT={self.ENVIRONMENT!r}; create it in the "
                "Kubernetes Secret (see docs/llm_kubernetes.md)"
            )
        return self

    @model_validator(mode="after")
    def _enforce_production_safety(self) -> "Settings":
        """Reject insecure development defaults when ENVIRONMENT=production."""
        if self.ENVIRONMENT != "production":
            return self

        problems: list[str] = []
        if self.DEBUG:
            problems.append("DEBUG must be False")
        if self.POSTGRES_PASSWORD.get_secret_value() == _DEFAULT_DB_PASSWORD:
            problems.append("POSTGRES_PASSWORD must not be the .env.example default")
        for name in ("OPENAI_API_KEY", "HUGGINGFACE_API_KEY", "LLM_API_KEY"):
            secret = getattr(self, name).get_secret_value().lower()
            if any(marker in secret for marker in _PLACEHOLDER_MARKERS):
                problems.append(f"{name} is still a placeholder value")
        if "*" in self.ALLOWED_ORIGINS:
            problems.append("ALLOWED_ORIGINS must not contain '*'")

        if problems:
            raise ValueError(
                "Insecure production configuration: " + "; ".join(problems)
            )
        return self

    # ================================================================== #
    # Convenience helpers
    # ================================================================== #
    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def is_development(self) -> bool:
        return self.ENVIRONMENT == "development"

    def safe_summary(self) -> dict[str, Any]:
        """Non-sensitive snapshot of the configuration, safe for logging."""
        return {
            "environment": self.ENVIRONMENT,
            "debug": self.DEBUG,
            "log_level": self.LOG_LEVEL,
            "db_host": f"{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}",
            "db_name": self.POSTGRES_DB,
            "allowed_origins": self.ALLOWED_ORIGINS,
            "openai_key_set": bool(self.OPENAI_API_KEY.get_secret_value()),
            "huggingface_key_set": bool(self.HUGGINGFACE_API_KEY.get_secret_value()),
            "embedding_model": self.DEFAULT_EMBEDDING_MODEL,
            "llm_model": self.DEFAULT_LLM_MODEL,
            "llm_provider": self.LLM_PROVIDER,
            "llm_base_url": self.LLM_BASE_URL,
            "llm_key_set": bool(self.LLM_API_KEY.get_secret_value()),
        }


def _load_settings() -> Settings:
    """Instantiate Settings, printing a clear banner before failing fast."""
    try:
        return Settings()  # type: ignore[call-arg]  # required fields come from the env
    except ValidationError as exc:
        sys.stderr.write(
            f"\n[config] FATAL: invalid configuration ({exc.error_count()} error(s)). "
            "Fix your environment variables / .env file and restart.\n\n"
        )
        raise


# Global singleton - import this everywhere: `from app.core.config import settings`
settings: Settings = _load_settings()


def get_settings() -> Settings:
    """FastAPI dependency returning the global settings singleton."""
    return settings


if __name__ == "__main__":
    # Pre-flight check: `python -m app.core.config`
    # Importing this module already validated everything (or raised -> exit 1).
    # Used by the container entrypoint so that a bad config stops the container
    # instead of letting uvicorn's multi-worker supervisor respawn crashing workers.
    print(f"[config] OK: configuration valid -> {settings.safe_summary()}")
