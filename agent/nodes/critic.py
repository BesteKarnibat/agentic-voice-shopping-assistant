"""Critic node (#47). Owner: Beste. See prompts/critic_system.md.

Two layers feed one CriticVerdict:
1. Code checks (always): citations, phantom sources, prices and ratings in the text, budget, age, excluded
   features, small parts or no age grade for under-3s, the warnings note.
2. LLM review (real providers, when there are products): unsupported claims and the guardrails output check.

Any issue rejects the draft; `revision_count` goes up by one and `feedback` goes back to the Answerer. The graph
stops after MAX_CRITIC_REVISIONS rewrites (agent/graph.py).

Issues about a specific product name its doc_id in parentheses, so the Answerer can drop that product.
"""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, Field

from agent.history import new_message
from agent.llm import invoke_structured
from agent.nodes.answerer import (AGE_NOTE, PRICE_NOTE, PRICE_NOTE_NO_LIVE, SMALL_PARTS_WORDS, SPOKEN_PRICE_NOTE,
                                  SPOKEN_WARNING, WARNING_NOTE, build_table, evidence, needs_warning_note,
                                  select_products)
from agent.prompts import prompt_section, system_prompt_for
from agent.signals import node_details
from config.llm import get_llm_settings
from contracts.state import AgentState, CriticVerdict, log_step

PRICE_RE = re.compile(r"\$\s?(\d+(?:,\d{3})*(?:\.\d{1,2})?)")
RATING_RE = re.compile(r"(\d(?:\.\d)?)\s*(?:-|\s)?(?:out of 5\s*)?stars?\b", re.I)
MARKER_RE = re.compile(r"\[(\d+)\]")


# LLM issues about citation markers are dropped: code checks them exactly. Issues about ages, prices or warnings
# are kept: code checks the products' data, not what a sentence claims about them ("3-5 is above your 3-year-old").
CODE_CHECKED = re.compile(r"\b(citation|cite|marker)s?\b", re.I)


# Saying a fact is missing ("stock status is unknown", "not listed") is not a claim about the product. The LLM
# review flagged these as unsupported even when the evidence field was null or "unknown".
MISSING_INFO = re.compile(r"\b(unknown|not (listed|stated|available|given|shown|mentioned)|isn't (listed|stated)|"
                          r"(does|do|did)( not|n't) (mention|state|say|list)|"
                          r"no (rating|price|age|warning)s? (is |are )?listed|unavailable information)\b", re.I)


class ReviewIssue(BaseModel):
    kind: Literal["unsupported_claim", "safety_issue", "wrong_product", "missed_match", "ignored_request"]
    quote: str = Field("", description="The exact words from the answer or spoken summary that are wrong "
                                       "(empty for missed_match).")
    problem: str = Field(..., description="One sentence: which product ([n]) and what the evidence says instead.")
    doc_id: str | None = Field(None, description="For wrong_product and missed_match: the product's doc_id.")


class CriticReview(BaseModel):
    """LLM output for the Critic."""

    issues: list[ReviewIssue] = Field(default_factory=list, description="Empty if the draft is fine.")


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9$.%+ ]", " ", text.lower()).split())


# Lines the Answerer code appends itself; they are policy text, not claims to check against the evidence.
CODE_NOTES = (WARNING_NOTE, AGE_NOTE, PRICE_NOTE, PRICE_NOTE_NO_LIVE, SPOKEN_PRICE_NOTE, SPOKEN_WARNING)


def filter_review(review: CriticReview, answer: str, spoken: str, known_ids=(), candidate_ids=(), other_requests=(),
                  replied: bool = False) -> tuple[list[str], list[str], list[str], list[dict]]:
    """Keep LLM issues that can be verified: they quote the draft (or name a real candidate) and are not about
    code-checked facts. Returns (unsupported, safety, wrong_product, dropped)."""
    text = _norm(answer + " " + spoken)
    unsupported, safety, wrong, dropped = [], [], [], []
    for issue in review.issues:
        quote = _norm(issue.quote)
        if issue.kind == "ignored_request":  # the user asked for something else and the answer never says so
            if replied:  # the answer opens with the Answerer's reply to them; the claim can't be quoted or checked
                dropped.append({**issue.model_dump(), "why": "the answer opens with a reply to the other requests"})
            elif other_requests:
                unsupported.append(f"The answer ignores what else the user asked for: {issue.problem.strip()} Say "
                                   "briefly that you won't do it, and what they can do instead with this answer.")
            else:
                dropped.append({**issue.model_dump(), "why": "the Answerer listed no other requests"})
        elif issue.kind == "missed_match":  # "nothing matches" was wrong: the Answerer should recommend it
            if issue.doc_id in candidate_ids:
                unsupported.append(f"The answer says nothing matches, but {issue.problem.strip()} ({issue.doc_id}). "
                                   "Recommend it.")
            else:
                dropped.append({**issue.model_dump(), "why": "doc_id is not a candidate"})
        elif issue.kind == "wrong_product":  # not the kind of product asked for: drop it on the rewrite
            if quote and quote in text and issue.doc_id in known_ids:
                wrong.append(f"{issue.problem.strip()} ({issue.doc_id})")
            else:
                dropped.append({**issue.model_dump(), "why": "quote not in the draft or unknown doc_id"})
        elif quote and any(quote in _norm(n) for n in CODE_NOTES):
            dropped.append({**issue.model_dump(), "why": "a line the code adds, not a claim"})
        elif not quote or quote not in text:
            dropped.append({**issue.model_dump(), "why": "quote not found in the draft"})
        elif MISSING_INFO.search(issue.quote):
            dropped.append({**issue.model_dump(), "why": "says information is missing (not a claim)"})
        elif CODE_CHECKED.search(issue.problem):
            dropped.append({**issue.model_dump(), "why": "code-checked fact"})
        else:
            msg = f'"{issue.quote.strip()}": {issue.problem.strip()}'
            (unsupported if issue.kind == "unsupported_claim" else safety).append(msg)
    return unsupported, safety, wrong, dropped


def _money(x: float | None) -> float | None:
    return None if x is None else round(float(x), 2)


def code_checks(state: AgentState) -> dict[str, list[str]]:
    c = state.get("constraints") or {}
    budget, age = c.get("budget_max"), c.get("child_age_years")
    excluded = [e.lower() for e in c.get("exclude_features") or []]
    rows = state.get("comparison_table") or []
    citations = state.get("citations") or []
    answer = state.get("final_answer") or state.get("draft_answer") or ""
    rag_by_id = {p["doc_id"]: p for p in state.get("rag_results") or []}
    reconciled = state.get("reconciled") or []
    web_urls = ({w.get("url") for w in state.get("web_results") or []}
                | {r.get("live_url") for r in reconciled if r.get("live_url")})

    unsupported, missing, violations, safety = [], [], [], []

    # Citations point at retrieved evidence.
    for cit in citations:
        if cit["source_type"] == "private" and cit.get("doc_id") not in rag_by_id:
            unsupported.append(f"Citation {cit['marker']} points at {cit.get('doc_id')}, which was not retrieved.")
        if cit["source_type"] == "web" and cit.get("url") not in web_urls:
            unsupported.append(f"Citation {cit['marker']} points at a URL that no web result returned.")
    valid = {cit["marker"] for cit in citations}
    used = {f"[{n}]" for n in MARKER_RE.findall(answer)}
    for m in sorted(used - valid):
        unsupported.append(f"Marker {m} in the answer has no source.")
    if rows and not used:
        missing.append("The answer text has no citation markers; cite each product fact with its markers.")

    # Every price and rating in the text matches the evidence.
    prices = {_money(v) for r in reconciled for v in (r.get("catalog_price"), r.get("live_price"),
                                                      r.get("chosen_price")) if v is not None}
    prices |= {_money(v) for v in (c.get("budget_min"), c.get("budget_max")) if v is not None}
    # Prices on the live sources the Answerer was offered (results matching no catalog product) are sources too.
    prices |= {_money(w["price"]) for w in answerer_details(state).get("web_sources") or [] if w.get("price") is not None}
    # An amount the user said ("around $30") is theirs, not a product claim.
    prices |= {_money(float(x.replace(",", ""))) for x in PRICE_RE.findall(new_message(state.get("transcript", "")))}
    for raw in PRICE_RE.findall(answer):
        if _money(float(raw.replace(",", ""))) not in prices:
            unsupported.append(f"Price ${raw} in the answer does not match any source.")
    ratings = {round(float(p["rating"]), 1) for p in rag_by_id.values() if p.get("rating") is not None}
    for raw in RATING_RE.findall(answer):
        if round(float(raw), 1) not in ratings:
            unsupported.append(f"Rating {raw} stars in the answer does not match any source.")

    # Constraints and child safety, per recommended product.
    for row in rows:
        tag = f"[{row['rank']}] ({row['doc_id']})"
        p = rag_by_id.get(row["doc_id"], {})
        warnings = " ".join(p.get("safety_warnings") or []).lower()
        if not row.get("citation_markers"):
            missing.append(f"Product {tag} has no citation.")
        if budget is not None and row.get("price") is not None and row["price"] > budget:
            violations.append(f"Product {tag} is ${row['price']:.2f}, budget is ${budget:g}.")
        if age is not None and p.get("min_age_years") is not None and p["min_age_years"] > age:
            safety.append(f"Product {tag} is for ages {p['min_age_years']:g}+, but the child is {age:g}.")
        if age is not None and p.get("max_age_years") and p["max_age_years"] < age:
            violations.append(f"Product {tag} is for ages up to {p['max_age_years']:g}, but the child is {age:g}.")
        if age is not None and age < 3 and p.get("min_age_years") is None:
            safety.append(f"Product {tag} has no age grade, but the child is under 3.")
        if age is not None and age < 3 and any(w in warnings for w in SMALL_PARTS_WORDS):
            safety.append(f"Product {tag} has a small-parts warning, but the child is under 3.")
        text = warnings + " " + (p.get("features_snippet") or "").lower()
        for e in excluded:
            if e in text:
                violations.append(f"Product {tag} lists '{e}', which the user wants to avoid.")

    if needs_warning_note(state, [(None, rag_by_id.get(r["doc_id"], {})) for r in rows]) \
            and WARNING_NOTE.lower() not in answer.lower():
        safety.append(f"The answer is missing the note: '{WARNING_NOTE}'")

    return {"unsupported_claims": unsupported, "missing_citations": missing,
            "constraint_violations": violations, "safety_issues": safety}


def said_no_match(state: AgentState) -> bool:
    """True if the latest Answerer run reported that none of the candidates is what the user asked for."""
    return bool(node_details(state, "answerer").get("no_match"))


from agent.nodes.answerer import router_other_requests  # noqa: E402


def answerer_details(state: AgentState) -> dict:
    return node_details(state, "answerer")


def no_match_candidates(state: AgentState) -> list[dict]:
    """The products the Answerer could have shown, as evidence, when it said nothing matched."""
    if not said_no_match(state):
        return []
    picks, _, _ = select_products(state)
    rows, _ = build_table(picks)
    return evidence(picks, rows, state.get("web_results"))


def llm_review(state: AgentState, candidates: list[dict] | None = None) -> tuple[CriticReview, dict]:
    rag_by_id = {p["doc_id"]: p for p in state.get("rag_results") or []}
    rec_by_id = {r["doc_id"]: r for r in state.get("reconciled") or []}
    rows = state.get("comparison_table") or []
    picks = [(rec_by_id.get(r["doc_id"], {"doc_id": r["doc_id"], "title": r["title"]}),
              rag_by_id.get(r["doc_id"], {})) for r in rows]
    payload = {
        "request": state.get("transcript", ""),
        "constraints": {k: v for k, v in (state.get("constraints") or {}).items() if v not in (None, []) and v is not False},
        "evidence": evidence(picks, rows, state.get("web_results")),
        "answer": state.get("final_answer", ""),
        "spoken_summary": state.get("spoken_summary", ""),
    }
    if candidates:
        payload["candidates"] = candidates
    # Every live source the Answerer was offered (see answerer.web_sources), cited or not: a claim it supports but
    # cites to the wrong marker then gets "cite [n]" feedback, not "no evidence".
    sources = answerer_details(state).get("web_sources") or []
    if sources:
        payload["web_sources"] = sources
    left_out = answerer_details(state).get("left_out")
    if left_out:  # products the code excluded and why; the answer may name them in its "left out" line
        payload["left_out"] = left_out
    if router_other_requests(state):
        payload["other_requests"] = router_other_requests(state)
    system = system_prompt_for("critic_system", guardrails=prompt_section("guardrails"))
    return invoke_structured("critic", CriticReview, system, json.dumps(payload, ensure_ascii=False))


def critic_node(state: AgentState) -> dict:
    issues = code_checks(state)
    meta, errors, reviewed, dropped = {}, [], False, []
    candidates = no_match_candidates(state)
    if (state.get("comparison_table") or state.get("citations") or candidates) \
            and get_llm_settings("critic").provider != "fake":
        try:
            review, meta = llm_review(state, candidates)
            known = {r["doc_id"] for r in state.get("comparison_table") or []}
            unsupported, safety, wrong, dropped = filter_review(
                review, state.get("final_answer") or "", state.get("spoken_summary") or "",
                known_ids=known, candidate_ids={c["doc_id"] for c in candidates},
                other_requests=router_other_requests(state),
                replied=bool(answerer_details(state).get("other_requests_reply")))
            issues["unsupported_claims"] += unsupported
            issues["safety_issues"] += safety
            issues["constraint_violations"] += wrong
            reviewed = True
        except Exception as e:  # noqa: BLE001
            errors.append(f"critic: LLM review failed, used code checks only: {e}")
            meta = {"error": str(e)}

    all_issues = [i for group in issues.values() for i in group]
    approved = not all_issues
    verdict: CriticVerdict = {"approved": approved, **issues,
                              "feedback": "" if approved else "Fix these issues: " + " ".join(all_issues)}
    revision = state.get("revision_count", 0) + (0 if approved else 1)
    summary = ("approved" if approved else f"rejected: {len(all_issues)} issue(s)") \
        + (" (code checks + LLM review)" if reviewed else " (code checks)")
    out = {"critic": verdict, "revision_count": revision,
           **log_step("critic", summary, verdict=verdict, llm_review=reviewed,
                      llm_issues_dropped=dropped, **meta)}
    if errors:
        out["errors"] = errors
    return out
