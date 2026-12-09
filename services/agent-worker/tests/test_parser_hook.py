"""The run worker's re-parse can go through the parser service (T-07, ADR-0026)."""

from __future__ import annotations

import uuid

import pytest

from bomagent_agent_worker.handler import RunWorker
from bomagent_cad import FileRef


def _worker(**kw):  # type: ignore[no-untyped-def]
    return RunWorker(engine=None, store=None, chat=None, kb=None, **kw)  # type: ignore[arg-type]


async def test_default_parses_with_the_sandboxed_child(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(
        "bomagent_agent_worker.handler.parse_files_sandboxed",
        lambda files: calls.append(len(files)) or "design",
    )
    assert await _worker()._parse_design(uuid.uuid4(), [FileRef("a", b"x")]) == "design"
    assert calls == [1]


async def test_a_parser_service_replaces_the_in_process_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "bomagent_agent_worker.handler.parse_files_sandboxed",
        lambda files: pytest.fail("parsed in the worker"),
    )
    tenant = uuid.uuid4()
    seen: list[tuple[uuid.UUID, int]] = []

    def parser(tenant_id, files):  # type: ignore[no-untyped-def]
        seen.append((tenant_id, len(files)))
        return "from-parser"

    assert await _worker(parser=parser)._parse_design(tenant, [FileRef("a", b"x")]) == "from-parser"
    assert seen == [(tenant, 1)]
