"""IP minimisation of audit events (GDPR data minimisation, T-05): applied before hashing."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from bomagent_common.audit import AuditEvent, emit_audit, verify_chain
from bomagent_common.config import ServiceSettings
from bomagent_common.db import tenant_transaction
from bomagent_common.request_origin import (
    current_source_ip,
    minimise_ip,
    source_ip_scope,
)


def test_audit_ip_mode_defaults_to_full(monkeypatch):
    monkeypatch.delenv("BOMAGENT_AUDIT_IP_MODE", raising=False)
    assert ServiceSettings().audit_ip_mode == "full"


def test_audit_ip_mode_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("BOMAGENT_AUDIT_IP_MODE", "truncated")
    assert ServiceSettings().audit_ip_mode == "truncated"
    monkeypatch.setenv("BOMAGENT_AUDIT_IP_MODE", "bogus")
    with pytest.raises(ValueError, match="audit_ip_mode"):
        ServiceSettings()


def test_full_mode_keeps_the_address():
    assert minimise_ip("203.0.113.9", "full") == "203.0.113.9"
    assert minimise_ip("2001:db8:1:2:3:4:5:6", "full") == "2001:db8:1:2:3:4:5:6"
    with source_ip_scope("203.0.113.9"):  # default mode is full
        assert current_source_ip() == "203.0.113.9"


def test_truncated_ipv4():
    assert minimise_ip("203.0.113.9", "truncated") == "203.0.113.0"
    with source_ip_scope("203.0.113.9", mode="truncated"):
        assert current_source_ip() == "203.0.113.0"


def test_truncated_ipv6():
    assert minimise_ip("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "truncated") == "2001:db8:1::"
    assert minimise_ip("::1", "truncated") == "::"


def test_truncated_ipv4_mapped_ipv6_is_treated_as_ipv4():
    assert minimise_ip("::ffff:192.0.2.10", "truncated") == "192.0.2.0"
    assert minimise_ip("::ffff:c000:20a", "truncated") == "192.0.2.0"


def test_off_mode_stores_none():
    assert minimise_ip("203.0.113.9", "off") is None
    with source_ip_scope("203.0.113.9", mode="off"):
        assert current_source_ip() is None


@pytest.mark.parametrize("mode", ["full", "truncated", "off"])
def test_unparseable_addresses_never_raise(mode):
    assert minimise_ip("not-an-ip", mode) is None
    assert minimise_ip(None, mode) is None
    with source_ip_scope("fe80::1%eth0", mode=mode):
        assert current_source_ip() is None


@pytest.mark.integration
@pytest.mark.parametrize(
    ("mode", "expected"),
    [("full", "203.0.113.9"), ("truncated", "203.0.113.0"), ("off", None)],
)
async def test_chain_verifies_with_minimised_ips(app_engine, make_tenant, mode, expected):
    tenant = await make_tenant()
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        with source_ip_scope("203.0.113.9", mode=mode):
            await emit_audit(
                conn, AuditEvent(action="x.created", object_type="t", object_id="1"), tenant
            )
            # an explicit address on the event is minimised the same way
            await emit_audit(
                conn,
                AuditEvent(
                    action="x.created", object_type="t", object_id="2", source_ip="203.0.113.77"
                ),
                tenant,
            )
        rows = (
            await conn.execute(
                text("SELECT host(source_ip) FROM audit.events ORDER BY seq"),
            )
        ).all()
        result = await verify_chain(conn, tenant.tenant_id)
    assert result.ok
    assert result.checked == 2
    assert rows[0][0] == expected
    assert rows[1][0] == (
        None if mode == "off" else expected if mode == "truncated" else "203.0.113.77"
    )
