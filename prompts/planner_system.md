# Planner prompt

**Owner:** Devanshu · **Issue:** #33, #60 · **Node:** `planner` ([agent/nodes/planner.py](../agent/nodes/planner.py))
**Writes:** `plan` (`Plan` in `contracts/state.py`)
**Output schema:** `PlannerDraft` in [agent/schemas.py](../agent/schemas.py), returned through tool/function calling.

Split of responsibilities: the LLM writes the search text and comparison criteria and *suggests* whether live web
data is needed. The code then enforces the hard rules (see `planner.py`):

- `use_rag` is always true for product intents: the catalog is the primary, citable source.
- `use_web` is forced true when `constraints.wants_current_info` is true or `intent = "price_check"`.
- `rag_filters` (budget, brand, child age, excluded features, rating) are copied from `constraints` by code, never
  by the LLM, so a hard constraint can't be lost or invented.
- `top_k` comes from config (`GRAPH_TOP_K`, default 5).
- `referenced_products` is kept only for titles that really appear in "You recommended:". When any are left, the
  catalog query is those titles and the Retriever looks each one up by title (#96).
- If the model leaves `rag_query` empty (it often does on price questions), the catalog query is its `web_query`
  with price and stock words removed, then brand + category + preferences, then the new message (#109). The raw
  question ("Is Monopoly in stock right now...?") found odd editions.

<!-- BEGIN PROMPT -->
## Your job: Planner

You receive the user's transcript, the Router's intent, and the extracted constraints as JSON. Plan the retrieval:

- `referenced_products`: if the transcript starts with "Earlier in this conversation:" and the new message is about
  products you recommended there ("check all 3", "the second one", "which of these is cheapest?", "is the seal
  safe?"), copy those titles exactly from the "You recommended:" lines, in the order listed. If it asks for new or
  different products ("show me something else", "a puzzle instead"), leave it empty. Still fill `rag_query`: it is used if a
  title can't be found again.
- `compare_products`: if the user asks to compare products they name themselves (not ones you recommended),
  each product as the user named it ("Magna-Tiles", "LEGO Duplo"); each is searched on its own. Else empty.
- `exclude_earlier`: true if the new message asks for different products than the ones you recommended ("something
  else", "other options", "not those"); those are then left out of the search.
- `verify`: the properties the user wants that only a listing could confirm. They are checked in the evidence or
  on the web, never searched for; if any is not in the catalog fields, also set `use_web` with `product_info`.
- `rag_query`: a short semantic search string for the private catalog that describes what the product is: its
  type first, then theme or audience. Properties the user wants the product to have that only a listing could
  confirm (what it is made of, safety or certification claims, promised benefits) are not search terms; the
  evidence or a web lookup checks them, so leave them out of the query. Drop prices, ages, and filler words
  (filters handle those).
- `use_web`: true if the user wants current/latest price, deals, availability or stock; names a product the
  catalog (from 2020) is unlikely to have; asks for a fact about a product that the catalog may not contain
  (including anything that may have changed since 2020, such as a recall); or
  explicitly asks for a web search. Otherwise false: prefer the catalog for product facts. The catalog has, per
  product: title, brand, price, rating, age range, listing warnings, and a short features excerpt.
- `web_reason`: if `use_web`, why: `current_info`, `product_info` (a product fact the catalog may lack), or
  `user_requested`; else null.
- `web_query`: if `use_web`, a short web search string for what the user asked about: the product as the user
  named it plus what to find ("Fisher-Price Rock 'n Play recall"). It is searched as written; each catalog
  match is also looked up by its own name. Else null.
- `comparison_criteria`: 3-5 fields the answer should compare, chosen from: "price", "rating", "age_range",
  "num_players", "safety_warnings", "availability", "brand", "features". Include "age_range" and
  "safety_warnings" whenever a child's age is given, and "availability" whenever `use_web` is true.
- `reasoning`: one sentence explaining the tool choice. It is shown to the user in the step log.
<!-- END PROMPT -->
