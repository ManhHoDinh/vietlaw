# Review: VLOnto

| | |
| --- | --- |
| Repository | https://github.com/tmquan/VLOnto. Read 2026-11-28 via `gh api` and raw files at HEAD. No downloaded code was run |
| Licences | Code **Apache-2.0** (`LICENSE`). Ontology, docs and derived data **CC BY 4.0** (`LICENSE-CC-BY-4.0.txt`; `dcterms:license` in the ontology header). Records derived from the Q&A, terms and news datasets "remain subject to the terms of thuvienphapluat.vn" (README). Fonts OFL-1.1 |
| Maturity | Created 2026-11-12, last push 2026-11-22, 139 commits, single author, 2 stars. Much of it appears agent-built: the licence policy refers to "the build agent". Tests: `vlonto/tests/test_release_v1.py` (pytest, SHACL positive and negative fixtures). CI deploys the site but does not run the KG build |
| Relation to the paper | Same second author as arXiv 2611.11426. The v1 release is **much smaller** than the paper's graph, and the README warns that its numbers "can differ from the paper's" |

"Verified" means the reviewer read the file. Lines marked **our view** are inference.

## 1. Problem and motivation (verified)

VLOnto links Vietnamese legal documents, articles, change events, legal bases, citations, Q&A, terms and news, so that an answer can be traced to the article that grounds it. The docstring of `pipeline/validity.py` states the aim: the agent "must not present a repealed provision as current law and must say which law replaced it and since when".

## 2. Architecture (verified)

| Part | What it is |
| --- | --- |
| Corpus pipeline | `pipeline/`: `download.py` → `clean.py` → `chunk.py` → `fix_docnums.py` → `validity.py` → `eval_retrieval.py gold` |
| KG build | `python -m vlonto.cli all`. Steps: `build, nfc, export, core, validate, site, layout, check-ontology, nfc-check, link-check, data-dictionary, report, hf-dataset` |
| Libraries | Python, polars, DuckDB, rdflib, pyoxigraph. Static site: three.js, ECharts, Oxigraph-WASM. Playbook in Typst |
| Storage | **Parquet tables as primary**, plus N-Triples and a core Turtle subset. No graph database server, no vector store. Oxigraph runs in-process or in the browser; a public SPARQL endpoint is on the roadmap |
| Extraction | **Rule-based**: regex rules "v7" in `validity.py`; resolver methods such as `docnum-key`, `law-name-year`, `preamble-citation` |
| Models | Only for evaluation (`eval_retrieval.py`: Nemotron embed + rerank) and for machine-assisted English glosses |
| Agent tools | `playbook/examples/vlonto_tools.py`: `check_validity`, `expand_citations`, `related_provisions` over DuckDB. The MCP wiring is "a design … not run against the live agent" (playbook §8.3) |

## 3. Ontology and graph model (verified, `ontology/vlonto.ttl`, `vlonto-shapes.ttl`, `vlonto-context.jsonld`)

OWL 2 in Turtle with SHACL shapes: 47 classes, 46 object properties, 35 datatype properties, 13 concept schemes.

**Classes**

| Group | Classes |
| --- | --- |
| Documents | `LegalDocument` > `NormativeLegalDocument` > `Constitution`, `Code`, `Law`, `Ordinance`, `Resolution`, `JointResolution`, `Decree`, `Decision`, `Circular`, `JointCircular` |
| Provisions | `Provision` > `Part`, `Chapter`, `Section`, `Article`, `Clause`, `Point`, `Appendix` |
| Change and validity | `LegalChange` (a reified `prov:Activity`), `ChangeKind`, `ValidityStatus` |
| Judiciary (not populated in v1) | `JudicialDocument`, `CourtDecision`, `Precedent`, court levels |
| Q&A and terms | `LegalQuestion`, `LegalAnswer`, `LegalTerm`, `LegalNewsArticle` |
| Classification | `LegalArea`, `DocumentType`, `LegalForceRank` |
| Provenance | `SourceDataset`, `ExtractionMethod`, `EdgeSet`, `BuildActivity` |

**Object properties**

| Group | Properties |
| --- | --- |
| Structure | `isPartOf` / `hasPart`, `inDocument` |
| Change events | `actingDocument`, `affectedDocument`, `changeKind` |
| Change shortcuts (each with an inverse) | `replaces`, `amends`, `repeals`, `partiallyRepeals`, `partiallyTerminates` |
| References | `refersTo`, `cites`, `citesParentLaw`, `legalBasis` / `isLegalBasisOf` |
| Provenance | `sourceDataset`, `extractionMethod` |

**Datatype properties (selection)**

| Group | Properties |
| --- | --- |
| Identity | `documentNumber`, `documentNumberKey` |
| Validity | `effectiveDate`, `expiryDate`, `isInForce`, `sourceStatus`, **`statusTextConflict`**, `validityEvidenceSource` |
| Change events | `changeEffectiveDate`, `mentionedDate`, `evidenceText`, `ruleVersion` |
| Provenance | `sourceUrl`, `datasetRevision`, `licenceLabel`, `validityAsOf` |

**Alignment** (playbook §4.4): 62 sub-class and sub-property axioms to ELI (20), SKOS (13), DCTERMS (12), schema.org (10), PROV-O (6) and ORG (1). Examples:

- `LegalDocument ⊑ eli:LegalResource, schema:Legislation`
- `Provision ⊑ eli:LegalResourceSubdivision`
- `effectiveDate ⊑ eli:first_date_entry_in_force`
- `expiryDate ⊑ eli:date_no_longer_in_force`
- `amends ⊑ eli:amends`
- `legalBasis ⊑ eli:based_on`

There is no FRBR, Akoma Ntoso or LKIF alignment.

**There is no work / expression / version split.** There is one `LegalDocument` per source record, and no version class.

IRIs are path-style: `vlid:document/<doc_id>/dieu-<n>/khoan-<k>/diem-<p>`, and `vlid:change/<acting>-<kind>-<affected>`.

## 4. Discover / Ground / Validate / Expose / Learn

**The stage names do not appear in the repository** (README, playbook, `pipeline/`, the `vlonto/` package). They appear in the companion paper, which says it follows NVIDIA Auto-Ontology.

Our mapping of the repo's steps onto the stages (our view, not the repo's):

| Stage | Repo steps |
| --- | --- |
| Discover | download / clean / chunk |
| Ground | resolvers and `validity.py` |
| Validate | `validate`, `check-ontology`, SHACL |
| Expose | RDF export, site, tools |
| Learn | no counterpart in the repo |

## 5. Citation and provenance (verified)

- **Every edge table** has a `method` column and keeps the raw reference string as written (playbook §5.4). Every node carries `sourceDataset` and `sourceUrl`.
- **Change events are reified.** A `LegalChange` records:
  - the acting document and the affected document;
  - the kind;
  - `changeEffectiveDate` and `mentionedDate`;
  - `evidenceText` (the operative sentence, at most 300 characters);
  - `ruleVersion` ("v7").
- **Build provenance.** `EdgeSet` nodes link through `prov:wasGeneratedBy` to a `BuildActivity` (`export_rdf.py`). Datasets are pinned by revision, with file SHA-256s in `pipeline/download_manifest.json`.
- **Not present:** character offsets, span hashes, per-provision content hashes. Clause and Point nodes are created only when an edge refers to them.

## 6. Temporal handling (verified)

- **Document level only.**
  - `effectiveDate` comes from metadata first, then the commencement article.
  - `expiryDate` comes from the source status, or from the replacing act's effective date.
- **Five change kinds:** replaced, amended, repealed, partially_repealed, partially_expired.
- **Eight validity values:** `in_force`, `in_force_amended`, `presumed_in_force_amended`, `superseded`, `expired`, `not_yet_effective`, `not_applicable`, `unknown`.
- **Validity is computed for one date only** (`AS_OF=2026-11-08`, recorded as `validityAsOf`). With `STATUS_FIRST=1` the curated source status wins over text-derived supersession, and a disagreement sets `statusTextConflict` (`validity.py`).
- **Not present:** consolidated versions, provision-level validity, arbitrary point-in-time queries. Playbook §12.1 lists a known flaw: a law cited by name without a date resolves to the "only or latest version".

## 7. Data (verified)

- **Sources.** Four Hugging Face datasets, `tmquan/thuvienphapluat-vn-{vbpl,hdpl,tnpl,htpl}`, at pinned revisions. vbpl.vn and the official gazette are **not** used. Court datasets are planned.
- **v1 scale** (`site/downloads/data/stats.json`):

  | Item | Count |
  | --- | ---: |
  | Documents | 40,816 |
  | Articles | 436,309 |
  | Change events | 15,035 |
  | Citation links | 268,563 |
  | Q&A pairs | 109,543 |
  | Terms | 16,701 |
  | RDF triples | 6.96M |

- **Terms** (`docs/licence_policy.md`, `NOTICE.md`).
  - The documents dataset card grants **CC BY 4.0 for metadata only**: "Original document bodies are © thuvienphapluat.vn."
  - The other three datasets are licensed `other`: content "© thuvienphapluat.vn, redistributed for research. No open grant."
  - VLOnto therefore **does not redistribute** article bodies, Q&A text or definitions. The full graph must be rebuilt from the sources.

## 8. Evaluation (verified)

| Check | Result |
| --- | --- |
| Build checks | 20/20 pass |
| SHACL (18 node shapes) | 0 violations on a 3,066-node sample |
| OWL-RL closure | consistent |
| Foreign-key checks | 32, 0 orphans |
| Edge spot checks | 127/130 correct (10 per edge type) |
| Validity relations | 29/30 correct (Wilson 95% CI 0.833–0.994); recall not measured |
| Validity coverage | `unknown` for 70.2% of documents |
| Citation resolution | 83.1% external citations, 68.7% external mentions, 97.0% parent law |
| Retrieval | metrics defined in `eval_retrieval.py`, no numbers reported |

The judgements "were made by the build agent … not by a lawyer" (playbook §6.5).

## 9. What we can reuse (conceptually)

| Idea | Use in VietLaw |
| --- | --- |
| **Reified change event** (acting, affected, kind, effective date, mentioned date, evidence sentence, rule version) | Our `legal_relationships` row already plays this role. Add `mentioned_date` (the date written in the text, which may differ from the effective date) and `rule_version` (in `extracted_by`, e.g. `parser:amend-v3`) |
| Explicit `unknown` validity and a **status-vs-text conflict flag** | When vbpl.vn arrives (v2-M4), its status label and our text-derived status will disagree sometimes. Record both and flag the conflict; never let one silently override the other |
| `method` + raw reference string on every edge | `citation_mentions.raw_text`, `citation_resolutions.method` |
| ELI property names for dates and relations | RDF export mapping ([ONTOLOGY_DESIGN.md](ONTOLOGY_DESIGN.md) §8) |
| SHACL shapes as executable validation, with positive and negative fixtures | Our Validate rules are SQL / Python checks. SHACL runs only on the exported RDF, as an extra check on the export |
| Dataset pinning by revision + SHA-256 manifest | Already ours for raw files (`raw_hash`); extend to any third-party dataset used in evaluation |
| `partiallyRepeals` and `partiallyTerminates` as distinct properties | Supports adding PARTIALLY_REPEALS (and a scope field) |
| Licence policy file that says what is and is not redistributed | A `DATA_POLICY` section in our licence review |

## 10. What not to copy

- **The data source.** Article bodies from thuvienphapluat.vn are © that site with no open grant. VietLaw uses official sources (the official gazette, and later vbpl.vn). See [LICENSE_AND_DATA_REVIEW.md](LICENSE_AND_DATA_REVIEW.md).
- **Single as-of validity.** A validity status computed for one date cannot answer "what applied on 2018-03-01". Our versions with intervals are the right model.
- **Document-level change edges only.** Amendments act on provisions. We already target provisions.
- **Latest-version fallback for undated citations.** This is the exact failure the brief warns about. An undated citation inside a law resolves against the citing document's own effective date, not "latest" ([ONTOLOGY_DESIGN.md](ONTOLOGY_DESIGN.md) §4.3).
- **Agent-judged accuracy presented as validation.** Our gold sets must be written and checked by a person, and the docs must say who checked them.
- **Code.** Apache-2.0 would allow it, but nothing is needed: our extraction and storage differ. No code was copied.
