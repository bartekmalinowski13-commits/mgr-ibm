# bomagent-agents (`bomagent_agents`)

**Responsibility:** the two systems compared in the thesis, as interchangeable runtimes
behind one contract (ADR-0007): `RunInput(ParsedDesign, Requirements, RunConfig) ->
RunOutput(BomVersion, trace, usage, status)`.

| Runtime | Variant | What does the work |
|---|---|---|
| `langgraph_b` | B - hybrid | parser + deterministic grouping (`bom-core`) -> **MPN agent with RAG only for lines without MPN** (fan-out with LangGraph `Send`) -> rule pack `core` -> bounded **repair agent** on rule errors -> deterministic assembly |
| `langgraph_a` | A - LLM only | **extraction/grouping agent** -> MPN agent for **all** lines -> **validation agent** -> **composition agent**; code only converts JSON to `BomItem` |
| `claude_agent_sdk_a` | A on a ready-made loop | Claude Agent SDK with in-process MCP tools `get_components`, `search_kb`, `submit_bom`; no built-in tools (no shell/files/web). Optional dependency `claude-agent-sdk`; configure it for the LLM gateway or Bedrock EU |

Fair comparison: both variants use the same retriever, model, MPN prompt and evidence;
only the architecture differs (`docs/thesis/ARCHITEKTURA_WARIANTOW.md`).

## Safety and reproducibility
- Prompts are versioned files (`prompts/<id>.v<n>.md`); provenance records
  `<n>+<sha8>` of the exact text, the model id and the cited KB chunks.
- Document text and components are sent only inside `<data>` blocks and declared
  untrusted; KB chunks flagged as prompt injection are never sent.
- An MPN is accepted only if it appears among the retrieved evidence candidates;
  anything else is discarded (anti-hallucination by construction). Part numbers already in
  the design are trusted too, read from the same field names grouping uses
  (`bom-core` `MPN_FIELDS`, via `registry.design_mpns`, also used for the metrics).
- MPN choices follow a line by its designator set (`runtime_base.line_key`), never by
  line number: `validate` applies them once and clears them, so renumbering (B) or a
  compose that reorders lines (A) cannot move a part onto another line, and later
  compose/repair changes are not overwritten.
- Every MPN in an agent-written line has provenance (`variant_a.attribute_mpns`): kept
  from the line's previous MPN, `parser` if every component carries it in the design
  file, otherwise the agent that wrote it (`extract_group`, `compose`, `submit_bom`),
  so it counts in the `attempted_mpn_hallucination_rate` denominator as in variant B.
- Budgets per run: LLM calls, tokens, wall time (`RunConfig`); exceeding them stops the
  graph and returns the partial BOM with a `run.budget` finding.
- Checkpointer: `TenantCheckpointSaver` (`checkpoint.py`) keeps LangGraph checkpoints and
  pending writes in `runs.graph_checkpoints` / `runs.graph_writes` (migration 0012):
  tenant-scoped with RLS, thread = run id, deleted with the run. The agent worker uses it
  for runs started through the API (`context_factory(..., checkpointer=...)`); the CLI,
  experiments and unit tests keep the in-memory checkpointer. Resume (ARCH-05, `resume.py`): the worker claims `queued -> running`; a redelivered
  message for a `running` run whose last checkpoint/state write (`created_at`, the
  heartbeat) is older than the stale threshold takes the run over and calls the runtime
  with `resume=True`: process-side state (budget, trace, evidence MPNs, findings) is restored from a per-step snapshot
  (`TenantCheckpointSaver.save_state`, namespace `bomagent.state`) and the graph continues with
  `ainvoke(None, config)` from its last checkpoint - both LangGraph variants. The result carries
  `RunOutput.resumed` (`ResumeRecord`: mode `checkpoint`/`restart`, checkpoint id, restored
  steps and LLM calls, attempt) plus a `run.resumed` trace marker; the interrupted spend stays
  in the budget and a cut-off step runs (and is traced) again. Without a checkpoint, and for
  `claude_agent_sdk_a` (no checkpoints), the run restarts from scratch and says so
  (`mode=restart`). Checkpoints are deleted when the run ends (data minimisation), but kept
  when the worker is cancelled so the redelivery can resume. Deserialisation is strict (LangGraph's safe types
  only, no pickle, no arbitrary class import).
- The SDK adapter meters usage per assistant turn, so a run stopped by the time budget is
  still billed for the turns it made.
- Claude Agent SDK adapter: agent turns are capped by the run's LLM-call budget, the loop
  stops at the time budget, token overruns are reported as `budget_exceeded`, and the BOM
  records the run's KB snapshot like the LangGraph runtimes.

## Fake provider
`fake_responder.heuristic_responder` + `bomagent_llm.chat.FakeChat` answer
deterministically (cassettes first). `fake_server` exposes it OpenAI-compatibly for the
compose stack behind LiteLLM. It tests plumbing - thesis numbers come from real models.

## Testing
`uv run pytest packages/py/agents`; CLI: `uv run bomagent run evals/fixtures/kicad/ecg-frontend --variant A --reference evals/fixtures/kicad/ecg-frontend/reference_bom.csv`
