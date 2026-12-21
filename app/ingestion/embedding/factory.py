"""Pick the embedding provider from the settings (W4 decision VD7)."""

from typing import TYPE_CHECKING

from app.ingestion.embedding.fake import FakeEmbeddingProvider
from app.ingestion.embedding.openai_provider import OpenAIEmbeddingProvider
from app.ingestion.embedding.provider import EmbeddingProvider

if TYPE_CHECKING:
    from app.core.config import Settings


def create_embedding_provider(settings: "Settings") -> EmbeddingProvider:
    """Raises ``EmbeddingError("EMBEDDING_NOT_CONFIGURED")`` for openai without a key."""
    if settings.embedding_provider == "fake":
        return FakeEmbeddingProvider(settings.embedding_dimensions)
    return OpenAIEmbeddingProvider.from_settings(settings)
