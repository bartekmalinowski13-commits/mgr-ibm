"""Prometheus text exposition of the OpenTelemetry metrics (T-33, no new dependency).

:class:`PrometheusReader` is an SDK ``MetricReader`` that is never pushed to: ``/metrics`` calls
:meth:`PrometheusReader.render`, which collects the cumulative values and writes the text format
(version 0.0.4). The exposition is deliberately platform-level: attributes that identify a
tenant are dropped and the points that become identical are merged, so a scrape never reveals
which organisations exist or how much each one spends (per-tenant cost stays in the OTLP
pipeline and in the usage ledger).
"""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Iterable, Mapping
from typing import Any

from opentelemetry.sdk.metrics.export import (
    AggregationTemporality,
    Gauge,
    Histogram,
    MetricReader,
    Sum,
)

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
#: attribute keys never exported (tenant identity)
#: only the platform's own families are exported: third-party instrumentation (SQL pools, HTTP
#: clients) carries infrastructure detail and unbounded names
EXPORTED_PREFIX = "bomagent_"
DROPPED_LABELS = frozenset({"tenant", "tenant.id", "tenant_id"})

_INVALID = re.compile(r"[^a-zA-Z0-9_:]")
_INVALID_LABEL = re.compile(r"[^a-zA-Z0-9_]")

Labels = tuple[tuple[str, str], ...]


class PrometheusReader(MetricReader):
    """Pull-based reader; cumulative temporality (the default) is what Prometheus expects."""

    def __init__(self) -> None:
        super().__init__()  # cumulative temporality for every instrument kind
        self._lock = threading.Lock()
        self._last: Any = None

    def _receive_metrics(
        self, metrics_data: Any, timeout_millis: float = 10_000, **kwargs: Any
    ) -> None:
        self._last = metrics_data  # pull only: handed to render() by collect()

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        return None

    @staticmethod
    def sanitise_name(name: str) -> str:
        cleaned = _INVALID.sub("_", name)
        return cleaned if cleaned and not cleaned[0].isdigit() else f"_{cleaned}"

    @staticmethod
    def escape_label(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    def render(self) -> str:
        """The current values in the Prometheus text format (empty string before any data)."""
        data = self.get_metrics_data()
        families: dict[str, dict[str, Any]] = {}
        for resource_metrics in data.resource_metrics if data else []:
            for scope_metrics in resource_metrics.scope_metrics:
                for metric in scope_metrics.metrics:
                    self._add(families, metric)
        lines: list[str] = []
        for name in sorted(families):
            family = families[name]
            if family["help"]:
                lines.append(f"# HELP {name} {_escape_help(family['help'])}")
            lines.append(f"# TYPE {name} {family['type']}")
            if family["type"] == "histogram":
                lines.extend(_histogram_lines(name, family["points"]))
            else:
                for labels, value in sorted(family["points"].items()):
                    lines.append(f"{name}{_labels(labels)} {_number(value)}")
        return "\n".join(lines) + "\n" if lines else ""

    def get_metrics_data(self) -> Any:
        with self._lock:  # concurrent scrapes must not read each other's snapshot
            self._last = None
            self.collect()
            return self._last

    def _add(self, families: dict[str, dict[str, Any]], metric: Any) -> None:
        if not str(metric.name).startswith(EXPORTED_PREFIX):
            return
        data: Any = metric.data
        base = self.sanitise_name(metric.name)
        if isinstance(data, Histogram):
            if data.aggregation_temporality != AggregationTemporality.CUMULATIVE:
                return
            family = families.setdefault(
                base, {"type": "histogram", "help": metric.description, "points": {}}
            )
            for hpoint in data.data_points:
                key = self._labels(hpoint.attributes)
                merged = family["points"].get(key)
                counts = list(hpoint.bucket_counts)
                if merged is None:
                    family["points"][key] = {
                        "bounds": list(hpoint.explicit_bounds),
                        "counts": counts,
                        "sum": float(hpoint.sum),
                    }
                elif merged["bounds"] == list(hpoint.explicit_bounds):
                    merged["counts"] = [
                        a + b for a, b in zip(merged["counts"], counts, strict=True)
                    ]
                    merged["sum"] += float(hpoint.sum)
            return
        if isinstance(data, Sum):
            monotonic = data.is_monotonic and (
                data.aggregation_temporality == AggregationTemporality.CUMULATIVE
            )
            if monotonic:
                name, kind = (base if base.endswith("_total") else f"{base}_total"), "counter"
            else:
                name, kind = base, "gauge"
            family = families.setdefault(
                name, {"type": kind, "help": metric.description, "points": {}}
            )
            for spoint in data.data_points:
                key = self._labels(spoint.attributes)
                family["points"][key] = family["points"].get(key, 0.0) + float(spoint.value)
            return
        if isinstance(data, Gauge):
            family = families.setdefault(
                base, {"type": "gauge", "help": metric.description, "points": {}}
            )
            for gpoint in data.data_points:
                # same label set after dropping tenant: the last gpoint wins
                family["points"][self._labels(gpoint.attributes)] = float(gpoint.value)

    def _labels(self, attributes: Mapping[str, Any] | None) -> Labels:
        items = {
            _label_name(str(k)): str(v)
            for k, v in (attributes or {}).items()
            if str(k) not in DROPPED_LABELS
        }
        return tuple(sorted(items.items()))


def _label_name(key: str) -> str:
    cleaned = _INVALID_LABEL.sub("_", key)
    return f"_{cleaned}" if cleaned[:1].isdigit() else cleaned


def _escape_help(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\n", "\\n")


def _labels(labels: Iterable[tuple[str, str]], extra: tuple[tuple[str, str], ...] = ()) -> str:
    pairs = [*labels, *extra]
    if not pairs:
        return ""
    body = ",".join(f'{k}="{PrometheusReader.escape_label(v)}"' for k, v in pairs)
    return "{" + body + "}"


def _number(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if math.isnan(value):
        return "NaN"
    return repr(int(value)) if float(value).is_integer() and abs(value) < 1e15 else repr(value)


def _histogram_lines(name: str, points: Mapping[Labels, Mapping[str, Any]]) -> list[str]:
    lines: list[str] = []
    for labels, point in sorted(points.items()):
        running = 0
        for bound, count in zip([*point["bounds"], math.inf], point["counts"], strict=True):
            running += count
            le = "+Inf" if math.isinf(bound) else _number(float(bound))
            lines.append(f"{name}_bucket{_labels(labels, (('le', le),))} {running}")
        lines.append(f"{name}_sum{_labels(labels)} {_number(point['sum'])}")
        lines.append(f"{name}_count{_labels(labels)} {running}")
    return lines
