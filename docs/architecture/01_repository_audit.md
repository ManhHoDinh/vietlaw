# Repository Audit: ontology-first review (v2 M0)

Date: 2026-11-28. Branch `feat/close-master-prompt-gaps`. This audit was read-only: no code, schema or protected file was changed.

Earlier audits are kept, not replaced:

- [../M0_REPOSITORY_AUDIT.md](../M0_REPOSITORY_AUDIT.md), the greenfield audit from 2026-11-23;
- [../REPOSITORY_AUDIT.md](../REPOSITORY_AUDIT.md), the master-prompt re-audit from earlier today.

This one asks a different question: **how far is the system from an ontology-first, temporal legal RAG**, as the v2 brief defines it?

## 1. Starting point: the brief assumes greenfield, the repository is not

The v2 brief says "do not begin M1" and "do not implement ontology, agents, migrations or ingestion yet". All of these already exist and are tested:

| Area | What exists | Evidence |
| --- | --- | --- |
| Ontology core | Work / Document / Version / Provision, authorities, sources, typed edge table with evidence + confidence + `needs_review`, citations, chunks | `src/vietlaw/db/models.py`, 4 Alembic migrations |
| Temporal | Separate promulgation / publication / effective / expiration dates; versions `[valid_from, valid_to)`; provision-level effective dates; as-of resolver that reports "promulgated but not yet effective" and the law that applied instead | `legal/versions.py`, `legal/temporal.py`, `legal/effective_scope.py`, `ingest/effective.py` |
| Consolidation | Amending-law instructions parsed and applied to build consolidated versions | `legal/amendments.py`, `ingest/consolidate.py` |
| Retrieval | Embedding adapter, PG full-text + Qdrant + RRF, exact-citation fast path, as-of filters | `retrieval/` |
| Agent | One PydanticAI agent, 13 typed read-only tools, budget, deterministic verifier, abstention, evidence grades, injection defence | `agent/` |
| Update pipeline | Monitor → fetch → parse → diff → impact → stage (savepoint) → gates → approval → alias release / rollback; scheduled worker | `update/`, `sources/` |
| Evaluation | Retrieval ablation (lexical / vector / hybrid / +citations), alignment, update and agent harnesses | `eval/`, `docs/eval/M7_evaluation_report.md` |
| UI / API | FastAPI (27 routes), Next.js (10 pages) | `api/`, `web/` |

So this M0 does what the brief intends: research, ontology design, architecture, roadmap. It **does not redo** what exists. The roadmap in [../roadmap/ROADMAP_V2.md](../roadmap/ROADMAP_V2.md) is written as deltas on top of the current system. The original M1–M8 are complete, so the new milestones are named **v2-M1 … v2-M8** to avoid confusion.

## 2. Workspace state at audit time

| Item | State |
| --- | --- |
| Commits | 16; HEAD `b47228c` |
| Remote | None (`git remote -v` empty), so the CI workflow file cannot run |
| Uncommitted (not mine, not reviewed here) | DOCX list-numbering extraction (`ingest/extract.py` +130, with tests), CPU-only torch index for Linux (`pyproject.toml`, `uv.lock`), sentence-transformers 6 rename shim (`retrieval/embedding.py`), a health-probe exclusion fix (`observability.py`), Dockerfile, CLI. Also 5 untracked eval result files |
| Size | ~14k lines in `src/vietlaw`; 185 tracked files |
| Corpus | 5 seed documents from the official gazette, 992 chunks |

Checks were not re-run for this audit; the uncommitted work belongs to someone else. The last recorded full run is 199 passed ([../REPOSITORY_AUDIT.md](../REPOSITORY_AUDIT.md) §2).

## 3. Entity-by-entity gap analysis against the v2 ontology

Legend: ✅ exists as specified · ◐ exists in another shape · ✗ missing.

| v2 entity | Today | Gap |
| --- | --- | --- |
| LegalWork | ✅ `legal_works` | Identity is type + number root. Local documents (`…/QĐ-UBND`) will collide without issuer qualification (see VLO paper §3) |
| LegalDocument | ✅ `legal_documents` with `document_role` | — |
| LegalVersion | ✅ `legal_versions` + `legal_version_documents` | No record of *when we learned* a version (no transaction time beyond `created_at`) |
| LegalProvision | ✅ version-scoped, `path` + `content_hash` | Lineage across versions is computed on the fly (`legal/alignment.py`) and not stored. Renumbering breaks path identity: in the Labour Code 2012 → 2019, 87% of shared article numbers hold different text (VLO paper §7.2) |
| LegalSource | ✅ `legal_sources` | — |
| IssuingAuthority | ✅ `legal_authorities` | Name differs only; no rename needed (D-011) |
| CitationMention | ◐ merged into `citations` | No character span, no parser version |
| ResolvedCitation | ◐ merged into `citations` | One resolution per mention. No record of which rule resolved it, or of static vs. dynamic reference (does "Điều 5 Luật X" mean the version in force when the citing text took effect, or today's?) |
| LegalRelationship | ✅ `legal_relationships` | Edge types missing; no explicit review status (see §4) |
| LegalTerm | ✗ | Definitions ("Giải thích từ ngữ") are not extracted |
| LegalConcept | ✗ (`topics` schema only, empty) | — |
| LegalChunk | ✅ `legal_chunks` | — |
| Evidence | ◐ JSON inside edges (`evidence`), versions (`version_evidence`), answers | Not first-class, so no shared "grounded by" check and no span offsets |
| UpdateEvent | ◐ `update_jobs` + `audit_log` | There is no source-observation log: when a listing was seen and when bytes were fetched are mixed into raw-store metadata and `observed_at` |

## 4. Relationship types

| v2 type | Today | Recommendation |
| --- | --- | --- |
| CONTAINS | ✅ (`parent_provision_id` + enum) | Keep the FK. Emit an edge only in the RDF export |
| AMENDS, REPLACES, REPEALS, SUPPLEMENTS, IMPLEMENTS, REFERENCES, ISSUED_BY | ✅ | — |
| PARTIALLY_REPEALS | ◐ REPEALS with a provision target / evidence scope | Add as an explicit type. "Repealed in part" must never read as "repealed" |
| DEFINES | ✗ | Add, provision → LegalTerm |
| CITED_BY | — | Do **not** store. It is the inverse of REFERENCES / citation resolutions; serve it as a view or query |
| GROUNDED_BY | ✗ | Fact → Evidence; a link table, not a legal relationship |
| VALID_DURING | ◐ interval columns | Keep the intervals as columns (indexable, constraint-checked). Emit VALID_DURING only in the RDF export, as a time interval |
| HAS_VERSION, RELATED_TO | exist, not in the v2 list | Keep |

## 5. Temporal model

| v2 time | Today |
| --- | --- |
| Promulgation, publication, effective, expiration | ✅ document columns |
| Applicability period | ✗ not separated from effectivity. Transition clauses ("hợp đồng đã giao kết trước ngày … tiếp tục thực hiện theo …") are kept as evidence text only |
| Source observation time | ◐ `observed_at` |
| Retrieval (fetch) time | ◐ raw-store metadata |
| Ingestion time | ◐ `created_at` |

There is also a gap the brief implies but does not name: **the date of the legal fact.** A question asked today about a contract signed in 2018 must be answered under the law that governed the contract, which may not be the law in force today. Today `as_of` serves both as the question's date and the fact's date. See [../research/ONTOLOGY_DESIGN.md](../research/ONTOLOGY_DESIGN.md) §5.

## 6. Agent tools (v2 list vs. existing)

| v2 tool | Existing | Gap |
| --- | --- | --- |
| get_provision, resolve_citation, compare_provisions | same names | — |
| get_version_as_of_date | `get_legal_version` | none (name only) |
| get_legal_status | `check_legal_status` | none |
| get_amendment_history | `find_amendments` | none |
| get_document_versions | `get_document_history` | none |
| get_legal_work | ◐ `get_document` resolves the work | thin new tool, or extend `get_document` |
| search_legal_terms | ✗ | needs LegalTerm |
| get_replacement_chain | ✗ | recursive REPLACES walk |
| verify_claim_against_provision | ◐ verifier runs after the answer | expose the same deterministic checks as a tool |
| search_latest_documents | ◐ `search_official_sources` (web leads only) | add a local "recently ingested" query |
| get_update_impact | ✗ (impact reports exist in `update_jobs`) | read-only wrapper |

**Recommendation:** keep the existing names. Renaming changes the prompt and invalidates eval comparisons. Add the five missing tools. Hide `search_lexical` and `search_vector` from the agent by default: they exist for ablation, and every extra tool makes tool choice worse. Details in [05_agent_and_tools.md](05_agent_and_tools.md).

## 7. What is genuinely strong and should not be reworked

- Version immutability and the as-of resolver, including split effectivity.
- Code-based citation verification (D-010) and computed evidence grades (D-012).
- Index versions with alias release and an embedding cache keyed by content hash and model version. This already meets "re-embed only changed chunks" and "metadata-only changes do not re-embed".
- Staging in a savepoint, gates, human approval and rollback.

## 8. Weak points that matter more than new ontology features

1. **The evaluation is too small to show whether ontology features help.** 21 scorable queries per split. Every ablation in v2 needs the larger benchmark first (R5 in the old roadmap, now v2-M1).
2. **One source.** Status and consolidated texts from vbpl.vn are missing (R6). Cross-source conflict detection depends on a second source.
3. **The corpus is 5 documents.** Graph expansion, term resolution and replacement chains need hundreds of connected documents before they do anything measurable.
4. **No remote or CI.**
