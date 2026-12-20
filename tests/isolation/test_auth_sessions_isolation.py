"""Isolation of the BFF session table (``app.auth_sessions``, migration 0018, ADR-0027).

The table is a platform table: it holds the browser sessions of users (identity, encrypted
refresh token), not tenant data. Only the platform role may touch it; the application role
- the one every tenant request runs with - has no privilege at all, so a bug in a tenant
query can never read or forge a session.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from bomagent_common.db import platform_transaction, tenant_transaction

pytestmark = [pytest.mark.integration, pytest.mark.isolation]

INSERT = (
    "INSERT INTO app.auth_sessions (id_hash, sub, email, name, expires_at)"
    " VALUES (:h, 'sub-1', 'a@example.test', 'A', now() + interval '1 hour')"
)


async def test_platform_role_manages_sessions(platform_engine):
    key = uuid.uuid4().hex
    async with platform_transaction(platform_engine) as conn:
        await conn.execute(text(INSERT), {"h": key})
        row = (
            await conn.execute(
                text("SELECT sub FROM app.auth_sessions WHERE id_hash = :h"), {"h": key}
            )
        ).one()
        assert row.sub == "sub-1"
        await conn.execute(
            text("UPDATE app.auth_sessions SET revoked_at = now() WHERE id_hash = :h"), {"h": key}
        )
        await conn.execute(text("DELETE FROM app.auth_sessions WHERE id_hash = :h"), {"h": key})


@pytest.mark.parametrize(
    "stmt",
    [
        INSERT,
        "SELECT count(*) FROM app.auth_sessions",
        "UPDATE app.auth_sessions SET revoked_at = now()",
        "DELETE FROM app.auth_sessions",
    ],
)
async def test_app_role_has_no_access_even_in_a_tenant_context(app_engine, make_tenant, stmt):
    tenant = await make_tenant()
    with pytest.raises(DBAPIError, match="permission denied"):
        async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
            await conn.execute(text(stmt), {"h": uuid.uuid4().hex} if ":h" in stmt else {})


async def test_the_table_forces_row_level_security(platform_engine):
    async with platform_transaction(platform_engine) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class"
                    " WHERE oid = 'app.auth_sessions'::regclass"
                )
            )
        ).one()
    assert (row.relrowsecurity, row.relforcerowsecurity) == (True, True)
