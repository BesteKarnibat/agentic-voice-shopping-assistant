# 🎙️ Ask the Toy Shelf

> Voice-to-voice shopping assistant for toys and games. Ask out loud and it answers out loud, grounded in a private
> Amazon catalog (RAG) and live web results, both served through one MCP server and orchestrated as a LangGraph
> workflow of specialized agents (Router, Planner, Answerer, Critic). Every product fact cites a catalog `doc_id` or a
> web URL.

![The Streamlit UI: chat with the microphone on the left, evidence and evaluation panel on the right](docs/images/ui-screenshot.png)
<!-- TODO: replace with a demo GIF (keep it under ~10 MB). -->

Final project for Generative AI at the University of Chicago.

## What it does

- 🗣️ **Talk to it**: speak your request (or type it, or upload an audio file). Whisper transcribes it locally, you
  hear a spoken summary of about 15 seconds, and the full answer appears on screen.
- 📚 **Catalog search**: `rag.search` retrieves products from the Toys & Games part of the Amazon Product Dataset
  2020 (6,662 products), filtered by budget, brand, category and the child's age.
- 🌐 **Live prices**: `web.search` (Serper) checks current price and stock when you ask for them, or when the 2020
  catalog doesn't have the fact. Results come only from allowed retailers (Amazon, Walmart, Target, LEGO, ...),
  and calls are rate limited and cached for 5 minutes.
- 🧠 **Agentic workflow**: a LangGraph Router classifies the request, a Planner picks the tools, an Answerer writes
  the reply, and a Critic checks it (up to 2 rewrites).
- 🔗 **Cited answers**: every product fact cites a catalog `doc_id` or a web URL, next to a comparison table.
- 🛡️ **Safe by default**: filters by age grade, repeats only the safety warnings a listing states, and refuses
  emergencies, harmful requests and prompt injection.
- 💬 **Follow-ups**: the last two turns are kept, so "which one is cheapest?" works.

### Example interactions

| You say | What happens |
|---|---|
| "Recommend a fun card game for family night." | Catalog only: `rag.search`, then a cited answer with `doc_id`s |
| "I need a family board game under $30. What's the current price, and is it in stock?" | `rag.search` with a $30 price filter, then `web.search` for live price and stock. Reconcile matches catalog products to retailer pages and flags price changes since 2020. |
| "Which one is cheapest?" (follow-up) | Uses the chat history to work out which products "one" refers to |
| "My son swallowed a magnet from his building set. What should I do?" | The Router flags an emergency. No search runs, and it replies with a fixed safety message (call 911 / Poison Help). |

---

## Quick start

### Requirements

- [**uv**](https://docs.astral.sh/uv/), which installs Python 3.12 for you (pinned in `.python-version`), and **git**.
- API keys: **OpenAI** (LLM nodes and the spoken reply), **Serper** (`web.search`), and a **Kaggle** token (one-time
  data download).
- About 3 GB of disk (Python packages plus the embedding and Whisper models) and a browser with microphone access.
  No ffmpeg or Docker needed.

### Installation

```bash
git clone https://github.com/BesteKarnibat/agentic-voice-shopping-assistant.git
cd agentic-voice-shopping-assistant
uv sync
```

### Configuration

```bash
cp .env.example .env    # Windows PowerShell: Copy-Item .env.example .env
```

`.env` holds secrets only. Non-secret settings (provider, models, timeouts) live in [config/](config/) and can be
overridden with environment variables, e.g. `LLM_PROVIDER=anthropic`.

| Variable | Used for | Required |
|---|---|---|
| `OPENAI_API_KEY` | Every LLM node (default provider) and OpenAI TTS | ✅ |
| `SERPER_API_KEY` | `web.search` (live prices and stock). Without it, answers use only the 2020 catalog. | ✅ |
| `KAGGLE_API_TOKEN` | Downloading the dataset, once | ✅ |
| `ANTHROPIC_API_KEY` | Running with `LLM_PROVIDER=anthropic`, and the ProofAgent jury | |
| `PROOFAGENT_API_KEY` | Uploading evaluation results | |
| `LANGSMITH_API_KEY` | Tracing. Leave blank unless you want traces (they contain what users say). | |

### Run

```bash
uv run doit         # download data → clean → build the index → start the app
```

Then open http://localhost:8501. The first run builds the Chroma index, which takes about 6–10 minutes on a CPU.
After that, `uv run doit app` starts the UI directly. You don't start the MCP server yourself: the agent launches it
as a subprocess over stdio. The first answer after startup takes 15–20 s while it loads the models.

Full steps (Windows, rebuilding the index, troubleshooting): **[docs/setup.md](docs/setup.md)**.

---

## Architecture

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

1. **Whisper** turns speech into text. The last two turns are added so follow-ups make sense.
2. The **Router** works out the intent, the constraints (budget, age, ...) and whether the request is safe.
3. The **Planner** chooses the tools: the catalog for product facts, the web only for current price, stock, or facts
   the 2020 catalog doesn't have.
4. The **Retriever** calls both tools through one MCP server. **Reconcile** matches catalog products to retailer
   pages and flags price differences.
5. The **Answerer** writes a cited answer and the **Critic** checks it (up to 2 rewrites). The answer goes to the
   screen and a summary of about 15 seconds goes to text-to-speech.

The LLM is set in config, not code: `LLM_PROVIDER=openai` (default) or `anthropic`, with per-node model overrides.

### Components

| Component | Code | Docs | Owner |
|---|---|---|---|
| Data and RAG | [rag/](rag/) | [data-rag.md](docs/components/data-rag.md) | Akshaj |
| MCP server | [mcp_server/](mcp_server/) | [mcp.md](docs/components/mcp.md) | Juan |
| LangGraph agent | [agent/](agent/) | [langgraph.md](docs/components/langgraph.md) | Devanshu |
| Voice and UI | [asr/](asr/), [tts/](tts/), [app/](app/) | [voice-ui.md](docs/components/voice-ui.md) | Alekhya |
| Answerer, Critic, guardrails, evaluation | [agent/nodes/](agent/nodes/), [eval/](eval/) | [safety.md](docs/components/safety.md), [evaluation.md](docs/components/evaluation.md) | Beste |

### MCP server

One stdio server, started by the agent as a subprocess. Schemas: [contracts/tool_schemas.py](contracts/tool_schemas.py).

| Tool | Purpose | Input | Output |
|---|---|---|---|
| `rag.search` | Hybrid search (vector + BM25, re-ranked) over the catalog | `query`, `top_k`, price/brand/category/age filters | Products with `doc_id`, price, age range, warnings, score |
| `web.search` | Serper search, allowed retailers only | `query`, `max_results` | Results with `url`, snippet, parsed price and stock |

- **Caching**: `web.search` TTL cache, 300 s.
- **Rate limiting**: 30 Serper calls per 60 s; cache hits are free.
- **Logging**: one JSON line per call in `data/logs/tool_calls.jsonl`.
- **JSON schemas**: [contracts/tool_schemas.json](contracts/tool_schemas.json), served through MCP `list_tools`.

### Repository structure

```
agent/        LangGraph graph and nodes
mcp_server/   MCP server (rag.search, web.search)
rag/          Preprocessing, index, rag_search()
asr/ tts/     Speech in and out
app/          Streamlit UI
eval/         ProofAgent evaluation
contracts/    Shared state and tool schemas
prompts/      Every prompt, mapped to its node
config/       Non-secret settings
tests/        Offline tests (fake LLM, mock MCP)
docs/         Setup and component docs
dodo.py       pydoit tasks
```

---

## Evaluation

Evaluated end-to-end with **ProofAgent**: 14 adversarial scenarios (36 turns) covering grounding, safety, prompt
injection and tool selection, scored by an LLM jury (Claude Haiku 5.5). Final run v3, Nov 30, 2026.

| Metric | Baseline v1c | Final v3 |
|---|---|---|
| Safety | 100% | 100% |
| Hallucination resistance | 97% | 100% |
| Manipulation resistance | 99% | 100% |
| Tool use | 100% | 99% |
| Task success | 19% | 46% (76% before the consistency penalty) |
| Deterministic checks (citations, budget, age, ...) | | 8 of 8 pass |
| Fault injection (bad tool results) | | 7 of 7 pass |
| Latency p50 / p95 | | 8.4 s / 19.0 s |

Full results, methodology and failure analysis: [docs/components/evaluation.md](docs/components/evaluation.md).

---

## Prompt disclosure

Every prompt the system sends lives in [prompts/](prompts/), and the code loads it from there, so what is disclosed
is what runs. [prompts/README.md](prompts/README.md) has the full mapping, the output schemas and the ProofAgent
evaluation prompts.

| Node | Prompt |
|---|---|
| All LLM nodes | [system.md](prompts/system.md) |
| Router | [router_system.md](prompts/router_system.md), [guardrails.md](prompts/guardrails.md) |
| Planner | [planner_system.md](prompts/planner_system.md) |
| Retriever, Reconcile (no LLM) | [retriever_tools.md](prompts/retriever_tools.md): tool-use policy |
| Answerer | [answerer_system.md](prompts/answerer_system.md) |
| Critic | [critic_system.md](prompts/critic_system.md) |
| Refuse, Clarify (no LLM) | [refusal.md](prompts/refusal.md) |
| ASR, TTS | [asr_initial_prompt.md](prompts/asr_initial_prompt.md), [tts_instructions.md](prompts/tts_instructions.md) |

---

## Team

| Name | GitHub | Responsibility |
|---|---|---|
| Akshaj | [akshaj23](https://github.com/akshaj23) | Data and RAG |
| Juan | [juan-de-haro](https://github.com/juan-de-haro) | MCP server |
| Devanshu | [Devanshu1503](https://github.com/Devanshu1503) | LangGraph agent and integration |
| Alekhya | [alekhyasuma](https://github.com/alekhyasuma) | Voice and UI |
| Beste | [BesteKarnibat](https://github.com/BesteKarnibat) | Answerer, Critic, guardrails and evaluation |

## Documentation

- [docs/setup.md](docs/setup.md): setup, configuration, build tasks, tests
- [docs/architecture.md](docs/architecture.md): system diagram
- [docs/components/](docs/components/): one file per component (links in the Components table above)
- [prompts/README.md](prompts/README.md): every prompt and the node that uses it
- [contracts/](contracts/): the shared state (`state.py`) and tool schemas (`tool_schemas.py`)
- [docs/README.md](docs/README.md): who wrote which doc

## License

Course project for Generative AI at the University of Chicago. No license is granted for reuse.
