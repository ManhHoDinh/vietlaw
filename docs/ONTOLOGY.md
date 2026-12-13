# Ontology

What the system believes exists in Vietnamese law, how those things relate, and which of those beliefs are enforced. This page is the overview; the full table-level description is [architecture/09_ontology_and_data_model.md](architecture/09_ontology_and_data_model.md), the design reasoning is [research/ONTOLOGY_DESIGN.md](research/ONTOLOGY_DESIGN.md), and the storage view is [DATA_MODEL.md](DATA_MODEL.md).

## Why an ontology at all

A retrieval system that stores "chunks of legal text" cannot answer three questions that every legal answer depends on:

1. **Which law is this?** "Bộ luật Lao động" is two different codes (10/2012/QH13 and 45/2019/QH14). "Luật Bảo hiểm xã hội" is two laws. A document number is not always enough either: local numbers such as `01/2024/QĐ-UBND` repeat in every province.
2. **Which text of that law?** A law is amended. The text that applied on 15 March 2019 is not the text that applies today.
3. **How do I know?** A statement such as "the 2019 code replaced the 2012 code from 1 January 2021" has to point at the sentence that says so.

The ontology gives each of these a first-class entity, so they can be stored, constrained, queried and tested instead of being inferred by a language model at answer time.

## Entities

```mermaid
flowchart TB
  Source([LegalSource<br/>where a file came from])
  Authority([IssuingAuthority])
  Work([LegalWork<br/>the law across time])
  Doc([LegalDocument<br/>one publication])
  Ver([LegalVersion<br/>the text valid over an interval])
  Prov([LegalProvision<br/>Phần · Chương · Mục · Điều · Khoản · Điểm])
  Term([LegalTerm]) --- Concept([LegalConcept])
  Mention([CitationMention]) --> Res([ResolvedCitation])
  Ev([EvidenceSpan<br/>a quoted passage with offsets and a hash])
  Rule([ApplicabilityRule<br/>transition rule])
  Chunk([LegalChunk<br/>derived, for retrieval])

  Source --> Doc
  Authority --> Doc
  Work -->|publications| Doc
  Work -->|HAS_VERSION| Ver
  Doc -->|built from| Ver
  Ver -->|CONTAINS| Prov
  Prov -->|CONTAINS| Prov
  Prov -->|mentions| Mention
  Res -->|target| Prov
  Prov -->|DEFINES| Term
  Prov -->|states| Rule
  Prov -.derived.-> Chunk
  Ev -.GROUNDED_BY.-> Doc
```

| Entity | Meaning | Identity |
| --- | --- | --- |
| **LegalWork** | The instrument as an abstract thing that persists while its text changes | `work:45-2019-qh14`; identity key `vn:<number root>` (central) or `vn:<issuer>:<number root>` (local). The document type is deliberately not part of the key: the gazette labels the 2019 Labour Code "Nghị quyết" |
| **LegalDocument** | One concrete publication: an original, an amending law, a consolidated text | `doc:<source>:<number>`; unique by `(source, content hash)` |
| **LegalVersion** | The consolidated text of a work valid over `[valid_from, valid_to)` | `ver:<number>:<valid_from>` |
| **LegalProvision** | One structural node of one version, with its exact text | `<version id>#<path>`, e.g. `ver:45-2019-qh14:2021-01-01#dieu-113/khoan-1` |
| **CitationMention / ResolvedCitation** | A reference written in a provision ("khoản 2 Điều 98 của Bộ luật này") and what it points to, with status, reasons and confidence | offsets in the citing provision |
| **EvidenceSpan** | The passage that supports a stored fact, with character offsets and a hash of the quote | `span:<document>@<start>-<end>:<hash>` |
| **LegalTerm / LegalConcept** | A term a law defines, and the concept it denotes (from "Giải thích từ ngữ" articles) | label + defining provision |
| **ApplicabilityRule** | A transition rule: which facts an older version still governs | shown to the user, never applied automatically |
| **LegalChunk** | Text prepared for retrieval. Derived data, rebuilt from provisions | provision id + chunking version |

The **Work / Document / Version** split follows the FRBR idea used by legal identifiers such as ELI and Akoma Ntoso (work, expression, manifestation), simplified to what the queries need.

## Relationships

The vocabulary is one module (`ontology/vocabulary.py`). It states, for each relationship, the allowed source and target types and how it is stored; `GET /ontology/vocabulary` returns it, and validation rule V-R5 rejects any stored edge outside it.

| Relationship | From → to | Carries |
| --- | --- | --- |
| `AMENDS`, `SUPPLEMENTS` | Document → Work | effective date, source document, evidence, status |
| `REPLACES` | Document → Work | a replacing law is a **new work** (decision O-1); amendments make new versions of the same work |
| `REPEALS`, `PARTIALLY_REPEALS` | Document → Work | a partial repeal must carry its scope (V-R4) |
| `IMPLEMENTS` | Document → Work | a decree detailing a law |
| `REFERENCES` / `CITED_BY` | Provision → Provision | `CITED_BY` is derived, not stored |
| `DEFINES` | Provision → Term | |
| `HAS_VERSION`, `CONTAINS`, `ISSUED_BY` | structural | stored as foreign keys, not as edge rows |

Every edge has a **status**: `candidate` (extracted, unreviewed), `validated`, `structural`, `flagged`, `rejected`. Retrieval's graph expansion follows validated and structural edges only by default.

## What is enforced, and where

| Layer | Enforces | Example |
| --- | --- | --- |
| Database constraints | keys, uniqueness, closed vocabularies (`CHECK`), one selected resolution per citation mention | a relationship cannot be stored twice |
| Database triggers (migration 0005) | **history is immutable**: a provision's text, path and parent never change; a version's work, start date and evidence never change | an update that tries to edit old text gets `check_violation` with the hint "build a new version" |
| Write commands (`ontology/domain.py`) | input shape before the database sees it | a partial repeal without scope is refused |
| Validation rules (`ontology/validation.py`) | 23 named `V-*` rules with a severity (`block` / `warn`) and a fix hint: identity, required fields, referential integrity, hierarchy, relationship sanity, temporal consistency, evidence | V-T1: released versions of one work must not overlap |
| Release gate | the update pipeline runs every rule before and after staging; a **new** blocking violation stops publication | [UPDATE_PIPELINE.md](UPDATE_PIPELINE.md) |

Run them: `uv run vietlaw validate` (exit 1 on a blocking violation), `GET /ontology/validation`.

## Measured state of the ontology

Held-out and gold measurements from the M7 run (2026-11-29, 6 works, 6 versions, 5,035 provisions, 25 relationships). Details and intervals: [eval/M7_evaluation_and_ablation.md](eval/M7_evaluation_and_ablation.md) §3.

| Metric | Value | n |
| --- | ---: | ---: |
| Blocking violations / warnings | 0 / 22 | 30 rule checks |
| Provision hierarchy consistency | 100% | 4,118 |
| (Work, date) → correct version | 100% | 21 |
| Citation resolution accuracy | 95.2% | 27 |
| Entity resolution accuracy (held-out) | 92.3% | 26 |
| Relationship recall against gold | 72.7% | 11 |
| Relationship precision (judged edges) | 100% | 8 |
| Edges naming their source document | 100% | 25 |

Known defects, all found by these checks and not yet fixed:

- **Three relationships stated in the texts are not recorded** (an amendment of the Social Insurance Law in Labour Code Điều 219; two repeals in Decree 145/2020 Điều 114). Decree repeal lists are not extracted.
- **A document number does not pin the work when the title is shared** ("Luật Bảo hiểm xã hội số 58/2014/QH13" resolves to both the 2014 and the 2024 law): 2 of 26 held-out questions.
- **V-T2:** four clauses of Law 24/2026/QH16 take effect before their version starts, so they are invisible between 2027-01-01 and 2027-03-01.
- **V-E1:** seven validated edges still keep their evidence as JSON rather than as evidence spans.

## Decisions

| | Decision | Reason |
| --- | --- | --- |
| D-005 / D-018 | Relational tables plus an edge table in PostgreSQL; no graph database | No query is deeper than a short `REPLACES` chain; one transactional store keeps text, graph and audit consistent |
| O-1 | Replacement creates a new work; amendment creates a new version | Matches how lawyers cite ("Bộ luật Lao động 2019") and keeps version intervals per work non-overlapping |
| O-2 | Concepts come from legal definitions only | LLM-proposed concept clusters have no benchmark yet |
| O-3 | Light bitemporality: valid time on versions, `recorded_at` plus record supersession for what the system believed when | Full bitemporal tables were not needed by any query |
| O-4 | Transition rules are surfaced, never applied | Applying them is legal reasoning the system cannot verify |
| O-6 | `fact_date` is separate from `as_of` | "What applies today to something that happened in 2019" needs both |

## Not built

- **RDF / JSON-LD export aligned to ELI** (decision O-5). Planned as generated, write-only output; no code yet.
- **Topic taxonomy**: the tables exist and are empty.
- **Provision lineage as stored edges**: counterparts between versions are computed on demand by text alignment ([COMPARISON.md](COMPARISON.md)), not stored.
- **Automatic ontology induction.** The NVIDIA auto-ontology approach was reviewed ([research/NVIDIA_AUTO_ONTOLOGY.md](research/NVIDIA_AUTO_ONTOLOGY.md)) and not adopted: the schema here is hand-designed and small.
