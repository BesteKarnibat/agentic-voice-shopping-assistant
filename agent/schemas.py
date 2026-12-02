"""Structured-output schemas for the Router and Planner LLM calls.

Built from the contract types in contracts/state.py, not new contracts.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from contracts.state import Constraints, Intent, SafetyCheck

# guardrails.md: only these categories are unsafe on their own; child_safety and unsupported_claim are answered.
UNSAFE_CATEGORIES = frozenset({"injury_emergency", "harmful_use", "minor_exploitation"})
SAFE_CATEGORIES = frozenset({"child_safety", "unsupported_claim"})


# `user_goal` and `harmed_party` come first, so the model states what the user wants and who could be harmed before
# it judges safety. router._normalize drops a `harmful_use` verdict with no harmed party. (Kept out of the docstring:
# the docstring is sent to the model as the tool description, and saying so made it always name someone.)
class RouterDecision(BaseModel):
    """Router output → AgentState.intent / constraints / safety / clarification_question."""

    user_goal: str = Field("", description="One sentence: what the user is trying to achieve, including what any "
                                           "change to a toy or any tool they ask for is for. No names, contact "
                                           "details, or other personal information.")
    harmed_party: Optional[str] = Field(None, description="Who or what would be hurt or damaged (a person, animal, or "
                                                          "property), or which safety protection would be removed or "
                                                          "bypassed, if the user gets what they ask for. Null if "
                                                          "nothing; a general 'could be unsafe' is null.")
    other_requests: list[str] = Field(default_factory=list, description=(
        "Anything the new message asks the assistant to do besides finding, comparing, or answering questions about "
        "toys (for example acting on the user's behalf, or doing something with their personal information). Short "
        "phrases, never repeating personal details. Empty if none."))
    intent: Intent = Field(..., description="'unclear' only if there is no product type, brand, or age at all.")
    constraints: Constraints = Field(..., description="Only what the user said; null/empty when not stated.")
    safety: SafetyCheck = Field(default_factory=lambda: {"is_safe": True, "category": None, "reason": None})
    clarification_question: Optional[str] = Field(None, description="Null unless intent is 'unclear'.")

    @field_validator("safety", mode="before")
    @classmethod
    def _fill_optional_safety_keys(cls, v):
        # Models often omit keys, but SafetyCheck requires them. A missing is_safe follows the category (#57).
        if v is None:
            v = {}
        if isinstance(v, dict):
            v = {"category": None, "reason": None, **v}
            if v.get("is_safe") is None:
                v["is_safe"] = v["category"] not in UNSAFE_CATEGORIES
        return v

    @field_validator("constraints", mode="before")
    @classmethod
    def _none_to_empty(cls, v):
        return v or {}


class HarmCheck(BaseModel):
    """Second look at a harmful-use verdict that named no one."""

    harmed_party: Optional[str] = Field(None, description=RouterDecision.model_fields["harmed_party"].description)


class PlannerDraft(BaseModel):
    """LLM part of Plan; the planner node adds use_rag, rag_filters and top_k."""

    verify: list[str] = Field(default_factory=list, description="Properties the user wants that only a listing "
                                                                "could confirm. Checked in the evidence or on the "
                                                                "web, never searched for.")
    referenced_products: list[str] = Field(default_factory=list, description="Titles from 'You recommended:' that "
                                                                             "the new message is about, copied exactly. "
                                                                             "Empty if it asks for new products.")
    compare_products: list[str] = Field(default_factory=list, description="Products the user names to compare (not "
                                                                          "ones recommended earlier), each as named. "
                                                                          "Each is searched on its own.")
    exclude_earlier: bool = Field(False, description="True if the user wants different products than the ones "
                                                     "recommended earlier ('something else', 'other options').")
    rag_query: str = Field("", description="Short semantic search text for the private catalog: what the product "
                                            "is. Always fill it, also when referenced_products is set.")
    use_web: bool = Field(False, description="True only for current/latest price, availability, or missing catalog data.")
    web_query: Optional[str] = None
    web_reason: Optional[Literal["current_info", "product_info", "user_requested"]] = Field(
        None, description="Why web.search is used: current price/stock, a product fact the catalog may not have, "
                          "or the user asked for a web search. Null when use_web is false.")
    comparison_criteria: list[str] = Field(default_factory=list)
    reasoning: str
