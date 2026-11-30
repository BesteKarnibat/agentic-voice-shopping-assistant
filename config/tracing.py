"""Non-secret settings for LangSmith tracing (the key LANGSMITH_API_KEY lives in .env).

Tracing is on whenever LANGSMITH_API_KEY is set. LangGraph traces itself once tracing is on, so each turn shows up
as one trace: the graph run with a child run per node and per LLM call. `agent/run.py` names the root run and puts
the conversation's `thread_id` in its metadata, so a chat's turns group into one LangSmith thread.

Traces go to the agent `toy-assistant` in the `local` environment (agent addressing, per LangSmith's
langchain-agent-tracing skill). The agent must exist in the workspace the key belongs to. LangSmith traces nothing
when both an agent address and a project are set, so no project is set here; LANGSMITH_PROJECT=<name> in the
environment sends traces to that project instead, and the agent address is then left out.

Values already in the environment win: LANGSMITH_TRACING=false turns tracing off for one run.
"""

from __future__ import annotations

import os

ENDPOINT = "https://api.smith.langchain.com"  # US region; an EU key needs the EU URL
AGENT_ID = "toy-assistant"
AGENT_ENVIRONMENT = "local"  # local | development | staging | production
ROOT_RUN_NAME = "toy-assistant-turn"


def configure_tracing() -> bool:
    """Turn on LangSmith tracing if a key is present. Returns whether tracing is on."""
    if not os.getenv("LANGSMITH_API_KEY", "").strip():
        return False
    # A legacy opt-out (LANGCHAIN_TRACING_V2=false) is respected like LANGSMITH_TRACING=false.
    os.environ.setdefault("LANGSMITH_TRACING", os.getenv("LANGCHAIN_TRACING_V2", "true"))
    os.environ.setdefault("LANGSMITH_ENDPOINT", ENDPOINT)
    if not os.getenv("LANGSMITH_PROJECT") and not os.getenv("LANGCHAIN_PROJECT"):
        os.environ.setdefault("LANGSMITH_AGENT_ID", AGENT_ID)
        os.environ.setdefault("LANGSMITH_AGENT_ENVIRONMENT", AGENT_ENVIRONMENT)
    return os.environ["LANGSMITH_TRACING"].strip().lower() == "true"


def run_config(session_id: str) -> dict:
    """LangGraph run config for one turn: a readable root name and the conversation's thread id."""
    return {"run_name": ROOT_RUN_NAME, "metadata": {"thread_id": session_id}}
