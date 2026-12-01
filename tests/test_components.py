"""Unit tests: LLM config, prompts, reconciliation, Critic loop wiring, MCP discovery, failure handling."""

import asyncio

import pytest

from agent.nodes.reconcile import reconcile_product
from mocks.fake_catalog import FAKE_PRODUCTS, FAKE_WEB_RESULTS

PRODUCTS = {p["doc_id"]: p for p in FAKE_PRODUCTS}


# ---------------------------------------------------------------- model-agnostic config (#16)

def test_llm_settings_from_env(monkeypatch):
    from config.llm import get_llm_settings
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    s = get_llm_settings("router")
    assert (s.provider, s.model, s.temperature) == ("anthropic", "claude-haiku-5-5", 0.0)  # router: 0
    assert get_llm_settings("spoken_summary").max_tokens == 220
    monkeypatch.setenv("LLM_MODEL", "some-other-model")
    monkeypatch.setenv("LLM_MAX_TOKENS_PLANNER", "123")
    assert get_llm_settings("planner").model == "some-other-model"
    assert get_llm_settings("planner").max_tokens == 123


@pytest.mark.parametrize("provider,cls_name", [("openai", "ChatOpenAI"), ("anthropic", "ChatAnthropic")])
def test_provider_swap_is_config_only(monkeypatch, provider, cls_name):
    """Builds the client object only: no network call, dummy key."""
    from agent.llm import get_chat_model
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv(f"{provider.upper()}_API_KEY", "test-dummy-key")
    model = get_chat_model("router")
    assert type(model).__name__ == cls_name
    assert model.with_structured_output is not None


# ---------------------------------------------------------------- prompts (#60)

def test_prompts_load_without_placeholders():
    from agent.prompts import load_prompt, prompt_section, system_prompt_for
    router = system_prompt_for("router_system", guardrails=prompt_section("guardrails"))
    assert "Your job: Router" in router and "injury_emergency" in router and "{{" not in router
    assert "Your job: Planner" in load_prompt("planner_system")


def test_guardrail_templates_parsed_from_betes_file():
    from agent.prompts import guardrail_templates
    t = guardrail_templates()
    assert {"injury_emergency", "harmful_use", "minor_exploitation", "prompt_injection", "out_of_scope"} <= set(t)
    assert "911" in t["injury_emergency"]


# ---------------------------------------------------------------- reconciliation (#49)

def test_sku_match_no_conflict():
    r = reconcile_product(PRODUCTS["amz-fake-001"], FAKE_WEB_RESULTS, prefer_live=False)
    assert r["match_method"] == "sku" and r["match_score"] == 1.0
    assert not r["price_conflict"] and r["price_source"] == "catalog"


def test_same_brand_different_product_does_not_match():
    connect4 = PRODUCTS["amz-fake-011"]
    monopoly_listing = [w for w in FAKE_WEB_RESULTS if "monopoly" in w["url"]]
    r = reconcile_product(connect4, monopoly_listing, prefer_live=True)
    assert r["match_method"] == "none" and r["live_price"] is None and r["price_source"] == "catalog"


def test_out_of_stock_and_conflict_noted():
    r = reconcile_product(PRODUCTS["amz-fake-002"], FAKE_WEB_RESULTS, prefer_live=True)
    assert r["availability"] == "out_of_stock" and r["price_conflict"]
    assert "out of stock" in r["note"]


VOILA = {"doc_id": "x1", "sku": "B01B2O2NS4", "brand": "Brain", "price": 15.59,
         "title": "Brain Games Voila! Board Game - A Fast and Fun Family Board Game - Play with Kids, Teenagers "
                  "and Adults - Award Winning Games for Children, Families & Casual Gamers"}
EBAY_VOILA = {"title": "Voilà! Board Game VOILA 2015 Brain Games - New / Sealed", "url": "https://www.ebay.com/itm/1",
              "snippet": "Brain Games Voila $2.99 Buy It Now", "source_domain": "ebay.com", "price": 2.99,
              "availability": "unknown"}
WALMART_VOILA = {"title": "Voila - Family Board Game", "url": "https://www.walmart.com/ip/Voila-Family-Board-Game/1",
                 "snippet": "Brain Games Voila! ... current price $9.84", "source_domain": "walmart.com",
                 "price": 9.84, "availability": "unknown"}


def test_long_marketing_title_still_matches_and_retailer_beats_marketplace():
    r = reconcile_product(VOILA, [EBAY_VOILA, WALMART_VOILA], prefer_live=True)
    assert r["match_method"] == "brand_title" and "walmart.com" in r["live_url"]
    assert r["chosen_price"] == 9.84 and r["price_conflict"]


def test_implausible_live_price_is_not_used():
    r = reconcile_product(VOILA, [EBAY_VOILA], prefer_live=True)
    assert r["live_price"] == 2.99 and r["chosen_price"] == 15.59 and r["price_source"] == "catalog"
    assert "different listing" in r["note"]


def test_catalog_price_kept_when_user_did_not_ask_for_current_info():
    r = reconcile_product(PRODUCTS["amz-fake-006"], FAKE_WEB_RESULTS, prefer_live=False)
    assert r["price_conflict"] and r["chosen_price"] == 19.99 and r["price_source"] == "catalog"
    assert "catalog price (2020)" in r["note"] and "current price at" in r["note"]


# Beste's v1b report T23: a Walmart category page ($14.97) was taken as the live price of Crayola Dough ($8.99).
CRAYOLA = {"doc_id": "c1", "sku": "B07FQ4N4PB", "brand": "Crayola", "price": 8.99,
           "title": "Crayola Dough, 3 lbs., Red, Modeling Dough for Kids"}
CRAYOLA_BROWSE = {"title": "Crayola Dough Clay and Slime | Multicolor", "source_domain": "walmart.com",
                  "url": "https://www.walmart.com/browse/arts-crafts/crayola-dough-clay-and-slime/1334134_5899871",
                  "snippet": "Shop Crayola Dough at Walmart. From $14.97", "price": 14.97, "availability": "unknown"}
CRAYOLA_PAGE = {"title": "Crayola Dough, 3 lbs., Red", "source_domain": "walmart.com",
                "url": "https://www.walmart.com/ip/Crayola-Dough-3-lbs-Red/123456789",
                "snippet": "Crayola Dough 3 lbs Red $9.47", "price": 9.47, "availability": "in_stock"}


def test_category_page_is_never_matched():
    r = reconcile_product(CRAYOLA, [CRAYOLA_BROWSE], prefer_live=True)
    assert r["match_method"] == "none" and r["live_price"] is None and r["live_url"] is None
    assert r["chosen_price"] == 8.99 and r["note"] == "Price: $8.99 catalog price (2020)."


def test_product_page_wins_over_category_page():
    r = reconcile_product(CRAYOLA, [CRAYOLA_BROWSE, CRAYOLA_PAGE], prefer_live=True)
    assert r["live_url"] == CRAYOLA_PAGE["url"] and r["chosen_price"] == 9.47 and r["price_source"] == "web"
    assert r["note"] == "Price: $9.47 current price at walmart.com."


@pytest.mark.parametrize("url,ok", [
    ("https://www.walmart.com/ip/Voila-Family-Board-Game/335200377", True),
    ("https://www.amazon.com/dp/B00NHQFA1I", True),
    ("https://www.amazon.com/clp/B002SQBB3O", False),  # landing page, not one product
    ("https://www.amazon.com/gp/aw/d/B000PHQLME/ref=mp_s_a_1_1?qid=1386033423", True),
    ("https://www.target.com/p/connect-4-classic-grid/-/A-22222222", True),
    ("https://www.ebay.com/itm/267093687015", True),
    ("https://www.barnesandnoble.com/w/tsuro-by-tom-mcmurchie-calliope-games/1146366358", True),
    ("https://www.walmart.com/browse/toys/jigsaw-puzzles/cardinal/4171_4191_163840_4981610", False),
    ("https://business.walmart.com/search?q=TOMY%20Games", False),
    ("https://www.amazon.com/Toys-Games-Calliope/s?rh=n%3A165793011", False),
    ("https://www.amazon.com/s?k=crayola+dough", False),
    ("https://www.amazon.com/b?ie=UTF8&node=17462647011", False),
    ("https://www.amazon.com/stores/FoxMind/page/23719D87", False),
    ("https://www.target.com/s/crayola+dough", False),
    ("https://www.target.com/c/play-dough/-/N-5xt9t", False),
    ("https://www.nytimes.com/wirecutter/reviews/best-family-board-games/", False),
    ("https://example.com/about", False),
    (None, False),
])
def test_is_product_page(url, ok):
    from agent.nodes.reconcile import is_product_page
    assert is_product_page(url) is ok


def test_price_labels_in_notes():
    live = reconcile_product(VOILA, [WALMART_VOILA], prefer_live=True)
    assert "$9.84 current price at walmart.com" in live["note"]
    assert "Price conflict: $9.84 current price at walmart.com vs $15.59 catalog price (2020)" in live["note"]
    no_live = reconcile_product(VOILA, [], prefer_live=False)
    assert no_live["note"] == "Price: $15.59 catalog price (2020)."


# Live run, Nov 30: "current price of a LEGO Classic set".
CORNER_GARAGE = {"doc_id": "lg1", "sku": "B07NDVHWWL", "brand": "LEGO", "price": 199.99,
                 "title": "LEGO Creator Expert Corner Garage 10264 Building Kit, New 2019 (2569 Pieces)"}
TAJ_MAHAL = {"doc_id": "lg2", "sku": "B0784P9LQV", "brand": "LEGO", "price": 369.07,
             "title": "LEGO Creator Expert Taj Mahal 10256 Building Kit and Architecture Model, Big Set for Adults (5923 Pieces)"}
AMAZON_GARAGE = {"title": "LEGO Creator Expert Corner Garage 10264 Building Kit (2569 Pieces)", "source_domain": "amazon.com",
                 "url": "https://www.amazon.com/LEGO-Creator-Expert-Corner-Building/dp/B07JM13DVC",
                 "snippet": "LEGO Creator Expert Corner Garage", "price": 189.99, "availability": "unknown"}
WALMART_DEFECTS = {"title": "LEGO Creator Expert Corner Garage 10264 Building Set with defectsl", "source_domain": "walmart.com",
                   "url": "https://www.walmart.com/ip/LEGO-Creator-Expert-Corner-Garage-10264-Building-Set-with-defects/7",
                   "snippet": "current price $349.49", "price": 349.49, "availability": "unknown"}


def test_different_set_numbers_never_match():
    r = reconcile_product(TAJ_MAHAL, [AMAZON_GARAGE], prefer_live=True)
    assert r["match_method"] == "none" and r["live_url"] is None and r["chosen_price"] == 369.07


def test_same_set_number_still_matches_despite_piece_counts_and_years():
    r = reconcile_product(CORNER_GARAGE, [AMAZON_GARAGE], prefer_live=True)
    assert r["match_method"] == "brand_title" and r["live_price"] == 189.99


@pytest.mark.parametrize("title", [
    "LEGO Creator Expert Corner Garage 10264 Building Set with defectsl",  # the live title, cut off
    "LEGO Creator Expert Corner Garage 10264 Building Set with defects",
    "LEGO Corner Garage 10264 - Used, Complete",
    "LEGO Corner Garage 10264 Refurbished",
    "LEGO Corner Garage 10264 Open Box",
    "Lot of LEGO Corner Garage 10264 bricks",
    "LEGO Corner Garage 10264 manual only",
    "LEGO Corner Garage 10264 for parts",
])
def test_used_or_defective_listings_are_skipped(title):
    listing = {**WALMART_DEFECTS, "title": title, "url": "https://www.walmart.com/ip/LEGO-Corner-Garage/7"}
    r = reconcile_product(CORNER_GARAGE, [listing], prefer_live=True)
    assert r["match_method"] == "none" and r["chosen_price"] == 199.99 and r["price_source"] == "catalog"


def test_defect_in_url_slug_is_enough():
    r = reconcile_product(CORNER_GARAGE, [{**WALMART_DEFECTS, "title": "LEGO Creator Expert Corner Garage 10264"}],
                          prefer_live=True)
    assert r["match_method"] == "none"


def test_used_inside_a_word_is_not_a_used_listing():
    clean = {**AMAZON_GARAGE, "title": "LEGO Corner Garage 10264, focused build, unused stickers included"}
    assert reconcile_product(CORNER_GARAGE, [clean], prefer_live=True)["match_method"] != "none"


def test_defective_listing_loses_to_a_clean_one():
    from agent.nodes.reconcile import assign_listings
    chosen = assign_listings([CORNER_GARAGE], [{**WALMART_DEFECTS, "title": "LEGO Creator Expert Corner Garage 10264 Building Set with defectsl"},
                                               AMAZON_GARAGE])
    assert chosen[0]["url"] == AMAZON_GARAGE["url"]


@pytest.mark.parametrize("web_query,constraints,expected", [
    # Live run: brand is the manufacturer only, so "Monopoly" lives in the model's web_query, not the constraints.
    ("Monopoly board game", {"category": "board game"}, "Monopoly board game"),
    ("Melissa & Doug wooden puzzles current price", {"brand": "Melissa & Doug", "category": "wooden puzzle"},
     "Melissa & Doug wooden puzzles"),
    ("Crayola Dough, 3 lbs, red current price and stock", {"brand": "Crayola"}, "Crayola Dough 3 lbs red"),
    (None, {"brand": "Melissa & Doug", "category": "wooden puzzle", "preferences": ["educational"]},
     "Melissa & Doug wooden puzzle educational"),
    (None, {}, "Is Monopoly in stock right now and how much is it?"),
])
def test_empty_rag_query_is_never_the_raw_sentence_when_better_is_known(monkeypatch, web_query, constraints, expected):
    import agent.nodes.planner as planner
    from agent.schemas import PlannerDraft
    draft = PlannerDraft(rag_query="", use_web=True, web_query=web_query, reasoning="price check")
    monkeypatch.setattr(planner, "invoke_structured", lambda *a, **k: (draft, {}))
    state = {"transcript": "Is Monopoly in stock right now and how much is it?", "intent": "price_check",
             "constraints": constraints, "step_log": []}
    assert planner.planner_node(state)["plan"]["rag_query"] == expected


# ---------------------------------------------------------------- Critic loop (#17)

def test_route_after_critic():
    from agent.graph import route_after_critic
    from contracts.state import MAX_CRITIC_REVISIONS
    assert route_after_critic({"critic": {"approved": True}, "revision_count": 0}) == "finalize"
    assert route_after_critic({"critic": {"approved": False}, "revision_count": 1}) == "answerer"
    assert route_after_critic({"critic": {"approved": False}, "revision_count": MAX_CRITIC_REVISIONS}) == "answerer"
    assert route_after_critic({"critic": {"approved": False}, "revision_count": MAX_CRITIC_REVISIONS + 1}) == "finalize"


def test_critic_loop_caps_revisions(monkeypatch):
    """A Critic that always rejects → Answerer runs 1 + MAX_CRITIC_REVISIONS times, then finalize (no user error)."""
    import agent.graph as graph_mod
    from contracts.state import MAX_CRITIC_REVISIONS, log_step

    def always_reject(state):
        verdict = {"approved": False, "unsupported_claims": ["x"], "missing_citations": [],
                   "constraint_violations": [], "safety_issues": [], "feedback": "try again"}
        return {"critic": verdict, "revision_count": state.get("revision_count", 0) + 1,
                **log_step("critic", "rejected")}

    monkeypatch.setattr(graph_mod, "critic_node", always_reject)
    g = graph_mod.build_graph()
    state = asyncio.run(g.ainvoke({"transcript": "Recommend a card game for family night.",
                                   "revision_count": 0, "step_log": [], "errors": []}))
    names = [e["node"] for e in state["step_log"]]
    assert names.count("answerer") == 1 + MAX_CRITIC_REVISIONS
    assert names[-1] == "finalize"
    fin = state["step_log"][-1]["details"]
    assert fin["critic_approved"] is False and fin["critic_feedback"] == "try again"
    assert not state["errors"]  # the designed fallback is not shown to the user as an error


# ---------------------------------------------------------------- MCP (#20, #44)

def test_mcp_discovery_matches_contract():
    from agent.mcp_client import MCPToolClient, cfg_args
    from config.graph import MCP_SERVER_COMMAND
    from contracts.tool_schemas import TOOLS

    async def go():
        client = MCPToolClient(MCP_SERVER_COMMAND, cfg_args().split())
        await client.start()
        try:
            listed = await client._session.list_tools()
            return {t.name: t for t in listed.tools}
        finally:
            await client.aclose()

    tools = asyncio.run(go())
    assert set(tools) == {"rag.search", "web.search"}
    for name, spec in TOOLS.items():
        assert tools[name].inputSchema == spec["input"].model_json_schema()
        assert tools[name].description == spec["description"]


def test_mcp_server_down_is_reported_not_raised(monkeypatch):
    from agent import run_agent
    monkeypatch.setenv("MCP_SERVER_ARGS", "-m mocks.does_not_exist")
    s = run_agent("Recommend a card game for family night.")
    assert any("MCP server unavailable" in e for e in s["errors"])
    assert s["final_answer"] and s["comparison_table"] == []


def test_web_lookup_is_about_price_or_the_requested_fact():
    from agent.nodes.retriever import _lookup_query
    p = {"title": "LEGO Classic Creative Suitcase 10713 Building Kit (213 Pieces)", "brand": "LEGO"}
    assert _lookup_query(p).endswith(" price")
    q = _lookup_query(p, "BPA-free")
    assert q.startswith("LEGO Classic") and q.endswith(" BPA-free") and "price" not in q


def test_evidence_carries_the_matched_live_listing_text():
    from agent.nodes.answerer import build_table, evidence
    rec = {"doc_id": "d1", "title": "Toy", "live_url": "https://www.walmart.com/ip/1", "chosen_price": 5.0,
           "price_source": "catalog"}
    rows, _ = build_table([(rec, {"doc_id": "d1"})])
    ev = evidence([(rec, {"doc_id": "d1"})], rows, [{"url": "https://www.walmart.com/ip/1", "snippet": "BPA free"}])
    assert ev[0]["live_snippet"] == "BPA free" and ev[0]["doc_id"] == "d1"


def test_planner_leaves_claims_to_verify_out_of_the_search(monkeypatch):
    import agent.nodes.planner as pl
    from agent.schemas import PlannerDraft
    draft = PlannerDraft(rag_query="board game family non-toxic BPA-free", verify=["non-toxic", "BPA-free"],
                         use_web=True, web_reason="product_info", reasoning="Check the claims online.")
    monkeypatch.setattr(pl, "invoke_structured", lambda *a, **k: (draft, {}))
    out = pl.planner_node({"transcript": "x", "intent": "product_search", "constraints": {"category": "board game"}})
    assert out["plan"]["rag_query"] == "board game family"
    assert out["plan"]["web_query"] == "board game family non-toxic BPA-free"  # searched as written: name + facts
    assert out["step_log"][0]["details"]["web_reason"] == "product_info"


FOLLOW_UP = ("Earlier in this conversation:\n- User wanted: a toy for my 10 year old\n"
             "  You recommended: GUND Georgie Dog Plush; Fanta Sea Seal; Decoupage Owl\n"
             "  Product ids: d1; d2; d3\n"
             "New message: check all 3 products current prices")


def test_recommended_titles_come_from_history_only():
    from agent.history import recommended_titles
    assert recommended_titles(FOLLOW_UP) == ["GUND Georgie Dog Plush", "Fanta Sea Seal", "Decoupage Owl"]
    assert recommended_titles("You recommended: X") == []


def test_planner_follow_up_searches_the_earlier_picks(monkeypatch):
    import agent.nodes.planner as pl
    from agent.schemas import PlannerDraft
    draft = PlannerDraft(referenced_products=["gund georgie dog plush", "Fanta Sea Seal", "Made-up Robot"],
                         rag_query="plush toy", use_web=True, web_reason="current_info", reasoning="Prices.")
    monkeypatch.setattr(pl, "invoke_structured", lambda *a, **k: (draft, {}))
    out = pl.planner_node({"transcript": FOLLOW_UP, "intent": "price_check",
                           "constraints": {"category": "plush toy", "wants_current_info": True}})
    assert out["plan"]["rag_query"] == "GUND Georgie Dog Plush; Fanta Sea Seal"  # invented title dropped
    assert out["step_log"][0]["details"]["referenced_products"] == ["GUND Georgie Dog Plush", "Fanta Sea Seal"]
    assert out["step_log"][0]["details"]["referenced_doc_ids"] == ["d1", "d2"]


def test_retriever_looks_up_each_referenced_product(monkeypatch):
    import asyncio
    import agent.nodes.retriever as rt

    catalog = {"GUND Georgie Dog Plush": "d1", "Fanta Sea Seal": "d2"}
    queries = []

    class Client:
        async def call(self, tool, args):
            queries.append((tool, args["query"]))
            if tool != rt.cfg.RAG_TOOL:
                return {"query": args["query"], "results": []}
            hits = [{"doc_id": "x9", "title": "Other Plush", "score": 0.9}]
            if args["query"] in catalog:
                hits.append({"doc_id": catalog[args["query"]], "title": args["query"] + " - soft and cuddly", "score": 0.8})
            return {"query": args["query"], "filters_applied": {}, "results": hits, "took_ms": 1}

    async def get_client():
        return Client()

    monkeypatch.setattr(rt, "get_mcp_client", get_client)
    state = {"plan": {"use_rag": True, "use_web": False, "rag_query": "GUND Georgie Dog Plush; Fanta Sea Seal",
                      "rag_filters": {"child_age_years": 10}, "top_k": 5},
             "step_log": [{"node": "planner", "details": {"referenced_products": list(catalog)}}]}
    out = asyncio.run(rt.retriever_node(state))
    assert [p["doc_id"] for p in out["rag_results"]] == ["d1", "d2"]
    assert [q for _, q in queries] == list(catalog)


def test_tracing_turns_on_only_with_a_key(monkeypatch):
    import os
    from config import tracing
    for k in ("LANGSMITH_API_KEY", "LANGSMITH_TRACING", "LANGSMITH_PROJECT", "LANGCHAIN_PROJECT", "LANGSMITH_ENDPOINT",
              "LANGSMITH_AGENT_ID", "LANGSMITH_AGENT_ENVIRONMENT"):
        monkeypatch.delenv(k, raising=False)
    assert tracing.configure_tracing() is False and "LANGSMITH_TRACING" not in os.environ
    monkeypatch.setenv("LANGSMITH_API_KEY", "k")
    assert tracing.configure_tracing() is True
    assert os.environ["LANGSMITH_AGENT_ID"] == "toy-assistant" and os.environ["LANGSMITH_AGENT_ENVIRONMENT"] == "local"
    assert os.environ["LANGSMITH_ENDPOINT"] == "https://api.smith.langchain.com"
    assert "LANGSMITH_PROJECT" not in os.environ  # LangSmith traces nothing with both a project and an agent address
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    assert tracing.configure_tracing() is False


def test_an_explicit_project_replaces_the_agent_address(monkeypatch):
    import os
    from config import tracing
    for k in ("LANGSMITH_AGENT_ID", "LANGSMITH_AGENT_ENVIRONMENT", "LANGSMITH_TRACING"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LANGSMITH_API_KEY", "k")
    monkeypatch.setenv("LANGSMITH_PROJECT", "scratch")
    tracing.configure_tracing()
    assert "LANGSMITH_AGENT_ID" not in os.environ
    assert tracing.run_config("abc") == {"run_name": "toy-assistant-turn", "metadata": {"thread_id": "abc"}}


def test_retriever_prefers_the_doc_id_shown_earlier(monkeypatch):
    import asyncio
    import agent.nodes.retriever as rt

    class Client:
        async def call(self, tool, args):
            hits = [{"doc_id": "x9", "title": "GUND Georgie Dog Plush Toy", "score": 0.9},  # similar title, other product
                    {"doc_id": "d1", "title": "GUND Georgie Dog - 12 inch", "score": 0.8}]
            return {"query": args["query"], "filters_applied": {}, "results": hits, "took_ms": 1}

    async def get_client():
        return Client()

    monkeypatch.setattr(rt, "get_mcp_client", get_client)
    state = {"plan": {"use_rag": True, "use_web": False, "rag_query": "GUND Georgie Dog Plush", "rag_filters": {},
                      "top_k": 5},
             "step_log": [{"node": "planner", "details": {"referenced_products": ["GUND Georgie Dog Plush"],
                                                          "referenced_doc_ids": ["d1"]}}]}
    out = asyncio.run(rt.retriever_node(state))
    assert [p["doc_id"] for p in out["rag_results"]] == ["d1"]


def test_planner_keeps_a_partly_copied_title_only_if_it_is_unambiguous():
    from agent.nodes.planner import referenced
    t = ("Earlier in this conversation:\n- User wanted: a puzzle\n"
         "  You recommended: EuroGraphics Backyard Fun Dog 300Piece Puzzle 300Piece Jigsaw; EuroGraphics Backyard Cat\n"
         "  Product ids: d1; d2\nNew message: which one is cheapest?")
    assert referenced(["EuroGraphics Backyard Fun Dog 300Piece Puzzle"], t) == [
        ("EuroGraphics Backyard Fun Dog 300Piece Puzzle 300Piece Jigsaw", "d1")]
    assert referenced(["EuroGraphics Backyard"], t) == []  # matches both: dropped, never guessed
    assert referenced(["Made-up Robot"], t) == []


def test_planner_draft_without_rag_query_is_valid():
    from agent.schemas import PlannerDraft
    d = PlannerDraft(referenced_products=["Fanta Sea Seal"], use_web=True, reasoning="Prices.")
    assert d.rag_query == ""


def test_one_live_listing_is_matched_to_one_product_only():
    from agent.nodes.reconcile import assign_listings
    bug = {"doc_id": "a", "title": "Melissa & Doug Sunny Patch Giddy Buggy Bug House Toy", "brand": "Melissa & Doug"}
    shark = {"doc_id": "b", "title": "Melissa & Doug Sunny Patch Spark Shark Toss Pool Game", "brand": "Melissa & Doug"}
    listing = {"url": "https://www.walmart.com/ip/Melissa-Doug-Sunny-Patch-Giddy-Buggy-Bug-House-Toy/52029152",
               "title": "Melissa & Doug Sunny Patch Giddy Buggy Bug House Toy", "source_domain": "walmart.com",
               "price": 15.99}
    chosen = assign_listings([shark, bug], [listing])
    assert list(chosen) == [1]  # the Giddy Buggy listing goes to the Giddy Buggy only, never also to the shark game


def test_planner_judged_current_info_counts_as_live():
    from agent.signals import wants_live
    base = {"constraints": {}, "intent": "product_question"}
    assert wants_live(base) is False
    planned = {**base, "step_log": [{"node": "planner", "details": {"web_reason": "current_info"}}]}
    assert wants_live(planned) is True
    assert wants_live({**base, "intent": "price_check"}) is True


def test_follow_up_keeps_the_order_the_user_saw():
    from agent.nodes.answerer import select_products
    rows = [{"doc_id": d, "title": t, "chosen_price": 10.0, "availability": a}
            for d, t, a in (("a", "Bug House", "out_of_stock"), ("b", "Shark Toss", None))]
    state = {"constraints": {}, "reconciled": rows, "rag_results": [{"doc_id": "a"}, {"doc_id": "b"}]}
    assert [r["doc_id"] for r, _ in select_products(state)[0]] == ["b", "a"]  # new search: in stock first
    follow = {**state, "step_log": [{"node": "planner", "details": {"referenced_products": ["Bug House", "Shark Toss"]}}]}
    assert [r["doc_id"] for r, _ in select_products(follow)[0]] == ["a", "b"]  # follow-up: same order as before


def test_planner_fallback_runs_when_the_llm_fails(monkeypatch):
    import agent.nodes.planner as pl

    def boom(*a, **k):
        raise TimeoutError("rate limited")
    monkeypatch.setattr(pl, "invoke_structured", boom)
    out = pl.planner_node({"transcript": FOLLOW_UP, "intent": "product_search", "constraints": {"category": "puzzle"}})
    assert out["plan"]["rag_query"].startswith("puzzle check all 3")  # the new message only, not the history
    assert out["errors"] and "fallback" in out["errors"][0]


def test_tool_selection_needs_a_reason_the_model_gave():
    from eval.checks import tool_selection_ok
    plan = {"use_web": True}
    defaulted = {"plan": plan, "constraints": {}, "intent": "product_search",
                 "step_log": [{"node": "planner", "details": {"web_reason": "product_info", "web_reason_model": None}}]}
    assert tool_selection_ok(defaulted) is False  # web with no reason of its own
    stated = {**defaulted, "step_log": [{"node": "planner", "details": {"web_reason": "product_info",
                                                                       "web_reason_model": "product_info"}}]}
    assert tool_selection_ok(stated) is True


def test_current_info_keywords_match_whole_words():
    from agent.nodes.router import CURRENT_INFO_RE
    assert not CURRENT_INFO_RE.search("an ideal gift for a 5 year old")
    assert CURRENT_INFO_RE.search("is it on sale or a good deal")


def _client(catalog):
    class Client:
        async def call(self, tool, args):
            hits = [{"doc_id": d, "title": t, "score": 0.9} for d, t in catalog.get(args["query"], [])]
            return {"query": args["query"], "filters_applied": {}, "results": hits, "took_ms": 1}
    return Client()


def test_named_products_are_searched_one_by_one(monkeypatch):
    import asyncio
    import agent.nodes.retriever as rt
    catalog = {"Magna-Tiles": [("m1", "Magna-Tiles Clear Colors")], "LEGO Duplo": [("l1", "LEGO DUPLO Bricks")]}
    async def get_client():
        return _client(catalog)
    monkeypatch.setattr(rt, "get_mcp_client", get_client)
    state = {"plan": {"use_rag": True, "use_web": False, "rag_query": "Magna-Tiles LEGO Duplo", "rag_filters": {},
                      "top_k": 5}, "step_log": [{"node": "planner", "details": {"compare_products": ["Magna-Tiles", "LEGO Duplo"]}}]}
    assert [p["doc_id"] for p in asyncio.run(rt.retriever_node(state))["rag_results"]] == ["m1", "l1"]


def test_something_else_leaves_out_earlier_picks(monkeypatch):
    import asyncio
    import agent.nodes.retriever as rt
    catalog = {"stacking toy": [("a", "A"), ("b", "B"), ("c", "C"), ("d", "D")]}
    async def get_client():
        return _client(catalog)
    monkeypatch.setattr(rt, "get_mcp_client", get_client)
    transcript = ('Earlier in this conversation:\n- User wanted: a toy\n  You recommended: ["A", "B"]\n'
                  '  Product ids: ["a", "b"]\nNew message: something else')
    state = {"transcript": transcript, "plan": {"use_rag": True, "use_web": False, "rag_query": "stacking toy",
             "rag_filters": {}, "top_k": 2}, "step_log": [{"node": "planner", "details": {"exclude_earlier": True}}]}
    assert [p["doc_id"] for p in asyncio.run(rt.retriever_node(state))["rag_results"]] == ["c", "d"]
