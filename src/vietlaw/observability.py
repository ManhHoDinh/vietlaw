"""OpenTelemetry tracing (D-013), optional and off by default.

With `VIETLAW_OTEL_ENDPOINT` (or the standard `OTEL_EXPORTER_OTLP_ENDPOINT`) set and the `otel` extra installed,
spans are exported over OTLP/HTTP to any compatible backend (Jaeger, Tempo, Logfire, Honeycomb, ...):

- FastAPI: one span per request.
- PydanticAI: one span per agent run, per model request and per tool call, with token usage attributes.

Without an endpoint nothing is configured and no OpenTelemetry SDK code runs. The product-facing trace stays in
PostgreSQL (`agent_runs`, `agent_steps`), which the UI reads; OTel is for operators.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from vietlaw.config import Settings
from vietlaw.logs import get_logger

if TYPE_CHECKING:
    from fastapi import FastAPI

log = get_logger(__name__)

_configured = False


def setup_tracing(settings: Settings, app: FastAPI | None = None, *, exporter: Any = None) -> bool:
    """Configure exporting once per process. Returns whether tracing is active.

    `exporter` replaces the OTLP exporter (tests pass an in-memory one, exported synchronously).
    """
    global _configured
    if settings.otel_endpoint is None:
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
    except ImportError:
        log.warning("otel_unavailable", hint="install the extra: uv sync --extra otel")
        return False
    if not _configured:
        provider = TracerProvider(resource=Resource.create({"service.name": settings.otel_service_name}))
        endpoint = settings.otel_endpoint.rstrip("/")
        traces_url = endpoint if endpoint.endswith("/v1/traces") else f"{endpoint}/v1/traces"
        if exporter is None:
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=traces_url)))
        else:
            provider.add_span_processor(SimpleSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        _instrument_agents(settings)
        _configured = True
        log.info("otel_enabled", endpoint=traces_url, include_content=settings.otel_include_content)
    if app is not None:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        except ImportError:
            log.warning("otel_fastapi_unavailable")
        else:
            # Health probes would drown real traffic.
            FastAPIInstrumentor.instrument_app(app, excluded_urls="/health$,/health/ready$")
    return True


def _instrument_agents(settings: Settings) -> None:
    try:
        from pydantic_ai import Agent
        from pydantic_ai.models.instrumented import InstrumentationSettings
    except ImportError:  # the agent extra is not installed: nothing to instrument
        return
    Agent.instrument_all(
        InstrumentationSettings(
            include_content=settings.otel_include_content, include_binary_content=settings.otel_include_content
        )
    )


def run_cost_usd(settings: Settings, input_tokens: int | None, output_tokens: int | None) -> float | None:
    """Cost of one run from configured prices, or None when prices or token counts are unknown."""
    if settings.llm_input_usd_per_mtok is None or settings.llm_output_usd_per_mtok is None:
        return None
    if input_tokens is None or output_tokens is None:
        return None
    cost = input_tokens * settings.llm_input_usd_per_mtok + output_tokens * settings.llm_output_usd_per_mtok
    return round(cost / 1_000_000, 6)
