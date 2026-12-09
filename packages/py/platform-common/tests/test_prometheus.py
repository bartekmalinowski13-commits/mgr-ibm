"""Prometheus text format of the OpenTelemetry metrics (T-33): ``/metrics`` renders what the
SDK holds, drops the tenant label and never fails the scrape."""

from __future__ import annotations

import re

import pytest

from bomagent_common import metrics
from bomagent_common.config import ServiceSettings
from bomagent_common.prometheus import PrometheusReader
from bomagent_common.telemetry import configure_telemetry, prometheus_reader


@pytest.fixture(autouse=True)
def _provider():
    configure_telemetry(ServiceSettings(service_name="test", environment="test"))


def _sample(text: str, name: str, **labels: str) -> float:
    """Value of the sample ``name`` whose labels include ``labels``."""
    for line in text.splitlines():
        if line.startswith("#") or not line.startswith(name):
            continue
        match = re.match(rf"^{re.escape(name)}(\{{(.*)\}})? (\S+)$", line)
        if not match:
            continue
        if all(f'{k}="{v}"' in (match.group(2) or "") for k, v in labels.items()):
            return float(match.group(3))
    raise AssertionError(f"no sample {name} {labels} in:\n{text}")


def test_text_format_counter_and_histogram():
    reader = prometheus_reader()
    before = reader.render()
    metrics.record_run("completed", "B", duration_s=2.0)
    metrics.record_run("completed", "B", duration_s=40.0)
    text = reader.render()
    assert "# TYPE bomagent_runs_total counter" in text
    assert "# TYPE bomagent_run_duration_s histogram" in text
    assert text.endswith("\n")
    runs = lambda t: _sample(t, "bomagent_runs_total", status="completed", variant="B")  # noqa: E731
    base = runs(before) if "bomagent_runs_total{" in before else 0.0
    assert runs(text) == base + 2
    # cumulative buckets end in +Inf equal to _count, _sum is the observed total
    count = _sample(text, "bomagent_run_duration_s_count", variant="B")
    assert _sample(text, "bomagent_run_duration_s_bucket", variant="B", le="+Inf") == count
    assert _sample(text, "bomagent_run_duration_s_sum", variant="B") >= 42.0
    buckets = [
        float(m.group(1))
        for m in re.finditer(r'bomagent_run_duration_s_bucket\{[^}]*variant="B"[^}]*\} (\S+)', text)
    ]
    assert buckets == sorted(buckets)  # cumulative, never decreasing


def test_tenant_label_is_not_exported():
    metrics.record_llm(
        model="m-x",
        tenant="11111111-2222-3333-4444-555555555555",
        llm_calls=1,
        input_tokens=10,
        output_tokens=5,
        cost_eur=0.01,
    )
    text = prometheus_reader().render()
    assert "bomagent_llm_tokens_total" in text
    assert "11111111-2222" not in text
    assert "tenant" not in text


def test_queue_depth_gauge():
    metrics.set_queue_depth("runs", ready=7, dead=2)
    metrics.set_queue_depth("ingest", ready=0, dead=0)
    text = prometheus_reader().render()
    assert "# TYPE bomagent_queue_messages gauge" in text
    assert _sample(text, "bomagent_queue_messages", queue="runs", state="ready") == 7
    assert _sample(text, "bomagent_queue_messages", queue="runs", state="dead") == 2
    assert _sample(text, "bomagent_queue_messages", queue="ingest", state="ready") == 0
    metrics.set_queue_depth("runs", ready=1, dead=0)  # a gauge: the last value wins
    assert (
        _sample(
            prometheus_reader().render(), "bomagent_queue_messages", queue="runs", state="ready"
        )
        == 1
    )


def test_llm_call_duration_histogram_has_a_model_label_only():
    metrics.record_llm_call_duration("m-latency", 1.5)
    text = prometheus_reader().render()
    assert "# TYPE bomagent_llm_call_duration_s histogram" in text
    assert _sample(text, "bomagent_llm_call_duration_s_count", model="m-latency") >= 1
    assert _sample(text, "bomagent_llm_call_duration_s_sum", model="m-latency") >= 1.5


def test_label_values_are_escaped_and_names_sanitised():
    assert PrometheusReader.escape_label('a"b\\c\nd') == 'a\\"b\\\\c\\nd'
    assert PrometheusReader.sanitise_name("http.server.duration") == "http_server_duration"
    assert PrometheusReader.sanitise_name("9lives") == "_9lives"


def test_queue_depth_expires_and_can_be_cleared(monkeypatch: pytest.MonkeyPatch):
    clock = [1000.0]
    monkeypatch.setattr(metrics, "_now", lambda: clock[0])
    metrics.clear_queue_depth()
    metrics.set_queue_depth("runs", ready=4, dead=1, ttl_s=90)
    assert 'bomagent_queue_messages{queue="runs",state="ready"} 4' in prometheus_reader().render()
    clock[0] += 91  # nobody refreshed it: the series disappears instead of freezing
    assert "bomagent_queue_messages" not in prometheus_reader().render()
    metrics.set_queue_depth("runs", ready=4, dead=1, ttl_s=90)
    metrics.clear_queue_depth()
    assert "bomagent_queue_messages" not in prometheus_reader().render()


def test_only_bomagent_families_are_exported():
    from opentelemetry import metrics as otel

    otel.get_meter("third.party").create_counter("db.client.pool_hits").add(1, {"pool": "x"})
    otel.get_meter("third.party").create_counter("bomagent_but_foreign").add(1)
    metrics.record_run("completed", "A", duration_s=1.0)
    text = prometheus_reader().render()
    assert "db_client_pool_hits" not in text
    assert "pool" not in text
    assert "bomagent_runs_total" in text


def test_label_names_starting_with_a_digit_are_prefixed():
    reader = PrometheusReader()
    assert reader._labels({"1st": "a", "ok": "b"}) == (("_1st", "a"), ("ok", "b"))
