"""OpenTelemetry setup (D-013) and per-run cost."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from vietlaw import observability
from vietlaw.config import Settings


def _settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def test_tracing_is_off_without_an_endpoint() -> None:
    assert observability.setup_tracing(_settings()) is False


def test_cost_needs_both_prices_and_token_counts() -> None:
    priced = _settings(llm_input_usd_per_mtok=3.0, llm_output_usd_per_mtok=15.0)
    assert observability.run_cost_usd(priced, 100_000, 2_000) == pytest.approx(0.33)
    assert observability.run_cost_usd(priced, None, 2_000) is None
    assert observability.run_cost_usd(_settings(llm_input_usd_per_mtok=3.0), 1, 1) is None


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    yield exporter
    Agent.instrument_all(False)  # other tests run uninstrumented
    observability._configured = False  # pyright: ignore[reportPrivateUsage]


def test_agent_runs_and_tool_calls_become_spans_without_content(spans: InMemorySpanExporter) -> None:
    settings = _settings(VIETLAW_OTEL_ENDPOINT="http://collector.invalid:4318")
    assert observability.setup_tracing(settings, exporter=spans) is True

    agent: Agent[None, str] = Agent(name="probe")

    @agent.tool_plain
    def lookup(article: int) -> str:
        return f"Điều {article}: secret legal text"

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("lookup", {"article": 113})])
        return ModelResponse(parts=[TextPart("done")])

    agent.run_sync("Người lao động được nghỉ bao nhiêu ngày?", model=FunctionModel(model))

    finished = spans.get_finished_spans()
    names = [span.name for span in finished]
    assert any("probe" in name for name in names)  # the agent run
    assert any("lookup" in name for name in names)  # the tool call
    dumped = " ".join(str(dict(span.attributes or {})) for span in finished)
    assert "secret legal text" not in dumped and "nghỉ bao nhiêu" not in dumped  # content is off by default
