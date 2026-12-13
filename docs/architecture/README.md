# Architecture (v2, ontology-first)

This folder holds the v2 architecture proposal from the M0 re-audit of 2026-11-28. The system **as built** is described in the top-level docs, which stay authoritative for current behaviour:

- [../ARCHITECTURE.md](../ARCHITECTURE.md)
- [../DATA_MODEL.md](../DATA_MODEL.md)
- [../RETRIEVAL.md](../RETRIEVAL.md)
- [../AGENT.md](../AGENT.md)
- [../UPDATE_PIPELINE.md](../UPDATE_PIPELINE.md)
- [../EVALUATION.md](../EVALUATION.md)
- [../DECISIONS.md](../DECISIONS.md)

| Doc | Content |
| --- | --- |
| [01_repository_audit.md](01_repository_audit.md) | What exists; entity, relationship, temporal and tool gaps against the v2 brief |
| [02_embedding_integration_audit.md](02_embedding_integration_audit.md) | Protected embedding project state; adapter contract; findings E1–E5 |
| [03_storage_comparison.md](03_storage_comparison.md) | Query patterns; PostgreSQL vs. RDF vs. AGE vs. graph DB vs. Qdrant; recommendation |
| [04_retrieval_architecture.md](04_retrieval_architecture.md) | Ontology-aware retrieval pipeline, stage by stage |
| [05_agent_and_tools.md](05_agent_and_tools.md) | Single bounded agent, tool map, evidence checklist |
| [06_update_pipeline.md](06_update_pipeline.md) | Monitor → … → Publish / Rollback, with deltas and invariants |
| [07_evaluation_plan.md](07_evaluation_plan.md) | Benchmark, ablation ladder A0–A6, metrics, statistics |
| [08_application_layers.md](08_application_layers.md) | Modular-monolith layers, module guide, request lifecycle, safety rules (M1) |
| [10_grounding.md](10_grounding.md) | **Built (M3):** grounding pipeline, citation parser and resolver, validation layers, review workflow, measurements |
| [09_ontology_and_data_model.md](09_ontology_and_data_model.md) | **Built (M2):** ontology and ER diagrams, identity, time, immutability, validation rules, first run on real data |

Related:

- Research and ontology: [../research/](../research/) ([ONTOLOGY_DESIGN.md](../research/ONTOLOGY_DESIGN.md), the three source reviews, [LICENSE_AND_DATA_REVIEW.md](../research/LICENSE_AND_DATA_REVIEW.md)).
- Plan: [../roadmap/ROADMAP_V2.md](../roadmap/ROADMAP_V2.md), [../roadmap/RISKS_AND_DECISIONS.md](../roadmap/RISKS_AND_DECISIONS.md).

## Target picture in one diagram

```mermaid
flowchart LR
  subgraph Discover
    Mon[Monitor + observations] --> Fetch[Polite fetch<br/>raw store, hashes]
  end
  subgraph Ground
    Parse[Parse structure] --> G[Identity · versions · consolidation ·<br/>citations · terms · lineage · evidence spans]
  end
  subgraph Validate
    V[Integrity rules V-* · status tiers ·<br/>review queue]
  end
  subgraph Store
    PG[(PostgreSQL<br/>ontology + time + FTS + jobs)]
    QD[(Qdrant<br/>vectors, alias per release)]
  end
  subgraph Expose
    Ret[Ontology-aware retrieval] --> Agent[Legal Research Agent<br/>typed tools + verifier]
    API[REST / UI] 
    RDF[RDF / JSON-LD export]
  end
  subgraph Learn
    L[Eval misses · abstentions ·<br/>review outcomes → queues + gold items]
  end
  Fetch --> Parse --> G --> V --> PG
  PG --> QD
  PG --> Ret
  QD --> Ret
  PG --> API & RDF
  Agent --> L
  V --> L
  L -.human review.-> G
```
