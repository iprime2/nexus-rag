"""Shared, lazily created providers, and the answer service per request.

Each provider is created on first use and kept on ``app.state``. A missing
key fails on that first use with a 500 and the provider's code; production
can't start without one (settings validation, VD7 and GD2).
"""

import asyncio
from typing import Annotated

from fastapi import Depends, Request, status

from app.api.dependencies.db import DbSession
from app.api.errors import ApiError
from app.core.config import Settings
from app.generation.service import AnswerService, AnswerSettings
from app.ingestion.chunking import TiktokenCounter, TokenCounter
from app.ingestion.embedding import EmbeddingError
from app.ingestion.embedding.factory import create_embedding_provider
from app.ingestion.embedding.provider import EmbeddingProvider
from app.llm.chain import LLMClient
from app.llm.factory import create_llm_client
from app.llm.models import LLMError
from app.retrieval.chunks import PostgresChunkReader


async def token_counter(request: Request, settings: Settings) -> TokenCounter:
    """Loaded on first use, in a thread: tiktoken reads (or downloads) its data file."""
    counter: TokenCounter | None = getattr(request.app.state, "token_counter", None)
    if counter is None:
        counter = await asyncio.to_thread(TiktokenCounter, settings.tokenizer_encoding)
        request.app.state.token_counter = counter
    return counter


def embedding_provider(request: Request, settings: Settings) -> EmbeddingProvider:
    provider: EmbeddingProvider | None = getattr(request.app.state, "embedding_provider", None)
    if provider is None:
        try:
            provider = create_embedding_provider(settings)
        except EmbeddingError as error:
            raise ApiError(
                status.HTTP_500_INTERNAL_SERVER_ERROR, error.code, error.message
            ) from error
        request.app.state.embedding_provider = provider
    return provider


def llm_client(request: Request, settings: Settings) -> LLMClient:
    client: LLMClient | None = getattr(request.app.state, "llm_client", None)
    if client is None:
        try:
            client = create_llm_client(settings)
        except LLMError as error:
            raise ApiError(
                status.HTTP_500_INTERNAL_SERVER_ERROR, error.code, error.message
            ) from error
        request.app.state.llm_client = client
    return client


async def get_answer_service(request: Request, session: DbSession) -> AnswerService:
    settings: Settings = request.app.state.settings
    return AnswerService(
        embedder=embedding_provider(request, settings),
        store=request.app.state.vector_store,
        chunks=PostgresChunkReader(session),
        llm=llm_client(request, settings),
        counter=await token_counter(request, settings),
        tracing=request.app.state.tracing,
        settings=AnswerSettings(
            dimensions=settings.embedding_dimensions,
            embedding_model=settings.embedding_model,
            assembly=settings.assembly,
            max_output_tokens=settings.llm_max_output_tokens,
            fake_parts=settings.fake_parts,
        ),
    )


CurrentAnswerService = Annotated[AnswerService, Depends(get_answer_service)]
