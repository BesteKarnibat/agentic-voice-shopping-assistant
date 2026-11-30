"""Conversation history in the transcript (#96). One format for the UI and the evaluation adapter.

`run_agent()` handles one turn and keeps no memory, so callers add the last few turns to the transcript:

    Earlier in this conversation:
    - User said: Recommend a card game for family night.
      You recommended: UNO; Phase 10; Skip-Bo
    - User said: I need a gift.
      You asked: Who is it for and how old are they?
    New message: Which one is cheapest?

The Router reads the whole transcript for context but takes safety and current-price signals from the new
message only (`new_message()`). Say "New message", never "Current request": "current" is a live-price keyword.

Only shopping turns and clarifying questions are remembered. Refused, emergency and out-of-scope turns are not
carried forward, or the Router keeps seeing them and refuses every later request.
"""

from __future__ import annotations

NEW_MESSAGE_MARK = "New message:"
HISTORY_HEADER = "Earlier in this conversation:"
SHOPPING_INTENTS = frozenset({"product_search", "product_comparison", "product_question", "price_check"})


def compose_transcript(message: str, history: list[dict], keep: int = 2) -> str:
    """`message`, preceded by the last `keep` history entries (see `history_entry`)."""
    recent = history[-keep:] if keep > 0 else []
    if not recent:
        return message
    lines = [HISTORY_HEADER]
    for h in recent:
        lines.append(f"- User said: {h['user']}")
        if h.get("products"):
            lines.append(f"  You recommended: {'; '.join(h['products'])}")
        if h.get("question"):
            lines.append(f"  You asked: {h['question']}")
    lines.append(f"{NEW_MESSAGE_MARK} {message}")
    return "\n".join(lines)


def history_entry(message: str, state: dict) -> dict | None:
    """What to remember about a finished turn, or None if it should not be carried forward."""
    intent = state.get("intent")
    if intent in SHOPPING_INTENTS:
        return {"user": message, "question": None,
                "products": [r["title"] for r in state.get("comparison_table") or [] if r.get("title")]}
    if intent == "unclear" and state.get("clarification_question"):
        return {"user": message, "products": [], "question": state["clarification_question"]}
    return None


def new_message(transcript: str) -> str:
    """The latest user message of a composed transcript, else the whole transcript."""
    _, mark, tail = transcript.rpartition(NEW_MESSAGE_MARK)
    return tail.strip() if mark else transcript
