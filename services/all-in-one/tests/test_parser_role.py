"""BOMAGENT_PARSER_MODE and the ``parser`` role of the all-in-one image (T-07, ADR-0026)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bomagent_allinone import __main__ as entry
from bomagent_allinone.app import Settings

BASE = {"environment": "test", "auth_mode": "local"}


def test_default_parser_mode_is_inprocess() -> None:
    s = Settings(**BASE)
    assert s.parser_mode == "inprocess"
    assert s.parser_spool_dir is None


def test_spool_mode_without_a_directory_is_refused_and_names_the_settings() -> None:
    with pytest.raises(ValidationError) as err:
        Settings(**BASE, parser_mode="spool")
    assert "BOMAGENT_PARSER_SPOOL_DIR" in str(err.value)


def test_spool_mode_with_a_directory_starts(tmp_path) -> None:
    s = Settings(**BASE, parser_mode="spool", parser_spool_dir=str(tmp_path))
    assert s.parser_mode == "spool"


def test_parser_role_runs_the_spool_server_and_nothing_else(monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setenv("BOMAGENT_ROLE", "parser")
    monkeypatch.setattr(
        "bomagent_ingest.parser_spool.main", lambda argv=None: calls.append(list(argv or [])) or 0
    )
    monkeypatch.setattr(entry.shutdown, "serve", lambda *_: pytest.fail("served the web app"))
    with pytest.raises(SystemExit) as exit_:
        entry.main([])
    assert exit_.value.code == 0
    assert calls == [[]]


def test_parser_role_healthcheck_is_passed_through(monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setenv("BOMAGENT_ROLE", "parser")
    monkeypatch.setattr(
        "bomagent_ingest.parser_spool.main", lambda argv=None: calls.append(list(argv or [])) or 0
    )
    with pytest.raises(SystemExit):
        entry.main(["healthcheck"])
    assert calls == [["--healthcheck"]]
