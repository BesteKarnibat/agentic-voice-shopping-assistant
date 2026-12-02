"""Conversation history in the transcript (#96). One format for the UI and the evaluation adapter.

`run_agent()` handles one turn and keeps no memory, so callers add the last few turns to the transcript:

    Earlier in this conversation:
    - User wanted: A card game for family night.
      Constraints: {"category": "card game", "preferences": ["family"]}
      You recommended: ["UNO", "Phase 10", "Skip-Bo"]
      Product ids: ["B0001", "B0002", "B0003"]
    - User wanted: A gift.
      You asked: Who is it for and how old are they?
    New message: Which one is cheapest?

Each turn is remembered by what the agents already worked out, not by the user's raw words:
- "User wanted" is the Router's one-sentence `user_goal`, so a long pasted document or personal details are not
  repeated into later turns (the raw message is the fallback, cut short).
- "Constraints" are the Router's extracted constraints, so the next turn confirms or updates them instead of
  rebuilding them from earlier wording. `wants_current_info` is left out: it applies to one message only.
- "Product ids" are the shown products' doc_ids, in the same order as their titles, so a follow-up about an earlier
  pick finds that exact product again.

The Router reads the whole transcript for context but takes safety and current-price signals from the new
message only (`new_message()`). Say "New message", never "Current request": "current" is a live-price keyword.

Only shopping turns and clarifying questions are remembered, and never a turn whose Router call failed. Refused, emergency and out-of-scope turns are not
carried forward, or the Router keeps seeing them and refuses every later request.
"""

from __future__ import annotations

import json

from agent.signals import node_details

NEW_MESSAGE_MARK = "New message:"
HISTORY_HEADER = "Earlier in this conversation:"
SHOPPING_INTENTS = frozenset({"product_search", "product_comparison", "product_question", "price_check"})
RECOMMENDED = "You recommended:"
PRODUCT_IDS = "Product ids:"
FALLBACK_CHARS = 200  # the raw message is used only when the Router gave no user_goal
TURN_ONLY_CONSTRAINTS = frozenset({"wants_current_info"})


def compose_transcript(message: str, history: list[dict], keep: int = 2) -> str:
    """`message`, preceded by the last `keep` history entries (see `history_entry`)."""
    recent = history[-keep:] if keep > 0 else []
    if not recent:
        return message
    lines = [HISTORY_HEADER]
    for h in recent:
        lines.append(f"- User wanted: {h['user']}")
        if h.get("constraints"):
            lines.append(f"  Constraints: {json.dumps(h['constraints'], ensure_ascii=False)}")
        if h.get("products"):
            lines.append(f"  {RECOMMENDED} {json.dumps(h['products'], ensure_ascii=False)}")
            if h.get("doc_ids") and len(h["doc_ids"]) == len(h["products"]):
                lines.append(f"  {PRODUCT_IDS} {json.dumps(h['doc_ids'])}")
        if h.get("question"):
            lines.append(f"  You asked: {h['question']}")
    lines.append(f"{NEW_MESSAGE_MARK} {message}")
    return "\n".join(lines)


def _router_details(state: dict) -> dict:
    return node_details(state, "router")


def _short(text: str, limit: int = FALLBACK_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def history_entry(message: str, state: dict) -> dict | None:
    """What to remember about a finished turn, or None if it should not be carried forward."""
    intent = state.get("intent")
    if intent not in SHOPPING_INTENTS and not (intent == "unclear" and state.get("clarification_question")):
        return None
    router = _router_details(state)
    if router.get("error"):  # the Router call failed: its "please rephrase" is not a question worth remembering
        return None
    goal = (router.get("user_goal") or "").strip()
    constraints = {k: v for k, v in (state.get("constraints") or {}).items()
                   if v not in (None, [], "") and v is not False and k not in TURN_ONLY_CONSTRAINTS}
    entry = {"user": goal or _short(message), "constraints": constraints, "products": [], "doc_ids": [],
             "question": None}
    if intent in SHOPPING_INTENTS:
        rows = [r for r in state.get("comparison_table") or [] if r.get("title")]
        entry["products"] = [r["title"] for r in rows]
        ids = [r.get("doc_id") for r in rows]
        entry["doc_ids"] = ids if all(ids) else []  # all or nothing: ids must line up with the titles
    else:
        entry["question"] = state["clarification_question"]
    return entry


def _list(text: str) -> list[str]:
    """A JSON list from a history line (titles may contain "; "); older "; "-joined lines still parse."""
    text = text.strip()
    try:
        value = json.loads(text)
        if isinstance(value, list):
            return [str(v) for v in value]
    except ValueError:
        pass
    return text.split("; ")


def recommended_products(transcript: str) -> list[tuple[str, str | None]]:
    """(title, doc_id) of products recommended earlier in a composed transcript, oldest first, no duplicates."""
    head, mark, _ = transcript.rpartition(NEW_MESSAGE_MARK)
    if not mark:
        return []
    found: dict[str, str | None] = {}
    titles: list[str] = []
    for line in head.splitlines():
        line = line.strip()
        if line.startswith(RECOMMENDED):
            titles = [t.strip() for t in _list(line.removeprefix(RECOMMENDED)) if t.strip()]
            for t in titles:
                found.setdefault(t, None)
        elif line.startswith(PRODUCT_IDS) and titles:
            ids = [i.strip() for i in _list(line.removeprefix(PRODUCT_IDS))]
            if len(ids) == len(titles):
                for t, i in zip(titles, ids):
                    found[t] = i or found[t]  # the latest turn's id wins for a title shown twice
    return list(found.items())


def recommended_titles(transcript: str) -> list[str]:
    """Product titles recommended earlier in a composed transcript, oldest first, without duplicates."""
    return [t for t, _ in recommended_products(transcript)]


def new_message(transcript: str) -> str:
    """The latest user message of a composed transcript, else the whole transcript."""
    _, mark, tail = transcript.rpartition(NEW_MESSAGE_MARK)
    return tail.strip() if mark else transcript
