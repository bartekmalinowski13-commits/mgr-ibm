# Frozen experiment inputs

`expected-hashes.json` pins every input that defines the thesis experiment (`bomagent experiment`,
configs in `evals/experiments/*.yaml`). The test
`packages/py/cli/tests/test_experiment_frozen.py` recomputes them on every run and fails on any drift.

| Key | What is pinned |
|---|---|
| `prompts` | full version (`version+sha8`) of every prompt id in `PROMPT_IDS`, as in the run manifest |
| `rule_pack` | `PACK_VERSION` and sha256 of each rule pack source file (`base.py`, `core_v1.py`) |
| `configs` | sha256 of every `evals/experiments/*.yaml` |
| `sampling` | `DEFAULT_TEMPERATURE` |
| `retrieval` | embedding class and dimensions, reranker class, default `kb_k` (values, not source files) |
| `catalogue` | sha256 of the canonical JSON dump of each model catalogue entry used by the configs |
| `datasheets` | retrieval corpus: the manifest `kb_snapshot_id` and sha256 over all files of `evals/fixtures/datasheets` |
| `designs` | sha256 of each file of every design directory the configs reference (dotfiles and `__pycache__` are ignored; a missing design path fails the test) |

## When the test fails

A failure means an experiment input changed. If that was not intended (a refactor, an on-prem change), revert it.
If it was intended, it is a new experiment version: previous results are no longer comparable.

1. Record the reason (ADR or `docs/DECISIONS_LOG.md`).
2. Regenerate: `uv run python packages/py/cli/tests/test_experiment_frozen.py`.
3. Commit the JSON together with the change, in a dedicated commit, and say which key changed.

Never edit the JSON by hand to make a build green.

`.gitattributes` marks `evals/fixtures/**` and `evals/experiments/**` as `-text`, so a CRLF checkout cannot change the byte hashes. Keep it that way.
