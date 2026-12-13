# Ontology and Data Model (M2)

This is what M2 built from the approved design ([../research/ONTOLOGY_DESIGN.md](../research/ONTOLOGY_DESIGN.md)). The design stays the *why*; this page is the *what is there now*. Migration: `migrations/versions/20261128_0005_ontology_ontology_foundation.py`.

| Layer | Module | Holds |
| --- | --- | --- |
| Ontology (meaning) | `ontology/vocabulary.py` | Every relationship, its allowed source and target types, and how it is stored |
| Schema (storage) | `db/models.py`, `db/enums.py`, migration 0005 | Tables, foreign keys, unique and check constraints, indexes, immutability triggers |
| Identity | `ingest/ids.py` | Canonical IDs and the work identity key |
| Domain models | `ontology/domain.py` | Read models returned by services; write commands that validate input before the database sees it |
| Repositories | `ontology/repositories.py` | One protocol + one SQLAlchemy implementation per entity; `unit_of_work` for transactions |
| Services | `ontology/services.py` | Lookups, version as of a date, relationships, CITED_BY |
| Validation | `ontology/validation.py` | 23 named rules with severity and fix hints |
| API / CLI | `api/ontology.py`, `vietlaw validate`, `vietlaw sample load` | Read-only endpoints under `/ontology` |
| Sample data | `data/sample/ontology_sample.json`, `ontology/sample.py` | Synthetic data (labelled), loaded through the repositories |

## 1. Ontology diagram

The concepts and how they relate, independent of tables. Dashed lines are relationships that are **not** rows in `legal_relationships` (column, table or derived).

```mermaid
flowchart LR
  Authority([IssuingAuthority])
  Source([LegalSource])
  Work([LegalWork])
  Doc([LegalDocument])
  Ver([LegalVersion])
  Prov([LegalProvision])
  Term([LegalTerm])
  Concept([LegalConcept])
  Mention([CitationMention])
  Res([ResolvedCitation])
  Ev([Evidence])
  Rule([ApplicabilityRule])
  Chunk([LegalChunk])
  Upd([UpdateEvent])
  Obs([SourceObservation])
  Interval[[valid_from, valid_to)]]

  Doc -- ISSUED_BY --> Authority
  Work -- HAS_VERSION --> Ver
  Ver -. CONTAINS (FK) .-> Prov
  Prov -. CONTAINS (FK) .-> Prov
  Doc -- AMENDS / SUPPLEMENTS --> Work
  Doc -- REPLACES --> Work
  Doc -- REPEALS --> Work
  Doc -- "PARTIALLY_REPEALS (+ scope)" --> Work
  Doc -- IMPLEMENTS --> Work
  Prov -- REFERENCES --> Prov
  Prov -. "CITED_BY (derived)" .-> Prov
  Prov -- DEFINES --> Term
  Term -. "SKOS match" .-> Concept
  Prov -. "mentions" .-> Mention
  Mention -. "candidate resolutions" .-> Res
  Res -. "target" .-> Work
  Ver -. "VALID_DURING (columns)" .-> Interval
  Prov -. "own window (columns)" .-> Interval
  Rule -. "governs facts before date" .-> Ver
  Doc -. "GROUNDED_BY (fact_evidence)" .-> Ev
  Chunk -. "derived from" .-> Prov
  Source -. "observed" .-> Obs
  Obs -. "triggers" .-> Upd
  Upd -. "proposes" .-> Ver
```

`GET /ontology/vocabulary` returns the same table as data, so the API, the validation rules (V-R5) and this diagram cannot drift apart.

## 2. ER diagram

New in M2 are `source_observations`, `evidence_spans`, `fact_evidence`, `citation_mentions`, `citation_resolutions`, `legal_terms`, `legal_concepts`, `term_concepts` and `applicability_rules`. Columns were added to `legal_works`, `legal_documents`, `legal_versions`, `legal_relationships`, `legal_authorities` and `update_jobs`.

```mermaid
erDiagram
  legal_sources ||--o{ legal_documents : "fetched from"
  legal_sources ||--o{ source_observations : "observed on"
  source_observations }o--o| legal_documents : "led to"
  update_jobs }o--o| source_observations : "triggered by"
  legal_authorities ||--o{ legal_authorities : "parent"
  legal_authorities ||--o{ legal_works : "issues"
  legal_authorities ||--o{ legal_documents : "ISSUED_BY"
  legal_works ||--o{ legal_documents : "publications"
  legal_works ||--o{ legal_versions : "HAS_VERSION"
  legal_versions ||--o{ legal_version_documents : "built from"
  legal_documents ||--o{ legal_version_documents : ""
  legal_versions ||--o| legal_versions : "superseded_record"
  legal_versions ||--o{ legal_provisions : "CONTAINS"
  legal_provisions ||--o{ legal_provisions : "parent"
  legal_provisions ||--o{ legal_chunks : "indexed as"
  legal_provisions ||--o{ citation_mentions : "mentions"
  citation_mentions ||--o{ citation_resolutions : "candidates (≤1 selected)"
  legal_provisions ||--o{ legal_terms : "DEFINES"
  legal_terms ||--o{ term_concepts : ""
  legal_concepts ||--o{ term_concepts : ""
  legal_concepts ||--o| legal_concepts : "broader"
  legal_provisions ||--o{ applicability_rules : "states"
  legal_works ||--o{ applicability_rules : "applies to"
  legal_versions ||--o{ applicability_rules : "governing version"
  legal_documents ||--o{ evidence_spans : "quoted from"
  legal_provisions ||--o{ evidence_spans : "located in"
  evidence_spans ||--o{ fact_evidence : "GROUNDED_BY"
  legal_documents ||--o{ legal_relationships : "source document"

  legal_works {
    string id PK "work:45-2019-qh14"
    string identity_key UK "vn:45-2019-qh14"
    string identity_method
  }
  legal_documents {
    string id PK "doc:congbao:45-2019-qh14"
    date promulgation_date
    date publication_date
    date effective_date
    string effective_date_certainty "stated|derived|reported|conflicting|unresolved"
    date expiration_date
    string source_url
    string raw_hash
    timestamptz observed_at
    timestamptz created_at "ingestion time"
  }
  legal_versions {
    string id PK "ver:45-2019-qh14:2021-01-01"
    date valid_from "inclusive"
    date valid_to "exclusive, NULL = open"
    string status
    string temporal_certainty
    timestamptz recorded_at "transaction time"
    string superseded_record_id FK
  }
  legal_provisions {
    string id PK "version#path"
    string path "dieu-3/khoan-2"
    text exact_text "immutable"
    date effective_from "own window"
    date effective_to
  }
  legal_relationships {
    uuid id PK
    string relationship_type
    string status "candidate|validated|structural|flagged|rejected"
    date effective_date
    date mentioned_date
    jsonb scope
    timestamptz recorded_at
  }
  fact_evidence {
    string fact_type PK
    string fact_id PK
    string evidence_span_id PK
    string role "primary|supporting|contradicting"
  }
  applicability_rules {
    string id PK
    string condition_kind
    date fact_date_from
    date fact_date_before
  }
```

## 3. Identity

| Entity | ID | Unique constraint |
| --- | --- | --- |
| LegalWork | `work:<number>`; local numbers `work:<issuer>:<number>` | `identity_key` unique |
| LegalDocument | `doc:<source>:<number>` | `(source_id, content_hash)` |
| LegalVersion | `ver:<number>:<valid_from>` | PK; no overlap among released versions of a work (V-T1) |
| LegalProvision | `<version id>#<path>` | `(legal_version_id, path)` |
| LegalTerm | `term:<label>@<defining provision>` | `(normalized_label, defining_provision_id)` |
| CitationMention | `mention:<provision>@<start>-<end>` | `(from_provision_id, char_start, char_end, raw_text)` |
| CitationResolution | `<mention>-><target>` | `(mention, target type, target, path)`; partial unique index: one `selected` per mention |
| EvidenceSpan | `span:<document>@<start>-<end>:<hash8>` | `(document, provision, start, end, quote_hash)` |
| LegalRelationship | UUID | `(source, type, target, effective_date, source_document)` NULLS NOT DISTINCT |

**Work identity key** (`ids.work_identity_key`):

- `vn:<number root>` for central documents.
- `vn:<issuer>:<number root>` for local ones, whose numbers (`01/2024/QĐ-UBND`) repeat in every province.
- The document type is deliberately left out. The gazette labels the 2019 Labour Code "Nghị quyết" ([../INGESTION.md](../INGESTION.md)), so a key built from the page's type would split one work in two.
- A local number with no known issuer gets a provisional key, and V-I2 lists it. We never guess an issuer.

## 4. Time

| Attribute | Column | Note |
| --- | --- | --- |
| Promulgation date | `legal_documents.promulgation_date` | |
| Publication date | `legal_documents.publication_date` | |
| Effective date | `legal_documents.effective_date` + `effective_date_certainty` | Stated by the text, derived ("kể từ ngày ký"), reported by the page only, conflicting, or unresolved |
| Expiration date | `legal_documents.expiration_date`; `legal_versions.valid_to` | |
| Version validity | `legal_versions.valid_from` / `valid_to` | Half-open interval; `temporal_certainty` |
| Provision window | `legal_provisions.effective_from` / `effective_to` | A clause with its own date |
| Applicability period | `applicability_rules` | Transition rules: which facts an older version still governs |
| Observed timestamp | `source_observations.observed_at`; `legal_documents.observed_at` | Listing seen |
| Retrieval timestamp | `source_observations.fetched_at` | Bytes fetched |
| Ingestion timestamp | `created_at`, `recorded_at` | Transaction time (light bitemporality, O-3) |

**As-of query.** `LegalLookupService.version_as_of(work, as_of, fact_date=None)`, also `GET /ontology/as-of`, works like this:

- It resolves the version whose interval contains `fact_date` if one is given, else `as_of` (decision O-6).
- If both dates are given and the answers differ, it reports both.
- The core test is `valid_from <= d AND (valid_to IS NULL OR valid_to > d) AND status <> 'draft'` (`legal/temporal.in_force_clause`), served by the index `(legal_work_id, valid_from, valid_to)`.
- The result also lists everything that can make the effective date insufficient:
  - provisions with their own dates;
  - partial changes not yet in the stored text;
  - unreviewed edges;
  - dates that are not stated in the text;
  - transition rules. These are shown, never applied (O-4).

**Immutable history** (migration triggers `protect_legal_version` and `protect_legal_provision`):

- A provision's text, path, parent and type never change.
- A version's work, start date, label, evidence and build method never change.
- What may change: `valid_to` (closing a version, or reopening it on rollback), `status`, certainty, review fields and `superseded_record_id`.
- Only draft versions and their provisions can be deleted.
- A violation raises `check_violation` with a hint, e.g. "Build a new version and set superseded_record_id on this one."

## 5. Validation rules

`uv run vietlaw validate` (exit 1 on any `block`), `GET /ontology/validation?rule=…`.

| Rule | Checks | Severity |
| --- | --- | --- |
| V-I1 | One instrument, one work (same number + issuer on two works) | block |
| V-I2 | Missing identifiers: no identity key, local number without issuer, document without number | warn |
| V-DUP1 | A term defined twice in one version | warn |
| V-REQ1 | Released version without source documents | block |
| V-REQ2 | Document without `source_url` and `raw_hash` | warn |
| V-REF1 | Edge source does not exist (polymorphic, no FK can check it) | block |
| V-REF2 | Edge target not ingested yet | warn |
| V-ORPH1 | Orphans: document without work, version without provisions, unused evidence span, mention without resolution | warn |
| V-P1 | Hierarchy: parent in another version, wrong level (clause under point), path not extending the article's | block |
| V-R1 | Lower-ranked authority repealing a higher one's act | warn |
| V-R2 | REPLACES cycle | block |
| V-R4 | PARTIALLY_REPEALS without scope | block |
| V-R5 | Edge outside the vocabulary's domain/range | block |
| V-T1 | Overlapping released versions of one work | block |
| V-T2 | Provision window outside its version | warn |
| V-T3 | Version start with no supporting evidence | warn |
| V-T4 | Effective before promulgated | warn |
| V-T5 | Conflicting or unresolved dates (review list) | warn |
| V-E1 | Validated fact without a primary evidence span | warn |
| V-E2 | Validated fact with only contradicting evidence | block |
| V-E3 | Evidence span inconsistent: hash, offsets, quote not in provision | block |
| V-D1 | Term label absent from its defining provision | warn |
| V-C1 | Selected citation resolution pointing at nothing | warn |

Each violation names the entity and says what is wrong ("version X overlaps Y from 2022-01-01"). Each rule carries a fix hint.

### First run on the real data (dev database, 2026-11-28)

The dev database holds the gazette seed plus later update proposals. After migration 0005: **0 blocking, 21 warnings**.

- **V-T2, 4 warnings, a real temporal gap.** Clauses of `ver:24-2026-qh16:2027-03-01` take effect on 2027-01-01, before their version starts. Version resolution opens versions at the document's main effective date, so on dates between 2027-01-01 and 2027-03-01 these clauses are invisible. This is a finding in existing ingestion. It is not fixed in M2.
- **V-E1, 7 warnings.** Validated edges still carry their evidence as JSON, not as evidence spans. The backfill is a later step (roadmap v2-M2 "provenance foundation").
- **V-REF2, 10 warnings.** Edges name laws that are not ingested yet (e.g. 35/2002/QH10). Expected with a 5-document corpus.

## 6. What M2 did not change

- **`citations` is still written by ingestion.** `citation_mentions` and `citation_resolutions` exist and are used by the sample, the services and CITED_BY. Moving the citation resolver to write them, and turning `citations` into a view, is scheduled with the retrieval work (design §4.8).
- **Provision lineage** (design §4.4) is not built. Its table arrives with comparison work.
- **No RDF export yet** (O-5: late).
- **Retrieval, the agent and the protected embedding subsystem are untouched.** The only behaviour changes in existing code are:
  - provision-level repeals are now stored as `partially_repeals`, and every reader of repeals handles it;
  - new edges get a `status` and a `scope`;
  - new works get an identity key.
