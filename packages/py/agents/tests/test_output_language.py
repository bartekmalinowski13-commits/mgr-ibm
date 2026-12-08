"""Free text written by the agents (rationale, findings) follows the user's language."""

from __future__ import annotations

import pytest

from bomagent_agents.contracts import RunConfig, RunInput
from bomagent_agents.fake_responder import heuristic_responder
from bomagent_agents.registry import context_factory, runtime_for
from bomagent_agents.retrieval import InMemoryRetriever
from bomagent_bom.model import Requirements
from bomagent_cad import FileRef, parse_files
from bomagent_llm.chat import FakeChat
from bomagent_testing.data import FIXTURES, kicad_project_paths


@pytest.fixture(scope="module")
async def retriever():
    return await InMemoryRetriever.from_directory(FIXTURES / "datasheets")


async def _run(variant: str, retriever, language: str | None):
    chat = FakeChat(heuristic_responder)
    design = parse_files([FileRef.from_path(p) for p in kicad_project_paths("ecg-frontend")])
    req = Requirements() if language is None else Requirements(output_language=language)
    rt = runtime_for(variant, context_factory(chat, retriever))
    await rt.run(RunInput(design=design, requirements=req, config=RunConfig(variant=variant)))
    assert chat.calls
    return chat.calls


@pytest.mark.parametrize("variant", ["A", "B"])
async def test_polish_runs_ask_for_polish_free_text(variant, retriever):
    for call in await _run(variant, retriever, "pl"):
        system = call.messages[0].content
        assert "Polish" in system
        assert call.prompt_version.endswith("+pl")


@pytest.mark.parametrize("variant", ["A", "B"])
async def test_default_runs_keep_the_recorded_english_prompts(variant, retriever):
    for call in await _run(variant, retriever, None):
        assert "Polish" not in call.messages[0].content
        assert not call.prompt_version.endswith("+pl")
