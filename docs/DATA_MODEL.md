# Data Model

PostgreSQL 16 via SQLAlchemy 2 (`src/vietlaw/db/models.py`, vocabularies in `db/enums.py`), migrations in `migrations/versions/`. Vectors live in Qdrant; everything else, including the ontology graph, is relational (decision D-005).

Closed vocabularies are `VARCHAR` + `CHECK` constraints rather than native PG enums, so adding a value is a cheap migration.

> **v2 (M2, 2026-11-28):** migration 0005 adds evidence spans, citation mentions/resolutions, terms, concepts, transition rules, source observations, fact status, temporal certainty, identity keys and immutability triggers. See [architecture/09_ontology_and_data_model.md](architecture/09_ontology_and_data_model.md); the tables below describe the v1 core, which is unchanged.

## Legal ontology

```mermaid
erDiagram
  legal_works ||--o{ legal_documents : "publications"
  legal_works ||--o{ legal_versions : HAS_VERSION
  legal_versions ||--o{ legal_version_documents : "built from"
  legal_documents ||--o{ legal_version_documents : ""
  legal_versions ||--o{ legal_provisions : CONTAINS
  legal_provisions ||--o{ legal_provisions : "parent / child"
  legal_provisions ||--o{ citations : "cites"
  legal_provisions ||--o{ legal_chunks : "indexed as"
  legal_authorities ||--o{ legal_documents : ISSUED_BY
  legal_sources ||--o{ legal_documents : "fetched from"
  legal_documents ||--o{ legal_relationships : "evidence for"
  topics ||--o{ provision_topics : ""
  legal_provisions ||--o{ provision_topics : ""
```

| Table | Entity | Key fields |
| --- | --- | --- |
| `legal_works` | **LegalWork**: the instrument across time ("Bộ luật Lao động") | `id` from canonical identity (type + number root), `aliases` (document numbers), `document_type` |
| `legal_documents` | **LegalDocument**: one publication (original, amending, consolidated) | `document_number`, `document_role`, `promulgation_date`, `publication_date`, `effective_date`, `expiration_date`, `status`, `source_url`, `raw_uri`, `raw_hash`, `content_hash`, `observed_at`, `identity_confidence`, `needs_review`, `extra` (issues, effective-date evidence) |
| `legal_versions` | **LegalVersion**: the law's text valid over `[valid_from, valid_to)` | `status` (`draft` / `active` / `superseded` / `needs_review`), `version_evidence`, `resolution_confidence`. Never overwritten: closed by setting `valid_to`. |
| `legal_version_documents` | which documents a version was built from (an original plus applied amendments) | `role`, `ordinal` |
| `legal_provisions` | **LegalProvision**: Phần / Chương / Mục / Điều / Khoản / Điểm node | `id` = `version_id#path`, `path` (`chuong-2/dieu-10/khoan-2/diem-a`, stable across versions), `exact_text`, `content_hash`, `effective_from` / `effective_to` (provision-level overrides when a clause takes effect on its own date), `provenance` |
| `legal_relationships` | edges: AMENDS, REPLACES, REPEALS, SUPPLEMENTS, IMPLEMENTS, REFERENCES, RELATED_TO, HAS_VERSION, ISSUED_BY, CONTAINS | `source_entity_*`, `target_entity_*`, `effective_date`, `source_document_id`, `evidence` (snippet, scope), `confidence`, `needs_review`, `extracted_by` |
| `citations` | **Citation**: a reference found in a provision's text | `raw_text`, `target_document_id`, `target_provision_path`, `status` (`resolved` / `ambiguous` / `unresolved`), `candidates`, `confidence` |
| `legal_authorities` | **LegalAuthority** (Quốc hội, Chính phủ, …) | `aliases` |
| `legal_sources` | **LegalSource** | `source_type`, `trust_level`, `allowed_hosts` (fetch allowlist), `monitoring_strategy`, `monitoring_status`, `last_checked_at`, `consecutive_failures`, `last_error` |
| `topics`, `provision_topics` | **Topic** taxonomy (schema only; not populated yet) | |

### Provenance and uncertainty

Every extracted fact can be traced back: documents keep the raw file (`raw_uri`, `raw_hash`) and source URL; relationships keep the source document, a text snippet and a confidence; versions keep `version_evidence`. Uncertain identity or relationships set `needs_review` instead of being merged silently. Parsing problems are listed in `legal_documents.extra.issues`.

## Temporal model

| Date | Where |
| --- | --- |
| Promulgation, publication, effective, expiration | `legal_documents` |
| Validity of the consolidated text | `legal_versions.valid_from` / `valid_to` |
| Provision-level effectivity | `legal_provisions.effective_from` / `effective_to` (override the version's window) |
| Relationship effect (amendment, repeal) | `legal_relationships.effective_date` |
| Observation / retrieval | `legal_documents.observed_at`, raw store metadata |

A provision applies on day *d* iff its version is `active`, `valid_from ≤ d < valid_to` (open end = still valid), and its own window (if set) contains *d*. In Python the rule is `legal/temporal.py` (`provision_applies`, `provision_window`), used by the agent tools and the citation verifier. Retrieval applies the same rule in SQL plus `retrieval/early.py` for provisions that take effect before or after their version; integration tests cover both directions (`test_provisions_in_force_early_…`, `test_provisions_in_force_late_…`).

## Retrieval and index versions

| Table | Purpose |
| --- | --- |
| `legal_chunks` | one chunk per Điều (split by Khoản when long): `chunk_text`, `embedding_text` (breadcrumb header + text), `content_hash`, `chunking_version`, `search_ascii` / `search_vector` (PG full-text) |
| `embedding_cache` | vectors keyed by `(content_hash, embedding_model_version, prompt_name)`: unchanged text is never re-encoded, and a model change can never reuse stale vectors |
| `index_versions` | one per build: Qdrant `collection_name`, `status` (`building` → `staged` → `released` / `retired` / `rolled_back`), `embedding_model_version`, `chunking_version`, `build_stats`, `evaluation_report` |
| `index_version_chunks` | which chunks an index holds, and whether each vector was reused |

Production reads through the Qdrant alias `vietlaw_chunks_prod`; release and rollback swap the alias (D-008). Since M6 each `index_version_chunks` row also records `content_hash`, `metadata_hash` and `change` (`unchanged`, `payload_updated`, `added_reused`, `added_encoded`) for incremental builds; `source_observations` records the source identifier, status (`listed`, `fetched`, `fetch_failed`, `removed_from_source`), raw URI, content hash and fetch error.

## Update workflow and audit

| Table | Purpose |
| --- | --- |
| `update_jobs` | one event's workflow (M6): `status` = last checkpoint (`queued` → `discovered` … `evaluated` → `awaiting_approval` → `released` / `rejected` / `rolled_back`; `failed`, `retry_wait`, `dead_letter`, `skipped_duplicate`, `proposed`), `stage` = next stage, `idempotency_key` (unique), `trigger`, `attempts`, `next_attempt_at`, `checkpoint` (completed stages, stage outputs, resume status), lease fields, `plan_fingerprint`, `change_kind`, previous vs new document/version/hash, `diff` (change set by level), `impact_report`, `validation_report` (gate results), `staged_index_version_id`, approval fields |
| `update_job_events` | append-only trace per job: seq, stage, event (started, completed, failed, retry_scheduled, dead_lettered, duplicate_event, approved, stale_plan, published, …), attempt, status after, duration, detail, OTel trace id |
| `update_reviews` | approval history: approve / reject / rollback / resume, actor, note, plan fingerprint and evaluation digest shown, outcome (released, superseded, gates_failed, …) |
| `publication_events` | what production served: each publish and rollback, index version and the previous one, dataset changes (activated, closed, reopened, drafted versions) |
| `audit_log` | every state-changing action: who, what, which entity, details |

## Agent traces

| Table | Purpose |
| --- | --- |
| `agent_runs` | question, `as_of`, run `status`, model, `prompt_version`, index used, full `answer` JSON (including the computed `evidence` grade), verifier issues, `usage` (tokens, tool calls, cost if priced), duration, error |
| `agent_steps` | each tool call in order: tool, arguments, result summary (including `instruction_like_text` flags), duration, error |
