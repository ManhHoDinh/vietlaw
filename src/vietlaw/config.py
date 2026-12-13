"""Application settings, loaded from environment variables (prefix ``VIETLAW_``) and ``.env``."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_PROD_TOKEN_CHARS = 24
DEV_DATABASE_CREDENTIALS = "vietlaw:vietlaw@"  # the docker-compose development login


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
    # 180 s since the M5 benchmark: comparison answers are long, and at 120 s three of 24 runs returned nothing.
    agent_timeout_seconds: float = Field(default=180.0, gt=0)
    # Share of the run's time in which tools are offered. The rest is kept for writing and repairing the answer.
    agent_research_time_share: float = Field(default=0.5, gt=0, le=1)
    # Provisions the question cites are read by code and given to the model with the question (0 turns it off).
    agent_prefetch_provisions: int = Field(default=3, ge=0, le=6)
    # Effort controls thinking depth and token spend; medium is a good start for multi-step tool use.
    agent_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    agent_max_output_tokens: int = Field(default=16000, ge=1024, le=128000)
    agent_max_total_tokens: int = Field(default=400_000, ge=10_000)  # per-run cost ceiling
    # Attempts to repair an answer before abstaining. Verifier rejections and output that does not fit the
    # answer schema both count, so 1 left no room for a real citation fix after a formatting slip.
    agent_output_repairs: int = Field(default=2, ge=0, le=3)
    # On a safety decline, let the API re-run the request on a fallback model (server-side, "default" routing).
    agent_refusal_fallbacks: bool = True
    # Research workflow (M5). "llm": one extra model call drafts the plan; "rules": the plan comes from code alone.
    agent_planner: Literal["llm", "rules"] = "llm"
    agent_plan_max_output_tokens: int = Field(default=1500, ge=256, le=8192)
    agent_plan_timeout_seconds: float = Field(default=30.0, gt=0)
    # Times the model may resend a tool call after an argument error, per tool.
    agent_tool_retries: int = Field(default=2, ge=0, le=5)
    # Per tool call: PostgreSQL cancels a statement that runs longer, and a slower result is discarded.
    agent_tool_timeout_seconds: float = Field(default=20.0, gt=0, le=300)
    # Stop researching after this many identical calls, or this many searches in a row that add no evidence.
    agent_max_repeated_calls: int = Field(default=2, ge=1, le=10)
    agent_max_stalled_searches: int = Field(default=3, ge=1, le=10)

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
    # Update workflow reliability (M6): retries with bounded backoff, leases, and extra gates.
    update_retry_attempts: int = Field(default=3, ge=1, le=10)
    update_retry_base_seconds: float = Field(default=0.5, ge=0, le=60)
    update_retry_max_seconds: float = Field(default=30.0, ge=0, le=3600)
    # False: a transient failure parks the job in retry_wait and `vietlaw update process` retries it later.
    update_retry_in_process: bool = True
    update_lease_seconds: int = Field(default=900, ge=10, le=86400)
    update_parse_min_coverage: float = Field(default=0.98, ge=0, le=1)
    update_max_invalid_citation_share: float = Field(default=0.2, ge=0, le=1)
    update_agent_regression_cases: Path = Path("eval/agent_demo_v0.jsonl")
    # The ontology gate runs every V-* rule before and after staging; switch it off for very large stores.
    update_ontology_gate: bool = True

    # Required for administrative update/release endpoints (FR-25).
    admin_api_token: SecretStr | None = None

    # Optional shared token for endpoints that spend LLM budget or return stored questions (/chat, /research,
    # /demo/agent, /runs, traces). Unset: those endpoints are open, which suits a machine-local deployment only.
    api_access_token: SecretStr | None = None
    # Per client address, per minute, counted in this process (0 turns a limit off). The LLM limit covers the
    # endpoints that spend model budget; the general one covers everything else except /health.
    rate_limit_per_minute: int = Field(default=240, ge=0)
    rate_limit_llm_per_minute: int = Field(default=10, ge=0)
    # JSON request bodies; file uploads have their own 50 MB cap.
    max_request_body_bytes: int = Field(default=1_000_000, ge=1024)
    # Proxies whose X-Forwarded-For is trusted for the client address (uvicorn syntax: comma-separated, or "*").
    forwarded_allow_ips: str = "127.0.0.1"
    shutdown_grace_seconds: int = Field(default=20, ge=0, le=600)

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
        if self.env is not Environment.PROD:
            return self
        if self.admin_api_token is None:
            raise ValueError("VIETLAW_ADMIN_API_TOKEN must be set in prod")
        if len(self.admin_api_token.get_secret_value()) < MIN_PROD_TOKEN_CHARS:
            raise ValueError(f"VIETLAW_ADMIN_API_TOKEN must be at least {MIN_PROD_TOKEN_CHARS} characters in prod")
        if DEV_DATABASE_CREDENTIALS in self.database_url:
            raise ValueError("VIETLAW_DATABASE_URL still uses the development password; set a real one in prod")
        if "*" in self.cors_origins:
            raise ValueError("VIETLAW_CORS_ORIGINS must list explicit origins in prod, not '*'")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
