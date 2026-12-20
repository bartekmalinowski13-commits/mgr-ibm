"""PostgresQueue: the SQS semantics on ``app.queue_messages`` (Supabase pilot)."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text

from bomagent_common.db import platform_transaction
from bomagent_common.messaging import Message, PostgresQueue, Queue, consume_forever, process_one
from bomagent_common.tenancy import TenantContext, current_tenant, tenant_scope

pytestmark = pytest.mark.integration


def _queue(app_engine, platform_engine, **kw) -> PostgresQueue:
    # a unique queue name per test: the table is shared by the whole test session
    return PostgresQueue(
        f"t-{uuid.uuid4().hex[:12]}",
        producer_engine=app_engine,
        consumer_engine=platform_engine,
        poll_interval_s=0.05,
        **kw,
    )


async def _row(platform_engine, queue: PostgresQueue) -> dict:
    async with platform_transaction(platform_engine) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT tenant_id, receive_count, dead_at FROM app.queue_messages"
                    " WHERE queue = :q"
                ),
                {"q": queue.name},
            )
        ).one()
    return dict(row._mapping)


async def test_satisfies_the_queue_protocol(app_engine, platform_engine):
    queue: Queue = _queue(app_engine, platform_engine)
    assert isinstance(queue, PostgresQueue)


async def test_send_receive_ack_round_trip(app_engine, platform_engine, make_tenant):
    tenant = await make_tenant()
    queue = _queue(app_engine, platform_engine)
    msg = Message.create("file.uploaded", tenant, {"file_id": "f1"})
    await queue.send(msg)
    assert (await _row(platform_engine, queue))["tenant_id"] == tenant.tenant_id

    (item,) = await queue.receive(wait_seconds=0)
    assert item.message == msg
    assert await queue.receive(wait_seconds=0) == []  # invisible while in flight
    await queue.ack(item)
    async with platform_transaction(platform_engine) as conn:
        left = await conn.scalar(
            text("SELECT count(*) FROM app.queue_messages WHERE queue = :q"), {"q": queue.name}
        )
    assert left == 0


async def test_unacked_message_reappears_after_visibility_timeout(
    app_engine, platform_engine, make_tenant
):
    tenant = await make_tenant()
    queue = _queue(app_engine, platform_engine, visibility_timeout_s=0.2)
    await queue.send(Message.create("x.y", tenant))
    (first,) = await queue.receive(wait_seconds=0)
    assert await queue.receive(wait_seconds=0) == []
    await asyncio.sleep(0.3)
    (second,) = await queue.receive(wait_seconds=0)
    assert second.message.message_id == first.message.message_id
    assert second.receipt != first.receipt
    assert (await _row(platform_engine, queue))["receive_count"] == 2
    # a stale receipt (the message was re-received meanwhile) does not delete it
    await queue.ack(first)
    assert (await _row(platform_engine, queue))["receive_count"] == 2
    await queue.ack(second)


async def test_dead_lettered_after_max_receives(app_engine, platform_engine, make_tenant):
    tenant = await make_tenant()
    queue = _queue(app_engine, platform_engine, visibility_timeout_s=0.05, max_receive_count=2)
    await queue.send(Message.create("x.y", tenant))

    async def boom(_: Message) -> None:
        raise RuntimeError("fail")

    for _ in range(2):
        (item,) = await queue.receive(wait_seconds=0)
        assert not await process_one(queue, item, boom)
        await asyncio.sleep(0.1)
    assert await queue.receive(wait_seconds=0) == []
    row = await _row(platform_engine, queue)
    assert row["dead_at"] is not None
    assert row["receive_count"] == 2
    assert await queue.dead_letter_count() == 1


async def test_poison_message_is_skipped_and_dead_lettered(
    app_engine, platform_engine, make_tenant, db_urls
):
    from sqlalchemy import create_engine

    tenant = await make_tenant()
    queue = _queue(app_engine, platform_engine, visibility_timeout_s=0.05, max_receive_count=1)
    await queue.send(Message.create("ok", tenant))
    admin = create_engine(db_urls.admin)
    with admin.begin() as conn:  # a row no producer could write through the API
        conn.execute(
            text(
                "INSERT INTO app.queue_messages (id, tenant_id, queue, message)"
                " VALUES (:i, :t, :q, CAST('{\"bad\": true}' AS jsonb))"
            ),
            {"i": uuid.uuid4(), "t": tenant.tenant_id, "q": queue.name},
        )
    admin.dispose()
    items = await queue.receive(wait_seconds=0)
    assert [i.message.type for i in items] == ["ok"]
    await queue.ack(items[0])
    await asyncio.sleep(0.1)
    assert await queue.receive(wait_seconds=0) == []
    assert await queue.dead_letter_count() == 1


async def test_concurrent_consumers_never_get_the_same_message(
    app_engine, platform_engine, make_tenant
):
    tenant = await make_tenant()
    queue = _queue(app_engine, platform_engine)
    for i in range(20):
        await queue.send(Message.create("x.y", tenant, {"i": i}))
    batches = await asyncio.gather(
        *(queue.receive(max_messages=5, wait_seconds=0) for _ in range(6))
    )
    seen = [item.message.payload["i"] for batch in batches for item in batch]
    assert sorted(seen) == list(range(20))  # every message exactly once


async def test_receive_long_polls_until_a_message_arrives(app_engine, platform_engine, make_tenant):
    tenant = await make_tenant()
    queue = _queue(app_engine, platform_engine)

    async def later() -> None:
        await asyncio.sleep(0.2)
        await queue.send(Message.create("late", tenant))

    sender = asyncio.create_task(later())
    items = await queue.receive(wait_seconds=3)
    await sender
    assert [i.message.type for i in items] == ["late"]


async def test_send_refuses_a_message_of_another_active_tenant(
    app_engine, platform_engine, make_tenant
):
    a, b = await make_tenant(), await make_tenant()
    queue = _queue(app_engine, platform_engine)
    with tenant_scope(a), pytest.raises(PermissionError):
        await queue.send(Message.create("x.y", b))


async def test_consume_forever_runs_handlers_in_the_message_tenant(
    app_engine, platform_engine, make_tenant
):
    a, b = await make_tenant(), await make_tenant()
    queue = _queue(app_engine, platform_engine)
    for t in (a, b):
        await queue.send(Message.create("x.y", t))
    seen: list[uuid.UUID] = []
    stop = asyncio.Event()

    async def handler(msg: Message) -> None:
        ctx: TenantContext | None = current_tenant()
        assert ctx is not None
        seen.append(ctx.tenant_id)
        if len(seen) == 2:
            stop.set()

    await asyncio.wait_for(consume_forever(queue, handler, stop=stop, wait_seconds=1), timeout=10)
    assert sorted(seen) == sorted([a.tenant_id, b.tenant_id])


async def test_purge_dead_removes_old_dead_letters(app_engine, platform_engine, make_tenant):
    tenant = await make_tenant()
    queue = _queue(app_engine, platform_engine, visibility_timeout_s=0.01, max_receive_count=1)
    await queue.send(Message.create("x.y", tenant))
    await queue.receive(wait_seconds=0)
    await asyncio.sleep(0.05)
    assert await queue.receive(wait_seconds=0) == []
    assert await queue.purge_dead(older_than_s=3600) == 0
    assert await queue.purge_dead(older_than_s=0) == 1
    assert await queue.dead_letter_count() == 0


def test_requires_the_engine_for_each_side():
    queue = PostgresQueue("runs")
    with pytest.raises(RuntimeError, match="producer"):
        asyncio.run(queue.send(Message.create("x", TenantContext(uuid.uuid4(), "u"))))
    with pytest.raises(RuntimeError, match="consumer"):
        asyncio.run(queue.receive(wait_seconds=0))


def test_rejects_invalid_queue_names():
    with pytest.raises(ValueError, match="queue name"):
        PostgresQueue("Runs; DROP TABLE x")


async def test_release_makes_the_message_visible_after_the_delay(
    app_engine, platform_engine, make_tenant
):
    tenant = await make_tenant()
    queue = _queue(app_engine, platform_engine, visibility_timeout_s=3600)
    await queue.send(Message.create("x.y", tenant))
    (first,) = await queue.receive(wait_seconds=0)
    await queue.release(first, 30)
    assert await queue.receive(wait_seconds=0) == []  # not before the delay
    async with platform_transaction(platform_engine) as conn:
        await conn.execute(
            text("UPDATE app.queue_messages SET visible_at = now() WHERE queue = :q"),
            {"q": queue.name},
        )
    (second,) = await queue.receive(wait_seconds=0)
    await queue.release(second, 0)
    (third,) = await queue.receive(wait_seconds=0)  # released at once: no hour-long wait
    assert third.message.message_id == first.message.message_id
    await queue.release(second, 0)  # a stale receipt leaves the current delivery alone
    assert await queue.receive(wait_seconds=0) == []
    await queue.ack(third)


async def test_a_live_long_handler_keeps_its_message_invisible(
    app_engine, platform_engine, make_tenant
):
    """A run longer than the visibility timeout must not be redelivered (and must not burn
    receives towards the dead-letter limit): the heartbeat extends its visibility."""
    tenant = await make_tenant()
    queue = _queue(app_engine, platform_engine, visibility_timeout_s=0.3, max_receive_count=2)
    await queue.send(Message.create("x.y", tenant))
    (item,) = await queue.receive(wait_seconds=0)
    stolen: list[object] = []

    async def long_run(_: Message) -> None:
        for _ in range(12):  # 1.2 s = 4 visibility timeouts
            stolen.extend(await queue.receive(wait_seconds=0))
            await asyncio.sleep(0.1)

    assert await process_one(queue, item, long_run, heartbeat_s=0.05, extend_s=0.3)
    assert stolen == []
    async with platform_transaction(platform_engine) as conn:
        left = await conn.scalar(
            text("SELECT count(*) FROM app.queue_messages WHERE queue = :q"), {"q": queue.name}
        )
    assert left == 0  # acked: never dead-lettered


async def test_retry_later_cycles_do_not_count_towards_dead_lettering(
    app_engine, platform_engine, make_tenant
):
    """A run that is still alive elsewhere is retried many times; those hand-backs are not
    failures and must not dead-letter the message (max_receive_count)."""
    from bomagent_common.messaging import RetryLaterError

    tenant = await make_tenant()
    queue = _queue(app_engine, platform_engine, max_receive_count=2)
    await queue.send(Message.create("x.y", tenant))

    async def busy(_: Message) -> None:
        raise RetryLaterError("alive", retry_after_s=0)

    for _ in range(6):
        (item,) = await queue.receive(wait_seconds=0)
        assert not await process_one(queue, item, busy)
    row = await _row(platform_engine, queue)
    assert row["dead_at"] is None
    assert row["receive_count"] <= 1


# ---- LISTEN/NOTIFY wake-up (T-38) -------------------------------------------------------


def _notify_queue(app_engine, platform_engine, **kw) -> PostgresQueue:
    return PostgresQueue(
        f"t-{uuid.uuid4().hex[:12]}",
        producer_engine=app_engine,
        consumer_engine=platform_engine,
        poll_interval_s=5.0,
        **kw,
    )


async def test_notify_wakes_receiver_before_poll_interval(app_engine, platform_engine, make_tenant):
    import time

    tenant = await make_tenant()
    queue = _notify_queue(app_engine, platform_engine, notify=True)
    try:
        receiver = asyncio.create_task(queue.receive(wait_seconds=10))
        await asyncio.sleep(0.5)  # the receiver is parked on LISTEN, poll interval is 5 s
        assert not receiver.done()
        started = time.monotonic()
        await queue.send(Message.create("file.uploaded", tenant, {"file_id": "f1"}))
        items = await asyncio.wait_for(receiver, 3)
        assert len(items) == 1
        assert time.monotonic() - started < 2.0  # well under the 5 s poll: woken by NOTIFY
    finally:
        await queue.aclose()


async def test_notify_payload_is_the_queue_name_only(app_engine, platform_engine, make_tenant):
    import psycopg

    tenant = await make_tenant()
    queue = _notify_queue(app_engine, platform_engine, notify=True)
    url = platform_engine.url.render_as_string(hide_password=False).replace(
        "postgresql+psycopg", "postgresql"
    )
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as listener:
        await listener.execute("LISTEN bomagent_queue")
        await queue.send(Message.create("file.uploaded", tenant, {"secret": "customer-data"}))
        async for note in listener.notifies(timeout=3, stop_after=1):
            assert note.payload == queue.name


async def test_notify_off_is_unchanged(app_engine, platform_engine, make_tenant):
    import time

    tenant = await make_tenant()
    queue = _notify_queue(app_engine, platform_engine)  # default: off
    receiver = asyncio.create_task(queue.receive(wait_seconds=1))
    await asyncio.sleep(0.2)
    await queue.send(Message.create("file.uploaded", tenant))
    started = time.monotonic()
    items = await receiver
    # no listener, no early wake-up: found by the re-query at the wait deadline (~0.8 s later)
    assert time.monotonic() - started > 0.5
    assert len(items) == 1
    assert queue._listener is None


async def test_listen_connection_lost_falls_back_to_polling(
    app_engine, platform_engine, make_tenant
):
    tenant = await make_tenant()
    queue = PostgresQueue(
        f"t-{uuid.uuid4().hex[:12]}",
        producer_engine=app_engine,
        consumer_engine=platform_engine,
        poll_interval_s=0.2,
        notify=True,
    )
    try:
        assert await queue.receive(wait_seconds=1) == []  # starts the LISTEN connection
        await asyncio.sleep(0.2)
        assert queue._listener_for_tests() is not None
        await queue._listener_for_tests().kill_connection()  # type: ignore[union-attr]
        receiver = asyncio.create_task(queue.receive(wait_seconds=5))
        await asyncio.sleep(0.1)
        await queue.send(Message.create("file.uploaded", tenant))
        items = await asyncio.wait_for(receiver, 3)  # found by polling although LISTEN is down
        assert len(items) == 1
    finally:
        await queue.aclose()


async def test_notify_for_another_queue_does_not_wake_this_one(
    app_engine, platform_engine, make_tenant
):
    tenant = await make_tenant()
    mine = _notify_queue(app_engine, platform_engine, notify=True)
    other = _notify_queue(app_engine, platform_engine, notify=True)
    try:
        receiver = asyncio.create_task(mine.receive(wait_seconds=1))
        await asyncio.sleep(0.3)
        await other.send(Message.create("file.uploaded", tenant))
        assert await receiver == []
    finally:
        await mine.aclose()
        await other.aclose()


async def test_make_queue_passes_the_notify_setting():
    from bomagent_common.config import ServiceSettings
    from bomagent_common.messaging import make_queue

    s = ServiceSettings(queue_backend="postgres", queue_notify=True)
    q = make_queue(s, "q1", sqs_url=None)
    assert isinstance(q, PostgresQueue)
    assert q._notify is True
    s2 = ServiceSettings(queue_backend="postgres")
    q2 = make_queue(s2, "q1", sqs_url=None)
    assert isinstance(q2, PostgresQueue)
    assert q2._notify is False


async def test_listener_reconnects_and_wakes_again(app_engine, platform_engine, make_tenant):
    import time

    tenant = await make_tenant()
    queue = _notify_queue(app_engine, platform_engine, notify=True)
    try:
        assert await queue.receive(wait_seconds=1) == []
        await asyncio.sleep(0.2)
        listener = queue._listener_for_tests()
        assert listener is not None
        await listener.kill_connection()
        await asyncio.sleep(1.5)  # back-off 0.5 s, then LISTEN again
        receiver = asyncio.create_task(queue.receive(wait_seconds=10))
        await asyncio.sleep(0.3)
        started = time.monotonic()
        await queue.send(Message.create("file.uploaded", tenant))
        assert len(await asyncio.wait_for(receiver, 3)) == 1
        assert time.monotonic() - started < 2.0  # well under the 5 s poll: woken by NOTIFY
    finally:
        await queue.aclose()


# ---- LISTEN/NOTIFY: one listener per database, exactly-once, rollback, liveness (T-38) ----


async def _listen_connections(engine) -> int:
    async with platform_transaction(engine) as conn:
        return int(
            await conn.scalar(
                text("SELECT count(*) FROM pg_stat_activity WHERE query = 'LISTEN bomagent_queue'")
            )
            or 0
        )


async def test_queues_on_the_same_database_share_one_listen_connection(
    app_engine, platform_engine, make_tenant
):
    import time

    from bomagent_common.db import make_engine

    tenant = await make_tenant()
    # a second engine on the same URL, as consumer_queue builds one per queue
    engine2 = make_engine(platform_engine.url.render_as_string(hide_password=False), pool_size=1)
    first = _notify_queue(app_engine, platform_engine, notify=True)
    second = _notify_queue(app_engine, engine2, notify=True)
    baseline = await _listen_connections(platform_engine)
    try:
        r1 = asyncio.create_task(first.receive(wait_seconds=4))
        r2 = asyncio.create_task(second.receive(wait_seconds=4))
        await asyncio.sleep(0.7)
        assert first._listener is not None
        assert first._listener is second._listener
        assert await _listen_connections(platform_engine) - baseline == 1
        # each one wakes on its own queue's notify only (fan-out by the payload)
        started = time.monotonic()
        await first.send(Message.create("file.uploaded", tenant))
        assert len(await asyncio.wait_for(r1, 2)) == 1
        assert time.monotonic() - started < 2.0  # well under the 5 s poll: woken by NOTIFY
        assert not r2.done()
        started = time.monotonic()
        await second.send(Message.create("file.uploaded", tenant))
        assert len(await asyncio.wait_for(r2, 2)) == 1
        assert time.monotonic() - started < 2.0  # well under the 5 s poll: woken by NOTIFY
        # closing one queue keeps the shared connection for the other
        await first.aclose()
        assert await _listen_connections(platform_engine) - baseline == 1
    finally:
        await first.aclose()
        await second.aclose()
        await engine2.dispose()
    await asyncio.sleep(0.2)
    assert await _listen_connections(platform_engine) == baseline


async def test_several_consumers_get_every_message_exactly_once(
    app_engine, platform_engine, make_tenant
):
    tenant = await make_tenant()
    name = f"t-{uuid.uuid4().hex[:12]}"
    consumers = [
        PostgresQueue(
            name,
            producer_engine=app_engine,
            consumer_engine=platform_engine,
            poll_interval_s=5.0,
            notify=True,
        )
        for _ in range(3)
    ]
    total = 60
    seen: list[uuid.UUID] = []
    done = asyncio.Event()

    async def consume(queue: PostgresQueue) -> None:
        while not done.is_set():
            for item in await queue.receive(max_messages=2, wait_seconds=1):
                seen.append(item.message.message_id)
                await queue.ack(item)
                if len(seen) >= total:
                    done.set()

    workers = [asyncio.create_task(consume(q)) for q in consumers]
    try:
        await asyncio.sleep(0.3)
        sent = [Message.create("x.y", tenant, {"n": i}) for i in range(total)]
        for msg in sent:
            await consumers[0].send(msg)
        await asyncio.wait_for(done.wait(), 20)
        await asyncio.gather(*workers)
    finally:
        done.set()
        for q in consumers:
            await q.aclose()
    assert len(seen) == total
    assert set(seen) == {m.message_id for m in sent}  # complete and no duplicates
    async with platform_transaction(platform_engine) as conn:
        left = await conn.scalar(
            text("SELECT count(*) FROM app.queue_messages WHERE queue = :q"), {"q": name}
        )
    assert left == 0


async def test_rolled_back_send_emits_no_wake_up(
    app_engine, platform_engine, make_tenant, monkeypatch
):
    import contextlib

    import psycopg

    from bomagent_common import messaging

    tenant = await make_tenant()
    queue = _notify_queue(app_engine, platform_engine, notify=True)
    real = messaging.tenant_transaction

    @contextlib.asynccontextmanager
    async def failing_commit(engine, tenant_id):
        async with real(engine, tenant_id) as conn:
            yield conn
            raise RuntimeError("rolled back")  # after INSERT + pg_notify, before commit

    url = platform_engine.url.render_as_string(hide_password=False).replace(
        "postgresql+psycopg", "postgresql"
    )
    try:
        receiver = asyncio.create_task(queue.receive(wait_seconds=2))
        await asyncio.sleep(0.4)
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as raw:
            await raw.execute("LISTEN bomagent_queue")
            monkeypatch.setattr(messaging, "tenant_transaction", failing_commit)
            with pytest.raises(RuntimeError, match="rolled back"):
                await queue.send(Message.create("file.uploaded", tenant))
            monkeypatch.setattr(messaging, "tenant_transaction", real)
            notes = [n async for n in raw.notifies(timeout=1, stop_after=1)]
            assert notes == []  # NOTIFY is transactional: a rollback delivers nothing
        assert await receiver == []
        assert await queue.receive(wait_seconds=0) == []
    finally:
        await queue.aclose()


async def test_listener_probes_liveness_and_reconnects_after_terminate(platform_engine):
    from bomagent_common.messaging import _QueueListener

    listener = _QueueListener(
        _QueueListener.conninfo_of(platform_engine),
        liveness_s=0.1,
        backoff_min_s=0.05,
        backoff_max_s=0.2,
    )
    event = listener.subscribe("probe-queue")
    try:
        for _ in range(100):
            if listener.probes >= 2:
                break
            await asyncio.sleep(0.05)
        assert listener.probes >= 2  # idle: the probe runs every liveness interval
        assert listener.connects == 1
        pid = listener._conn.info.backend_pid
        event.clear()
        async with platform_transaction(platform_engine) as conn:
            await conn.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
        await asyncio.wait_for(event.wait(), 5)  # every reconnect wakes the waiters
        assert listener.connects == 2
        assert listener._conn is not None
        assert listener._conn.info.backend_pid != pid
    finally:
        await listener.aclose()


async def test_listener_backoff_grows_to_the_cap_and_resets_after_a_healthy_interval(
    platform_engine,
):
    from bomagent_common.messaging import _QueueListener

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        await asyncio.sleep(0)
        if len(sleeps) >= 7:
            raise asyncio.CancelledError

    # nothing listens on port 1: every connect attempt fails at once
    broken = _QueueListener(
        "postgresql://nobody:pw@127.0.0.1:1/none",
        backoff_min_s=0.5,
        backoff_max_s=4.0,
        sleep=fake_sleep,
    )
    broken.subscribe("q")
    task = broken._task
    assert task is not None
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sleeps == [0.5, 1.0, 2.0, 4.0, 4.0, 4.0, 4.0]

    # a connection that survives a liveness interval resets the back-off to the minimum
    healthy_sleeps: list[float] = []

    async def record(seconds: float) -> None:
        healthy_sleeps.append(seconds)
        await asyncio.sleep(0.01)

    good = _QueueListener(
        _QueueListener.conninfo_of(platform_engine),
        liveness_s=0.1,
        backoff_min_s=0.05,
        backoff_max_s=1.0,
        sleep=record,
    )
    good.subscribe("q")
    try:
        for _ in range(100):
            if good.probes >= 1:
                break
            await asyncio.sleep(0.05)
        for _ in range(2):  # two drops in a row, each after a healthy interval
            target = good.connects + 1
            await good.kill_connection()
            for _ in range(100):
                if good.connects >= target and good.probes >= 1:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.25)
        assert healthy_sleeps
        assert set(healthy_sleeps) == {0.05}
    finally:
        await good.aclose()


async def test_aclose_queue_closes_only_queues_that_have_a_listener(
    app_engine, platform_engine, make_tenant
):
    from bomagent_common.messaging import InMemoryQueue, aclose_queue

    await aclose_queue(InMemoryQueue())  # no aclose: nothing to do, no error
    queue = _notify_queue(app_engine, platform_engine, notify=True)
    assert await queue.receive(wait_seconds=1) == []  # starts the shared LISTEN connection
    listener = queue._listener
    assert listener is not None
    assert listener._task is not None
    await aclose_queue(queue)
    assert queue._listener is None
    assert listener._task is None
