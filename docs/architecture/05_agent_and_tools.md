# Agent and Tool Architecture (v2)

The current agent is described in [../AGENT.md](../AGENT.md). v2 keeps **one bounded Legal Research Agent** (D-009).

**Concept: why not multi-agent.** Several agents add hand-offs, each of which can lose context, duplicate tool calls or contradict another agent, and every one adds cost and latency. They pay off when sub-tasks need different tools, different models or real parallelism. Our sub-tasks (find the law, pick the version, read provisions, compare, verify) share one evidence ledger and one date, and that favours a single agent. We would revisit only if traces showed, for example, comparison questions consistently exhausting the budget because they need two independent searches.

## 1. Loop

```
question (+ fact_date / as_of)
  → plan (implicit in the model)
  → typed tools ──► deterministic services (ontology, retrieval, versions, verifier)
  → evidence ledger (every provision text returned, with version + date status)
  → evidence checklist (deterministic, §4) ── gaps? → search more (within budget) or abstain
  → LegalAnswer (structured) → verifier → pass | one repair | abstain
```

The limits stay as they are: 8 tool calls (then no tools offered), request and token ceilings, 120 s timeout, 2 repairs.

## 2. Tools

Existing names are kept (D-011 style: renames would change the prompt and break eval comparisons).

| v2 name (brief) | Tool | Status | Input → output (typed) |
| --- | --- | --- | --- |
| search_legal_terms | `search_legal_terms` | **new** (needs LegalTerm, v2-M3) | `query, as_of` → terms: label, definition, defining provision, scope, other laws defining the same label |
| get_legal_work | `get_legal_work` | **new**, thin | `reference` → work, aliases, documents, versions (intervals), REPLACES / REPLACED_BY. Ambiguous → candidates |
| get_document_versions | `get_document_history` | exists | `work` → versions in order with source documents |
| get_version_as_of_date | `get_legal_version` | exists | `work, as_of` → version applicable, or not-yet-effective / gap / repealed + the law that applied instead |
| get_provision | `get_provision` | exists | `provision_id` → exact text, path, version interval, own window |
| resolve_citation | `resolve_citation` | exists → extended in v2-M3 | `text, as_of` → mentions with ranked resolutions + method |
| get_legal_status | `check_legal_status` | exists | `work/provision, as_of` → status + evidence |
| get_amendment_history | `find_amendments` | exists | `work` → AMENDS / SUPPLEMENTS / PARTIALLY_REPEALS with scope, dates, evidence |
| get_replacement_chain | `get_replacement_chain` | **new** | `work` → ordered chain predecessor ← … → successor with dates, depth ≤ 10, cycle-safe |
| compare_provisions | `compare_provisions` (+ `find_counterpart`) | exists | two provision ids → aligned diff, change signals; v2 reads stored lineage |
| verify_claim_against_provision | `verify_claim` | **new** (same code as the verifier) | `provision_id, quote, as_of, claimed_status?` → exists / retrieved / quote verbatim (with mismatch point) / applicable on date / instruction-like overlap. **No model judges entailment** |
| search_latest_documents | `search_recent_documents` + existing `search_official_sources` | **new** local + existing web leads | `since, type?, area?` → recently ingested documents with observation times; web leads stay "leads, not evidence" |
| get_update_impact | `get_update_impact` | **new**, read-only | `document or work` → latest update job's impact: changed provisions, affected citations, closed versions |

Agent-facing tool count goes from 13 to 18. To keep tool choice sharp:

- `search_lexical` and `search_vector` are **hidden from the agent by default**; they stay as API and ablation tools. That gives 16 visible tools.
- Tool descriptions say when *not* to use a tool.
- The new tools are measured with the **tool efficiency** metrics (calls per answered question, redundant calls).

## 3. Answer contract (unchanged core, small additions)

The `LegalAnswer` stays with: status `answered` / `partial` / `abstained`, key points with basis items (`applicable` / `historical` / `context`), per-claim `support` grades computed by code (D-012), conflicts and uncertainties.

v2 adds:

- `date_basis`: which date was used (`fact_date` / `as_of` / today) and why.
- `transition_notes`: applicability rules found but not applied (O-4).
- `evidence_gaps`: checklist items that were not satisfied (below), shown even when the answer is `partial`.

## 4. Evidence checklist (identifying gaps)

This is a deterministic check over the ledger, run before the answer is accepted. It borrows the "answerability check" idea from Auto-Ontology. Required items depend on the question type, which the model declares in the answer and code checks for consistency:

| Item | Required when |
| --- | --- |
| Applicable version identified for each cited work on the date | always, for `answered` |
| Status checked on the date (not repealed / not yet effective) | always |
| Provision text actually retrieved (not just a search snippet) | always |
| Amendment check done for the cited provisions | if the work has AMENDS edges after its original version |
| Both versions retrieved | comparison questions |
| Term definition retrieved | if the answer relies on a defined term |
| Implementing decree checked | if the law says "Chính phủ quy định chi tiết" for the cited provision (IMPLEMENTS) |

If an item is missing and budget remains, the verifier's feedback names the missing item (one repair round). If it is still missing: the status becomes `partial` with `evidence_gaps`, or `abstained` if no applicable basis remains. This is a lookup over the ledger, not a model judgement.

## 5. Security (unchanged, restated)

- Tools are read-only and take injected services.
- Network access only to allowlisted official hosts.
- Tool output is data. Instruction-like text is flagged, and quotes overlapping it are rejected (D-015).
- `get_update_impact` and `search_recent_documents` expose no admin actions; approval stays in the admin API.
