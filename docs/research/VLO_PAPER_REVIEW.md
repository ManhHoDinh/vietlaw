# Review: "Vietnamese Legal Ontology" (arXiv 2611.11426)

| | |
| --- | --- |
| Paper | *Vietnamese Legal Ontology: Every legal answer, traced to the article that grounds it*. Khac-Hoai Nam Bui, Quan Tran Minh |
| Submitted | 2026-11-08 (v1 only), cs.CL / cs.AI, 17 pages |
| Licence | CC BY 4.0 (paper text). No code licence or repository URL in the paper (Appendix A mentions only "the source bundle") |
| Read | 2026-11-28. Full PDF text (no HTML version exists, `arxiv.org/html/2611.11426` returns 404). Vietnamese diacritics were garbled in extraction, so Vietnamese terms are left out here. Tables 3–4 were re-paired using Fig. 3; node and edge counts add up to the stated totals |

Section numbers below (§n, Table n, Fig. n) are the paper's. Lines marked **our view** are inference, not claims from the paper.

## 1. Problem and motivation

The corpus is 573,851 legal documents plus 109,543 Q&A answers from thuvienphapluat.vn. Their citations are free text, and that causes several problems (§1, abstract):

- "Clause 3, Article 101 of this Code" names neither the code nor the version.
- Many answers were written under laws that have since been replaced.
- Document numbers are not unique: `01/2024/QĐ-UBND` is used by 72 authorities.
- The same term is defined in many laws.

A RAG system over this text "inherits whatever that text cites" (§9). The paper's goal is to trace every answer to the article, in the right version, that grounds it.

## 2. Architecture

- The pipeline is deterministic and rule-based, in a `vnkg/` package (App. A): `discover.py`, `ground.py`, `core.py` (validation and a DuckDB store), `findings.py`, `expose.py`, `learn.py`, `cli.py`, `run.py`.
- **There is no LLM, no embedding model, no vector store and no graph database.** Storage is DuckDB. Fuzzy name matching uses rapidfuzz WRatio ≥ 92 (Table 6).
- A full rebuild takes about 4.3 minutes on one GB300 node.
- The graph is exposed through MCP tools (e.g. `search_terms`), a CLI (`vnkg trace a:<id>`) and REST (`GET /api/terms?query=`) (Table 2, §8).

## 3. Ontology and graph model

The graph has 11.5M nodes and 16.0M edges, in 14 classes and 12 relations (§3, Fig. 3, Tables 3–4).

| Class | Aligned to | Nodes |
| --- | --- | ---: |
| LegalWork | `eli:LegalResource` / FRBR Work | 550,654 |
| LegalDocument (VN, EN or consolidated record) | `eli:LegalExpression` | 573,851 |
| Chapter / Section | `akn:chapter` / `akn:section` | 253,621 / 40,372 |
| Article | `eli:LegalResourceSubdivision`, `akn:article` | 2,213,352 |
| Clause | `akn:paragraph` | 4,583,894 |
| Point | `akn:point` | 3,073,777 |
| LegalTerm | `skos:Concept` | 16,701 |
| LegalArea | `skos:Concept` / ConceptScheme | 79 |
| Agency | `org:Organization` | 824 |
| Question / Answer | `schema:Question` / `schema:Answer` | 109,543 each |
| AssistanceArticle, AssistanceIntent | `schema:Article`, `skos:Concept` | 681, 9 |

| Relation | Aligned to | Edges |
| --- | --- | ---: |
| contains | `eli:has_part` | 10,165,016 |
| cites | `eli:cites` | 3,727,394 |
| applies_to | `eli:is_about` | 707,129 |
| realizes | `eli:realizes` | 573,851 |
| mentions | `schema:mentions` | 286,643 |
| issued_by | `eli:passed_by` | 280,635 |
| answers | `schema:acceptedAnswer` | 109,543 |
| defines (scored) | `skos:definition` (reified) | 47,691 |
| amends (amend / repeal / replace / `*_part`) | `eli:amends`, `eli:repeals` | 41,636 |
| related_to | `skos:related` | 17,715 |
| expresses, maps_to | local, SKOS matches | 746, 35 |

Standards used: ELI, Akoma Ntoso, FRBR, SKOS, schema.org, PROV-O. LKIF is not used.

Identity resolution folds 573,851 records into 550,654 works (20,096 works merge two or more records). Local documents need issuer-qualified numbers: 5,575 of 11,690 local numbers are shared between authorities (§3, §6).

**Our view:**

- The paper's LegalDocument is a *record of an expression*. Our `legal_documents` are similar, but we also have **LegalVersion**, which the paper does not: a consolidated content state over an interval.
- The paper's Article / Clause / Point belong to a document. Ours belong to a version.

## 4. Discover → Ground → Validate → Expose → Learn

The paper says it follows "the five stages of NVIDIA Auto Ontology" (abstract, §1, Fig. 2). It notes that the authors did not deploy NVIDIA's service and wrote their own implementation (§10).

| Stage | What the paper does |
| --- | --- |
| Discover | Profiles 98 columns across the 4 datasets: 11 candidate keys, 7 join paths, "no clean join" (§2) |
| Ground | Designs the ontology, then resolves each citation string to a law, a version and a provision (§3–4) |
| Validate | A word-match check of each citation, plus whole-graph integrity checks: 0 duplicate keys, 0 dangling edges, 0 domain/range violations, 0 items without provenance (§4) |
| Expose | MCP, CLI and REST (§8) |
| Learn | Failures become **review queues**, not silent fixes: 453 alias proposals (worth +1,651 citations if certified), 2,520 version fixes, 28,540 answers to review (§8) |

## 5. Citation and provenance

- Every node and edge carries its source dataset, source record, method and status, "in the spirit of PROV-O" (§3).
- Edge statuses: 15.6M `validated`, 302k `candidate`, 33.7k `structural`, 9.8k `flagged`.

Resolution is an ordered cascade over 67,868 cited provisions (§4, Fig. 4, Table 6):

1. **Which law.**
   - 19,219 citations name the law: exact match 14,528, prefix 1,864, fuzzy 169.
   - Of 48,649 that do not, 92% are recovered from context: anaphora 24,651, adjacent number 14,184, name in the sentence 2,693, sole reference 2,828.
2. **Which version.** Explicit number 27,032; explicit year 199; version in force on the publication date 25,551; only version 6,185.
3. **Which provision.** 51,694 found; 5,683 name an article that does not exist; 4,110 point into documents without parsed structure.
4. **Word check.** If the cited provision's text is contained in the answer (5-gram containment ≥ 0.5), the citation is `validated` (19,012, 28%). The rest stay `structural`, "never silently promoted".

## 6. Temporal and version handling

- "Time is a relation." A version family is keyed by (type, name) and ordered by effective date: 336 families, 102 with more than one version (§3).
- Repeals are extracted from sentences saying a law expires, is repealed or is replaced. A repeal is **rejected** if the repealing document ranks lower, names a different law, or contradicts metadata: 30,618 kept, 1,061 rejected. Partial repeals (article, clause, form, appendix) are kept apart from full repeals (§3, Table 6).
- The point in time is the Q&A's publication date: the version in force on that date is chosen.
- **Text override:** if another version matches the quoted words at ≥ 0.5 and leads by ≥ 0.25, the words win. This re-versioned 2,520 citations (§7.3, Table 8).
- Not covered:
  - No consolidated text is built from amendments; "consolidated" exists only as a record type.
  - No provision-level effective dates.
  - Dates come from dataset metadata, not the official gazette (§10).

## 7. Data and evaluation

- **Data.** Four Hugging Face datasets `tmquan/thuvienphapluat-vn-*`: documents, Q&A, terms (17,091), assistance articles. All are scraped from thuvienphapluat.vn. The paper calls them "open" but **makes no data-licence statement**.
- **Evaluation.** There is no retrieval or QA benchmark, no baseline and no manual gold-standard audit. The numbers are corpus measurements:
  - 91% of cited provisions resolve to a dated version.
  - **36% of answers (28,540 of 78,361) cite a law no longer in force**: 59% of the 2016 answers, 16% of the 2026 ones (§7.1).
  - Labour Code 2012 vs 2019: 87% of article numbers present in both have 3-gram Jaccard < 0.25. **The same article number usually means different text** (§7.2).
  - 63% of defined terms are defined in two or more documents (§6).
- **Limitations stated (§10).**
  - One snapshot.
  - "In force" is not checked against the gazette.
  - Parse gaps: the 2012 Labour Code parses to 186 of 242 articles.
  - Lexical verification confirms quotation, not interpretation.
  - Criminal Code dates are unreliable.

## 8. What we can reuse (conceptually)

| Idea | Why it matters to VietLaw | Where it would go |
| --- | --- | --- |
| Per-node / per-edge `method` + `status` tiers (validated / candidate / structural / flagged), "never silently promoted" | We have `confidence`, `needs_review` and `extracted_by`, but no explicit status. A status makes the Validate and Learn stages queryable | `legal_relationships.status`, citation resolutions, term definitions ([ONTOLOGY_DESIGN.md](ONTOLOGY_DESIGN.md) §6) |
| Ordered resolution cascade (law → version → provision), recording which rule fired | `legal/citations.py` resolves, but does not record *how*. Recording it lets us evaluate each rule and calibrate confidence | `citation_resolutions.method` |
| Anaphora and context recovery for unnamed laws ("Bộ luật này", "Nghị định số … nêu trên") | 92% recovery in the paper; our resolver handles explicit numbers best | Citation resolver, M3 of the revised roadmap |
| Issuer-qualified work identity for local documents | Number collisions are common (72 authorities share one number). Our work ID is type + number root | Work-identity rule, before any local documents are ingested |
| Repeal sanity checks: rank, named target, metadata | Cheap Validate rules that catch extraction errors | Validation rules V-R1..V-R3 |
| Text-override rule for choosing a version from quoted words | Useful for resolving *citations inside answers and Q&A*. For our own answers, the version comes from the as-of resolver | Optional, for Q&A ingestion only |
| Terms as `skos:Concept`, with scored `defines` edges | Matches the requested LegalTerm / LegalConcept split | LegalTerm, LegalConcept |
| Alignment to ELI / Akoma Ntoso / SKOS / PROV-O | Gives our RDF export a standard vocabulary | Expose stage |
| Learn = review queues with measured payoff ("+1,651 citations if certified") | A good model for prioritising human review | Learn stage |

## 9. What not to copy

- **The data.** Documents scraped from thuvienphapluat.vn come from a commercial site with its own terms of use. Its editorial work (status labels, unofficial consolidations, Q&A answers, term lists) is not the official text. See [LICENSE_AND_DATA_REVIEW.md](LICENSE_AND_DATA_REVIEW.md).
- **Metadata dates as truth.** The paper says its dates are unreliable in places. We take dates from the gazette text and keep the evidence.
- **Choosing the version by publication date.** That fits a Q&A record. A legal question needs the date of the *legal fact* (and transition clauses), which can differ from both the publication date and the question date.
- **Lexical containment as proof of support.** The paper says itself that it proves quotation, not interpretation. Our verifier already checks verbatim quotes, and we label that as "quoted", not "correct".
- **Code.** No code licence is published; nothing was copied.

## 10. Where VietLaw already goes further

- Consolidated versions built from amending laws.
- Provision-level effective dates.
- As-of resolution checked against the gazette text.
- Embeddings and hybrid retrieval.
- A bounded agent with verified citations.
- A versioned index with approval.

The paper is stronger on scale, identity resolution, citation-cascade coverage, terms, and standards alignment.
