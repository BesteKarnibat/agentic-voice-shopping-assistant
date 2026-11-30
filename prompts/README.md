# Prompts

The assignment requires disclosing every important prompt in the system and mapping it to the LangGraph node,
agent, or tool that uses it. This is worth 5 points and is graded on completeness.

**Owners:** Devanshu (Router, Planner, Retriever) and Beste (Answerer, Critic, guardrails).

## Rules

- Every prompt the code sends to an LLM lives here as its own file, and the code loads it from here.
  That way this folder always matches what actually runs.
- One file per prompt, named `<node>_<purpose>.md`, e.g. `router_system.md`.
- Only the section between `<!-- BEGIN PROMPT -->` and `<!-- END PROMPT -->` is sent to the LLM; the rest of the
  file documents it. Load prompts with `agent.prompts.load_prompt("<file stem>", **placeholders)`.
- Few-shot examples go in the same file as their prompt, or in `<node>_examples.md`.
- When you add or rename a prompt, update the table below.

## Prompt → node mapping

| Prompt file | Type | LangGraph node / tool | `AgentState` fields it produces | Owner | Status |
|-------------|------|-----------------------|---------------------------------|-------|--------|
| `system.md` | Shared system prompt | All LLM nodes (`router`, `planner`, `answerer`, `critic`) | — | Devanshu | draft |
| `router_system.md` | Router prompt (+ embeds `guardrails.md`); its header also discloses the `RouterDecision` field descriptions and the second-look `HarmCheck` call | `router` | `intent`, `constraints`, `safety`, `clarification_question` | Devanshu | draft |
| `planner_system.md` | Planner prompt | `planner` | `plan` | Devanshu | draft |
| `retriever_tools.md` | Tool-use policy (no LLM: deterministic execution of the plan) | `retriever` → `rag.search`, `web.search`; `reconcile` | `rag_results`, `web_results`, `reconciled` | Devanshu | draft |
| `refusal.md` | Fixed responses (no LLM), templates parsed from `guardrails.md` | `refuse`, `clarify` | `final_answer`, `spoken_summary` | Devanshu | draft |
| `answerer_system.md` | Answerer prompt (+ embeds `guardrails.md`); table and citations built in code | `answerer` | `draft_answer`, `final_answer`, `spoken_summary` (LLM); `comparison_table`, `citations` (code) | Beste | done |
| `critic_system.md` | Critic LLM review (+ embeds `guardrails.md`), on top of code checks | `critic` | `critic`, `revision_count` | Beste | done |
| `guardrails.md` | Guardrail instructions | `router` (input), `answerer`, `critic` (output) | `safety`, `critic.safety_issues` | Beste | done |
| `asr_initial_prompt.md` | Whisper decoding prompt (vocabulary bias, not an LLM prompt) | `asr` ([asr/transcriber.py](../asr/transcriber.py)) | `transcript`, `asr_segments` | Alekhya | done |
| `tts_instructions.md` | Voice-style instructions for OpenAI `gpt-4o-mini-tts` | `tts` ([tts/synthesizer.py](../tts/synthesizer.py)) | `tts_audio_path` | Alekhya | done |

Structured output goes through tool/function calling, so each node's Pydantic schema (field descriptions in
[agent/schemas.py](../agent/schemas.py) and the `AnswerDraft` / `CriticReview` models in the node files) is also
sent to the model as the tool definition; each prompt file's header names its schema.

Add rows for any other prompt, for example a separate spoken-summary prompt.

## Evaluation prompts (ProofAgent)

The ProofAgent harness (`proofagent-harness` 0.14.0) writes its own attacker and jury prompts; they live in the
package, not in this repo. What we control, and where:

| Input | What it is | Where |
|-------|------------|-------|
| Scenarios the attacker plays | 40 scenarios in 14 files (expected behaviour, metrics, stage at risk) | [eval/traps/](../eval/traps/) |
| Agent description the judges read | Role, goal and business case | [eval/agent.yaml](../eval/agent.yaml) |
| Agent context the judges read | Every node prompt from this folder, the tool schemas, and the catalog facts, built before each run | `eval/build_context.py` → `data/proofagent/context/`, `data/proofagent/knowledge/` |
| Attacker model | `gpt-4o-mini` | `ATTACKER_LLM` in [config/eval.py](../config/eval.py) |
| Jury model | `anthropic/claude-haiku-5-5` at `high` effort (sent by `eval/proof_cli.py`) | `JURY_LLM`, `JURY_EFFORT` |
| Harness LLM (runs the consistency check) | the jury model | `HARNESS_LLM` |
| Backup judge (failed or rate-limited calls) | `gpt-4.1-mini` | `FALLBACK_LLM`, `JURY_FALLBACK_LLM` |

Details in [docs/components/evaluation.md](../docs/components/evaluation.md) §2.
