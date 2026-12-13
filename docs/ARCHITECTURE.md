# Architecture

As built at M8 (2026-11-29). About 31,000 lines of Python in `src/vietlaw`, 590 tests, 8 migrations, a Next.js UI. Decisions are numbered in [DECISIONS.md](DECISIONS.md); the original M0 proposal and audits are in [architecture/](architecture/README.md).

## 1. The idea in one paragraph

A legal answer is only as good as three facts: **which provision**, **which version of it**, and **where that text came from**. VietLaw stores those facts explicitly (an ontology in PostgreSQL), retrieves against them (hybrid search filtered by the date a question is about), lets one bounded LLM agent do the reading and writing, and has plain code check every citation before an answer is returned. Changes to the law arrive through a deterministic, human-approved pipeline, never through the agent.

## 2. System

```mermaid
flowchart LR
  subgraph clients[Clients]
    UI[Next.js UI<br/>chat · search · documents · compare<br/>updates · traces · evaluation]
    CLI[vietlaw CLI]
  end

  UI & CLI --> API[FastAPI<br/>request id · rate limit · auth on /admin]

  subgraph app[One Python process: a modular monolith]
    direction TB
    Agent[Research agent<br/>PydanticAI · 14 read-only tools<br/>plan → research → verify]
    Retrieval[Retrieval pipeline<br/>analysis · entities · temporal scope<br/>lexical + dense · fusion · graph · evidence]
    Legal[Legal services<br/>version as-of · citation resolver<br/>provision alignment · diff]
    Onto[Ontology layer<br/>vocabulary · repositories<br/>23 validation rules]
    Ground[Grounding<br/>parse · normalise · resolve citations<br/>layered validation · review queue]
    Update[Update workflow<br/>deterministic state machine<br/>gates · approval · publish · rollback]
    Embed[Embedding adapter<br/>query / document prompts]
    Eval[Evaluation framework<br/>8 suites · ablation · regression gate]
  end

  API --> Agent & Retrieval & Legal & Onto & Update
  Agent -->|tools| Retrieval & Legal & Onto
  Retrieval --> Legal & Embed
  Update --> Ground --> Onto
  Update --> Retrieval
  Eval -.measures.-> Agent & Retrieval & Onto & Update

  PG[(PostgreSQL 16<br/>ontology · versions · full-text search<br/>embedding cache · jobs · audit · traces)]
  QD[(Qdrant<br/>one collection per index version<br/>production = alias)]
  RAW[(Raw store<br/>source files by SHA-256)]
  LLM[LLM provider]:::ext
  SRC[Official gazette]:::ext

  Onto & Legal & Retrieval & Update & Agent --> PG
  Retrieval --> QD
  Update --> QD & RAW
  Agent --> LLM
  SRC --> Update

  classDef ext fill:#fdecea,stroke:#c0392b
```

| Package | Responsibility |
| --- | --- |
| `sources/` | Allowlisted, polite fetching (robots.txt, rate limit, redirect checks); source adapters |
| `ingest/` | Text extraction, the Điều/Khoản/Điểm parser, identity, effective dates, consolidation of amendments into versions |
| `grounding/` | Discover → Parse → Normalise → Ground → Resolve → Validate → Store; citation parser and resolver; review queue |
| `ontology/` | Vocabulary, domain models, repositories, lookup services, validation rules |
| `legal/` | Pure legal logic: in-force test, version resolution with evidence, citations, alignment, text diff |
| `retrieval/` | Chunking, embedding adapter, lexical and dense retrievers, the pipeline, index versions, incremental builds |
| `agent/` | Plan, tools, research loop, sufficiency checks, verifier, evidence grades, the RAG baseline |
| `update/` | Workflow engine, change detection, impact analysis, gates, monitor, scheduler |
| `eval/`, `feedback/` | Benchmark manifest, suites, metrics, fault injection, regression gate, dashboard; feedback → reviewable proposals |
| `api/`, `cli.py` | Thin adapters over the services; no business logic |
| `traces.py`, `observability.py`, `redaction.py`, `logs.py` | Run traces, OpenTelemetry spans, redaction on export, structured logs |

**Why a monolith (D-001).** One developer, one deployment, and every interesting operation (stage an update, verify an answer) needs a transaction that spans text, graph and audit. Module boundaries are imports, not network calls; the embedding adapter and the LLM are the only parts that would be worth moving out.

## 3. Data: ontology and time

Diagrams and tables: [ONTOLOGY.md](ONTOLOGY.md), [DATA_MODEL.md](DATA_MODEL.md).

```mermaid
flowchart LR
  W[LegalWork<br/>Bộ luật Lao động 45/2019] --> V1[Version<br/>2021-01-01 → open]
  W --> D1[Document<br/>original]
  D2[Document<br/>amending law] -->|AMENDS| W
  D1 & D2 -->|built from| V1
  V1 --> P[Provision<br/>#dieu-113/khoan-1<br/>exact text, immutable]
  P -.-> C[Chunk → vector]
  S[Source: gazette<br/>URL + SHA-256] --> D1
```

**Temporal model.** Each version holds a half-open interval `[valid_from, valid_to)`. A provision can carry its own window when a clause takes effect on its own date. "Which text applied on date *d*" is one predicate (`legal/temporal.in_force_clause`), used by the version resolver, by retrieval filters, by the agent's tools and by the answer verifier, so they cannot disagree. Old versions are closed, never edited: database triggers reject a change to stored text.

Three dates are kept apart: the **valid time** of the law, the **fact date** a question is about (optional), and the **record time** at which the system learned something (`recorded_at`, `observed_at`).

## 4. Retrieval

Detail and rules: [RETRIEVAL.md](RETRIEVAL.md).

```mermaid
flowchart LR
  Q[Question] --> A[Analysis<br/>dates · intent · numbers]
  A --> T[Temporal scope<br/>fact_date › as_of › date in text › today]
  T --> E[Entities<br/>works · decrees · terms]
  E --> Cit[Citations<br/>exact references pinned]
  Cit --> L[Lexical<br/>PostgreSQL FTS + BM25]
  Cit --> D[Dense<br/>Qdrant · EmbeddingGemma]
  L & D --> F[Fusion<br/>RRF k=60]
  F --> TC[Temporal check]
  TC --> G[Graph expansion<br/>≤ 5 neighbours, 1 hop]
  G --> R[Rerank<br/>optional, off]
  R --> Ev[Evidence items<br/>identity · version · dates<br/>passages · provenance]
```

Every stage is a switch, which is what makes the ablation ladder possible. Each run returns a stage trace. The pipeline never assumes the newest document applies: applicability is computed from version intervals on the scope date.

**Embedding integration (D-002, D-003).** The model sits behind one adapter (`retrieval/embedding.py`) with `encode_queries` and `encode_documents`, using the checkpoint's own `query` and `document` prompts and normalised vectors. The default is the public `google/embeddinggemma-2`; a local fine-tuned checkpoint is a configuration change (`VIETLAW_EMBEDDING_BACKEND=local`). VietLaw never imports the training project and never writes to a checkpoint. Vectors are cached in PostgreSQL by `(text hash, model version, prompt)`, so text is encoded once.

**Index versions (D-008).** Each build is its own Qdrant collection; production reads through an alias. Release and rollback are alias swaps. PostgreSQL records which chunks belong to which index version, so lexical and dense search always read the same set.

## 5. Research agent

Detail: [AGENT.md](AGENT.md).

```mermaid
flowchart TB
  Q[Question + optional as_of] --> An[1 Analyse · code<br/>dates, citations, document numbers]
  An --> Pl[2 Plan · one model call or rules<br/>intent, date, sub-questions, tools]
  Pl --> Pre[Prefetch cited provisions · code]
  Pre --> Loop{{3 Research loop<br/>model ⇄ typed read-only tools}}
  Loop -->|draft answer| Suf[4 Sufficiency · code<br/>six criteria]
  Suf -->|gaps, ≤ 2 rounds| Loop
  Suf --> Ver[5 Verify citations · code<br/>exists · retrieved this run · verbatim<br/>right article · in force on the date]
  Ver --> Cl[6 Validate claims · code<br/>failed claims removed]
  Cl --> Fin[7 Finalise<br/>answered · partial · abstained · needs_clarification]
  Loop -. budget: 8 tool calls · 180 s · 400k tokens<br/>repeated-call and stalled-search stops .-> Fin
```

The split is the design: **the model decides** what to look up and how to word the answer; **code decides** which tools exist, every limit, whether the evidence is sufficient, whether each citation is real, and how the run ends. Tools take ids, numbers, dates and search words, never SQL or URLs. Every step is stored (`agent_runs`, `agent_steps`) and exportable (`vietlaw trace`).

**Why one agent (D-009).** There is one task (research a question) and no measured need for delegation. A second agent would add a place where evidence can be lost between hand-offs, and nothing in the benchmark asks for it.

## 6. Update pipeline

Detail: [UPDATE_PIPELINE.md](UPDATE_PIPELINE.md).

```mermaid
flowchart LR
  M[Monitor] --> Di[Discover] --> Fe[Fetch] --> Pa[Parse] --> Gr[Ground] --> Va[Validate]
  Va --> Ch[Detect changes] --> Im[Impact analysis]
  Im --> St[Stage<br/>dry run in a savepoint] --> Ix[Incremental index] --> Ev[11 gates]
  Ev --> Ap{Human approval}
  Ap -->|approve| Pu[Publish<br/>re-apply · re-check fingerprint<br/>alias swap]
  Ap -->|reject| X[Rejected]
  Pu --> Rb[Rollback<br/>alias back · versions reopened]
  Va -. unchanged text .-> Sk[Skipped duplicate]
  St -. transient failure .-> Re[Retry with backoff<br/>→ dead letter → resume]
```

It is a state machine with a transition table, not an agent: no model call decides anything. Events are idempotent (a hash of source, identifier, content and metadata), each unit runs in a savepoint, failures are classified transient or permanent, and approval binds to a fingerprint of the reviewed plan so a stale approval cannot publish.

**Why deterministic (D-009).** Publishing changes what every later answer says. That step has to be repeatable, auditable and reviewable; an LLM making the decision would be none of those.

## 7. Cross-cutting

| Concern | How |
| --- | --- |
| **Configuration** | One typed settings object (`config.py`), environment variables only, secrets as `SecretStr`; `prod` refuses weak settings |
| **Errors** | Typed failures inside services; the API maps them to 4xx; anything else is a generic 500 with a request id and a logged traceback |
| **Degradation** | Qdrant or the embedding runtime missing → lexical-only search with a `degraded` note; planner model fails → rule-based plan; a tool fails twice → withdrawn |
| **Observability** | JSON logs with a request id; optional OTLP spans; full agent and update traces in PostgreSQL |
| **Security** | [SECURITY.md](SECURITY.md): untrusted source text, read-only tools, admin token, rate limits, SSRF guards |
| **Evaluation** | [EVALUATION.md](EVALUATION.md): a versioned benchmark with a manifest, eight suites, an ablation ladder, a regression gate |
| **Deployment** | [DEPLOYMENT.md](DEPLOYMENT.md): Docker Compose, one host |

## 8. Trade-offs taken

| Chose | Over | Cost accepted |
| --- | --- | --- |
| PostgreSQL edge table | A graph database | Deep traversals would be awkward; none is needed (max: a short replacement chain) |
| Abstain when unverified | Always answer | Some answerable questions are refused |
| Code-verified citations | An LLM judge | Checks grounding only, not whether the reasoning is right |
| One collection per index version | In-place index updates | Storage grows with versions; release and rollback become atomic |
| Dry-run staging replayed at publish | A persistent staging area | Publishing repeats work; the plan fingerprint makes the replay safe |
| A public base embedding model | The fine-tuned checkpoint | No domain adaptation gain; the result is reproducible by anyone |
| A small hand-written benchmark | A large generated one | Wide intervals; every question was read by a person |
