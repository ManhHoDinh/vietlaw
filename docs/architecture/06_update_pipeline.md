# Temporal Update Pipeline (v2)

The current pipeline is described in [../UPDATE_PIPELINE.md](../UPDATE_PIPELINE.md). This page maps the v2 flow onto it and marks the deltas.

> **M6 (2026-11-29)** implemented the Ground and Validate steps inside the update flow, change classes at every level, the incremental indexer with chunk and metadata hashes, staging with a plan fingerprint, and the reliability machinery (idempotency keys, retries, checkpoints, dead letter, trace). Still open from the table below: lineage-based provision change kinds, impact via CITED_BY / terms / IMPLEMENTS, the vbpl.vn adapter, and the RDF export after publish.

```
Monitor → Discover → Fetch → Parse → Ground → Validate → Detect Changes → Impact Analysis
        → Stage → Incremental Indexing → Evaluate → Approve → Publish | Rollback
```

## 1. Step by step

| Step | Today | v2 delta |
| --- | --- | --- |
| **Monitor** | Scheduled worker (`vietlaw update schedule`), per-source intervals, back-off, advisory lock (D-014) | Second source, vbpl.vn (v2-M4) |
| **Discover** | Listing parse → candidate URLs; duplicate check by hash | Every listing entry is written to the append-only `source_observations` (observed at, URL, listing payload), even when nothing is new |
| **Fetch** | `PoliteFetcher`: allowlist, robots.txt, rate limit; raw bytes to the raw store with SHA-256 | Record `fetched_at`, HTTP status and hash on the observation. **Raw files are never deleted or overwritten** (content-addressed) |
| **Parse** | DOCX / PDF / HTML extraction → structure (Phần … Điểm); issues listed in `extra.issues` | Unchanged (DOCX list numbering is in progress, uncommitted) |
| **Ground** | Metadata, identity, effective dates, amendment instructions → consolidated version, citations | Evidence spans for every grounded fact; citation mentions / resolutions; term extraction; issuer-qualified identity; lineage rows; applicability-rule candidates |
| **Validate** | Part of the gates (consistency, temporal) | The named rules V-* run here ([ONTOLOGY_DESIGN.md](../research/ONTOLOGY_DESIGN.md) §7). `block` stops the job (`failed`, with a report); `warn` goes to the review queue |
| **Detect changes** | `ChangeKind`: new / duplicate / changed / metadata-only / missing / superseded; provision diff by path + hash | Provision-level kinds come from lineage (`amended`, `renumbered`, `split`, `merged`, `inserted`, `removed`), not just path equality |
| **Impact analysis** | Provisions, chunks, embeddings, eval queries, saved answers affected | Also: incoming citations to changed provisions (CITED_BY), terms whose defining provision changed, implementing decrees of a changed law |
| **Stage** | Savepoint dry run; new version as `draft`; staged index version | Unchanged |
| **Incremental indexing** | New Qdrant collection; vectors copied for unchanged hashes; only new text encoded | Unchanged. Metadata-only changes update payloads and PG rows, **zero encodes** (tested today: `metadata_only_zero_reembed`) |
| **Evaluate** | Gates: consistency, smoke, citation, temporal, retrieval regression vs. released index | Add temporal and citation gold subsets from the v2-M1 benchmark as gates |
| **Approve** | Human approval required (admin API / UI) | Unchanged. **Approval stays mandatory** for publication |
| **Publish / Rollback** | Alias swap; version `draft` → `active`, old version closed; rollback swaps back and restores statuses | Regenerate the RDF export after publish (v2-M7) |

## 2. Invariants (kept and tested)

1. **Idempotent and retryable.** The same input produces the same document (unique `(source_id, content_hash)`), the same edges (unique edge constraint) and the same observation, with no second job for a duplicate. A failed step can be re-run from the job's stored `input`.
2. **Never overwrite history.** Versions are only closed. Raw files are content-addressed. Reviewed facts are never overwritten by re-extraction (v2: status + `reviewed_by`).
3. **Re-embed only changed chunks**, keyed by content hash + model version + prompt.
4. **Metadata-only changes do not embed.**
5. **No automatic publication.** Gates + human approval.
6. **No automatic retraining.** There is no training code in VietLaw. The update pipeline may at most *record* that a new document could become fine-tuning data; a person decides in the protected repository.
7. **Provenance kept:** source URL, observation and fetch times, raw hash, parser version, extraction rule versions.

## 3. Failure handling

| Failure | Behaviour |
| --- | --- |
| Source down / robots disallow | Observation recorded with status; back-off; source marked `failing` after N attempts |
| Parse partially fails | Document stored with `needs_review` and issues; no version activated |
| Validate `block` | Job `failed` with the rule report; nothing staged |
| Gate fails | Staged index `rejected`; versions stay `draft` |
| Rollback after release | Alias swap back; versions restored; audit log entry |
