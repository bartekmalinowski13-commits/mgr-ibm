"""Trust an internal CA for every outbound TLS client of the process (``BOMAGENT_CA_BUNDLE``).

Sets ``SSL_CERT_FILE`` (stdlib ``ssl``, httpx), ``REQUESTS_CA_BUNDLE`` (requests) and
``AWS_CA_BUNDLE`` (botocore) to the bundle. Call before any client is created. Values the
operator set explicitly are kept.

``BOMAGENT_CA_BUNDLE_MODE``: ``append`` (default) trusts the public roots plus the internal CA, by
writing a combined private file; ``replace`` trusts the internal CA only (air-gapped plants).
"""

from __future__ import annotations

import logging
import os
import ssl
import tempfile
from collections.abc import MutableMapping
from pathlib import Path

ENV_CA_BUNDLE = "BOMAGENT_CA_BUNDLE"
ENV_MODE = "BOMAGENT_CA_BUNDLE_MODE"
TRUST_VARIABLES = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "AWS_CA_BUNDLE")

_log = logging.getLogger(__name__)


def _public_roots() -> Path | None:
    """The public root store: certifi when installed (httpx brings it), else the OS store."""
    try:
        import certifi

        return Path(certifi.where())
    except ImportError:
        cafile = ssl.get_default_verify_paths().cafile
        return Path(cafile) if cafile and Path(cafile).is_file() else None


def _combine(internal: Path) -> Path:
    """Write public roots + internal CA to a private file (dir 0700, file 0600)."""
    roots = _public_roots()
    if roots is None:
        _log.warning("%s: no public root store found; trusting the internal CA only", ENV_CA_BUNDLE)
        return internal
    directory = Path(tempfile.mkdtemp(prefix="bomagent-ca-"))  # mkdtemp is 0700
    combined = directory / "ca-bundle.pem"
    fd = os.open(combined, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(
            roots.read_bytes().rstrip(b"\n") + b"\n" + internal.read_bytes().rstrip(b"\n") + b"\n"
        )
    return combined


def apply_ca_bundle(env: MutableMapping[str, str] | None = None) -> list[str]:
    """Export the bundle to the TLS trust variables; return the names that were set.

    Exits with an error naming ``BOMAGENT_CA_BUNDLE`` when the file is missing.
    """
    target = os.environ if env is None else env
    path = (target.get(ENV_CA_BUNDLE) or "").strip()
    if not path:
        return []
    if not Path(path).is_file():
        raise SystemExit(f"{ENV_CA_BUNDLE} points to a file that does not exist: {path}")
    mode = (target.get(ENV_MODE) or "append").strip().lower()
    if mode not in {"append", "replace"}:
        raise SystemExit(f"{ENV_MODE} must be 'append' or 'replace'")
    if mode == "append":
        path = str(_combine(Path(path)))
    applied = [name for name in TRUST_VARIABLES if not target.get(name)]
    for name in applied:
        target[name] = path
    kept = [name for name in TRUST_VARIABLES if name not in applied]
    _log.info("CA bundle %s (%s): set %s; kept operator values of %s", path, mode, applied, kept)
    return applied
