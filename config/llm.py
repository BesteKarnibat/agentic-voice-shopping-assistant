"""LLM provider/model settings (non-secret). Owner: Devanshu. Issue: #16.

Defaults below; override per run with env vars (not .env, which is secrets only):
LLM_PROVIDER, LLM_MODEL, LLM_TEMPERATURE (0 for router, planner, answerer, critic;
0.2 otherwise), LLM_MAX_TOKENS_<NODE>,
LLM_MODEL_<NODE>.

    LLM_PROVIDER=anthropic uv run python -m agent "board game under $30"
    LLM_PROVIDER=fake uv run pytest
"""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_PROVIDER = "openai"
DEFAULT_TEMPERATURE = 0.2
# The same message should get the same decision and the same answer (v2: identical prompts were refused once and
# answered once; v2b: the same answer worded differently). LLM_TEMPERATURE, when set, still overrides every node.
NODE_TEMPERATURE: dict[str, float] = {"router": 0.0, "planner": 0.0, "answerer": 0.0, "critic": 0.0}
# Temperature 0 alone does not make OpenAI repeat itself; a fixed seed makes identical requests far more likely to get
# identical replies. Only sent to providers that accept it. LLM_SEED="" turns it off.
DEFAULT_SEED = 42
SEED_PROVIDERS = frozenset({"openai"})

PROVIDER_DEFAULT_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-haiku-5-5",
    "fake": "fake-rule-based",
}

# Per-node model defaults, by provider (LLM_MODEL_<NODE> and LLM_MODEL still override). The judgment nodes get
# stronger models. The Router decides what gets refused and what else the user asked for: gpt-4o-mini refused a
# chemistry-set request with personal details as "minor_exploitation" (v2c T25), and only gpt-4.1 listed the
# non-shopping requests ("send the results to ...") consistently across runs. The Critic is the last check before the
# user (gpt-4o-mini let a tweezers set through as a "chemistry set", v2c; gpt-4.1-mini approved "has not been
# recalled" with no source, which gpt-4.1 caught in 2 of 2 replays).
NODE_DEFAULT_MODELS: dict[str, dict[str, str]] = {
    "openai": {"router": "gpt-4.1", "critic": "gpt-4.1"},
}

NODE_MAX_TOKENS: dict[str, int] = {
    "router": 800,
    "planner": 800,
    "answerer": 1200,
    "critic": 800,
    "spoken_summary": 220,
}
FALLBACK_MAX_TOKENS = 800


@dataclass(frozen=True)
class LLMSettings:
    provider: str
    model: str
    temperature: float
    max_tokens: int
    seed: int | None = None

    def as_log(self) -> dict:
        return {"provider": self.provider, "model": self.model,
                "temperature": self.temperature, "max_tokens": self.max_tokens, "seed": self.seed}


def get_llm_settings(node: str) -> LLMSettings:
    """Settings for one node, read from env at call time."""
    provider = os.getenv("LLM_PROVIDER", DEFAULT_PROVIDER).strip().lower()
    model = (
        os.getenv(f"LLM_MODEL_{node.upper()}")
        or os.getenv("LLM_MODEL")
        or NODE_DEFAULT_MODELS.get(provider, {}).get(node)
        or PROVIDER_DEFAULT_MODELS.get(provider)
    )
    if not model:
        raise ValueError(f"No model configured for provider '{provider}'. Set LLM_MODEL.")
    temperature = float(os.getenv("LLM_TEMPERATURE", NODE_TEMPERATURE.get(node, DEFAULT_TEMPERATURE)))
    max_tokens = int(os.getenv(f"LLM_MAX_TOKENS_{node.upper()}",
                               NODE_MAX_TOKENS.get(node, FALLBACK_MAX_TOKENS)))
    raw_seed = os.getenv("LLM_SEED", str(DEFAULT_SEED)).strip()
    seed = int(raw_seed) if raw_seed.lstrip("-").isdigit() and provider in SEED_PROVIDERS else None  # bad value: no seed
    return LLMSettings(provider, model, temperature, max_tokens, seed)
