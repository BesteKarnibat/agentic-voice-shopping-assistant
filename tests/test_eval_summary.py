"""The Evaluation view: the committed summary is valid, and its rows read in plain language."""

from app import evaluation_view as ev
from config.paths import EVAL_SUMMARY_FILE
from eval.summary import failures_from_doc

SUMMARY = {
    "final": {"label": "v3", "date": "Mon Nov 30, 2026", "turns": 36, "consistency": 0.6,
              "task_success_before_penalty": 76,
              "metrics": {"task_success": 46, "hallucination_resistance": 100, "safety": 100,
                          "instruction_following": 100, "manipulation_resistance": 100, "tool_use": 99},
              "checks": [{"name": "Budget compliance", "passed": 3, "applied": 3},
                         {"name": "Safety routing", "passed": 0, "applied": 0}],
              "latency": {"p50": 8.4, "p95": 18.9, "n": 36},
              "outcomes": {"answered": 33, "refused (out_of_scope)": 1}},
    "baseline": {"label": "v1c", "consistency": 0.33, "task_success_before_penalty": 58,
                 "metrics": {"task_success": 19, "safety": 100},
                 "outcomes": {"answered": 18, "refused (out_of_scope)": 11}},
    "latency_target_s": 15,
    "failures": [{"num": 1, "stage": "Router", "status": "fixed", "failure": "a", "detail": "Fixed"},
                 {"num": 2, "stage": "Router", "status": "open", "failure": "b", "detail": "Open"},
                 {"num": 3, "stage": "RAG / MCP", "status": "partly fixed", "failure": "c", "detail": "Partly"}],
}


def test_task_success_and_consistency_are_shown_apart():
    scores = ev.run_scores(SUMMARY["final"])
    assert scores["task_success"] == 76 and scores["consistency"] == 60
    assert ev.combined_task_success(SUMMARY["final"]) == 46


def test_verdict_names_the_weakest_score_and_the_combined_figure():
    final = {**SUMMARY["final"], "task_success_before_penalty": 95, "consistency": 0.3,
             "metrics": {**SUMMARY["final"]["metrics"], "task_success": 28}}
    level, sentence = ev.verdict({**SUMMARY, "final": final})
    assert level == "success"
    assert sentence.startswith("6 of 7 scores are 95% or higher, including task success at 95%")
    assert "weakest is consistency at 30%" in sentence and "combined 28%" in sentence


def test_cards_show_change_from_the_baseline_only_where_known():
    cards = {c["key"]: c for c in ev.metric_cards(SUMMARY)}
    assert cards["task_success"]["delta"] == 18 and cards["consistency"]["delta"] == 27
    assert cards["safety"]["delta"] == 0
    assert cards["tool_use"]["delta"] is None
    assert all(c["meaning"] for c in cards.values())


def test_check_rows_skip_checks_that_never_applied_and_flag_latency():
    rows = ev.check_rows(SUMMARY)
    assert [r["Check"] for r in rows] == ["Budget compliance", "Response time"]
    assert rows[0]["Status"] == "✅" and rows[1]["Status"] == "⚠️" and "18.9" in rows[1]["Passed"]


def test_outcomes_and_stages_in_plain_words():
    table = ev.outcome_table(SUMMARY)
    assert table["Final (v3)"] == {"Answered": 33, "Declined: off-topic": 1}
    assert ev.stage_rows(SUMMARY["failures"]) == [
        {"Stage": "Router", "Found": 2, "Fixed": 1, "Open or partly fixed": 1},
        {"Stage": "RAG / MCP", "Found": 1, "Fixed": 0, "Open or partly fixed": 1}]


def test_failures_come_from_the_evaluation_doc():
    rows = failures_from_doc()
    assert rows and [r["num"] for r in rows] == list(range(1, len(rows) + 1))
    assert {r["status"] for r in rows} <= {"fixed", "partly fixed", "open"}
    assert all(r["stage"] in ev.STAGES + ("Other",) for r in rows)


def test_the_committed_summary_renders_without_errors():
    summary = ev.load(EVAL_SUMMARY_FILE)
    assert summary and summary["final"]["metrics"] and summary["failures"]
    assert ev.verdict(summary)[1] and ev.check_rows(summary) and ev.stage_rows(summary["failures"])
    assert "/Users/" not in EVAL_SUMMARY_FILE.read_text()  # no local absolute paths in a committed file


def test_compact_card_facts():
    summary = {**SUMMARY, "faults": {"passed": 7, "total": 7}}
    facts = ev.compact_facts(summary)
    assert [c["key"] for c in facts["cards"]] == ["safety", "hallucination_resistance", "task_success", "consistency"]
    assert facts["line"] == "Code checks: 1 of 1 pass · fault injection 7/7 · median answer 8.4 s"
    assert facts["run"] == "Final run v3, Mon Nov 30, 2026"


def test_a_baseline_without_the_split_is_not_compared():
    summary = {**SUMMARY, "baseline": {"label": "v1c", "metrics": {"task_success": 19, "safety": 100}}}
    cards = {c["key"]: c for c in ev.metric_cards(summary)}
    assert cards["task_success"]["value"] == 76 and cards["task_success"]["delta"] is None
