"""tools/perf/queue_capacity.py: refuses to run without an explicit local database."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "perf"))
import queue_capacity as qc


def test_admin_url_is_required() -> None:
    with pytest.raises(SystemExit):
        qc.main([])


def test_non_local_host_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert qc.main(["--admin-url", "postgresql+psycopg://u@db.example.com/postgres"]) == 2
    assert "non-local host" in capsys.readouterr().err


def test_zero_sizes_are_refused() -> None:
    assert (
        qc.main(["--admin-url", "postgresql+psycopg://u@localhost/postgres", "--messages", "0"])
        == 2
    )


def test_percentile() -> None:
    values = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert qc.percentile(values, 0.5) == 3.0
    assert qc.percentile(values, 0.99) == 5.0
    assert qc.percentile([], 0.5) != qc.percentile([], 0.5)  # NaN
