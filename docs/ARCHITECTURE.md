# VietLaw Agent — Architecture

Status: written in M0 as a proposal and implemented in M1–M8. The design below is what was built, with two exceptions: tracing is stored in PostgreSQL only (no OpenTelemetry yet, see D-013), and the update workflow has no LLM step yet (D-009). Decisions are recorded in [DECISIONS.md](DECISIONS.md); where each part lives in the code is in [REPOSITORY_AUDIT.md](REPOSITORY_AUDIT.md) §4.

## 1. System diagram

```mermaid
flowchart LR
  subgraph UI[Next.js web app]
    Chat & Search & DocView[Document / Provision] & Diff[Old vs New] & Admin[Sources / Updates / Proposals] & Trace[Agent trace] & Eval[Eval dashboard]
  end

  UI -->|REST + SSE| API[FastAPI]

  subgraph Core[Deterministic Python services]
    Retrieval[Retrieval service<br/>vector + lexical + RRF<br/>temporal + metadata filters]
    Citation[Citation resolver]
    Version[Version resolver<br/>as-of date]
    Compare[Provision aligner + diff]
    Verifier[Answer verifier]
    Ingest[Ingestion + parser<br/>Điều / Khoản / Điểm]
    Indexer[Incremental indexer<br/>staging / release / rollback]
  end

  API --> ResearchAgent[Legal Research Agent<br/>PydanticAI, typed tools,<br/>≤8 tool calls]
  ResearchAgent -->|tools| Retrieval & Citation & Version & Compare
  ResearchAgent --> Verifier
  API --> UpdateFlow[Update workflow<br/>deterministic orchestrator<br/>+ bounded LLM steps]
  UpdateFlow --> Ingest --> Indexer

  Embed[Embedding service<br/>sentence-transformers<br/>query/document prompts]:::iso
  Retrieval --> Embed
  Indexer --> Embed

  Retrieval --> Qdrant[(Qdrant<br/>collection per index version<br/>alias = production)]
  Retrieval --> PG[(PostgreSQL<br/>legal graph, versions,<br/>FTS, jobs, traces)]
  Indexer --> Qdrant & PG
  Ingest --> Raw[(Raw store<br/>original HTML/PDF + hash)]
  Sources[Allowlisted sources<br/>vbpl.vn, congbao, manual upload] --> UpdateFlow

  LLM[LLM provider<br/>env-configured]:::ext
  ResearchAgent --> LLM
  UpdateFlow -.optional.-> LLM

  classDef iso fill:#eef,stroke:#66f
  classDef ext fill:#fee,stroke:#c66
```

## 2. Key design decisions

### 2.1 Work / Document / Version / Provision (FR-3, FR-4)

- `LegalWork` = the instrument across time (e.g. "Bộ luật Lao động"). Stable ID from canonical identity (type + number root + issuer), never from text.
- `LegalDocument` = a concrete publication (original, amending, consolidated). ID from source + document number.
- `LegalVersion` = the consolidated state of a work over `[valid_from, valid_to)`. Built by applying amendment documents; never overwritten, only closed (`valid_to` set) and superseded.
- `LegalProvision` = Chương / Mục / Điều / Khoản / Điểm node in one version. Provision ID = `version_id` + structural path (`d10.k2.a`); content hash stored separately so an unchanged provision across versions is detectable by hash.
- Relationships (AMENDS, REPLACES, REPEALS, …) are rows with `effective_date`, `source_document_id`, `evidence`, `confidence`. Low-confidence identity or relationships go to a review queue (FR-3).

Storage: PostgreSQL relational tables with an edge table for the ontology. No graph DB in MVP.

### 2.2 Temporal model (FR-5)

Each document carries `promulgation_date`, `publication_date`, `effective_date`, `expiration_date`, `observed_at`. A provision is applicable at date `d` iff its version satisfies `valid_from ≤ d < valid_to` **and** it is not repealed at `d`. The as-of query is a pure SQL/Python function, tested with fixtures, and is the single source of truth for both retrieval filters and the agent's `check_legal_status` tool.

### 2.3 Chunking (FR-6)

One chunk per Điều by default; split to Khoản when an Điều exceeds the token budget; Điểm stays inside its Khoản. Each chunk's embedded text = breadcrumb header (`<doc number> | <title> | Chương … | Điều N. <heading>`) + exact text. Chunk ID = `provision_id` + `chunking_version`. Deterministic, regex-based parser for Vietnamese legal markers, with fixtures from real documents.

### 2.4 Embedding (FR-7, AC-1)

Isolated `EmbeddingService` with `encode_queries` / `encode_documents`, using `prompt_name="query"` / `"document"` exactly as the checkpoint defines, `normalize_embeddings=True`. Model version = `{model_id}@{sha256(config_sentence_transformers.json + modules.json)}`. VietLaw never imports `meddies_embedding` and never writes to the checkpoint directory. Backend selectable by env: public base model (default for the public repo) or a local fine-tuned checkpoint path.

### 2.5 Index versioning and incremental updates (FR-8, FR-20)

- Qdrant collection per index build (`vietlaw_chunks__v{N}`); production traffic reads through a Qdrant **alias** (`vietlaw_chunks_prod`). Release = alias swap; rollback = swap back. Old collections retained per retention policy.
- Point ID = UUIDv5(chunk_id). Embedding cache keyed by `(chunk_content_hash, embedding_model_version, prompt)`: a staged build copies vectors for unchanged hashes and only encodes new/changed text. Metadata-only changes update payloads, no re-encode.
- PostgreSQL FTS index is tied to the same index version via a `index_version` column + view.

### 2.6 Retrieval (FR-9, FR-10)

Baseline first: BM25-like PG FTS (`simple` config over accent-preserved and accent-stripped text) + dense Qdrant search, fused with RRF (k=60). Exact-citation fast path: regex detects document numbers / "Điều N" and goes to `resolve_citation` before semantic search. Re-ranking and weighted fusion only after the baseline is measured (M7 ablation).

### 2.7 Research agent (FR-14–16, §10.1)

PydanticAI agent with dependency-injected services, typed tools, `UsageLimits` (tool calls ≤ 8, token budget), timeout, and a structured `LegalAnswer` output. The deterministic verifier checks every citation in the output against retrieved evidence IDs and the version resolver; a failed check triggers one repair attempt, then abstention. Tools are read-only. Source documents are wrapped and labelled as untrusted data in tool outputs.

### 2.8 Update workflow (FR-17–20, AC-3–5)

A deterministic state machine persisted in `update_jobs`: `discovered → fetched → parsed → identified → diffed → impact_analyzed → proposed → staged → evaluated → awaiting_approval → released | rejected | rolled_back`. LLM assists only in relationship extraction, change classification and review summaries; its outputs are stored as proposals with confidence, never applied silently. Release requires passing regression gates **and** human approval (MVP).

## 3. Stack

Python 3.12 (uv), FastAPI, Pydantic v2, PydanticAI, SQLAlchemy 2 + Alembic, PostgreSQL 16, Qdrant, sentence-transformers, httpx, APScheduler (or a simple cron worker), pytest, ruff, pyright. Frontend: Next.js + TypeScript. Tracing: OpenTelemetry → stored spans in PG (Logfire/Jaeger optional). Docker Compose for local setup.

## 4. Decisions

The three decisions open at M0 are closed: embedding model (D-003), LLM provider (D-004), seed corpus (official gazette, see `docs/INGESTION.md`). Open proposals (answer taxonomy D-012, observability D-013) are in [DECISIONS.md](DECISIONS.md).
