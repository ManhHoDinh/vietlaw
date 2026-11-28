# VietLaw Agent

Vietnamese legal research agent with temporal, version-aware retrieval: it answers questions with citations to the exact Điều / Khoản / Điểm, resolves which version of a law applied on a given date, and keeps its index current through an auditable, incremental update pipeline.

> Status: **M8 (MVP complete)**. Official-gazette ingestion, temporal versions, hybrid as-of-date search, a research agent whose citations are verified before they are returned, old/new provision comparison, an auditable update pipeline, 12-category benchmarks, and a 10-page Next.js UI are implemented. See [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md).
>
> Not legal advice. The system shows its evidence and its uncertainty; consult a qualified lawyer for consequential decisions.

## Docs

- [Architecture](docs/ARCHITECTURE.md)
- [Legal data pipeline](docs/INGESTION.md): rules, source-data findings, seed corpus
- [Retrieval](docs/RETRIEVAL.md) and its [baseline metrics](docs/eval/M3_retrieval_baseline.md)
- [Research agent](docs/AGENT.md): tools, limits, citation verifier, traces
- [Version resolution and comparison](docs/COMPARISON.md): resolver evidence, provision alignment, diff, measurements
- [Legal update pipeline](docs/UPDATE.md): source monitor, update proposals, release gates, approval & rollback
- [Evaluation report (M7)](docs/eval/M7_evaluation_report.md): 12-category dev/test benchmarks and ablations
- [API](docs/API.md), [data model](docs/DATA_MODEL.md), [security](docs/SECURITY.md), [evaluation](docs/EVALUATION.md), [changelog](docs/CHANGELOG.md)
- [Project plan](docs/PROJECT_PLAN.md) (M0–M8) and [roadmap](docs/ROADMAP.md) (next)
- [Decisions](docs/DECISIONS.md)
- [Repository audit](docs/REPOSITORY_AUDIT.md) (current) and the original [M0 audit](docs/M0_REPOSITORY_AUDIT.md)

## Quick start

Requirements: Docker with Compose v2, and [uv](https://docs.astral.sh/uv/) for local development.

```bash
cp .env.example .env
docker compose up -d --build        # postgres, qdrant, migrations, api
curl http://localhost:8000/health/ready
```

API docs: <http://localhost:8000/docs>.

## Local development

```bash
uv sync
docker compose up -d postgres qdrant
uv run alembic upgrade head
uv run vietlaw-api                  # http://localhost:8000

uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run pytest                       # unit tests; integration tests skip without the stack
uv run pytest -m integration        # needs `docker compose up -d postgres qdrant`
```

## Minimal demo agent (learning example)

A deliberately small agent with one date tool, showing the tool loop, structured output, limits and a timeout. Code: `src/vietlaw/agent/demo.py`; walkthrough: [docs/learning/M1_LEARNING_NOTES.md](docs/learning/M1_LEARNING_NOTES.md); layer map: [docs/architecture/08_application_layers.md](docs/architecture/08_application_layers.md).

```bash
uv sync --extra agent
uv run python -m vietlaw.agent.demo "How many days from 2024-01-01 to 2024-03-01?"   # uses VIETLAW_LLM_FAST_MODEL
curl -X POST http://localhost:8000/demo/agent -H 'content-type: application/json' -d '{"question":"Days from 2024-01-01 to today?"}'
uv run pytest tests/unit/test_demo_agent.py       # scripted model: no key, no network
```

## Search

```bash
uv sync --extra embed                 # embedding model runtime (CPU torch)
uv run vietlaw index build            # first build ~20 min on CPU; later builds reuse embeddings
uv run vietlaw index release <index-id>
uv run vietlaw search "Người lao động làm việc đủ 12 tháng được nghỉ hằng năm bao nhiêu ngày?"
uv run vietlaw search "Tuổi nghỉ hưu" --as-of 2015-01-01
```

Without the `embed` extra (for example in the Docker image), search runs lexical-only and says so in `degraded`.

## Ask the agent

```bash
# needs ANTHROPIC_API_KEY (environment or .env) or an `ant auth login` profile
uv sync --extra embed --extra agent
uv run vietlaw ask "Người lao động làm việc đủ một năm được nghỉ phép bao nhiêu ngày?"
```

Each answer carries an evidence grade computed by code, not by the model: `CONFIRMED` (every point restates verified law in force), `INFERRED` (interpretation or partial), `CONFLICTING` (sources disagree) or `UNKNOWN` (abstained).

HTTP: `POST /chat`, trace at `GET /runs/{run_id}`, aggregates at `GET /runs/stats`. Details in [docs/AGENT.md](docs/AGENT.md).

## Compare versions

```bash
uv run vietlaw resolve 45/2019/QH14 --as-of 2020-06-01          # not yet effective; the 2012 code applied
uv run vietlaw compare counterpart "ver:45-2019-qh14:2021-01-01#dieu-113"
uv run vietlaw compare provisions "ver:10-2012-qh13:2013-05-01#dieu-111" "ver:45-2019-qh14:2021-01-01#dieu-113"
uv run vietlaw eval alignment
```

HTTP: `GET /versions/resolve`, `GET /compare/counterpart`, `GET /compare/provisions`, `GET /compare/versions`. Details and measurements in [docs/COMPARISON.md](docs/COMPARISON.md).

## Keep the index current

```bash
uv run vietlaw update check                      # one pass over the gazette: new documents become proposals
uv run vietlaw update schedule --every 6h        # or a worker; docker: docker compose --profile monitor up -d
uv run vietlaw update show <job-id>              # diff, impact, gate results
uv run vietlaw update approve <job-id>           # gates re-run, then the new index is released
```

Nothing reaches production without passing the release gates and an explicit approval. Details in [docs/UPDATE.md](docs/UPDATE.md).

## Tracing (optional)

```bash
uv sync --extra otel
VIETLAW_OTEL_ENDPOINT=http://localhost:4318 uv run vietlaw-api     # any OTLP/HTTP collector (Jaeger, Tempo, ...)
```

Spans for API requests, agent runs, model requests and tool calls; question and answer text stay out of spans unless `VIETLAW_OTEL_INCLUDE_CONTENT=true`.

## Load the seed corpus

```bash
uv run vietlaw seed                 # 5 documents from congbao.chinhphu.vn; re-running is a no-op
curl http://localhost:8000/documents
```

Details in [docs/INGESTION.md](docs/INGESTION.md).

## Embedding model

The default is the public `google/embeddinggemma-2`. A fine-tuned Sentence Transformers checkpoint can be plugged in without committing it:

```bash
VIETLAW_EMBEDDING_BACKEND=local
VIETLAW_EMBEDDING_MODEL_PATH=/path/to/checkpoint
```

VietLaw loads the model read-only and uses the checkpoint's own `query` / `document` prompts.

## Web UI (Next.js)

```bash
cd web
npm install
npm run dev                         # http://localhost:3000 (expects API at http://localhost:8000)
```

Pages: Chat (`/`), Search (`/search`), Documents (`/documents`), Provision Detail (`/provisions/[id]`), Version Compare (`/compare`), Sources (`/sources`), Updates (`/updates`), Proposal Detail (`/updates/[id]`), Agent Traces (`/runs`), and Evaluation Dashboard (`/eval`).

## License

MIT for VietLaw's code. Legal texts remain subject to their sources' terms; third-party model weights keep their own licenses.
