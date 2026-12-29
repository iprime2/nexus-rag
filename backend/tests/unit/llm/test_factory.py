"""Building the LLM chain from settings (GD1-GD3; production rules as VD7)."""

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.llm.anthropic_provider import AnthropicProvider
from app.llm.factory import create_llm_client
from app.llm.fake import FakeLLM
from app.llm.models import LLMError
from app.llm.openai_compatible import OpenAICompatibleProvider

KEY = SecretStr("test-key-not-real")


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def test_the_default_chain_is_gemini_then_the_fallbacks_in_order() -> None:
    client = create_llm_client(
        settings(
            llm_provider="gemini",
            llm_model="gemini-model",
            gemini_api_key=KEY,
            llm_fallbacks="anthropic:claude-opus-5-6,deepseek:deepseek-chat",
            anthropic_api_key=KEY,
            deepseek_api_key=KEY,
        )
    )
    assert [(p.name, p.model) for p in client.providers] == [
        ("gemini", "gemini-model"),
        ("anthropic", "claude-opus-5-6"),
        ("deepseek", "deepseek-chat"),
    ]
    assert isinstance(client.providers[0], OpenAICompatibleProvider)
    assert isinstance(client.providers[1], AnthropicProvider)


def test_the_fake_needs_no_model_or_key() -> None:
    client = create_llm_client(settings(llm_provider="fake"))
    assert isinstance(client.providers[0], FakeLLM)


def test_timeouts_come_from_settings() -> None:
    client = create_llm_client(settings(llm_provider="fake", llm_first_token_timeout_seconds=7))
    assert client.timeouts.first_token_seconds == 7


@pytest.mark.parametrize(
    "values",
    [
        {"llm_provider": "gemini", "gemini_api_key": KEY},  # no model
        {"llm_provider": "gemini", "llm_model": "m"},  # no key
        {"llm_provider": "fake", "llm_fallbacks": "anthropic:claude-opus-5-6"},  # fallback key
    ],
)
def test_a_missing_model_or_key_fails_when_the_client_is_built(values: dict[str, object]) -> None:
    with pytest.raises(LLMError) as raised:
        create_llm_client(settings(**values))
    assert raised.value.code == "LLM_NOT_CONFIGURED"


def test_a_local_compatible_server_needs_no_key() -> None:
    client = create_llm_client(
        settings(
            llm_provider="openai_compatible",
            llm_model="llama3",
            llm_base_url="http://localhost:11434/v1",
        )
    )
    assert client.providers[0].name == "openai_compatible"


@pytest.mark.parametrize(
    ("fallbacks", "reason"),
    [
        ("anthropic", "provider:model"),
        ("anthropic:", "provider:model"),
        ("fake:x", "fallback provider"),
        ("openai_compatible:x", "fallback provider"),
        ("anthropic:a,deepseek:b,openai:c", "at most 2"),
    ],
)
def test_invalid_fallbacks_refuse_to_start(fallbacks: str, reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        settings(llm_fallbacks=fallbacks)


def test_openai_compatible_needs_a_base_url() -> None:
    with pytest.raises(ValidationError, match="NEXUS_LLM_BASE_URL"):
        settings(llm_provider="openai_compatible")


def test_timeouts_must_nest() -> None:
    with pytest.raises(ValidationError, match="first token"):
        settings(llm_first_token_timeout_seconds=40, llm_fallback_budget_seconds=30)
    with pytest.raises(ValidationError, match="first token"):
        settings(llm_fallback_budget_seconds=200, llm_total_timeout_seconds=120)


PRODUCTION_BASE = {
    "environment": "production",
    "embedding_provider": "openai",
    "openai_api_key": KEY,
}


def test_production_refuses_the_fake_llm() -> None:
    with pytest.raises(ValidationError, match="NEXUS_LLM_PROVIDER=fake"):
        settings(**PRODUCTION_BASE, llm_provider="fake")


def test_production_refuses_a_chain_it_cannot_call() -> None:
    with pytest.raises(ValidationError, match="NEXUS_LLM_MODEL"):
        settings(**PRODUCTION_BASE, llm_provider="gemini", gemini_api_key=KEY)
    with pytest.raises(ValidationError, match="NEXUS_ANTHROPIC_API_KEY"):
        settings(
            **PRODUCTION_BASE,
            llm_provider="gemini",
            llm_model="m",
            gemini_api_key=KEY,
            llm_fallbacks="anthropic:claude-opus-5-6",
        )


def test_production_accepts_a_complete_chain() -> None:
    settings(
        **PRODUCTION_BASE,
        llm_provider="gemini",
        llm_model="m",
        gemini_api_key=KEY,
        llm_fallbacks="anthropic:claude-opus-5-6",
        anthropic_api_key=KEY,
    )


# R6 (owner, 2026-12-23): the thinking level is a setting. Fallbacks are other
# vendors' models with other levels: an unsupported one is a 400, so they keep
# their own default.
def test_the_thinking_level_applies_to_the_primary_only() -> None:
    client = create_llm_client(
        settings(
            llm_model="gemini-4-hydrogen",
            gemini_api_key=KEY,
            llm_thinking_level="medium",
            llm_fallbacks="anthropic:claude-opus-5-6",
            anthropic_api_key=KEY,
        )
    )
    assert [p.thinking_level for p in client.providers] == ["medium", None]


def test_a_level_claude_does_not_have_refuses_to_start() -> None:
    with pytest.raises(ValidationError, match="NEXUS_LLM_THINKING_LEVEL"):
        settings(
            llm_provider="anthropic", llm_model="claude-opus-5-6", llm_thinking_level="minimal"
        )
