"""One process for the Supabase pilot: the API, the three workers and the built SPA.

* **API** - ``bomagent_api.create_app`` unchanged (routes, auth, outbox relay and the
  stuck-run reaper in its maintenance loop); Supabase Auth tokens via the ``oidc_*``
  settings, whose defaults here are Supabase's.
* **Workers** - ingest, agent and KB indexer handlers consume ``PostgresQueue``s
  (``app.queue_messages``) with the platform role; every handler runs in the message's
  tenant context with the app role (RLS), exactly as the separate AWS services do. Design
  files are parsed in the resource-limited sandbox (``bomagent_cad.sandbox``, used by the
  handlers).
* **SPA** - files from ``static_dir``; any other non-API GET path falls back to
  ``index.html``; ``/config.json`` tells the SPA how to sign in (the Supabase anon key is
  public by design - RLS of *our* database never trusts it, the API verifies the user JWT).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, Self
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncEngine

from bomagent_agent_worker.handler import RunWorker
from bomagent_agent_worker.trace_cap import DEFAULT_TRACE_MAX_BYTES
from bomagent_agents.fake_responder import heuristic_responder
from bomagent_agents.retrieval import Retriever
from bomagent_allinone.bff import install_bff
from bomagent_allinone.posture import log_security_posture, security_posture
from bomagent_api.app import Settings as ApiSettings
from bomagent_api.app import create_app as create_api
from bomagent_api.app import enforce_egress_policy, require_https
from bomagent_common.config import QueueBackend
from bomagent_common.db import make_engine
from bomagent_common.logging import get_logger
from bomagent_common.messaging import (
    RUNS_EXTEND_S,
    RUNS_HEARTBEAT_S,
    Handler,
    PostgresQueue,
    Queue,
    aclose_queue,
    consume_forever,
    make_queue,
)
from bomagent_common.problems import ProblemError, problem_response
from bomagent_common.shutdown import shutdown_of
from bomagent_common.storage import InMemoryObjectStore, ObjectStore, make_object_store
from bomagent_ingest.handler import IngestWorker
from bomagent_ingest.parser_spool import ParserMode, client_from_settings, ensure_parser_configured
from bomagent_ingest.scanner import ensure_real_scanner, ensure_scanner_configured
from bomagent_kb import KnowledgeBase
from bomagent_kb_indexer.handler import KbIndexer
from bomagent_llm.catalog import load_catalog
from bomagent_llm.chat import ChatClient, FakeChat, GatewayChat
from bomagent_llm.embeddings import EmbeddingClient, GatewayEmbeddings, HashingEmbeddings
from bomagent_llm.eu_guard import is_private_endpoint

log = get_logger(__name__)
QUEUES = ("ingest", "runs", "kb")
SUPABASE_ALGORITHMS = ["ES256", "RS256"]
SUPABASE_NAME_CLAIMS = ["user_metadata.full_name", "user_metadata.name"]
IMMUTABLE = "public, max-age=31536000, immutable"
MIN_SESSION_KEY_CHARS = 32
RetrieverFactory = Callable[[uuid.UUID, str | None], Retriever]


SOCIAL_PROVIDERS = ("google", "azure", "apple")  # Supabase ids; Microsoft is "azure"
#: response headers of every SPA and API response (the API adds HSTS, X-Frame-Options, ...)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
#: ``scheme://host[:port]`` with nothing that could end a CSP source or start a directive
_ORIGIN = re.compile(
    r"^(?P<scheme>https?)://(?P<host>[A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?$"
)


def _csp_origin(entry: str) -> str | None:
    """``entry`` as a normalised CSP origin, or ``None`` when it is not an acceptable one:
    ``https://`` always, ``http://`` only for a private host (the customer's own network)."""
    candidate = entry.rstrip("/") if entry.endswith("/") and entry.count("/") == 3 else entry
    match = _ORIGIN.match(candidate)
    if match is None:
        return None
    if match["scheme"] == "http" and not is_private_endpoint(candidate):
        return None
    return candidate


def _issuer_origin(issuer: str | None) -> str | None:
    """``scheme://host[:port]`` of the OIDC issuer (never its path), or ``None`` when the
    issuer is empty or its origin is not an acceptable CSP source (same rule as the extras)."""
    if not issuer:
        return None
    try:
        parts = urlsplit(issuer)
        host, port = parts.hostname, parts.port
    except ValueError:  # bad port or bracketed host
        return None
    if not host or parts.scheme not in ("http", "https"):
        return None
    host = f"[{host}]" if ":" in host else host
    return _csp_origin(f"{parts.scheme}://{host}" + (f":{port}" if port else ""))


class Settings(ApiSettings):
    """API settings plus the pilot's: Supabase defaults, SPA, in-process workers."""

    service_name: str = "bomagent-allinone"
    #: Fly's proxy is the socket peer; its edge header carries the real client (SEC-03)
    client_ip_header: str | None = Field(
        default_factory=lambda: "Fly-Client-IP" if os.environ.get("FLY_APP_NAME") else None
    )
    queue_backend: QueueBackend = "postgres"
    oidc_audience: str = "authenticated"
    oidc_algorithms: list[str] = Field(default_factory=lambda: list(SUPABASE_ALGORITHMS))
    oidc_email_verified_claim: str = "user_metadata.email_verified"
    oidc_name_claims: list[str] = Field(default_factory=lambda: list(SUPABASE_NAME_CLAIMS))
    #: ``https://<ref>.supabase.co``: issuer and JWKS default to its ``/auth/v1``
    supabase_url: str | None = None
    #: the project's anon (publishable) key - public by design, handed to the SPA
    supabase_anon_key: str | None = None
    #: generic OIDC sign-in (Entra ID, AD FS, Keycloak, ...) served to the SPA in
    #: ``/config.json`` when ``auth_mode`` is ``oidc`` and Supabase is not configured; the
    #: issuer is ``oidc_issuer`` (``BOMAGENT_OIDC_ISSUER``), the one the API validates tokens of
    oidc_client_id: str | None = None
    #: unset = ``<origin of the request>/auth/callback``
    oidc_redirect_uri: str | None = None
    oidc_scopes: str = "openid profile email"
    #: how the browser signs in (ADR-0027). ``spa`` (default): the SPA runs the code flow and
    #: sends the ID token as a bearer token. ``bff``: the server runs the flow and keeps the
    #: tokens; the browser holds only an HttpOnly session cookie (``BOMAGENT_AUTH_SESSION``)
    auth_session: Literal["spa", "bff"] = "spa"
    #: secret the session cookie machinery derives its keys from (seals the refresh token and
    #: the login state, signs CSRF tokens); >= 32 characters; ``BOMAGENT_SESSION_KEY_FILE``
    session_key: str | None = Field(default=None, repr=False)
    #: bff: a confidential client's secret at the identity provider (unset = public client with
    #: PKCE only); ``BOMAGENT_OIDC_CLIENT_SECRET_FILE`` is supported
    oidc_client_secret: str | None = Field(default=None, repr=False)
    #: bff: a session ends after this many seconds without a request / after this many in all
    session_idle_s: int = Field(default=1800, ge=60)
    session_absolute_s: int = Field(default=8 * 3600, ge=60)
    #: extra origins the SPA may connect to (``connect-src``), space separated; ``https://``
    #: or ``http://`` with a private host (``BOMAGENT_CSP_CONNECT_SRC``)
    csp_connect_src: str = ""
    #: built SPA (``apps/web/dist``); unset = API only
    static_dir: str | None = None
    #: comma-separated Supabase social providers shown on the sign-in page (``google``,
    #: ``azure`` = Microsoft, ``apple``); empty = e-mail + password only
    social_providers: str = ""
    #: what this process runs (audit ARCH-02): ``all`` = API + SPA + workers (the pilot today),
    #: ``web`` = API + SPA only, ``worker`` = the queue consumers only (no SPA, no sign-in
    #: config, no outbox relay/reaper); lets Fly run them as separate process groups
    role: Literal["all", "web", "worker"] = "all"
    #: the SPA offers the A/B variant choice and variant badges (the thesis experiment); off =
    #: the SPA hides them and starts variant B. Served in ``/config.json``
    #: (``BOMAGENT_RESEARCH_MODE``); the API, ``bomagent experiment`` and stored runs are unchanged
    research_mode: bool = True
    #: refuse to start the workers without a real scanner (on-prem bundle sets it)
    malware_scan_required: bool = False
    malware_scan_clamd_addr: str | None = None  # BOMAGENT_MALWARE_SCAN_CLAMD_ADDR
    #: ``inprocess`` (default) parses in a sandboxed child of the worker; ``spool`` hands files to
    #: the separate ``BOMAGENT_ROLE=parser`` process through a shared directory (ADR-0026)
    parser_mode: ParserMode = "inprocess"
    parser_spool_dir: str | None = None  # BOMAGENT_PARSER_SPOOL_DIR
    start_workers: bool = True
    queue_wait_seconds: int = 5
    db_pool_size: int = 5  # app role; the platform role uses 2 (mind the pooler's limits)
    #: size cap of the ``runs.trace`` column in bytes (0 = off), DATA-01/02
    run_trace_max_bytes: int = DEFAULT_TRACE_MAX_BYTES
    dead_letter_retention_s: float = 14 * 24 * 3600.0
    use_docling: bool = False
    #: allow the deterministic fake LLM provider when no gateway is configured. ``None``
    #: (default) = allowed only in local/test; the pilot sets it explicitly while it still
    #: runs without a gateway (``BOMAGENT_ALLOW_FAKE_LLM``)
    allow_fake_llm: bool | None = None

    @property
    def runs_workers(self) -> bool:
        return self.start_workers and self.role in {"all", "worker"}

    @property
    def serves_web(self) -> bool:
        return self.role in {"all", "web"}

    @property
    def social_provider_ids(self) -> list[str]:
        """Known provider ids from ``social_providers``: lower-case, deduplicated, in order."""
        out: list[str] = []
        for raw in self.social_providers.split(","):
            provider = raw.strip().lower()
            if provider in SOCIAL_PROVIDERS and provider not in out:
                out.append(provider)
        return out

    @property
    def csp_connect_origins(self) -> list[str]:
        """Origins beyond ``'self'`` that the SPA's CSP allows ``connect-src`` to: Supabase,
        the OIDC issuer (``oidc`` auth only) and the operator's extra entries."""
        found = [
            self.supabase_url.rstrip("/") if self.supabase_url else None,
            _issuer_origin(self.oidc_issuer) if self.auth_mode == "oidc" else None,
            *(_csp_origin(e) for e in self.csp_connect_src.split()),
        ]
        out: list[str] = []
        for origin in found:
            if origin and origin not in out:
                out.append(origin)
        return out

    @model_validator(mode="after")
    def _oidc_sign_in(self) -> Self:
        if (
            self.auth_mode == "oidc"
            and self.oidc_issuer
            and _issuer_origin(self.oidc_issuer) is None
        ):
            raise ValueError(  # never echo the value
                "BOMAGENT_OIDC_ISSUER must be an https:// URL (http:// only for a private host) "
                "without spaces or special characters in its host"
            )
        if (
            self.auth_mode == "oidc"
            and self.oidc_client_id
            and not self.supabase_url
            and not self.oidc_redirect_uri
            and self.environment not in ("local", "test")
        ):
            raise ValueError(
                "BOMAGENT_OIDC_REDIRECT_URI is required outside local/test when "
                "BOMAGENT_OIDC_CLIENT_ID is set"
            )
        return self

    @model_validator(mode="after")
    def _bff_session(self) -> Self:
        if self.auth_session != "bff":
            return self
        problems = []
        if self.auth_mode != "oidc" or self.supabase_url:
            problems.append(
                "BOMAGENT_AUTH_SESSION=bff needs BOMAGENT_AUTH_MODE=oidc and no"
                " BOMAGENT_SUPABASE_URL (generic OIDC providers only)"
            )
        if not self.oidc_issuer:
            problems.append("BOMAGENT_AUTH_SESSION=bff needs BOMAGENT_OIDC_ISSUER")
        if not self.oidc_client_id:
            problems.append("BOMAGENT_AUTH_SESSION=bff needs BOMAGENT_OIDC_CLIENT_ID")
        if not self.session_key or len(self.session_key) < MIN_SESSION_KEY_CHARS:
            problems.append(
                f"BOMAGENT_SESSION_KEY (or BOMAGENT_SESSION_KEY_FILE) must be set to a random"
                f" secret of at least {MIN_SESSION_KEY_CHARS} characters"
            )
        if self.oidc_userinfo_url:
            problems.append(
                "BOMAGENT_AUTH_SESSION=bff does not support BOMAGENT_OIDC_USERINFO_URL"
                " (there is no bearer token to send)"
            )
        if self.session_idle_s > self.session_absolute_s:
            problems.append("BOMAGENT_SESSION_IDLE_S must not exceed BOMAGENT_SESSION_ABSOLUTE_S")
        if problems:
            raise ValueError("; ".join(problems))  # names settings, never values
        return self

    @model_validator(mode="after")
    def _parser_configured(self) -> Self:
        if self.runs_workers:
            ensure_parser_configured(self.parser_mode, self.parser_spool_dir)
        return self

    @model_validator(mode="after")
    def _scanner_required(self) -> Self:
        if self.runs_workers:  # the processes that consume the ingest queue
            ensure_scanner_configured(
                required=self.malware_scan_required, address=self.malware_scan_clamd_addr
            )
        return self

    @model_validator(mode="after")
    def _csp_extra_origins(self) -> Self:
        for index, entry in enumerate(self.csp_connect_src.split(), start=1):
            if _csp_origin(entry) is None:  # never echo the value: it may carry credentials
                raise ValueError(
                    f"BOMAGENT_CSP_CONNECT_SRC entry {index} is not an allowed origin: use "
                    "https://host[:port], or http://host[:port] for a private host"
                )
        return self

    @model_validator(mode="after")
    def _supabase_defaults(self) -> Self:
        if self.queue_backend != "postgres":
            raise ValueError("the all-in-one process supports only the postgres queue backend")
        if self.supabase_url:
            self.supabase_url = self.supabase_url.rstrip("/")
            self.oidc_issuer = self.oidc_issuer or f"{self.supabase_url}/auth/v1"
            self.oidc_jwks_url = (
                self.oidc_jwks_url or f"{self.supabase_url}/auth/v1/.well-known/jwks.json"
            )
            # user_metadata is user-editable: ask Supabase Auth whether the e-mail is
            # confirmed where it matters (organisation creation, invitations)
            self.oidc_userinfo_url = self.oidc_userinfo_url or f"{self.supabase_url}/auth/v1/user"
            self.oidc_userinfo_apikey = self.oidc_userinfo_apikey or self.supabase_anon_key
        local = self.environment in ("local", "test")
        if self.allow_fake_llm is None:
            self.allow_fake_llm = local  # fail closed outside local/test (see ``_llm``)
        if not local:
            # Supabase is reached over the internet; so is the gateway unless it is another
            # Fly app of the same organisation on the private 6PN network (``*.internal``)
            hosts = self.private_hosts
            require_https(self, (*self._HTTPS_ONLY, "supabase_url"), private_hosts=hosts)
            if not _is_private_network_url(self.llm_gateway_url):
                require_https(self, ("llm_gateway_url",), private_hosts=hosts)
        return self


def _is_private_network_url(url: str | None) -> bool:
    """``http(s)://<app>.internal[:port]``: Fly's private 6PN DNS (WireGuard, same org)."""
    if not url:
        return False
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    return parsed.scheme in ("http", "https") and host.endswith(".internal") and len(host) > 9


def spa_csp(connect_origins: Sequence[str], *, style_nonce: str | None = None) -> str:
    """CSP for the SPA: own origin plus ``connect_origins`` (the IdP the browser signs in at
    directly: Supabase Auth or the customer's OIDC issuer, and the operator's extras).

    Scripts never get ``'unsafe-inline'``. Styles keep it by default: the built SPA has no
    inline ``<style>`` or ``style=`` markup of its own (React style props are CSSOM), but the
    Radix dialog and menu inject a ``<style>`` element at run time (``react-remove-scroll-bar``).
    With ``style_nonce`` (BFF mode, ADR-0027) ``style-src`` is ``'self' 'nonce-...'`` instead:
    the server puts the same nonce in ``<meta name="csp-nonce">`` and the SPA hands it to those
    libraries (``__webpack_nonce__``)."""
    connect = " ".join(["'self'", *(o.rstrip("/") for o in connect_origins)])
    style = f"'self' 'nonce-{style_nonce}'" if style_nonce else "'self' 'unsafe-inline'"
    return (
        f"default-src 'self'; script-src 'self'; style-src {style}; "
        "img-src 'self' data: blob:; font-src 'self' data:; "
        f"connect-src {connect}; object-src 'none'; base-uri 'self'; form-action 'self'; "
        "frame-ancestors 'none'"
    )


def _llm(settings: Settings) -> tuple[ChatClient, EmbeddingClient]:
    """The EU LLM gateway when configured; the fake provider only when explicitly allowed."""
    url, key = settings.llm_gateway_url, settings.llm_gateway_key
    if bool(url) != bool(key):
        raise RuntimeError(
            "BOMAGENT_LLM_GATEWAY_URL and BOMAGENT_LLM_GATEWAY_KEY must be set both or not at all"
        )
    if url and key:
        return (
            GatewayChat(url, key),
            GatewayEmbeddings(url, key, settings.embedding_model),
        )
    if not settings.allow_fake_llm:
        raise RuntimeError(
            "no LLM gateway configured: set BOMAGENT_LLM_GATEWAY_URL and BOMAGENT_LLM_GATEWAY_KEY"
            " (EU gateway, ADR-0006) or, for a demo without real models,"
            " BOMAGENT_ALLOW_FAKE_LLM=true"
        )
    log.warning("llm_fake_provider", reason="BOMAGENT_ALLOW_FAKE_LLM and no gateway configured")
    return FakeChat(heuristic_responder), HashingEmbeddings()


def effective_settings(settings: Settings) -> Settings:
    """The settings the API is built with. A worker process leaves the outbox relay, the
    stuck-run reaper and the audit anchors to the web process (they run there, several
    replicas may overlap). Web and worker processes report as ``bomagent-allinone-<role>`` so
    their traces and metrics can be told apart."""
    if settings.role == "all":
        return settings
    update: dict[str, Any] = {"service_name": f"{settings.service_name}-{settings.role}"}
    if settings.role == "worker":
        update["maintenance_interval_s"] = 0.0
    return settings.model_copy(update=update)


def create_app(
    settings: Settings | None = None,
    *,
    engine: AsyncEngine | None = None,
    platform_engine: AsyncEngine | None = None,
    store: ObjectStore | None = None,
    chat: ChatClient | None = None,
    kb: KnowledgeBase | None = None,
    retriever_factory: RetrieverFactory | None = None,
    idp_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = settings or Settings()
    local = settings.environment in {"local", "test"}
    if engine is None and settings.database_url:
        engine = make_engine(settings.database_url, pool_size=settings.db_pool_size)
    if platform_engine is None and settings.platform_database_url:
        platform_engine = make_engine(settings.platform_database_url, pool_size=2)
    if engine is None or platform_engine is None:
        raise RuntimeError(
            "BOMAGENT_DATABASE_URL (app role) and BOMAGENT_PLATFORM_DATABASE_URL (platform"
            " role) are required (or their _PASSWORD + BOMAGENT_DATABASE_HOST)"
        )
    enforce_egress_policy(settings, load_catalog(), own_store=store is None)  # fail fast
    if store is None:
        store = (
            make_object_store(settings, settings.files_bucket)
            if not local or settings.s3_endpoint_url or settings.aws_endpoint_url
            else InMemoryObjectStore()
        )
    default_chat, embedder = _llm(settings)
    kb = kb or KnowledgeBase(embedder)
    queues: dict[str, Queue] = {}
    for name in QUEUES:
        queue = make_queue(
            settings, name, sqs_url=None, producer_engine=engine, consumer_engine=platform_engine
        )
        assert queue is not None  # postgres backend (validated in Settings)
        queues[name] = queue
    ingest = IngestWorker(
        engine,
        store,
        parser=client_from_settings(settings.parser_mode, settings.parser_spool_dir)
        if settings.runs_workers
        else None,
    )
    if settings.malware_scan_required and settings.runs_workers:
        ensure_real_scanner(ingest.scanner)  # the built scanner, not only the setting
    effective_chat = chat or default_chat
    handlers: dict[str, Handler] = {
        "ingest": ingest.handle,
        "runs": RunWorker(
            engine=engine,
            store=store,
            chat=effective_chat,
            kb=kb,
            retriever_factory=retriever_factory,
            allow_unregistered=local,
            trace_max_bytes=settings.run_trace_max_bytes,
            parser=ingest.parser.parse if ingest.parser is not None else None,
        ).handle,
        "kb": KbIndexer(
            kb=kb,
            app_engine=engine,
            tenant_store=store,
            platform_engine=platform_engine,
            use_docling=settings.use_docling,
        ).handle,
    }
    workers = _Workers(settings, queues, handlers)
    readiness = {"workers": workers.alive} if settings.runs_workers else {}
    app = create_api(
        effective_settings(settings),
        engine=engine,
        platform_engine=platform_engine,
        store=store,
        queues=queues,
        kb=kb,
        readiness=readiness,
    )
    app.state.workers = workers
    if settings.supabase_url and (settings.oidc_client_id or settings.oidc_redirect_uri):
        log.warning(
            "oidc_sign_in_ignored",
            reason="BOMAGENT_SUPABASE_URL is set, so /config.json serves Supabase sign-in; "
            "BOMAGENT_OIDC_CLIENT_ID / BOMAGENT_OIDC_REDIRECT_URI are ignored",
        )

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """The SPA's and the API's responses (errors included) carry the same hardening headers."""
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    fake = isinstance(default_chat, FakeChat)
    fake_embeddings = isinstance(embedder, HashingEmbeddings)
    posture = security_posture(
        settings,
        SimpleNamespace(
            store=store,
            queues=queues,
            chat=effective_chat,
            embedder=embedder,
            scanner=ingest.scanner,
        ),
    )
    app.state.readyz_info = {  # shown by /readyz
        "llm": "fake" if fake else "gateway",
        "embeddings": "fake" if fake_embeddings else "gateway",
    }
    # demo mode (UX-01): BOMs come from the deterministic fake model; the UI says so
    app.state.demo = fake
    if fake:
        # every run is answered by the fake provider anyway, so its catalogue entries
        # (``fake-closed``, the default model; residency ``local``) must be selectable
        # outside local/test; with the gateway the API's rule (no local models) applies
        app.state.allow_local_models = True
    _wrap_lifespan(app, workers, posture)
    if settings.auth_session == "bff" and settings.serves_web:
        install_bff(app, settings=settings, transport=idp_transport)  # before the SPA catch-all
    _install_frontend(app, settings)
    return app


#: redelivery delay of a message whose handler was cancelled at shutdown
RELEASE_DELAY_S = {"runs": RunWorker.resume_stale_after_s}


class _Workers:
    """The three queue consumers and the dead-letter purge, as asyncio tasks."""

    def __init__(
        self, settings: Settings, queues: dict[str, Queue], handlers: dict[str, Handler]
    ) -> None:
        self._settings = settings
        self._queues = queues
        self._handlers = handlers
        self._stop = asyncio.Event()
        self.tasks: list[asyncio.Task[None]] = []

    async def alive(self) -> bool:
        return bool(self.tasks) and not any(t.done() for t in self.tasks)

    def start(self) -> None:
        self._stop.clear()
        for name, queue in self._queues.items():
            self.tasks.append(
                asyncio.create_task(
                    consume_forever(
                        queue,
                        self._handlers[name],
                        stop=self._stop,
                        wait_seconds=self._settings.queue_wait_seconds,
                        max_messages=1,  # slow handlers: see consume_forever
                        # an interrupted run comes back when it can be taken over (resume)
                        release_delay_s=RELEASE_DELAY_S.get(name, 0.0),
                        heartbeat_s=RUNS_HEARTBEAT_S if name == "runs" else None,
                        extend_s=RUNS_EXTEND_S,
                    ),
                    name=f"consumer-{name}",
                )
            )
            log.info("consumer_started", queue=name, backend="postgres")
        self.tasks.append(asyncio.create_task(self._purge_loop(), name="dead-letter-purge"))

    async def _purge_loop(self) -> None:
        while not self._stop.is_set():
            for queue in self._queues.values():
                if isinstance(queue, PostgresQueue):
                    try:
                        await queue.purge_dead(older_than_s=self._settings.dead_letter_retention_s)
                    except Exception:
                        log.exception("dead_letter_purge_failed", queue=queue.name)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=3600)

    def request_stop(self) -> None:
        """Consumers finish their current message and take no new one (``stop`` follows)."""
        self._stop.set()

    async def stop(self, grace_s: float = 30.0) -> None:
        """Let running handlers finish (the queues are long-polled, so consumers notice
        within ``queue_wait_seconds``); cancel what is still running after ``grace_s`` -
        its message is released (redelivered after ``RELEASE_DELAY_S``, not the visibility
        timeout)."""
        self._stop.set()
        if not self.tasks:
            return
        try:
            _, pending = await asyncio.wait(self.tasks, timeout=grace_s)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            self.tasks.clear()
        finally:
            for queue in self._queues.values():
                await aclose_queue(queue)  # the shared LISTEN connection, where there is one


def _wrap_lifespan(app: FastAPI, workers: _Workers, posture: dict[str, str | bool]) -> None:
    api_lifespan = app.router.lifespan_context
    start = workers._settings.runs_workers

    @contextlib.asynccontextmanager
    async def lifespan(a: FastAPI) -> AsyncIterator[Any]:
        async with api_lifespan(a) as state:
            log_security_posture(posture)
            if start:
                workers.start()
                # SIGTERM: stop claiming new messages now, not after open connections drained
                shutdown_of(a).on_request(workers.request_stop)
            try:
                yield state
            finally:
                await workers.stop()

    app.router.lifespan_context = lifespan


def _install_frontend(app: FastAPI, settings: Settings) -> None:
    if not settings.serves_web:  # a worker process has no browser-facing surface
        return

    @app.get("/config.json", include_in_schema=False)
    async def config_json(request: Request) -> Response:
        runtime = {
            "mode": "demo" if app.state.demo else "live",
            "llm": app.state.readyz_info["llm"],
            "embeddings": app.state.readyz_info["embeddings"],
            "research_mode": settings.research_mode,
        }
        if settings.auth_mode == "local":
            return JSONResponse({"auth": {"mode": "local"}, **runtime})
        if settings.auth_session == "bff":
            return JSONResponse(
                {
                    "auth": {
                        "mode": "bff",
                        "loginUrl": "/auth/login",
                        "sessionUrl": "/auth/session",
                        "logoutUrl": "/auth/logout",
                    },
                    **runtime,
                }
            )
        if settings.auth_mode == "oidc" and not settings.supabase_url:
            if not (settings.oidc_issuer and settings.oidc_client_id):
                raise ProblemError(404, "Not Found", "no sign-in configuration")
            redirect = (
                settings.oidc_redirect_uri or f"{str(request.base_url).rstrip('/')}/auth/callback"
            )
            return JSONResponse(
                {
                    "auth": {
                        "mode": "oidc",
                        "issuer": settings.oidc_issuer,
                        "clientId": settings.oidc_client_id,
                        "redirectUri": redirect,
                        "scopes": settings.oidc_scopes,
                    },
                    **runtime,
                }
            )
        if not (settings.supabase_url and settings.supabase_anon_key):
            raise ProblemError(404, "Not Found", "no sign-in configuration")
        auth: dict[str, Any] = {
            "mode": "supabase",
            "url": settings.supabase_url,
            "anonKey": settings.supabase_anon_key,
        }
        if settings.social_provider_ids:
            auth["providers"] = settings.social_provider_ids
        return JSONResponse({"auth": auth, **runtime})

    if not settings.static_dir:
        return
    root = Path(settings.static_dir).resolve()
    index = root / "index.html"
    csp = spa_csp(settings.csp_connect_origins)
    nonce_mode = settings.auth_session == "bff"  # style nonce instead of 'unsafe-inline'

    def index_response(headers: dict[str, str]) -> Response:
        if not nonce_mode:
            return FileResponse(index, headers=headers | {"Cache-Control": "no-cache"})
        nonce = secrets.token_urlsafe(16)  # a fresh nonce per response
        html = index.read_text(encoding="utf-8").replace(
            "</head>", f'<meta name="csp-nonce" content="{nonce}" /></head>', 1
        )
        headers = {
            "Content-Security-Policy": spa_csp(settings.csp_connect_origins, style_nonce=nonce)
        }
        return Response(
            html, media_type="text/html", headers=headers | {"Cache-Control": "no-store"}
        )

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def spa(request: Request, path: str) -> Response:
        if path in {"v1", "metrics"} or path.startswith("v1/"):
            err = ProblemError(404, "Not Found", "no such endpoint")
            return problem_response(err.problem, request)
        headers = {"Content-Security-Policy": csp}
        if path:
            candidate = (root / path).resolve()
            if candidate == index:
                return index_response(headers)
            if candidate.is_relative_to(root) and candidate.is_file():
                cache = IMMUTABLE if candidate.parent.name == "assets" else "no-cache"
                return FileResponse(candidate, headers=headers | {"Cache-Control": cache})
            if "." in path.rsplit("/", 1)[-1]:  # a missing file, not a client-side route
                err = ProblemError(404, "Not Found", "no such file")
                return problem_response(err.problem, request)
        return index_response(headers)
