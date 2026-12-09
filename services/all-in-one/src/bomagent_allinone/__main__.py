"""Container entrypoint.

    python -m bomagent_allinone            # serve: API + workers + SPA (default)
    python -m bomagent_allinone migrate    # Alembic upgrade as the migrator role
    python -m bomagent_allinone bootstrap  # roles + own database, as the administrator
    python -m bomagent_allinone seed-kb    # sample datasheets into the global KB corpus

With ``BOMAGENT_ROLE=parser`` the default command runs the parser service instead (no database,
no queue, no web app; files arrive through ``BOMAGENT_PARSER_SPOOL_DIR``, ADR-0026) and
``healthcheck`` is its container health check.

``migrate``/``bootstrap`` are ``bomagent-migrate upgrade|bootstrap`` (same environment
variables: ``BOMAGENT_MIGRATOR_DATABASE_URL``; ``BOMAGENT_ADMIN_DATABASE_URL``,
``BOMAGENT_DATABASE_NAME``, ``BOMAGENT_{MIGRATOR,APP,PLATFORM}_PASSWORD``).
"""

from __future__ import annotations

import os
import sys
from typing import Any

from bomagent_common import shutdown
from bomagent_common.ca_bundle import apply_ca_bundle

COMMANDS = {"serve", "migrate", "bootstrap", "seed-kb"}


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else "serve"
    if os.environ.get("BOMAGENT_ROLE") == "parser" and command in {"serve", "healthcheck"}:
        # before any settings: the parser role is given no database URL, key or network
        from bomagent_ingest import parser_spool

        raise SystemExit(parser_spool.main(["--healthcheck"] if command == "healthcheck" else []))
    if command not in COMMANDS:
        raise SystemExit(f"usage: python -m bomagent_allinone [{'|'.join(sorted(COMMANDS))}]")
    apply_ca_bundle()  # BOMAGENT_CA_BUNDLE: before any outbound TLS client is created
    if command in {"migrate", "bootstrap"}:
        import bomagent_migrations

        sys.argv = ["bomagent-migrate", "upgrade" if command == "migrate" else "bootstrap"]
        bomagent_migrations.main()
        return
    if command == "seed-kb":
        seed_kb()
        return
    # SIGTERM ends open live-progress streams and stops the consumers claiming at once, so
    # the lifespan teardown (consumer grace, message release) runs within the host's kill
    # timeout; BOMAGENT_HOST/PORT, BOMAGENT_SHUTDOWN_GRACE_S (bomagent_common.shutdown)
    shutdown.serve(build_app)


def seed_kb() -> None:
    from bomagent_allinone.seed_kb import run

    run()


def build_app() -> Any:
    from bomagent_allinone.app import create_app

    return create_app()


if __name__ == "__main__":
    main()
