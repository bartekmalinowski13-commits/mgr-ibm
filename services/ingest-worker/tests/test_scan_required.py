"""BOMAGENT_MALWARE_SCAN_REQUIRED (T-08): a real scanner is mandatory when the flag is on."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bomagent_ingest.app import Settings
from bomagent_ingest.scanner import ScannerNotConfiguredError, ensure_scanner_configured


def test_default_is_unchanged() -> None:
    s = Settings()
    assert s.malware_scan_required is False
    assert s.malware_scan_clamd_addr is None


def test_required_without_clamd_refuses_to_start_and_names_both_settings() -> None:
    with pytest.raises(ValidationError) as err:
        Settings(malware_scan_required=True)
    text = str(err.value)
    assert "BOMAGENT_MALWARE_SCAN_REQUIRED" in text
    assert "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR" in text


def test_required_with_blank_address_is_still_refused() -> None:
    with pytest.raises(ValidationError):
        Settings(malware_scan_required=True, malware_scan_clamd_addr="   ")


def test_required_with_clamd_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    s = Settings(malware_scan_required=True, malware_scan_clamd_addr="tcp://clamav:3310")
    assert s.malware_scan_required is True


def test_env_variables_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_REQUIRED", "true")
    monkeypatch.delenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", raising=False)
    with pytest.raises(ValidationError):
        Settings()
    monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", "tcp://clamav:3310")
    assert Settings().malware_scan_required is True


def test_helper_not_required_never_raises() -> None:
    ensure_scanner_configured(required=False, address=None)


def test_helper_message_never_contains_the_address() -> None:
    with pytest.raises(ScannerNotConfiguredError) as err:
        ensure_scanner_configured(required=True, address="")
    assert "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR" in str(err.value)
