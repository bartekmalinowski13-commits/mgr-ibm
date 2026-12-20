# ADR-0024: Local LLM serving and an egress policy for model calls

Status: Proposed · 2026-12-09 (night audit `docs/audit/onprem/`; pending acceptance)

## Context
ADR-0006 routes every model call through LiteLLM to EU-hosted providers (Bedrock EU, Azure OpenAI EU Data Zone,
Mistral) and checks residency with `eu_guard`. On-prem customers, especially air-gapped ones, cannot or will not
send design data to any provider; they will run models on their own GPUs. The catalogue already knows
`residency: local` models (Ollama entries in `packages/py/llm/src/bomagent_llm/catalog/models.yaml`), but they are
marked "developer machines only".

## Decision
- The application keeps one contract: **an OpenAI-compatible chat/embeddings endpoint**. On-prem the default
  endpoint is a **local model server - vLLM** for GPU production installs, **Ollama** for evaluation and small
  installs - optionally behind the bundled LiteLLM when a customer mixes local and EU-hosted models.
- `eu_guard` becomes an **egress policy** with modes: `local-only` (every enabled model has `residency: local` and
  the endpoint resolves to a private or loopback address; startup fails otherwise), `eu` (today's behaviour), and
  no third mode. On-prem installs default to `local-only`.
- **Model licences:** recommended weights must allow commercial use and redistribution (Apache-2.0 or MIT, e.g.
  Qwen3, Mistral Small, gpt-oss). Weights under bespoke licences (Llama community licence) need legal review;
  non-commercial weights are never listed. The catalogue records the licence per model.
- **Embeddings run locally** with a 1024-dimension multilingual model (e.g. BGE-M3, multilingual-e5-large, both
  MIT) so the `vector(1024)` schema and HNSW index stay; the hashing fallback stays forbidden outside local/test.
- The thesis matrix {A, B} x {closed, open} is unchanged; on-prem runs are a deployment choice, not an experiment
  arm, unless the owner adds one explicitly.

## Consequences
GPU sizing becomes part of the install guide; structured-output quality of local models must be measured with the
eval harness before a model is marked `verified`. No customer data leaves the site in `local-only` mode, which is
the strongest argument in a security review.

## Alternatives considered
Ship a bundled model in the image (tens of GB, licence redistribution per customer, update cadence tied to ours);
call provider SDKs directly (scatters policy, ADR-0006 rejected it); require an EU cloud model (rejected by
air-gapped customers).
