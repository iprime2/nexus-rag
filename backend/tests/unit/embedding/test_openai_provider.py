"""The OpenAI provider, run against a fake HTTP transport: the real SDK, no network.

Checks V1 (the SDK never retries on its own) and V4 (each failure is
classified as worth retrying or not), plus the request we send.
"""

import json
from collections.abc import Callable

import httpx2 as httpx  # the HTTP client the SDK runs on (a dependency of openai)
import openai
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.ingestion.embedding import EmbeddingError, ProviderError
from app.ingestion.embedding.openai_provider import OpenAIEmbeddingProvider

KEY = "sk-test-not-a-real-key"


def provider_with(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[OpenAIEmbeddingProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    settings = Settings(_env_file=None, openai_api_key=SecretStr(KEY), embedding_dimensions=3)
    client = openai.DefaultAsyncHttpxClient(transport=httpx.MockTransport(record))
    return OpenAIEmbeddingProvider.from_settings(settings, http_client=client), seen


def embeddings(*indexes: int) -> httpx.Response:
    data = [{"object": "embedding", "index": i, "embedding": [0.1, 0.2, float(i)]} for i in indexes]
    return httpx.Response(
        200,
        json={
            "object": "list",
            "data": data,
            "model": "text-embedding-3-small",
            "usage": {"prompt_tokens": 5, "total_tokens": 5},
        },
    )


async def test_it_sends_one_request_and_returns_vectors_with_their_index() -> None:
    provider, seen = provider_with(lambda _: embeddings(1, 0))  # the API may reorder

    answer = await provider.embed(["first", "second"])

    assert answer == [(1, [0.1, 0.2, 1.0]), (0, [0.1, 0.2, 0.0])]
    body = json.loads(seen[0].content)
    assert body["model"] == "text-embedding-3-small"
    assert body["input"] == ["first", "second"]
    assert body["dimensions"] == 3
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"


def test_the_sdk_never_retries_on_its_own_v1() -> None:
    provider, _ = provider_with(lambda _: embeddings(0))

    assert provider.client.max_retries == 0
    assert provider.client.timeout == 30.0


@pytest.mark.parametrize(
    ("status", "retryable"),
    [
        (429, True),
        (500, True),
        (502, True),
        (503, True),
        (504, True),
        (408, True),
        (400, False),
        (401, False),
        (403, False),
        (404, False),
    ],
)
async def test_each_status_is_classified_v4(status: int, retryable: bool) -> None:
    provider, seen = provider_with(
        lambda _: httpx.Response(status, json={"error": {"message": "x"}})
    )

    with pytest.raises(ProviderError) as error:
        await provider.embed(["text"])

    assert error.value.retryable is retryable
    assert error.value.status == status
    assert len(seen) == 1  # one HTTP request: no hidden SDK retry (Q16)
    assert KEY not in str(error.value)


@pytest.mark.parametrize(
    "error_body",
    [
        {"message": "x", "code": "insufficient_quota"},
        {"message": "x", "type": "insufficient_quota"},
        {"message": "x", "code": "credit_balance_exhausted"},
    ],
)
async def test_a_429_for_missing_credit_is_not_worth_retrying(error_body: dict[str, str]) -> None:
    # Same status as a rate limit, but waiting doesn't help: someone has to pay.
    provider, _ = provider_with(lambda _: httpx.Response(429, json={"error": error_body}))

    with pytest.raises(ProviderError) as error:
        await provider.embed(["text"])

    assert error.value.out_of_credit is True
    assert error.value.retryable is False
    assert "credit" in str(error.value)


async def test_an_ordinary_429_is_not_out_of_credit() -> None:
    body = {"error": {"message": "x", "code": "rate_limit_exceeded", "type": "tokens"}}
    provider, _ = provider_with(lambda _: httpx.Response(429, json=body))

    with pytest.raises(ProviderError) as error:
        await provider.embed(["text"])

    assert error.value.out_of_credit is False
    assert error.value.retryable is True


@pytest.mark.parametrize(
    ("headers", "seconds"),
    [
        ({"retry-after": "7"}, 7.0),
        ({"retry-after-ms": "1500"}, 1.5),
        ({}, None),
        ({"retry-after": "soon"}, None),
    ],
)
async def test_retry_after_is_read_from_the_response(
    headers: dict[str, str], seconds: float | None
) -> None:
    provider, _ = provider_with(lambda _: httpx.Response(429, headers=headers, json={}))

    with pytest.raises(ProviderError) as error:
        await provider.embed(["text"])

    assert error.value.retry_after == seconds


@pytest.mark.parametrize(
    "failure",
    [httpx.ReadTimeout("slow"), httpx.ConnectError("refused")],
    ids=["timeout", "dropped connection"],
)
async def test_timeouts_and_dropped_connections_are_retryable(failure: Exception) -> None:
    def fail(_: httpx.Request) -> httpx.Response:
        raise failure

    provider, seen = provider_with(fail)

    with pytest.raises(ProviderError) as error:
        await provider.embed(["text"])

    assert error.value.retryable is True
    assert error.value.status is None
    assert len(seen) == 1


def test_a_missing_api_key_is_a_clear_error() -> None:
    with pytest.raises(EmbeddingError) as error:
        OpenAIEmbeddingProvider.from_settings(Settings(_env_file=None))

    assert error.value.code == "EMBEDDING_NOT_CONFIGURED"
