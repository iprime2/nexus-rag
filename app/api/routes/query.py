"""``POST /v1/query``: a question answered with citations (W5), as JSON or SSE.

Flow: refuse what isn't built yet → ``prepare`` (embed, tenant-filtered
search, evidence gate, assembly) → **release the database connection** →
the model and the citation check, collected (JSON) or streamed (SSE when
``Accept`` asks for it). The tenant comes only from the API key.

An error before the stream starts keeps its real HTTP status. After that the
200 is already sent, so a failure becomes the stream's last event, ``error``,
with the same problem object.
"""

import json
from collections.abc import AsyncGenerator
from contextlib import aclosing

import structlog
from fastapi import APIRouter, Request, Response, status

from app.api.dependencies.auth import CurrentTenant
from app.api.dependencies.db import DbSession
from app.api.dependencies.providers import CurrentAnswerService
from app.api.errors import ApiError, answer_problem, problem
from app.api.schemas.query import (
    CitationsEvent,
    CitationView,
    DoneEvent,
    MetaEvent,
    QueryRequest,
    QueryResponse,
    SourcesEvent,
    TokenEvent,
    UsageView,
)
from app.api.sse import EventStreamResponse, encode_event
from app.core.tenancy import TenantContext
from app.generation.models import AssembledPrompt
from app.generation.service import Answer, AnswerError, AnswerService, Prepared

router = APIRouter(prefix="/v1/query", tags=["query"])
log = structlog.get_logger(__name__)


@router.post(
    "",
    response_model=QueryResponse,
    summary="Answer a question with citations (JSON, or SSE with Accept: text/event-stream)",
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def query(
    body: QueryRequest,
    request: Request,
    tenant: CurrentTenant,
    session: DbSession,
    service: CurrentAnswerService,
) -> QueryResponse | Response:
    if unsupported := body.unsupported_fields():
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "FIELD_NOT_SUPPORTED",
            f"Not supported yet: {', '.join(unsupported)}.",
        )

    prepared = await service.prepare(tenant, body.question, top_k=body.retrieval.top_k)
    # Search is done: end the read transaction so the pooled connection is free
    # while the model answers (up to two minutes). Nothing was written.
    await session.rollback()
    if "text/event-stream" in request.headers.get("accept", "").lower():
        return EventStreamResponse(_events(service, tenant, prepared))
    return QueryResponse.build(await service.complete(tenant, prepared))


async def _events(
    service: AnswerService, tenant: TenantContext, prepared: Prepared
) -> AsyncGenerator[bytes]:
    """meta → sources → token… → citations → done, or ``error`` as the last event."""
    finished = False
    try:
        request_id = structlog.contextvars.get_contextvars().get("request_id")
        yield encode_event("meta", MetaEvent(request_id=request_id))
        outcome = prepared.outcome
        sources = outcome.sources.values() if isinstance(outcome, AssembledPrompt) else ()
        yield encode_event("sources", SourcesEvent.build(sources))

        async with aclosing(service.stream(tenant, prepared)) as items:
            async for item in items:
                if not isinstance(item, Answer):
                    yield encode_event("token", TokenEvent(text=item))
                    continue
                yield encode_event(
                    "citations",
                    CitationsEvent(
                        citations=[CitationView.build(c) for c in item.citations],
                        insufficient_evidence=item.insufficient_evidence,
                        uncited=item.uncited,
                        invalid_citations_removed=item.invalid_citations_removed,
                    ),
                )
                finished = True
                yield encode_event(
                    "done",
                    DoneEvent(
                        usage=UsageView.build(item.usage),
                        degraded=list(item.degraded),
                        timings_ms=item.timings_ms,
                    ),
                )
    except AnswerError as error:
        finished = True
        # The access log shows 200 for this request: this line is the failure's record.
        log.warning("answer.stream_error", code=error.code)
        yield encode_event("error", json.dumps(answer_problem(error)))
    except Exception:
        finished = True
        log.exception("answer.stream_failed")
        body = problem(500, "INTERNAL_ERROR", "The answer could not be completed.")
        yield encode_event("error", json.dumps(body))
    finally:
        if not finished:
            log.info("answer.client_disconnected")
