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
