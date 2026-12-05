from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# `backend/app/core/config.py` -> repo root is three parents up from `app/core`.
_REPO_ROOT = Path(__file__).resolve().parents[3]
_ENV_FILES = (str(_REPO_ROOT / ".env"), ".env")


class Settings(BaseSettings):
    """Application settings loaded from environment variables / .env file.

    Strict $0-cost stack: Groq-only LLM, local fastembed embeddings.
    Supports both standard PostgreSQL 16 (Docker) and Supabase Free Tier
    PostgreSQL 17 + pgvector through the IPv4 connection pooler.
    """

    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application Runtime ---
    app_env: Literal["development", "test", "production"] = Field("development", alias="APP_ENV")
    app_name: str = Field("SupplyPatch", alias="APP_NAME")
    app_version: str = Field("0.1.0", alias="APP_VERSION")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        "INFO", alias="LOG_LEVEL"
    )
    log_format: Literal["json", "console"] = Field("json", alias="LOG_FORMAT")
    cors_origins: str = Field(
        "http://localhost:5173,http://127.0.0.1:5173",
        alias="CORS_ORIGINS",
    )

    # --- Chaos / Fault Injection Lab Safety Switch ---
    # Defaults to False. /api/v1/chaos/* routes are NOT mounted unless True.
    enable_chaos_lab: bool = Field(False, alias="ENABLE_CHAOS_LAB")
    chaos_lock_max_ttl_seconds: int = Field(120, ge=1, le=120, alias="CHAOS_LOCK_MAX_TTL_SECONDS")

    # --- PostgreSQL Dual-Role (Supabase Free Tier or local Docker pgvector) ---
    postgres_host: str = Field("localhost", alias="POSTGRES_HOST")
    postgres_port: int = Field(5432, ge=1, le=65535, alias="POSTGRES_PORT")
    postgres_db: str = Field("supplypatch", alias="POSTGRES_DB")
    postgres_superuser: str = Field("postgres", alias="POSTGRES_SUPERUSER")
    postgres_superuser_password: str = Field(
        "postgres_local_dev_only",
        alias="POSTGRES_SUPERUSER_PASSWORD",
    )

    # Role 1: Operational Read/Write Role (WMS/OMS APIs, Chaos Lab, Patch Executor)
    db_app_user: str = Field("supplypatch_app", alias="DB_APP_USER")
    db_app_password: str = Field("supplypatch_app_dev_pass", alias="DB_APP_PASSWORD")
    database_url: str = Field(alias="DATABASE_URL")

    # Role 2: Strictly Read-Only Diagnostic Role (Triage Copilot SQL Runner ONLY)
    db_readonly_user: str = Field("supplypatch_readonly", alias="DB_READONLY_USER")
    db_readonly_password: str = Field(
        "supplypatch_ro_dev_pass",
        alias="DB_READONLY_PASSWORD",
    )
    database_readonly_url: str = Field(alias="DATABASE_READONLY_URL")

    # Migration-only session pooler URL (port 5432) used by Alembic in T0.3.
    # Falls back to DATABASE_URL when omitted (local Docker development).
    direct_url: str = Field("", alias="DIRECT_URL")

    # Connection Pool & Statement Timeouts
    db_ssl_require: bool = Field(False, alias="DB_SSL_REQUIRE")
    db_diagnostic_statement_timeout_ms: int = Field(
        3000,
        ge=100,
        le=30000,
        alias="DB_DIAGNOSTIC_STATEMENT_TIMEOUT_MS",
    )
    db_app_statement_timeout_ms: int = Field(
        10000,
        ge=100,
        le=60000,
        alias="DB_APP_STATEMENT_TIMEOUT_MS",
    )
    db_pool_size: int = Field(5, ge=1, le=50, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(5, ge=0, le=50, alias="DB_MAX_OVERFLOW")
    db_pool_recycle_seconds: int = Field(300, ge=30, le=3600, alias="DB_POOL_RECYCLE_SECONDS")

    # --- Triage Copilot LLM Provider (Groq Free Tier ONLY, $0 cost) ---
    # Options: groq | mock (tests always override to mock)
    llm_provider: Literal["groq", "mock"] = Field("groq", alias="LLM_PROVIDER")
    llm_timeout_seconds: int = Field(30, ge=1, le=120, alias="LLM_TIMEOUT_SECONDS")
    llm_max_retries: int = Field(1, ge=0, le=3, alias="LLM_MAX_RETRIES")
    llm_temperature: float = Field(0.1, ge=0.0, le=2.0, alias="LLM_TEMPERATURE")

    groq_api_key: str = Field(alias="GROQ_API_KEY")
    groq_fallback_api_key: str = Field("", alias="GROQ_FALLBACK_API_KEY")
    groq_model: str = Field("llama-3.3-70b-versatile", alias="GROQ_MODEL")

    # --- Runbook Hybrid RAG Embeddings (local fastembed, zero API cost) ---
    # Options: local_fastembed | mock (tests always override to mock)
    embedding_provider: Literal["local_fastembed", "mock"] = Field(
        "local_fastembed", alias="EMBEDDING_PROVIDER"
    )
    embedding_model: str = Field("BAAI/bge-small-en-v1.5", alias="EMBEDDING_MODEL")
    embedding_dimensions: int = Field(384, ge=1, le=4096, alias="EMBEDDING_DIMENSIONS")

    # --- Patch Approval & Rate-Limit Security ---
    patch_approval_secret: str = Field(alias="PATCH_APPROVAL_SECRET")
    patch_approval_ttl_seconds: int = Field(600, ge=60, le=600, alias="PATCH_APPROVAL_TTL_SECONDS")
    rate_limit_triage_per_minute: int = Field(12, ge=1, alias="RATE_LIMIT_TRIAGE_PER_MINUTE")
    rate_limit_chaos_per_minute: int = Field(20, ge=1, alias="RATE_LIMIT_CHAOS_PER_MINUTE")

    # --- Frontend (Vite) ---
    vite_api_base_url: str = Field(
        "http://localhost:8000/api/v1",
        alias="VITE_API_BASE_URL",
    )
    vite_app_title: str = Field("SupplyPatch Control Tower", alias="VITE_APP_TITLE")

    @field_validator(
        "database_url",
        "database_readonly_url",
        "direct_url",
        mode="before",
    )
    @classmethod
    def _normalize_postgres_url(cls, value: object) -> object:
        """Accept postgres:// / postgresql:// and force the asyncpg driver."""
        if not isinstance(value, str):
            return value
        value = value.strip()
        if not value:
            return value
        if value.startswith("postgres://"):
            value = "postgresql+asyncpg://" + value.removeprefix("postgres://")
        elif value.startswith("postgresql://"):
            value = "postgresql+asyncpg://" + value.removeprefix("postgresql://")
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("Database URLs must use the postgresql+asyncpg:// scheme")
        return value

    @property
    def migration_database_url(self) -> str:
        """URL Alembic should use (session pooler preferred for DDL)."""
        return self.direct_url or self.database_url


settings = Settings()
