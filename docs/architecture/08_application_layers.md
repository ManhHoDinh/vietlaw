# Application Layers (M1)

VietLaw is a **modular monolith**: one Python package (`src/vietlaw`), one FastAPI process, one CLI, one PostgreSQL and one Qdrant (D-001). The layers below are a convention enforced by imports, not separate services. Modules are not renamed to match layer names (D-011); this page is the map.

```mermaid
flowchart TB
  subgraph API["API layer — src/vietlaw/api"]
    main["main.py<br/>app factory, request-id + error middleware, CORS"]
    routes["health · chat · search · documents · compare · updates · eval · demo"]
    deps["deps.py<br/>DI: settings, DB session, admin auth"]
  end
  subgraph APP["Application / service layer"]
    research["agent/research.py run_research()<br/>one question end to end + trace"]
    ingestsvc["ingest/service.py"]
    updatesvc["update/service.py"]
    retriever["retrieval/search.py Retriever"]
  end
  subgraph AGENT["Agent layer — src/vietlaw/agent"]
    agents["research.build_agent() · demo.build_demo_agent()"]
    schemas["schemas.py · demo.DemoAnswer<br/>structured outputs"]
    verifier["verifier.py · evidence.py · injection.py"]
  end
  subgraph TOOLS["Tool layer"]
    tools["agent/tools.py (13 typed read-only tools)<br/>agent/demo.py (days_between, today)"]
  end
  subgraph DOMAIN["Domain layer — pure rules, no I/O frameworks"]
    legal["legal/: temporal · versions · citations · amendments · compare · alignment · textdiff"]
    enums["db/enums.py vocabularies"]
  end
  subgraph INFRA["Infrastructure layer"]
    cfg["config.py (pydantic-settings) · logs.py (structlog) · observability.py (OTel)"]
    ext["sources/http.py (polite fetcher) · retrieval/embedding.py (model adapter) · retrieval/vector.py (Qdrant)"]
    llm["research.resolve_model() — LLM provider selection"]
  end
  subgraph DATA["Data layer"]
    models["db/models.py · db/session.py · migrations/"]
    stores[("PostgreSQL · Qdrant · raw store")]
  end

  routes --> deps
  routes --> APP
  APP --> AGENT
  AGENT --> TOOLS
  TOOLS --> APP
  TOOLS --> DOMAIN
  APP --> DOMAIN
  APP --> INFRA
  APP --> DATA
  DOMAIN --> DATA
  INFRA --> stores
  DATA --> stores
```

Dependencies point downward. The domain layer (`legal/`) knows nothing about FastAPI or PydanticAI. Tools are thin adapters: they validate input, call a service or a domain function, and return a typed result. They do not hold logic of their own.

## Module guide

| Module | Layer | What it does | Read it for |
| --- | --- | --- | --- |
| `api/main.py` | API | `create_app(settings, health_checks=...)` factory; middleware binds an `X-Request-ID` to every log line, turns unhandled exceptions into a 500 with the request id (no internals); registers routers; sets up tracing | App factory, middleware, error handling |
| `api/health.py` | API | `GET /health` (liveness, touches nothing) and `GET /health/ready` (checks PostgreSQL and Qdrant with a timeout, 503 if one is down) | Liveness vs. readiness |
| `api/deps.py` | API | FastAPI dependencies: settings from `app.state`, a DB session per request, bearer-token admin auth | Dependency injection |
| `api/demo.py` | API | `POST /demo/agent`; the model is a dependency (`get_demo_model`) that tests override | DI for models |
| `api/chat.py` etc. | API | Legal endpoints (built in the original M2–M8) | — |
| `config.py` | Infra | All settings from `VIETLAW_*` env vars and `.env`, validated by Pydantic; secrets are `SecretStr` (never printed) | Configuration |
| `logs.py` | Infra | structlog JSON logs; uvicorn logs share the format; context vars carry `request_id` | Structured logging |
| `observability.py` | Infra | OpenTelemetry spans for FastAPI and PydanticAI, only if an OTLP endpoint is set; content excluded by default | Tracing |
| `agent/research.py` | Agent + app | `resolve_model()` (provider choice: Anthropic, OpenAI-compatible endpoint, any PydanticAI string), `model_settings_for()`, `build_agent()`, `run_research()` (limits, timeout, every failure mapped to an outcome, trace persisted) | The production agent runtime |
| `agent/demo.py` | Agent + tools | **The M1 teaching example**: one agent, two typed tools, structured output, limits, timeout, retries, typed outcomes | Start here |
| `agent/tools.py` | Tools | Legal tools; `@traced` records each call; `within_budget` hides tools once the budget is spent | Tools at scale |
| `agent/schemas.py` | Agent | `LegalAnswer` and tool result models | Structured output at scale |
| `agent/verifier.py` | Agent | Checks citations in code before an answer is returned | Output validation |
| `legal/*` | Domain | Temporal rules, version resolution, citations, comparison | Pure, testable rules |
| `db/*`, `migrations/` | Data | SQLAlchemy models, sessions, Alembic | Data access |

## Request lifecycle (demo agent)

```
POST /demo/agent {"question": ...}
  → middleware: request id bound to logs (or taken from X-Request-ID)
  → FastAPI validates DemoRequest (1–500 chars) → 422 if invalid
  → dependencies resolved: settings (app.state), model (get_demo_model → resolve_model(fast model))
  → run_demo(): agent.run(question, deps=DemoDeps(today), usage_limits, timeout)
       model call → tool call → args validated → tool runs → result returned to model → model call → DemoAnswer
  → outcome: ok | limit_exceeded | timeout | invalid_output | model_unavailable (503)
  → response with X-Request-ID; log line "demo_agent_run" with status, tool count, ms
```

## Safety rules, and where each one is enforced

| Rule | Where |
| --- | --- |
| API keys never exposed | `SecretStr` in `config.py`; `.env` in `.gitignore`; `test_secrets_are_not_exposed_in_repr` |
| Tool inputs validated | Tool signatures are typed; PydanticAI validates arguments before the tool runs (`test_invalid_tool_arguments_…`) |
| Timeouts | `demo_timeout_seconds`, `agent_timeout_seconds`, health check timeout |
| Limited retries | `retries={"tools": 1, "output": 1}` (demo), 2/2 (research) |
| Limited tool execution | `UsageLimits(tool_calls_limit=…, request_limit=…)`; the research agent also hides tools after its budget |
| No unrestricted SQL | No tool takes SQL or table names; tools call typed service functions with bound parameters |
| Retrieved text is not trusted | Instructions are passed separately (`instructions=`), never mixed into tool output; tool output is labelled as data; instruction-like text in sources is flagged (D-015) |
