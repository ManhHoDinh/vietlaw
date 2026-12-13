# Grounding, Citation Resolution and Validation (M3)

Code: `src/vietlaw/grounding/`.
- Migration: `20261128_0006_grounding_grounding_and_citation_resolution.py`.
- Tests: `tests/unit/test_citation_parser.py` (22) and `tests/integration/test_grounding.py` (24).
- Gold set: `eval/citations/gold.jsonl`.

| Module | Does |
| --- | --- |
| `citation_parser.py` | Text → `ParsedCitation`s: instrument (self, number, title, implicit), article/clause/point or division, offsets, the whole raw string, an in-quote flag. No database |
| `citation_resolver.py` | `ParsedCitation` + citing context → `ResolutionOutcome`: status, ranked candidates, reasons, confidence, evidence. `resolve_version` / `store_outcomes` persist them |
| `pipeline.py` | Discover → Parse → Normalize → Ground → Resolve → Validate → Store, one function per stage, with a `StageReport` for each |
| `layers.py` | Layered validation of a grounded document before it is stored |
| `semantic.py` | Optional LLM verdicts on uncertain candidates. Advisory only |
| `review.py` | Review queue, approve / reject / correct / group approve, audit trail |
| `metrics.py` | Coverage over stored mentions; correctness on the gold set |

## 1. Pipeline

```mermaid
flowchart LR
  D[Discover<br/>source observation:<br/>URL, fetched_at, raw hash] --> P[Parse<br/>text, structure,<br/>article gaps]
  P --> N[Normalize<br/>number, type, dates<br/>+ certainty, conflicts]
  N --> G[Ground<br/>work / document / version /<br/>authority / edge decisions]
  G --> R[Resolve<br/>every citation, against<br/>corpus + this document]
  R --> V[Validate<br/>structural → referential →<br/>temporal → citation]
  V --> S[Store<br/>IngestionService, then<br/>store resolutions]
  G -. identity uncertain .-> H[(stored for review,<br/>no work)]
```

- **Stages.** Each stage is a method that takes a `PipelineState` and fills its `StageReport`: status, duration, counts and issues with codes. It is logged as `grounding_stage` and traced as an OpenTelemetry span `grounding.<stage>`.
- **Dry run.** `dry_run=True` runs everything except Store. Through `vietlaw ground` and `POST /admin/ground` it writes nothing, not even the source observation.
- **Decisions.** Ground records one `EntityDecision` per entity: `matched`, `new`, `uncertain`, `duplicate` or `conflict`, each with its reason.
- **Uncertain identity is never merged.** This happens with a local number without an issuer, or a document without a number. The document is stored through `IngestionService.ingest(hold_identity=…)` with no work and `needs_review`.
- **A document is not yet stored during Resolve.** Its citations to itself still resolve, against a `PendingVersion`: transient version and provision objects built from the parse tree.
- **Store** reuses the tested `IngestionService`, then resolves and stores citations for the new version and for any consolidated versions.

`vietlaw ground <file>` prints the stage table. `--store` writes, `--json` gives the full report.

## 2. Citations

### What the corpus contains

Surveyed over 5,035 stored provisions (2026-11-28). Counts are of surface forms; a parent provision's text repeats its children's.

| Form | Count |
| --- | ---: |
| "Điều 23 của Bộ luật này" | 1,171 |
| "khoản 2 Điều này" | 664 |
| "… của Bộ luật Lao động" (title, no number) | 394 |
| "điểm b và điểm c khoản 1 Điều này" | 191 |
| "điểm a khoản này" | 96 |
| "Điều 44 và Điều 45 của Bộ luật này" | 95 |
| "các khoản 1, 2, 3 … Điều 36" | 66 |
| "các điều 37, 38 và 39" | 37 |
| title and number | 16 |
| "Mục 1 Chương XI" | 8 |
| number and issue date | 6 |

Findings from the real text that shaped the parser:

1. **A list's modifiers bind to its first item.** "điểm a, b … khoản 1 và khoản 2 Điều 2" means points of clause 1, and clause 2 as a whole. The first version multiplied them out into clauses that do not exist (87 → 16 partial results after the fix).
2. **A chain shares the qualifier at its end.** "điểm a khoản 1 Điều 36, các điều 42, 44 … và khoản 1 Điều 128 của Bộ luật này".
3. **"Luật này" inside quoted amending text** is the amended law, not the citing one.
4. **Bare references in a decree's scope article belong to the law it details.** Decree 145/2020 Điều 1: "… quy định chi tiết một số điều của Bộ luật Lao động về: … 6. … theo khoản 5 Điều 107".
5. **Amendments insert numbers like "khoản 2a".**
6. **A parent's text contains its children's.** Citations are read from each provision's own text only (`own_text`), or each one would be counted 2–4 times.

### Parsing is not resolving

The parser turns "điểm b khoản 2 Điều 2 của Luật số 3/2015/QH13" into a structure. It does not know whether that law, that version or that point exists. The resolver answers that, as of a date.

**Canonical target key:** `<instrument>|<path>`. Examples:
- `self|dieu-23/khoan-1/diem-đ`
- `num:105/2020/NĐ-CP|dieu-10`
- `title:bo luat lao dong|dieu-169/khoan-2`

There is one mention row per target. The raw surface string is always kept in `raw_text`, with its offsets.

### Resolution workflow and statuses

1. Extract. 2. Normalize. 3. Instrument. 4. Version in force on the date. 5. Provision path. 6. Temporal check. 7. Evidence. 8. Outcome.

| Status | Meaning | Selected? |
| --- | --- | --- |
| `resolved` | Instrument, version and the exact provision found; one candidate | yes |
| `partially_resolved` | The instrument (and maybe version) was found but the exact provision was not. Examples: khoản 9 of an article with 3 clauses; a provision that exists only in another version; a law not in force on the date | **no**: candidates (nearest ancestor, other versions) are kept for review |
| `ambiguous` | Several instruments fit: two works share a title and neither or both are in force, a bare reference fits both the citing document and the law its context names, or quoted text with no named law | no |
| `unresolved` | The instrument is not in the corpus (e.g. Bộ luật Tố tụng hình sự) | no |
| `invalid` | The cited provision exists in no version of the instrument, or a relative reference cannot be placed | no |

**A citation is never silently mapped to another provision.** A partial resolution offers the nearest existing provision as a candidate, with the reason ("khoản 9 not found …; nearest existing provision is dieu-2"), but does not select it. Rule V-C2 checks this over stored data.

### Confidence

Confidence describes how the answer was reached:

| Method | Base |
| --- | ---: |
| "khoản 2 Điều này" (relative) | 1.00 |
| "Điều 23 của Bộ luật này" (self) | 0.98 |
| By number | 0.97 |
| Title, one stored work | 0.90 |
| Bare reference, read as the citing document | 0.85 |
| Title shared by several works, decided by date | 0.75 |
| From context (quoted text, decree scope) | 0.60 |

Multipliers: version not in force ×0.6, provision takes effect later ×0.7, only an ancestor found ×0.6, only in another version ×0.5.

**Auto-certification** (`validated`) requires all of:
- outcome `resolved`;
- a deterministic method (relative, self, number);
- confidence ≥ 0.9.

Everything else is a `candidate` and goes to review. V-C5 blocks any low-confidence mapping that is validated without a reviewer.

## 3. Validation layers

The same five layers apply before Store (`layers.py`, on the pipeline state) and over stored data (`ontology/validation.py`, the `layer` of each rule). Cheapest and most certain come first. An LLM never replaces a structural check.

| Layer | Before store (issue codes) | Stored-data rules |
| --- | --- | --- |
| structural | REQUIRED_FIELD_MISSING, HIERARCHY, EMPTY_PROVISION, ARTICLE_GAP (parse stage) | V-REQ1/2, V-P1, V-S1 (article gaps), V-DUP1 |
| referential | IDENTITY_UNCERTAIN (block), TARGET_NOT_INGESTED, CITED_INSTRUMENT_UNKNOWN | V-I1/2, V-REF1/2, V-ORPH1, V-R1/2/4/5 |
| temporal | EFFECTIVE_BEFORE_PROMULGATION, RELATIONSHIP_DATE_IMPLAUSIBLE, CONTRADICTORY_DATE_METADATA | V-T1–T5, V-T6 (edge dates), V-T7 (page vs text), V-C4 (citation version fits its date) |
| citation | CITATION_REMAPPED (block), CITATIONS_INVALID, CITATIONS_AMBIGUOUS | V-C1, V-C2 (no remapping), V-C3 (evidence matches source), V-C5 (no auto-certified low confidence), V-D1 |
| provenance | MISSING_SOURCE_ID (discover) | V-E1–E3 |
| semantic | — | `vietlaw citations assist`: advisory LLM verdicts appended to reasons; never changes status or selection |

`vietlaw validate` runs them in layer order; `run_validation(session, layer="citation")` runs one layer.

## 4. Provenance of a resolution

| Brief item | Where |
| --- | --- |
| Raw source, source URL / identifier, retrieval time, hash | `source_observations` (url, fetched_at, raw_hash), `legal_documents` (source_url, raw_uri, raw_hash, observed_at) |
| Parser version | `citation_mentions.parser_version` |
| Resolver version, method, confidence | `citation_resolutions.resolver_version / method / confidence` |
| Evidence text | `citation_resolutions.evidence_text` (target); mention offsets into the citing provision (checked by V-C3) |
| Reasons | `citation_resolutions.reasons`, `citation_mentions.normalized.reasons` |
| Review status | `citation_resolutions.status`, `reviewed_by / reviewed_at / review_note`, `audit_log` |
| Raw citation string | `citation_mentions.raw_text`, never discarded |

## 5. Review workflow

The queue is every mention without a certified or reviewed resolution. It is grouped by instrument, so one decision covers many mentions, and the lowest confidence comes first.

- `approve`: selects the candidate and validates it.
- `reject`: kept so that re-resolution does not bring it back unnoticed.
- `correct`: a manual target. A note is required; the target must exist and its path must match. The mention text is stored as evidence.
- `approve-group`: for one instrument key, approves the exact candidate inside one work, mention by mention.

Every decision is written to `audit_log`. Re-running the resolver skips mentions that have a reviewed resolution.

Interfaces:
- CLI: `vietlaw review list | approve | reject | correct | approve-group`.
- API: `GET /review/citations`, `POST /admin/review/approve | reject | corrections`. These need the admin token; resolution ids go in the body because they contain `#`.

## 6. Measurements (dev database, 2026-11-28)

**Coverage**: 1,953 stored mentions over six documents.

| Outcome | n | share |
| --- | ---: | ---: |
| resolved | 1,831 | 93.8% |
| unresolved (instrument not in corpus) | 59 | 3.0% |
| ambiguous | 42 | 2.2% |
| partially_resolved | 16 | 0.8% |
| invalid | 5 | 0.3% |

Of the resolved, 1,458 were auto-certified. The other 373 are candidates for review:
- 236 by title ("Bộ luật Lao động" fits the 2012 and 2019 codes; the date decided);
- 104 bare references;
- 32 from context;
- 1 relative reference to a provision that takes effect later.

**Correctness** (`vietlaw citations metrics`): 27 hand-labelled real citations.

| Metric | Value |
| --- | ---: |
| parsed | 27/27 |
| outcome accuracy | 26/27 (96.3%) |
| target accuracy | 20/21 (95.2%) |
| precision of `resolved` | 100% |
| accuracy, confidence ≥ 0.9 | 14/14 |

The one miss: Luật BHXH 2024 Điều 139 inserts text into another law that cites "khoản 1 Điều 2" of the Social Insurance Law. The qualifier comes after a later reference, so the resolver says `ambiguous` where a person resolves it.

**Caveats:**
- The gold set is small and was labelled by the developer.
- Several items come from the same survey that shaped the parser, so these numbers overstate accuracy on unseen documents.
- A larger set labelled by someone else, on documents outside the survey, is the next step (benchmark work, roadmap v2-M1).
- Correctness was measured only on what was labelled; coverage numbers say nothing about correctness.

**Validation of the real data after M3:** 0 blocking. New findings: V-T7 confirms the gazette-page date conflict for 41/2024/QH15. The V-T2 gap from M2 (clauses effective before their version) remains open.

## 7. Not in M3

- **`citations` (v1 table)** is still written by ingestion, and the agent and update gates still use the v1 resolver (`legal/citations.py`). Moving them to `citation_mentions` / `citation_resolutions` belongs with retrieval (M4) and the agent (M5).
- **Anaphora across sentences** ("Nghị định nêu trên") and citations to annexes are not parsed.
- **Evidence backfill** for v1 edges (V-E1) is still open.
