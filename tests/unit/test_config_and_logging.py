"""Unit tests for GOSMART_AGENT_* settings, Graphite aliases, model resolution, and logging."""

from __future__ import annotations

from pathlib import Path

import pytest

from gosmart_graphite_agent.core.config import Settings
from gosmart_graphite_agent.core.logging import get_logger, setup_logging
from gosmart_graphite_agent.core.security import resolve_env_placeholders
from gosmart_graphite_agent.service.chat_service import ChatProviderError, resolve_inference_model_ref


def test_settings_defaults_and_agent_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOSMART_AGENT_PORT", "8099")
    monkeypatch.setenv("GOSMART_AGENT_INFERENCE_PROVIDER", "ollama")
    monkeypatch.setenv("GOSMART_AGENT_INFERENCE_MODEL", "medgemma2:latest")
    monkeypatch.setenv("GOSMART_AGENT_INFERENCE_SERVER_URL", "http://127.0.0.1:11434")

    cfg = Settings(_env_file=None)
    assert cfg.PORT == 8099
    assert cfg.INFERENCE_PROVIDER == "ollama"
    assert cfg.INFERENCE_MODEL == "medgemma2:latest"
    assert cfg.BOOTSTRAP_ADMIN is False
    assert cfg.MCP_HOME_DIR == "~/.gosmart-health/mcp"


def test_settings_graphite_alias_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "GOSMART_AGENT_DB_CONNECTION_URI",
        "GOSMART_AGENT_DB_USER",
        "GOSMART_AGENT_DB_PASSWORD",
        "GOSMART_AGENT_DB_DATABASE",
        "GOSMART_AGENT_JWT_SECRET_KEY",
        "GOSMART_AGENT_GOOGLE_AI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setenv("GOSMART_GS_DB_CONNECTION_URI", "bolt://graphite.local:7687")
    monkeypatch.setenv("GOSMART_GS_DB_USER", "graphite_user")
    monkeypatch.setenv("GOSMART_GS_DB_PASSWORD", "graphite_pass")
    monkeypatch.setenv("GOSMART_GS_DB_DATABASE", "graphite_db")
    monkeypatch.setenv("GOSMART_GS_JWT_SECRET_KEY", "shared-secret-key-for-graphite-passthrough-123456")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    cfg = Settings(_env_file=None)
    assert cfg.DB_CONNECTION_URI == "bolt://graphite.local:7687"
    assert cfg.DB_USER == "graphite_user"
    assert cfg.DB_PASSWORD.get_secret_value() == "graphite_pass"
    assert cfg.DB_DATABASE == "graphite_db"
    assert cfg.JWT_SECRET_KEY.get_secret_value() == "shared-secret-key-for-graphite-passthrough-123456"
    assert cfg.GOOGLE_AI_API_KEY is not None
    assert cfg.GOOGLE_AI_API_KEY.get_secret_value() == "test-gemini-key"


@pytest.mark.parametrize(
    ("provider", "model", "expected_ref"),
    [
        ("googleai", "gemini-3.1-flash-lite", "googleai/gemini-3.1-flash-lite"),
        ("vertexai", "medgemma2", "vertexai/medgemma2"),
        ("ollama", "medgemma2:latest", "ollama/medgemma2:latest"),
        ("ollama", "ollama/medgemma2", "ollama/medgemma2"),
    ],
)
def test_resolve_inference_model_ref(provider: str, model: str, expected_ref: str) -> None:
    cfg = Settings(_env_file=None, INFERENCE_PROVIDER=provider, INFERENCE_MODEL=model)
    norm_provider, clean_model, model_ref = resolve_inference_model_ref(cfg)
    assert norm_provider == provider
    assert model_ref == expected_ref
    assert clean_model


def test_resolve_inference_model_ref_rejects_unknown_provider() -> None:
    cfg = Settings(_env_file=None, INFERENCE_PROVIDER="unsupported_llm")
    with pytest.raises(ChatProviderError):
        resolve_inference_model_ref(cfg)


def test_resolve_env_placeholders() -> None:
    resolved, missing = resolve_env_placeholders("Bearer ${MY_TOKEN}", environ={"MY_TOKEN": "abc123"})
    assert resolved == "Bearer abc123"
    assert missing is False

    resolved2, missing2 = resolve_env_placeholders("Bearer ${UNSET_TOKEN}", environ={})
    assert resolved2 == "Bearer "
    assert missing2 is True


def test_resolve_env_placeholders_falls_back_to_dotenv_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("GOSMART_GRAPHITE_API_KEY=gs_live_from_dotenv\n", encoding="utf-8")
    monkeypatch.delenv("GOSMART_GRAPHITE_API_KEY", raising=False)
    monkeypatch.setattr("gosmart_graphite_agent.core.security._resolve_env_files", lambda: (env_file,))

    resolved, missing = resolve_env_placeholders("${GOSMART_GRAPHITE_API_KEY}")
    assert resolved == "gs_live_from_dotenv"
    assert missing is False

    # Process environment still takes precedence over .env
    monkeypatch.setenv("GOSMART_GRAPHITE_API_KEY", "gs_live_from_shell")
    resolved_shell, missing_shell = resolve_env_placeholders("${GOSMART_GRAPHITE_API_KEY}")
    assert resolved_shell == "gs_live_from_shell"
    assert missing_shell is False


def test_setup_logging_creates_log_file(tmp_path: Path) -> None:
    log_dir = tmp_path / "agent_logs"
    cfg = Settings(
        _env_file=None,
        LOG_DIR=str(log_dir),
        LOG_FILE="test_agent.log",
        LOG_TO_FILE=True,
        LOG_FORMAT="json",
    )
    setup_logging(cfg)
    logger = get_logger("test.agent")
    logger.info("unit_test_log_event", status="ok")
    assert (log_dir / "test_agent.log").exists()
