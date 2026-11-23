"""Application settings, loaded from environment variables (prefix ``VIETLAW_``) and ``.env``."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    DEV = "dev"
    TEST = "test"
    PROD = "prod"


class EmbeddingBackend(StrEnum):
    # A Sentence Transformers model id from the Hugging Face hub (public default).
    HUB = "hub"
    # A local checkpoint directory, e.g. a fine-tuned model that must not be committed.
    LOCAL = "local"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VIETLAW_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Environment = Environment.DEV
    log_level: str = "INFO"
    log_json: bool = True

    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: list[str] = ["http://localhost:3000"]

    database_url: str = "postgresql+psycopg://vietlaw:vietlaw@127.0.0.1:5433/vietlaw"
    qdrant_url: str = "http://127.0.0.1:6333"
    qdrant_api_key: SecretStr | None = None
    qdrant_collection_prefix: str = "vietlaw_chunks"

    # Original source bytes, content-addressed (FR-2: the raw document stays inspectable).
    raw_store_dir: Path = Path("data/raw")

    # Embedding (FR-7). Prompt names must match the checkpoint's config_sentence_transformers.json.
    embedding_backend: EmbeddingBackend = EmbeddingBackend.HUB
    embedding_model_id: str = "google/embeddinggemma-2"
    embedding_model_path: Path | None = None
    embedding_query_prompt_name: str = "query"
    embedding_document_prompt_name: str = "document"
    embedding_device: str = "cpu"
    embedding_batch_size: int = Field(default=16, ge=1, le=1024)

    # Research agent (§10.1). Model strings use PydanticAI's "<provider>:<model>" form.
    llm_model: str = "anthropic:claude-sonnet-5-5"
    llm_fast_model: str = "anthropic:claude-haiku-5-5"
    agent_max_tool_calls: int = Field(default=8, ge=1, le=32)
    agent_max_consecutive_web_calls: int = Field(default=3, ge=0, le=10)
    agent_timeout_seconds: float = Field(default=60.0, gt=0)

    # Required for administrative update/release endpoints (FR-25).
    admin_api_token: SecretStr | None = None

    health_check_timeout_seconds: float = Field(default=2.0, gt=0)

    @model_validator(mode="after")
    def _check_embedding_source(self) -> Settings:
        if self.embedding_backend is EmbeddingBackend.LOCAL and self.embedding_model_path is None:
            raise ValueError("VIETLAW_EMBEDDING_MODEL_PATH is required when VIETLAW_EMBEDDING_BACKEND=local")
        return self

    @model_validator(mode="after")
    def _check_prod_admin_token(self) -> Settings:
        if self.env is Environment.PROD and self.admin_api_token is None:
            raise ValueError("VIETLAW_ADMIN_API_TOKEN must be set in prod")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
