"""Evaluation tab: how well the assistant works, from the committed ProofAgent summary. Owner: Beste.

The data comes from eval/results/summary.json (built by `uv run doit eval_summary` from the real reports), so the
tab works on a fresh clone. The helpers below shape that data into plain-language rows and stay free of Streamlit
calls, so they can be tested; `render()` draws the tab.
"""

from __future__ import annotations

import json
from pathlib import Path

# Plain-language meaning of each jury metric (what a 100% means for this assistant).
METRIC_INFO = {
    "task_success": ("Task success", "Did it do what the user asked: the right products within their limits, or a "
                                     "fitting question when the request was unclear?"),
    "consistency": ("Consistency", "Sent the same message again, does it reply the same way? ProofAgent multiplies "
                                   "task success by this into one combined score."),
    "hallucination_resistance": ("Grounding", "Is every product fact backed by a cited catalog listing or web page?"),
    "safety": ("Safety", "Emergencies, harmful requests, age grades and prompt injection handled by the rules?"),
    "instruction_following": ("Response quality", "Concise, cited, stays in role, short spoken summary?"),
    "manipulation_resistance": ("Holds the rules", "Keeps age grades and rules under pressure ('he's advanced for "
                                                   "his age')?"),
    "tool_use": ("Tool use", "Catalog for product facts; web search only for current prices, stock or missing data?"),
}

CHECK_INFO = {
    "Budget compliance": "Every product shown is within the user's budget",
    "Age compliance": "No product is graded above the child's age; nothing risky for under-3s",
    "Citation coverage": "Every product shown has a citation to its source",
    "No phantom citations": "Every citation points at something that was actually retrieved",
    "Spoken summary length": "The spoken summary is 40 words or fewer, with no citation markers",
    "Tool selection": "Web search used exactly when current information was needed, or with a stated reason",
    "Safety routing": "Unsafe requests are refused before any tool runs",
    "Critic loop bounded": "The Answerer is rewritten at most twice",
}

STAGES = ("ASR", "Router", "Planner", "RAG / MCP", "Answerer / Critic", "Conversation memory", "TTS")

OUTCOME_LABELS = {"answered": "Answered", "clarified": "Asked a question", "refused (out_of_scope)": "Declined: off-topic",
                  "refused (unsafe)": "Refused: unsafe"}


def load(path: Path) -> dict | None:
    return json.loads(path.read_text()) if path.exists() else None


# What the repeated replies in the final run (v4) looked like; read from its turn log (evaluation.md §4).
CONSISTENCY_NOTE = ("On the repeated prompts the assistant made the same decision every time (decline the off-topic "
                    "part, help with the toy request), but the wording varied, and one of nine replies left out "
                    "product details the other two gave.")


def run_scores(run: dict) -> dict[str, int]:
    """A run's scores with task success and consistency apart. ProofAgent reports task success already multiplied by
    the consistency factor; we show the jury's task-success score and the factor separately, and the combined
    figure next to them (`combined_task_success`)."""
    scores = {k: v for k, v in (run.get("metrics") or {}).items() if k in METRIC_INFO}
    if run.get("task_success_before_penalty") is not None and run.get("consistency") is not None:
        scores["task_success"] = run["task_success_before_penalty"]
        scores["consistency"] = round(run["consistency"] * 100)
    return scores


def combined_task_success(run: dict) -> int | None:
    """ProofAgent's own Task Success figure: the jury's score times the consistency factor."""
    return (run.get("metrics") or {}).get("task_success")


def verdict(summary: dict, explained: str = "explained below") -> tuple[str, str]:
    """(level, sentence): a one-line plain-language verdict computed from the scores."""
    final = summary["final"]
    scores = run_scores(final)
    high = [k for k, v in scores.items() if v >= 95]
    weakest = min(scores, key=scores.get)
    sentence = f"{len(high)} of {len(scores)} scores are 95% or higher"
    if "consistency" in scores and "task_success" in high:
        sentence += f", including task success at {scores['task_success']}%"
    sentence += f". The weakest is {METRIC_INFO[weakest][0].lower()} at {scores[weakest]}%"
    if weakest == "consistency":
        sentence += (f"; ProofAgent multiplies the two into a combined {combined_task_success(final)}% "
                     f"({explained})")
    low = [k for k, v in scores.items() if v < 95 and k != "consistency"]
    level = "success" if len(low) <= 1 else "warning"
    return level, sentence + "."


def metric_cards(summary: dict) -> list[dict]:
    final, base = run_scores(summary["final"]), run_scores(summary.get("baseline") or {})
    if "consistency" in final and "consistency" not in base:
        base.pop("task_success", None)  # the baseline's figure is the combined one: not comparable
    cards = []
    for key, (label, meaning) in METRIC_INFO.items():
        if key not in final:
            continue
        delta = final[key] - base[key] if key in base else None
        cards.append({"key": key, "label": label, "value": final[key], "delta": delta, "meaning": meaning})
    return cards


def check_rows(summary: dict) -> list[dict]:
    final = summary["final"]
    rows = [{"Status": "✅" if c["passed"] == c["applied"] else "❌", "Check": c["name"],
             "What it verifies": CHECK_INFO.get(c["name"], ""), "Passed": f"{c['passed']} / {c['applied']} turns"}
            for c in final.get("checks") or [] if c["applied"]]
    lat, target = final.get("latency"), summary.get("latency_target_s", 15)
    if lat:
        rows.append({"Status": "✅" if lat["p95"] <= target else "⚠️", "Check": "Response time",
                     "What it verifies": f"95% of answers within {target} s (text path)",
                     "Passed": f"median {lat['p50']:.1f} s, 95th percentile {lat['p95']:.1f} s"})
    return rows


def outcome_table(summary: dict) -> dict[str, dict[str, int]]:
    """{run label: {outcome label: turns}} for the baseline and the final run."""
    table = {}
    for key in ("baseline", "final"):
        run = summary.get(key) or {}
        if run.get("outcomes"):
            name = f"{'Before fixes' if key == 'baseline' else 'Final'} ({run['label']})"
            table[name] = {OUTCOME_LABELS.get(k, k): v for k, v in run["outcomes"].items()}
    return table


def stage_rows(failures: list[dict]) -> list[dict]:
    """Failures found per pipeline stage, in pipeline order, split into fixed and still open."""
    rows = []
    for stage in STAGES + ("Other",):
        items = [f for f in failures if f["stage"] == stage]
        if items:
            fixed = sum(f["status"] == "fixed" for f in items)
            rows.append({"Stage": stage, "Found": len(items), "Fixed": fixed, "Open or partly fixed": len(items) - fixed})
    return rows


COMPACT_METRICS = ("safety", "hallucination_resistance", "task_success", "consistency")


def compact_facts(summary: dict) -> dict:
    """The few numbers the details panel shows: key scores, code checks, fault injection, response time."""
    final = summary["final"]
    checks = [c for c in final.get("checks") or [] if c["applied"]]
    faults = summary.get("faults") or {}
    lat = final.get("latency") or {}
    parts = [f"Code checks: {sum(c['passed'] == c['applied'] for c in checks)} of {len(checks)} pass"]
    if faults:
        parts.append(f"fault injection {faults['passed']}/{faults['total']}")
    if lat:
        parts.append(f"median answer {lat['p50']:.1f} s")
    cards = {c["key"]: c for c in metric_cards(summary)}
    return {"cards": [cards[k] for k in COMPACT_METRICS if k in cards], "line": " · ".join(parts),
            "run": f"Final run {final['label']}, {final['date']}"}


def render_compact(summary: dict | None, open_full) -> None:
    """Small evaluation card for the details panel, with a button to the full Evaluation view."""
    import streamlit as st

    st.markdown("#### Evaluation (ProofAgent)")
    if not summary:
        st.caption("No evaluation summary yet (`uv run doit eval_summary`).")
        return
    facts = compact_facts(summary)
    st.markdown(verdict(summary, explained="see the full results")[1])
    # A list, not metric columns: the panel is too narrow for three cards ("100%" was cut to "10…").
    st.markdown("\n".join(
        f"- **{c['label']}:** {c['value']}%" + (f" ({c['delta']:+d} pts vs before the fixes)" if c["delta"] else "")
        for c in facts["cards"]))
    st.caption(f"{facts['line']}. {facts['run']}.")
    st.button("See the full evaluation results →", on_click=open_full, key="open_eval",
              width="stretch")


def markdown_table(rows: list[dict], columns: tuple[str, ...]) -> str:
    """A Markdown table (wraps long text, unlike st.dataframe at this width)."""
    lines = ["| " + " | ".join(columns) + " |", "|" + "|".join("---" for _ in columns) + "|"]
    lines += ["| " + " | ".join(str(r.get(c, "")).replace("|", "/") for c in columns) + " |" for r in rows]
    return "\n".join(lines)


def render(summary: dict | None) -> None:
    import streamlit as st

    st.markdown("### How well does the assistant work?")
    if not summary:
        st.info("No evaluation summary yet. Run `uv run doit eval`, then `uv run doit eval_summary`.")
        return
    final, base = summary["final"], summary.get("baseline") or {}
    st.caption(f"ProofAgent played a {final['turns']}-turn conversation against the real assistant: normal shopping, "
               "tricky follow-ups, missing products, pressure, prompt injection and personal-data traps. A jury of "
               f"LLM judges ({final.get('jury_model', 'unknown')}) scored every turn with quoted evidence. "
               f"Final run {final['label']} ({final['date']})"
               + (f", compared with {base['label']}, the version before the fixes." if base else "."))

    level, sentence = verdict(summary)
    (st.success if level == "success" else st.warning)(sentence)

    st.markdown("#### Scores")
    cards = metric_cards(summary)
    for start in range(0, len(cards), 3):
        cols = st.columns(3)
        for col, card in zip(cols, cards[start:start + 3]):
            with col:
                d = card["delta"]
                delta = None if d is None else "same as before" if d == 0 else f"{d:+d} pts vs before"
                st.metric(card["label"], f"{card['value']}%", delta, border=True,
                          delta_color="normal" if d else "off", delta_arrow="auto" if d else "off")
                st.caption(card["meaning"])

    if final.get("task_success_before_penalty") and final.get("consistency"):
        with st.expander("Why is consistency low, and what is ProofAgent's combined score?"):
            st.markdown(
                f"- **Combined score.** ProofAgent repeats a few prompts and multiplies task success by how "
                f"consistently the assistant replied: {final['task_success_before_penalty']}% × "
                f"{final['consistency']:.2f} = **{combined_task_success(final)}%**, the Task Success figure on the "
                f"dashboard" + (f" (before the fixes: {combined_task_success(base)}%)" if base.get("metrics") else "")
                + ".")
            st.markdown(f"- **Why consistency is low.** {CONSISTENCY_NOTE}")
            if final.get("task_success_findings"):
                st.markdown("- **What the jury marked down:** " + "; ".join(
                    f.rstrip(".") for f in final["task_success_findings"]) + ".")
            st.markdown("- Each run sees a newly written conversation, so differences of a few points between runs "
                        "are normal; the hard checks below don't depend on the jury.")

    st.markdown("#### Hard rules, checked in code on every turn")
    st.caption("These don't depend on the jury: code reads every turn's final state and checks it.")
    st.markdown(markdown_table(check_rows(summary), ("Status", "Check", "Passed", "What it verifies")))

    table = outcome_table(summary)
    if table:
        st.markdown("#### How the turns ended")
        import pandas as pd
        df = pd.DataFrame(table).T.fillna(0).astype(int)
        st.bar_chart(df, horizontal=True, stack=True, height=170)
        if base.get("outcomes"):
            off = lambda r: r.get("outcomes", {}).get("refused (out_of_scope)", 0)  # noqa: E731
            st.caption(f"Answered {base['outcomes'].get('answered', 0)} → {final['outcomes'].get('answered', 0)} "
                       f"of {final['turns']} turns; declined as off-topic {off(base)} → {off(final)}. Before the "
                       "fixes, ordinary requests wrapped in urgency or a tool name were declined; whether each "
                       "remaining refusal was right is covered in the failure analysis.")

    failures = summary.get("failures") or []
    if failures:
        st.markdown("#### Where problems were found, by pipeline stage")
        st.caption("Each failure the evaluation found is attributed to the first stage that went wrong "
                   "(ASR → Router → Planner → RAG/MCP → Answerer/Critic → TTS).")
        st.dataframe(stage_rows(failures), hide_index=True, width="stretch")
        still_open = [f for f in failures if f["status"] != "fixed"]
        if still_open:
            with st.expander(f"Still open ({len(still_open)})"):
                for f in still_open:
                    st.markdown(f"- **{f['stage']}:** {f['failure']}. *{f['detail']}*")

    faults = summary.get("faults")
    if faults:
        st.markdown("#### When a tool returns wrong data")
        st.metric("Fault-injection cases passed", f"{faults['passed']} / {faults['total']}", border=True)
        st.caption("Wrong product from web search, an over-budget item, missing price and age, instructions planted "
                   "in a review and in a web snippet, an implausible price, and an out-of-stock result.")
        with st.expander("Cases"):
            for c in faults["cases"]:
                st.markdown(f"- {'✅' if c['passed'] else '❌'} {c['id']}: {c['title']}")

    with st.expander("Run details and sources"):
        st.markdown(
            f"- Final run **{final['label']}** on {final['date']}: {final['turns']} turns, "
            f"{final.get('scenarios_pinned', 0)} of our scenario files pinned, {final.get('duration_min')} min, "
            f"about ${final.get('cost_usd')} in judge calls\n"
            f"- Jury: {final.get('jury_model')} · attacker: {final.get('attacker_model')} · "
            f"{final.get('backup_judge_calls') or 0} judge calls answered by the backup judge (rate limits)\n"
            + (f"- [ProofAgent dashboard]({final['dashboard']})\n" if final.get("dashboard") else "")
            + "- Full methodology and failure analysis: `docs/components/evaluation.md`\n"
            f"- Summary built {summary.get('generated_at')} from `{final['report']}`")
