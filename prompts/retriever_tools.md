# Retriever tool-use policy

**Owner:** Devanshu · **Issue:** #44, #49, #60 · **Nodes:** `retriever` ([agent/nodes/retriever.py](../agent/nodes/retriever.py)),
`reconcile` ([agent/nodes/reconcile.py](../agent/nodes/reconcile.py))
**Tools:** `rag.search`, `web.search` (MCP, stdio) · **Writes:** `rag_results`, `web_results`, `reconciled`, `errors`

**No LLM prompt is sent by these nodes.** The Retriever executes the Planner's `plan` deterministically through the
MCP client, so the tool calls are reproducible and every call is logged. This file discloses that policy (the
assignment asks for "tool-call instructions"); the LLM-side tool decisions are in [planner_system.md](planner_system.md).

Why deterministic: the Planner has already chosen the tools and arguments with an LLM. Letting a second LLM re-decide
the calls would add latency, cost, and a new failure point without new information. It also avoids the dotted tool
name issue (#20): `rag.search` / `web.search` are called by their MCP names and never exposed as LLM function names.

## Policy

1. **Earlier picks by `doc_id`.** If the Planner logged `referenced_products` (a follow-up such as "which one is
   cheapest?"), call `rag.search` once per title and keep the hit with the same `doc_id` the user saw before (the
   title is the fallback). The order of the earlier answer is kept.
2. **Named products one by one.** If the Planner logged two or more `compare_products`, call `rag.search` once per
   name, so one product can't crowd out the other.
3. **Otherwise catalog first.** Call `rag.search` with `RagSearchInput(query=plan.rag_query, top_k=plan.top_k,
   **plan.rag_filters)`. With `exclude_earlier`, products shown earlier are dropped from the results.
4. **Live lookups.** If `plan.use_web`, call `web.search` with `plan.web_query` as written, plus one lookup per top
   catalog product: `"<brand> <short title> price"` for current price or stock, or `"<brand> <short title> <facts to
   verify>"` when `web_reason` is `product_info`. Up to `GRAPH_WEB_LOOKUPS` (3) products, 1 for a question about one
   product, or one per referenced product for a follow-up.
5. **Fallback when catalog data is missing.** If `rag.search` returns 0 products and the plan did not use the web,
   call `web.search` once with `plan.web_query` (or `plan.rag_query`) and log the reason.
6. **Failures never crash the graph.** A tool error or timeout is appended to `errors` and logged; the graph
   continues with whatever results it has.
7. **Logging.** Each call goes into the step log: tool, arguments, result count, latency, error.

The Planner's decisions (`referenced_products`, `referenced_doc_ids`, `compare_products`, `exclude_earlier`,
`web_reason`, `verify`) reach the Retriever through the Planner's step-log details, read with
[agent/signals.py](../agent/signals.py).

## Reconciliation (node `reconcile`)

Only product pages are matched. A web result whose URL looks like a search, category, store or review page
(for example Walmart `/browse/`, Amazon `/s?`, `/b?node=`, `/stores/` and `/clp/`) is ignored and listed in the step
log, because it has no single product's price. The patterns are `NON_PRODUCT_URL_PATTERNS` and
`PRODUCT_URL_PATTERNS` in [config/graph.py](../config/graph.py).

Matching is one-to-one: all product and listing pairs are scored, the best pairs are taken first, and each listing is
given to at most one catalog product.

| Order | `match_method` | Rule |
|-------|----------------|------|
| 1 | `sku` | The catalog SKU/ASIN appears in the web result's URL, title, or snippet. |
| 2 | `brand_title` | Brand appears in the web title/snippet and at least `BRAND_TITLE_THRESHOLD` (0.4) of the distinctive catalog-title words are in the web title. |
| 3 | `similarity` | At least `TITLE_MATCH_THRESHOLD` (0.6) of the distinctive catalog-title words are in the web title. |
| 4 | `none` | No live match. |

Ties go to retailers over resale marketplaces (`MARKETPLACE_DOMAINS`) and to listings that show a price.

Two listings are never matched, before any of the rules above (#109):

- **Used or incomplete listings:** the title or URL says defect, used, refurbished, open box, for parts, lot of, or
  manual only (`NOT_NEW_LISTING_PATTERNS`). A "Corner Garage ... with defects" listing at $349 once replaced the
  $199.99 catalog price.
- **Different set numbers:** both titles contain 4-6 digit numbers and none are shared (Taj Mahal 10256 vs Corner
  Garage 10264). Years like 2019 are ignored, and one shared number is enough, so piece counts don't block a match.
  An exact SKU match still wins.

- **Conflict:** `price_conflict = true` when both prices exist and differ by more than `PRICE_CONFLICT_THRESHOLD` (10%).
- **Implausible live price:** outside 0.4x to 2.5x of the catalog price (`PLAUSIBLE_PRICE_RATIO`) it is treated as a
  different listing (used, bundle, accessory) and not used, and it is not a conflict.
- **Chosen price:** the live price when the user asked for current info (or the catalog has no price); otherwise the
  catalog price. `price_source` records which one.
- **Labels in `note`:** "Price: $8.99 catalog price (2020)." or "Price: $9.47 current price at walmart.com.", plus the
  conflict ("Price conflict: ... vs ...") and out-of-stock notes. The Answerer repeats these labels.
- Thresholds live in [config/graph.py](../config/graph.py).
