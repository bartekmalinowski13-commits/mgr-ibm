"""Trust an internal CA for every outbound TLS client of the process (``BOMAGENT_CA_BUNDLE``).

Sets ``SSL_CERT_FILE`` (stdlib ``ssl``, httpx), ``REQUESTS_CA_BUNDLE`` (requests) and
``AWS_CA_BUNDLE`` (botocore) to the bundle. Call before any client is created. Values the
operator set explicitly are kept.
"""

from __future__ import annotations

import logging
import os
from collections.abc import MutableMapping
from pathlib import Path

ENV_CA_BUNDLE = "BOMAGENT_CA_BUNDLE"
TRUST_VARIABLES = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "AWS_CA_BUNDLE")

_log = logging.getLogger(__name__)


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
    applied = [name for name in TRUST_VARIABLES if not target.get(name)]
    for name in applied:
        target[name] = path
    kept = [name for name in TRUST_VARIABLES if name not in applied]
    _log.info("CA bundle %s: set %s; kept operator values of %s", path, applied, kept)
    return applied
