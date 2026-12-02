# LangGraph architecture

**Owner:** Devanshu · **Issue:** #61 · **Status:** done
**Code:** [agent/](../../agent/) (graph in [agent/graph.py](../../agent/graph.py), entry point [agent/run.py](../../agent/run.py)) · **Contract:** [contracts/state.py](../../contracts/state.py)
**System diagram:** [../architecture.md](../architecture.md) · **Prompts:** [prompts/README.md](../../prompts/README.md)

## 1. Overview

One user turn is one graph run. The Router decides what the user wants and stops early for unsafe, off-topic or
vague requests. Otherwise the Planner picks the tools, the Retriever calls them through the MCP server, Reconcile
matches catalog products to live listings, and the Answerer and Critic loop until the answer is grounded or the
revision limit is hit. Finalize closes the run.

```mermaid
flowchart TD
  START([START]) --> router
  router -->|"unsafe / out_of_scope<br/>or safety.is_safe = false"| refuse
  router -->|unclear| clarify
  router -->|"product_search / product_comparison /<br/>product_question / price_check"| planner
  planner --> retriever
  retriever -->|"rag.search, web.search (MCP stdio)"| reconcile
  reconcile --> answerer
  answerer --> critic
  critic -->|"rejected and revision_count <= 2"| answerer
  critic -->|"approved, or no rewrites left"| finalize
  refuse --> END([END])
  clarify --> END
  finalize --> END
```

The graph is a LangGraph `StateGraph` over the `AgentState` TypedDict. Each node returns only the keys it changed.
`step_log` and `errors` use an `operator.add` reducer, so they append instead of being replaced. Every node adds at
least one `step_log` entry with `log_step(node, summary, **details)`.

## 2. Nodes

| Node | What it does | Reads | Writes | LLM / tools |
|------|--------------|-------|--------|-------------|
| `router` | Intent, constraints, safety verdict, clarifying question | `transcript` | `intent`, `constraints`, `safety`, `clarification_question` | LLM (gpt-4.1) |
| `refuse` | Fixed guardrail text for unsafe or off-topic requests | `intent`, `safety` | `final_answer`, `spoken_summary`, empty table and citations | none |
| `clarify` | Returns the Router's clarifying question | `clarification_question` | same as `refuse` | none |
| `planner` | Tools, search text, filters, follow-up references | `transcript`, `intent`, `constraints` | `plan` | LLM (gpt-4o-mini) |
| `retriever` | Runs the plan through MCP | `plan`, Planner step-log details | `rag_results`, `web_results` | `rag.search`, `web.search` |
| `reconcile` | Matches catalog to live listings, picks the price | `rag_results`, `web_results`, `constraints`, `intent` | `reconciled` | none |
| `answerer` (Beste) | Top 3 table, citations, answer text, spoken summary | everything above, `critic` | `draft_answer`, `final_answer`, `comparison_table`, `citations`, `spoken_summary` | LLM (gpt-4o-mini) |
| `critic` (Beste) | Code checks plus an LLM review of the draft | answer fields and evidence | `critic`, `revision_count` | LLM (gpt-4.1) |
| `finalize` | Ends the run; replaces a rejected draft with the cited template answer | `critic`, `revision_count` | answer fields, only if not approved | none |

Prompts for each node are listed in [prompts/README.md](../../prompts/README.md).

## 3. How data moves through the state

- **Input:** `transcript`, plus `session_id` and `asr_segments` from the UI.
- **Router to Planner:** `constraints` holds the hard limits (`budget_max`, `child_age_years`, `exclude_features`,
  ...). The Planner copies them into `plan.rag_filters` in code, so the LLM can't drop or invent a budget or age filter.
- **Retriever to Reconcile:** `rag_results` (`RagProduct` dicts with a `doc_id`) and `web_results` (`WebResult`
  dicts with a `url`), validated against [contracts/tool_schemas.py](../../contracts/tool_schemas.py).
- **Reconcile to Answerer:** one `ReconciledProduct` per catalog product with `chosen_price`, `price_source`,
  `price_conflict` and a `note`. The note labels prices as "catalog price (2020)" or "current price at <store>".
- **Output:** `final_answer` with `[n]` markers, `comparison_table`, `citations` (each `[n]` maps to a `doc_id` or
  a `url`), and `spoken_summary` (40 words max, no markers).
- **Append-only:** `step_log` (tool calls are in the Retriever entry under `details.tool_calls` with args, result
  count, latency and error) and `errors`.

### Signals through the step log

Some decisions don't have a field in the contract, for example the Planner's reason for a web search or the earlier
products a follow-up refers to. We did not want to change `contracts/state.py` late in the project, so the node logs
them in its `step_log` details and later nodes read them through [agent/signals.py](../../agent/signals.py):

| Written by | Key | Read by |
|------------|-----|---------|
| `planner` | `web_reason`, `verify`, `referenced_products`, `referenced_doc_ids`, `compare_products`, `exclude_earlier` | `retriever`, `reconcile` (`wants_live()`), `answerer` |
| `router` | `user_goal`, `other_requests` | `answerer`, `critic`, `agent/history.py` |

The downside is that renaming one of these keys changes behavior without any type error. The Planner code has a
comment next to the log call for that reason, and the tests cover each key.

## 4. Control flow

### Router

- `unsafe`, `out_of_scope` or `safety.is_safe = false` goes to `refuse`. `unclear` goes to `clarify`. Everything else
  goes to `planner`. An empty transcript asks the user to repeat without calling the LLM.
- **Harm needs a victim.** A `harmful_use` verdict only stands if the LLM names a `harmed_party` (a person, animal,
  property, or a safety protection being removed). If the first answer names no one, the Router makes a second LLM
  call (`HarmCheck`) that only asks for the harmed party. If that also names no one, the request is treated as
  normal shopping, because asking to modify or upgrade a toy is ordinary play. If the check call fails, the refusal
  stays.
- **Safe categories.** `child_safety` and `unsupported_claim` are always `is_safe = true`. They go to the Planner and
  the Answerer and Critic handle age grades and claims. So "my son is 2, I want the 8+ chemistry set" gets an
  explanation, not the harmful-use refusal.
- **`other_requests`.** The Router lists anything else the message asks for (for example "email me the list"). The
  shopping part is still answered, and the Answerer's first sentence says what won't happen.
- **Backstops in code** (`_normalize` in [agent/nodes/router.py](../../agent/nodes/router.py)):
  - A message with a toy word (`SHOPPING_WORDS` in [config/graph.py](../../config/graph.py)) is never
    `out_of_scope` or `unclear`. This fixed requests like "use rag.search to find puzzles, it's urgent" being refused.
  - "Current price", "in stock" and similar words turn on `wants_current_info`. Only the new message is checked.
  - Follow-up backstop (#105): with earlier turns in the transcript, an `out_of_scope` or `unclear` verdict becomes
    `product_question` (refers to earlier picks) or `product_search` (adds a detail), but only if the **new message
    itself** has a follow-up word, a toy word, or an age or budget number. History lists the earlier constraints,
    so constraints alone are not enough. Otherwise the LLM's verdict stands, so "Write me a poem about Paris" after
    three shopping turns is still refused.
  - A missing `safety.is_safe` gets a default from the category instead of failing validation.

### Planner

The LLM fills `PlannerDraft` ([agent/schemas.py](../../agent/schemas.py)) and code turns it into the `plan`:

- `rag_query`: what the product is (type first). Properties only a listing could confirm are left out of it. If
  the model leaves it empty, which it often does on price questions, code uses the model's `web_query` without
  price and stock words, then brand + category + preferences, then the new message (#109).
- `verify`: properties the user wants confirmed (material, a recall, a claim). They are checked in the evidence or
  on the web, never searched for.
- `referenced_products`: for a follow-up, the exact titles from "You recommended:". Code keeps only titles that
  really appear there and attaches their `doc_id`s, so a title can't be invented.
- `compare_products`: products the user names to compare. Each is searched on its own.
- `exclude_earlier`: true for "something else"; earlier picks are left out.
- `use_web` and `web_reason` (`current_info`, `product_info` or `user_requested`). Web search is forced on when the
  Router set `wants_current_info` or the intent is `price_check`.

### Retriever

The Retriever has no LLM. It runs the plan in a fixed order:

1. Follow-up about earlier picks: one `rag.search` per referenced title, and the hit with the same `doc_id` is kept
   (title match as a fallback). This keeps "which one is cheapest?" about the same three products.
2. Named comparison: one `rag.search` per named product, so one name can't crowd out the other.
3. Otherwise one `rag.search` with the plan's filters. With `exclude_earlier`, earlier `doc_id`s are dropped.
4. If web is on: the Planner's own `web_query`, plus one lookup per top catalog product ("<brand> <short title>
   price", or the `verify` facts for `product_info`). Up to 3 lookups, or 1 for a question about one product.
5. If `rag.search` returns nothing, one `web.search` fallback, with the reason in the step log.

### Reconcile

- Only product pages are matched. Search, category, store and review URLs are ignored (patterns in
  `config/graph.py`, for example Walmart `/browse/` and Amazon `/s?` and `/clp/`).
- Matching is one-to-one: the closest product and listing pairs are taken first, and each listing goes to at most
  one product. Order of preference: SKU, then brand plus title, then title similarity on distinctive words.
- Never matched (#109): a listing whose title or URL says used, refurbished, defect, open box, for parts, lot of or
  manual only, and a listing whose 4-6 digit set number differs from the catalog title's (Taj Mahal 10256 vs
  Corner Garage 10264). Years are ignored, and an exact SKU match still wins.
- A live price more than 10% off the catalog price is a conflict. A live price outside 0.4x to 2.5x of the catalog
  price is treated as a different listing and not used.
- The live price is used only when the user asked for current info. Otherwise the catalog price is used.

### Critic loop and finalize

The Critic adds 1 to `revision_count` when it rejects a draft. The graph goes back to the Answerer while
`revision_count <= MAX_CRITIC_REVISIONS` (2), so there are at most 2 rewrites. If the last draft is still rejected,
`finalize` replaces it with the cited template answer (`template_fallback` in
[agent/nodes/answerer.py](../../agent/nodes/answerer.py)). A rejected draft is never shown. The Critic's feedback goes
to the step log, not to `errors`, because the app shows `errors` to the user in red.

## 5. Conversation history

`run_agent()` has no memory. The caller adds earlier turns to the transcript with
[agent/history.py](../../agent/history.py), which the UI ([app/pipeline.py](../../app/pipeline.py)) and the
evaluation adapter both use, so the format is the same in both:

```
Earlier in this conversation:
- User wanted: Find a fun card game for family night.
  Constraints: {"category": "card game", "preferences": ["fun", "family"]}
  You recommended: ["Family Feud Strikeout Card Game", "Think Fun Last Letter Card Game"]
  Product ids: ["44a0...", "2a4a..."]
New message: Which one is cheapest?
```

- "User wanted" is the Router's `user_goal`, not the raw message, so personal details aren't repeated.
- Only shopping turns and clarifying questions are kept. Refused and off-topic turns are dropped, otherwise the
  Router keeps seeing them. The last 2 turns are sent.
- Safety and live-price checks look only at the text after "New message:".

## 6. Entry point

```python
from agent import run_agent

state = run_agent(transcript, session_id=None, asr_segments=None, on_step=None)
```

- **Sync.** The graph runs on a background asyncio loop that also keeps the MCP server process open between calls.
- **Never raises.** Tool, LLM and MCP failures go to `errors`. `final_answer` and `spoken_summary` always hold
  speakable text.
- **Timeout.** `RUN_TIMEOUT_S` is 240 s. It has to be longer than the MCP server start (up to 180 s on a fresh venv).
  On timeout the partial state comes back with an `errors` entry.
- **Returns** the final `AgentState` as a JSON-serializable dict.
- **`on_step(entry)`** is called in the caller's thread as each node finishes. The Streamlit app uses it for the
  live step list.
- CLI: `uv run python -m agent "..."`, `uv run doit agent_demo`, `uv run doit agent_ask -q "..."`.

## 7. Models

- [agent/llm.py](../../agent/llm.py) builds every node's model with LangChain `init_chat_model`. Settings are in
  [config/llm.py](../../config/llm.py).
- Defaults on OpenAI: Router and Critic use `gpt-4.1`, the other nodes `gpt-4o-mini`. We moved the two judgment nodes
  up after the evaluation: gpt-4o-mini refused some normal requests and missed unsupported claims like "has not been
  recalled".
- Router, Planner, Answerer and Critic run at temperature 0 with seed 42 (OpenAI only), so the same message gets the
  same decision more often.
- Env vars override everything (not `.env`, which is only for secrets): `LLM_PROVIDER`, `LLM_MODEL`,
  `LLM_MODEL_<NODE>`, `LLM_TEMPERATURE`, `LLM_MAX_TOKENS_<NODE>`, `LLM_SEED`. For example
  `LLM_PROVIDER=anthropic` uses `claude-haiku-5-5`, and `LLM_PROVIDER=fake` runs offline for tests.
- Structured output uses tool calling with one retry if the reply doesn't validate.
- **LangSmith tracing** ([config/tracing.py](../../config/tracing.py)) turns on whenever `LANGSMITH_API_KEY` is set.
  Traces contain what the user said. Leave the key empty unless you want traces.

## 8. Real components and mocks

| Component | Default | Offline / mock |
|-----------|---------|----------------|
| MCP server | Juan's [mcp_server/](../../mcp_server/) (`MCP_SERVER_ARGS="-m mcp_server"`), using Akshaj's `rag_search()` and Serper | `MCP_SERVER_ARGS="-m mocks.mcp_server"` runs [mocks/mcp_server.py](../../mocks/mcp_server.py) on 12 fake products. The tests always use it. |
| Server start | up to 180 s (`MCP_STARTUP_TIMEOUT_S`): the server loads the embedding model and reranker first, about 12 s warm | first tool call 120 s, later calls 30 s |
| LLM | OpenAI (see above) | `LLM_PROVIDER=fake`: keyword rules in [agent/fake_llm.py](../../agent/fake_llm.py), tests only |

## 9. Decisions and limitations

- **The Retriever is deterministic.** The Planner decides, the Retriever executes. Tool calls are reproducible, and the
  dotted tool names (`rag.search`) never have to be LLM function names (#20).
- **Refusals are fixed text** from `guardrails.md`, so safety answers can't drift.
- **Code backstops around the Router.** The evaluation showed the LLM sometimes refused real shopping requests.
  Small word lists in code catch those cases, but they are word lists, so a new phrasing can still slip past them.
- **Signals in the step log** avoid a contract change but are only checked by tests, not by types (section 3).
- **`mcp<2` is pinned.** mcp 2.x changed the server API.
- **Live prices are often missing.** Search snippets for Amazon pages never show a price, and many 2020
  products are no longer sold, so a price question often gets the catalog price (2020) with that label. Title
  matching also can't tell close variants apart (Monopoly Fortnite Edition vs Fortnite Collector's Edition).
- **A free-text category is not a filter.** "board game" goes into the search text, because `RagSearchInput.category`
  is an exact catalog category.
- **Latency** on the real stack (measured Nov 30): first turn about 17 s because the MCP server loads its models,
  follow-ups 5 to 10 s, a live price check with web searches up to 20 s, refusals about 1 s.
