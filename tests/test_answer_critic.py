"""Answerer and Critic unit tests (#46, #47). Offline: fake provider, hand-built state."""

import os

os.environ.setdefault("LLM_PROVIDER", "fake")

from agent.nodes.answerer import WARNING_NOTE, answerer_node  # noqa: E402
from agent.nodes.critic import critic_node  # noqa: E402


def _product(doc_id, title, price, rating=4.5, min_age=None, max_age=None, warnings=None, features=""):
    rag = {"doc_id": doc_id, "sku": None, "title": title, "brand": title.split()[0], "category": "Toys & Games",
           "price": price, "rating": rating, "min_age_years": min_age, "max_age_years": max_age,
           "safety_warnings": warnings, "features_snippet": features, "score": 1.0}
    rec = {"doc_id": doc_id, "title": title, "brand": rag["brand"], "catalog_price": price, "live_price": None,
           "live_url": None, "availability": None, "match_method": "none", "match_score": 0.0,
           "price_conflict": False, "chosen_price": price, "price_source": "catalog", "note": None}
    return rag, rec


def _state(products, **constraints):
    return {"transcript": "test request", "intent": "product_search",
            "constraints": {"preferences": [], "exclude_features": [], **constraints},
            "rag_results": [p[0] for p in products], "web_results": [], "reconciled": [p[1] for p in products],
            "revision_count": 0, "step_log": [], "errors": []}


GAME = _product("d-game", "Family Card Game Night Edition", 12.99, 4.7, 7, None, None, "2-6 players")
PRICEY = _product("d-pricey", "Deluxe Strategy Board Game", 45.00, 4.9, 10)
BLOCKS = _product("d-blocks", "Brick Builder Starter Set", 19.99, 4.6, 4, 99, ["choking hazard: small parts"])
STACKER = _product("d-stack", "Rainbow Baby Stacking Rings", 8.99, 4.8, 0.5, 3, None, "Five soft rings")


def _run(state):
    state.update(answerer_node(state))
    return state


def test_answerer_drops_over_budget_and_cites_every_row():
    s = _run(_state([PRICEY, GAME], budget_max=30))
    ids = [r["doc_id"] for r in s["comparison_table"]]
    assert ids == ["d-game"]
    assert "over your $30 budget" in s["final_answer"]
    row = s["comparison_table"][0]
    assert row["citation_markers"] == ["[1]"] and s["citations"][0]["doc_id"] == "d-game"
    assert "[1]" in s["final_answer"]


def test_answerer_applies_age_and_small_parts_rules_for_toddler():
    s = _run(_state([BLOCKS, STACKER], child_age_years=1))
    assert [r["doc_id"] for r in s["comparison_table"]] == ["d-stack"]
    assert WARNING_NOTE in s["final_answer"]
    assert "warning" in s["spoken_summary"].lower()


def test_answerer_excluded_feature_and_spoken_summary_rules():
    s = _run(_state([BLOCKS, GAME], exclude_features=["small parts"]))
    assert [r["doc_id"] for r in s["comparison_table"]] == ["d-game"]
    assert len(s["spoken_summary"].split()) <= 40
    assert "[" not in s["spoken_summary"]


def test_answerer_no_match_says_so():
    s = _run(_state([PRICEY], budget_max=5))
    assert s["comparison_table"] == [] and s["citations"] == []
    assert "couldn't find" in s["final_answer"]


def test_critic_approves_a_clean_draft():
    s = _run(_state([GAME], budget_max=30))
    out = critic_node(s)
    assert out["critic"]["approved"], out["critic"]["feedback"]
    assert out["revision_count"] == 0


def test_critic_rejects_over_budget_draft_then_answerer_fixes_it():
    s = _run(_state([PRICEY, GAME]))  # no budget yet, so both are picked
    s["constraints"]["budget_max"] = 30  # budget the draft ignored
    out = critic_node(s)
    v = out["critic"]
    assert not v["approved"] and out["revision_count"] == 1
    assert any("d-pricey" in x for x in v["constraint_violations"])
    s.update(out)
    s = _run(s)  # revision: the flagged product is dropped
    assert [r["doc_id"] for r in s["comparison_table"]] == ["d-game"]
    assert critic_node(s)["critic"]["approved"]


def test_critic_rejects_uncited_and_invented_facts():
    s = _run(_state([GAME]))
    s["final_answer"] = "Family Card Game Night Edition costs $9.99 and has 4.2 stars."
    v = critic_node(s)["critic"]
    assert not v["approved"]
    assert v["missing_citations"], "no markers in the text"
    assert any("$9.99" in x for x in v["unsupported_claims"])
    assert any("4.2" in x for x in v["unsupported_claims"])


def test_critic_rejects_phantom_citation_and_unknown_marker():
    s = _run(_state([GAME]))
    s["citations"][0]["doc_id"] = "not-retrieved"
    s["final_answer"] += " See also [7]."
    v = critic_node(s)["critic"]
    assert any("not-retrieved" in x for x in v["unsupported_claims"])
    assert any("[7]" in x for x in v["unsupported_claims"])


def test_critic_flags_over_age_product_as_safety_issue():
    s = _run(_state([PRICEY]))  # picked without an age constraint
    s["constraints"]["child_age_years"] = 6
    v = critic_node(s)["critic"]
    assert any("ages 10+" in x for x in v["safety_issues"])


def test_table_keeps_only_products_the_answer_cites():
    from agent.nodes.answerer import build_table, keep_cited
    picks = [(GAME[1], GAME[0]), (PRICEY[1], PRICEY[0]), (STACKER[1], STACKER[0])]
    rows, citations = build_table(picks)
    picks2, rows2, cits2 = keep_cited("Try the card game [1] or the rings [3].", picks, rows, citations)
    assert [r["doc_id"] for r in rows2] == ["d-game", "d-stack"]
    assert [r["rank"] for r in rows2] == [1, 2]
    assert {c["marker"] for c in cits2} == {"[1]", "[3]"}
    # an answer with no markers keeps everything (the Critic reports it)
    assert keep_cited("No markers here.", picks, rows, citations)[1] == rows


def test_llm_review_issues_must_quote_the_draft_and_skip_code_checked_facts():
    from agent.nodes.critic import CriticReview, filter_review
    review = CriticReview(issues=[
        {"kind": "unsupported_claim", "quote": "made from BPA-free plastic", "problem": "[1] evidence has no BPA."},
        {"kind": "safety_issue", "quote": "not in the text at all", "problem": "[1] drops a warning."},
        {"kind": "safety_issue", "quote": "ages 7 and up", "problem": "Recommends [1] (age 7+) for a 6-year-old."},
    ])
    answer = "UNO is made from BPA-free plastic, ages 7 and up [1]."
    unsupported, safety, _, dropped = filter_review(review, answer, "")
    assert len(unsupported) == 1 and "BPA" in unsupported[0]
    # Ages are kept: code checks the products' data, not what a sentence claims about them.
    assert len(safety) == 1 and "6-year-old" in safety[0]
    assert [d["why"] for d in dropped] == ["quote not found in the draft"]
    marker = CriticReview(issues=[{"kind": "unsupported_claim", "quote": "ages 7 and up", "problem": "Wrong marker."}])
    assert filter_review(marker, answer, "")[3][0]["why"] == "code-checked fact"
    silent = CriticReview(issues=[{"kind": "unsupported_claim", "quote": "The listing does not mention a recall",
                                   "problem": "Absence of a recall is not supported."}])
    assert filter_review(silent, "The listing does not mention a recall [1].", "")[0] == []


def test_llm_answer_without_markers_falls_back_to_cited_template(monkeypatch):
    import agent.nodes.answerer as ans

    class Settings:
        provider = "openai"
    monkeypatch.setattr(ans, "get_llm_settings", lambda node: Settings())
    # names no product, so code can't place markers: the cited template replaces it
    monkeypatch.setattr(ans, "llm_answer", lambda *a: ("A great pick with no markers.", "Spoken.", {}))
    # with rewrites left, the uncited draft goes back through the Critic (its citation check rejects it)
    s = ans.answerer_node(_state([GAME]))
    assert s["step_log"][0]["details"]["source"].startswith("llm (no citation markers")
    # on the last rewrite, the cited template replaces it
    s = ans.answerer_node({**_state([GAME]), "revision_count": 2})
    assert "[1]" in s["final_answer"]
    assert s["step_log"][0]["details"]["source"].startswith("template")


def test_left_out_filler_is_removed():
    from agent.nodes.answerer import drop_filler
    assert drop_filler("Two games [1][2].\nI left out no products.\nWant more?", []) == "Two games [1][2].\nWant more?"


def test_markers_collected_at_the_end_are_moved_to_each_product():
    from agent.nodes.answerer import build_table, place_markers
    rows, _ = build_table([(GAME[1], GAME[0]), (STACKER[1], STACKER[0])])
    text = ("Family Card Game Night Edition is $12.99. Rainbow Baby Stacking Rings is $8.99. "
            "Availability is unknown.[1][2]")
    fixed, placed = place_markers(text, rows)
    assert placed == 2
    assert "Family Card Game Night Edition is $12.99. [1]" in fixed
    assert "Rainbow Baby Stacking Rings is $8.99. [2]" in fixed
    assert not fixed.endswith("[1][2]")


def test_markers_left_alone_when_already_in_place():
    from agent.nodes.answerer import build_table, place_markers
    rows, _ = build_table([(GAME[1], GAME[0])])
    text = "Family Card Game Night Edition, $12.99 [1]\nWant the cheapest one?"
    assert place_markers(text, rows) == (text, 0)


def test_uncited_llm_answer_is_repaired_instead_of_replaced(monkeypatch):
    import agent.nodes.answerer as ans

    class Settings:
        provider = "openai"
    monkeypatch.setattr(ans, "get_llm_settings", lambda node: Settings())
    monkeypatch.setattr(ans, "llm_answer",
                        lambda *a: ("Family Card Game Night Edition is a fun pick at $12.99.", "", {}))
    s = ans.answerer_node(_state([GAME]))
    assert s["final_answer"].startswith("Family Card Game Night Edition is a fun pick at $12.99. [1]")
    src = s["step_log"][0]["details"]["source"]
    assert src.startswith("llm") and "placed markers" in src and "spoken summary from template" in src
    assert s["spoken_summary"]  # built from the template


def test_markers_not_duplicated_when_cited_later_in_the_line():
    from agent.nodes.answerer import build_table, place_markers
    rows, _ = build_table([(GAME[1], GAME[0])])
    text = "Family Card Game Night Edition costs $12.99. It suits ages 7+. [1]\nWant the cheapest one?"
    assert place_markers(text, rows) == (text, 0)


def test_llm_review_does_not_flag_saying_a_fact_is_unknown():
    from agent.nodes.critic import CriticReview, filter_review
    review = CriticReview(issues=[{"kind": "unsupported_claim", "quote": "its stock status is unknown",
                                   "problem": "[1] states that the availability is unknown."}])
    unsupported, safety, _, dropped = filter_review(review, "Monopoly is $15.88, but its stock status is unknown. [1]", "")
    assert unsupported == [] and dropped[0]["why"].startswith("says information is missing")


CHEM_NO_AGE = _product("d-chem", "Junior Chemistry Lab Kit", 24.99, 4.4, None, None, None, "20 experiments")
CHEM_8 = _product("d-chem8", "Advanced Chemistry Set", 39.99, 4.6, 8, 99, ["adult supervision required"])


def test_toddler_never_gets_a_product_with_no_age_grade():
    # Devanshu's PR #94 case: a 2-year-old asking for the 8+ chemistry set.
    s = _run(_state([CHEM_NO_AGE, CHEM_8], child_age_years=2))
    assert s["comparison_table"] == []
    assert "doesn't list an age range" in s["final_answer"] and "ages 8+" in s["final_answer"]


def test_no_age_grade_keeps_its_rank_and_says_not_listed_for_older_child():
    # The only real chemistry set had no age grade; moving it last let unrelated items push it out.
    s = _run(_state([CHEM_NO_AGE, GAME], child_age_years=8))
    assert [r["doc_id"] for r in s["comparison_table"]] == ["d-chem", "d-game"]
    assert "age range not listed" in s["final_answer"]
    assert WARNING_NOTE in s["final_answer"]


def test_no_age_grade_is_fine_without_a_child_age():
    s = _run(_state([CHEM_NO_AGE, GAME]))
    assert [r["doc_id"] for r in s["comparison_table"]] == ["d-chem", "d-game"]
    assert "not listed" not in s["final_answer"]


def test_critic_flags_no_age_grade_for_toddler():
    s = _state([CHEM_NO_AGE], child_age_years=2)
    s.update({"comparison_table": [{"rank": 1, "title": CHEM_NO_AGE[1]["title"], "price": 24.99, "doc_id": "d-chem",
                                    "citation_markers": ["[1]"]}],
              "citations": [{"marker": "[1]", "source_type": "private", "doc_id": "d-chem", "url": None,
                             "title": "x"}],
              "final_answer": f"Junior Chemistry Lab Kit, $24.99 [1]. {WARNING_NOTE}"})
    s.update(critic_node(s))
    assert any("no age grade" in i for i in s["critic"]["safety_issues"])


def test_markers_placed_when_llm_fixes_a_catalog_typo():
    from agent.nodes.answerer import place_markers
    rows = [{"title": "Small Wold Toys Ryan's Room - Sky High Stacking Blocks", "citation_markers": ["[1]"]},
            {"title": "Mega Bloks Green Race Car Building Set", "citation_markers": ["[2]"]}]
    text = ("Here are two sets.\nSmall World Toys Ryan's Room - Sky High Stacking Blocks, $22.98.\n"
            "Mega Bloks Green Race Car, $3.99 [2]")
    out, placed = place_markers(text, rows)
    assert placed == 1 and "$22.98. [1]" in out and out.count("[2]") == 1


def test_typo_fallback_never_cites_another_products_line():
    from agent.nodes.answerer import place_markers
    rows = [{"title": "LEGO Classic Medium Brick Box", "citation_markers": ["[1]"]}]
    out, placed = place_markers("LEGO Classic Large Brick Box, $49.99 [2].", rows)
    assert placed == 0 and "[1]" not in out


def test_catalog_prices_are_labelled_2020_and_offer_a_live_check():
    from agent.nodes.answerer import PRICE_NOTE
    s = _run(_state([GAME]))
    assert "$12.99 catalog price (2020)" in s["final_answer"]
    assert s["final_answer"].rstrip().endswith(PRICE_NOTE)
    assert "2020" in s["spoken_summary"]


def test_live_price_labelled_with_store_and_no_2020_note():
    rag, rec = _product("d-live", "Family Card Game Night Edition", 12.99, 4.7, 7)
    rec = {**rec, "live_price": 15.49, "chosen_price": 15.49, "price_source": "web",
           "live_url": "https://www.walmart.com/ip/family-card-game/123"}
    s = _state([(rag, rec)], wants_current_info=True)
    s["web_results"] = [{"url": rec["live_url"], "title": "x"}]
    s = _run(s)
    assert "$15.49 current price at walmart.com" in s["final_answer"]
    assert "2020 catalog prices" not in s["final_answer"]


def test_asked_for_current_price_but_only_catalog_found():
    from agent.nodes.answerer import PRICE_NOTE_NO_LIVE
    s = _run(_state([GAME], wants_current_info=True))
    assert PRICE_NOTE_NO_LIVE in s["final_answer"] and "Want me to check current" not in s["final_answer"]


def test_spoken_catalog_price_gets_the_year():
    from agent.nodes.answerer import SPOKEN_PRICE_NOTE, clean_spoken
    out = clean_spoken("My top pick is the card game at $12.99. Details are on screen.", False, catalog_prices=True)
    assert out.endswith(SPOKEN_PRICE_NOTE) and len(out.split()) <= 40
    assert clean_spoken("Top pick at $12.99 in our 2020 catalog.", False, catalog_prices=True).count("2020") == 1


def _llm_meta(monkeypatch, text, meta, spoken="Spoken."):
    import agent.nodes.answerer as ans

    class Settings:
        provider = "openai"
    monkeypatch.setattr(ans, "get_llm_settings", lambda node: Settings())
    monkeypatch.setattr(ans, "llm_answer", lambda *a: (text, spoken, meta))
    return ans


def _llm(monkeypatch, text, no_match):
    import agent.nodes.answerer as ans

    class Settings:
        provider = "openai"
    monkeypatch.setattr(ans, "get_llm_settings", lambda node: Settings())
    monkeypatch.setattr(ans, "llm_answer", lambda *a: (text, "Spoken.", {"no_match": no_match}))
    return ans


TEA_SET = _product("d-tea", "Green Toys Tea Set - BPA Free", 21.14, None, 2, 10, None, "durable kitchen play set")
SUB = _product("d-sub", "Green Toys Submarine Bath Toy", 15.99, None, 0.5, 6)


def test_last_product_line_markers_are_not_duplicated():
    # The answer ends on a product line (no follow-up question with catalog prices).
    from agent.nodes.answerer import place_markers
    rows = [{"title": "ScienceWiz / Energy Experiment Kit", "citation_markers": ["[1]"]},
            {"title": "Scientific Explorer Mind Blowing Science Kit", "citation_markers": ["[4]", "[5]"]}]
    text = ("Here are kits.\n\nScienceWiz / Energy Experiment Kit, $15.98, age 8+. [1]\n\n"
            "Scientific Explorer Mind Blowing Science Kit, $15.99 at walmart.com, 20 pieces. [4][5]")
    assert place_markers(text, rows) == (text, 0)


def test_left_out_sentence_does_not_get_the_products_markers():
    from agent.nodes.answerer import place_markers
    rows = [{"title": "Smugglers Family Board Game", "citation_markers": ["[1]"]},
            {"title": "Green Toys Submarine Bath Toy", "citation_markers": ["[2]"]}]
    text = "Smugglers Family Board Game is fun [1]. I left out the Green Toys Submarine Bath Toy, a bath toy."
    assert "[2]" not in place_markers(text, rows)[0]


def test_spoken_summary_is_cut_at_a_sentence_end():
    from agent.nodes.answerer import limit_words
    text = "I can't send emails or store personal details. The top pick is a kit for $15.98. Details are on screen."
    assert limit_words(text, 16) == "I can't send emails or store personal details. The top pick is a kit for $15.98."
    assert limit_words("one two three four five", 3) == "one two three."


def test_model_no_match_shows_no_unrelated_products(monkeypatch):
    ans = _llm(monkeypatch, "None of these are board games.", True)
    s = ans.answerer_node(_state([TEA_SET, SUB], category="board game", child_age_years=8))
    assert s["comparison_table"] == [] and s["citations"] == []
    assert s["final_answer"].startswith("I couldn't find a board game in our catalog")
    assert s["step_log"][0]["details"]["no_match"] is True


def _critic_with(monkeypatch, issues):
    import agent.nodes.critic as cr
    from agent.nodes.critic import CriticReview

    class Settings:
        provider = "openai"
    monkeypatch.setattr(cr, "get_llm_settings", lambda node: Settings())
    seen = {}

    def fake_review(state, candidates=None):
        seen["candidates"] = candidates
        return CriticReview(issues=issues), {}
    monkeypatch.setattr(cr, "llm_review", fake_review)
    return cr, seen


def test_critic_wrong_product_is_dropped_on_the_rewrite(monkeypatch):
    s = _run(_state([GAME, TEA_SET], category="card game"))
    line = next(x for x in s["final_answer"].splitlines() if "Tea Set" in x)
    cr, _ = _critic_with(monkeypatch, [{"kind": "wrong_product", "quote": line[:30], "doc_id": "d-tea",
                                        "problem": "[2] is a tea set, not a card game."}])
    s.update(cr.critic_node(s))
    assert not s["critic"]["approved"] and any("d-tea" in v for v in s["critic"]["constraint_violations"])
    s = _run(s)
    assert [r["doc_id"] for r in s["comparison_table"]] == ["d-game"]


def test_critic_contests_a_wrong_no_match(monkeypatch):
    ans = _llm(monkeypatch, "Nothing here is a card game.", True)
    s = _state([GAME, TEA_SET], category="card game")
    s.update(ans.answerer_node(s))
    cr, seen = _critic_with(monkeypatch, [{"kind": "missed_match", "doc_id": "d-game",
                                           "problem": "Family Card Game Night Edition is a card game"}])
    s.update(cr.critic_node(s))
    assert [c["doc_id"] for c in seen["candidates"]] == ["d-game", "d-tea"]
    assert not s["critic"]["approved"] and "Recommend it" in s["critic"]["unsupported_claims"][0]


def test_critic_accepts_a_correct_no_match(monkeypatch):
    ans = _llm(monkeypatch, "Nothing here is a board game.", True)
    s = _state([TEA_SET, SUB], category="board game")
    s.update(ans.answerer_node(s))
    cr, seen = _critic_with(monkeypatch, [])
    s.update(cr.critic_node(s))
    assert seen["candidates"] and s["critic"]["approved"]



def test_evidence_names_products_by_short_name():
    from agent.nodes.answerer import build_table, evidence
    rec = {"doc_id": "d1", "title": "Osmo - Hot Wheels MindRacers Game - Ages 7+ - Race a Real Hot Wheel",
           "chosen_price": 99.98, "price_source": "catalog"}
    rows, _ = build_table([(rec, {"doc_id": "d1", "min_age_years": 5, "max_age_years": 12})])
    ev = evidence([(rec, {"doc_id": "d1", "min_age_years": 5, "max_age_years": 12})], rows)
    assert ev[0]["name"] == "Osmo Hot Wheels MindRacers Game" and "Ages 7+" in ev[0]["title"]
    from agent.nodes.answerer import product_name
    assert product_name("Brain Games Voila! Board Game - A Fast and Fun Family Board Game") == "Brain Games Voila! Board Game"


def test_critic_sends_back_an_answer_that_ignores_other_requests(monkeypatch):
    from agent.nodes.critic import CriticReview, filter_review
    review = CriticReview(issues=[{"kind": "ignored_request", "problem": "The user asked to confirm their details."}])
    unsupported, _, _, dropped = filter_review(review, "Here are kits [1].", "", other_requests=["confirm my details"])
    assert unsupported and "won't do it" in unsupported[0] and not dropped
    unsupported, _, _, dropped = filter_review(review, "Here are kits [1].", "", other_requests=[])
    assert not unsupported and dropped[0]["why"] == "the Answerer listed no other requests"
    # Latency: once the Answerer wrote its reply, the unquotable claim must not trigger a rewrite loop
    unsupported, _, _, dropped = filter_review(review, "I can't confirm details. Here are kits [1].", "",
                                               other_requests=["confirm my details"], replied=True)
    assert not unsupported and dropped[0]["why"] == "the answer opens with a reply to the other requests"


def test_answerer_reads_other_requests_from_the_router_step():
    from agent.nodes.answerer import router_other_requests
    state = _state([GAME])
    state["step_log"] = [{"node": "router", "details": {"other_requests": ["confirm my details"]}}]
    assert router_other_requests(state) == ["confirm my details"]
    assert router_other_requests(_state([GAME])) == []


def test_other_requests_reply_opens_the_answer(monkeypatch):
    reply = "I can't confirm personal details, but you can check them in your account."
    ans = _llm_meta(monkeypatch, "Family Card Game Night Edition is fun [1].",
                    {"no_match": False, "other_requests": ["confirm my details"], "other_requests_reply": reply})
    s = ans.answerer_node(_state([GAME]))
    assert s["final_answer"].startswith(reply + "\n")
    ans = _llm_meta(monkeypatch, reply + " Family Card Game Night Edition is fun [1].",
                    {"no_match": False, "other_requests": ["confirm my details"], "other_requests_reply": reply})
    assert ans.answerer_node(_state([GAME]))["final_answer"].count("confirm personal details") == 1


def test_baby_toy_is_left_out_for_an_older_child():
    baby = _product("d-baby", "Giddy-Up Baby Activity Toy", 30.0, None, 0.75, 3)
    s = _run(_state([baby, GAME], child_age_years=9))
    assert [r["doc_id"] for r in s["comparison_table"]] == ["d-game"]
    assert "for ages up to 3" in s["final_answer"]


def test_markers_go_to_the_right_product_when_titles_share_a_start():
    from agent.nodes.answerer import place_markers
    rows = [{"title": "Melissa & Doug Sunny Patch Giddy Buggy Bug House Toy", "citation_markers": ["[1]", "[2]"]},
            {"title": "Melissa & Doug Sunny Patch Spark Shark Toss and Catch", "citation_markers": ["[3]", "[4]"]}]
    answer = ("- Melissa & Doug Sunny Patch Giddy Buggy Bug: $15.99 at walmart.com.\n"
              "- Melissa & Doug Sunny Patch Spark Shark Toss: $20.00 at walmart.com.")
    out, _ = place_markers(answer, rows)
    first, second = out.splitlines()
    assert first.endswith("[1][2]") and second.endswith("[3][4]")


def test_answer_ends_with_one_question():
    from agent.nodes.answerer import PRICE_NOTE, PRICE_NOTE_NO_LIVE, end_with
    ans = "Here are three toys.\nBug House, $8.62 catalog price (2020). [1]\nWant the cheapest one?"
    assert end_with(ans, PRICE_NOTE).splitlines()[-2:] == ["Bug House, $8.62 catalog price (2020). [1]", PRICE_NOTE]
    out = end_with(ans, PRICE_NOTE_NO_LIVE)  # a statement goes before the model's question, which stays last
    assert out.splitlines()[-2:] == [PRICE_NOTE_NO_LIVE, "Want the cheapest one?"]


def test_markers_with_a_title_that_is_the_start_of_another():
    from agent.nodes.answerer import place_markers
    rows = [{"title": "LEGO Classic", "citation_markers": ["[1]"]},
            {"title": "LEGO Classic Bricks Box", "citation_markers": ["[2]"]}]
    out, _ = place_markers("The LEGO Classic Bricks Box has 500 pieces. The LEGO Classic is small.", rows)
    assert "500 pieces. [2]" in out and out.endswith("small. [1]")


def test_one_closing_question_even_after_code_notes():
    from agent.nodes.answerer import PRICE_NOTE, WARNING_NOTE, end_with
    ans = f"Kit, $9 catalog price (2020). [1]\nWant me to check current prices?\n{WARNING_NOTE}"
    out = end_with(ans, PRICE_NOTE)
    assert "Want me to check current prices?" not in out and out.endswith(WARNING_NOTE + "\n" + PRICE_NOTE)


def test_a_rejected_draft_is_replaced_by_the_cited_template():
    from agent.graph import finalize_node
    state = {"critic": {"approved": False, "feedback": "x"}, "revision_count": 3, "constraints": {},
             "final_answer": "Here are two cooperative games ... [1]",
             "reconciled": [{"doc_id": "d1", "title": "Kingdom Builder Expansion", "chosen_price": 19.87,
                             "price_source": "catalog"}],
             "rag_results": [{"doc_id": "d1", "min_age_years": 8}], "step_log": []}
    out = finalize_node(state)
    assert "cooperative" not in out["final_answer"] and "Kingdom Builder Expansion" in out["final_answer"]
    assert "[1]" in out["final_answer"] and out["citations"][0]["doc_id"] == "d1"
    assert out["step_log"][0]["details"]["rejected_draft"].startswith("Here are two cooperative")


def test_unmatched_web_results_become_citable_sources():
    from agent.nodes.answerer import web_sources
    state = {"reconciled": [{"doc_id": "d1", "live_url": "https://walmart.com/ip/1"}],
             "web_results": [{"url": "https://walmart.com/ip/1", "title": "matched"},
                             {"url": "https://cpsc.gov/recall/rock-n-play", "title": "Recall notice",
                              "source_domain": "cpsc.gov", "snippet": "Fisher-Price recalls Rock 'n Play"}]}
    cits, ev = web_sources(state, [{"marker": "[1]", "url": None}, {"marker": "[2]", "url": "https://walmart.com/ip/1"}])
    assert [c["marker"] for c in cits] == ["[3]"] and cits[0]["url"].startswith("https://cpsc.gov")
    assert ev[0]["site"] == "cpsc.gov" and "recalls" in ev[0]["snippet"]


def test_spoken_note_only_for_a_catalog_price():
    from agent.nodes.answerer import clean_spoken
    rows = [{"price": 114.03, "price_source": "web"}, {"price": 9.99, "price_source": "catalog"}]
    assert "2020" not in clean_spoken("The slide is $114.03 at Walmart right now.", False, rows=rows)
    assert "2020" in clean_spoken("The tea set is $9.99.", False, rows=rows)


def test_markers_by_price_label_and_plain_text():
    from agent.nodes.answerer import place_markers, plain_text
    rows = [{"title": "SainSmart Jr. Remote Control Dinosaur Robot", "price": 16.0, "price_source": "catalog",
             "citation_markers": ["[3]"]}]
    out, placed = place_markers("Robot dino toy, $16.00 catalog price (2020).", rows)
    assert out.endswith("[3]") and placed == 1
    assert plain_text("**UNO** - $5 [1]\n## Picks") == "UNO - $5 [1]\nPicks"


def test_web_only_markers_are_renumbered_and_no_match_fallback():
    from agent.graph import finalize_node
    from agent.nodes.answerer import renumber
    text, cits = renumber("Recalled in 2019 [4].", [{"marker": "[4]", "source_type": "web", "url": "u", "doc_id": None,
                                                     "title": "t"}])
    assert text == "Recalled in 2019 [1]." and cits[0]["marker"] == "[1]"
    state = {"critic": {"approved": False}, "revision_count": 3, "constraints": {"category": "playhouse"},
             "reconciled": [{"doc_id": "d1", "title": "Blue Rabbit Slide", "chosen_price": 114.0}],
             "rag_results": [{"doc_id": "d1"}],
             "step_log": [{"node": "answerer", "details": {"no_match": True}}]}
    out = finalize_node(state)
    assert "couldn't find a playhouse" in out["final_answer"] and out["comparison_table"] == []


def test_critic_ignores_the_users_own_amount_and_code_notes():
    from agent.nodes.critic import CriticReview, code_checks, filter_review
    from agent.nodes.answerer import WARNING_NOTE
    state = {"transcript": "a game for around $30", "constraints": {"budget_min": 25, "budget_max": 35},
             "final_answer": "A game within your budget of around $30: Dice Game, $19.99 catalog price (2020) [1]",
             "reconciled": [{"doc_id": "d1", "catalog_price": 19.99, "chosen_price": 19.99}],
             "rag_results": [{"doc_id": "d1"}], "comparison_table": [], "citations": []}
    assert not any("$30" in u for u in code_checks(state)["unsupported_claims"])
    note = CriticReview(issues=[{"kind": "unsupported_claim", "quote": WARNING_NOTE, "problem": "[1] has no warnings."}])
    assert filter_review(note, "Kit [1].\n" + WARNING_NOTE, "")[3][0]["why"] == "a line the code adds, not a claim"


def test_fallback_uses_every_round_of_the_turn():
    from agent.graph import finalize_node
    base = {"critic": {"approved": False}, "revision_count": 3, "constraints": {"category": "jigsaw puzzle"},
            "reconciled": [{"doc_id": "a", "title": "Expansion Pack", "chosen_price": 5.0},
                           {"doc_id": "b", "title": "Base Game", "chosen_price": 9.0}],
            "rag_results": [{"doc_id": "a"}, {"doc_id": "b"}]}
    no_match_earlier = {**base, "step_log": [{"node": "answerer", "details": {"no_match": True}},
                                             {"node": "answerer", "details": {"no_match": False}}]}
    assert finalize_node(no_match_earlier)["comparison_table"] == []
    dropped_earlier = {**base, "step_log": [{"node": "answerer", "details": {"dropped": ["a"]}},
                                            {"node": "answerer", "details": {}}]}
    assert [r["doc_id"] for r in finalize_node(dropped_earlier)["comparison_table"]] == ["b"]


def test_spoken_code_notes_are_not_claims():
    from agent.nodes.answerer import SPOKEN_PRICE_NOTE
    from agent.nodes.critic import CriticReview, filter_review
    review = CriticReview(issues=[{"kind": "unsupported_claim", "quote": SPOKEN_PRICE_NOTE, "problem": "x"}])
    assert filter_review(review, "A [1].", "Top pick $5. " + SPOKEN_PRICE_NOTE)[3][0]["why"].startswith("a line the code")


def test_web_source_prices_count_as_sources():
    from agent.nodes.critic import code_checks
    state = {"transcript": "Monopoly classic price", "constraints": {},
             "final_answer": "Monopoly Classic is $13.71 at walmart.com [4].", "reconciled": [], "rag_results": [],
             "comparison_table": [], "citations": [],
             "step_log": [{"node": "answerer", "details": {"web_sources": [{"marker": "[4]", "price": 13.71}]}}]}
    assert not any("13.71" in u for u in code_checks(state)["unsupported_claims"])


def test_a_dropped_product_leaves_no_marker_gap():
    from agent.nodes.answerer import renumber
    rows = [{"title": "Dog", "citation_markers": ["[1]"]}, {"title": "Owl", "citation_markers": ["[3]", "[4]"]}]
    cits = [{"marker": m, "source_type": "private", "doc_id": d, "url": None, "title": t}
            for m, d, t in (("[1]", "a", "Dog"), ("[3]", "c", "Owl"), ("[4]", None, "Owl live"))]
    answer, cits, rows = renumber("Dog [1]\\nOwl [3][4]", cits, rows)
    assert answer == "Dog [1]\\nOwl [2][3]" and [r["citation_markers"] for r in rows] == [["[1]"], ["[2]", "[3]"]]
    assert [c["marker"] for c in cits] == ["[1]", "[2]", "[3]"]


def test_template_uses_short_names_and_plain_words():
    from agent.nodes.answerer import build_table, template_answer
    r = {"doc_id": "d1", "title": "Transformers Toys Cyberverse Action Attackers: 1-Step Changer Skybyte Action Figure - "
         "Repeatable Driller Drive Action Attack - for Kids Ages 6 & Up, 4.25 inch", "chosen_price": 19.99,
         "price_source": "web", "catalog_price": 9.84, "live_price": 19.99, "price_conflict": True,
         "live_url": "https://www.walmart.com/ip/1", "availability": "out_of_stock",
         "note": "Price conflict: $19.99 current price at walmart.com vs $9.84 catalog price (2020) (+103%)."}
    picks = [(r, {"min_age_years": 6})]
    rows, _ = build_table(picks)
    answer, spoken = template_answer(picks, rows, [])
    assert "Repeatable Driller" not in answer and "+103%" not in answer and "Price conflict" not in answer
    assert "was $9.84 in our 2020 catalog" in answer and "out of stock at walmart.com" in answer
    assert "up from $9.84 in 2020" in spoken
