# Agentic voice shopping assistant

Final project for Generative AI at UChicago. You ask for a toy or game out loud, and the assistant answers out loud
with a short summary, while the screen shows a comparison table and the sources behind every fact.

It searches a private catalog (the Toys & Games part of the Amazon Product Dataset 2020, 6,662 products) and, when you
ask for current prices or stock, the live web. Every product fact in an answer cites a catalog `doc_id` or a web URL.
It respects age grades, repeats only the safety warnings a listing states, and refuses unsafe requests.

## How it works

```mermaid
flowchart LR
  user((Voice in)) --> asr[Whisper ASR]
  asr -- transcript + history --> router

  subgraph agent [LangGraph agent]
    direction LR
    router[Router] --> planner[Planner] --> retriever[Retriever] --> reconcile[Reconcile] --> answerer[Answerer]
    answerer <--> critic[Critic]
    critic --> finalize[Finalize]
    router -. unsafe / off-topic .-> refuse[Refuse]
    router -. unclear .-> clarify[Clarify]
  end

  retriever <-- "MCP (stdio)" --> mcp
  subgraph mcp [MCP server]
    rag[rag.search] --> index[(Chroma index)]
    web[web.search] --> serper[(Serper API)]
  end

  finalize -- answer, table, citations --> ui[Streamlit UI]
  finalize -- spoken summary --> tts[TTS] --> speaker((Voice out))
```

1. Speech is turned into text with Whisper. Earlier turns of the chat are added so follow-ups like "which one is
   cheapest?" make sense.
2. The **Router** works out the intent, the constraints (budget, age, ...) and whether the request is safe.
3. The **Planner** chooses the tools: the catalog for product facts, the web only for current price, stock, or facts
   the 2020 catalog doesn't have.
4. The **Retriever** calls `rag.search` and `web.search` through one MCP server. **Reconcile** matches catalog
   products to live product pages and flags price differences.
5. The **Answerer** writes a cited answer and the **Critic** checks it (up to 2 rewrites). The answer goes to the
   screen and a spoken summary of about 15 seconds goes to text-to-speech.

## Quick start

```bash
git clone https://github.com/BesteKarnibat/agentic-voice-shopping-assistant.git
cd agentic-voice-shopping-assistant
uv sync
cp .env.example .env    # add OPENAI_API_KEY, SERPER_API_KEY, KAGGLE_API_TOKEN
uv run doit             # download data, build the index, start the app on http://localhost:8501
```

The full steps for Windows and macOS, which keys are needed, rebuilding the index, tests and troubleshooting are in
**[docs/setup.md](docs/setup.md)**.

## Team

| Area | Owner | Code | Docs |
|------|-------|------|------|
| Data and RAG (cleaning, Chroma index, `rag_search()`) | Akshaj | [rag/](rag/) | [data-rag.md](docs/components/data-rag.md) |
| MCP server (`rag.search`, `web.search`) | Juan | [mcp_server/](mcp_server/) | [mcp.md](docs/components/mcp.md) |
| LangGraph (Router, Planner, Retriever, Reconcile, integration) | Devanshu | [agent/](agent/) | [langgraph.md](docs/components/langgraph.md) |
| Voice and UI (Whisper, TTS, Streamlit) | Alekhya | [asr/](asr/), [tts/](tts/), [app/](app/) | [voice-ui.md](docs/components/voice-ui.md) |
| Answerer, Critic, guardrails, ProofAgent evaluation | Beste | [agent/nodes/](agent/nodes/), [eval/](eval/) | [safety.md](docs/components/safety.md), [evaluation.md](docs/components/evaluation.md) |

## Documentation

- [docs/setup.md](docs/setup.md): setup, configuration, build tasks, tests
- [docs/architecture.md](docs/architecture.md): system diagram
- [docs/components/](docs/components/): one file per component (links in the table above)
- [prompts/README.md](prompts/README.md): every prompt and the node that uses it
- [contracts/](contracts/): the shared state (`state.py`) and tool schemas (`tool_schemas.py`)
- [docs/README.md](docs/README.md): who wrote which doc
