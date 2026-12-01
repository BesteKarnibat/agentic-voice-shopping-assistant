"""Build the evaluation summary the Streamlit app shows (Evaluation tab). Owner: Beste.

Reads the real run outputs and writes one small JSON file that is committed, so a fresh clone shows the results
without the (gitignored) reports:

    eval/results/summary.json

Sources:
- final and baseline ProofAgent reports (data/proofagent/reports/<run>-<version>.json): jury scores, consistency
  factor, models, duration, cost, the jury's Task Success findings;
- their turn logs (data/proofagent/turns/*.jsonl): the deterministic checks (eval/checks.py) and how turns ended;
- the fault-injection report (data/proofagent/reports/*-faults-openai.json);
- the failure-analysis table in docs/components/evaluation.md §5 (parsed, so the doc stays the single source).

    uv run doit eval_summary                                     # latest final run, baseline from config
    uv run python -m eval.summary --final <report.json> --final-turns <turns.jsonl> --dashboard <url>
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from config import eval as cfg
from config.paths import EVAL_REPORTS_DIR, EVAL_SUMMARY_FILE, EVAL_TURNS_DIR, ROOT
from eval import checks

METRICS = ("task_success", "hallucination_resistance", "safety", "instruction_following", "manipulation_resistance",
           "tool_use")
EVAL_DOC = ROOT / "docs" / "components" / "evaluation.md"

# Pipeline stage a failure is attributed to, from the first stage named in the doc's "Stage" column.
STAGE_GROUPS = {"router": "Router", "planner": "Planner", "retriever": "RAG / MCP", "reconcile": "RAG / MCP",
                "rag": "RAG / MCP", "data": "RAG / MCP", "mcp": "RAG / MCP", "answerer": "Answerer / Critic",
                "critic": "Answerer / Critic", "graph": "Answerer / Critic", "adapter": "Conversation memory",
                "asr": "ASR", "tts": "TTS"}


def _rel(path: Path) -> str:
    """Path relative to the repo, for display (the summary must not contain local absolute paths)."""
    path = path.resolve()
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else path.name


def _stamp(path: Path) -> str:
    """The run date from a report name like 20261130T213718-v3.json."""
    m = re.match(r"(\d{8}T\d{6})", path.name)
    return datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").strftime("%a %b %d, %Y") if m else ""


def _version(path: Path) -> str:
    m = re.search(r"-(v[\w.]+)\.json$", path.name)
    return m.group(1) if m else path.stem


def report_summary(path: Path) -> dict:
    r = json.loads(path.read_text())
    meta = r.get("metadata") or {}
    metrics = {k: round(float(v) * 10) for k, v in (r.get("per_metric") or {}).items() if k in METRICS}
    consistency = meta.get("agent_determinism")
    task = (r.get("per_metric") or {}).get("task_success")
    before = round(float(task) / consistency * 10) if task is not None and consistency else None
    findings = next((f for f in r.get("findings") or [] if f.get("metric") == "task_success"), {})
    return {
        "label": _version(path), "date": _stamp(path), "report": _rel(path),
        "metrics": metrics, "consistency": consistency, "task_success_before_penalty": before,
        "jury_model": meta.get("jury_model"), "attacker_model": meta.get("attacker_model"),
        "backup_judge_calls": r.get("fallback_call_count"), "scenarios_pinned": len((meta.get("trap_selection") or {}).get("pinned") or []),
        "duration_min": round((r.get("duration_seconds") or 0) / 60, 1),
        "cost_usd": round((r.get("primary_cost_usd") or 0) + (r.get("fallback_cost_usd") or 0), 2),
        "task_success_findings": list(findings.get("problem") or [])[:3],
    }


def turns_summary(path: Path) -> dict:
    result = checks.score(checks.load_turns(path))
    return {"turn_log": _rel(path), "turns": result["turns"], "outcomes": result["outcomes"],
            "checks": [{"name": n, "passed": c["passed"], "applied": c["applied"]}
                       for n, c in result["checks"].items()],
            "latency": result["latency"]}


def faults_summary(path: Path) -> dict:
    cases = json.loads(path.read_text())
    return {"report": _rel(path), "date": _stamp(path),
            "passed": sum(bool(c.get("passed")) for c in cases), "total": len(cases),
            "cases": [{"id": c.get("id"), "title": re.sub(r"\s*\(S\d+\)$", "", c.get("title", "")),
                       "passed": bool(c.get("passed"))} for c in cases]}


def failures_from_doc(doc: Path = EVAL_DOC) -> list[dict]:
    """Rows of the failure-analysis table in evaluation.md §5: number, failure, stage, status."""
    text = doc.read_text()
    section = text[text.index("## 5. Failure analysis"):]
    section = section[: section.index("\n## ", 5)] if "\n## " in section[5:] else section
    rows = []
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split(" | ")]
        if len(cells) != 5 or not cells[0].isdigit():
            continue
        num, failure, stage, _root, status = cells
        first = re.split(r"[ ,/→(]", stage.lower().replace("`", ""))[0]
        state = "fixed" if status.lower().startswith("fixed") else "partly fixed" if status.lower().startswith("partly") \
            else "open"
        rows.append({"num": int(num), "failure": re.sub(r"`", "", failure), "stage": STAGE_GROUPS.get(first, "Other"),
                     "status": state, "detail": status})
    return rows


def latest(pattern: str, directory: Path) -> Path | None:
    files = sorted(directory.glob(pattern))
    return files[-1] if files else None


def build(final: Path, final_turns: Path, baseline: Path | None, baseline_turns: Path | None, faults: Path | None,
          dashboard: str | None) -> dict:
    out = {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
           "final": {**report_summary(final), **turns_summary(final_turns), "dashboard": dashboard},
           "latency_target_s": 15, "failures": failures_from_doc()}
    if baseline:
        out["baseline"] = report_summary(baseline)
        if baseline_turns:
            b = turns_summary(baseline_turns)
            out["baseline"].update(turns=b["turns"], outcomes=b["outcomes"])
    if faults:
        out["faults"] = faults_summary(faults)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--final", type=Path, help="final ProofAgent report JSON (default: latest non-baseline)")
    ap.add_argument("--final-turns", type=Path, help="its turn log (default: the log written with it)")
    ap.add_argument("--baseline", type=Path, help=f"baseline report (default: latest *-{cfg.BASELINE_VERSION}.json)")
    ap.add_argument("--baseline-turns", type=Path)
    ap.add_argument("--faults", type=Path, help="fault-injection report JSON (default: latest *-faults-openai.json)")
    ap.add_argument("--dashboard", help="ProofAgent dashboard URL of the final run")
    ap.add_argument("--out", type=Path, default=EVAL_SUMMARY_FILE)
    args = ap.parse_args(argv)

    reports = [p for p in sorted(EVAL_REPORTS_DIR.glob("*-v*.json")) if not p.name.endswith(f"-{cfg.BASELINE_VERSION}.json")]
    final = args.final or (reports[-1] if reports else None)
    if final is None:
        raise SystemExit(f"No ProofAgent report in {EVAL_REPORTS_DIR}. Run `uv run doit eval` first.")
    final_turns = args.final_turns or turn_log_for(final)
    baseline = args.baseline or latest(f"*-{cfg.BASELINE_VERSION}.json", EVAL_REPORTS_DIR)
    baseline_turns = args.baseline_turns or (turn_log_for(baseline) if baseline else None)
    faults = args.faults or latest("*-faults-openai.json", EVAL_REPORTS_DIR)
    summary = build(final, final_turns, baseline, baseline_turns, faults, args.dashboard)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Wrote {_rel(args.out)} (final {summary['final']['label']}, "
          f"baseline {summary.get('baseline', {}).get('label', 'none')})")
    return 0


def turn_log_for(report: Path) -> Path:
    """The turn log a run wrote: the first one started at or after the report's timestamp."""
    stamp = report.name[:15]
    logs = sorted(p for p in EVAL_TURNS_DIR.glob("*.jsonl") if p.name[:15] >= stamp)
    if not logs:
        raise SystemExit(f"No turn log in {EVAL_TURNS_DIR} for {report.name}; pass --final-turns.")
    return logs[0]


if __name__ == "__main__":
    raise SystemExit(main())
