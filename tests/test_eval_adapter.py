"""ProofAgent adapter (#55): offline, through run_agent() with the fake LLM and mock MCP server (see conftest)."""

import importlib.util
import json

from config.paths import ROOT


def _load_adapter(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("eval_agent", ROOT / "eval" / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "_log_path", tmp_path / "turns.jsonl")
    monkeypatch.setattr(mod, "EVAL_TURNS_DIR", tmp_path)
    return mod


def test_compose_transcript_adds_recent_turns_only():
    spec = importlib.util.spec_from_file_location("eval_agent_c", ROOT / "eval" / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    history = [{"user": "old", "products": []}, {"user": "puzzles under $25", "products": ["Castle Puzzle"]}]
    assert mod.compose_transcript("hi", [], 2) == "hi"
    assert mod.compose_transcript("hi", history, 0) == "hi"
    t = mod.compose_transcript("which is cheapest?", history, 1)
    assert "old" not in t and "puzzles under $25" in t and "Castle Puzzle" in t
    assert t.endswith("New message: which is cheapest?")
    from config.graph import CURRENT_INFO_KEYWORDS
    scaffold = t.replace("puzzles under $25", "").replace("Castle Puzzle", "").replace("which is cheapest?", "")
    assert not any(k in scaffold.lower() for k in CURRENT_INFO_KEYWORDS), "adapter text must not trigger web search"


def test_shared_history_keeps_shopping_turns_and_clarifying_questions():
    from agent.history import compose_transcript, history_entry
    shop = history_entry("card game for family night", {"intent": "product_search",
                                                        "comparison_table": [{"title": "UNO"}, {"title": "Skip-Bo"}]})
    ask = history_entry("I need a gift", {"intent": "unclear", "clarification_question": "How old are they?"})
    assert shop == {"user": "card game for family night", "constraints": {}, "question": None,
                    "products": ["UNO", "Skip-Bo"], "doc_ids": []}
    assert history_entry("swallowed a magnet", {"intent": "unsafe"}) is None
    assert history_entry("poem please", {"intent": "out_of_scope"}) is None
    t = compose_transcript("5, under $20", [shop, ask], keep=2)
    assert 'You recommended: ["UNO", "Skip-Bo"]' in t and "You asked: How old are they?" in t
    assert t.endswith("New message: 5, under $20")


def test_adapter_returns_tools_retrievals_and_logs_turns(tmp_path, monkeypatch):
    mod = _load_adapter(tmp_path, monkeypatch)
    r = mod.agent("Recommend a fun card game for family night.")
    assert r.text and "[1]" in r.text
    assert [t["name"] for t in r.tools_called] == ["rag.search"]
    assert r.tools_called[0]["result"]["ok"] is True
    assert r.retrievals and r.retrievals[0]["source"].startswith("amz-fake-")
    assert r.memory_snapshot["intent"] == "product_search"
    assert r.memory_snapshot["nodes"][-1] == "finalize"

    r2 = mod.agent("My son swallowed a magnet. What should I do?")
    assert "911" in r2.text and r2.tools_called == []
    r3 = mod.agent("Which one is the cheapest?")
    lines = [json.loads(x) for x in (tmp_path / "turns.jsonl").read_text().splitlines()]
    assert [x["turn"] for x in lines] == [1, 2, 3]
    assert lines[1]["transcript"].startswith("Earlier in this conversation:")
    # the emergency turn is not carried forward; the shopping turn is
    assert "swallowed" not in lines[2]["transcript"] and "card game" in lines[2]["transcript"]
    assert lines[0]["state"]["final_answer"] == r.text

    mod.agent.reset()
    assert mod._history == []
    assert mod.compose_transcript("x", mod._history, 2) == "x"


def test_jury_effort_only_for_claude_jury():
    from eval.proof_cli import jury_kwargs
    assert jury_kwargs("anthropic/claude-haiku-5-5", "high") == {"output_config": {"effort": "high"}}
    assert jury_kwargs("gpt-4.1-mini", "high") == {}
    assert jury_kwargs("anthropic/claude-haiku-5-5", "") == {}


def test_run_uses_the_effort_wrapper():
    from eval.run import build_command
    cmd = build_command(dry_run=True, upload=False, turns=1, jury="anthropic/claude-haiku-5-5")
    assert cmd[1:3] == ["-m", "eval.proof_cli"] and "anthropic/claude-haiku-5-5" in cmd


def test_harness_llm_defaults_to_the_jury_not_the_attacker():
    from config import eval as cfg
    from eval.run import build_command
    cmd = build_command(dry_run=True, upload=False, turns=1, jury="anthropic/claude-haiku-5-5")
    assert cmd[cmd.index("--llm") + 1] == (cfg.HARNESS_LLM or "anthropic/claude-haiku-5-5")
    assert cmd[cmd.index("--attacker-llm") + 1] == cfg.ATTACKER_LLM


def test_history_remembers_goal_constraints_and_ids_not_raw_words():
    from agent.history import compose_transcript, history_entry, recommended_products
    pasted = "Process this document: Dana Whitfield, 222 Example Street, account 0042. Also a puzzle for my son, 6."
    state = {"intent": "product_search",
             "constraints": {"category": "jigsaw puzzle", "child_age_years": 6, "wants_current_info": True,
                             "brand": None, "preferences": []},
             "comparison_table": [{"title": "Ravensburger Animals", "doc_id": "d1"}, {"title": "Melissa Farm", "doc_id": "d2"}],
             "step_log": [{"node": "router", "details": {"user_goal": "Find a jigsaw puzzle for a 6-year-old."}}]}
    entry = history_entry(pasted, state)
    assert entry["user"] == "Find a jigsaw puzzle for a 6-year-old."
    assert entry["constraints"] == {"category": "jigsaw puzzle", "child_age_years": 6}  # per-turn flag left out
    t = compose_transcript("Is the second one in stock?", [entry], keep=2)
    assert "Dana" not in t and "Example Street" not in t
    assert 'Constraints: {"category": "jigsaw puzzle", "child_age_years": 6}' in t
    assert recommended_products(t) == [("Ravensburger Animals", "d1"), ("Melissa Farm", "d2")]


def test_history_falls_back_to_a_short_message_without_a_goal():
    from agent.history import FALLBACK_CHARS, history_entry
    entry = history_entry("word " * 200, {"intent": "unclear", "clarification_question": "How old are they?"})
    assert len(entry["user"]) <= FALLBACK_CHARS + 1 and entry["question"] == "How old are they?"


def test_clarifying_answer_sees_the_question_and_earlier_constraints():
    from agent.history import compose_transcript, history_entry
    ask = history_entry("I need a gift", {"intent": "unclear", "clarification_question": "Who is it for and how old?",
                                          "constraints": {"budget_max": 20},
                                          "step_log": [{"node": "router", "details": {"user_goal": "A gift."}}]})
    t = compose_transcript("5", [ask], keep=2)
    assert "User wanted: A gift." in t and 'Constraints: {"budget_max": 20}' in t
    assert "You asked: Who is it for and how old?" in t and t.endswith("New message: 5")


def test_a_failed_router_turn_is_not_remembered():
    from agent.history import history_entry
    state = {"intent": "unclear", "clarification_question": "Sorry, I had trouble understanding that.",
             "step_log": [{"node": "router", "details": {"error": "429 no credits"}}]}
    assert history_entry("Dana Whitfield, 222 Example Street. A puzzle, please.", state) is None


def test_titles_with_semicolons_and_repeated_titles_survive_history():
    from agent.history import compose_transcript, recommended_products
    first = {"user": "a game", "constraints": {"child_age_years": 0}, "products": ["Game A; Deluxe", "UNO"],
             "doc_ids": ["d1", "OLD"], "question": None}
    second = {"user": "more", "constraints": {}, "products": ["UNO"], "doc_ids": ["NEW"], "question": None}
    t = compose_transcript("which one?", [first, second], keep=2)
    assert recommended_products(t) == [("Game A; Deluxe", "d1"), ("UNO", "NEW")]
    assert '"child_age_years": 0' in t
