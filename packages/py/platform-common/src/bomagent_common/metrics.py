"""Application metrics (audit OPS-02), recorded through the OpenTelemetry metrics API.

Instruments are created on first use and are no-ops until :func:`configure_telemetry` installs
a meter provider, so library code can record unconditionally. Labels are bounded on purpose:
``tenant`` appears only on LLM usage (needed for cost per organisation), failure codes are
truncated, and no free text is ever a label.

| metric | type | labels |
|---|---|---|
| ``bomagent_runs_total`` | counter | status, variant |
| ``bomagent_run_duration_s`` | histogram | variant |
| ``bomagent_llm_calls_total`` | counter | model |
| ``bomagent_llm_tokens_total`` | counter | model, tenant, direction |
| ``bomagent_llm_cost_eur_total`` | counter | model, tenant |
| ``bomagent_parse_total`` | counter | outcome, code |
| ``bomagent_parse_duration_s`` | histogram | - |
| ``bomagent_malware_scan_total`` | counter | outcome (clean, infected, error) |
| ``bomagent_malware_scan_duration_s`` | histogram | - |
| ``bomagent_outbox_sent_total`` / ``bomagent_outbox_dead_total`` | counter | - |
| ``bomagent_queue_dead_total`` | counter | queue |
| ``bomagent_llm_call_duration_s`` | histogram | model |
| ``bomagent_queue_messages`` | gauge | queue, state (ready, dead) |

``tenant`` is never exported on ``/metrics`` (see :mod:`bomagent_common.prometheus`).
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from functools import lru_cache
from typing import Any

from opentelemetry import metrics
from opentelemetry.metrics import CallbackOptions, Observation

_MAX_LABEL = 64


def _label(value: object) -> str:
    return str(value)[:_MAX_LABEL] if value is not None else ""


@lru_cache(maxsize=1)
def _instruments() -> dict[str, Any]:
    meter = metrics.get_meter("bomagent")
    return {
        "runs": meter.create_counter("bomagent_runs_total", description="Finished agent runs"),
        "run_duration": meter.create_histogram(
            "bomagent_run_duration_s", unit="s", description="Wall time of an agent run"
        ),
        "llm_calls": meter.create_counter("bomagent_llm_calls_total", description="LLM calls"),
        "llm_tokens": meter.create_counter("bomagent_llm_tokens_total", description="LLM tokens"),
        "llm_cost": meter.create_counter(
            "bomagent_llm_cost_eur_total", unit="EUR", description="LLM spend"
        ),
        "parse": meter.create_counter("bomagent_parse_total", description="Design file parses"),
        "parse_duration": meter.create_histogram(
            "bomagent_parse_duration_s", unit="s", description="Wall time of a file parse"
        ),
        "malware_scan": meter.create_counter(
            "bomagent_malware_scan_total", description="Uploaded file malware scans"
        ),
        "malware_scan_duration": meter.create_histogram(
            "bomagent_malware_scan_duration_s", unit="s", description="Wall time of a malware scan"
        ),
        "outbox_sent": meter.create_counter(
            "bomagent_outbox_sent_total", description="Outbox messages delivered"
        ),
        "outbox_dead": meter.create_counter(
            "bomagent_outbox_dead_total", description="Outbox messages given up on"
        ),
        "queue_dead": meter.create_counter(
            "bomagent_queue_dead_total", description="Queue messages dead-lettered"
        ),
        "llm_call_duration": meter.create_histogram(
            "bomagent_llm_call_duration_s",
            unit="s",
            description="Wall time of one LLM request, retries and back-off included",
        ),
    }


#: how long a queue depth value is exported after it was set (the maintenance loop passes 3x its
#: sweep interval); past that the series disappears instead of showing a frozen number
QUEUE_DEPTH_TTL_S = 90.0
_queue_depth: dict[tuple[str, str], tuple[float, int]] = {}  # (queue, state) -> (expires, n)
_queue_gauge_registered = False


def _now() -> float:
    return time.monotonic()


def _observe_queue_depth(_options: CallbackOptions) -> Iterable[Observation]:
    now = _now()
    for (queue, state), (expires, value) in list(_queue_depth.items()):
        if now <= expires:
            yield Observation(value, {"queue": queue, "state": state})
        else:
            _queue_depth.pop((queue, state), None)


def _ensure_queue_gauge() -> None:
    global _queue_gauge_registered  # noqa: PLW0603 - registered once per process
    if not _queue_gauge_registered:
        _queue_gauge_registered = True
        metrics.get_meter("bomagent").create_observable_gauge(
            "bomagent_queue_messages",
            callbacks=[_observe_queue_depth],
            description="Queue messages by state (platform-wide, only while fresh)",
        )


def record_run(status: str, variant: str, *, duration_s: float) -> None:
    i = _instruments()
    i["runs"].add(1, {"status": _label(status), "variant": _label(variant)})
    if duration_s >= 0:
        i["run_duration"].record(duration_s, {"variant": _label(variant)})


def record_llm(
    *,
    model: str,
    tenant: str,
    llm_calls: int,
    input_tokens: int,
    output_tokens: int,
    cost_eur: float,
) -> None:
    i = _instruments()
    if llm_calls > 0:
        i["llm_calls"].add(llm_calls, {"model": _label(model)})
    base = {"model": _label(model), "tenant": _label(tenant)}
    if input_tokens > 0:
        i["llm_tokens"].add(input_tokens, {**base, "direction": "input"})
    if output_tokens > 0:
        i["llm_tokens"].add(output_tokens, {**base, "direction": "output"})
    if cost_eur > 0:
        i["llm_cost"].add(cost_eur, base)


def record_parse(outcome: str, code: str | None, *, duration_s: float) -> None:
    i = _instruments()
    i["parse"].add(1, {"outcome": _label(outcome), "code": _label(code)})
    if duration_s >= 0:
        i["parse_duration"].record(duration_s)


def record_malware_scan(outcome: str, *, duration_s: float) -> None:
    i = _instruments()
    i["malware_scan"].add(1, {"outcome": _label(outcome)})
    if duration_s >= 0:
        i["malware_scan_duration"].record(duration_s)


def record_outbox_sent(count: int = 1) -> None:
    if count > 0:
        _instruments()["outbox_sent"].add(count)


def record_outbox_dead() -> None:
    _instruments()["outbox_dead"].add(1)


def record_queue_dead(queue: str) -> None:
    _instruments()["queue_dead"].add(1, {"queue": _label(queue)})


def record_llm_call_duration(model: str, seconds: float) -> None:
    """Wall time of one gateway call (timing only; never inputs or outputs)."""
    if seconds >= 0:
        _instruments()["llm_call_duration"].record(seconds, {"model": _label(model)})


def set_queue_depth(queue: str, ready: int, dead: int, *, ttl_s: float = QUEUE_DEPTH_TTL_S) -> None:
    """Current depth of one queue: ``ready`` = waiting or in flight, ``dead`` = dead-lettered.
    Platform-wide, so no tenant label. The values are exported for ``ttl_s`` seconds only."""
    _ensure_queue_gauge()
    expires = _now() + ttl_s
    _queue_depth[(_label(queue), "ready")] = (expires, max(ready, 0))
    _queue_depth[(_label(queue), "dead")] = (expires, max(dead, 0))


def clear_queue_depth() -> None:
    """Forget every queue depth (this process is not the leader, or the read failed)."""
    _queue_depth.clear()
