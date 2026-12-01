# MCP server and tool schemas

**Owner:** Juan · **Branch:** `feature/mcp` · **Status:** done
**Code:** [../../mcp_server/](../../mcp_server/) (`server.py`, `tools.py`, `web_search.py`, `call_log.py`), settings in [../../config/web.py](../../config/web.py) · **Client:** [../../agent/mcp_client.py](../../agent/mcp_client.py) · **Contract:** [../../contracts/tool_schemas.py](../../contracts/tool_schemas.py), generated [../../contracts/tool_schemas.json](../../contracts/tool_schemas.json)

## 1. Overview
A single MCP server (`shopping-tools`) exposes both tools to the agent. The Retriever node talks to it over
**stdio**: [../../agent/mcp_client.py](../../agent/mcp_client.py) starts the server as a subprocess on the first
tool call, keeps that one process open across requests, and restarts it if it dies.

```mermaid
flowchart LR
  R[Retriever node] --> C[MCPToolClient<br/>agent/mcp_client.py]
  C -- "stdio (JSON-RPC)" --> S[mcp_server/server.py<br/>list_tools / call_tool]
  S --> RS["rag.search → rag_search()<br/>Chroma index, local models"]
  S --> WS["web.search → Serper /search<br/>cache · rate limit · allowlist"]
  S --> L[(data/logs/tool_calls.jsonl)]
```

**Discovery.** `list_tools` builds its answer from the `TOOLS` registry in
[../../contracts/tool_schemas.py](../../contracts/tool_schemas.py): name, description, and input and output JSON
schemas generated from the Pydantic models. The server advertises exactly what the contract says, and
`test_mcp_discovery_matches_contract` checks that. **Calls.** `call_tool` validates the arguments with the
contract's input model, runs the handler in a worker thread, and returns the output model as MCP
`structuredContent`, with a JSON text copy for clients that read only text. Any exception becomes an MCP error
result (`isError`), never a crash (section 4).

## 2. Tools
The Planner chooses the tools and their arguments. The Retriever then runs them in a fixed order with no LLM
call of its own ([../../prompts/planner_system.md](../../prompts/planner_system.md),
[../../prompts/retriever_tools.md](../../prompts/retriever_tools.md)). Because the LLM never calls a tool as a
function, the dotted names `rag.search` and `web.search` don't have to fit provider function-name rules (#20).

### `rag.search`
**Purpose:** product facts: what a product is, what it contains, its age grade and warnings, and its catalog
price. The private catalog is the primary, citable source, and every fact is cited by its `doc_id`. It runs on
every shopping request.

**Input** (`RagSearchInput`): `query` (required), `top_k` (5, max 20), `category`, `brand`, `min_price`,
`max_price`, `child_age_years`, `exclude_features`, `min_rating` (accepted but not applied: the dataset has no
ratings). **Output** (`RagSearchOutput`): `query`, `filters_applied`, `results` (a list of `RagProduct`), and
`took_ms`. The search behind the tool and how each filter behaves are covered in [data-rag.md](data-rag.md#6-retrieval-rag_search).
The MCP layer adds no logic of its own.

Real call, trimmed to 2 results and shortened snippets:
```json
// request
{"query": "cooperative board game for young kids", "top_k": 2, "child_age_years": 5, "max_price": 30}
// response
{"query": "cooperative board game for young kids",
 "filters_applied": {"max_price": 30.0, "child_age_years": 5.0},
 "results": [
   {"doc_id": "08bbf6410e2f3ffec18120ace0e9abcd", "sku": "B007XOY0UW", "title": "SET Junior Board Game",
    "brand": null, "category": "Toys & Games", "price": 12.49, "rating": null, "min_age_years": 3.0,
    "max_age_years": 8.0, "safety_warnings": null, "features_snippet": "Two games in one box ...", "score": 0.7054},
   {"doc_id": "ade52be976ae837d5ab0b5f67bdb3cde", "title": "Paw Patrol, Save The Forest, Family Board Game ...",
    "price": 9.99, "min_age_years": 4.0, "score": 0.6525, "...": "..."}],
 "took_ms": 75}
```

### `web.search`
**Purpose:** only to check what the live web reports right now (current price or availability), or to fill a gap
the catalog can't answer. The Planner turns it on for "current / latest / in stock / price now" requests, and the
Retriever also uses it as a fallback when `rag.search` returns no products. It returns only what the search API
provides and never visits store pages, so every live fact is cited by its URL.

**Provider:** Serper's `/search` endpoint (Google organic results, `gl=us`). See
[../decisions/web_search_api.md](../decisions/web_search_api.md) for the comparison with SerpApi, Brave, Tavily and
Exa. `/shopping` was rejected because its links point to Google, not to a store page we can cite.

**Input** (`WebSearchInput`): `query`, `max_results` (5, max 10). **Output** (`WebSearchOutput`): `query`,
`provider` (`"serper"`), `cached`, `retrieved_at`, and `results`, a list of `WebResult` with `title`, `url`,
`snippet`, `source_domain`, `price`, and `availability`. A result with no URL is dropped, because it couldn't be
cited. `price` is the first USD amount in the snippet, and `availability` comes from phrases such as "in stock" or
"sold out". When the snippet says neither, they stay `None` and `"unknown"`.

Real call, trimmed to 2 of 4 results (the Retriever's lookup for a catalog product):
```json
// request
{"query": "Melissa & Doug Scratch Art Box of Rainbow price", "max_results": 5}
// response
{"query": "Melissa & Doug Scratch Art Box of Rainbow price", "provider": "serper", "cached": false,
 "retrieved_at": "2026-12-01T20:17:24.069635Z",
 "results": [
   {"title": "Scratch Art® Box of Rainbow Mini Notes",
    "url": "https://www.melissaanddoug.com/products/scratch-art-r-box-of-rainbow-mini-notes?srsltid=...",
    "snippet": "125 Regular price $13.99 4.6 (53) Includes 125 Rainbow Mini Notes, a wooden stylus, ...",
    "source_domain": "melissaanddoug.com", "price": 13.99, "availability": "unknown"},
   {"title": "Melissa & Doug Scratch Art Rainbow Mini Notes (125) with Wooden Stylus - FSC Certified",
    "url": "https://www.amazon.com/Melissa-Doug-Scratch-Rainbow-Wooden/dp/B005K0B8WO",
    "snippet": "Includes 125 Rainbow Mini Notes and a wooden stylus ...",
    "source_domain": "amazon.com", "price": null, "availability": "unknown"}]}
```

## 3. `web.search` controls
All values are in [../../config/web.py](../../config/web.py). The key `SERPER_API_KEY` is the only setting in `.env`.

| Control | Value / config key | Notes |
|---------|--------------------|-------|
| Rate limit | 30 calls per 60 s, sliding window (`RATE_LIMIT_CALLS`, `RATE_LIMIT_WINDOW_S`) | Counts only calls that reach Serper; cache hits are free. Over the limit the call fails at once with "retry in N s", without queueing. One request makes at most 4 lookups (the Planner's query plus up to 3 products). |
| TTL cache | 300 s (`CACHE_TTL_S`) | In memory. Key: query lowercased with whitespace collapsed, plus `max_results`. A hit returns the stored result with `cached: true` (10 ms against about 1.7 s). Only successful calls are cached. |
| Domain allowlist | 15 retailers and brand stores (`ALLOWED_DOMAINS`): amazon, walmart, target, bestbuy, lego, toysrus, barnesandnoble, costco, kohls, mattel, hasbro, fisher-price, melissaanddoug, crayola, spinmaster | Subdomains count (`business.walmart.com`). Results from any other domain are dropped before the cut to `max_results`, which is why Serper is asked for 10 (`SERPER_NUM_RESULTS`, still one credit). eBay is left out on purpose: resale prices don't match the new product. |
| Source URL preserved | yes | `url` is required by the contract, and results without one are dropped. |
| Request/response logging | `data/logs/tool_calls.jsonl` ([../../mcp_server/call_log.py](../../mcp_server/call_log.py)) | One JSON line per call to either tool: timestamp, tool, request, `ok`, response or error, `duration_ms`. A logging failure never fails the call. The Retriever also records each call (arguments, result count, latency, error) in the graph's `step_log`. |

## 4. Error handling
The server never sends a partial or made-up result. Every failure becomes an MCP error result whose text is
`<ExceptionType>: <message>`, and the call is logged with `ok: false`. The client turns it into a `ToolError`, the
Retriever appends `retriever: <tool> failed: ...` to `state["errors"]`, and the graph goes on with whatever
results it has. If `web.search` fails, prices are shown as "catalog price (2020)" and the answer says no current
price was found. It never guesses one.

| Case | What the tool does | How the graph reacts |
|------|--------------------|----------------------|
| Invalid arguments (empty query, `top_k` > 20) | Pydantic `ValidationError` as an error result | Tool error. The Retriever validates `rag.search` arguments before calling, so this is rare. |
| No match | Normal result with `results: []` (`rag.search` also gives the reason in `filters_applied`) | Not an error. An empty catalog result triggers the `web.search` fallback. |
| `SERPER_API_KEY` missing | `RuntimeError` naming the missing key. The server still starts, and `rag.search` keeps working. | Catalog-only answer, with no live prices. |
| Serper timeout (10 s, `SERPER_TIMEOUT_S`) or HTTP error | `httpx` exception as an error result; not cached, not retried | Tool error; catalog-only answer |
| Rate limit reached | `RateLimitError: web.search rate limit reached; retry in N s` | Tool error; catalog-only answer |
| Index missing or not built | `rag.search` fails with the Chroma error. The warm-up logs a warning but doesn't stop the server. | Tool error. Build the index (`uv run doit index`). |
| Slow tool or dead server | Client timeouts (`config/graph.py`): 30 s per call, 120 s for the first call, 180 s to start | Tool error, or "MCP server unavailable" with no results. The next call restarts the server. |

## 5. Running and testing
The server speaks MCP over **stdio**, so you normally do not start it by hand: the client launches it as a
subprocess. The Retriever does this through [../../agent/mcp_client.py](../../agent/mcp_client.py), using
`MCP_SERVER_COMMAND` / `MCP_SERVER_ARGS` from [../../config/graph.py](../../config/graph.py) (default `-m mcp_server`).

### Prerequisites
- `uv sync`, and the Chroma index built (`uv run doit preprocess index`). The server is designed to start and
  list its tools without the index (the warm-up never raises); `rag.search` calls then fail with an error.
- `SERPER_API_KEY` in `.env` for `web.search`.

### Start the server
```bash
uv run python -m mcp_server
```
It loads the embedding model and reranker **before** the handshake (handshake measured at 7.5 s on an Apple-silicon laptop with models cached, about 70 s on a fresh venv
that downloads them),
then waits for a client on stdin. Logs go to stderr (`[mcp-server] ...`); stdout is the MCP channel.
Every tool call is appended to `data/logs/tool_calls.jsonl` (timestamp, tool, request, response or error, duration).

### Smoke test: the whole chain through MCP
The agent runner starts the real server, discovers both tools and calls them; the step log prints each call
with its arguments, result count and latency.

```bash
uv run python -m agent --demo                      # three sample queries (needs an LLM key from .env)
LLM_PROVIDER=fake uv run python -m agent --demo    # same, offline LLM (no API key; web.search still uses Serper)
uv run python -m agent "family board game under \$30, what is the current price?"
```

A healthy run shows `→ rag.search(...) N results` and, for price or stock questions, `→ web.search(...)` lines
in the `retriever` step. Check `data/logs/tool_calls.jsonl` for the raw requests and responses.

### Call a tool by hand
```python
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    params = StdioServerParameters(command="uv", args=["run", "python", "-m", "mcp_server"], env=dict(os.environ))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            print([t.name for t in (await session.list_tools()).tools])   # ['rag.search', 'web.search']
            r = await session.call_tool("rag.search", {"query": "wooden puzzle for a 6 year old", "top_k": 3})
            print(json.dumps(r.structuredContent, indent=2))
            w = await session.call_tool("web.search", {"query": "Calliope Tsuro price", "max_results": 3})
            print(json.dumps(w.structuredContent, indent=2))

asyncio.run(main())
```
Run it from the repo root with `uv run python <file>`. The server loads `SERPER_API_KEY` from `.env` itself.

### Tests
- `uv run pytest tests/test_components.py -k mcp`: checks that discovery matches the contract. It runs against the
  mock server (`mocks/mcp_server.py`, 12 fake products), so it needs no index or key.
- `uv run doit rag_smoke_test`: tests `rag_search()` directly (not through MCP).
- To point the agent at the mock instead of the real server: `MCP_SERVER_ARGS="-m mocks.mcp_server"`.

## 6. Schema changes
Schemas are shared contracts. To change them, agree with the team first, then regenerate the JSON (see [../../.claude/CLAUDE.md](../../.claude/CLAUDE.md)).

## 7. Decisions, limitations, and known issues
**Decisions**

| Decision | Chosen | Rejected, and why |
|----------|--------|-------------------|
| Transport (#20) | stdio, server started by the client | Streamable HTTP: needs a port, a separate process to launch and keep alive, and auth. There is one local client, so it adds nothing. |
| Tool names (#20) | Keep `rag.search` / `web.search` | Renaming to `rag_search`: not needed, because the LLM never calls tools as functions (section 2). |
| Server API | Low-level `mcp.server.lowlevel.Server` with schemas from `TOOLS` | FastMCP: it builds schemas from function signatures, which could drift from the shared contract. |
| Input validation | The contract's Pydantic model (`validate_input=False`) | MCP's built-in JSON-schema check: it would duplicate the Pydantic check with a different error format. |
| Model loading | Before the MCP handshake | In a background thread: on Windows that hangs the process while stdio reads stdin. The price is a 7.5 s handshake instead of a slow first search. |
| Live price source | Serper `/search` snippets, no page fetch | Scraping store pages: slower, brittle, and against most store terms. `/shopping`: no citable store URL. |
| Allowlist | Retailers and brand stores only | eBay and other marketplaces: resale prices ($2.99 for a $15 game) would be reported as current prices. |

**Measured** (one run, 2026-12-01, 20 random catalog products looked up the way the Retriever does, `"<brand> <short title> price"`):

| Measure | Value |
|---------|-------|
| Server start to tool list (models cached) | 7.5 s |
| `rag.search` through MCP, 10 queries | 68 ms median, 157 ms max |
| `web.search`, not cached | 1.7 s median, 4.2 s max; a cache hit takes 10 ms |
| Lookups with at least one allowed result | 15 / 20 (32 results; 17 from amazon.com) |
| Lookups where a price was parsed | 7 / 20 (11 of 32 results) |
| Results with known availability | 1 / 32 |

**Limitations**
- **Live prices are often missing.** Google's amazon.com snippets carried a price in 0 of 17 results. Prices came
  from walmart.com, target.com, and brand stores. When no price is found, the answer falls back to the 2020
  catalog price and says so.
- **Availability is almost always `unknown`**, because snippets rarely say "in stock". The tool reports only
  what the snippet states.
- **The first dollar amount can be wrong.** A walmart.com result for a party-confetti pack parsed as $633.00,
  probably a bulk-case listing. The `reconcile` node only accepts a price when the listing matches the catalog
  product, but it doesn't check whether the amount makes sense.
- **Duplicate pages.** The same product page can come back several times with different tracking parameters
  (`?srsltid=...`). The server doesn't merge them, and the Retriever removes only exact duplicate URLs.
- **The allowlist is applied after the search.** Serper returns 10 results, and the off-list ones are then
  dropped, so 5 of 20 lookups ended with no results.
- **The cache and rate limiter live in memory**, inside each server process. A restart clears them, and two
  processes (for example the Streamlit app and a ProofAgent run) each get their own 30 calls per minute.
- **No retry.** A failed Serper call returns an error for that lookup. The next request makes a fresh call,
  since errors aren't cached.
- **No automated tests for the `web.search` controls.** The cache expiry, rate-limit window, subdomain
  allowlist and price parsing were checked by hand with an injected clock. The pytest suite checks discovery and
  the server-down path against the mock server, whose `web.search` is fake.
