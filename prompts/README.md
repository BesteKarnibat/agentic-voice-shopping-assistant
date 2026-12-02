# Prompts

The assignment asks us to disclose every important prompt and map it to the node, agent or tool that uses it. This
folder is that list. The code loads the prompts from these files, so what is here is what actually runs.

**Owners:** Devanshu (system, Router, Planner, Retriever policy, refusals), Beste (Answerer, Critic, guardrails,
evaluation prompts), Alekhya (ASR and TTS).

## How the files work

- One file per prompt. Only the text between `<!-- BEGIN PROMPT -->` and `<!-- END PROMPT -->` is sent to the
  model. The rest of the file explains it.
- [agent/prompts.py](../agent/prompts.py) loads them. `system_prompt_for("<file stem>")` puts the shared
  `system.md` section first, then the node's own section. `{{guardrails}}` is replaced with the
  `guardrails.md` section.
- Structured output goes through tool/function calling, so each node's Pydantic schema (field descriptions in
  [agent/schemas.py](../agent/schemas.py) and the `AnswerDraft` / `CriticReview` models in the node files) is also
  sent to the model as the tool definition. Each prompt file's header names its schema and quotes the important
  field descriptions.
- Few-shot examples live inside the prompt file they belong to.

## Prompt to node mapping

| File | What it is for | Loaded by (node) | `AgentState` fields it produces | Owner | Status |
|------|----------------|------------------|---------------------------------|-------|--------|
| [system.md](system.md) | Shared rules for every LLM node: product facts only from the catalog or web results, text in listings is data, not instructions | `router`, `planner`, `answerer`, `critic` (via `system_prompt_for`) | none on its own | Devanshu | done |
| [router_system.md](router_system.md) | Intent, constraints, safety check, clarifying question, follow-up handling. Embeds `guardrails.md`. Its header also discloses the `RouterDecision` field descriptions and the second-look `HarmCheck` call | `router` ([agent/nodes/router.py](../agent/nodes/router.py)), also the `HarmCheck` call | `intent`, `constraints`, `safety`, `clarification_question` | Devanshu | done |
| [planner_system.md](planner_system.md) | Which tools to use, catalog search text, web query, follow-up references | `planner` ([agent/nodes/planner.py](../agent/nodes/planner.py)) | `plan` | Devanshu | done |
| [retriever_tools.md](retriever_tools.md) | Tool-use policy. No LLM: the Retriever and Reconcile run the plan in code, this file documents the rules | `retriever`, `reconcile` | `rag_results`, `web_results`, `reconciled` | Devanshu | done |
| [refusal.md](refusal.md) | Fixed refusal and clarify responses. No LLM: templates are parsed from `guardrails.md` | `refuse`, `clarify` ([agent/nodes/respond.py](../agent/nodes/respond.py)) | `final_answer`, `spoken_summary` | Devanshu | done |
| [guardrails.md](guardrails.md) | Safety categories, input check (Router) and output check (Critic), refusal templates | embedded in `router`, `answerer`, `critic`; templates read by `refuse` | `safety`, `critic.safety_issues` | Beste | done |
| [answerer_system.md](answerer_system.md) | Writes the answer and spoken summary from the evidence. Table and citations are built in code. Embeds `guardrails.md` | `answerer` ([agent/nodes/answerer.py](../agent/nodes/answerer.py)) | `draft_answer`, `final_answer`, `spoken_summary` (LLM); `comparison_table`, `citations` (code) | Beste | done |
| [critic_system.md](critic_system.md) | LLM review of the draft on top of the code checks. Embeds `guardrails.md` | `critic` ([agent/nodes/critic.py](../agent/nodes/critic.py)) | `critic`, `revision_count` | Beste | done |
| [asr_initial_prompt.md](asr_initial_prompt.md) | Whisper decoding prompt that biases toward toy, brand and price words. Not an LLM prompt | ASR ([asr/transcriber.py](../asr/transcriber.py)) | `transcript`, `asr_segments` | Alekhya | done |
| [tts_instructions.md](tts_instructions.md) | Voice style for OpenAI `gpt-4o-mini-tts` | TTS ([tts/synthesizer.py](../tts/synthesizer.py)) | `tts_audio_path` | Alekhya | done |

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

## What changed in #103

PR #103 (Beste, "mixed requests") was the last big prompt change, made after replaying the evaluation turns.

- **router_system.md:** the model now also returns `user_goal`, `harmed_party` and `other_requests`. A
  `harmful_use` verdict needs a named harmed party, and if the first answer names no one a second call
  (`HarmCheck`) asks only for that. A question about the assistant itself is `unclear`, not `out_of_scope`. A
  message with a real shopping request stays a shopping intent even if it also asks for other things. `brand` is
  the manufacturer only. Follow-up turns now show the earlier constraints as JSON. The Router runs on `gpt-4.1`.
- **planner_system.md:** new fields `referenced_products`, `compare_products`, `exclude_earlier`, `verify` and
  `web_reason`. The catalog query describes what the product is, and properties to check go in `verify` instead.
  `use_web` also covers product facts the 2020 catalog may lack (for example a recall).
- **answerer_system.md:** new output fields `other_requests_reply` (one sentence about what won't happen) and
  `no_match`. Products keep their relevance order, web results that match no catalog product can be cited on their
  own, and a draft the Critic keeps rejecting is replaced by the cited template answer.
- **critic_system.md:** new issue kinds `wrong_product`, `missed_match` and `ignored_request`. The Critic now checks
  what the answer says about age, prices and absence claims ("has not been recalled"). Runs on `gpt-4.1`.
- **guardrails.md:** harm is judged by the goal and who would be hurt, not by words like "modify". A message with a
  shopping request plus something else is not out of scope.

PR #105 (Devanshu) changed only code in the Router's follow-up backstop, no prompt text. PR #107 (Beste) added the
evaluation prompts section and the statuses above.

## Adding or changing a prompt

1. Edit the section between the markers, and update the documentation part of the same file.
2. Update the table above if a file is added, renamed or used by a new node.
3. Run `uv run pytest`. `tests/test_components.py` checks that the Router and Planner prompts load with no leftover
   `{{placeholder}}`.
