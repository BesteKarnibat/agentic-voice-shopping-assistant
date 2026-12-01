# Setup and running

**Owner:** Devanshu · **Issue:** #62 · Tested on a clean clone on Windows 11 (see the end of this file).

This takes you from a fresh clone to a working app. Commands are shown for macOS/Linux (bash/zsh) and Windows
(PowerShell). Where they are the same, there is only one line.

## 1. What you need

- **uv**, which also installs Python 3.12 for you (the version is pinned in `.python-version`).
  - macOS: `brew install uv` or `curl -LsSf https://astral.sh/uv/install.sh | sh`
  - Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`,
    then open a new terminal so `uv` is on the PATH.
- **git**.
- An **OpenAI API key** and a **Serper API key** to run the agent, and a **Kaggle API token** to download the data.
- About 3 GB of disk: 1.7 GB for the Python packages (PyTorch is the big one) plus the models they download on
  first use (embedding model, reranker, Whisper).
- A browser with microphone access for voice input. On macOS the browser asks for permission the first time.
  No ffmpeg is needed, the audio is decoded in Python.

## 2. Install

```bash
git clone https://github.com/BesteKarnibat/agentic-voice-shopping-assistant.git
cd agentic-voice-shopping-assistant
uv sync
```

`uv sync` creates `.venv` with the exact versions from `uv.lock` and installs the repo's own packages (`agent`,
`rag`, `mcp_server`, `app`, ...) in editable mode. On a new machine it downloads about 1.7 GB and takes a few
minutes (28 s on our test machine, where uv's cache already had the packages). Run everything with
`uv run <command>`. Add a package with `uv add <package>`, never `pip install`.

## 3. Secrets (`.env`)

```bash
cp .env.example .env        # macOS / Linux
Copy-Item .env.example .env # Windows PowerShell
```

Then open `.env` and fill in the keys. `.env` holds secrets only and is gitignored. Settings that are not secret
(models, paths, timeouts) are in `config/` and can be changed with environment variables.

| Key | Needed? | Used for |
|-----|---------|----------|
| `OPENAI_API_KEY` | **Required** | Every LLM node (default provider) and the spoken reply (OpenAI TTS). Without it the TTS falls back to an offline voice, but the agent can't answer. |
| `SERPER_API_KEY` | **Required** for live prices | `web.search` in the MCP server. Without it web searches fail and answers use only the 2020 catalog. |
| `KAGGLE_API_TOKEN` | **Required once** | Downloading the dataset (step 4). Get it at kaggle.com, Settings, API, Generate New Token. |
| `ANTHROPIC_API_KEY` | Optional | Running the agent with `LLM_PROVIDER=anthropic`, and the ProofAgent jury model. |
| `PROOFAGENT_API_KEY` | Optional | Uploading evaluation results to the ProofAgent dashboard. |
| `HF_TOKEN` | Optional | Higher rate limits for the model downloads from Hugging Face. Everything works without it. |
| `LANGSMITH_API_KEY` | Optional, **leave blank** | LangSmith tracing. Tracing turns on whenever this key is set, and traces contain what users say. Only fill it in if you want traces. |
| `GOOGLE_API_KEY`, `AWS_*`, `ELEVENLABS_API_KEY`, `AZURE_SPEECH_KEY` | Not used | Left in the template from early planning. Leave blank. |

## 4. Data and index

The catalog is the [Amazon Product Dataset 2020](https://www.kaggle.com/datasets/promptcloud/amazon-product-dataset-2020)
(Toys & Games slice). Everyone downloads it with their own Kaggle token. Nothing under `data/` is committed.

```bash
uv run doit download_kaggle_dataset   # about 20 MB, into data/raw/kaggle/
uv run doit preprocess index          # cleans 6,662 products, then builds the Chroma index
```

`preprocess` takes a few seconds. `index` embeds every product with `BAAI/bge-base-en-v1.5` on the CPU and takes
**about 6 to 10 minutes** (measured 6.5 to 10 minutes on a laptop). The first run also downloads the embedding model.

doit skips a step when its outputs exist and its inputs didn't change. To force a rebuild, for example after pulling
changes to `rag/` or if search results look stale:

```bash
uv run doit forget preprocess index
uv run doit preprocess index
```

`uv run doit` with no task name runs the whole chain: download, preprocess, index, then the app.

If you copied a teammate's `data/` folder instead, skip this step. doit keeps its own record of what it built
(`.doit.db`), so it doesn't know about copied files and would rebuild the index.

## 5. Run the app

```bash
uv run doit app        # Streamlit on http://localhost:8501, stop with Ctrl+C
uv run doit app -p 8502  # another port
```

Tap the microphone, speak, and tap again to send. You can also type or upload an audio file. The right panel shows
the agent steps, the comparison table and the citations.

- **The first answer is slow.** The MCP server starts and loads the embedding model and reranker before it can
  search. That takes about 15 to 20 s each time the app starts, and over a minute the very first time after
  `uv sync` (80 s in our clean-machine test). Later turns take about 5 to 10 s, refusals about 1 s.
- **Speech recognition runs on the CPU** by default (`ASR_DEVICE=cpu`). With `ASR_DEVICE=cuda` it uses a GPU and
  falls back to the CPU by itself if the CUDA libraries are missing.

Without the UI:

```bash
uv run python -m agent "A board game for a family of four under 30 dollars"
uv run doit agent_demo     # three sample requests, prints the step log
```

## 6. Tests and checks

```bash
LLM_PROVIDER=fake uv run pytest                    # macOS / Linux
$env:LLM_PROVIDER="fake"; uv run pytest            # Windows PowerShell
```

The tests are offline: a rule-based fake LLM and a mock MCP server with 12 fake products. They need no keys and no
index. (`tests/conftest.py` sets the fake provider too, so plain `uv run pytest` also works.)

| Command | What it checks | Needs |
|---------|----------------|-------|
| `uv run doit rag_test` | Parsers, data quality, index, search and filters, contract shape (about 2.5 min) | the index |
| `uv run doit rag_smoke_test` | A few real `rag_search()` calls | the index |
| `uv run doit eval_faults` | 7 cases where a tool returns wrong data, through the real agent | `OPENAI_API_KEY` |
| `uv run doit eval` | The full ProofAgent evaluation, see [components/evaluation.md](components/evaluation.md) | LLM keys, `PROOFAGENT_API_KEY` to upload |

**Windows:** set `$env:PYTHONIOENCODING="utf-8"` in the terminal before `rag_smoke_test`, `eval_faults` and
`python -m agent`. Product titles have characters the default Windows console encoding can't print.

## 7. Build tasks (pydoit)

All build and run steps are tasks in [dodo.py](../dodo.py). `uv run doit list` shows them.

| Task | What it does |
|------|--------------|
| `download_kaggle_dataset` | Downloads the raw CSV |
| `preprocess` | Raw CSV to `data/processed/products.parquet` |
| `index` | Parquet to the Chroma index in `data/index/chroma/` |
| `app` | Starts the Streamlit UI |
| `agent_demo`, `agent_ask -q "..."` | Runs the agent from the command line |
| `test_graph` | The graph tests |
| `rag_test`, `rag_smoke_test`, `rag_eval`, `rag_sample_eval` | Retrieval tests and scores |
| `eval_validate`, `eval_faults`, `eval_dry_run`, `eval_checks`, `eval` | Evaluation |

To add a task: write a `task_<name>()` function in `dodo.py`, take every path from [config/paths.py](../config/paths.py),
run Python as `PYTHON` (the uv venv), and chain tasks with `file_dep`.

## 8. Paths

Every file the project reads or writes is defined once in [config/paths.py](../config/paths.py). Everything under
`data/` is gitignored.

| Path | Written by |
|------|------------|
| `data/raw/kaggle/` | `download_kaggle_dataset` |
| `data/processed/products.parquet` | `preprocess` |
| `data/index/chroma/` | `index`, read by the MCP server |
| `data/logs/tool_calls.jsonl` | the MCP server, one line per tool call |
| `data/audio/` | voice recordings and TTS output |
| `data/proofagent/` | evaluation context, reports and turn logs |

## 9. Troubleshooting

| Problem | Fix |
|---------|-----|
| `KAGGLE_API_TOKEN is not set` | Fill it in `.env` (step 3). |
| `doit` says a task is up to date but the data is old | `uv run doit forget preprocess index`, then rebuild (step 4). |
| The first question times out | The MCP server is still loading models. It waits up to 180 s on a fresh install (`MCP_STARTUP_TIMEOUT_S`). Ask again. |
| `UnicodeEncodeError: 'charmap' codec` on Windows | `$env:PYTHONIOENCODING="utf-8"` |
| `cublas64_12.dll is not found` | Only with `ASR_DEVICE=cuda` on a machine without CUDA. It falls back to the CPU by itself; unset `ASR_DEVICE` to hide the warning. |
| Hugging Face symlink warning on Windows | Harmless. Set `HF_HUB_DISABLE_SYMLINKS_WARNING=1` to hide it. |
| Port 8501 in use | `uv run doit app -p 8502` |
| Answers only use catalog prices | `SERPER_API_KEY` is missing or the web search failed. Check `errors` in the step log. |

## Clean-machine test (#73)

Done on Nov 30 on Windows 11, following this file from a fresh `git clone` of `main` (83fd3d8) into a new folder:

| Step | Result |
|------|--------|
| 2. `uv sync` | OK, 28 s (warm uv cache), `.venv` is 1.7 GB |
| 3. `.env` from `.env.example` | OK, then filled with real keys |
| 4. Data | Not rebuilt: copied `data/raw`, `data/processed` and `data/index` from an existing checkout to save 10 minutes. `preprocess index` was run on the same machine the same week (6.5 to 10 min); the Kaggle download was not retested. |
| `uv run doit list` | OK, all tasks listed |
| 6. `$env:LLM_PROVIDER="fake"; uv run pytest` | 201 passed (75 s on the first run in a new venv) |
| 5. `uv run python -m agent "A board game for a family of four under 30 dollars"` | OK: 3 cited products, critic approved, 80 s including the first MCP server start |
| 5. `uv run doit app -p 8502` | OK, the UI loads |

What we changed in this file after the test: the first-answer time after a fresh install (80 s, not 15 to 20 s), the
disk estimate, and the note about copying `data/` (doit would rebuild it).
