"""``POST /v1/query``: a question answered with citations (W5, JSON path).

Flow: refuse what isn't built yet → ``prepare`` (embed, tenant-filtered
search, evidence gate, assembly) → **release the database connection** →
``complete`` (model, citation check). The tenant comes only from the API key.
"""

from fastapi import APIRouter, Request, status

from app.api.dependencies.auth import CurrentTenant
from app.api.dependencies.db import DbSession
from app.api.dependencies.providers import CurrentAnswerService
from app.api.errors import ApiError
from app.api.schemas.query import QueryRequest, QueryResponse

router = APIRouter(prefix="/v1/query", tags=["query"])


@router.post("", response_model=QueryResponse, summary="Answer a question with citations")
async def query(
    body: QueryRequest,
    request: Request,
    tenant: CurrentTenant,
    session: DbSession,
    service: CurrentAnswerService,
) -> QueryResponse:
    if "text/event-stream" in request.headers.get("accept", ""):
        # Answering JSON to a client that asked for a stream would break it silently.
        raise ApiError(
            status.HTTP_406_NOT_ACCEPTABLE,
            "STREAMING_NOT_AVAILABLE",
            "Streaming answers are not available yet; send Accept: application/json.",
        )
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
    result = await service.complete(tenant, prepared)
    return QueryResponse.build(result)
