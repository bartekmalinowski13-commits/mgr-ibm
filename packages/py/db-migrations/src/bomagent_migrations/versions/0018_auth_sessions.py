"""Browser sessions of the backend-for-frontend sign-in (``app.auth_sessions``, ADR-0027).

With ``BOMAGENT_AUTH_SESSION=bff`` the all-in-one process signs users in at the identity
provider itself and keeps the session server-side; the browser holds only an opaque,
random session id in an ``HttpOnly`` cookie. The table is empty unless that mode is on.

It is a **platform** table, not a tenant table: a session belongs to a user (``sub``), and
the active organisation is still chosen per request (``X-Org-Id``) and checked against the
user's memberships, so the row carries no tenant data and no ``tenant_id``.

Who may do what:

* ``bomagent_app`` (every tenant request) has **no privilege** on the table: a bug in a
  tenant query can neither read nor forge a session.
* ``bomagent_platform`` (the sign-in routes of the web process) may SELECT, INSERT, UPDATE
  and DELETE. RLS is enabled and forced, with one named policy ``TO bomagent_platform``
  (the same narrow treatment as ``app.queue_messages``) instead of ``BYPASSRLS``.

``id_hash`` is the SHA-256 of the session id: a database dump never holds a usable cookie
value. ``refresh_token_enc`` is the identity provider's refresh token, AES-GCM encrypted
with a key derived from ``BOMAGENT_SESSION_KEY`` (the key never reaches the database).

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-09
"""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

TABLE = "app.auth_sessions"

UPGRADE = [
    f"""
    CREATE TABLE {TABLE} (
        id_hash           text PRIMARY KEY CHECK (id_hash ~ '^[0-9a-f]{{1,128}}$'),
        sub               text NOT NULL,
        email             text NOT NULL,
        name              text NOT NULL DEFAULT '',
        email_verified    boolean NOT NULL DEFAULT false,
        auth_time         bigint,
        identity_provider text,
        mfa               boolean NOT NULL DEFAULT false,
        refresh_token_enc bytea,
        id_expires_at     timestamptz,
        created_at        timestamptz NOT NULL DEFAULT now(),
        last_seen_at      timestamptz NOT NULL DEFAULT now(),
        expires_at        timestamptz NOT NULL,
        revoked_at        timestamptz
    )
    """,
    f"CREATE INDEX auth_sessions_sub ON {TABLE} (sub)",
    f"CREATE INDEX auth_sessions_expiry ON {TABLE} (expires_at)",
    f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO bomagent_platform",
    f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY",
    f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY",
    f"""CREATE POLICY platform_sessions ON {TABLE} TO bomagent_platform
         USING (true) WITH CHECK (true)""",
]

DOWNGRADE = [f"DROP TABLE {TABLE}"]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
