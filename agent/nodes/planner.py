"""Planner node (#33): pick rag.search / web.search and build the plan.

Prompts: system.md + planner_system.md. Filters and the web trigger are enforced in code.
"""

from __future__ import annotations

import json
import re

from agent.history import new_message, recommended_products
from agent.llm import invoke_structured
from agent.prompts import system_prompt_for
from agent.schemas import PlannerDraft
from config.graph import DEFAULT_TOP_K
from contracts.state import AgentState, Plan, log_step


def rag_filters_from(constraints: dict) -> dict:
    """Constraints → RagSearchInput filters. Free-text category goes in the query instead."""
    filters = {
        "min_price": constraints.get("budget_min"),
        "max_price": constraints.get("budget_max"),
        "brand": constraints.get("brand"),
        "min_rating": constraints.get("min_rating"),
        "child_age_years": constraints.get("child_age_years"),
        "exclude_features": constraints.get("exclude_features") or None,
    }
    return {k: v for k, v in filters.items() if v is not None}


# Words about price or stock, not about what the product is.
_LIVE_WORDS_RE = re.compile(r"\b(current(ly)?|latest|prices?|costs?|how much|in stock|stock|availab\w*|right now|"
                            r"today|deals?|on sale)\b", re.I)


def fallback_query(constraints: dict, transcript: str, web_query: str | None = None) -> str:
    """Catalog query when the model left rag_query empty (it often does on price questions).

    1. The model's own web_query without price/stock words: it keeps the product's name ("Monopoly board game").
       Brand is the manufacturer only, so "Monopoly" is not in the constraints.
    2. Brand + category + preferences.
    3. The new message, as before.
    The raw sentence ("Is Monopoly in stock right now and how much is it?") finds odd editions.
    """
    from_web = " ".join(_LIVE_WORDS_RE.sub(" ", web_query or "").replace(",", " ").split())
    from_web = re.sub(r"^(and|or)\s+|\s+(and|or)$", "", from_web, flags=re.I).strip()
    parts = [constraints.get("brand"), constraints.get("category"), *(constraints.get("preferences") or [])]
    return from_web or " ".join(p for p in parts if p) or new_message(transcript)


def _norm_title(title: str) -> str:
    return " ".join(title.lower().split())


def referenced(draft_titles: list[str], transcript: str) -> list[tuple[str, str | None]]:
    """The model's picks that really are earlier recommendations: (exact title, doc_id) from the transcript.

    Long listing titles are often copied only in part, so a pick also counts when it is the start of exactly one
    earlier title (or that title is the start of it). Anything else is dropped, so a title can't be invented."""
    known = recommended_products(transcript)
    picked: list[tuple[str, str | None]] = []
    for draft in draft_titles:
        d = _norm_title(draft)
        if not d:
            continue
        exact = [k for k in known if _norm_title(k[0]) == d]
        partial = [k for k in known if _norm_title(k[0]).startswith(d) or d.startswith(_norm_title(k[0]))]
        match = exact or (partial if len(partial) == 1 else [])
        if match and match[0] not in picked:
            picked.append(match[0])
    return picked


def planner_node(state: AgentState) -> dict:
    transcript = state.get("transcript", "")
    intent = state.get("intent", "product_search")
    constraints = state.get("constraints") or {}
    user = json.dumps({"transcript": transcript, "intent": intent, "constraints": constraints}, indent=2)
    errors: list[str] = []
    meta: dict = {}
    try:
        draft, meta = invoke_structured("planner", PlannerDraft, system_prompt_for("planner_system"), user,
                                        fake_input={"transcript": transcript, "intent": intent,
                                                    "constraints": constraints})
    except Exception as e:  # noqa: BLE001
        errors.append(f"planner: LLM call failed, using fallback plan: {e}")
        draft = PlannerDraft(rag_query=" ".join(filter(None, [constraints.get("category"),
                                                              new_message(transcript)]))[:200],
                             use_web=False, comparison_criteria=["price", "rating"],
                             reasoning="Fallback plan (planner LLM failed): catalog search on the transcript.")

    # #96: a follow-up about earlier picks ("check all 3", "is the second one in stock?") looks those exact
    # products up again (the Retriever runs one rag.search per title) instead of searching for new ones.
    picked = referenced(draft.referenced_products, transcript)
    refs = [t for t, _ in picked]
    ref_ids = [i for _, i in picked]
    rag_query = "; ".join(refs) if refs else (draft.rag_query.strip() or fallback_query(constraints, transcript, draft.web_query))
    for claim in draft.verify:  # the model's own list of things to confirm, not search for
        rag_query = " ".join(rag_query.replace(claim, " ").split()) or rag_query
    if not refs and constraints.get("category") and constraints["category"].lower() not in rag_query.lower():
        rag_query = f"{constraints['category']} {rag_query}"
    forced_web = bool(constraints.get("wants_current_info")) or intent == "price_check"
    use_web = draft.use_web or forced_web
    # A product fact the catalog may lack wins over a price lookup: those results carry prices too.
    web_reason = (("product_info" if draft.web_reason == "product_info" else "current_info") if forced_web
                  else draft.web_reason or "product_info") if use_web else None
    reasoning = draft.reasoning
    if forced_web and not draft.use_web:
        reasoning += " (web.search added: the user asked for current price/availability.)"
    if refs:
        reasoning += f" (Looking up {len(refs)} product(s) recommended earlier.)"
    criteria = list(dict.fromkeys(draft.comparison_criteria or ["price", "rating"]))
    if use_web and "availability" not in criteria:
        criteria.append("availability")

    plan: Plan = {
        "use_rag": True,
        "use_web": use_web,
        "rag_query": rag_query,
        "rag_filters": rag_filters_from(constraints),
        "web_query": (draft.web_query or (f"{rag_query} price" if web_reason == "current_info"
                                          else f"{rag_query} {' '.join(draft.verify)}".strip())) if use_web else None,
        "comparison_criteria": criteria,
        "top_k": DEFAULT_TOP_K,
        "reasoning": reasoning,
    }
    tools = "rag.search + web.search" if use_web else "rag.search only"
    # agent/signals.py reads web_reason, referenced_products and referenced_doc_ids from this log entry.
    out = {"plan": plan, **log_step("planner", f"{tools}: {reasoning}", plan=plan, web_reason=web_reason,
                                    web_reason_model=draft.web_reason if use_web else None,
                                    verify=draft.verify, referenced_products=refs,
                                    compare_products=[] if refs else draft.compare_products,
                                    exclude_earlier=bool(draft.exclude_earlier and not refs),
                                    referenced_doc_ids=ref_ids, **meta)}
    if errors:
        out["errors"] = errors
    return out
