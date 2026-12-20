"""The address a request came from, available to audit emission (audit SEC-04).

The API sets it once per request (from the trusted edge header, see ``bomagent_api.ip_limits``)
and :func:`bomagent_common.audit.emit_audit` records it in ``audit.events.source_ip``, so no
handler has to pass it around. Only a single valid IP address is ever stored: the column is
``inet`` and a bad value would fail the audit insert, and with it the request.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

AuditIpMode = Literal["full", "truncated", "off"]

_source_ip: ContextVar[str | None] = ContextVar("source_ip", default=None)
_ip_mode: ContextVar[AuditIpMode] = ContextVar("audit_ip_mode", default="full")


def parse_ip(value: str | None) -> str | None:
    """The normalised address if ``value`` is exactly one IP address, else ``None``."""
    if not value or len(value) > 64:
        return None
    value = value.strip()
    if "%" in value:  # IPv6 zone id (fe80::1%eth0): valid for Python, rejected by PostgreSQL inet
        return None
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def minimise_ip(value: str | None, mode: AuditIpMode) -> str | None:
    """``value`` as the audit log may keep it (GDPR data minimisation, ``audit_ip_mode``).

    ``full`` keeps the address, ``truncated`` zeroes the host part (IPv4 /24, IPv6 /48; an
    IPv4-mapped IPv6 address counts as IPv4), ``off`` keeps nothing. An invalid or unparseable
    value is ``None`` in every mode, so it can never fail a request or the ``inet`` cast."""
    address = parse_ip(value)
    if address is None or mode == "off":
        return None
    if mode == "full":
        return address
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    prefix = 24 if isinstance(ip, ipaddress.IPv4Address) else 48
    return str(ipaddress.ip_network(f"{ip}/{prefix}", strict=False).network_address)


def current_source_ip() -> str | None:
    return _source_ip.get()


def current_ip_mode() -> AuditIpMode:
    return _ip_mode.get()


@contextmanager
def source_ip_scope(value: str | None, mode: AuditIpMode = "full") -> Iterator[None]:
    """Bind the request's address for audit emission, minimised per ``mode`` right here: the
    full address never enters the audit path, so the hash chain only ever covers what is stored."""
    ip_token = _source_ip.set(minimise_ip(value, mode))
    mode_token = _ip_mode.set(mode)
    try:
        yield
    finally:
        _ip_mode.reset(mode_token)
        _source_ip.reset(ip_token)
