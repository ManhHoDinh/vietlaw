# M1 Learning Notes: agent runtime foundations

Read alongside [`src/vietlaw/agent/demo.py`](../../src/vietlaw/agent/demo.py) (≈170 lines) and its tests, [`tests/unit/test_demo_agent.py`](../../tests/unit/test_demo_agent.py). Every concept below points to the line that implements it. Then compare with the full-size version in `agent/research.py` and `agent/tools.py`.

Try it:

```bash
uv run python -m vietlaw.agent.demo "How many days from 2024-01-01 to 2024-03-01?"
curl -X POST localhost:8000/demo/agent -H 'content-type: application/json' -d '{"question":"Days from 2024-01-01 to today?"}'
```

Both need model credentials, the same as `vietlaw ask` (see the README). The tests need none.

## 1. What is an agent runtime?

The code that runs the loop *around* the model:

1. send messages;
2. if the model asks for a tool, validate the arguments and run it;
3. append the result and call the model again;
4. stop when the model produces a valid final output, or when a limit is hit.

It also owns the guard rails: limits, timeouts, retries, and turning failures into results.

In VietLaw the loop itself is PydanticAI's `Agent.run()`. Our part of the runtime is the wrapper:

| Responsibility | Demo | Production |
| --- | --- | --- |
| Run wrapper | `run_demo()` | `run_research()` |
| Configuration (instructions, tools, output type, retries) | `build_demo_agent()` | `build_agent()` |
| Typed result of a run, whatever happened | `DemoOutcome` | `ResearchOutcome`, stored as `agent_runs` / `agent_steps` |

## 2. How is an agent different from a regular LLM API call?

A regular call is one request and one response: text in, text out. **You** decide what happens next.

An agent is a **loop in which the model decides the next step**: which tool to call, with what arguments, and when it has enough to answer. Your code executes those decisions within limits you set.

The trade-off is that you gain flexibility (the model can look things up) and lose predictability (the number of steps, the cost and the latency vary). That is why limits and typed outcomes matter.

`test_tool_result_goes_back_to_the_model_and_the_answer_is_structured` shows the loop: **two model calls** for one question.

## 3. What is tool calling?

The model gets a list of tools, each with a name, a description and a JSON schema for its arguments. Instead of answering, it may reply "call `days_between` with `{"start": "2024-01-01", "end": "2024-03-01"}`". The model never runs anything itself; it only *asks*.

In PydanticAI, a plain Python function becomes a tool:

- the function's **signature** becomes the schema;
- its **docstring** becomes the description.

See `days_between` and `today` in `demo.py`, registered with `tools=[days_between, today]`.

## 4. What happens between the tool request and the tool result?

Inside `Agent.run()`, for each tool call in the model's response:

1. **Look up** the tool by name. An unknown name sends an error back to the model.
2. **Validate** the JSON arguments against the signature with Pydantic. `"first of May"` is not a `date`, so the tool body **does not run**. The validation error goes back to the model as the tool's result, marked as a retry (`test_invalid_tool_arguments_…`).
3. **Inject dependencies**: `RunContext[DemoDeps]` gives the tool `ctx.deps` (here `today` and the trace list).
4. **Run** the function. If it raises `ModelRetry`, the message goes back to the model and the retry counter increases (`test_tool_errors_are_retried_once_then_the_run_stops`).
5. **Serialise** the return value (a `DaysBetween` model) into a tool-return message.
6. **Check limits** (tool calls, requests, tokens, time), then call the model again with the whole history.

Our own code runs inside step 4. The trace (`ToolTrace`) records what actually ran.

## 5. Why typed tools?

- **The schema the model sees is the schema that is enforced.** They cannot drift apart, because both come from the function signature.
- Bad input is rejected *before* side effects happen, and the model gets a precise error it can correct.
- Typed results (`DaysBetween`) are easy to log, test and display.
- In the legal agent, types are a safety boundary. A tool takes a `provision_id: str` and calls a service with bound SQL parameters. No tool accepts SQL, a table name or a URL to fetch freely.

## 6. What is structured output?

The final answer must fit a Pydantic model (`DemoAnswer`: `answer: str`, `days: int | None`) instead of free text. PydanticAI offers the model an **output tool** whose arguments are that schema, and validates them.

- `{"days": "many"}` fails validation. The model gets one retry, then the run ends as `invalid_output` (`test_output_that_does_not_fit_the_schema_is_retried_once`).
- Plain prose is not accepted either (`test_plain_text_instead_of_structured_output_is_not_accepted`).

Why it matters: code can check the answer. The legal agent's `LegalAnswer` has provision IDs and verbatim quotes that `verifier.py` checks before anyone sees the answer. With free text that check would be impossible.

## 7. Why dependency injection?

DI means passing what a component needs *to* it, instead of having it build or look up things itself. Three examples in M1:

| What is injected | How | Why |
| --- | --- | --- |
| **Agent dependencies** | `DemoDeps(today=…)` passed to `agent.run(deps=…)` | The tool reads `ctx.deps.today`, so tests pin the date and get the same answer every day |
| **The model** | `run_demo(model=…)` takes the model as an argument. The API gets it from the `get_demo_model` dependency; tests replace it with `app.dependency_overrides[get_demo_model] = lambda: FunctionModel(...)` | No network or API key in tests, scripted behaviour (slow, broken, wrong output) on demand |
| **Settings and health checks** | `create_app(settings, health_checks=[...])` | Tests build an app with fake checks and their own limits, independent of `.env` |

## 8. How do tracing and observability help debug agents?

Agent bugs are mostly **path bugs**: the wrong tool, wrong arguments, a loop, a slow step, a bad final answer after good tool results. You can't see the path from the final answer alone.

| Layer | What you get | Where |
| --- | --- | --- |
| Structured logs | JSON lines with `request_id`. `demo_agent_run` logs status, tool count and ms; unhandled errors are logged with a traceback and the request id, which the client also receives | `logs.py`, `api/main.py` |
| Per-run trace | `DemoOutcome.tool_calls` (args, result, error per call), `requests`, `duration_ms`. The research agent stores the same in `agent_runs` / `agent_steps`, viewable at `/runs/{id}` | `demo.py`, `research.py` |
| Distributed tracing | OpenTelemetry spans for each HTTP request, agent run, model request and tool call, with timings and token usage, when `VIETLAW_OTEL_ENDPOINT` is set (Jaeger, Tempo, Logfire…) | `observability.py` |

A typical debugging session: a user reports a wrong answer and gives the `X-Request-ID`. Find the log line, then the run, then its steps. That shows which tool returned what and where the model went wrong.

## 9. Which code represents each concept?

| Concept | Code |
| --- | --- |
| User input | `DemoRequest` (`api/demo.py`), the `question` argument of `run_demo` |
| Model invocation | `build_demo_agent().run(question, model=…)` in `run_demo` |
| Provider abstraction | `resolve_model(settings, model_id)` in `agent/research.py` |
| Model configuration | `VIETLAW_LLM_MODEL`, `VIETLAW_LLM_FAST_MODEL`, `VIETLAW_LLM_BASE_URL` in `config.py`; `model_settings_for()` |
| Instructions (system) | `INSTRUCTIONS` in `demo.py`, passed as `instructions=`, separate from the user prompt (`test_instructions_are_separate_from_the_user_prompt`) |
| Tool declaration | `days_between`, `today` functions + `tools=[…]` |
| Tool execution | `days_between` body, run by PydanticAI after argument validation |
| Tool result returned to the model | `DaysBetween` return value → tool-return message (asserted in the first test) |
| Final response / structured output | `DemoAnswer` as `output_type` |
| Limits, timeout, retries | `UsageLimits`, `timeout=settings.demo_timeout_seconds`, `retries={"tools": 1, "output": 1}` |
| Failure → typed outcome | `except` branches in `run_demo` → `DemoOutcome.status` |
| DI | `DemoDeps`, `RunContext`, `get_demo_model`, `create_app(...)` parameters |
| Request id, error handling | `request_context` middleware in `api/main.py`; `tests/unit/test_error_handling.py` |
| Health / readiness | `api/health.py`; `tests/unit/test_health.py` |
| Mocked LLM for tests | `FunctionModel` in `tests/unit/test_demo_agent.py` |

## Testing AI applications: what M1 shows

- **Script the model, not the world.** `FunctionModel` returns exactly the responses each test needs: a tool call, bad arguments, a slow reply, an exception. The rest of the stack (validation, limits, the API) runs for real.
- **Test the loop's edges**, not only the happy path: invalid tool input, tool errors, never-ending tool use, bad structured output, timeouts, provider failure. Each has a test, and each maps to a status the caller can handle.
- **Keep live-model runs separate.** They are evaluations (`vietlaw eval agent`), not unit tests, because their results vary from run to run.
