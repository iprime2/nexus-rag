"""VD7: ``create_embedding_provider`` picks the provider from the settings."""

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.ingestion.embedding import EmbeddingError
from app.ingestion.embedding.factory import create_embedding_provider
from app.ingestion.embedding.fake import FakeEmbeddingProvider
from app.ingestion.embedding.openai_provider import OpenAIEmbeddingProvider


def test_fake_gives_the_fake_with_the_configured_dimensions() -> None:
    settings = Settings(_env_file=None, embedding_provider="fake", embedding_dimensions=8)

    provider = create_embedding_provider(settings)

    assert isinstance(provider, FakeEmbeddingProvider)
    assert provider.dimensions == 8


def test_openai_gives_the_real_provider() -> None:
    settings = Settings(_env_file=None, openai_api_key=SecretStr("sk-test"))

    assert isinstance(create_embedding_provider(settings), OpenAIEmbeddingProvider)


def test_openai_without_a_key_fails_loudly() -> None:
    with pytest.raises(EmbeddingError) as caught:
        create_embedding_provider(Settings(_env_file=None))

    assert caught.value.code == "EMBEDDING_NOT_CONFIGURED"
