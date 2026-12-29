"""Build the LLM chain from the settings (GD1-GD3).

Like the embedding factory (VD7): a missing model or key fails here, with
``LLM_NOT_CONFIGURED``, and production already refuses to start without them.
"""

from typing import TYPE_CHECKING

from app.llm.anthropic_provider import AnthropicProvider
from app.llm.chain import ChainTimeouts, LLMClient
from app.llm.fake import DEVELOPMENT_SCRIPT, FakeLLM
from app.llm.models import LLMError
from app.llm.openai_compatible import PRESETS, OpenAICompatibleProvider
from app.llm.provider import LLMProvider

if TYPE_CHECKING:
    from app.core.config import Settings

# Local servers such as Ollama ignore the key, but the SDK insists on one.
_NO_KEY = "not-needed"


def create_llm_client(settings: "Settings") -> LLMClient:
    from app.core.config import LLM_KEY_SETTINGS

    providers: list[LLMProvider] = []
    for position, (name, model) in enumerate(settings.llm_chain):
        # Fallbacks keep their own default: another vendor may not have this level.
        thinking_level = settings.llm_thinking_level if position == 0 else None
        if name == "fake":
            providers.append(FakeLLM(DEVELOPMENT_SCRIPT, model=model or "fake-model"))
            continue
        if not model:
            raise LLMError("LLM_NOT_CONFIGURED", "Set NEXUS_LLM_MODEL to the answer model's ID.")
        key_setting = LLM_KEY_SETTINGS.get(name)
        secret = getattr(settings, key_setting or "llm_api_key")
        if secret is None and key_setting is not None:
            raise LLMError("LLM_NOT_CONFIGURED", f"Set NEXUS_{key_setting.upper()} to call {name}.")
        api_key = secret.get_secret_value() if secret is not None else _NO_KEY
        if name == "anthropic":
            providers.append(
                AnthropicProvider.create(
                    model=model,
                    api_key=api_key,
                    connect_timeout=settings.llm_connect_timeout_seconds,
                    read_timeout=settings.llm_total_timeout_seconds,
                    thinking_level=thinking_level,
                )
            )
        else:
            providers.append(
                OpenAICompatibleProvider.create(
                    PRESETS[name],
                    model=model,
                    api_key=api_key,
                    base_url=settings.llm_base_url if name == "openai_compatible" else None,
                    connect_timeout=settings.llm_connect_timeout_seconds,
                    read_timeout=settings.llm_total_timeout_seconds,
                    thinking_level=thinking_level,
                )
            )
    return LLMClient(
        providers,
        ChainTimeouts(
            first_token_seconds=settings.llm_first_token_timeout_seconds,
            fallback_budget_seconds=settings.llm_fallback_budget_seconds,
            total_seconds=settings.llm_total_timeout_seconds,
        ),
    )
