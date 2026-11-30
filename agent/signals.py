"""Decisions earlier nodes made that later nodes need, read from the step log (no contract change).

The Plan contract has no field for the Planner's web reason or the products a follow-up refers to, and AgentState
none for the Router's user_goal / other_requests or the Answerer's no_match, so those nodes log them in their
step_log details and later nodes read them through `node_details`, in one place.
"""

from __future__ import annotations

from contracts.state import AgentState


def node_details(state: AgentState, node: str) -> dict:
    """The details of the latest step_log entry a node wrote, or {}."""
    return next(((e.get("details") or {}) for e in reversed(state.get("step_log") or []) if e.get("node") == node), {})


def planner_detail(state: AgentState, key: str):
    """A detail the Planner logged (web_reason, referenced_products, referenced_doc_ids), or None."""
    return node_details(state, "planner").get(key)


def wants_live(state: AgentState) -> bool:
    """Whether this turn asks for current price or stock.

    The Router flags it from the user's words (`wants_current_info`, `price_check`); the Planner can also judge it
    (`web_reason == "current_info"`, e.g. "any recent recalls?"). Reconcile, the Answerer and the checks all use this
    one answer, so a live lookup the Planner asked for is also shown as live.
    """
    constraints = state.get("constraints") or {}
    return (bool(constraints.get("wants_current_info")) or state.get("intent") == "price_check"
            or planner_detail(state, "web_reason") == "current_info")


def about_earlier_picks(state: AgentState) -> bool:
    """Whether this turn is about products shown earlier (the Planner found them in the history)."""
    return bool(planner_detail(state, "referenced_products"))
