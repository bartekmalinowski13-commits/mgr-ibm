# bomagent-llm (`bomagent_llm`)

**Responsibility:** the only way the platform talks to models - through the LiteLLM
gateway (ADR-0006).

## Public interface
- `catalog.load_catalog()` - `models.yaml`: every model has `license_class`
  (`closed`/`open-weight`), `residency` (`eu-region`/`eu-geo`/`local`), tier, costs.
  `Catalog.get(id)` refuses unknown, disabled or **unverified** models: real model IDs
  ship `enabled: false, verified: false` until a human checks regional availability.
- `embeddings.GatewayEmbeddings` (OpenAI-compatible `/v1/embeddings` of the gateway,
  batched, OTel `gen_ai.*` spans) and `HashingEmbeddings` (deterministic, tests/offline).

- `chat.GatewayChat` - `/v1/chat/completions` with `response_format=json_schema`,
  GenAI OTel spans, `Usage` with cost from the catalogue. Each call gets a time budget sized
  to its `max_tokens` (`call_timeout_s`, capped at `CALL_TIMEOUT_MAX_S`), sent to LiteLLM as
  the per-request `timeout`; the gateway config sets `request_timeout` to that cap and
  `num_retries: 0` - transient errors (429/5xx/connect) are retried here, a timed-out
  generation is never repeated. `structured()` validates against a
  Pydantic schema (one retry); `FakeChat` replays cassettes (`record_cassette`) or a
  scripted responder - CI never calls a real model. `RecordingChat` wraps a real client and
  stores responses + usage under `tests/cassettes/<model>/` (`bomagent record`, owner-run);
  replay with `bomagent run --cassettes` (any catalogue model: for a real model the replay is
  replay-only, `FakeChat(None, ...)`, and a missing recording raises `CassetteMissError`
  instead of falling back to a heuristic answer). Failed calls carry `LlmError.billing`:
  `metered` (provider usage), `estimated` (timeout/408 - the provider bills it, prompt tokens
  estimated and priced, a lower bound) or `unbilled` (rejected/undelivered - an explicit 0);
  an empty or `finish_reason=length` reply is a paid failure. The nightly real-model job is
  `.github/workflows/nightly-evals.yml` (no-op without the gateway secrets).

- `eu_guard` - EU-only enforcement: `check_catalog` (enabled entries) and
  `check_gateway_config` (rendered LiteLLM config: Bedrock `eu.` profiles and EU regions,
  EU Azure regions, only api.eu.mistral.ai (never api.mistral.ai) / Azure / EU Bedrock endpoints, no DashScope).
  `gateway_config.render` raises `EuResidencyError` on any violation.

## Egress policy
`eu_guard.EgressPolicy` is `"eu"` (today's behaviour: the checks above) or `"local-only"`
(air-gapped customers running their own vLLM/Ollama/LiteLLM, ADR-0024). Two pure helpers,
no DNS lookups, standard library only; nothing calls them yet (a later task wires them in):
- `is_private_endpoint(url, allowed_hosts=())` - true for loopback / RFC 1918 / RFC 4193 /
  link-local IP literals (IPv4-mapped IPv6 is unwrapped), single-label host names (`vllm`),
  `.internal` / `.local` / `.lan` / `.home.arpa` names, and hosts matched by `allowed_hosts`
  (`.corp.example` = suffix on a label boundary, `llm.corp.example` = exact). Host names are
  compared case-insensitively, a trailing dot is ignored; credentials in the URL are not part
  of the host.
- `check_local_only(models, endpoints, allowed_hosts=())` - problems for every enabled model
  whose `residency` is not `local` and every non-empty endpoint (`name -> url`) that is not
  private. Messages name the setting and host only, never credentials or paths.

## Testing
`uv run pytest packages/py/llm`
