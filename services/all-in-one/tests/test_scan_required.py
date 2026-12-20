"""BOMAGENT_MALWARE_SCAN_REQUIRED on the all-in-one process (T-08)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bomagent_allinone.app import Settings

BASE = {"environment": "test", "auth_mode": "local"}


def test_default_is_unchanged() -> None:
    s = Settings(**BASE)
    assert s.malware_scan_required is False


@pytest.mark.parametrize("role", ["worker", "all"])
def test_required_without_clamd_is_refused_for_roles_that_run_workers(role: str) -> None:
    with pytest.raises(ValidationError) as err:
        Settings(**BASE, role=role, malware_scan_required=True)
    assert "BOMAGENT_MALWARE_SCAN_REQUIRED" in str(err.value)
    assert "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR" in str(err.value)


def test_required_with_clamd_starts() -> None:
    s = Settings(
        **BASE,
        role="worker",
        malware_scan_required=True,
        malware_scan_clamd_addr="tcp://clamav:3310",
    )
    assert s.malware_scan_required


def test_web_role_without_workers_is_not_blocked() -> None:
    assert Settings(**BASE, role="web", malware_scan_required=True).role == "web"


def test_built_scanner_must_be_clamd_for_worker_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings says required + an address, but the worker builds its scanner from os.environ."""
    from bomagent_allinone.app import create_app
    from bomagent_common.db import make_engine
    from bomagent_ingest.scanner import ScannerNotConfiguredError

    monkeypatch.delenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", raising=False)
    settings = Settings(
        **BASE, role="worker", malware_scan_required=True, malware_scan_clamd_addr="tcp://c:3310"
    )
    engine = make_engine("postgresql+psycopg://u:p@localhost:1/db")
    with pytest.raises(ScannerNotConfiguredError) as err:
        create_app(settings, engine=engine, platform_engine=engine)
    assert "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR" in str(err.value)
