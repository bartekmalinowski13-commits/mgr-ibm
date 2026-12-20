"""Queue capacity probe: enqueue-to-receive latency of ``PostgresQueue`` with and without
LISTEN/NOTIFY (T-38).

Safe by construction: it only talks to the PostgreSQL server whose *administrator* URL you
pass explicitly (``--admin-url``; there is no default and no environment fallback), and it
only ever touches a scratch database it creates itself (``bomagent_perf_<random>``, migrated
like a fresh install, dropped at the end). Hosts other than localhost are refused unless
``--allow-remote-host`` is given. Never point it at a production server.

N simulated designers (producers, one tenant) enqueue messages while M consumers receive and
acknowledge them; latency = receive time minus enqueue time (same host clock). Results are
printed as a table and, with ``--json``, as JSON. Numbers are indicative only: they depend on
the machine, the PostgreSQL build and whatever else runs on it.

    uv run python tools/perf/queue_capacity.py \\
        --admin-url postgresql+psycopg://postgres@localhost:54329/postgres
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass

from sqlalchemy import create_engine, make_url, text

from bomagent_common.db import make_engine
from bomagent_common.messaging import Message, PostgresQueue
from bomagent_common.tenancy import TenantContext
from bomagent_migrations import APP_ROLE, PLATFORM_ROLE, prepare_database, upgrade

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}


@dataclass
class Result:
    notify: bool
    designers: int
    consumers: int
    messages: int
    poll_interval_s: float
    send_interval_ms: float
    duration_s: float
    throughput_per_s: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float


def percentile(sorted_values: list[float], q: float) -> float:
    if not sorted_values:
        return float("nan")
    idx = min(len(sorted_values) - 1, max(0, round(q * (len(sorted_values) - 1))))
    return sorted_values[idx]


async def run_scenario(
    producer_url: str,
    consumer_url: str,
    tenant: TenantContext,
    *,
    notify: bool,
    designers: int,
    consumers: int,
    messages: int,
    poll_interval_s: float,
    send_interval_ms: float,
) -> Result:
    producer = make_engine(producer_url, pool_size=max(designers, 2))
    consumer = make_engine(consumer_url, pool_size=max(consumers, 2))
    name = f"perf-{uuid.uuid4().hex[:10]}"
    queues = [
        PostgresQueue(
            name,
            producer_engine=producer,
            consumer_engine=consumer,
            poll_interval_s=poll_interval_s,
            notify=notify,
        )
        for _ in range(consumers)
    ]
    sender = queues[0]
    latencies: list[float] = []
    done = asyncio.Event()

    async def designer(count: int) -> None:
        for _ in range(count):
            msg = Message.create("perf.job", tenant, {"t0": time.time()})
            await sender.send(msg)
            if send_interval_ms:
                await asyncio.sleep(
                    send_interval_ms / 1000 * (0.5 + secrets.randbelow(1000) / 1000)
                )

    async def worker(queue: PostgresQueue) -> None:
        while not done.is_set():
            for item in await queue.receive(max_messages=1, wait_seconds=1):
                now = time.time()
                latencies.append((now - float(item.message.payload["t0"])) * 1000)
                await queue.ack(item)
                if len(latencies) >= messages:
                    done.set()

    base, extra = divmod(messages, designers)
    started = time.perf_counter()
    workers = [asyncio.create_task(worker(q)) for q in queues]
    await asyncio.gather(*(designer(base + (1 if i < extra else 0)) for i in range(designers)))
    try:
        await asyncio.wait_for(done.wait(), timeout=60 + messages * poll_interval_s)
    finally:
        duration = time.perf_counter() - started
        done.set()
        await asyncio.gather(*workers, return_exceptions=True)
        for q in queues:
            await q.aclose()
        await producer.dispose()
        await consumer.dispose()
    values = sorted(latencies)
    return Result(
        notify=notify,
        designers=designers,
        consumers=consumers,
        messages=len(values),
        poll_interval_s=poll_interval_s,
        send_interval_ms=send_interval_ms,
        duration_s=round(duration, 2),
        throughput_per_s=round(len(values) / duration, 1) if duration else 0.0,
        p50_ms=round(percentile(values, 0.50), 1),
        p95_ms=round(percentile(values, 0.95), 1),
        p99_ms=round(percentile(values, 0.99), 1),
        max_ms=round(max(values), 1) if values else float("nan"),
    )


def _drop_database(base_url: str, dbname: str) -> None:
    eng = create_engine(base_url, isolation_level="AUTOCOMMIT")
    with eng.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
    eng.dispose()


def _scratch_database(admin_url: str) -> tuple[str, str, dict[str, str], Callable[[str], str]]:
    """Create and migrate the scratch database; drop it again when preparing it fails."""
    base = make_url(admin_url).set(drivername="postgresql+psycopg")
    dbname = f"bomagent_perf_{secrets.token_hex(4)}"
    pwds = {r: secrets.token_hex(16) for r in ("bomagent_migrator", APP_ROLE, PLATFORM_ROLE)}
    eng = create_engine(base.render_as_string(hide_password=False), isolation_level="AUTOCOMMIT")
    with eng.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{dbname}"'))
    eng.dispose()
    db_admin = base.set(database=dbname)

    def role_url(role: str) -> str:
        return db_admin.set(username=role, password=pwds[role]).render_as_string(
            hide_password=False
        )

    try:
        prepare_database(db_admin.render_as_string(hide_password=False), pwds)
        upgrade(role_url("bomagent_migrator"))
    except BaseException:
        _drop_database(base.render_as_string(hide_password=False), dbname)
        raise
    return dbname, role_url("bomagent_migrator"), pwds, role_url


async def main_async(args: argparse.Namespace) -> list[Result]:
    base = make_url(args.admin_url).set(drivername="postgresql+psycopg")
    base_url = base.render_as_string(hide_password=False)
    dbname, migrator_url, _pwds, role_url = _scratch_database(args.admin_url)
    results: list[Result] = []
    try:
        tid = uuid.uuid4()
        migrator = make_engine(migrator_url, pool_size=1)
        async with migrator.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tid)}
            )
            await conn.execute(
                text("INSERT INTO tenancy.tenants (id, slug, name) VALUES (:i, 'perf', 'perf')"),
                {"i": tid},
            )
        await migrator.dispose()
        tenant = TenantContext(tenant_id=tid, actor_id="perf", roles=frozenset({"owner"}))
        for notify in (False, True):
            results.append(
                await run_scenario(
                    role_url(APP_ROLE),
                    role_url(PLATFORM_ROLE),
                    tenant,
                    notify=notify,
                    designers=args.designers,
                    consumers=args.consumers,
                    messages=args.messages,
                    poll_interval_s=args.poll_interval,
                    send_interval_ms=args.send_interval_ms,
                )
            )
    finally:
        _drop_database(base_url, dbname)
    return results


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument(
        "--admin-url", required=True, help="administrator URL of a NON-production server"
    )
    p.add_argument("--allow-remote-host", action="store_true", help="allow a non-local host")
    p.add_argument("--designers", type=int, default=10, help="producers (default 10)")
    p.add_argument("--consumers", type=int, default=2, help="consumers (default 2)")
    p.add_argument("--messages", type=int, default=200, help="total messages (default 200)")
    p.add_argument("--poll-interval", type=float, default=1.0, help="poll interval s (default 1)")
    p.add_argument(
        "--send-interval-ms",
        type=float,
        default=200.0,
        help="mean pause between one designer's messages (default 200; 0 = flat out)",
    )
    p.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = p.parse_args(argv)
    host = make_url(args.admin_url).host or ""
    if host not in LOCAL_HOSTS and not args.allow_remote_host:
        print(
            f"refusing non-local host {host!r}: pass --allow-remote-host if intended",
            file=sys.stderr,
        )
        return 2
    if min(args.designers, args.consumers, args.messages) < 1:
        print("designers, consumers and messages must be >= 1", file=sys.stderr)
        return 2
    results = asyncio.run(main_async(args))
    if args.json:
        print(json.dumps([asdict(r) for r in results], indent=2))
        return 0
    head = ("notify", "msgs", "msg/s", "p50 ms", "p95 ms", "p99 ms", "max ms")
    print(" ".join(f"{h:>8}" for h in head))
    for r in results:
        print(
            f"{'on' if r.notify else 'off':>6} {r.messages:>5} {r.throughput_per_s:>7}"
            f" {r.p50_ms:>8} {r.p95_ms:>8} {r.p99_ms:>8} {r.max_ms:>8}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
