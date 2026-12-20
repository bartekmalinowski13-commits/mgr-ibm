from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

from fastapi import FastAPI

from bomagent_common.config import ServiceSettings
from bomagent_common.db import make_engine, ping
from bomagent_common.health import ReadinessCheck
from bomagent_common.logging import get_logger
from bomagent_common.messaging import (
    Handler,
    Message,
    Queue,
    aclose_queue,
    consume_forever,
    consumer_queue,
    stop_consumer,
)
from bomagent_common.service import Lifespan, create_service_app
from bomagent_common.shutdown import shutdown_of
from bomagent_common.telemetry import shutdown_telemetry
from bomagent_kb_indexer import __version__

log = get_logger(__name__)


async def _noop(message: Message) -> None:  # health-only mode (no queue configured)
    return None


class Settings(ServiceSettings):
    service_name: str = "bomagent-kb-indexer"
    queue_url: str | None = None  # SQS queue with work for this worker
    queue_name: str = "kb"  # postgres queue backend: queue name in app.queue_messages
    queue_wait_seconds: int = 10
    #: on shutdown the current message may finish for this long, then it is cancelled and
    #: released (inside ECS's default 30 s stop timeout)
    consumer_stop_grace_s: float = 20.0
    files_bucket: str = "bomagent-local-files"
    global_bucket: str | None = None
    llm_gateway_url: str | None = None
    llm_gateway_key: str | None = None
    embedding_model: str = "fake-embedding"
    #: explicit opt-in to hashing embeddings outside local/test (ARCH-07)
    allow_fake_llm: bool = False
    use_docling: bool = False


def build_handler(settings: Settings) -> Handler:
    """Wire the indexer from settings (gateway embeddings, S3, both DB roles)."""
    from bomagent_common.storage import make_object_store
    from bomagent_kb import KnowledgeBase
    from bomagent_kb_indexer.handler import KbIndexer
    from bomagent_llm.embeddings import EmbeddingClient, GatewayEmbeddings, HashingEmbeddings

    if settings.database_url is None:
        raise RuntimeError("BOMAGENT_DATABASE_URL is required")
    embedder: EmbeddingClient
    if settings.llm_gateway_url and settings.llm_gateway_key:
        embedder = GatewayEmbeddings(
            settings.llm_gateway_url, settings.llm_gateway_key, settings.embedding_model
        )
    elif settings.environment in {"local", "test"} or settings.allow_fake_llm:
        embedder = HashingEmbeddings()
    else:
        raise RuntimeError(
            "BOMAGENT_LLM_GATEWAY_URL/KEY are required outside local/test"
            " (BOMAGENT_ALLOW_FAKE_LLM=true opts in to non-semantic hashing embeddings)"
        )
    indexer = KbIndexer(
        kb=KnowledgeBase(embedder),
        app_engine=make_engine(settings.database_url),
        tenant_store=make_object_store(settings, settings.files_bucket),
        platform_engine=make_engine(settings.platform_database_url)
        if settings.platform_database_url
        else None,
        global_store=make_object_store(settings, settings.global_bucket, enforce_tenant=False)
        if settings.global_bucket
        else None,
        use_docling=settings.use_docling,
    )
    return indexer.handle


def _make_lifespan(settings: Settings, queue: Queue | None, handler: Handler) -> Lifespan:
    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        stop = asyncio.Event()
        shutdown_of(app).on_request(stop.set)  # SIGTERM: claim nothing new
        task: asyncio.Task[None] | None = None
        if queue is not None:
            task = asyncio.create_task(
                consume_forever(queue, handler, stop=stop, wait_seconds=settings.queue_wait_seconds)
            )
            log.info("consumer_started", queue="kb")
        try:
            yield
        finally:
            if task is not None:
                await stop_consumer(task, stop, grace_s=settings.consumer_stop_grace_s)
            stop.set()
            if queue is not None:
                await aclose_queue(queue)  # the LISTEN connection, where the queue has one
            shutdown_telemetry()

    return lifespan


def create_app(settings: Settings | None = None, handler: Handler | None = None) -> FastAPI:
    settings = settings or Settings()
    readiness: dict[str, ReadinessCheck] = {}
    if settings.database_url:
        engine = make_engine(settings.database_url, pool_size=2)

        async def database() -> bool:
            return await ping(engine)

        readiness["database"] = database
    queue = consumer_queue(settings, settings.queue_name, sqs_url=settings.queue_url)
    return create_service_app(
        settings,
        version=__version__,
        title="BOM Agent KB indexer",
        readiness=readiness,
        lifespan=_make_lifespan(
            settings, queue, handler or (build_handler(settings) if queue else _noop)
        ),
        docs=False,
    )
