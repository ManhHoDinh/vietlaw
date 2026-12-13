from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from vietlaw.config import EmbeddingBackend, Environment, Settings


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue]


def test_defaults_use_public_embedding_model_and_bounded_agent() -> None:
    settings = _settings()
    assert settings.embedding_backend is EmbeddingBackend.HUB
    assert settings.embedding_model_id == "google/embeddinggemma-2"
    assert settings.embedding_query_prompt_name == "query"
    assert settings.embedding_document_prompt_name == "document"
    assert settings.agent_max_tool_calls == 8
    assert settings.agent_max_consecutive_web_calls == 3


def test_env_variables_override_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIETLAW_LLM_MODEL", "openai:gpt-test")
    monkeypatch.setenv("VIETLAW_AGENT_MAX_TOOL_CALLS", "5")
    settings = _settings()
    assert settings.llm_model == "openai:gpt-test"
    assert settings.agent_max_tool_calls == 5


def test_local_backend_requires_a_checkpoint_path() -> None:
    with pytest.raises(ValidationError, match="EMBEDDING_MODEL_PATH"):
        _settings(embedding_backend=EmbeddingBackend.LOCAL)
    settings = _settings(embedding_backend=EmbeddingBackend.LOCAL, embedding_model_path=Path("ckpt"))
    assert settings.embedding_model_path == Path("ckpt")


def test_prod_requires_admin_token() -> None:
    with pytest.raises(ValidationError, match="ADMIN_API_TOKEN"):
        _settings(env=Environment.PROD)
    prod = _settings(
        env=Environment.PROD, admin_api_token="t" * 32, database_url="postgresql+psycopg://vietlaw:real-pw@db/vietlaw"
    )
    assert prod.env is Environment.PROD


def test_secrets_are_not_exposed_in_repr() -> None:
    settings = _settings(admin_api_token="super-secret-token", qdrant_api_key="qdrant-key")
    rendered = repr(settings) + str(settings.model_dump())
    assert "super-secret-token" not in rendered
    assert "qdrant-key" not in rendered


def test_agent_tool_budget_is_bounded() -> None:
    with pytest.raises(ValidationError):
        _settings(agent_max_tool_calls=0)
    with pytest.raises(ValidationError):
        _settings(agent_max_tool_calls=1000)


def test_llm_key_falls_back_to_the_kaggle_proxy_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIETLAW_LLM_API_KEY", raising=False)
    monkeypatch.setenv("MODEL_PROXY_API_KEY", "proxy-key-not-real")
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.llm_api_key is not None and settings.llm_api_key.get_secret_value() == "proxy-key-not-real"
    assert "proxy-key-not-real" not in repr(settings)

    monkeypatch.setenv("VIETLAW_LLM_API_KEY", "explicit-key-not-real")
    explicit = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert explicit.llm_api_key is not None and explicit.llm_api_key.get_secret_value() == "explicit-key-not-real"


def test_demo_agent_limits_are_bounded_and_overridable(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _settings().demo_max_tool_calls == 3
    monkeypatch.setenv("VIETLAW_DEMO_TIMEOUT_SECONDS", "5")
    assert Settings(_env_file=None).demo_timeout_seconds == 5  # pyright: ignore[reportCallIssue]
    with pytest.raises(ValidationError):
        _settings(demo_max_tool_calls=0)
