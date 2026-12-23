"""Smoke test against a REAL answer model (W5b S8, decision GD3).

Costs a little money and needs a key, so it never runs by default or in CI:

    NEXUS_LLM_PROVIDER=gemini NEXUS_LLM_MODEL=gemini-3.5-flash-lite \\
        uv run pytest -m live -s

Real: the prompt, the provider adapter, streaming, the chain, citation
parsing and the output limit. Fake: embeddings, Qdrant and Postgres, because
they have their own tests. It checks behaviour, not wording: a model may
phrase the same answer differently each time.
"""

from dataclasses import replace

import pytest

from app.core.config import get_settings
from app.generation.models import INSUFFICIENT_EVIDENCE_TEXT
from app.generation.service import Answer
from app.llm.factory import create_llm_client
from tests.unit.generation.test_service import ENGINE_OIL, TENANT_A, World

pytestmark = pytest.mark.live


async def ask(question: str) -> Answer:
    settings = get_settings()
    if settings.llm_provider == "fake":
        pytest.fail("Set NEXUS_LLM_PROVIDER to a real provider: a fake proves nothing here.")
    world = World()
    await world.chunk(TENANT_A, [0.9, 0.1, 0.0], "Inspect the tyres for cuts before each flight.")
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil level every 50 flight hours.")
    service = world.service()
    service.llm = create_llm_client(settings)
    service.settings = replace(service.settings, max_output_tokens=settings.llm_max_output_tokens)
    result = await service.answer(TENANT_A, question)
    print(f"\n{question}\n-> {result.answer}\n   {result.usage} {result.timings_ms}")
    return result


async def test_a_real_model_answers_from_the_right_source() -> None:
    result = await ask("How often must the engine oil be checked?")

    assert "50" in result.answer
    assert [c.source_id for c in result.citations] == ["S1"]  # the oil passage scores highest
    assert result.invalid_citations_removed == 0
    # Hidden thinking counts towards the output limit: too low a limit shows up here.
    assert "answer_truncated" not in result.degraded
    assert result.usage is not None and result.usage.input_tokens


async def test_a_real_model_admits_that_the_sources_do_not_say() -> None:
    result = await ask("What is the maximum take-off weight of the aircraft?")

    assert result.insufficient_evidence is True
    assert result.answer == INSUFFICIENT_EVIDENCE_TEXT
