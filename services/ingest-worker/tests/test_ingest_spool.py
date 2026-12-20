"""Ingest worker with the parser service (T-07, ADR-0026). PostgreSQL: CI only."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from bomagent_ingest.handler import IngestWorker
from bomagent_ingest.parser_spool import SpoolClient, SpoolServer
from bomagent_ingest.scanner import EICAR_SIGNATURE, EicarScanner
from bomagent_testing.data import KICAD_FIXTURES

from .test_ingest_malware import Env

pytestmark = pytest.mark.integration


@pytest.fixture
async def env(app_engine, platform_engine):
    return Env(app_engine, platform_engine)


@pytest.fixture
def parser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOMAGENT_PARSE_SANDBOX", "inprocess")
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    calls: list[int] = []
    from bomagent_cad.sandbox import parse_files_sandboxed

    def counting(files, limits):  # type: ignore[no-untyped-def]
        calls.append(len(files))
        return parse_files_sandboxed(files, limits)

    server = SpoolServer(spool, poll_interval_s=0.01, parse=counting)
    stop = threading.Event()
    t = threading.Thread(target=server.serve_forever, args=(stop,), daemon=True)
    t.start()
    yield SpoolClient(spool, poll_interval_s=0.01), calls
    stop.set()
    t.join(timeout=5)


async def test_files_are_parsed_by_the_parser_service_not_in_the_worker(
    env, parser, monkeypatch
) -> None:
    client, calls = parser

    def forbidden(files):  # type: ignore[no-untyped-def]
        raise AssertionError("the worker parsed in-process in spool mode")

    monkeypatch.setattr("bomagent_ingest.handler.parse_files_sandboxed", forbidden)
    headers, pid = await env.org()
    for path in sorted((KICAD_FIXTURES / "ecg-frontend").glob("*.kicad_*")):
        await env.upload(headers, pid, path.name, path.read_bytes())
    await env.drain(IngestWorker(env.engine, env.store, EicarScanner(), parser=client))
    files = (await env.client.get(f"/v1/projects/{pid}/files", headers=headers)).json()
    assert {f["status"] for f in files} == {"parsed"}
    assert calls  # the parser process did the work


async def test_infected_files_never_reach_the_parser_service(env, parser) -> None:
    client, calls = parser
    headers, pid = await env.org()
    await env.upload(headers, pid, "evil.kicad_pcb", b"(kicad_pcb)" + EICAR_SIGNATURE)
    await env.drain(IngestWorker(env.engine, env.store, EicarScanner(), parser=client))
    files = (await env.client.get(f"/v1/projects/{pid}/files", headers=headers)).json()
    assert {f["status"] for f in files} == {"failed"}
    assert calls == []
