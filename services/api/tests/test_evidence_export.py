"""Evidence export of a run for design-history files (T-26): provenance exactly as stored,
the input manifest (no bytes) and an audit event. Real PostgreSQL, in-memory store and queues."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from bomagent_bom.model import BomItem, BomVersion, KbCitation, Provenance, ProvenanceKind
from bomagent_common.db import tenant_transaction

pytestmark = pytest.mark.integration

# tests/ is not a package (importlib mode): load the shared lifecycle harness by path
_spec = importlib.util.spec_from_file_location(
    "_lifecycle_harness", Path(__file__).with_name("test_lifecycle.py")
)
assert _spec is not None
assert _spec.loader is not None
_harness = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_harness)
Env = _harness.Env
uniq = _harness.uniq


@pytest.fixture
async def env(app_engine, platform_engine):
    return Env(app_engine, platform_engine)


def _bom() -> BomVersion:
    return BomVersion(
        design_name="t",
        rule_pack="iec60601",
        rule_pack_version="1.2.0",
        kb_snapshot_id="kbs_test",
        items=[
            BomItem(
                line=1,
                refdes=["R1"],
                quantity=1,
                mpn="NEW",
                provenance={
                    "item": Provenance.from_parser("kicad"),
                    "mpn": Provenance(
                        kind=ProvenanceKind.AGENT,
                        agent="enrich",
                        model_id="mistral-large",
                        prompt_id="enrich",
                        prompt_version="3",
                        citations=[KbCitation(document_id="d1", chunk_id="c1", page=2)],
                        rationale="datasheet match",
                    ),
                },
            ),
            BomItem(
                line=2,
                refdes=["C1"],
                quantity=1,
                value="100n",
                provenance={
                    "value": Provenance.from_rule("R-CAP-1", "iec60601", "1.2.0"),
                    "mpn": Provenance(kind=ProvenanceKind.USER, user_id="alice-sub"),
                },
            ),
        ],
    )


async def _seed(env: Env, h: dict[str, str], run_id: str) -> BomVersion:
    bom = _bom()
    async with tenant_transaction(env.engine, uuid.UUID(h["X-Org-Id"])) as conn:
        await conn.execute(
            text(
                "INSERT INTO bom.versions (id, tenant_id, run_id, version, parent_id, content,"
                " reason, created_by) VALUES (:i, app.current_tenant_id(), :r, 1, NULL,"
                " CAST(:c AS jsonb), 'generated', 'u')"
            ),
            {"i": uuid.uuid4(), "r": run_id, "c": bom.model_dump_json()},
        )
        await conn.execute(
            text("UPDATE runs.runs SET status = 'completed', finished_at = now() WHERE id = :i"),
            {"i": run_id},
        )
    return bom


async def _setup(env: Env, label: str) -> tuple[dict[str, str], dict, BomVersion]:
    s = uniq()
    h = await env.org(f"o-{s}", f"{label}-{s}")
    pid, _ = await env.project_with_file(h)
    run = await env.run(h, pid)
    bom = await _seed(env, h, run["id"])
    return h, run, bom


async def test_evidence_lists_provenance_for_every_line(env) -> None:
    h, run, _ = await _setup(env, "ev1")
    resp = await env.c.get(f"/v1/runs/{run['id']}/evidence", headers=h)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [ln["line"] for ln in body["lines"]] == [1, 2]
    first = body["lines"][0]["provenance"]
    assert first["item"]["kind"] == "parser"
    assert first["mpn"]["model_id"] == "mistral-large"
    assert first["mpn"]["prompt_version"] == "3"
    assert first["mpn"]["citations"][0]["chunk_id"] == "c1"
    second = body["lines"][1]["provenance"]
    assert second["value"]["rule_id"] == "R-CAP-1"
    assert second["value"]["rule_pack_version"] == "1.2.0"
    assert second["mpn"]["user_id"] == "alice-sub"
    assert body["generated_at"]
    assert body["run"]["prompt_versions"] == [{"prompt_id": "enrich", "prompt_version": "3"}]
    assert body["run"]["rule_pack_version"] == "1.2.0"
    assert body["run"]["model_ids"] == ["mistral-large"]


async def test_evidence_includes_input_manifest_and_snapshot(env) -> None:
    h, run, bom = await _setup(env, "ev2")
    run_row = (await env.c.get(f"/v1/runs/{run['id']}", headers=h)).json()
    body = (await env.c.get(f"/v1/runs/{run['id']}/evidence", headers=h)).json()
    r = body["run"]
    assert r["id"] == run["id"]
    assert r["variant"] == "B"
    assert r["model_id"] == run_row["model_id"]
    assert r["kb_snapshot_id"] == run_row["kb_snapshot_id"]
    assert r["design_revision"]["id"] == run_row["revision_id"]
    assert r["design_revision"]["label"] == run_row["revision_label"]
    assert r["started_at"] == run_row["started_at"]
    assert r["finished_at"]
    files = r["input_files"]
    assert files == run_row["input_files"]
    assert files
    assert files[0]["sha256"] == hashlib.sha256(b"Reference\nR1\n").hexdigest()
    assert set(files[0]) == {"name", "sha256", "size_bytes"}  # never a key, URL or bytes
    version = body["bom_version"]
    assert version["number"] == 1
    assert version["id"]
    canon = json.dumps(
        json.loads(bom.model_dump_json()), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    assert version["content_sha256"] == hashlib.sha256(canon.encode()).hexdigest()


async def test_evidence_of_another_tenants_run_is_404(env) -> None:
    h, run, _ = await _setup(env, "ev3a")
    other = await env.org(f"o-{uniq()}", f"ev3b-{uniq()}")
    resp = await env.c.get(f"/v1/runs/{run['id']}/evidence", headers=other)
    assert resp.status_code == 404
    assert (await env.c.get(f"/v1/runs/{uuid.uuid4()}/evidence", headers=h)).status_code == 404


async def test_evidence_without_a_bom_is_404(env) -> None:
    s = uniq()
    h = await env.org(f"o-{s}", f"ev4-{s}")
    pid, _ = await env.project_with_file(h)
    run = await env.run(h, pid)
    resp = await env.c.get(f"/v1/runs/{run['id']}/evidence", headers=h)
    assert resp.status_code == 404


async def test_evidence_export_is_audited(env) -> None:
    h, run, _ = await _setup(env, "ev5")
    assert "run.evidence_exported" not in await env.actions(h)
    assert (await env.c.get(f"/v1/runs/{run['id']}/evidence", headers=h)).status_code == 200
    events = (await env.c.get("/v1/audit-events?limit=100", headers=h)).json()["items"]
    hit = [e for e in events if e["action"] == "run.evidence_exported"]
    assert len(hit) == 1
    assert hit[0]["object_id"] == run["id"]
    assert (await env.c.get("/v1/audit-events/verify", headers=h)).json()["ok"] is True
