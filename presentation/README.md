# Final presentation (proposal)

Juan's proposal for the ≤ 7-minute final presentation (slides plus live demo). It's a starting point: change anything.

## Open it

The deck is one file, [index.html](index.html), with no build step. It works offline.

```bash
open presentation/index.html        # macOS; on Windows, double-click the file
```

| Key | Action |
|---|---|
| → or Space / ← | Next / previous slide |
| A | Jump to the appendix |
| T | Talk timer: total time against 7:00, and the current slide against its time budget |
| F | Fullscreen |

Add `?static` to the URL (`index.html?static`) to turn off the animations, for example for screenshots or a PDF export.

## How to make changes

Open Claude Code in the repo and describe the change, naming the slide. For example:

> In presentation/index.html, on slide A1 (Agentic RAG), replace the "Retrieval results" card with the final numbers from docs/components/data-rag.md §7.

The colours are brown for accents, red ✕ / green ✓ for status, and neutral cards. The slides are vanilla HTML/CSS/JS versions of designs from [Beautiful UI](https://www.beautifului.dev).

## One owner per slide

So we don't overlap, **each slide has exactly one owner, and only that person edits it.** If you want something changed on a slide you don't own, talk to its owner first. Shared styles at the top of `index.html` change every slide, so check with Juan before editing them.

| # | Slide | What it shows | Owner | Source |
|---|---|---|---|---|
| 1 | Title | Name, team, "Listening" animation, toy shelf | **Juan** | |
| 2 | Problem | A plain chatbot (made-up example) vs. our three fixes: reliable search, citation, safety | **Juan** | |
| 3 | Architecture | The conversation loop, three components (Streamlit app, LangGraph agent, MCP server), LLM vs code nodes, guardrails | **Devanshu** | [docs/architecture.md](../docs/architecture.md), [langgraph.md](../docs/components/langgraph.md) |
| 4 | Demo | App screenshot; the live demo happens here | **Alekhya** | [voice-ui.md](../docs/components/voice-ui.md) |
| 5 | ProofAgent evaluation | Jury scores baseline vs final, code checks, task success (95%) and consistency (30%) shown apart, with the combined 28% | **Beste** | [evaluation.md §4](../docs/components/evaluation.md) |
| 6 | Limitations and next steps | Three limitations, each with a next step | **Akshaj** | [data-rag.md §8](../docs/components/data-rag.md), [evaluation.md §5](../docs/components/evaluation.md) |
| 7 | Thank you | | **Juan** | |
| A1 | Agentic RAG | Data slice, cleaning, index, hybrid retrieval, filters, results | **Akshaj** | [data-rag.md](../docs/components/data-rag.md) |
| A2 | MCP server and tool use | Controls table, a real `tool_calls.jsonl` entry, when the Planner uses the web | **Juan** | [mcp_server/](../mcp_server/), [config/web.py](../config/web.py) |
| A3 | Safety and adversarial coverage | Risks, examples, mitigations, scenario IDs | **Beste** | [safety.md](../docs/components/safety.md) |
| A4 | Failure analysis | Failures by stage, fixed vs open (filterable) | **Beste** | [evaluation.md §5](../docs/components/evaluation.md) |

## What needs the most work

- **The appendix slides (A1–A4).** These were drafted from the docs, and the main slides were reworked more than they were. Check that they are correct, current and short enough to answer a question quickly.
- **Content in general.** Every number comes from the docs or from `data/logs/tool_calls.jsonl`, but please check your own parts for anything wrong, out of date or missing.
- **Specific points to check:**
  - Slide 2: the plain-chatbot answer is made up on purpose (the "LEGO Galaxy Dragon" set comes from test scenario S11).
  - Slide 4: the screenshot still has some text highlighted. A clean retina screenshot saved as `demo-app.png` would be sharper.
  - Slide 6: the next steps are suggestions. Do we agree on them?
  - Timing: the time budgets add up to 5:20 (2:50 of slides plus 2:30 of demo), which leaves about 1:40 spare inside the 7 minutes.
