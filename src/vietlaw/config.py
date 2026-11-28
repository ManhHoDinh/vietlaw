"""Application settings, loaded from environment variables (prefix ``VIETLAW_``) and ``.env``."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator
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
    # The checkpoint loads in bfloat16, which is slow on many CPUs; float32 is the safe CPU default.
    embedding_dtype: Literal["float32", "bfloat16", "float16"] = "float32"
    embedding_max_seq_length: int = Field(default=1024, ge=32, le=8192)

    # Retrieval (FR-10). Production reads the collection behind this alias; staged builds get their own.
    qdrant_production_alias: str = "vietlaw_chunks_prod"
    rrf_k: int = Field(default=60, ge=1)
    retrieval_candidates: int = Field(default=100, ge=10, le=1000)

    # Research agent (§10.1). Model strings use PydanticAI's "<provider>:<model>" form.
    llm_model: str = "anthropic:claude-sonnet-5-5"
    llm_fast_model: str = "anthropic:claude-haiku-5-5"
    # Read from ANTHROPIC_API_KEY (also in .env). Unset: the Anthropic SDK's own credential lookup applies.
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    # An OpenAI-compatible endpoint (vLLM, Ollama, a hosted gateway) for `openai:<model>` model strings.
    llm_base_url: str | None = None
    # Also read from MODEL_PROXY_API_KEY, the short-lived key `kaggle benchmarks auth` writes to .env.
    llm_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("VIETLAW_LLM_API_KEY", "MODEL_PROXY_API_KEY")
    )
    agent_max_tool_calls: int = Field(default=8, ge=1, le=32)
    agent_parallel_tool_calls: bool = False
    agent_max_consecutive_web_calls: int = Field(default=3, ge=0, le=10)
    agent_timeout_seconds: float = Field(default=120.0, gt=0)
    # Effort controls thinking depth and token spend; medium is a good start for multi-step tool use.
    agent_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    agent_max_output_tokens: int = Field(default=16000, ge=1024, le=128000)
    agent_max_total_tokens: int = Field(default=400_000, ge=10_000)  # per-run cost ceiling
    # Attempts to repair an answer before abstaining. Verifier rejections and output that does not fit the
    # answer schema both count, so 1 left no room for a real citation fix after a formatting slip.
    agent_output_repairs: int = Field(default=2, ge=0, le=3)
    # On a safety decline, let the API re-run the request on a fallback model (server-side, "default" routing).
    agent_refusal_fallbacks: bool = True

    # Minimal demo agent (M1 teaching example, `POST /demo/agent`): small fixed limits, the fast model.
    demo_max_tool_calls: int = Field(default=3, ge=1, le=10)
    demo_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    # A cap on each reply's length. It also bounds cost: some gateways reserve quota for the maximum possible reply.
    demo_max_output_tokens: int = Field(default=1024, ge=64, le=8192)

    # Update workflow (M6). Regression queries are compared between the released and the staged index.
    update_regression_queries: Path = Path("eval/retrieval_smoke_v0.jsonl")
    update_regression_tolerance: float = Field(default=0.02, ge=0, le=1)  # allowed drop in hit@5 / MRR@10
    update_impact_eval_files: list[Path] = Field(
        default_factory=lambda: [Path("eval/retrieval_smoke_v0.jsonl"), Path("eval/agent_demo_v0.jsonl")]
    )
    update_max_new_per_check: int = Field(default=5, ge=1, le=100)

    # Required for administrative update/release endpoints (FR-25).
    admin_api_token: SecretStr | None = None

    health_check_timeout_seconds: float = Field(default=2.0, gt=0)

    # Observability (D-013). Tracing is off unless an OTLP endpoint is set (the standard variable works too) and
    # the `otel` extra is installed. Prompt and answer text stay out of spans by default: questions can hold
    # personal facts, and the full trace is already in agent_runs/agent_steps.
    otel_endpoint: str | None = Field(
        default=None, validation_alias=AliasChoices("VIETLAW_OTEL_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT")
    )
    otel_service_name: str = "vietlaw"
    otel_include_content: bool = False
    # Optional USD prices per million tokens for the configured model; with both set, each run records its cost.
    # No defaults: a price list baked into code goes stale silently.
    llm_input_usd_per_mtok: float | None = Field(default=None, ge=0)
    llm_output_usd_per_mtok: float | None = Field(default=None, ge=0)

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
