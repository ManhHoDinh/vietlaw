# VietLaw Agent

Vietnamese legal research agent with temporal, version-aware retrieval: it answers questions with citations to the exact Điều / Khoản / Điểm, resolves which version of a law applied on a given date, and keeps its index current through an auditable, incremental update pipeline.

> Status: **M2 (legal data pipeline)**. Official-gazette ingestion, structural parsing and temporal versions work on a five-document seed corpus. Retrieval, the agent and the update workflow land in later milestones. See [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md).
>
> Not legal advice. The system shows its evidence and its uncertainty; consult a qualified lawyer for consequential decisions.

## Docs

- [Architecture](docs/ARCHITECTURE.md)
- [Legal data pipeline](docs/INGESTION.md): rules, source-data findings, seed corpus
- [Project plan](docs/PROJECT_PLAN.md)
- [M0 repository audit](docs/M0_REPOSITORY_AUDIT.md)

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

## License

MIT for VietLaw's code. Legal texts remain subject to their sources' terms; third-party model weights keep their own licenses.
