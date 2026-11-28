# Repository Audit (re-audit against the master prompt)

Date: 2026-11-28
Scope: read-only inspection of `D:\Rag` (VietLaw Agent) and of the protected embedding project `D:\Meddies\meddies-embedding`. No code was changed in either repository for this audit.
Supersedes the greenfield audit in [M0_REPOSITORY_AUDIT.md](M0_REPOSITORY_AUDIT.md) (kept for history: it was written when `D:\Rag` was empty).

> **Follow-up (2026-11-28, later the same day):** most gaps in §5 have since been closed: evidence grades (D-012), OpenTelemetry and cost (D-013), scheduled monitoring (D-014), injection defences (D-015), the four missing test cases, robots.txt, CI workflow, and the missing docs. The web UI was found to crash on several pages and was fixed. What remains: a git remote (so CI can run), a larger benchmark (R5), a second source (R6). The tables below are kept as the audit's original findings; see [CHANGELOG.md](CHANGELOG.md) and [ROADMAP.md](ROADMAP.md) for what changed.

## 1. Headline finding

The master prompt asks to start at M0, but the repository is not greenfield. Milestones M0–M8 of the original PRD were built between 2026-11-23 and 2026-11-28 (14 commits, about 15k lines of Python under `src/` and `tests/`, plus a Next.js UI). This audit therefore does two things:

1. Records what exists and how it maps to the master prompt's modules.
2. Lists the gaps between the current system and the master prompt, which become the new roadmap ([ROADMAP.md](ROADMAP.md)).

## 2. Workspace state

| Item | State |
| --- | --- |
| Branch | `master` (the git metadata names `main` as the PR base, but no `main` branch or remote exists; `git remote -v` is empty) |
| Uncommitted work | Amendment consolidation in progress: new `src/vietlaw/ingest/consolidate.py`, `src/vietlaw/legal/amendments.py`, `tests/integration/test_consolidation.py`, `tests/unit/test_amendments.py`, edits to `ingest/parser.py`, `ingest/service.py`, `legal/versions.py`, `update/impact.py`, `update/service.py`, `cli.py`. These files were still changing during the audit, so they are described, not reviewed. |
| CI | None (no `.github/`). Checks run locally. |
| Secrets | `.env` exists and is gitignored. |
| Stack running | `vietlaw-postgres-1` (healthy), `vietlaw-qdrant-1` up. |

### Checks run during this audit

| Command | Result |
| --- | --- |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 109 files already formatted |
| `uv run pyright` (strict) | 0 errors, 0 warnings |
| `uv run pytest` (stack up, so integration tests run) | **199 passed** in 51 s. One earlier run during the audit had 1 failure in `test_consolidation.py` while that file was being edited; the re-run passed. |
| Web UI build (`npm run build`) | Not run in this audit |

## 3. Protected subsystem: the embedding project

| Item | Finding |
| --- | --- |
| Location | `D:\Meddies\meddies-embedding`, separate git repo, licence **Proprietary**, private dependency `meddies-llm-runtime`. |
| State | Someone else has uncommitted work there (9 modified files under `commands/`, `factory/`, `train/` and their tests; HEAD `1ddb4af`). VietLaw has never written to it. |
| Base model | `google/embeddinggemma-2`, 768-d, cosine, normalization built in (`4_Normalize`). |
| Prompts (preserved) | query `"task: search result \| query: "`, document `"title: none \| text: "`, selected by `prompt_name="query"` / `"document"`. |
| Fine-tuned checkpoint | Only a 50-step smoke run (`checkpoint-50`). No benchmark of fine-tuned vs base exists. |

### How VietLaw integrates (the adapter)

`src/vietlaw/retrieval/embedding.py` is the adapter the master prompt asks for:

- `Embedder` protocol (`model_version`, `encode(texts, prompt_name=...)`), with `SentenceTransformerEmbedder` (real model) and `HashingEmbedder` (deterministic test double).
- Loads either the public hub model (default) or a local checkpoint path (`VIETLAW_EMBEDDING_BACKEND=local`, `VIETLAW_EMBEDDING_MODEL_PATH`), read-only.
- Always passes the checkpoint's own `prompt_name` and `normalize_embeddings=True`, so the inference contract matches training.
- `model_version` = model id + hash of the checkpoint's config files; the embedding cache is keyed by `(content_hash, model_version, prompt_name)`, so a model change can never reuse stale vectors.
- VietLaw never imports `meddies_embedding`. No protected change is needed for any item on the roadmap.

## 4. Module map: master prompt → repository

The repository uses different module names from the master prompt. Renaming would be churn with no benefit (and the master prompt itself says not to rename unnecessarily), so the mapping is recorded instead.

| Master prompt module | Where it lives | Status |
| --- | --- | --- |
| embedding | `retrieval/embedding.py` | Implemented, adapter over sentence-transformers |
| legal_data | `ingest/` (extract, parser, metadata, effective dates, raw store, service), `sources/` (polite fetcher, congbao adapter) | Implemented for the official gazette + manual upload |
| ontology | `db/models.py`, `db/enums.py`, `migrations/` | Implemented: all 9 entities and 10 relationship types of §8, with provenance (`evidence`, `confidence`, `source_document_id`) |
| retrieval | `retrieval/` (chunking, index, lexical, vector, search, early) | Implemented: PG FTS + Qdrant + RRF, as-of and metadata filters |
| citation_resolution | `legal/citations.py` | Implemented |
| temporal_resolution | `legal/versions.py`, `legal/temporal.py`, `legal/effective_scope.py`, `ingest/effective.py` | Implemented, incl. provision-level effective dates |
| comparison | `legal/compare.py`, `legal/alignment.py`, `legal/textdiff.py` | Implemented |
| agents | `agent/` (research, tools, verifier, schemas, deps, official) | Implemented: one PydanticAI agent, 13 typed read-only tools |
| update_pipeline | `update/` (monitor, service, impact, gates) | Implemented, deterministic, no LLM step |
| evaluation | `eval/` package + `eval/*.jsonl` datasets + `eval/results/` | Implemented, small datasets |
| API | `api/` (FastAPI, 27 routes) | Implemented |
| UI | `web/` (Next.js, 10 pages) | Implemented, build not verified in this audit |
| infrastructure | `docker-compose.yml`, `Dockerfile`, `alembic.ini`, `config.py`, `logging.py` | Implemented, local only |

## 5. Requirement-by-requirement assessment

Status words follow the master prompt's Rule 9.

### Agent (master prompt §6, §7, §11, §12)

| Requirement | Status | Evidence |
| --- | --- | --- |
| One PydanticAI agent, no multi-agent | Implemented | `agent/research.py` |
| Bounded: tool-call limit, request limit, token ceiling, timeout, retries | Implemented | `UsageLimits` in `research.py:220`; tools hidden once the budget is spent (`tools.py: within_budget`); `agent_timeout_seconds`, `agent_max_total_tokens` in `config.py` |
| Read-only tools, no shell / filesystem / DB admin | Implemented | Tools take injected services only (`agent/deps.py`) |
| Citations verified before returning (quotes word for word, provision in force, actually retrieved) | Implemented and tested | `agent/verifier.py`; `test_fabricated_quote_is_repaired_after_verifier_feedback`, `test_citing_unretrieved_or_out_of_force_provisions_fails_verification` |
| Abstention when evidence is insufficient | Implemented | `AnswerStatus.ABSTAINED`; failed repair becomes an abstention |
| Answer statuses CONFIRMED / INFERRED / CONFLICTING / UNKNOWN | **Gap** | Current statuses are `answered` / `partial` / `abstained` plus a `low/medium/high` confidence and basis roles (`applicable` / `historical` / `context`). No explicit CONFLICTING status, and claims are not typed as fact vs interpretation vs inference vs assumption. |
| Prompt-injection defence | Partially implemented | Instructions tell the model tool output is data; official-source search is allowlisted and returns leads, not evidence; the verifier blocks unretrieved citations. The benchmark has a `prompt_injection` category (agent-scored, live LLM only). **No deterministic test** puts an injection string into a source document and checks the run. |
| Traces | Implemented (PG) | `agent_runs`, `agent_steps`, `GET /runs/{id}`, UI page |
| OpenTelemetry-compatible tracing / metrics | **Not implemented** | No OTel dependency or spans; no metrics endpoint |

### Temporal model (§9)

| Requirement | Status |
| --- | --- |
| Promulgation, publication, effective, expiration dates; observation/retrieval timestamps | Implemented (document + raw-store fields) |
| As-of resolution; promulgated-but-not-effective; law that applied instead | Implemented and tested (`resolve_version`, `test_version_tools_report_the_law_that_applied_instead`) |
| Provision-level effective dates (split effectivity) | Implemented (last three commits) |
| Amendments affecting selected provisions → consolidated version | **In progress** (uncommitted consolidation work). Before it, partial amendments were reported as "not consolidated" rather than applied. |
| Transition rules of replacements | Not implemented (recorded as evidence text only) |
| Applicability date distinct from effective date | Not modelled separately |

### Update pipeline (§13, §14)

| Requirement | Status |
| --- | --- |
| Source adapters, allowlist, polite fetching, manual upload | Implemented (congbao.chinhphu.vn only) |
| New / duplicate / modified / metadata-only detection | Implemented and tested |
| Raw file + URL + retrieval time + hash | Implemented |
| Impact analysis (provisions, chunks, embeddings, eval queries, saved answers) | Implemented |
| Proposal → staging (savepoint dry run) → gates → human approval → alias release → rollback | Implemented and tested (`test_update.py`, 9 tests) |
| Only changed chunks re-embedded; metadata-only changes do not re-embed | Implemented (embedding cache); live run: 3 new chunks embedded, 992 reused |
| Scheduler | **Not implemented**: the monitor is run by CLI/API, nothing runs it on a schedule |
| LLM-assisted relationship extraction / change classification | Not implemented (deterministic regex only; a deliberate MVP choice) |
| Never fine-tune during ingestion | Holds: no training code exists in VietLaw |

### Evaluation (§15)

| Requirement | Status |
| --- | --- |
| Retrieval: Recall@K, MRR@K, nDCG@K, version accuracy, latency | Implemented; ablation lexical / vector / hybrid / hybrid+citations in `docs/eval/M7_evaluation_report.md` |
| Agent: status, citations, tool calls, latency | Implemented (live runs via the Kaggle proxy); cost not reported |
| Update: change detection, gates, rollback | Implemented on synthetic laws |
| Dataset size | **Small**: 48 benchmark queries (24 dev / 24 test, 2 per category), 5 seed documents, 992 chunks. Differences of one query move hit@1 by ~0.05, so most ablation differences are not significant. |
| Held-out discipline | Agent test split was run once (18/24); later fixes were tuned on dev failures. The docs say so. |
| Base vs fine-tuned embedding ablation | Not possible yet: no real fine-tuned checkpoint |

### Testing (§16): required cases

Checked by test name and content (grep), not by exhaustive reading.

| Case | Covered? |
| --- | --- |
| Valid / invalid source (allowlist) | Yes |
| Duplicate, modified document, metadata-only | Yes |
| Wrong citation, fabricated quote | Yes |
| Ambiguous work (citation disambiguation) | Yes, at retrieval level |
| Future-effective law, repealed law | Yes |
| Amendment to one provision | Yes (and expanding with the consolidation work) |
| Partial parsing failure / unreadable document | Yes |
| Tool error, refusal, missing credentials | Yes |
| Failed evaluation gates, rollback | Yes |
| Vector index missing → lexical fallback | Yes (`test_search_degrades_to_lexical_without_vectors`); Qdrant **down at query time** not tested |
| LLM timeout | Code path exists (`status="timeout"`); **no test** |
| Prompt injection in source | **No deterministic test** |
| Conflicting sources in an answer | Ingestion conflicts tested; **no agent-level test** (and no CONFLICTING status) |

### Documentation (Rule 8)

| Doc | Status |
| --- | --- |
| README, ARCHITECTURE, per-area docs (INGESTION, RETRIEVAL, AGENT, COMPARISON, UPDATE), eval reports | Present |
| ROADMAP, DECISIONS | Added by this audit |
| API, DATA_MODEL, SECURITY, CHANGELOG, EVALUATION (as a living doc, not a milestone report) | Missing |

## 6. Technical debt and risks

1. **No remote, no CI.** Every check depends on a developer running it. One accidental disk loss loses the project.
2. **Concurrent writers.** The consolidation work is being edited outside this session; it touches the version resolver, which every temporal answer depends on. It should land as its own reviewed commit before other temporal work starts.
3. **Evaluation is too small to rank methods.** 21 scorable queries per split. Treat the ablation as a smoke signal, not a result.
4. **Single source adapter.** Only the official gazette; vbpl.vn (consolidated texts, status) is not integrated.
5. **Answer taxonomy mismatch** with the master prompt (§5 above). Changing it touches the schema, verifier, UI and eval harness, so it needs a decision first.
6. **CPU-only embedding.** First index build ~20 min on 992 chunks; fine for the seed corpus, not for a large corpus.
7. **Proprietary checkpoint.** The public repo cannot ship the Meddies model; any fine-tuning claim needs a real checkpoint and the ablation.

## 7. Integration points for future work

- New source: implement a fetcher on `sources/http.PoliteFetcher` with its own allowlist, register it in `update/monitor.py`.
- New tool: add a function in `agent/tools.py` decorated with `traced`, typed result in `agent/schemas.py`; it is automatically subject to the budget.
- New answer field or status: `agent/schemas.py` → `agent/verifier.py` → `eval/agent.py` → `web/src/app/page.tsx`.
- New embedding model: env only (`VIETLAW_EMBEDDING_*`); the cache key isolates it.
