# Legal Research Agent (M4)

A bounded tool-using agent that answers Vietnamese legal questions with citations that are checked before anyone sees them. Code: `src/vietlaw/agent/`.

## Design

```
question ──► PydanticAI agent (Claude, effort=medium) ──► typed read-only tools ──► retrieval / legal store
                    │                                         │
                    │                                         └─► evidence ledger (every provision text returned)
                    ▼
              LegalAnswer (structured) ──► deterministic verifier ──► pass: answer
                                               │ fail
                                               ├─► ModelRetry with the issues (1 repair)
                                               └─► still failing: abstention, the draft is never returned
```

- **The agent is not the application.** Retrieval, version resolution, citation resolution and verification are the deterministic services from M2/M3. The model only decides which tools to call and writes the answer.
- **Tools (12, read-only):**
  - search: `hybrid_search`, `search_lexical`, `search_vector`, `search_official_sources`
  - lookups: `get_document`, `get_provision`, `get_legal_version`, `resolve_citation`, `check_legal_status`, `find_amendments`, `get_document_history`
  - diffs: `compare_provisions`

  All of them are typed (Pydantic in and out), cannot write to the database, cannot reach the network except the gazette's own hosts, and record a trace step.
- **Limits** (PRD §10.1):
  - 8 tool calls per run.
  - 3 consecutive gazette lookups.
  - A request limit and a 400k-token ceiling per run.
  - 120 s timeout.
  - 2 retries for tool errors and 1 repair for a failed verification.

  All are configurable via `VIETLAW_AGENT_*`.
- **Model:** `anthropic:claude-sonnet-5-5` by default (switchable through `VIETLAW_LLM_MODEL`, any PydanticAI provider). Configuration:
  - Adaptive thinking at `effort=medium`, a good starting point for multi-step tool use.
  - Instructions and tool definitions are cached.
  - **Server-side refusal fallbacks are on** (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`): if the model declines on safety grounds, the API re-runs the request on a fallback model within the same call. Turn it off with `VIETLAW_AGENT_REFUSAL_FALLBACKS=false`.
  - Sonnet 5.5 rejects forced tool choice, and PydanticAI uses `auto` for it, so structured output still works.

## The verifier (§10.3)

Every `legal_basis` item must:

1. **Exist:** the `provision_id` is in the legal store.
2. **Have been retrieved in this run:** the provision itself or an ancestor/descendant of it is in the evidence ledger.
3. **Quote verbatim:** `evidence_text` (at least 30 characters, whitespace- and case-insensitive) occurs in the stored provision text.
4. **Name the right article:** the citation names the provision's Điều.
5. **Be in force, if marked `applicable`:** its version applies on `applicable_date`. Other versions must be marked `historical` or `context`.

Every key point must cite at least one basis item that passed these checks. An `answered` or `partial` answer needs at least one key point resting on a verified applicable basis: historical or context provisions alone can support statements about the past, not a conclusion for the applicable date. All checks are lookups or string matches; no model grades another model.

## Outcomes

| Status | Meaning |
| --- | --- |
| `answered` / `partial` | Verified answer (partial: part of the question lacks evidence) |
| `abstained` | The agent found no sufficient evidence and said so |
| `abstained_unverified` | The draft failed verification after the repair; a fixed abstention is returned with the issues |
| `limit_exceeded`, `timeout` | Budget exhausted; abstention returned |
| `refused` | The model declined (after server-side fallback); abstention returned |
| `error` | API or configuration failure (e.g. no credentials); abstention returned |

Every run is stored in `agent_runs` with its tool steps in `agent_steps`: question, date, model, prompt version, index version, answer, verification issues, usage, timing and errors. `GET /runs/{id}` returns the trace.

## Using it

```bash
# credentials: ANTHROPIC_API_KEY in the environment or .env (or an `ant auth login` profile)
uv sync --extra embed --extra agent
uv run vietlaw ask "Người lao động làm việc đủ một năm được nghỉ phép bao nhiêu ngày?"
uv run vietlaw ask "Điều kiện hưởng lương hưu?" --as-of 2025-06-30
uv run vietlaw eval agent             # demo set: UC1, UC2 (incl. not-yet-effective trap), UC4, UC5, abstention
```

HTTP: `POST /chat {"question": ..., "as_of": ...}` → structured answer, `run_id`, verification issues, usage. `GET /runs/{run_id}` → trace.

## Tests

`tests/integration/test_agent.py` drives the agent with a scripted model, so it makes no API calls. It covers:
- a verified answer
- a repaired fabricated quote
- an unrepaired answer becoming an abstention
- citations that were never retrieved, or not in force on the answer date
- explicit abstention
- the tool-call limit and the web-call cap
- a refusal and a tool error
- missing credentials

## Known limits

- The live demo against Claude has not been run here: no API credentials are configured on this machine. `vietlaw eval agent` runs it and records every answer for review.
- The verifier checks that citations are grounded and correctly dated, not that the conclusion is legally right. That needs human review (the demo runner stores every answer) and the M7 agent benchmark.
- Comparison answers (UC3) use the textual diff tool. Provision alignment and change classification are M5.
