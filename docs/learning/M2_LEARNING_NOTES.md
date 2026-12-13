# M2 Learning Notes: legal data model, ontology and time

Read alongside [../architecture/09_ontology_and_data_model.md](../architecture/09_ontology_and_data_model.md) (diagrams, rule table) and the code under `src/vietlaw/ontology/`. The examples use the synthetic sample (`data/sample/ontology_sample.json`, invented law marked "[MẪU]") and, where noted, the real gazette seed.

Try it (needs PostgreSQL):

```bash
uv run alembic upgrade head
uv run vietlaw validate                  # integrity rules over whatever is stored
VIETLAW_DATABASE_URL=postgresql+psycopg://…/vietlaw_sample uv run vietlaw sample load   # a separate database
curl 'localhost:8000/ontology/as-of?work=901/2030/QH99&as_of=2026-06-01&fact_date=2025-03-01'
```

## Part 1: concepts

### Knowledge representation

How a system stores what it knows so that it can **reason** with it, not only retrieve it. Three choices matter:

1. **Things.** Which kinds of thing exist: works, versions, provisions, terms.
2. **Statements.** What can be said about them: "Law 903 REPLACES Law 901 from 2026-01-01".
3. **Trust.** How sure we are and why: status, confidence, evidence.

A vector index represents text. It cannot say that two similar paragraphs are different law, or that one ended on a date. The ontology represents the *legal facts*. Retrieval then ranks text **within** what those facts allow.

### Ontology vs. schema

See also the mentoring answer below.

| | Ontology | Schema |
| --- | --- | --- |
| Question | What do the words mean? | How are rows stored? |
| Example | PARTIALLY_REPEALS goes from a document to a work or provision, and needs a scope | `legal_relationships.relationship_type` is VARCHAR(40) with a CHECK |
| Where | `ontology/vocabulary.py` | `db/models.py`, migrations |
| Changes when | The domain is understood better | Performance or storage needs change |

The same ontology could be stored as RDF triples or as a graph database. We store it in PostgreSQL (D-018). Some ontology relationships are **not** edge rows at all:

- CONTAINS is a foreign key.
- VALID_DURING is two columns.
- GROUNDED_BY is a table.
- CITED_BY is computed.

### Entity identity

"Are these two records the same thing?" Identity must not depend on anything that changes or is unreliable:

- **Not the text.** Text changes with every amendment; a hash of it is a version identity, not a work identity.
- **Not the page's metadata.** The gazette calls the 2019 Labour Code "Nghị quyết". If identity included the type, one law would become two works.
- **Not the number alone, for local documents.** `01/2024/QĐ-UBND` exists in every province. The sample has two `01/2030/QĐ-UBND` from two provinces, and they are two works (`test_same_local_number_from_two_provinces_is_two_works`).

So the identity key is the number root, plus the issuer for local numbers (`ids.work_identity_key`).

### Canonical identifiers

One stable, readable ID per entity, built by **one** function (`ingest/ids.py`), so that every code path produces the same ID for the same thing:

```
work:45-2019-qh14
doc:congbao:45-2019-qh14
ver:45-2019-qh14:2021-01-01
ver:45-2019-qh14:2021-01-01#dieu-3/khoan-1
term:nguoi-lao-dong@ver:…#dieu-3/khoan-1
```

Readable IDs make logs, tests and citations understandable at a glance ("ver:…:2021-01-01#dieu-3/khoan-1" says which law, which period and which clause). They are never derived from text content.

### Relational modelling

The tools we used and what each one guarantees:

| Tool | Guarantees | Example |
| --- | --- | --- |
| Primary key | One row per identity | `legal_provisions.id` |
| Foreign key | The referenced row exists | `legal_provisions.legal_version_id` |
| Unique constraint | No duplicates of a natural key | `(legal_version_id, path)`; `identity_key` |
| Partial unique index | A rule over a subset of rows | One `selected` resolution per mention |
| CHECK | A row-level invariant | `valid_to > valid_from`; vocabularies |
| Trigger | A rule about **changes** | Provision text never changes |
| Validation rule | What constraints cannot express | Overlaps across rows, cycles, polymorphic references |

Polymorphic edges (`source_entity_type` + `source_entity_id`) buy flexibility: one table for every relationship. The price is that no foreign key can check them. That is why V-REF1/V-REF2 exist, and why `SqlRelationshipRepository.add` checks both endpoints before inserting.

### Knowledge graph fundamentals

A knowledge graph is **nodes + typed edges + a vocabulary** that says which edges are allowed (domain → range). Every edge here also carries:

- provenance: the source document and `extracted_by`;
- trust: `status` and `confidence`;
- time: `effective_date` and `mentioned_date`;
- evidence: `fact_evidence`.

Graph questions become SQL: recursive CTEs for ancestors (`SqlProvisionRepository.ancestors`), and graph walks for REPLACES cycles (V-R2). At our size (thousands of works) PostgreSQL does this comfortably. The storage comparison in `03_storage_comparison.md` explains why we did not add a graph database.

### Temporal databases

There are two independent time axes:

- **Valid time.** When something is true *in the law*: `valid_from` / `valid_to`, provision windows, relationship effective dates.
- **Transaction time.** When *our database* believed it: `recorded_at`, `superseded_record_id`, `audit_log`.

Storing both for every fact is "bitemporal". We chose light bitemporality (O-3): transaction time on versions and edges, and the audit log for the rest.

Intervals are **half-open**, `[valid_from, valid_to)`. The day an amendment takes effect belongs to the new version only, with no overlap and no gap (`test_version_as_of`, 2023-06-30 → V1, 2023-07-01 → V2).

### Legal version modelling

- **Amendment** (sửa đổi): same work, new **version**. The old version is closed, never edited.
- **Replacement** (thay thế): new **work** linked by REPLACES (O-1). The old work's last version is closed.
- **Partial repeal** (bãi bỏ một phần): an edge with a scope. The version stays open, and the as-of answer notes the change.
- **Transition rule** (chuyển tiếp): an `applicability_rules` row saying which facts an older version still governs.

## Part 2: mentoring questions

### 1. Why is an ontology different from a database schema?

The ontology states **meaning and rules of the domain**. The schema states **how bytes are laid out**.

- "A partial repeal must say what it repeals" is an ontology rule. It holds whether we store it in PostgreSQL, RDF or a spreadsheet.
- "`scope` is a nullable JSONB column" is a schema decision.

Keeping them apart pays off in three ways:

1. One vocabulary table (`vocabulary.py`) drives write validation (`NewRelationship`), a database audit (V-R5), the API (`/ontology/vocabulary`) and the later RDF export.
2. Storage choices can change without changing meaning. CITED_BY is "computed", not "a column".
3. Experts can review the ontology without reading SQL.

### 2. LegalWork vs. LegalDocument vs. LegalVersion

| | Is | Example | Changes? |
| --- | --- | --- | --- |
| **LegalWork** | The instrument as an abstract thing across its life | "Luật Lao động mẫu" (`work:901-2030-qh99`) | No: it is the identity |
| **LegalDocument** | One concrete publication with its provenance | The text of 901/2030/QH99; the amending law 902/2030/QH99 | No: a new fetch with different bytes is a new record |
| **LegalVersion** | The text **in force** over an interval, built from documents | V1 `[2021-01-01, 2023-07-01)` from the original; V2 `[2023-07-01, 2026-01-01)` from the original + the amendment | No: closed by `valid_to`, corrected by a new record |

One work has many documents and many versions. A version is built from one or more documents (`legal_version_documents`). Mixing up these levels causes the classic error: answering with the *latest published* text instead of the text *in force* on the date.

### 3. Why do provisions need version-aware identities?

"Điều 3 khoản 2" is not one thing:

- In V1 it says 200 hours of overtime.
- In V2 it says 300 hours.
- In the 2012 vs. 2019 Labour Code, the same number usually means a different rule.

If the ID were `work#dieu-3/khoan-2`, then:

- a citation, a chunk or an agent's quote would silently point at whichever text was loaded last;
- historical answers could not be reproduced;
- "what did Điều 3 say in 2022?" would have no answer.

With `ver:…:2021-01-01#dieu-3/khoan-2`, each text has its own identity (`test_the_amended_text_lives_in_a_new_version`). The **path** stays the same across versions, so old and new can still be aligned.

### 4. Why does immutable history matter?

- **Correctness of past answers.** A question about 2022 must get the 2022 text, forever.
- **Reproducibility and audit.** A stored agent answer cites provision IDs. If the text behind an ID could change, the citation would become a lie after the fact.
- **Safe updates.** A bad update is undone by closing or reopening intervals and marking records, never by restoring overwritten text.

M2 enforces this in the database, not only in code: the triggers reject changes to a provision's text and to a version's start, even from raw SQL (`test_provision_text_cannot_change`). What may change is listed explicitly: closing `valid_to`, status, review fields.

### 5. How do temporal queries work?

1. Find the work (by id, number or identity key).
2. Pick the decisive date: `fact_date` if given (when the contract was signed), else `as_of`.
3. Select released versions whose half-open interval contains the date:

   ```sql
   valid_from <= :d AND (valid_to IS NULL OR valid_to > :d) AND status <> 'draft'
   ```

   This is served by the index `(legal_work_id, valid_from, valid_to)`. More than one hit is reported as an overlap, never silently resolved.
4. Then check everything the interval does not capture:
   - provisions with their own windows;
   - partial repeals or amendments in effect but not merged into the text;
   - certainty of the dates;
   - unreviewed edges;
   - transition rules that may hand the fact to an older version.

Step 4 is why "effective date alone" is not enough. The sample's contract signed in 2025 is governed by the old law's V2, even when asked about in 2026, because of the transition rule (`test_fact_date_decides_and_transition_rules_are_surfaced`).

### 6. Why are relationships first-class?

An edge such as "903 REPLACES 901 from 2026-01-01" is itself a **fact**:

- It has a source (Điều 51 of 903) and a date, which can differ from the date written in the text.
- It has a trust level (candidate → validated).
- It has evidence, and it can be contradicted or reviewed.
- It can be wrong.

As a plain foreign key (`work.replaced_by`) it could carry none of that. As a row it can:

- be validated (V-R1 authority rank, V-R2 cycles, V-R4 scope, V-R5 domain/range);
- be reviewed without being overwritten by re-extraction;
- be queried in both directions;
- explain *why* a version ended.

The version's `valid_to` is the consequence, and the edge is the reason.

### 7. Why does provenance belong in the data model?

A legal answer is only as good as the ability to show **where each fact came from**. In this model:

- Documents keep `source_url`, `raw_hash`, `observed_at`, ingestion time, and a certainty for their effective date.
- Facts link to `evidence_spans`: document, provision, offsets, quote and hash.
- Edges keep `extracted_by`, `status` and the source document.

Kept in the model, provenance is **checkable**:

- V-E3 verifies that a quote really occurs in its provision with the right hash.
- V-E1 lists validated facts without evidence.
- V-REQ2 lists documents that cannot be re-checked.

Kept in logs or free text, it would be unverifiable and would be lost on the first refactor. It also carries data-licence obligations: every document records where it came from ([../research/LICENSE_AND_DATA_REVIEW.md](../research/LICENSE_AND_DATA_REVIEW.md)).

## Where each concept lives

| Concept | Code / test |
| --- | --- |
| Vocabulary (ontology) | `ontology/vocabulary.py`; `test_ontology_model.py::test_every_relationship_the_brief_lists_is_in_the_vocabulary` |
| Canonical IDs, identity key | `ingest/ids.py`; `test_local_numbers_need_the_issuer` |
| Write validation | `ontology/domain.py` (`NewRelationship`, `NewEvidence`, `NewVersion`) |
| Repositories, transactions | `ontology/repositories.py` (`unit_of_work`, `Sql*Repository`) |
| Lookups, as-of, CITED_BY | `ontology/services.py`; `test_version_as_of`, `test_relationship_lookup` |
| Immutability | migration 0005 triggers; `test_provision_text_cannot_change`, `test_released_history_cannot_be_deleted_but_drafts_can` |
| Constraints | migration 0005; `test_check_constraints`, `test_at_most_one_selected_resolution_per_mention` |
| Validation rules | `ontology/validation.py`; `test_dangling_edges_replace_cycles_and_scope` and neighbours |
| Migration behaviour | `test_migrations.py::test_ontology_migration_backfills_legacy_rows` |
| Sample dataset | `data/sample/ontology_sample.json`, `ontology/sample.py` |
