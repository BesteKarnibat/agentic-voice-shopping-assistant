# Decisions: LangGraph / integration (Devanshu)

Each section records a decision for its issue (all closed) and the umbrella issue #2. Status: all decided and built.

---

## #4 · LLM provider/model and how model-agnostic is implemented

**Decision:** OpenAI for development and the demo: `gpt-4o-mini` for the Planner and Answerer, `gpt-4.1` for the
Router and Critic (the judgment nodes, moved up in #103 after the evaluation). Anthropic `claude-haiku-5-5` is supported
as the second provider (used for the #16 swap demo). Mechanism: LangChain `init_chat_model(model, model_provider=...)`
behind one helper, `agent.llm.get_chat_model(node)` / `invoke_structured(...)`.

- Config keys (every node reads them the same way, [config/llm.py](../../config/llm.py)): `LLM_PROVIDER`, `LLM_MODEL`,
  `LLM_TEMPERATURE` (0 for Router, Planner, Answerer and Critic, 0.2 otherwise), `LLM_SEED` (42, OpenAI only),
  `LLM_MAX_TOKENS_<NODE>`, optional `LLM_MODEL_<NODE>`. Defaults live in code; env vars override. `.env` holds only
  the API keys.
- Tool calling stays on: every structured-output node uses `with_structured_output(method="function_calling")`,
  with one retry if the reply doesn't validate.
- `LLM_PROVIDER=fake` gives an offline deterministic stand-in for tests.
- API keys: each person puts their own key in `.env` (see [docs/setup.md](../setup.md)).

**Why:** two strings switch providers, with no custom adapter code to maintain, and it covers OpenAI, Anthropic, Bedrock,
Gemini and Ollama if we need them later.

---

## #20 · MCP transport and tool-name mapping

**Decision:** **stdio** (confirmed with Juan, built in [mcp_server/server.py](../../mcp_server/server.py)). The Retriever starts the server as a subprocess
(`MCP_SERVER_COMMAND` + `MCP_SERVER_ARGS` in [config/graph.py](../../config/graph.py)) and keeps one session open per
process. **Tool names stay `rag.search` / `web.search`** in MCP; no mapping is needed because the Retriever calls tools
directly by MCP name. The LLM never gets them as function names: the Planner (LLM) chooses the tools, the Retriever runs them.

What the graph needs from the server (Juan's server and the mock in `mocks/mcp_server.py` both do this):
1. stdio transport, startable as `python -m <module>` from the repo root.
2. `list_tools` advertises both tools with `inputSchema` = `TOOLS[name]["input"].model_json_schema()`.
3. `call_tool` returns the output model as `structuredContent` (or the same JSON as text), e.g.
   `return RagSearchOutput(...).model_dump(mode="json")` with the low-level server.
4. Errors → `isError` result (the graph logs it and continues).
5. Pin `mcp>=1.20,<2` (already in `pyproject.toml`): mcp 2.x renamed FastMCP and changed the server API.

**Why stdio:** one process, no port or extra doit task to start a server, and the simplest path for the
one-command run. Streamable HTTP would only be worth it if the server ran on another machine, and it doesn't.

---

## #21 · `run_agent()` signature

```python
from agent import run_agent

state: dict = run_agent(
    transcript: str,
    *,
    session_id: str | None = None,        # generated if None
    asr_segments: list[dict] | None = None,
    on_step: Callable[[StepLogEntry], None] | None = None,
)
```

- **Sync.** Internally the graph runs on a background asyncio loop that also keeps the MCP connection open.
- **Returns** the final `AgentState` as a JSON-serializable dict: `final_answer`, `comparison_table`, `citations`,
  `spoken_summary`, `step_log`, `errors`, plus every intermediate field.
- **Streaming:** `on_step(entry)` is called **in the caller's thread** as each node finishes, so Streamlit can render
  the step log live. The full log is also in the returned state.
- **Errors:** never raises for agent failures. Tool, LLM and MCP failures go to `errors`; `final_answer` and
  `spoken_summary` always contain speakable text.
- **Timeout:** `RUN_TIMEOUT_S` (default 240 s, longer than the MCP server's cold start) → partial state + an `errors` entry.
- One turn per call; `run_agent()` itself keeps no memory. Callers add the last turns to the transcript with
  [agent/history.py](../../agent/history.py) (#96), which the UI and the ProofAgent adapter share. A clarifying question
  comes back as `final_answer` with `intent = "unclear"`, and the user's reply is the next turn.

---

## #39 · How ProofAgent calls the agent

**Decision (built by Beste in [eval/agent.py](../../eval/agent.py)):** ProofAgent calls the **Python callable**
`run_agent()` directly. No HTTP server was needed.

- ProofAgent calls `agent(message)` once per turn of one conversation. The adapter adds the earlier turns with
  `compose_transcript()` and calls `run_agent(transcript, session_id=...)`.
- Scores come from `final_answer`, the Retriever's tool calls (`tools_called`), the retrieved products and web
  results (`retrievals`), and a snapshot of intent, constraints, safety, Critic verdict and errors.
- Every turn's full state is also written to `data/proofagent/turns/`, which the deterministic checks read.
- Scenarios are text. Voice is checked separately with ASR and TTS tests, not through ProofAgent.
- The LLM provider and models used are in each run's `step_log`.

**Why:** the callable is simplest, exposes the full state for tool-use and grounding scores, and needs no server.
