"""BOMAGENT_MALWARE_SCAN_REQUIRED (T-08): a real scanner is mandatory when the flag is on."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bomagent_ingest.app import Settings, build_handler
from bomagent_ingest.scanner import (
    ClamdScanner,
    EicarScanner,
    ScannerNotConfiguredError,
    ensure_real_scanner,
    ensure_scanner_configured,
)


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


def test_required_with_clamd_starts() -> None:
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


def test_messages_never_contain_a_credential() -> None:
    secret = "hunter2-fake-credential"
    with pytest.raises(ValidationError) as err:  # blank-but-padded address carrying junk is refused
        Settings(malware_scan_required=True, malware_scan_clamd_addr="   ")
    assert secret not in str(err.value)
    with pytest.raises(ScannerNotConfiguredError) as err2:
        ensure_real_scanner(EicarScanner())  # address is in the env, never in the message
    assert "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR" in str(err2.value)
    assert "BOMAGENT_MALWARE_SCAN_REQUIRED" in str(err2.value)


def test_a_built_scanner_that_is_not_clamd_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings says required + an address, but the scanner is built from os.environ."""
    secret = "hunter2-fake-credential"
    monkeypatch.delenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", raising=False)
    settings = Settings(
        malware_scan_required=True,
        malware_scan_clamd_addr=f"tcp://user:{secret}@clamav:3310",
        database_url="postgresql+psycopg://u:p@localhost/db",
        object_store_dir="/tmp/bomagent-t08-objects",
    )
    with pytest.raises(ScannerNotConfiguredError) as err:
        build_handler(settings)
    assert secret not in str(err.value)
    assert "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR" in str(err.value)
    ensure_real_scanner(ClamdScanner("tcp://clamav:3310"))  # a real one passes
