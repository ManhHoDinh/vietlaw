# Storage Comparison

Question: where should the legal ontology live? The answer should come from the queries the system actually runs, not from what a graph *looks like*.

## 1. The query patterns

Measured by reading the code paths that run today (`legal/versions.py`, `retrieval/search.py`, `update/impact.py`, `agent/tools.py`), plus the queries v2 adds.

| # | Query | Shape | Depth | Frequency |
| --- | --- | --- | --- | --- |
| Q1 | Which version of work W applies on date d? | Interval predicate on `legal_versions` + edge check for closing repeals | 1 hop | Every answer, every retrieval filter |
| Q2 | Provisions of version V (or path P in V) | FK lookup | 0–1 | Every tool call |
| Q3 | Hybrid search restricted to provisions valid on d (± work / type filters) | Vector + full-text + payload filter | — | Every search |
| Q4 | Amendment history of W | Edges into W and its provisions, ordered by date | 1 | Agent tool |
| Q5 | Replacement chain of W | Transitive REPLACES | ≤ ~5 in practice | New tool |
| Q6 | Graph expansion of a hit: definitions, cited provisions, implementing decrees | 1–2 hops over REFERENCES / DEFINES / IMPLEMENTS | 1–2 | Per retrieval, bounded |
| Q7 | Impact of a change: who cites the changed provisions, which chunks, which eval queries and saved answers | Reverse edges | 1–2 | Per update job |
| Q8 | Provision lineage across versions | Lineage table chain | ≤ number of versions | Compare / history |
| Q9 | Integrity rules (overlaps, cycles, dangling) | Set queries, one recursive (cycles) | — | Per ingestion / release |
| Q10 | Export to RDF | Full scan | — | Per release |

None of these needs unbounded path search, graph algorithms (centrality, community detection) or pattern matching over variable-length paths. The deepest is Q5, a short transitive chain.

## 2. Options

| Option | Fit for Q1–Q10 | Transactions with versions + index metadata | Operational cost | Verdict |
| --- | --- | --- | --- | --- |
| **A. PostgreSQL relational** (today) | All. Q5 and Q9 via `WITH RECURSIVE`; intervals with btree indexes (or `daterange` + GiST if needed); full-text built in | ✅ one store: ingestion, versions, chunks and index metadata commit together, and the update pipeline's savepoint dry run relies on this | Already running | **Keep** |
| B. PostgreSQL + RDF/OWL **export** | Same as A, plus standards-based interchange and SHACL validation of the export | ✅ (export is read-only) | One module (rdflib / pyoxigraph), runs on release | **Add (v2-M7)** |
| C. PostgreSQL + graph extension (Apache AGE: Cypher in PG) | Same as A; Cypher is nicer for Q5/Q6 | ✅ same database | Custom PG image, a second query language, a smaller ecosystem; versions trail PG releases | Not needed now |
| D. Dedicated graph DB (Neo4j, Memgraph) | Good for Q5–Q8, poor for Q1/Q3 joins with chunks and index versions | ❌ two stores: dual writes, sync lag, a two-phase release for alias swaps | New service, backups, licence (Neo4j Community GPLv3 / Enterprise commercial) | **Reject for MVP** |
| E. Triple store as primary (Oxigraph, GraphDB, Fuseki) | SPARQL handles graph and some temporal queries; full-text and transactional updates of millions of provisions are weaker | ❌ same dual-store problem | New service | Reject; export instead (B) |
| **Qdrant** (today) | Q3 only: vectors + payload filters (`version_id`, `valid_from`, `valid_to`, `work_id`, `document_type`) | Index versions + alias give atomic release | Running | **Keep, for vectors only.** It is not a source of truth for any legal fact |

## 3. Recommendation

**PostgreSQL (ontology, temporal model, full-text, jobs, traces) + Qdrant (vectors) + generated RDF/JSON-LD export.** This confirms decision D-005 with the v2 query list as evidence.

NVIDIA Auto-Ontology stores its ontology the same way (relational tables + pgvector, no graph database), and the VLO paper used DuckDB for 16M edges. Both are evidence that this scale does not need a graph database.

What to add inside PostgreSQL for v2:

- `WITH RECURSIVE` helpers for Q5 and Q8, with a depth limit and cycle detection (V-R2).
- Indexes on `(relationship_type, target_entity_id)` and `(relationship_type, source_entity_id)` (partly present).
- Optional: `daterange` generated columns + GiST indexes if interval queries get slow at a large corpus. Not needed at 5–500 documents.
- Optional: materialised views for CITED_BY counts and term lookups.

## 4. When to revisit

Revisit if any of these is measured:

- Q5/Q6/Q7 p95 > 200 ms at the target corpus size, after indexes.
- A need for graph algorithms (e.g. ranking provisions by citation centrality for retrieval).
- Variable-length pattern queries the agent needs that are awkward in SQL.

Then try Apache AGE first (same database, same transactions) before a separate graph database.
