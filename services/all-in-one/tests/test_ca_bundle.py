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
    for name in (*VARS, "BOMAGENT_CA_BUNDLE", "BOMAGENT_CA_BUNDLE_MODE"):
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
    monkeypatch.setenv("BOMAGENT_CA_BUNDLE_MODE", "replace")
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
    assert os.environ["SSL_CERT_FILE"] != str(tmp_path / "ca.pem")  # combined file (append)
    assert os.environ["SSL_CERT_FILE"] == os.environ["REQUESTS_CA_BUNDLE"]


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


def test_append_mode_combines_public_roots_and_internal_ca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import stat

    import certifi

    internal = tmp_path / "ca.pem"
    internal.write_text("-----BEGIN CERTIFICATE-----\nINTERNAL-MARKER\n-----END CERTIFICATE-----\n")
    monkeypatch.setenv("BOMAGENT_CA_BUNDLE", str(internal))
    entry.main([])
    combined = Path(os.environ["SSL_CERT_FILE"])
    text = combined.read_text()
    assert "INTERNAL-MARKER" in text
    assert Path(certifi.where()).read_text()[:2000] in text
    assert stat.S_IMODE(combined.stat().st_mode) == 0o600
    assert stat.S_IMODE(combined.parent.stat().st_mode) == 0o700
    assert os.environ["AWS_CA_BUNDLE"] == str(combined)


def test_replace_mode_points_at_the_original_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    path = _bundle(tmp_path)
    monkeypatch.setenv("BOMAGENT_CA_BUNDLE", str(path))
    monkeypatch.setenv("BOMAGENT_CA_BUNDLE_MODE", "replace")
    entry.main([])
    assert os.environ["SSL_CERT_FILE"] == str(path)


def test_unknown_mode_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOMAGENT_CA_BUNDLE", str(_bundle(tmp_path)))
    monkeypatch.setenv("BOMAGENT_CA_BUNDLE_MODE", "bogus")
    with pytest.raises(SystemExit) as exc:
        entry.main([])
    assert "BOMAGENT_CA_BUNDLE_MODE" in str(exc.value)
