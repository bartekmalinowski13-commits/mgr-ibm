# On-prem night run Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the on-prem blockers that need no owner input: secure defaults, secrets from files, an egress
policy for local models, a filesystem object store, generic OIDC sign-in, an on-prem compose bundle, a support
bundle, quality gates and the first designer-facing quick wins - without changing `main` or the thesis experiment.

**Architecture:** Every change is opt-in configuration or applies only to the production image/profile; defaults for
`local`/`test`/`dev`, CI and the experiment CLI stay as they are. New code sits behind the existing seams
(`ServiceSettings`, `make_object_store`, `eu_guard`, all-in-one `/config.json`, `bomagent-ops`).

**Tech Stack:** Python 3.12+ (uv workspace, FastAPI, pydantic-settings, SQLAlchemy async, pytest), React + Vite +
TypeScript (vitest, biome), Docker Compose.

**Spec:** `docs/audit/onprem/02_AUDIT_EN.md` (findings ONP-xx), `docs/audit/onprem/01_QUESTIONS_AND_ASSUMPTIONS.md`,
`docs/adr/0022`-`0025` (Proposed), task table `docs/audit/onprem/03_TASKS.md`.

## Global Constraints

- Work on your own branch `feat|fix|chore/T-xx-<desc>` cut from `audit/onprem-2026-12-09`, in your own git worktree
  `.claude/worktrees/onprem-T-xx`. Never touch `main`; never push; never force anything.
- `CLAUDE.md` rules apply: tenant isolation (RLS, tenant context) is untouchable; no real LLM keys; no secrets in
  code or tests (placeholders like `ci-app` are fine); no deploys, no cloud resources.
- Thesis safety: do NOT change `packages/py/agents`, `packages/py/rules`, prompt files, parsing logic in
  `packages/py/cad-parsers`, `packages/py/llm/src/bomagent_llm/catalog/models.yaml`, retrieval defaults or the
  `bomagent experiment` command. Task 1's pin test must stay green.
- Default behaviour for `BOMAGENT_ENVIRONMENT` in `local`/`test`/`dev` and for CI stays unchanged unless the task
  says otherwise. New settings use the `BOMAGENT_` prefix and are read through the existing pydantic-settings classes.
- No new third-party runtime dependency.
- Python: `mypy --strict` (check with `--platform linux`), `ruff check`, `ruff format`, `lint-imports` clean.
  TypeScript: `biome`, `tsc`, `vitest` clean.
- API errors are RFC 9457 problem+json through the existing `ProblemError`; data-changing operations emit an audit
  event through the existing audit helper.
- Error messages and logs never contain a secret value (name the setting, never print its value).
- Update the README of every module whose public interface or settings change.
- DB-backed tests: `BOMAGENT_TEST_DATABASE_URL=postgresql+psycopg://postgres@localhost:54329/postgres`
  (a local PostgreSQL 17 + pgvector is running).
- English everywhere; Conventional Commits; every commit message ends with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; git author must be `bartekmalinowski13@gmail.com`.

## Review Focus

1. A secret value leaking into an exception message, a log line, `repr()` or a support bundle.
2. Path traversal or a key outside the tenant prefix in the filesystem object store (`../`, absolute paths, symlinks).
3. A change in default `local` behaviour that breaks `just demo`, the existing tests or the CI all-in-one job.
4. Any change in experiment outputs (the pin test of Task 1 must stay green without edits to its expected values).
5. Cross-tenant access through a new or extended endpoint (evidence export, export columns, support bundle).

---

### Task 1: Thesis pin test for the frozen experiment configuration (T-21, ONP-25)

**Files:**
- Create: `packages/py/cli/tests/test_experiment_frozen.py`
- Create: `evals/experiments/frozen/expected-hashes.json`
- Create: `evals/experiments/frozen/README.md`

**Interfaces:** Produces the JSON file with keys `prompts` (prompt id -> full version string), `rule_pack`
(`PACK_VERSION` and a sha256 of the rule pack source file), `catalogue` (sha256 of the canonical JSON dump of every
catalogue entry used by `evals/experiments/*.yaml` configs), `datasheets` (sha256 over the sorted file list and bytes of
`evals/fixtures/datasheets`), `designs` (sha256 per design file referenced by the experiment configs, where present).

- [ ] Step 1: Read `packages/py/cli/src/bomagent_cli/experiment.py` (`_manifest`, `PROMPT_IDS` or equivalent) and the
  prompt loader in `packages/py/agents` to find how prompt versions, rule pack version and catalogue entries are
  read today. Reuse those functions; do not re-implement hashing of prompts.
- [ ] Step 2: Write the test `test_frozen_experiment_inputs_match_the_committed_hashes` computing every value above
  and comparing to the JSON; on mismatch the assertion message names the key and says "a change here is a new
  experiment version: update evals/experiments/frozen/expected-hashes.json in a dedicated commit".
- [ ] Step 3: Write `test_expected_hashes_file_lists_every_prompt` (every id the experiment uses is present).
- [ ] Step 4: Generate the JSON from the current tree (a small helper in the test module guarded by
  `if __name__ == "__main__":`), run the tests: PASS.
- [ ] Step 5: Prove the guard works: temporarily edit one fixture byte, run, see FAIL, revert (record in the report).
- [ ] Step 6: README explains when and how to update the file. Commit `test(eval): pin the frozen experiment inputs`.

### Task 2: Secrets from files and refusal of well-known default secrets (T-01, ONP-06, ONP-02)

**Files:**
- Create: `packages/py/platform-common/src/bomagent_common/secret_files.py`
- Modify: `packages/py/platform-common/src/bomagent_common/config.py`
- Test: `packages/py/platform-common/tests/test_secret_files.py`
- Modify: `packages/py/platform-common/README.md`

**Interfaces:**
- `class SecretFileSettingsSource(PydanticBaseSettingsSource)`: for every field `x` of the settings class, if
  `BOMAGENT_X_FILE` is set, the field value is the file's content with one trailing newline removed.
  If both `BOMAGENT_X` and `BOMAGENT_X_FILE` are set: raise `ValueError("set either BOMAGENT_X or BOMAGENT_X_FILE, not both")`.
  Unreadable file: `ValueError` naming the variable and the path, never the content.
- `ServiceSettings.settings_customise_sources(...)` adds the source so every subclass (api, all-in-one, workers)
  inherits it. Priority: init kwargs > env > file source > defaults.
- `KNOWN_DEFAULT_SECRETS: frozenset[str] = frozenset({"local-admin", "local-migrator", "local-app", "local-platform", "sk-local-only", "local-clickhouse", "local-valkey", "changeme", "postgres", "password"})`
- `def refuse_known_default_secrets(settings: BaseSettings) -> None`: when `settings.environment` is not
  `local`/`test`, inspect every field whose name ends with `password`, `_key`, `secret` or `token`, and the password
  part of every field ending with `_url` (parse with `urllib.parse`); raise `ValueError("<field> uses a well-known
  default value; set a generated secret (see docs/platform/runbooks/onprem/install.md)")`. Called from a
  `model_validator(mode="after")` on `ServiceSettings`.

- [ ] Step 1: Tests first: `test_value_is_read_from_the_file`, `test_trailing_newline_is_stripped_once`,
  `test_env_and_file_together_are_refused`, `test_unreadable_file_names_the_variable_not_the_content`,
  `test_subclass_settings_inherit_file_support` (define a subclass with `llm_gateway_key`),
  `test_known_default_password_refused_outside_local` (dev and prod), `test_known_default_allowed_in_local_and_test`,
  `test_default_password_inside_database_url_is_refused`, `test_error_message_never_contains_the_secret`.
- [ ] Step 2: Run: FAIL. Implement. Run: PASS. Run the whole `packages/py/platform-common` suite and
  `services/api/tests` + `services/all-in-one/tests` (they construct settings): PASS.
- [ ] Step 3: README section "Secrets from files". Commit `feat(platform-common): read secrets from files and refuse well-known defaults`.

### Task 3: Secure-by-default all-in-one image and a startup security posture line (T-02, ONP-02)

**Files:**
- Modify: `deploy/docker/allinone.Dockerfile` (runtime stage: `ENV BOMAGENT_ENVIRONMENT=prod`)
- Create: `services/all-in-one/src/bomagent_allinone/posture.py`
- Modify: `services/all-in-one/src/bomagent_allinone/app.py` (one call at startup; include `posture` in the existing `/readyz` payload)
- Test: `services/all-in-one/tests/test_posture.py`
- Modify: `services/all-in-one/README.md`

**Interfaces:** `def security_posture(settings: Settings, app_state: Any) -> dict[str, str | bool]` with keys
`environment`, `auth_mode`, `object_store` (`s3`|`fs`|`memory`), `queue` (`sqs`|`postgres`|`memory`), `llm`
(`gateway`|`fake`), `embeddings` (`gateway`|`hashing`), `malware_scanner` (`clamd`|`eicar-only`), `audit_anchors`
(`none`|`file`|`s3`), `client_ip_header` (bool), `mfa_enforced` (bool). Logged once at startup as structured event
`security_posture` (level WARNING when any of: memory store/queue, fake llm, eicar-only, no anchors, no client IP
header, outside local/test; otherwise INFO). Values only, never secrets.

- [ ] Step 1: Check `.github/workflows/pr.yml` all-in-one job, `deploy/supabase/fly.toml`, `deploy/compose/compose.yaml`
  set `BOMAGENT_ENVIRONMENT` explicitly for every container run of this image (they do for `serve`: dev/local).
  For `migrate`/`bootstrap` runs in `pr.yml` that do not set it, confirm those commands do not depend on the
  environment; if they do, add `-e BOMAGENT_ENVIRONMENT=dev` there. Record the finding in the report.
- [ ] Step 2: Tests: `test_posture_reports_demo_settings_in_local`, `test_posture_flags_weak_settings_as_warning_outside_local`,
  `test_posture_never_contains_secret_values` (set a database password and assert it is absent from the dict and the
  log record), `test_readyz_includes_posture`. FAIL, implement, PASS.
- [ ] Step 3: Dockerfile ENV line with a comment: "secure by default: the shipped image is production unless the
  operator says otherwise (ADR-0022)". README documents the posture line.
- [ ] Step 4: Run `services/all-in-one/tests` and `services/api/tests`: PASS. Commit
  `feat(all-in-one): production by default in the image and a security posture line`.

### Task 4: Egress policy `local-only` checks in the LLM package (T-04a, ONP-03, ADR-0024)

**Files:**
- Modify: `packages/py/llm/src/bomagent_llm/eu_guard.py`
- Test: `packages/py/llm/tests/test_egress_policy.py`
- Modify: `packages/py/llm/README.md`

**Interfaces:**
- `EgressPolicy = Literal["eu", "local-only"]`
- `def is_private_endpoint(url: str, allowed_hosts: Sequence[str] = ()) -> bool`: True when the host is an IP literal
  that is loopback, private (RFC 1918 / RFC 4193), or link-local; or a single-label hostname (no dot, e.g. `vllm`,
  `litellm`); or ends with `.internal`, `.local`, `.lan`, `.home.arpa`; or equals / ends with an entry of
  `allowed_hosts` (entries starting with `.` are suffixes, others exact host names). No DNS lookups.
- `def check_local_only(models: Iterable[ModelSpec], endpoints: Mapping[str, str | None], allowed_hosts: Sequence[str] = ()) -> list[str]`:
  problems for every *enabled* model whose `residency` is not `local`, and for every non-empty endpoint (name ->
  URL) that is not private. Message format like the existing checks in the module.
- Existing functions and their behaviour are unchanged (the `eu` mode is today's behaviour).

- [ ] Step 1: Tests: `test_loopback_and_rfc1918_are_private`, `test_single_label_compose_service_is_private`,
  `test_public_cloud_hosts_are_not_private` (api.mistral.ai, bedrock-runtime.eu-central-1.amazonaws.com,
  openai.azure.com host), `test_allowed_host_suffix_makes_a_corporate_host_private` (`llm.corp.example` with
  `.corp.example`), `test_ipv6_ula_is_private`, `test_enabled_cloud_model_is_a_problem_in_local_only`,
  `test_disabled_cloud_model_is_ignored`, `test_public_endpoint_is_a_problem`, `test_empty_endpoint_is_ignored`,
  `test_existing_eu_checks_unchanged` (call an existing check on the shipped catalogue, same result as before).
- [ ] Step 2: FAIL, implement, PASS; run `packages/py/llm` tests and Task 1's pin test: PASS.
- [ ] Step 3: README section "Egress policy". Commit `feat(llm): local-only egress policy checks`.

### Task 5: Filesystem object store for single-host installs (T-09, ONP-04, Q16)

**Files:**
- Create: `packages/py/platform-common/src/bomagent_common/fs_storage.py`
- Modify: `packages/py/platform-common/src/bomagent_common/storage.py` (`make_object_store`)
- Modify: `packages/py/platform-common/src/bomagent_common/config.py` (`object_store_dir: str | None = None`)
- Test: `packages/py/platform-common/tests/test_fs_storage.py`
- Modify: `packages/py/platform-common/README.md`

**Interfaces:**
- `class FileObjectStore` implementing the `ObjectStore` protocol of `storage.py`: root = `Path(object_store_dir) / bucket`;
  keys validated with the same `_check(key, enforce_tenant)` as the other stores; resolved path must stay inside the
  root (refuse `..`, absolute keys, NUL, and symlinks escaping the root: compare `resolve()` results); writes are
  atomic (write to a temp file in the same directory, `os.replace`), files created `0o600`, directories `0o700`;
  `get` of a missing key raises the same exception type `InMemoryObjectStore.get` raises; `delete` of a missing key is a no-op
  (match `InMemoryObjectStore`); `presign_put`/`presign_get` raise `PresignUnsupportedError(NotImplementedError)`
  (new, defined in `storage.py`) with a message pointing to the S3-compatible store.
- `make_object_store(settings, bucket, *, enforce_tenant=True) -> ObjectStore`: returns `FileObjectStore` when
  `settings.object_store_dir` is set, otherwise today's `S3ObjectStore`. Callers keep working (check mypy over all
  services; adjust only type annotations if a caller declared `S3ObjectStore`).

- [ ] Step 1: Tests: `test_put_get_roundtrip`, `test_put_file_streams_without_reading_all` (use a large BytesIO and
  check content), `test_key_outside_tenant_refused`, `test_parent_traversal_refused`, `test_absolute_key_refused`,
  `test_symlink_escape_refused` (create a symlink inside the root pointing outside), `test_write_is_atomic_and_private`
  (mode 0o600), `test_delete_missing_is_noop`, `test_presign_is_unsupported`, `test_factory_picks_fs_when_dir_set`,
  `test_factory_keeps_s3_by_default`. If a shared store contract test exists in the package, run it against the new store too.
- [ ] Step 2: FAIL, implement, PASS; run platform-common and all service test suites (mypy over all 16 packages).
- [ ] Step 3: README row for `fs_storage` and `BOMAGENT_OBJECT_STORE_DIR`; note "org export download links need an
  S3-compatible store until an API-served download exists". Commit `feat(platform-common): filesystem object store for single-host installs`.

### Task 6: All-in-one serves a generic OIDC sign-in config and a configurable CSP (T-03, ONP-01, ONP-05)

**Files:**
- Modify: `services/all-in-one/src/bomagent_allinone/app.py` (`Settings`, `config_json`, `spa_csp`, response headers)
- Test: `services/all-in-one/tests/test_oidc_config.py` (new) and the existing CSP test in `test_allinone.py`
- Modify: `services/all-in-one/README.md`

**Interfaces:**
- New settings: `oidc_client_id: str | None`, `oidc_redirect_uri: str | None`, `oidc_scopes: str = "openid profile email"`,
  `csp_connect_src: str = ""` (space-separated extra origins), `auth_mode` gains the value `"oidc"`.
- `/config.json` when `auth_mode == "oidc"`: `{"auth": {"mode": "oidc", "issuer": <BOMAGENT_OIDC_ISSUER>, "clientId": ..., "redirectUri": ..., "scopes": ...}, ...runtime}`;
  404 problem when issuer or client id is missing. `local` and `supabase` responses unchanged.
- `spa_csp(connect_origins: Sequence[str]) -> str`: `connect-src 'self'` + the Supabase origin (if configured) +
  the OIDC issuer origin (scheme://host[:port] of `BOMAGENT_OIDC_ISSUER`, if auth_mode is oidc) + `csp_connect_src`
  entries. Each extra entry must be an `https://` origin (or `http://` with a private host, reuse
  `bomagent_llm.eu_guard.is_private_endpoint` only if the import is allowed by import-linter; otherwise a small local
  helper) - invalid entries fail at startup with a message naming the setting.
- Add response headers on SPA and API responses served by the all-in-one app: `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, `Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=()`,
  `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-origin`. Keep the existing CSP
  directives otherwise (style-src 'unsafe-inline' stays tonight; removal is task T-32).

- [ ] Step 1: Tests: `test_config_json_oidc_mode`, `test_config_json_oidc_missing_client_is_404`,
  `test_csp_allows_the_issuer_origin_in_oidc_mode`, `test_csp_extra_origins`, `test_invalid_extra_origin_fails_startup`,
  `test_security_headers_present_on_spa_and_api`, existing supabase/local config tests still pass.
- [ ] Step 2: FAIL, implement, PASS; run `services/all-in-one/tests`, `services/api/tests`. Commit
  `feat(all-in-one): generic OIDC sign-in config, configurable CSP origins and security headers`.

### Task 7: SPA signs in with any OIDC provider through discovery and PKCE (T-31a, ONP-01)

**Files:**
- Modify: `apps/web/src/lib/oidc.ts` (and the auth-config type wherever `AuthConfig` is defined)
- Modify: the sign-in screen that handles `mode: "oidc"` (find it from `AuthConfig` usage) and `AuthCallbackScreen.tsx`
- Test: `apps/web/src/lib/oidc.test.ts` (new or extend)
- Modify: `apps/web/src/locales/en.json`, `pl.json` only if new UI strings are needed

**Interfaces:** `AuthConfig` `oidc` variant becomes `{ mode: "oidc"; issuer: string; clientId: string; redirectUri: string; scopes?: string }`
(the server contract of Task 6). Endpoints come from `${issuer}/.well-known/openid-configuration`
(`authorization_endpoint`, `token_endpoint`, `end_session_endpoint` optional), fetched once and cached in memory.
Authorization code + PKCE (S256) + `state` + `nonce`; ID token `nonce` checked if present in the token response;
refresh via `token_endpoint` with `grant_type=refresh_token`. If the existing Cognito path uses a `domain` field,
keep it working: when the config has `domain` and no `issuer`, build today's Cognito URLs (backward compatible).
Session storage location does not change tonight (BFF is T-32).

- [ ] Step 1: Tests (vitest, `fetch` mocked): `discovery endpoints are used for authorize and token`,
  `authorize URL carries code_challenge S256, state and nonce`, `state mismatch is rejected`,
  `logout uses end_session_endpoint when present and falls back to local sign-out`,
  `legacy cognito config still builds the cognito URLs`.
- [ ] Step 2: FAIL, implement, PASS; `pnpm --filter @bomagent/web run typecheck`, `pnpm run lint`, full web vitest: PASS.
- [ ] Step 3: Commit `feat(web): sign in with any OIDC provider via discovery and PKCE`.

### Task 8: Wire the egress policy into the services (T-04b, ONP-03)

Depends on Task 4 (merged). **Files:**
- Modify: `services/api/src/bomagent_api/app.py` (Settings: `egress_policy: EgressPolicy = "eu"`, `egress_allowed_hosts: str = ""`; `allow_local_models`; startup check)
- Modify: `services/all-in-one/src/bomagent_allinone/app.py` (gateway URL https rule)
- Test: `services/api/tests/test_egress_policy_api.py`, `services/all-in-one/tests/test_egress_policy_allinone.py`
- Modify: READMEs of both services; `docs/platform/runbooks/local-models.md` (section "On-prem: local-only")

**Behaviour:** with `BOMAGENT_EGRESS_POLICY=local-only`: local models allowed (`allow_local_models=True`); the gateway
URL may be `http://` when `is_private_endpoint` accepts it (with `BOMAGENT_EGRESS_ALLOWED_HOSTS` split on commas);
at startup `check_local_only(enabled catalogue models, {"llm_gateway_url": ..., "otel_exporter_otlp_endpoint": ...,
"s3_endpoint_url": ..., "oidc_jwks_url": ..., "smtp_host": ...})` must return no problems, else `RuntimeError`
listing them. With `eu` (default) nothing changes.

- [ ] Step 1: Tests: `test_default_policy_keeps_todays_behaviour`, `test_local_only_allows_local_models`,
  `test_local_only_accepts_http_gateway_on_private_host`, `test_local_only_refuses_public_gateway`,
  `test_local_only_refuses_enabled_cloud_model`, `test_allowed_hosts_setting_is_honoured`.
- [ ] Step 2: FAIL, implement, PASS; run api, all-in-one, llm suites and Task 1's pin test. Commit
  `feat(api): local-only egress policy for air-gapped installs`.

### Task 9: Audit IP minimisation mode (T-05, ONP-09)

**Files:**
- Modify: `packages/py/platform-common/src/bomagent_common/request_origin.py` (or `audit.py`, where `source_ip` is set)
- Modify: `packages/py/platform-common/src/bomagent_common/config.py` (`audit_ip_mode: Literal["full", "truncated", "off"] = "full"`)
- Test: `packages/py/platform-common/tests/test_audit_ip_mode.py`
- Modify: `packages/py/platform-common/README.md`, `docs/platform/SECURITY.md` is NOT edited (docs(spec)); note in the README only.

**Behaviour:** `full` = today. `truncated` = IPv4 last octet zeroed (`/24`), IPv6 kept to `/48`. `off` = `source_ip` is
`None`. Applied before the event is hashed into the chain, so verification stays valid. Per-IP rate limiting still
uses the full address in memory (not stored).

- [ ] Step 1: Tests: `test_full_mode_keeps_the_address`, `test_truncated_ipv4`, `test_truncated_ipv6`,
  `test_off_mode_stores_none`, `test_chain_verifies_with_truncated_ips` (DB-backed if the existing audit tests are),
  `test_rate_limiter_still_sees_full_address` (if the limiter reads the same origin object).
- [ ] Step 2: FAIL, implement, PASS; run platform-common, api and isolation suites. Commit
  `feat(platform-common): configurable IP minimisation in audit events`.

### Task 10: On-prem compose bundle with static checks (T-10, ONP-04)

**Files:**
- Create: `deploy/onprem/compose.yaml`, `deploy/onprem/.env.example`, `deploy/onprem/generate-secrets.sh`,
  `deploy/onprem/README.md`, `deploy/onprem/Caddyfile` (TLS reverse proxy; internal CA or customer cert)
- Test: `tests/deploy/test_onprem_compose.py` (pure YAML/text checks; PyYAML is already in the lock if
  `import yaml` works in the workspace, otherwise parse with `json`/text and note it)

**Content:** services `postgres` (`pgvector/pgvector:pg16`, data volume, password from a secret file),
`migrate` (all-in-one image, `command: ["python", "-m", "bomagent_allinone", "bootstrap"]` or the documented
migrate/bootstrap sequence from `services/all-in-one/README.md`, runs once), `web` (`BOMAGENT_ROLE=web`), `worker`
(`BOMAGENT_ROLE=worker`), `proxy` (Caddy, ports 443/80 only published service); profiles: `clamd`
(`clamav/clamav` with a signatures volume), `ollama` (local models), `vllm` (GPU, `vllm/vllm-openai`), `keycloak`
(optional IdP). Settings: `BOMAGENT_ENVIRONMENT=prod`, `BOMAGENT_QUEUE_BACKEND=postgres`,
`BOMAGENT_OBJECT_STORE_DIR=/var/lib/bomagent/objects` (volume), `BOMAGENT_EGRESS_POLICY=local-only`,
`BOMAGENT_AUTH_MODE=oidc`, `BOMAGENT_AUDIT_ANCHOR_DIR` on its own volume, `BOMAGENT_CLIENT_IP_HEADER=X-Real-IP`
(Caddy sets it), secrets only via `*_FILE` pointing to `/run/secrets/...` (compose `secrets:` from files that
`generate-secrets.sh` creates with `openssl rand`, mode 600). Every app service: `read_only: true`, `tmpfs: /tmp`,
`cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `user: "10001:10001"`, healthcheck, `mem_limit`,
`logging` with `max-size`/`max-file`; workers on an `internal: true` network plus the DB network; images pinned by
version tag with a `# pin by digest at release` comment; LiteLLM is not bundled (the app talks to the local model
endpoint directly; mixing providers = customer adds LiteLLM per runbook).

- [ ] Step 1: Tests: `test_no_default_secret_values` (no `:-` fallback in any variable, none of
  `KNOWN_DEFAULT_SECRETS` from Task 2 appears), `test_every_app_service_is_hardened` (read_only, cap_drop ALL,
  no-new-privileges, non-root user, healthcheck, mem_limit), `test_secrets_come_from_files`
  (every `*PASSWORD*`/`*KEY*` env var ends with `_FILE`), `test_only_the_proxy_publishes_ports`,
  `test_no_aws_emulator_or_dev_only_services` (no moto, otel-lgtm, langfuse, clickhouse), `test_images_have_explicit_tags`
  (no `latest`, no untagged), `test_generate_secrets_script_uses_a_csprng_and_mode_600` (text check).
- [ ] Step 2: FAIL, write the bundle, PASS. `docker compose config` cannot run here (no disk for images): note it in the
  report. Commit `feat(deploy): on-prem compose bundle with hardened defaults`.

### Task 11: Support bundle and air-gap check commands (T-11, ONP-11)

**Files:**
- Modify: `packages/py/cli/src/bomagent_cli/ops.py` (new subcommands `bundle` and `airgap-check`)
- Test: `packages/py/cli/tests/test_ops_bundle.py`
- Modify: `packages/py/cli/README.md`

**Behaviour:**
- `bomagent-ops bundle --out <zip>`: writes `versions.json` (package versions, Python, platform), `settings.json`
  (every `BOMAGENT_*` env var name with values redacted when the name matches password/key/secret/token/url-with-credentials;
  booleans and enums kept), `database.json` (alembic head in code vs DB current revision, PostgreSQL and pgvector versions,
  per-queue message counts and oldest age - counts only), `readyz.json` (if a `--url` is given, GET `/readyz`).
  No tenant ids, no project/file names, no BOM content, no user e-mails. Uses the platform/read-only connection the
  existing `queries` subcommand uses.
- `bomagent-ops airgap-check`: prints a table of every configured outbound destination (gateway URL, OTLP, S3 endpoint,
  OIDC issuer/JWKS/userinfo, SMTP host, clamd address, anchor bucket endpoint) with `private`/`public`/`unset`
  (classification via `bomagent_llm.eu_guard.is_private_endpoint` if import-linter allows the cli -> llm import, it
  should) and exits 1 if any is `public` and `--strict` is given.

- [ ] Step 1: Tests: `test_bundle_contains_the_expected_files`, `test_bundle_redacts_secrets`
  (set `BOMAGENT_DATABASE_PASSWORD=supersecret` and a URL with a password; assert absent from every file),
  `test_bundle_has_no_tenant_data` (DB-backed: create a tenant and project with recognisable names; assert they do not
  appear), `test_airgap_check_classifies_endpoints`, `test_airgap_check_strict_exit_code`.
- [ ] Step 2: FAIL, implement, PASS; run cli suite. Commit `feat(cli): support bundle and air-gap check for on-prem operators`.

### Task 12: API on-prem switches: organisation creation, API key lifetime, upload limit (T-06, ONP-22, ONP-23, Q8)

**Files:**
- Modify: `services/api/src/bomagent_api/app.py` (Settings), the organisation-creation router/service, `services/api/src/bomagent_api/services/api_keys.py`, `services/api/src/bomagent_api/routers/projects.py` (`MAX_UPLOAD`)
- Test: `services/api/tests/test_onprem_switches.py`
- Modify: `services/api/README.md`

**Behaviour:** `BOMAGENT_ALLOW_ORGANIZATION_CREATION` (bool, default `true`): when false, `POST /v1/organizations` returns
403 problem `organization-creation-disabled` (platform/bootstrap paths unaffected). `BOMAGENT_API_KEY_MAX_DAYS` (int,
default 365): creating a key without expiry or with a longer expiry is refused with 422 problem naming the limit;
existing keys untouched. `BOMAGENT_MAX_UPLOAD_MB` (int, default 64): replaces the constant; the same limit is used
where `app.py` imports `MAX_UPLOAD`; must not exceed the parser's `MAX_FILE_BYTES` unless that is configurable too -
if not, cap at it and document.

- [ ] Step 1: Tests: `test_org_creation_can_be_disabled`, `test_org_creation_enabled_by_default`,
  `test_api_key_without_expiry_is_refused`, `test_api_key_beyond_the_cap_is_refused`, `test_api_key_within_cap_is_created`,
  `test_upload_limit_is_configurable` (small limit, upload above it -> 413 problem). Update existing tests that create
  keys without expiry only if they break, by passing an expiry.
- [ ] Step 2: FAIL, implement, PASS; run api, all-in-one and isolation suites. Commit
  `feat(api): on-prem switches for organisation creation, API key lifetime and upload size`.

### Task 13: HTTP-level cross-tenant isolation suite (T-18, ONP-16)

**Files:**
- Create: `tests/isolation/test_api_isolation.py` (marked `isolation`)
- Modify: `services/api/tests/test_org_export.py` (add `pytestmark` isolation only to the tenant-isolation test if markers allow per test)

**Behaviour:** with two tenants A and B (existing fixtures `make_tenant` and the API test client patterns from
`services/api/tests`), as a member of A call every `GET`/`PATCH`/`DELETE` route under `/v1/projects/{id}`,
`/v1/runs/{id}`, files, revisions, KB documents and exports with B's ids: expect 404 (or 403 where the API
documents it), never 200 and never B's data in the body. Build the route list from `app.routes` so new routes are
covered automatically; an explicit allowlist names routes that are not tenant-scoped (health, config, me).

- [ ] Step 1: Write the suite; run `uv run pytest -m isolation`: it must PASS on current code (it is a guard). If any
  route returns B's data, STOP and report BLOCKED with the route (that is a Critical finding for the auditor).
- [ ] Step 2: Commit `test(isolation): cross-tenant checks over every tenant-scoped HTTP route`.

### Task 14: Leader lock for the maintenance loop (T-13, ONP-19)

**Files:** Modify `services/api/src/bomagent_api/maintenance.py`; Test `services/api/tests/test_maintenance.py` (extend).
**Behaviour:** each sweep runs only while holding `pg_try_advisory_lock(<constant bigint documented in the module>)` on
the platform connection, released at the end; a replica that does not get the lock skips the sweep and logs at DEBUG.
- [ ] Tests: `test_second_replica_skips_while_the_first_holds_the_lock`, `test_lock_is_released_after_the_sweep`
  (DB-backed). FAIL, implement, PASS; run api suite. Commit `fix(api): run maintenance sweeps on one replica at a time`.

### Task 15: Internal CA bundle setting (T-15, ONP-13)

**Files:** Modify `services/all-in-one/src/bomagent_allinone/__main__.py`; Test `services/all-in-one/tests/test_ca_bundle.py`; README.
**Behaviour:** `BOMAGENT_CA_BUNDLE=<path>`: before anything else starts, if the file exists, set `SSL_CERT_FILE`,
`REQUESTS_CA_BUNDLE` and `AWS_CA_BUNDLE` to it (do not override values the operator already set explicitly; log which
were set); missing file = exit with a clear error naming the variable.
- [ ] Tests: `test_ca_bundle_sets_the_trust_variables`, `test_explicit_values_are_not_overridden`, `test_missing_bundle_fails`.
  FAIL, implement, PASS. Commit `feat(all-in-one): trust an internal CA bundle for outbound TLS`.

### Task 16: OpenAPI contract file freshness test (T-17, ONP-21)

**Files:** Test `services/api/tests/test_openapi_fresh.py`.
**Behaviour:** build the app the way the `just openapi` recipe does (read `justfile`), compare `app.openapi()` to
`services/api/openapi.json` (parsed JSON, normalised key order); failure message: "run `just openapi` and commit".
If the file is stale today, regenerate it in the same commit and say so in the report.
- [ ] Test, run, commit `test(api): fail when the committed OpenAPI contract is stale`.

### Task 17: Hermetic tool tests and gitleaks false positives (T-19, ONP-29, ONP-30)

**Files:** Modify `tests/tools/test_pilot_llm_key.py`, `tests/tools/test_pilot_llm_setup.py` (fixture `env`); Create `.gitleaksignore`.
**Behaviour:** the fixture builds `PATH` from the shim directory plus only directories that do not contain a `fly` or
`flyctl` executable (keep `bash`, `python3`, `mktemp`, coreutils reachable), and asserts `shutil.which("fly", path=PATH)`
is the shim before running the script. `.gitleaksignore` lists the two fingerprints from
`docs/audit/onprem/BASELINE.md` (get them with `gitleaks git --redact --report-format json --report-path <tmp>` and
the `Fingerprint` field), with a comment line per entry explaining the false positive.
- [ ] Run `uv run pytest tests/tools -q` on this Mac (a real `flyctl` is installed): the 12 previously failing tests PASS;
  `gitleaks git --redact .` reports no leaks. Commit `test(tools): keep the fly shims hermetic; allowlist two gitleaks false positives`.

### Task 18: Export column selection and an AI-assisted note in exports (T-25, FEAT-01, ONP-C-06)

**Files:** Modify `packages/py/bom-core/src/bomagent_bom/export.py`, `services/api/src/bomagent_api/routers/runs.py`
(CSV/XLSX routes); Tests in `packages/py/bom-core/tests/` and `services/api/tests/`.
**Behaviour:** optional query `columns=<comma-separated column ids>` on the CSV and XLSX export routes; ids are the
existing column identifiers (document them in the router docstring/OpenAPI); unknown id -> 422 problem listing valid
ids; order is kept; default (no parameter) output is byte-identical to today. XLSX gets a second sheet "About" (or a
footer row in CSV is NOT added - CSV stays machine-readable) stating "Generated with AI assistance; every value's
origin is in the provenance columns/evidence export", run id, KB snapshot id, design revision. Tenant scoping is
unchanged (same dependency as today).
- [ ] Tests: `test_default_export_is_unchanged` (compare to the current output for a fixture), `test_columns_select_and_order`,
  `test_unknown_column_is_422`, `test_xlsx_has_about_sheet`. FAIL, implement, PASS; regenerate OpenAPI if Task 16
  requires. Commit `feat(bom): choose export columns and state AI assistance in XLSX`.

### Task 19: Evidence export per run (T-26, FEAT-13, ONP-15)

Depends on Task 18 (same router). **Files:** `services/api/src/bomagent_api/routers/runs.py`, the runs service,
tests in `services/api/tests/test_evidence_export.py`; regenerate `services/api/openapi.json`.
**Behaviour:** `GET /v1/runs/{id}/evidence` (same auth/tenant dependency as the BOM export) returns JSON:
`run` (id, variant, model ids, prompt versions, rule pack version, kb_snapshot_id, design revision label, input
files manifest with sha256, started/finished), `bom_version` (id, number, content sha256), `lines[]` with each
field's provenance exactly as stored (kind, rule id + pack version, model id + prompt version, citations, user id
for corrections) and `generated_at`. No file bytes, no other tenant's data; an audit event `run.evidence_exported`.
- [ ] Tests: `test_evidence_lists_provenance_for_every_line`, `test_evidence_includes_input_manifest_and_snapshot`,
  `test_evidence_of_another_tenants_run_is_404`, `test_evidence_export_is_audited`. FAIL, implement, PASS; OpenAPI
  fresh. Commit `feat(api): evidence export of a run for design-history files`.

### Task 20: Keyboard navigation in BOM review (T-27, FEAT-02)

**Files:** `apps/web/src/...BomTable.tsx` and `ItemPanel.tsx` (find exact paths), a vitest file next to them; locale keys for the help text.
**Behaviour:** when the table has focus and no input is focused: `j`/`k` (and ArrowDown/ArrowUp) move the selected line,
`Enter` opens the item panel, `Escape` closes it, `?` shows a small shortcuts help. No acceptance/flag state tonight.
- [ ] Tests: `j three times selects the fourth line`, `k does not go above the first line`, `Enter opens the panel`,
  `keys are ignored while typing in an input`. FAIL, implement, PASS; lint/typecheck. Commit `feat(web): keyboard navigation in BOM review`.

### Task 21: German UI locale (draft) with key parity test (T-28, FEAT-18, ONP-27)

Run after Task 7 and Task 20 (they may add keys). **Files:** `apps/web/src/locales/de.json`, `apps/web/src/lib/i18n.ts`,
language picker component (find it), `apps/web/src/lib/i18n.test.ts`.
**Behaviour:** `de` selectable; every key of `en.json` exists in `de.json` and `pl.json` (test fails listing missing keys);
technical terms (BOM, MPN, footprint, DNP) stay as engineers use them in German; a header comment is not possible in
JSON, so add `docs` note in `apps/web/README.md`: "de.json is a machine-drafted translation pending native review".
- [ ] Tests: `every locale has every English key`, `German can be selected and renders a known string`. Commit
  `feat(web): German UI (draft translation) with locale key parity check`.

### Task 22: SECURITY.md for on-prem customers (T-22, ONP-10)

**Files:** Modify `SECURITY.md` (repository root; it is not under `docs/platform/`).
**Content:** reporting channel for customers without GitHub access (placeholder `security@<domain> (needs owner)`),
acknowledgement within 3 business days, triage within 10, fix targets by CVSS (Critical 7 days / actively exploited
72 h, High 30 days, Medium next minor), support period per major version (placeholder "5 years, needs owner"),
advisories with affected versions and CVE, SBOM per release (CycloneDX), the CRA duty to notify actively exploited
vulnerabilities and severe incidents within 24 h (early warning), 72 h (notification), 14 days (final report),
coordinated disclosure, safe harbour. Mark every commitment that needs the owner with `(needs owner)`.
- [ ] Commit `docs(security): vulnerability handling for on-prem customers (CRA)`.

### Task 23: Runbooks for the customer's IT (T-23, ONP-11, ONP-12)

Run after Tasks 2, 5, 8, 10, 11, 15 are merged. **Files:** `docs/platform/runbooks/onprem/{README,install,upgrade,backup-restore,tls-and-secrets,diagnostics,airgap,sizing}.md`.
**Content:** written for a customer Linux admin, using only what exists in the repo after those tasks (compose bundle,
`generate-secrets.sh`, `*_FILE`, egress policy, CA bundle, support bundle, air-gap check, migrate/bootstrap). Backup:
`pg_dump` + object directory copy + anchor directory copy in one documented order, restore order, and the known gap
(anchor epoch, T-16). Sizing: the numbers from `02_AUDIT_EN.md` section A marked "not measured". Upgrade: maintenance
window + pre-upgrade backup + migrate + restart web then worker; rollback = restore.
- [ ] Each file has a "Verified by" line naming the test or command that backs its steps, or "not yet verified".
  Commit `docs(runbooks): on-prem runbooks for customer IT`.

### Task 24: Documentation drift and ADR index (T-24, ONP-30)

**Files:** `docs/adr/README.md` (rows 0022-0025, status Proposed), `docs/platform/runbooks/README.md` (mark SaaS-only runbooks),
`deploy/compose/README.md` and `deploy/docker/README.md` (new, short), `docs/STATUS.md` (night-run entry).
`docs/platform/*` and existing ADRs are NOT edited (spec changes need the owner): drift found there
(`AS_BUILT.md` mail row, `FORMATS.md` PyMuPDF) is listed as `docs(spec)` proposals in `docs/DECISIONS_LOG.md` instead.
- [ ] Commit `docs: ADR index, runbook scope, deploy READMEs and status for the on-prem night run`.

## Next session: wave 2 (prepared 2026-12-09 03:25, not started)

Prepared after all 24 tasks were merged; not started because the session hit its usage limit (03:25-07:20)
and the night's rule allows no new task after 06:30. None needs an owner decision.

### Task 25: Trusted proxies for the client IP (T-36, ONP-17)

**Files:** `services/api/src/bomagent_api/ip_limits.py` (`raw_client_ip`), the request-origin helper in
`packages/py/platform-common/src/bomagent_common/request_origin.py` if it reads the header itself, `Settings` in
`services/api/src/bomagent_api/app.py`, tests in `services/api/tests/`.
**Behaviour:** new `BOMAGENT_TRUSTED_PROXIES` (comma-separated CIDRs, default unset = today's behaviour unchanged).
When set: the configured `BOMAGENT_CLIENT_IP_HEADER` is honoured only if the socket peer is inside a trusted CIDR;
for `X-Forwarded-For` the client is the right-most address that is not a trusted proxy (malformed entries ignored);
a request from an untrusted peer uses the peer address (a spoofed header is ignored). Rate limits and the audit
origin both use the same resolved address. Invalid CIDR -> start-up error naming the setting.
- [ ] Tests: `test_spoofed_header_from_untrusted_peer_is_ignored`, `test_xff_chain_takes_rightmost_untrusted`,
  `test_default_without_trusted_proxies_is_unchanged`, `test_invalid_cidr_fails_at_startup`. FAIL, implement, PASS.
  Commit `feat(api): trusted proxy CIDRs for the client IP`.

### Task 26: Real malware scanning required on-prem; offline signatures (T-08, ONP-08)

**Files:** `services/ingest-worker/src/bomagent_ingest/` (scanner factory/settings), the all-in-one worker wiring and
`posture.py` if it reports the scanner, `deploy/onprem/compose.yaml` + `tests/deploy/test_onprem_compose.py`,
`docs/platform/runbooks/onprem/airgap.md` (new section, additive).
**Behaviour:** new `BOMAGENT_MALWARE_SCAN_REQUIRED` (default `false` = today's behaviour). When `true` the ingest worker
(and the all-in-one worker role) refuse to start unless `BOMAGENT_MALWARE_SCAN_CLAMD_ADDR` is set; the message names both
settings. The security posture reports the scanner (`clamd` / `eicar-only` / `none`) and counts `eicar-only` as weak in
`prod`. The on-prem compose bundle sets `BOMAGENT_MALWARE_SCAN_REQUIRED=true`. Runbook: keep ClamAV signatures current
without internet (copy `main.cvd`/`daily.cvd`/`bytecode.cvd` from a connected machine or a private mirror; how to check
the signature date; what happens when clamd is down: uploads wait, fail closed).
- [ ] Tests: required + no clamd -> start-up error; required + clamd addr -> starts; default unchanged; posture label;
  compose sets the flag. Commit `feat(ingest): require a real malware scanner on-prem`.

### Task 27: Install validator (T-37, ONP-18)

**Files:** `packages/py/cli/src/bomagent_cli/ops.py` (new `check` command), `packages/py/cli/tests/`, README; fix the
stale docstring in `services/all-in-one/src/bomagent_allinone/posture.py` (the posture is not in `/readyz`).
**Behaviour:** `bomagent-ops check` validates an install from inside the container without starting the app: settings
load (incl. `*_FILE` secrets) and the same start-up checks the app runs (egress policy problems, OIDC requirements,
known default secrets), database reachable with the app role and migrations at head, object store writable (fs: write
+ delete a probe file; S3: skip with a note), clamd `PING` when configured, LLM gateway/catalogue endpoints resolve to
allowed hosts under `local-only` (no request sent to a model). Output: one line per check `OK`/`FAIL`/`SKIP` with a
reason that never contains a secret; exit code 1 on any FAIL. `/readyz` is NOT changed (unauthenticated; component
details stay out of it).
- [ ] Tests: each check's OK and FAIL path with fakes/temp dirs and the test DB; no secret in output (assert a known
  password never appears); exit codes. Commit `feat(cli): bomagent-ops check validates an install`.

## Wave 3 (added 2026-12-09 09:40; owner: "take the remaining tasks that need no decision")

Wave 2 (Tasks 25-27) runs first. Wave 3 covers the nine audit tasks that need no owner decision, plus one CI
repair found on the draft PR. Tasks run in three lanes, each lane sequential:
A = 29 -> 32 -> 37, B = 30 -> 33 -> 35, C = 31 -> 34 -> 36. Task 28 runs right after wave 2 is merged.
Global Constraints and Review Focus above still apply. Extra review focus for wave 3:

1. A secret in a log line or traceback (connection strings, bearer tokens, `*_FILE` contents) after Task 29.
2. Tenant data reaching `/metrics` labels, audit export of another tenant, or a session cookie usable cross-site.
3. A default that changes today's behaviour: every new switch is off by default except where the task says so;
   the on-prem compose bundle turns the on-prem switches on.
4. Output of the parser service is untrusted input to the worker (validated like the subprocess output).
5. CI-only verification (Helm, compose job, promtool, netns) is claimed only after the GitHub run is green.

### Task 28: CI repair after wave 2 (coverage ratchet, CodeQL)

**Files:** tests only, in `packages/py/cli/tests/` and `services/api/tests/`; `tools/coverage-baseline.json` is NOT
changed (owner-reviewed).
**Behaviour:** the PR run failed only on `tools/check_coverage.py` (cli 96.68 -> 96.01 %, api 91.29 -> 90.67 %,
tolerance 0.5 pp) and on two CodeQL `py/incomplete-url-substring-sanitization` test asserts (fixed in 1482504).
- [ ] Run `uv run pytest -m "not smoke and not e2e and not isolation" --cov --cov-report=xml` then
  `uv run python tools/check_coverage.py coverage.xml --baseline tools/coverage-baseline.json`; add tests for the
  uncovered lines added tonight (`coverage report -m` on the changed files) until it prints no FAIL.
  Commit `test: cover the on-prem paths added tonight`.

### Task 29: Structured JSON logs everywhere; traceback scrubbing; rotation guidance (T-42, ONP-28)

**Files:** `packages/py/platform-common/src/bomagent_common/logging.py`, its tests, the `x-logging` anchor in
`deploy/onprem/compose.yaml`, new `docs/platform/runbooks/onprem/logging.md`.
**Behaviour:** with `log_json` (default true) every stdlib logger (uvicorn, uvicorn.access, sqlalchemy, httpx,
alembic, litellm) renders through structlog's `ProcessorFormatter`: one JSON object per line with `timestamp`,
`level`, `logger`, `event`, `service`. Console mode (`log_json=false`) unchanged. Exception rendering goes through
`scrub_text(text: str) -> str` (URL userinfo -> `***@`, `password|passwd|pwd|secret|token|api_key|apikey=<v>`,
`Authorization: Bearer <v>`, and every value registered with `register_secret(value: str)`, min length 8); frame
locals are never rendered. `bomagent_common.secret_files` registers each secret it loads. Compose: json-file driver
with `max-size`/`max-file`; runbook: where logs go, rotation, shipping to a collector.
- [ ] Tests: `test_stdlib_logger_emits_json`, `test_uvicorn_access_log_is_json`, `test_traceback_scrubs_url_credentials`,
  `test_traceback_scrubs_registered_secret`, `test_console_mode_unchanged`, compose test for the rotation options.
  Commit `feat(common): JSON logs for every logger with traceback scrubbing`.

### Task 30: Prometheus `/metrics` and example alert rules (T-33, ONP-11)

**Files:** new `packages/py/platform-common/src/bomagent_common/prometheus.py` (an OpenTelemetry SDK `MetricReader`
that renders the Prometheus text format; no new dependency), `telemetry.py`, `metrics.py`, the `/metrics` route in
`services/api` (inherited by all-in-one), new `deploy/onprem/prometheus/alerts.yaml`, README rows.
**Behaviour:** `BOMAGENT_METRICS_ENABLED` (default false -> `/metrics` 404) and optional `BOMAGENT_METRICS_TOKEN`
(`*_FILE` supported; when set, `Authorization: Bearer` is required, compared in constant time; posture counts
"enabled without token" as weak in `prod`). New instruments: `bomagent_llm_call_duration_s` (histogram, label
`model`) recorded where `record_llm` is called (timing only, no change to LLM inputs/outputs), and
`bomagent_queue_messages` (gauge, labels `queue`, `state` = ready|dead) fed by `set_queue_depth(queue, ready, dead)`
from the maintenance loop (platform side, no tenant label). Alert rules: queue backlog, dead letters, run failure
ratio, LLM latency p95, scrape absent.
- [ ] Tests: `test_metrics_disabled_404`, `test_metrics_token_required`, `test_text_format_counter_and_histogram`,
  `test_queue_depth_gauge`, `test_alert_rules_reference_exported_metrics` (parse YAML, every metric name used exists).
  `promtool check rules` runs in the Task 34 CI job. Commit `feat(ops): Prometheus /metrics and example alert rules`.

### Task 31: Parse report, review queue, research mode (T-40, ONP-26)

**Files:** `apps/web/src/screens/ProjectScreen.tsx`, new `apps/web/src/screens/ParseReport.tsx` (+ test),
`BomScreen.tsx`, `NewRunDialog.tsx`, `StartScreen.tsx`, locales en/pl/de, all-in-one `/config.json`
(`research_mode` from `BOMAGENT_RESEARCH_MODE`, default true = today), `deploy/onprem/compose.yaml` sets it false.
**Behaviour:** each project file shows a collapsible parse report from `FileInfo.summary` (format, components,
confidence, up to 20 limitations; the generic message for a failed file). BOM screen gets a "Needs review" filter:
a line needs review when it has an `error` or `warning` finding or an empty `mpn`, `manufacturer` or `value`; a count
badge; J/K moves within the filter. With `research_mode=false` the A/B variant choice and variant badges are hidden
and new runs are created with variant `B`; the API, `bomagent experiment` and stored runs are unchanged.
- [ ] Tests (vitest): ParseReport parsed/failed, `needsReview` predicate table, NewRunDialog hides the choice and posts
  `B`, locale parity. One Playwright spec in the critical set (runs in CI `stack-smoke`).
  Commit `feat(web): parse report, review queue and research-mode variant picker`.

### Task 32: LISTEN/NOTIFY wake-up for the Postgres queue; capacity report (T-38, ONP-20)

**Files:** `packages/py/platform-common/src/bomagent_common/messaging.py` (`PostgresQueue`), its tests,
new `tools/perf/queue_capacity.py`, new `docs/audit/onprem/perf/QUEUE_CAPACITY.md`, on-prem compose env.
**Behaviour:** `BOMAGENT_QUEUE_NOTIFY` (default false: transaction poolers such as Supabase's break LISTEN). When on,
`send` runs `SELECT pg_notify('bomagent_queue', :queue)` in the sending transaction and `receive(wait_seconds>0)`
waits on a dedicated LISTEN connection, waking on a notification for its queue or after `poll_interval_s`
(fallback polling unchanged). The capacity script runs N simulated designers (producers) and M consumers against
the local database and records p50/p95/p99 enqueue-to-receive latency and throughput with notify off and on.
- [ ] Tests: `test_notify_wakes_receiver_before_poll_interval` (poll 5 s, receive returns < 0.5 s after send),
  `test_notify_off_is_unchanged`, `test_listen_connection_lost_falls_back_to_polling`. Run the script, put the numbers
  and the machine in the report. Commit `feat(common): LISTEN/NOTIFY wake-up for the Postgres queue`.

### Task 33: Audit export for SIEM (T-14, ONP-14)

**Files:** new `packages/py/cli/src/bomagent_cli/audit_export.py` (command `bomagent-ops audit-export`), tests, README,
new `docs/platform/runbooks/onprem/audit-export.md`.
**Behaviour:** `bomagent-ops audit-export --state FILE [--since ISO8601] [--format jsonl|syslog] [--output PATH|-]
[--org ID ...]`. Events are read per organisation inside `tenant_transaction` with the app role (RLS applies; no
new policy), ordered by `seq`, only `seq > state[tenant]`; `--since` filters by time when a tenant has no state.
The state file (JSON `{tenant_id: last_seq}`) is replaced atomically only after the output is flushed. JSON lines
carry the stored fields (ids, seq, created_at, action, object type/id, actor, stored source IP, hash, prev_hash).
Syslog is RFC 5424, facility 13 (log audit) severity 6 -> `<110>1`, structured data
`[bomagent@32473 tenant="..." seq="..." action="..."]` with `"`, `\` and `]` escaped, JSON as MSG. Output goes to a
file or stdout for the customer's collector; nothing is sent over the network. OTLP logs: documented as later.
- [ ] Tests: `test_jsonl_export_from_state`, `test_state_advances_only_after_write`, `test_syslog_rfc5424_and_escaping`,
  `test_export_reads_each_tenant_under_rls` (DB, two tenants), `test_no_secret_in_output`.
  Commit `feat(cli): audit export for SIEM (JSON lines, RFC 5424 syslog)`.

### Task 34: On-prem compose topology job in CI (T-43, ONP-16)

**Files:** new `.github/workflows/onprem.yml`, new `deploy/onprem/ci/` (CI env, Keycloak realm with two
organisations' users, `smoke.sh`).
**Behaviour:** on pull requests (same docs-only skip pattern as `pr.yml`) and `workflow_dispatch`: build the all-in-one
image, generate secrets with `generate-secrets.sh`, `docker compose --profile keycloak up -d --wait` with the fake LLM
provider, then: `/readyz` through Caddy, `bomagent-ops check` exits 0, `airgap-check --strict`, the worker cannot open
a TCP connection outside the compose networks, an EICAR upload is refused, org B gets 404 on org A's project over
HTTP, `promtool check rules deploy/onprem/prometheus/alerts.yaml` (from the pinned `prom/prometheus` image).
Logs are uploaded on failure. Actions pinned by SHA like the other workflows.
- [ ] Verified only by a green GitHub run on the task branch (push the branch; read the run).
  Commit `ci: on-prem compose topology job (smoke, egress, isolation over HTTP)`.

### Task 35: Helm chart, single replica (T-30, ONP-04)

**Files:** new `deploy/helm/bomagent/` (Chart.yaml, values.yaml, templates for web, worker, migrate hook Job,
ConfigMap, Secret references via `existingSecret`, NetworkPolicy, optional clamav), README; CI steps in
`.github/workflows/onprem.yml`; new `tests/deploy/test_helm_values.py`.
**Behaviour:** one replica of each workload; pods run as non-root with a read-only root filesystem, no privilege
escalation, dropped capabilities, resource requests/limits; secrets only through an existing Secret; NetworkPolicy
denies egress except the database, clamd, the LLM endpoints and the IdP from values. CI: `helm lint` and
`helm template | kube-linter lint -` with pinned actions.
- [ ] Tests: values defaults (securityContext, replicas 1, no inline secrets); CI green on the task branch.
  Commit `feat(deploy): Helm chart (single replica) with kube-linter in CI`.

### Task 36: Parser service without network (T-07, ONP-07)

**Files:** new ADR `docs/adr/0026-parser-isolation-service.md` (Proposed) + `DECISIONS_LOG.md` row, new
`services/ingest-worker/src/bomagent_ingest/parser_spool.py`, all-in-one role `parser`, `deploy/onprem/compose.yaml`
(`parser` service), new `deploy/onprem/seccomp/parser.json`, `packages/py/cad-parsers/tests/test_sandbox.py`
(strict mode only), CI env.
**Behaviour:** `BOMAGENT_PARSER_MODE=inprocess|spool` (default `inprocess` = today). In `spool` mode the worker
writes each job (files + manifest) into a fresh random 0700 directory under `BOMAGENT_PARSER_SPOOL_DIR`; the `parser`
role (compose: `network_mode: none`, read-only, tmpfs /tmp, all capabilities dropped, seccomp profile, pids and
memory limits) runs the existing sandboxed parse and writes `result.json` atomically; the worker waits with the
existing deadline, validates the result like the subprocess output, and deletes the job. Symlinks and names outside
the job directory are refused. Parsing logic and outputs are unchanged (pin test green). The netns test fails
instead of skipping when `BOMAGENT_REQUIRE_NETNS=1` (set in CI after allowing unprivileged user namespaces).
- [ ] Tests: spool round trip (server thread on a temp dir), deadline -> timeout error, malformed or oversized result
  rejected, traversal names refused, default unchanged; CI job proves the parser has no network.
  Commit `feat(ingest): parser service without network through a spool directory`.

### Task 37: Opt-in BFF session; CSP without `unsafe-inline` (T-32, ONP-05)

**Files:** new ADR `docs/adr/0027-bff-session.md` (Proposed) + `DECISIONS_LOG.md` row, new
`services/all-in-one/src/bomagent_allinone/bff.py`, a migration for a platform `auth_sessions` table (no tenant
data), the API auth dependency, `apps/web/src/lib/session.tsx` and the API client, the CSP in the all-in-one app.
**Behaviour:** `BOMAGENT_AUTH_SESSION=bff` (default `spa` = today). Routes `/auth/login` (code flow with PKCE, state,
nonce), `/auth/callback`, `/auth/session`, `/auth/logout`. The refresh token stays server-side, encrypted with
`BOMAGENT_SESSION_KEY` (`*_FILE`); the browser holds only `__Host-bomagent_session` (HttpOnly, Secure,
SameSite=Strict, Path=/). Cookie-authenticated state-changing requests need `X-CSRF-Token` bound to the session
(403 otherwise); Bearer (API keys, CLI) is unchanged. In bff mode the SPA stores no token in Web Storage. CSP drops
`'unsafe-inline'` from `style-src` once the built SPA has no inline `<style>`/`style=` markup (React style props are
CSSOM and allowed); otherwise the task records why it stays.
- [ ] Tests: login redirect parameters, callback state/nonce checks with the existing OIDC fakes, cookie attributes,
  server-side refresh, logout revokes, missing CSRF -> 403, Bearer path unchanged, SPA bff mode keeps storage empty,
  CSP header. Commit `feat(auth): opt-in BFF session with HttpOnly cookie; CSP without unsafe-inline`.
