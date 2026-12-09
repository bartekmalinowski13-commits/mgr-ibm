"""Example alert rules (T-33): every metric they use is one the platform exports.

``promtool check rules`` runs in the CI job for the on-prem bundle; this test needs no binary.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from bomagent_common import metrics
from bomagent_common.config import ServiceSettings
from bomagent_common.telemetry import configure_telemetry, prometheus_reader

ALERTS = Path(__file__).resolve().parents[2] / "deploy" / "onprem" / "prometheus" / "alerts.yaml"
#: PromQL words and functions that look like identifiers but are not metric names
NOT_METRICS = {
    "absent", "sum", "by", "le", "rate", "increase", "histogram_quantile", "clamp_min",
    "and", "or", "on", "for", "up", "job", "model", "queue", "state", "status",
}  # fmt: skip


def _exprs() -> list[tuple[str, str]]:
    doc = yaml.safe_load(ALERTS.read_text(encoding="utf-8"))
    return [(r["alert"], r["expr"]) for g in doc["groups"] for r in g["rules"]]


def _exported_names() -> set[str]:
    configure_telemetry(ServiceSettings(service_name="t", environment="test"))
    metrics.record_run("completed", "A", duration_s=1.0)
    metrics.record_llm_call_duration("m", 1.0)
    metrics.set_queue_depth("runs", 1, 1)
    text = prometheus_reader().render()
    names = set(re.findall(r"^# TYPE (\S+) ", text, re.MULTILINE))
    for name in list(names):  # histogram series names
        names |= {f"{name}_bucket", f"{name}_sum", f"{name}_count"}
    return names


def test_alert_rules_reference_exported_metrics():
    exported = _exported_names()
    used: set[str] = set()
    for _alert, expr in _exprs():
        body = re.sub(r'"[^"]*"', "", expr)  # label values
        body = re.sub(r"\{[^}]*\}", "", body)  # selectors
        used |= {
            t for t in re.findall(r"[a-zA-Z_:][a-zA-Z0-9_:]*", body) if t.startswith("bomagent_")
        }
    assert used, "the rules use no bomagent_ metric"
    assert used <= exported, sorted(used - exported)


def test_rules_cover_the_required_conditions_and_are_well_formed():
    names = {a for a, _ in _exprs()}
    assert {
        "BomagentQueueBacklog",
        "BomagentDeadLetters",
        "BomagentRunFailureRatioHigh",
        "BomagentLlmLatencyP95High",
        "BomagentScrapeAbsent",
    } <= names
    doc = yaml.safe_load(ALERTS.read_text(encoding="utf-8"))
    for group in doc["groups"]:
        for rule in group["rules"]:
            assert rule["labels"]["severity"] in {"warning", "critical"}
            assert rule["annotations"]["summary"]
