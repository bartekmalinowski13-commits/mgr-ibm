"""T-15: BOMAGENT_CA_BUNDLE makes every outbound TLS client trust an internal CA."""

from __future__ import annotations

import ssl
from pathlib import Path

import httpx
import pytest

from bomagent_allinone import __main__ as entry

VARS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "AWS_CA_BUNDLE")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*VARS, "BOMAGENT_CA_BUNDLE"):
        monkeypatch.setenv(name, "x")  # so monkeypatch restores the original after main() writes
        monkeypatch.delenv(name)
    monkeypatch.setattr(entry.shutdown, "serve", lambda factory: None)


def _bundle(tmp_path: Path) -> Path:
    path = tmp_path / "ca.pem"
    path.write_text("not a real certificate")  # existence only: nothing parses it here
    return path


def test_ca_bundle_sets_the_trust_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    path = _bundle(tmp_path)
    monkeypatch.setenv("BOMAGENT_CA_BUNDLE", str(path))
    with caplog.at_level("INFO"):
        entry.main([])
    import os

    for name in VARS:
        assert os.environ[name] == str(path)
    assert "SSL_CERT_FILE" in caplog.text
    assert str(path) in caplog.text


def test_explicit_values_are_not_overridden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    monkeypatch.setenv("BOMAGENT_CA_BUNDLE", str(_bundle(tmp_path)))
    monkeypatch.setenv("AWS_CA_BUNDLE", "/operator/own.pem")
    entry.main([])
    assert os.environ["AWS_CA_BUNDLE"] == "/operator/own.pem"
    assert os.environ["SSL_CERT_FILE"] == str(tmp_path / "ca.pem")


def test_missing_bundle_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOMAGENT_CA_BUNDLE", str(tmp_path / "absent.pem"))
    with pytest.raises(SystemExit) as exc:
        entry.main([])
    assert "BOMAGENT_CA_BUNDLE" in str(exc.value)


def test_unset_bundle_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    entry.main([])
    assert not any(name in os.environ for name in VARS)


def test_httpx_and_stdlib_honour_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proof for the clients we build without ``verify=`` (LLM gateway, OIDC JWKS, mailer)."""
    import certifi

    monkeypatch.setenv("BOMAGENT_CA_BUNDLE", certifi.where())  # a real, parseable bundle
    entry.main([])
    assert ssl.create_default_context().cert_store_stats()["x509_ca"] > 0
    httpx.Client().close()  # builds its SSL context from SSL_CERT_FILE without error
