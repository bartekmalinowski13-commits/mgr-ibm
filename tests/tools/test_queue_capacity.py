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


def test_scratch_database_is_dropped_when_migration_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    from sqlalchemy import create_engine, make_url, text

    admin = os.environ.get("BOMAGENT_TEST_DATABASE_URL")
    if not admin:
        pytest.skip("BOMAGENT_TEST_DATABASE_URL not set")
    created: list[str] = []
    real_prepare = qc.prepare_database

    def prepare(url: str, pwds: dict[str, str]) -> None:
        created.append(make_url(url).database or "")
        real_prepare(url, pwds)

    def boom(_url: str) -> None:
        raise RuntimeError("migration failed")

    monkeypatch.setattr(qc, "prepare_database", prepare)
    monkeypatch.setattr(qc, "upgrade", boom)
    with pytest.raises(RuntimeError, match="migration failed"):
        qc._scratch_database(admin)
    assert len(created) == 1
    eng = create_engine(
        make_url(admin).set(drivername="postgresql+psycopg"), isolation_level="AUTOCOMMIT"
    )
    with eng.connect() as conn:
        found = conn.scalar(
            text("SELECT count(*) FROM pg_database WHERE datname = :n"), {"n": created[0]}
        )
    eng.dispose()
    assert found == 0
