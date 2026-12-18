"""Application settings loaded from GOSMART_AGENT_* with Graphite GoSmart Account fallbacks."""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]
_ROOT_ENV_FILE = PROJECT_ROOT / ".env"
_TESTS_ENV_FILE = PROJECT_ROOT / "tests" / ".env"


def _resolve_env_files() -> tuple[Path, ...]:
    """Resolve .env files: project-root .env first, then tests/.env during pytest runs."""
    env_files: list[Path] = [_ROOT_ENV_FILE]
    if "pytest" in sys.modules:
        env_files.append(_TESTS_ENV_FILE)
    cwd_env = Path(".env").resolve()
    if cwd_env not in (_ROOT_ENV_FILE, _TESTS_ENV_FILE):
        env_files.append(cwd_env)
    return tuple(env_files)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GOSMART_AGENT_",
        populate_by_name=True,
        env_file=_resolve_env_files(),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Server Core Settings
    APP_NAME: str = Field(default="GoSmart Graphite Agent", description="Application display name")
    APP_VERSION: str = Field(default="0.1.0", description="Application semantic version")
    DEBUG: bool = Field(default=False, description="Enable debug diagnostics")
    DEV_MODE: bool = Field(
        default=False,
        description=(
            "Enable development mode (relaxes Neo4j offline connectivity and enables in-memory session fallback)"
        ),
    )
    HOST: str = Field(default="0.0.0.0", description="FastAPI host binding")
    PORT: int = Field(default=8087, description="FastAPI HTTP port (default 8087 to avoid Graphite 8086)")
    RELOAD: bool = Field(default=True, description="Uvicorn auto-reload")
    API_V1_PREFIX: str = Field(default="/api/v1", description="REST API v1 prefix")

    # Logging Configuration (structlog & 7-day rotation)
    LOG_LEVEL: str = Field(default="INFO", description="Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)")
    LOG_FORMAT: str = Field(default="json", description="Console log format: 'json' or 'console'")
    LOG_DIR: str = Field(default="./logs", description="Directory for rotating log files")
    LOG_FILE: str = Field(default="gosmart_agent.log", description="Base log filename")
    LOG_ROTATION_DAYS: int = Field(default=7, description="Auto-rotate log files every N days")
    LOG_BACKUP_COUNT: int = Field(default=8, description="Number of rotated backup files to retain")
    LOG_TO_FILE: bool = Field(default=True, description="Enable rotating file logging")

    # Shared GoSmart Account Graph Database (Neo4j — gosmart-graphite database)
    DB_CONNECTION_URI: str = Field(
        default="bolt://localhost:7687",
        validation_alias=AliasChoices(
            "GOSMART_AGENT_DB_CONNECTION_URI",
            "GOSMART_GS_DB_CONNECTION_URI",
            "NEO4J_URI",
        ),
        description="Neo4j connection URI (shared with gosmart-graphite)",
    )
    DB_USER: str = Field(
        default="neo4j",
        validation_alias=AliasChoices(
            "GOSMART_AGENT_DB_USER",
            "GOSMART_GS_DB_USER",
            "NEO4J_USERNAME",
        ),
        description="Neo4j username",
    )
    DB_PASSWORD: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "GOSMART_AGENT_DB_PASSWORD",
            "GOSMART_GS_DB_PASSWORD",
            "NEO4J_PASSWORD",
        ),
        description="Neo4j password (empty string when NEO4J_AUTH=none)",
    )
    DB_DATABASE: str = Field(
        default="neo4j",
        validation_alias=AliasChoices(
            "GOSMART_AGENT_DB_DATABASE",
            "GOSMART_GS_DB_DATABASE",
            "NEO4J_DATABASE",
        ),
        description="Neo4j database name",
    )
    DB_MAX_CONNECTION_LIFETIME: int = Field(default=3600, description="Max connection lifetime in seconds")
    DB_MAX_CONNECTION_POOL_SIZE: int = Field(default=50, description="Max connection pool size")
    DB_AURA_INSTANCE_ID: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices(
            "GOSMART_AGENT_DB_AURA_INSTANCE_ID",
            "GOSMART_GS_DB_AURA_INSTANCE_ID",
            "AURA_INSTANCEID",
        ),
        description="Optional Neo4j Aura Instance ID metadata",
    )
    DB_AURA_INSTANCE_NAME: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices(
            "GOSMART_AGENT_DB_AURA_INSTANCE_NAME",
            "GOSMART_GS_DB_AURA_INSTANCE_NAME",
            "AURA_INSTANCENAME",
        ),
        description="Optional Neo4j Aura Instance Name metadata",
    )

    # Genkit LLM Inference Configuration (Env-Driven)
    INFERENCE_PROVIDER: str = Field(
        default="googleai",
        description="Genkit inference provider: 'googleai', 'vertexai', or 'ollama'",
    )
    INFERENCE_MODEL: str = Field(
        default="gemini-3.1-flash-lite",
        description="Genkit inference model name (e.g. 'gemini-3.1-flash-lite' in dev, 'medgemma2' in prod)",
    )
    INFERENCE_SERVER_URL: str = Field(
        default="http://localhost:11434",
        description="Base URL for Ollama or custom local inference endpoints",
    )
    SYSTEM_PROMPT: Optional[str] = Field(
        default=None,
        description="Optional full override for the default MCP-first Genkit system instruction",
    )
    SYSTEM_PROMPT_EXTRA: Optional[str] = Field(
        default=None,
        description="Optional additional system instructions appended to the default MCP-first prompt",
    )
    GOOGLE_AI_API_KEY: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices(
            "GOSMART_AGENT_GOOGLE_AI_API_KEY",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "GOOGLE_GENAI_API_KEY",
        ),
        description="Google AI Studio / Gemini API key",
    )
    VERTEX_AI_API_KEY: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices(
            "GOSMART_AGENT_VERTEX_AI_API_KEY",
            "GOSMART_GS_VERTEX_AI_API_KEY",
        ),
        description=(
            "Google Cloud / Vertex AI API key (also accepted as Google AI fallback when GOOGLE_AI_API_KEY is unset)"
        ),
    )
    VERTEX_AI_LOCATION: str = Field(
        default="us-central1",
        description="Google Cloud / Vertex AI region",
    )
    VERTEX_AI_PROJECT_ID: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices(
            "GOSMART_AGENT_VERTEX_AI_PROJECT_ID",
            "GOOGLE_CLOUD_PROJECT",
            "GCP_PROJECT",
        ),
        description="Optional Google Cloud Project ID for Vertex AI",
    )

    # Additive MCP Server Registry Configuration
    MCP_HOME_DIR: str = Field(
        default="~/.gosmart-health/mcp",
        description="Global user directory scanned for *.json MCP server registry files",
    )
    MCP_LOCAL_DIR: str = Field(
        default="./.gosmart-health/mcp",
        description="Optional project-local directory scanned for *.json MCP server registry files",
    )
    MCP_CONFIG_PATH: str = Field(
        default="./mcp_servers.json",
        description="Local MCP server registry JSON file merged additively with highest precedence",
    )
    MCP_REQUEST_TIMEOUT_SEC: float = Field(
        default=30.0,
        gt=0.0,
        description="Timeout in seconds for downstream MCP discovery and tool execution calls",
    )
    MCP_MAX_TOOL_ROUNDS: int = Field(
        default=6,
        ge=1,
        le=20,
        description="Maximum tool-calling iterations per chat turn",
    )

    # Authentication & Browser Session Security (shared GoSmart Account JWT compatibility)
    JWT_SECRET_KEY: SecretStr = Field(
        default=SecretStr("gosmart-graphite-dev-jwt-secret-key-change-in-production-min32chars"),
        validation_alias=AliasChoices(
            "GOSMART_AGENT_JWT_SECRET_KEY",
            "GOSMART_GS_JWT_SECRET_KEY",
        ),
        description="Secret key for signing and verifying JWT tokens (share with gosmart-graphite for pass-through)",
    )
    JWT_ALGORITHM: str = Field(default="HS256", description="JWT signing algorithm")
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(
        default=60,
        ge=5,
        description="Access token expiration in minutes",
    )
    API_KEY_PREFIX: str = Field(
        default="gs_live_",
        description="Recognized API key prefix for Bearer API key detection (matches gosmart-graphite)",
    )
    SESSION_COOKIE_NAME: str = Field(
        default="gosmart_agent_session",
        description="HttpOnly browser session cookie name",
    )
    SESSION_COOKIE_SECURE: bool = Field(
        default=False,
        description="Mark session cookies as Secure (enable under HTTPS)",
    )

    # Opt-In Initial Admin Bootstrapping (disabled by default to avoid mutating Graphite's user DB)
    BOOTSTRAP_ADMIN: bool = Field(
        default=False,
        description="Opt-in startup admin user creation when INITIAL_ADMIN_PASSWORD is set",
    )
    INITIAL_ADMIN_EMAIL: Optional[str] = Field(
        default="admin@gosmart.health",
        validation_alias=AliasChoices(
            "GOSMART_AGENT_INITIAL_ADMIN_EMAIL",
            "GOSMART_GS_INITIAL_ADMIN_EMAIL",
        ),
        description="Opt-in bootstrap admin email",
    )
    INITIAL_ADMIN_PASSWORD: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices(
            "GOSMART_AGENT_INITIAL_ADMIN_PASSWORD",
            "GOSMART_GS_INITIAL_ADMIN_PASSWORD",
        ),
        description="Opt-in bootstrap admin password (only used when BOOTSTRAP_ADMIN=true)",
    )
    INITIAL_ADMIN_USERNAME: str = Field(
        default="admin",
        validation_alias=AliasChoices(
            "GOSMART_AGENT_INITIAL_ADMIN_USERNAME",
            "GOSMART_GS_INITIAL_ADMIN_USERNAME",
        ),
        description="Opt-in bootstrap admin username",
    )
    INITIAL_ADMIN_DISPLAY_NAME: str = Field(
        default="System Administrator",
        description="Opt-in bootstrap admin display name",
    )


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
