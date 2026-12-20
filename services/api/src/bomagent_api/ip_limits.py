"""Per-IP abuse protection for routes that run before the organisation context (audit SEC-03).

``_rate_limit`` (plans.py) meters authenticated requests per user and organisation; it needs a
tenant. Everything before that point - SSO discovery, creating an organisation, accepting an
invitation, ``/v1/me`` and any request without credentials - is bounded here by token buckets
keyed on the client address.

The address comes from one configured edge header (``Fly-Client-IP`` on Fly,
``CloudFront-Viewer-Address`` behind CloudFront) and otherwise from the socket peer.
``X-Forwarded-For`` is never used by default: its leftmost entries are client-controlled.
When ``BOMAGENT_TRUSTED_PROXIES`` (CIDRs) is set the header is honoured only if the socket peer
is inside one of them; ``X-Forwarded-For`` is then read right to left and the client is the
right-most entry that is not a trusted proxy. A peer outside the list gets its own address.

State is in memory, so each replica enforces its own budget (effective limit = rule x replicas).
That is deliberate for the pilot: a shared store would need a table outside the tenant RLS
model. When the API scales out (ARCH-03) the same ``IpLimiter`` interface gets a Redis backend.
"""

from __future__ import annotations

import ipaddress
import math
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from fastapi import FastAPI, Request, Response

from bomagent_api.auth import SESSION_COOKIE
from bomagent_common.logging import get_logger
from bomagent_common.problems import ProblemError, problem_response
from bomagent_common.request_origin import AuditIpMode, parse_ip, source_ip_scope

log = get_logger(__name__)

Clock = Callable[[], float]


@dataclass(frozen=True)
class Rule:
    name: str
    per_minute: int  # sustained rate
    burst: int  # bucket capacity
    method: str | None = None  # None = any method
    path: str | None = None  # exact path
    path_prefix: str | None = None
    anonymous_only: bool = False  # only requests without an Authorization header
    #: only requests that carry credentials, counted when the response has this status
    #: (a token that fails verification costs the caller a token; valid traffic is free)
    failure_status: int | None = None

    def matches(self, method: str, path: str, has_credentials: bool) -> bool:
        if self.failure_status is not None and not has_credentials:
            return False
        if self.method and self.method != method:
            return False
        if self.path is not None and self.path != path:
            return False
        if self.path_prefix is not None and not path.startswith(self.path_prefix):
            return False
        return not (self.anonymous_only and has_credentials)


#: checked in order; every matching rule must allow the request
DEFAULT_RULES: tuple[Rule, ...] = (
    Rule("sso-discover", per_minute=60, burst=30, method="POST", path="/v1/sso/discover"),
    Rule("invitation-accept", per_minute=10, burst=5, method="POST", path="/v1/invitations/accept"),
    Rule("organization-create", per_minute=10, burst=5, method="POST", path="/v1/organizations"),
    Rule("me", per_minute=300, burst=100, method="GET", path="/v1/me"),
    Rule("anonymous", per_minute=120, burst=60, path_prefix="/v1/", anonymous_only=True),
    # an Authorization header must not buy unlimited token-verification attempts
    Rule("auth-failure", per_minute=60, burst=30, path_prefix="/v1/", failure_status=401),
)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after_s: int = 0


class TokenBucket:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._tokens: float | None = None
        self.updated = clock()

    def peek(self, *, capacity: int, per_minute: int) -> bool:
        """Would a token be available now? (consumes nothing)"""
        if self._tokens is None:
            return True
        rate = per_minute / 60.0
        return min(float(capacity), self._tokens + (self._clock() - self.updated) * rate) >= 1.0

    def take(self, *, capacity: int, per_minute: int) -> Decision:
        now = self._clock()
        rate = per_minute / 60.0
        tokens = float(capacity) if self._tokens is None else self._tokens
        tokens = min(float(capacity), tokens + (now - self.updated) * rate)
        self.updated = now
        if tokens >= 1.0:
            self._tokens = tokens - 1.0
            return Decision(True)
        self._tokens = tokens
        return Decision(False, max(1, math.ceil((1.0 - tokens) / rate)))


class IpLimiter:
    """Buckets per (address, rule); memory is bounded (oldest idle entries go first)."""

    def __init__(self, *, clock: Clock = time.monotonic, max_keys: int = 50_000) -> None:
        self._clock = clock
        self._max = max_keys
        self._buckets: OrderedDict[tuple[str, str], TokenBucket] = OrderedDict()

    def __len__(self) -> int:
        return len(self._buckets)

    def _bucket(self, ip: str, rule: Rule) -> TokenBucket:
        key = (ip, rule.name)
        bucket = self._buckets.get(key)
        if bucket is None:
            while len(self._buckets) >= self._max:
                self._buckets.popitem(last=False)  # least recently used
            bucket = self._buckets[key] = TokenBucket(self._clock)
        else:
            self._buckets.move_to_end(key)
        return bucket

    def check(self, ip: str, rule: Rule) -> Decision:
        return self._bucket(ip, rule).take(capacity=rule.burst, per_minute=rule.per_minute)

    def blocked(self, ip: str, rule: Rule) -> bool:
        return not self._bucket(ip, rule).peek(capacity=rule.burst, per_minute=rule.per_minute)


def _bucket_key(text: str) -> str | None:
    """A valid address; IPv6 is keyed on its /64 (one subscriber holds the whole prefix)."""
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    if isinstance(addr, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{addr}/64", strict=False).network_address)
    return str(addr)


Networks = Sequence[ipaddress.IPv4Network | ipaddress.IPv6Network]


def _unmap(address: str | None) -> str | None:
    """``::ffff:a.b.c.d`` is the IPv4 address a.b.c.d (dual-stack sockets report it so)."""
    if address is None:
        return None
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return address


def _single_address(value: str) -> str | None:
    """One address from a header entry; a port (``1.2.3.4:80``, ``[::1]:80``) is dropped."""
    value = value.strip()
    if value.startswith("["):  # [2001:db8::1]:48220
        value = value[1:].split("]", 1)[0]
    elif value.count(":") == 1:  # 198.51.100.7:48220
        value = value.split(":", 1)[0]
    return parse_ip(value)


def _is_trusted(address: str, networks: Networks) -> bool:
    ip = ipaddress.ip_address(address)
    return any(ip.version == net.version and ip in net for net in networks)


def _forwarded_client(request: Request, header: str, networks: Networks) -> str | None:
    """Right-most entry of an ``X-Forwarded-For`` chain that is not a trusted proxy.

    The walk goes right to left. An empty list element is skipped; any other entry that is not an
    address ends the walk (``None``): everything left of it was written by someone we cannot
    vouch for, so the caller falls back to the address of the hop that appended it."""
    chain = ",".join(request.headers.getlist(header))
    for entry in reversed(chain.split(",")):
        if not entry.strip():
            continue
        address = _unmap(_single_address(entry))
        if address is None:
            return None
        if not _is_trusted(address, networks):
            return address
    return None


def raw_client_ip(
    request: Request, header: str | None, trusted_proxies: Networks = ()
) -> str | None:
    """The caller's full address: the configured edge header, else the socket peer.

    A header value that is not a single IP address is ignored, so a garbage or oversized value
    can neither mint fresh bucket keys nor grow memory. ``None`` when nothing valid is known.

    With ``trusted_proxies`` the header is only read when the socket peer is a trusted proxy
    (a spoofed header from anyone else is ignored); ``X-Forwarded-For`` is resolved right to
    left, and a single-address header that appears more than once is ambiguous (peer used).
    The peer is ``request.client`` as the server reports it: the server must not rewrite it
    (``bomagent_common.shutdown.server_config`` turns uvicorn's proxy headers off then).
    Without ``trusted_proxies`` the behaviour is the plain one above."""
    peer = parse_ip(request.client.host) if request.client else None
    if not header:
        return peer
    if trusted_proxies:
        peer = _unmap(peer)
        if peer is None or not _is_trusted(peer, trusted_proxies):
            return peer
        if header.lower() == "x-forwarded-for":
            return _forwarded_client(request, header, trusted_proxies) or peer
        if len(request.headers.getlist(header)) > 1:
            return peer
        return _unmap(_single_address(request.headers.get(header, ""))) or peer
    address = _single_address(request.headers.get(header, ""))
    return address or peer


def client_ip(request: Request, header: str | None, trusted_proxies: Networks = ()) -> str:
    """Bucket key of the caller: its address, IPv6 reduced to the /64 (one subscriber owns the
    whole prefix), or the socket peer text when that is not an IP (never unbounded)."""
    address = raw_client_ip(request, header, trusted_proxies)
    if address is None:
        peer = request.client.host if request.client else ""
        return peer[:64] if peer else "unknown"
    return _bucket_key(address) or address


def install_origin(
    app: FastAPI,
    *,
    header: str | None,
    audit_ip_mode: AuditIpMode = "full",
    trusted_proxies: Networks = (),
) -> None:
    """Make the caller's address visible to audit emission for the duration of a request."""

    @app.middleware("http")
    async def origin_guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        with source_ip_scope(raw_client_ip(request, header, trusted_proxies), audit_ip_mode):
            return await call_next(request)


def _too_many(request: Request, retry_after_s: int) -> Response:
    err = ProblemError(
        429,
        "Too Many Requests",
        "too many requests from this address, retry later",
        slug="rate-limited",
    )
    response = problem_response(err.problem, request)
    response.headers["Retry-After"] = str(retry_after_s)
    return response


def install_ip_limits(
    app: FastAPI,
    *,
    enabled: bool,
    header: str | None,
    rules: Sequence[Rule] = DEFAULT_RULES,
    clock: Clock = time.monotonic,
    trusted_proxies: Networks = (),
) -> IpLimiter | None:
    if not enabled:
        return None
    if not header:
        log.warning("ip_limits_without_client_ip_header", note="all callers share the peer address")
    limiter = IpLimiter(clock=clock)

    @app.middleware("http")
    async def ip_limit_guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if path.startswith("/v1/"):
            has_credentials = (
                "authorization" in request.headers or SESSION_COOKIE in request.cookies
            )
            ip = client_ip(request, header, trusted_proxies)
            failure_rules = []
            for rule in rules:
                if not rule.matches(request.method, path, has_credentials):
                    continue
                if rule.failure_status is not None:
                    failure_rules.append(rule)
                    if limiter.blocked(ip, rule):
                        return _too_many(request, 1)
                    continue
                decision = limiter.check(ip, rule)
                if not decision.allowed:
                    return _too_many(request, decision.retry_after_s)
            response = await call_next(request)
            for rule in failure_rules:
                if response.status_code == rule.failure_status:
                    limiter.check(ip, rule)
            return response
        return await call_next(request)

    return limiter
