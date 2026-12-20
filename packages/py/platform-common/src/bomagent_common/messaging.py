"""Queue messages carrying tenant and trace context (ARCHITECTURE.md §5, §11).

Every message has ``tenant_id``; workers restore :class:`TenantContext` and the W3C trace
context before touching data. Three transports: Amazon SQS (AWS; moto locally), a
PostgreSQL table (``PostgresQueue``, the Supabase pilot deployment without SQS) and
in-memory (unit tests). Failed messages are not acknowledged, so they are redelivered after
the visibility timeout and dead-lettered after ``maxReceiveCount`` receives.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.propagate import extract, inject
from pydantic import BaseModel, Field
from sqlalchemy import text

from bomagent_common import metrics
from bomagent_common.db import make_engine, platform_transaction, tenant_transaction
from bomagent_common.logging import get_logger
from bomagent_common.tenancy import TenantContext, current_tenant, tenant_scope

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from bomagent_common.config import ServiceSettings

log = get_logger(__name__)
tracer = trace.get_tracer(__name__)


class Message(BaseModel):
    """Envelope for all asynchronous work."""

    message_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    type: str
    tenant_id: uuid.UUID
    actor_id: str
    actor_type: str = "service"
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    trace_carrier: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def create(
        cls, type_: str, ctx: TenantContext, payload: dict[str, Any] | None = None
    ) -> Message:
        carrier: dict[str, str] = {}
        inject(carrier)
        return cls(
            type=type_,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.actor_id,
            actor_type=ctx.actor_type,
            payload=payload or {},
            trace_carrier=carrier,
        )

    def tenant_context(self) -> TenantContext:
        return TenantContext(
            tenant_id=self.tenant_id, actor_id=self.actor_id, actor_type=self.actor_type
        )


@dataclass(frozen=True, slots=True)
class Received:
    message: Message
    receipt: str


class Queue(Protocol):
    async def send(self, message: Message) -> None: ...
    async def receive(
        self, *, max_messages: int = 10, wait_seconds: int = 10
    ) -> list[Received]: ...
    async def ack(self, received: Received) -> None: ...
    async def release(
        self, received: Received, delay_s: float, *, count_receive: bool = True
    ) -> None:
        """Make an unacknowledged message visible again after ``delay_s`` (instead of the
        rest of the visibility timeout); a stale receipt is ignored. ``count_receive=False``
        (a hand-back, not a failure) takes this receive off the dead-letter count where the
        backend can (Postgres, in memory; SQS always counts)."""
        ...

    async def extend(self, received: Received, seconds: float) -> None:
        """Keep a message that is still being processed invisible for ``seconds`` more."""
        ...


class RetryLaterError(RuntimeError):
    """A handler cannot process the message yet: it is released and redelivered after
    ``retry_after_s`` instead of waiting out the queue's visibility timeout."""

    def __init__(self, message: str, *, retry_after_s: float) -> None:
        super().__init__(message)
        self.retry_after_s = max(0.0, retry_after_s)


class InMemoryQueue:
    """Process-local queue for tests; mirrors SQS at-least-once semantics."""

    def __init__(self, max_receive_count: int = 3) -> None:
        self._items: deque[Message] = deque()
        self._inflight: dict[str, Message] = {}
        self._receives: defaultdict[uuid.UUID, int] = defaultdict(int)
        self.dead_letters: list[Message] = []
        self.released: list[tuple[uuid.UUID, float]] = []  # (message id, delay): for tests
        self._max_receive = max_receive_count

    async def send(self, message: Message) -> None:
        self._items.append(message)

    async def receive(self, *, max_messages: int = 10, wait_seconds: int = 0) -> list[Received]:
        out: list[Received] = []
        while self._items and len(out) < max_messages:
            msg = self._items.popleft()
            self._receives[msg.message_id] += 1
            receipt = str(uuid.uuid4())
            self._inflight[receipt] = msg
            out.append(Received(msg, receipt))
        return out

    async def ack(self, received: Received) -> None:
        self._inflight.pop(received.receipt, None)

    async def release(
        self, received: Received, delay_s: float, *, count_receive: bool = True
    ) -> None:
        """Back to the queue at once (no clock here); the delay is recorded."""
        msg = self._inflight.pop(received.receipt, None)
        if msg is not None:
            self.released.append((msg.message_id, delay_s))
            if not count_receive:
                self._receives[msg.message_id] -= 1
            self._items.append(msg)

    async def extend(self, received: Received, seconds: float) -> None:
        """No clock here: an in-flight message stays in flight until acked or nacked."""

    def nack_all(self) -> None:
        """Simulate visibility timeout expiry of unacknowledged messages."""
        for receipt, msg in list(self._inflight.items()):
            del self._inflight[receipt]
            if self._receives[msg.message_id] >= self._max_receive:
                self.dead_letters.append(msg)
            else:
                self._items.append(msg)

    def __len__(self) -> int:
        return len(self._items)


class SqsQueue:
    """Amazon SQS transport (boto3 in a thread; works against moto locally)."""

    def __init__(self, queue_url: str, *, region: str, endpoint_url: str | None = None) -> None:
        import boto3

        self._url = queue_url
        self._client = boto3.client("sqs", region_name=region, endpoint_url=endpoint_url)

    async def send(self, message: Message) -> None:
        await asyncio.to_thread(
            self._client.send_message,
            QueueUrl=self._url,
            MessageBody=message.model_dump_json(),
            MessageAttributes={
                "tenant_id": {"DataType": "String", "StringValue": str(message.tenant_id)},
                "type": {"DataType": "String", "StringValue": message.type},
            },
        )

    async def receive(self, *, max_messages: int = 10, wait_seconds: int = 10) -> list[Received]:
        resp = await asyncio.to_thread(
            self._client.receive_message,
            QueueUrl=self._url,
            MaxNumberOfMessages=max_messages,
            WaitTimeSeconds=wait_seconds,
        )
        out: list[Received] = []
        for m in resp.get("Messages", []):
            try:
                out.append(Received(Message.model_validate_json(m["Body"]), m["ReceiptHandle"]))
            except ValueError:
                # poison message: leave it unacknowledged so SQS redrives it to the DLQ;
                # never let it block valid messages of other tenants in the same batch
                log.warning("message_invalid", message_id=m.get("MessageId", "?"))
        return out

    async def ack(self, received: Received) -> None:
        await asyncio.to_thread(
            self._client.delete_message, QueueUrl=self._url, ReceiptHandle=received.receipt
        )

    async def release(
        self, received: Received, delay_s: float, *, count_receive: bool = True
    ) -> None:
        # SQS cannot take a receive back: the redrive maxReceiveCount (infra) must allow
        # the hand-backs (RetryLater) of a resumed run
        await self.extend(received, delay_s)

    async def extend(self, received: Received, seconds: float) -> None:
        await asyncio.to_thread(
            self._client.change_message_visibility,
            QueueUrl=self._url,
            ReceiptHandle=received.receipt,
            VisibilityTimeout=min(int(max(seconds, 0)), SQS_MAX_VISIBILITY_S),
        )


SQS_MAX_VISIBILITY_S = 12 * 3600

_QUEUE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")


NOTIFY_CHANNEL = "bomagent_queue"
LISTEN_BACKOFF_MIN_S = 0.5
LISTEN_BACKOFF_MAX_S = 30.0
LISTEN_LIVENESS_S = 30.0


class _QueueListener:
    """One ``LISTEN bomagent_queue`` connection per process and database (the registry is
    keyed by the connection URL, so every consumer engine of the same database shares it),
    serving every ``PostgresQueue`` receiver. It is a dedicated autocommit psycopg connection
    opened with the consumer engine's URL and role (never a pooled connection, no transaction
    held open, no table access, so RLS is not involved). A notification (payload = queue name,
    never tenant data) only sets the events of that queue's waiters and wakes them early: a
    lost connection or a missed notification costs at most one poll interval. Reconnects with
    back-off (reset once the connection survived a liveness interval); every (re)connect wakes
    all waiters once. The intervals and the sleep are injectable for tests."""

    def __init__(
        self,
        conninfo: str,
        *,
        liveness_s: float | None = None,
        backoff_min_s: float | None = None,
        backoff_max_s: float | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._conninfo = conninfo  # holds the password: never logged, never exposed
        self._liveness_s = LISTEN_LIVENESS_S if liveness_s is None else liveness_s
        self._backoff_min_s = LISTEN_BACKOFF_MIN_S if backoff_min_s is None else backoff_min_s
        self._backoff_max_s = LISTEN_BACKOFF_MAX_S if backoff_max_s is None else backoff_max_s
        self._sleep = sleep
        self._waiters: dict[str, set[asyncio.Event]] = defaultdict(set)
        self._owners: set[int] = set()
        self._task: asyncio.Task[None] | None = None
        self._conn: Any = None
        self.connects = 0  # successful LISTEN setups (observability / tests)
        self.probes = 0  # successful liveness probes
        self.loop = asyncio.get_running_loop()

    @staticmethod
    def conninfo_of(engine: AsyncEngine) -> str:
        url = engine.url.set(drivername="postgresql")
        return url.render_as_string(hide_password=False)

    def attach(self, owner: object) -> None:
        self._owners.add(id(owner))

    def detach(self, owner: object) -> bool:
        """Forget ``owner``; True when nobody uses the listener any more."""
        self._owners.discard(id(owner))
        return not self._owners

    def subscribe(self, queue: str) -> asyncio.Event:
        event = asyncio.Event()
        self._waiters[queue].add(event)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="queue-listener")
        return event

    def unsubscribe(self, queue: str, event: asyncio.Event) -> None:
        self._waiters[queue].discard(event)

    def _wake(self, queue: str | None) -> None:
        for name, events in self._waiters.items():
            if queue is None or name == queue:
                for event in events:
                    event.set()

    async def _run(self) -> None:
        import psycopg

        backoff = self._backoff_min_s
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self._conninfo, autocommit=True, connect_timeout=10
                ) as conn:
                    self._conn = conn
                    await conn.execute(f"LISTEN {NOTIFY_CHANNEL}")
                    self.connects += 1
                    self._wake(None)  # anything sent while we were not listening
                    while True:
                        async for note in conn.notifies(timeout=self._liveness_s):
                            self._wake(note.payload)
                        await conn.execute("SELECT 1")  # liveness probe, raises when lost
                        self.probes += 1
                        backoff = self._backoff_min_s  # the connection survived an interval
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # never log the exception text: it may carry connection details
                log.warning("queue_listen_lost", error=type(exc).__name__, retry_in_s=backoff)
            finally:
                self._conn = None
            await self._sleep(backoff)
            backoff = min(backoff * 2, self._backoff_max_s)

    async def kill_connection(self) -> None:
        """Close the LISTEN connection (test hook; the loop then reconnects)."""
        conn = self._conn
        if conn is not None:
            await conn.close()

    async def aclose(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


# one listener per database URL (not per engine: ids are reused after GC and every queue of
# a worker process builds its own engine); an in-memory key only, never logged or exposed
_LISTENERS: dict[str, _QueueListener] = {}


def _listener_for(engine: AsyncEngine) -> _QueueListener:
    key = _QueueListener.conninfo_of(engine)
    listener = _LISTENERS.get(key)
    if listener is None or listener.loop is not asyncio.get_running_loop():
        listener = _LISTENERS[key] = _QueueListener(key)
    return listener


async def aclose_queue(queue: object) -> None:
    """Close what a queue holds open (the LISTEN connection), where it has ``aclose``."""
    aclose = getattr(queue, "aclose", None)
    if aclose is not None:
        await aclose()


class PostgresQueue:
    """Queue in ``app.queue_messages`` (migration 0013) with SQS semantics.

    * ``send`` runs with the **producer** engine (``bomagent_app``) in the message's
      tenant context: RLS lets the app role insert rows of that tenant only.
    * ``receive``/``ack`` run with the **consumer** engine (``bomagent_platform``), which
      may read and update the delivery bookkeeping across tenants (explicit policies in
      0013, no BYPASSRLS); handlers then work in the message's tenant (``process_one``).
    * A received message is invisible for ``visibility_timeout_s`` and comes back unless
      it is acknowledged; once it was received ``max_receive_count`` times and is visible
      again, it is dead-lettered (``dead_at``) instead of delivered, like an SQS redrive.
    * Rows are claimed with ``FOR UPDATE SKIP LOCKED``: concurrent consumers (threads,
      processes, machines) never receive the same message at the same time.
    * ``receive(wait_seconds=...)`` long-polls by re-querying every ``poll_interval_s``.
    * ``notify=True`` (``BOMAGENT_QUEUE_NOTIFY``; off by default because transaction poolers
      break LISTEN): ``send`` also runs ``pg_notify('bomagent_queue', <queue name>)`` in its
      transaction and waiting receivers wake on it instead of sleeping the full poll
      interval. Only an optimisation - polling stays the source of truth.
    """

    def __init__(
        self,
        name: str,
        *,
        producer_engine: AsyncEngine | None = None,
        consumer_engine: AsyncEngine | None = None,
        visibility_timeout_s: float = 900.0,
        max_receive_count: int = 5,
        poll_interval_s: float = 1.0,
        notify: bool = False,
    ) -> None:
        if not _QUEUE_NAME.fullmatch(name):
            raise ValueError(f"invalid queue name {name!r}")
        self.name = name
        self._producer = producer_engine
        self._consumer = consumer_engine
        self._visibility = visibility_timeout_s
        self._max_receive = max_receive_count
        self._poll = poll_interval_s
        self._notify = notify
        self._listener: _QueueListener | None = None

    def _listener_for_tests(self) -> _QueueListener | None:
        return self._listener

    async def aclose(self) -> None:
        """Stop the shared LISTEN connection (idempotent; polling keeps working)."""
        listener, self._listener = self._listener, None
        if listener is not None and listener.detach(self):
            # last queue on this database: stop the shared connection
            for key, known in list(_LISTENERS.items()):
                if known is listener:
                    del _LISTENERS[key]
            await listener.aclose()

    def _engine(self, side: str) -> AsyncEngine:
        engine = self._producer if side == "producer" else self._consumer
        if engine is None:
            raise RuntimeError(f"PostgresQueue {self.name!r} has no {side} engine")
        return engine

    async def send(self, message: Message) -> None:
        active = current_tenant()
        if active is not None and active.tenant_id != message.tenant_id:
            raise PermissionError("message belongs to another tenant than the active context")
        async with tenant_transaction(self._engine("producer"), message.tenant_id) as conn:
            await conn.execute(
                text(
                    "INSERT INTO app.queue_messages (id, tenant_id, queue, message)"
                    " VALUES (:i, :t, :q, CAST(:m AS jsonb))"
                ),
                {
                    "i": uuid.uuid4(),
                    "t": message.tenant_id,
                    "q": self.name,
                    "m": message.model_dump_json(),
                },
            )
            if self._notify:
                # delivered on commit; the payload is the queue name, never message content
                await conn.execute(
                    text("SELECT pg_notify(:c, :q)"), {"c": NOTIFY_CHANNEL, "q": self.name}
                )

    async def _receive_once(self, max_messages: int) -> list[Received]:
        async with platform_transaction(self._engine("consumer")) as conn:
            dead = await conn.execute(
                text(
                    "UPDATE app.queue_messages SET dead_at = now() WHERE id IN ("
                    " SELECT id FROM app.queue_messages WHERE queue = :q AND dead_at IS NULL"
                    " AND visible_at <= now() AND receive_count >= :max"
                    " FOR UPDATE SKIP LOCKED) RETURNING id"
                ),
                {"q": self.name, "max": self._max_receive},
            )
            for row_id in dead.scalars():
                metrics.record_queue_dead(self.name)
                log.error("queue_message_dead", queue=self.name, queue_message_id=str(row_id))
            rows = (
                await conn.execute(
                    text(
                        "WITH picked AS ("
                        " SELECT id FROM app.queue_messages WHERE queue = :q"
                        " AND dead_at IS NULL AND visible_at <= now()"
                        " ORDER BY visible_at, enqueued_at LIMIT :n FOR UPDATE SKIP LOCKED)"
                        " UPDATE app.queue_messages m SET receive_count = m.receive_count + 1,"
                        " visible_at = clock_timestamp() + make_interval(secs => :vt),"
                        " receipt = gen_random_uuid()"
                        " FROM picked WHERE m.id = picked.id"
                        " RETURNING m.id, m.receipt, m.message, m.visible_at"
                    ),
                    {"q": self.name, "n": max_messages, "vt": self._visibility},
                )
            ).all()
        out: list[Received] = []
        for row in sorted(rows, key=lambda r: r.visible_at):
            try:
                message = Message.model_validate(row.message)
            except ValueError:
                # poison message: never acknowledged, so it is dead-lettered after
                # max_receive_count receives; it never blocks other messages of the batch
                log.warning("message_invalid", queue_message_id=str(row.id))
                continue
            out.append(Received(message, f"{row.id}:{row.receipt}"))
        return out

    async def receive(self, *, max_messages: int = 10, wait_seconds: int = 10) -> list[Received]:
        deadline = time.monotonic() + max(wait_seconds, 0)
        if not (self._notify and wait_seconds > 0):
            while True:
                out = await self._receive_once(max_messages)
                if out or time.monotonic() >= deadline:
                    return out
                await asyncio.sleep(min(self._poll, max(deadline - time.monotonic(), 0)))
        listener = self._listener = _listener_for(self._engine("consumer"))
        listener.attach(self)
        event = listener.subscribe(self.name)  # before the query: no wake-up can slip between
        try:
            while True:
                event.clear()
                out = await self._receive_once(max_messages)
                if out or time.monotonic() >= deadline:
                    return out
                timeout = min(self._poll, max(deadline - time.monotonic(), 0))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(event.wait(), timeout)
        finally:
            listener.unsubscribe(self.name, event)

    async def ack(self, received: Received) -> None:
        """Delete the message - only while ``received`` is its latest delivery (a stale
        receipt after the visibility timeout expired and another consumer took the
        message leaves it alone, as SQS does for an expired receipt handle)."""
        row_id, receipt = received.receipt.split(":", 1)
        async with platform_transaction(self._engine("consumer")) as conn:
            await conn.execute(
                text("DELETE FROM app.queue_messages WHERE id = :i AND receipt = :r"),
                {"i": uuid.UUID(row_id), "r": uuid.UUID(receipt)},
            )

    async def release(
        self, received: Received, delay_s: float, *, count_receive: bool = True
    ) -> None:
        await self._set_visible(received, delay_s, uncount=not count_receive)

    async def extend(self, received: Received, seconds: float) -> None:
        await self._set_visible(received, seconds, uncount=False)

    async def _set_visible(self, received: Received, delay_s: float, *, uncount: bool) -> None:
        row_id, receipt = received.receipt.split(":", 1)
        async with platform_transaction(self._engine("consumer")) as conn:
            await conn.execute(
                text(
                    "UPDATE app.queue_messages"
                    " SET visible_at = clock_timestamp() + make_interval(secs => :d),"
                    " receive_count = CASE WHEN :u THEN greatest(receive_count - 1, 0)"
                    " ELSE receive_count END"
                    " WHERE id = :i AND receipt = :r AND dead_at IS NULL"
                ),
                {
                    "i": uuid.UUID(row_id),
                    "r": uuid.UUID(receipt),
                    "d": max(delay_s, 0.0),
                    "u": uncount,
                },
            )

    async def dead_letter_count(self) -> int:
        async with platform_transaction(self._engine("consumer")) as conn:
            count = await conn.scalar(
                text(
                    "SELECT count(*) FROM app.queue_messages"
                    " WHERE queue = :q AND dead_at IS NOT NULL"
                ),
                {"q": self.name},
            )
        return int(count or 0)

    async def purge_dead(self, *, older_than_s: float = 14 * 24 * 3600) -> int:
        """Delete dead letters older than ``older_than_s`` (default 14 days, like the
        SQS dead-letter queues' retention in AWS)."""
        async with platform_transaction(self._engine("consumer")) as conn:
            result = await conn.execute(
                text(
                    "DELETE FROM app.queue_messages WHERE queue = :q AND dead_at IS NOT NULL"
                    " AND dead_at <= now() - make_interval(secs => :age)"
                ),
                {"q": self.name, "age": older_than_s},
            )
        return int(result.rowcount)


#: same visibility timeouts and redrive count as the SQS queues in AWS (infra data stack)
QUEUE_VISIBILITY_S: dict[str, float] = {"ingest": 600.0, "runs": 3600.0, "kb": 900.0}
MAX_RECEIVE_COUNT = 5
#: a run that has written nothing for this long has lost its worker and is resumed on
#: redelivery (agent worker default ``BOMAGENT_RUN_RESUME_STALE_S``); must exceed the longest
#: single LLM call
RUN_RESUME_STALE_S = 1200.0
#: while a run's handler is alive its message is kept invisible: extended to
#: ``RUNS_EXTEND_S`` every ``RUNS_HEARTBEAT_S``, so a live run longer than the visibility
#: timeout is never redelivered and a dead worker's run comes back within ``RUNS_EXTEND_S``
RUNS_HEARTBEAT_S = 300.0
RUNS_EXTEND_S = 900.0


def make_queue(
    settings: ServiceSettings,
    name: str,
    *,
    sqs_url: str | None,
    producer_engine: AsyncEngine | None = None,
    consumer_engine: AsyncEngine | None = None,
) -> Queue | None:
    """The queue ``name`` for ``settings.queue_backend``: SQS (``sqs_url``; ``None`` when
    unset) or ``PostgresQueue`` (producer = app role engine, consumer = platform role)."""
    if settings.queue_backend == "postgres":
        return PostgresQueue(
            name,
            producer_engine=producer_engine,
            consumer_engine=consumer_engine,
            visibility_timeout_s=QUEUE_VISIBILITY_S.get(name, 900.0),
            max_receive_count=MAX_RECEIVE_COUNT,
            poll_interval_s=settings.queue_poll_interval_s,
            notify=settings.queue_notify,
        )
    if sqs_url:
        return SqsQueue(sqs_url, region=settings.aws_region, endpoint_url=settings.aws_endpoint_url)
    return None


def consumer_queue(settings: ServiceSettings, name: str, *, sqs_url: str | None) -> Queue | None:
    """The queue a worker consumes; ``None`` (health-only mode) when nothing is configured.
    The postgres backend consumes with the platform role (``platform_database_url``)."""
    consumer: AsyncEngine | None = None
    if settings.queue_backend == "postgres":
        if not settings.platform_database_url:
            raise RuntimeError(
                "BOMAGENT_PLATFORM_DATABASE_URL (or BOMAGENT_PLATFORM_DATABASE_PASSWORD) is"
                " required to consume the postgres queue"
            )
        consumer = make_engine(settings.platform_database_url, pool_size=2)
    return make_queue(settings, name, sqs_url=sqs_url, consumer_engine=consumer)


Handler = Callable[[Message], Awaitable[None]]


RELEASE_TIMEOUT_S = 5.0


async def _release(
    queue: Queue, received: Received, delay_s: float, *, count_receive: bool = True
) -> None:
    try:
        await asyncio.wait_for(
            queue.release(received, delay_s, count_receive=count_receive), RELEASE_TIMEOUT_S
        )
    except Exception:
        # the message then comes back after the visibility timeout, as before
        log.warning("message_release_failed", message_id=str(received.message.message_id))


async def _heartbeat(queue: Queue, received: Received, every_s: float, extend_s: float) -> None:
    """Keep the message of a running handler invisible: a live run longer than the visibility
    timeout is then never redelivered (and never counts receives towards dead-lettering)."""
    while True:
        await asyncio.sleep(every_s)
        try:
            await asyncio.wait_for(queue.extend(received, extend_s), RELEASE_TIMEOUT_S)
        except Exception:
            log.warning("message_heartbeat_failed", message_id=str(received.message.message_id))


async def process_one(
    queue: Queue,
    received: Received,
    handler: Handler,
    *,
    release_delay_s: float = 0.0,
    heartbeat_s: float | None = None,
    extend_s: float = 900.0,
) -> bool:
    """Run ``handler`` in the message's tenant + trace context; ack only on success.

    A handler that is cancelled (graceful shutdown, deploy) releases its message so it is
    redelivered after ``release_delay_s`` rather than the rest of the visibility timeout;
    ``RetryLaterError`` hands it back after the delay the handler asks for, without counting
    the receive (not a failure). With ``heartbeat_s`` the message's visibility is extended to
    ``extend_s`` every ``heartbeat_s`` while the handler runs."""
    msg = received.message
    token = otel_context.attach(extract(msg.trace_carrier))
    try:
        with (
            tracer.start_as_current_span(
                f"process {msg.type}",
                kind=trace.SpanKind.CONSUMER,
                attributes={
                    "messaging.message.id": str(msg.message_id),
                    "messaging.operation.type": "process",
                    "tenant.id": str(msg.tenant_id),
                },
            ) as span,
            tenant_scope(msg.tenant_context()),
        ):
            beat = (
                asyncio.create_task(_heartbeat(queue, received, heartbeat_s, extend_s))
                if heartbeat_s
                else None
            )
            try:
                try:
                    await handler(msg)
                finally:  # never extend after the message was released or acked
                    if beat is not None:
                        beat.cancel()
                        await asyncio.gather(beat, return_exceptions=True)
            except asyncio.CancelledError:
                log.info("message_released", message_type=msg.type, delay_s=release_delay_s)
                # a shutdown hand-back is not a failure: it does not count towards dead-lettering
                await asyncio.shield(
                    _release(queue, received, release_delay_s, count_receive=False)
                )
                raise
            except RetryLaterError as exc:
                log.info("message_retry_later", message_type=msg.type, delay_s=exc.retry_after_s)
                await _release(queue, received, exc.retry_after_s, count_receive=False)
                return False
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(trace.StatusCode.ERROR, type(exc).__name__)
                log.warning("message_failed", message_type=msg.type, error=type(exc).__name__)
                return False
        await queue.ack(received)
        return True
    finally:
        otel_context.detach(token)


async def consume_forever(
    queue: Queue,
    handler: Handler,
    *,
    stop: asyncio.Event,
    wait_seconds: int = 10,
    max_messages: int = 10,
    release_delay_s: float = 0.0,
    heartbeat_s: float | None = None,
    extend_s: float = 900.0,
) -> None:
    """Long-poll loop used by workers (cancel via ``stop``). Slow handlers pass
    ``max_messages=1``: messages of a batch wait unprocessed while earlier ones run, and
    must not outlive the queue's visibility timeout."""
    while not stop.is_set():
        try:
            batch = await queue.receive(wait_seconds=wait_seconds, max_messages=max_messages)
        except Exception:
            log.exception("queue_receive_failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=2)
            continue
        for i, item in enumerate(batch):
            try:
                await process_one(
                    queue,
                    item,
                    handler,
                    release_delay_s=release_delay_s,
                    heartbeat_s=heartbeat_s,
                    extend_s=extend_s,
                )
            except asyncio.CancelledError:
                for waiting in batch[i + 1 :]:  # received but never started: back at once
                    await asyncio.shield(_release(queue, waiting, 0.0, count_receive=False))
                raise
        if not batch:
            await asyncio.sleep(0)


async def stop_consumer(task: asyncio.Task[None], stop: asyncio.Event, *, grace_s: float) -> None:
    """Stop a ``consume_forever`` task: let the current message finish for ``grace_s``, then
    cancel it, which releases its message (``process_one``) before the host kills the process
    (ECS waits 30 s by default)."""
    stop.set()
    done, _ = await asyncio.wait({task}, timeout=grace_s)
    if not done:
        log.warning("consumer_cancelled_after_grace", grace_s=grace_s)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
