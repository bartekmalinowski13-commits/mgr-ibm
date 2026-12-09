"""HTTP-level cross-tenant isolation (T-18): every tenant-scoped route of the real FastAPI app
refuses another tenant's ids.

Tenant B owns one object of every kind (project, file, revision, run with a BOM, member,
invitation, API key, KB document, export job, SSO domain). A member of tenant A (an owner:
the strongest role, so a refusal is never a mere permission error) calls every route
enumerated from the app with B's ids and must always get 404 (or 403), never a 2xx, and the
body must not carry B's ids, names or content. Afterwards B's data must be unchanged.

The suite is a guard for future routes: a route that is neither covered by a case nor named in
``NOT_TENANT_SCOPED`` / ``SKIPPED`` makes ``test_every_route_is_accounted_for`` fail.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from fastapi.routing import APIRoute

from bomagent_agent_worker.handler import RunWorker
from bomagent_agents.fake_responder import heuristic_responder
from bomagent_agents.retrieval import InMemoryRetriever
from bomagent_api.app import Settings, create_app
from bomagent_common.messaging import InMemoryQueue, Queue, process_one
from bomagent_common.storage import InMemoryObjectStore
from bomagent_ingest.handler import IngestWorker
from bomagent_llm.chat import FakeChat
from bomagent_testing.data import FIXTURES, KICAD_FIXTURES
from bomagent_testing.kb import make_kb

pytestmark = [pytest.mark.integration, pytest.mark.isolation]

# --------------------------------------------------------------------------- route registry

#: Routes without a tenant-owned id: they answer the same for every tenant, or take no
#: tenant data at all (identity of the caller, health, token-based flows, local dev helpers).
NOT_TENANT_SCOPED: dict[tuple[str, str], str] = {
    ("GET", "/healthz"): "liveness probe, no tenant data",
    ("GET", "/readyz"): "readiness probe, no tenant data",
    ("GET", "/v1/me"): "the caller's own identity and memberships",
    ("GET", "/v1/models"): "static model catalogue of the deployment",
    ("POST", "/v1/organizations"): "creates a new organisation for the caller",
    ("POST", "/v1/invitations/accept"): "authorised by a secret token, not by a tenant id",
    ("POST", "/v1/dev/token"): "local mock identity provider (absent outside local/test)",
    ("POST", "/v1/sso/dev/dns"): "local DNS helper (404 outside local/test)",
    ("POST", "/v1/sso/discover"): "unauthenticated discovery by e-mail domain, answers only"
    " 'sso or not' with a fixed minimum latency",
}

#: Routes that act on the caller's own tenant only and accept no foreign id. They are checked
#: by ``test_collections_never_show_tenant_b`` (lists) or by a dedicated test below.
OWN_TENANT: dict[tuple[str, str], str] = {
    ("GET", "/v1/projects"): "list",
    ("GET", "/v1/runs"): "list (project_id filter covered by an extra case)",
    ("GET", "/v1/members"): "list",
    ("GET", "/v1/invitations"): "list",
    ("GET", "/v1/api-keys"): "list",
    ("GET", "/v1/audit-events"): "list",
    ("GET", "/v1/audit-events/verify"): "verifies the caller's own chain",
    ("GET", "/v1/kb/documents"): "list",
    ("GET", "/v1/usage"): "usage of the caller's tenant",
    ("GET", "/v1/sso"): "settings of the caller's tenant",
    ("POST", "/v1/projects"): "create in the caller's tenant (body takes no foreign id)",
    ("POST", "/v1/invitations"): "create in the caller's tenant (body takes no foreign id)",
    ("POST", "/v1/api-keys"): "create in the caller's tenant (body takes no foreign id)",
    ("POST", "/v1/samples"): "adds sample projects to the caller's tenant",
    ("POST", "/v1/kb/documents"): "create in the caller's tenant; dedup checked separately",
    ("PUT", "/v1/sso"): "replaces the caller's own tenant's connection (no id in the request)",
    ("DELETE", "/v1/sso"): "deletes the caller's own tenant's connection (no id in the request)",
    ("POST", "/v1/sso/domains"): "claims a domain for the caller's tenant; checked separately",
}

#: Routes that cannot be probed with B's ids, each with the reason.
SKIPPED: dict[tuple[str, str], str] = {}

PARAMS = {"project_id", "run_id", "file_id", "revision_id", "key_id", "invitation_id", "user_sub"}


@dataclass
class World:
    app: Any
    client: httpx.AsyncClient
    a: dict[str, str]
    b: dict[str, str]
    ids: dict[str, str] = field(default_factory=dict)
    names: list[str] = field(default_factory=list)
    a_project: str = ""

    def markers(self) -> list[str]:
        """Everything of B that must never appear in a response to A."""
        return [v for k, v in self.ids.items() if k not in {"version", "line", "body"}] + self.names


async def _login(c: httpx.AsyncClient, sub: str) -> dict[str, str]:
    resp = await c.post(
        "/v1/dev/token", json={"sub": sub, "email": f"{sub}@x.eu", "email_verified": True}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _org(c: httpx.AsyncClient, auth: dict[str, str], slug: str) -> dict[str, str]:
    resp = await c.post("/v1/organizations", headers=auth, json={"name": slug, "slug": slug})
    assert resp.status_code == 201, resp.text
    return auth | {"X-Org-Id": resp.json()["id"]}


async def _drain(queue: Queue, handler: Callable[..., Any]) -> None:
    for item in await queue.receive(max_messages=50):
        assert await process_one(queue, item, handler)


async def _build(app_engine: Any, platform_engine: Any) -> World:
    """Two tenants (A, B) through the API; B owns one object of every kind."""
    store = InMemoryObjectStore(enforce_tenant=False)
    queues: dict[str, Queue] = {
        "ingest": InMemoryQueue(),
        "runs": InMemoryQueue(),
        "kb": InMemoryQueue(),
    }
    kb = make_kb()
    app = create_app(
        Settings(environment="test", auth_mode="local", sse_interval_s=0.01, sse_timeout_s=5),
        engine=app_engine,
        platform_engine=platform_engine,
        store=store,
        queues=queues,
        kb=kb,
    )
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api")
    s = uuid.uuid4().hex[:8]
    a = await _org(c, await _login(c, f"iso-http-a-{s}"), f"iso-http-a-{s}")
    b = await _org(c, await _login(c, f"iso-http-b-{s}"), f"iso-http-b-{s}")
    w = World(app=app, client=c, a=a, b=b)
    w.ids["org_id"] = b["X-Org-Id"]
    w.ids["user_sub"] = f"iso-http-b-{s}"
    w.names += [
        f"BSECRET Project {s}",
        f"iso-http-b-{s}",
        f"bsecret-key-{s}",
        f"bsecret-{s}.example",
    ]

    # A has a project of its own (a valid parent for the cross-tenant revision id case)
    own = await c.post("/v1/projects", headers=a, json={"name": f"A project {s}"})
    assert own.status_code == 201, own.text
    w.a_project = own.json()["id"]

    # B: project with parsed KiCad files, a revision, a completed run with a corrected BOM
    proj = await c.post(
        "/v1/projects", headers=b, json={"name": w.names[0], "description": "bsecret-desc"}
    )
    assert proj.status_code == 201, proj.text
    w.ids["project_id"] = proj.json()["id"]
    for path in sorted((KICAD_FIXTURES / "ecg-frontend").glob("*.kicad_*")):
        up = await c.post(
            f"/v1/projects/{w.ids['project_id']}/files",
            headers=b,
            files={"file": (path.name, path.read_bytes())},
        )
        assert up.status_code == 201, up.text
    await _drain(queues["ingest"], IngestWorker(app_engine, store).handle)
    files = (await c.get(f"/v1/projects/{w.ids['project_id']}/files", headers=b)).json()
    w.ids["file_id"] = files[0]["id"]
    w.ids["revision_id"] = files[0]["revision_id"]
    w.names.append(files[0]["name"])
    run = await c.post(
        "/v1/runs", headers=b, json={"project_id": w.ids["project_id"], "variant": "B"}
    )
    assert run.status_code == 202, run.text
    w.ids["run_id"] = run.json()["id"]
    retriever = await InMemoryRetriever.from_directory(FIXTURES / "datasheets")
    worker = RunWorker(
        engine=app_engine,
        store=store,
        chat=FakeChat(heuristic_responder),
        kb=kb,
        retriever_factory=lambda t, snap: retriever,
    )
    await _drain(queues["runs"], worker.handle)
    done = (await c.get(f"/v1/runs/{w.ids['run_id']}", headers=b)).json()
    assert done["status"] == "completed", done
    bom = (await c.get(f"/v1/runs/{w.ids['run_id']}/bom", headers=b)).json()
    line = next(i for i in bom["bom"]["items"] if "R5" in i["refdes"])
    w.ids["line"] = str(line["line"])
    patched = await c.patch(
        f"/v1/runs/{w.ids['run_id']}/bom/items/{line['line']}",
        headers=b,
        json={"mpn": "BSECRET-MPN-4242", "manufacturer": "BSecretCorp", "reason": "bsecret"},
    )
    assert patched.status_code == 200, patched.text
    w.ids["version"] = "1"
    w.names += ["BSECRET-MPN-4242", "BSecretCorp"]

    # B: invitation, API key, KB document, export job, SSO domain
    inv = await c.post(
        "/v1/invitations", headers=b, json={"email": f"bsecret-{s}@b.eu", "roles": ["viewer"]}
    )
    assert inv.status_code == 201, inv.text
    w.ids["invitation_id"] = inv.json()["id"]
    w.names.append(f"bsecret-{s}@b.eu")
    key = await c.post(
        "/v1/api-keys",
        headers=b,
        json={"name": f"bsecret-key-{s}", "roles": ["viewer"], "expires_in_days": 30},
    )
    assert key.status_code == 201, key.text
    w.ids["key_id"] = key.json()["id"]
    doc = await c.post(
        "/v1/kb/documents",
        headers=b,
        files={"file": (f"bsecret-{s}.txt", f"BSECRET datasheet body {s}".encode())},
    )
    assert doc.status_code == 201, doc.text
    w.ids["document_id"] = doc.json()["id"]
    w.names += [f"bsecret-{s}.txt"]
    exp = await c.post(f"/v1/organizations/{b['X-Org-Id']}/export", headers=b)
    assert exp.status_code == 202, exp.text
    w.ids["job_id"] = exp.json()["id"]
    dom = await c.post("/v1/sso/domains", headers=b, json={"domain": f"bsecret-{s}.example"})
    assert dom.status_code == 201, dom.text
    w.ids["domain"] = f"bsecret-{s}.example"
    w.ids["body"] = s
    sso = await c.put(
        "/v1/sso",
        headers=b,
        json={"protocol": "saml", "metadata_url": f"https://idp-{s}.example/metadata"},
    )
    assert sso.status_code == 200, sso.text
    w.ids["sso_provider"] = sso.json()["connection"]["provider_name"]
    return w


@pytest.fixture(scope="module")
async def world(app_engine: Any, platform_engine: Any) -> World:
    return await _build(app_engine, platform_engine)


@pytest.fixture(scope="module")
async def control(app_engine: Any, platform_engine: Any) -> World:
    """A separate tenant with the same kinds of objects, destroyed by the write controls."""
    return await _build(app_engine, platform_engine)


# --------------------------------------------------------------------------- case table


@dataclass(frozen=True)
class Case:
    method: str
    template: str  # the route's path with {params}
    body: Callable[[World], dict[str, Any]] | None = None  # httpx kwargs (json=/files=/params=)
    label: str = ""
    allowed: frozenset[int] = frozenset({404})

    @property
    def id(self) -> str:
        return f"{self.method} {self.template}{(' ' + self.label) if self.label else ''}"


def _json(payload: dict[str, Any]) -> Callable[[World], dict[str, Any]]:
    return lambda w: {"json": payload}


def _params_body(query: dict[str, Any]) -> Callable[[World], dict[str, Any]]:
    return lambda w: {"params": query}


def _file(field_name: str, name: str, content: bytes) -> Callable[[World], dict[str, Any]]:
    return lambda w: {"files": {field_name: (name, content)}}


#: Bodies of the write routes: valid, so the request reaches the tenant check (a 422 would hide
#: it). Keyed by (method, route path).
BODIES: dict[tuple[str, str], Callable[[World], dict[str, Any]]] = {
    ("PATCH", "/v1/members/{user_sub}"): _json({"roles": ["viewer"]}),
    ("PATCH", "/v1/projects/{project_id}"): _json({"name": "hijacked", "description": "hijacked"}),
    ("POST", "/v1/projects/{project_id}/files"): _file("file", "evil.kicad_pcb", b"(kicad_pcb)"),
    ("POST", "/v1/projects/{project_id}/revisions"): _json({"label": "hijack", "note": "x"}),
    ("PATCH", "/v1/projects/{project_id}/revisions/{revision_id}"): _json(
        {"label": "hijacked", "note": "hijacked"}
    ),
    ("POST", "/v1/projects/{project_id}/revisions/{revision_id}/files"): _file(
        "file", "evil.kicad_pcb", b"(kicad_pcb)"
    ),
    ("POST", "/v1/runs"): lambda w: {
        "json": {"project_id": w.ids["project_id"], "variant": "B"},
    },
    ("POST", "/v1/runs/{run_id}/evaluation"): _file("reference", "ref.csv", b"refdes,mpn\nR1,X\n"),
    ("PATCH", "/v1/runs/{run_id}/bom/items/{line}"): _json(
        {"mpn": "HIJACK-1", "manufacturer": "Hijack", "reason": "hijack"}
    ),
}

QUERIES: dict[tuple[str, str], dict[str, Any]] = {
    ("GET", "/v1/runs/{run_id}/bom/diff"): {"from_version": 1, "to_version": 2},
}

#: Extra probes beyond one case per route: B's id in a body or query of a route whose path is
#: the caller's own.
EXTRA_CASES = [
    Case(
        "POST",
        "/v1/runs",
        lambda w: {
            "json": {
                "project_id": w.a_project,
                "revision_id": w.ids["revision_id"],
                "variant": "B",
            }
        },
        label="A project + B revision_id",
    ),
    Case(
        "GET",
        "/v1/runs",
        lambda w: {"params": {"project_id": w.ids["project_id"]}},
        label="project_id filter of B",
        allowed=frozenset({200}),  # an empty page: asserted below
    ),
    Case(
        "GET",
        "/v1/organizations/{org_id}/export/{job_id}",
        None,
        label="own org_id, B's job_id",
    ),
    Case(
        "GET",
        "/v1/organizations/{org_id}/export/{job_id}/download",
        None,
        label="own org_id, B's job_id",
    ),
]
OWN_ORG_CASES = {c.id for c in EXTRA_CASES if "own org_id" in c.label}


def _api_routes(app: Any) -> Iterator[tuple[str, str, APIRoute]]:
    """Every APIRoute of the app, flattened out of the included routers, method by method."""

    def walk(routes: Any, prefix: str = "") -> Iterator[tuple[APIRoute, str]]:
        for r in routes:
            inner = getattr(r, "original_router", None)
            if inner is not None:
                yield from walk(inner.routes, prefix + (r.include_context.prefix or ""))
            elif isinstance(r, APIRoute):
                yield r, prefix

    for route, prefix in walk(app.routes):
        for method in sorted((route.methods or set()) - {"HEAD", "OPTIONS"}):
            yield method, prefix + route.path, route


def _fill(template: str, ids: dict[str, str]) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: ids[m.group(1)], template)


def _params(template: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", template))


def _cases(app: Any) -> tuple[list[Case], list[str]]:
    """One case per tenant-scoped route; the second value lists unaccounted routes."""
    cases: list[Case] = []
    problems: list[str] = []
    known = {"org_id", "job_id", "document_id", "version", "line", "domain"} | PARAMS
    for method, path, route in _api_routes(app):
        key = (method, path)
        if key in NOT_TENANT_SCOPED or key in OWN_TENANT or key in SKIPPED:
            continue
        missing = _params(path) - known
        if missing:
            problems.append(f"{method} {path}: no id of tenant B for {sorted(missing)}")
            continue
        if route.body_field is not None and key not in BODIES:
            problems.append(f"{method} {path}: no valid request body in BODIES")
            continue
        body = BODIES.get(key)
        query = QUERIES.get(key)
        if query is not None:
            body = _params_body(query)
        cases.append(Case(method, path, body))
    return cases + EXTRA_CASES, problems


_APP_FOR_COLLECTION = create_app(Settings(environment="test", auth_mode="local"))
_CASES, _PROBLEMS = _cases(_APP_FOR_COLLECTION)


def _request_kwargs(case: Case, w: World) -> dict[str, Any]:
    return case.body(w) if case.body else {}


def _scrub(text: str, *sent: str) -> str:
    """Remove the ids the caller itself put into the request (a 404 may echo them)."""
    for s in sent:
        text = text.replace(s, "")
    return text


def _assert_no_b_data(w: World, resp: httpx.Response, sent: str) -> None:
    body = _scrub(
        resp.text, *re.findall(r"[0-9a-fA-F-]{36}", sent), w.ids["domain"], w.ids["user_sub"]
    )
    for marker in w.markers():
        if marker in {w.ids["domain"], w.ids["user_sub"]} or marker in sent:
            continue
        assert marker not in body, f"B's {marker!r} leaked in the body: {resp.text[:300]}"


# --------------------------------------------------------------------------- B's snapshot


async def _snapshot(w: World) -> dict[str, Any]:
    """B's data as B sees it (only reads that write nothing, not even an audit event)."""
    i, b, c = w.ids, w.b, w.client
    paths = [
        "/v1/projects",
        f"/v1/projects/{i['project_id']}",
        f"/v1/projects/{i['project_id']}/files",
        f"/v1/projects/{i['project_id']}/revisions",
        f"/v1/projects/{i['project_id']}/revisions/{i['revision_id']}",
        f"/v1/projects/{i['project_id']}/revisions/{i['revision_id']}/files",
        "/v1/runs",
        f"/v1/runs/{i['run_id']}",
        f"/v1/runs/{i['run_id']}/bom",
        f"/v1/runs/{i['run_id']}/bom/versions",
        f"/v1/runs/{i['run_id']}/trace",
        "/v1/members",
        "/v1/invitations",
        "/v1/api-keys",
        "/v1/kb/documents",
        "/v1/sso",
        f"/v1/organizations/{b['X-Org-Id']}/export/{i['job_id']}",
        "/v1/audit-events?limit=100",
    ]
    out: dict[str, Any] = {}
    for p in paths:
        r = await c.get(p, headers=b)
        assert r.status_code == 200, (p, r.status_code, r.text)
        out[p] = r.json()
    return out


@pytest.fixture(scope="module")
async def before(world: World) -> dict[str, Any]:
    return await _snapshot(world)


# --------------------------------------------------------------------------- tests


def test_every_route_is_accounted_for() -> None:
    """A new route must be probed (path ids named like the existing ones, a valid body in
    BODIES) or be named in NOT_TENANT_SCOPED / OWN_TENANT / SKIPPED with a reason."""
    assert not _PROBLEMS, "routes the isolation suite cannot probe:\n" + "\n".join(_PROBLEMS)
    routes = {(m, p) for m, p, _ in _api_routes(_APP_FOR_COLLECTION)}
    stale = (set(NOT_TENANT_SCOPED) | set(OWN_TENANT) | set(SKIPPED)) - routes
    assert not stale, f"allowlist entries for routes that no longer exist: {sorted(stale)}"
    covered = {(c.method, c.template) for c in _CASES}
    assert covered | set(NOT_TENANT_SCOPED) | set(OWN_TENANT) | set(SKIPPED) >= routes
    assert len(covered & routes) >= 30  # guards the enumeration itself (flattened routers)
    for reason in [*NOT_TENANT_SCOPED.values(), *OWN_TENANT.values(), *SKIPPED.values()]:
        assert reason


@pytest.mark.parametrize("case", _CASES, ids=[c.id for c in _CASES])
async def test_route_refuses_other_tenants_ids(
    world: World, before: dict[str, Any], case: Case
) -> None:
    w = world
    ids = dict(w.ids)
    if case.id in OWN_ORG_CASES:
        ids["org_id"] = w.a["X-Org-Id"]
    path = _fill(case.template, ids)
    resp = await w.client.request(case.method, path, headers=w.a, **_request_kwargs(case, w))
    assert resp.status_code in case.allowed, (
        f"{case.method} {path} answered {resp.status_code}: {resp.text[:400]}"
    )
    if case.label == "project_id filter of B":
        assert resp.json()["items"] == []
    _assert_no_b_data(w, resp, path + json.dumps(_request_kwargs(case, w), default=str))


@pytest.mark.parametrize("case", _CASES, ids=[c.id for c in _CASES])
async def test_route_refuses_a_non_member_of_b(
    world: World, before: dict[str, Any], case: Case
) -> None:
    """Naming B as the active organisation with A's token (not a member of B) is refused."""
    w = world
    if case.id in OWN_ORG_CASES or case.allowed != frozenset({404}):
        pytest.skip("extra case (own-organisation or filter probe), covered above")
    path = _fill(case.template, w.ids)
    headers = w.a | {"X-Org-Id": w.b["X-Org-Id"]}
    resp = await w.client.request(case.method, path, headers=headers, **_request_kwargs(case, w))
    assert resp.status_code in {401, 403, 404}, (
        f"{case.method} {path} as a non-member answered {resp.status_code}: {resp.text[:400]}"
    )
    _assert_no_b_data(w, resp, path + json.dumps(_request_kwargs(case, w), default=str))


async def test_collections_never_show_tenant_b(world: World, before: dict[str, Any]) -> None:
    w = world
    for (method, path), why in OWN_TENANT.items():
        if method != "GET" or "{" in path:
            continue
        resp = await w.client.get(path, headers=w.a)
        assert resp.status_code == 200, (path, resp.status_code, resp.text[:300])
        _assert_no_b_data(w, resp, "")
        assert why


async def test_kb_upload_of_b_content_does_not_reveal_it(
    world: World, before: dict[str, Any]
) -> None:
    """Dedup is per tenant: A uploading B's exact bytes gets its own new document (201),
    not B's existing one (200)."""
    w = world
    s = w.ids["body"]
    resp = await w.client.post(
        "/v1/kb/documents",
        headers=w.a,
        files={"file": (f"bsecret-{s}.txt", f"BSECRET datasheet body {s}".encode())},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["id"] != w.ids["document_id"]


async def test_a_cannot_touch_b_sso_domain(world: World, before: dict[str, Any]) -> None:
    w = world
    for method, path in (
        ("POST", f"/v1/sso/domains/{w.ids['domain']}/verify"),
        ("DELETE", f"/v1/sso/domains/{w.ids['domain']}"),
    ):
        resp = await w.client.request(method, path, headers=w.a)
        assert resp.status_code == 404, (method, path, resp.status_code, resp.text[:300])
    settings = await w.client.get("/v1/sso", headers=w.a)
    assert w.ids["domain"] not in settings.text


async def test_zz_tenant_b_is_unchanged(world: World, before: dict[str, Any]) -> None:
    """After every probe above (writes included) B's data is exactly as it was."""
    after = await _snapshot(world)
    assert after == before
    # and every B object still exists for B
    w = world
    assert (
        await w.client.get(f"/v1/projects/{w.ids['project_id']}", headers=w.b)
    ).status_code == 200
    assert (await w.client.get(f"/v1/runs/{w.ids['run_id']}/bom", headers=w.b)).json()[
        "version"
    ] == 2


# --------------------------------------------------------------------------- positive controls
# A 404 for A only proves a tenant refusal if the very same request is accepted for the owner.

#: GET probes that are not a plain 200 for the owner. The export job is unfinished (no worker
#: runs in this suite): the documented 409 means "exists, not ready".
OWNER_GET_STATUS: dict[str, set[int]] = {
    "/v1/organizations/{org_id}/export/{job_id}/download": {409},
}


def _get_cases() -> list[Case]:
    return [c for c in _CASES if c.method == "GET" and c.allowed == frozenset({404})]


@pytest.mark.parametrize("case", _get_cases(), ids=[c.id for c in _get_cases()])
async def test_control_owner_reads_the_same_request(world: World, case: Case) -> None:
    w = world
    path = _fill(case.template, w.ids)
    resp = await w.client.request(case.method, path, headers=w.b, **_request_kwargs(case, w))
    ok = OWNER_GET_STATUS.get(case.template, {200})
    assert resp.status_code in ok, (
        f"owner {case.method} {path}: {resp.status_code} {resp.text[:300]}"
    )


async def test_control_owner_writes_the_same_requests(control: World) -> None:
    """Every write case of the probe table, replayed with the owner's headers on a throwaway
    tenant (same request shapes as the probes; B itself stays untouched)."""
    w = control
    c, h, i = w.client, w.b, w.ids
    exercised: set[tuple[str, str]] = set()
    s = i["body"]

    async def do(method: str, template: str, ok: set[int], **kw: Any) -> httpx.Response:
        ids = dict(i)
        ids.update(kw.pop("ids", {}))
        resp = await c.request(method, _fill(template, ids), headers=h, **kw)
        assert resp.status_code in ok, f"{method} {template}: {resp.status_code} {resp.text[:300]}"
        exercised.add((method, template))
        return resp

    def shape(method: str, template: str) -> dict[str, Any]:
        """The request kwargs of the probe case (so the control uses the same body)."""
        case = next(c for c in _CASES if (c.method, c.template) == (method, template))
        return _request_kwargs(case, w)

    # runs: correct a BOM line, evaluate, start another, rerun, cancel
    await do(
        "PATCH",
        "/v1/runs/{run_id}/bom/items/{line}",
        {200},
        **shape("PATCH", "/v1/runs/{run_id}/bom/items/{line}"),
    )
    await do(
        "POST",
        "/v1/runs/{run_id}/evaluation",
        {200},
        **shape("POST", "/v1/runs/{run_id}/evaluation"),
    )
    await do("POST", "/v1/runs", {202}, **shape("POST", "/v1/runs"))
    rerun = await do("POST", "/v1/runs/{run_id}/rerun", {202})
    await do("POST", "/v1/runs/{run_id}/cancel", {200}, ids={"run_id": rerun.json()["id"]})

    # projects: a throwaway project for the file, revision and project writes
    made = await c.post("/v1/projects", headers=h, json={"name": f"throwaway {s}"})
    assert made.status_code == 201, made.text
    pid = made.json()["id"]
    await do(
        "PATCH",
        "/v1/projects/{project_id}",
        {200},
        ids={"project_id": pid},
        **shape("PATCH", "/v1/projects/{project_id}"),
    )
    up = await do(
        "POST",
        "/v1/projects/{project_id}/files",
        {201},
        ids={"project_id": pid},
        **shape("POST", "/v1/projects/{project_id}/files"),
    )
    await do(
        "DELETE",
        "/v1/projects/{project_id}/files/{file_id}",
        {204},
        ids={"project_id": pid, "file_id": up.json()["id"]},
    )
    # the upload opened a draft revision: revise it, add and remove a file in it
    rid = (await c.get(f"/v1/projects/{pid}/revisions", headers=h)).json()["items"][0]["id"]
    await do(
        "PATCH",
        "/v1/projects/{project_id}/revisions/{revision_id}",
        {200},
        ids={"project_id": pid, "revision_id": rid},
        **shape("PATCH", "/v1/projects/{project_id}/revisions/{revision_id}"),
    )
    rfile = await do(
        "POST",
        "/v1/projects/{project_id}/revisions/{revision_id}/files",
        {201},
        ids={"project_id": pid, "revision_id": rid},
        **shape("POST", "/v1/projects/{project_id}/revisions/{revision_id}/files"),
    )
    await do(
        "DELETE",
        "/v1/projects/{project_id}/revisions/{revision_id}/files/{file_id}",
        {204},
        ids={"project_id": pid, "revision_id": rid, "file_id": rfile.json()["id"]},
    )
    # a project whose draft was frozen by a run takes a new revision
    await do(
        "POST",
        "/v1/projects/{project_id}/revisions",
        {201},
        **shape("POST", "/v1/projects/{project_id}/revisions"),
    )
    await do("DELETE", "/v1/projects/{project_id}", {204}, ids={"project_id": pid})

    # api keys and invitations
    await do("POST", "/v1/api-keys/{key_id}/rotate", {201})
    key = await c.post(
        "/v1/api-keys",
        headers=h,
        json={"name": f"k-{s}", "roles": ["viewer"], "expires_in_days": 30},
    )
    await do("DELETE", "/v1/api-keys/{key_id}", {204}, ids={"key_id": key.json()["id"]})
    await do("DELETE", "/v1/invitations/{invitation_id}", {204})

    # members: a second member joins by invitation, then is changed and removed
    sub = f"iso-http-m-{s}"
    inv = await c.post(
        "/v1/invitations", headers=h, json={"email": f"{sub}@x.eu", "roles": ["viewer"]}
    )
    assert inv.status_code == 201, inv.text
    joiner = await _login(c, sub)
    joined = await c.post(
        "/v1/invitations/accept", headers=joiner, json={"token": inv.json()["token"]}
    )
    assert joined.status_code == 200, joined.text
    await do(
        "PATCH",
        "/v1/members/{user_sub}",
        {200},
        ids={"user_sub": sub},
        **shape("PATCH", "/v1/members/{user_sub}"),
    )
    await do("DELETE", "/v1/members/{user_sub}", {204}, ids={"user_sub": sub})

    # SSO domain: verification without a DNS record answers (not 404), removal is 204
    verify = await c.post(f"/v1/sso/domains/{i['domain']}/verify", headers=h)
    assert verify.status_code != 404, verify.text
    exercised.add(("POST", "/v1/sso/domains/{domain}/verify"))
    await do("DELETE", "/v1/sso/domains/{domain}", {204})

    # organisation export of the owner's own organisation (the job exists from the build)
    await do("POST", "/v1/organizations/{org_id}/export", {202, 429, 409})

    writes = {(c.method, c.template) for c in _CASES if c.method != "GET"}
    assert writes <= exercised, (
        f"write routes without an owner control: {sorted(writes - exercised)}"
    )


async def test_sso_writes_of_a_never_touch_the_connection_of_b(
    world: World, before: dict[str, Any]
) -> None:
    """PUT/DELETE /v1/sso act on the caller's own tenant: A's calls leave B's provider alone."""
    w = world
    s = w.ids["body"]
    sso_before = (await w.client.get("/v1/sso", headers=w.b)).json()
    assert sso_before["connection"]["provider_name"] == w.ids["sso_provider"]
    put = await w.client.put(
        "/v1/sso",
        headers=w.a,
        json={"protocol": "saml", "metadata_url": f"https://idp-a-{s}.example/metadata"},
    )
    assert put.status_code == 200, put.text
    assert put.json()["connection"]["provider_name"] != w.ids["sso_provider"]
    _assert_no_b_data(w, put, "")
    assert (await w.client.delete("/v1/sso", headers=w.a)).status_code == 204
    assert (await w.client.get("/v1/sso", headers=w.b)).json() == sso_before
