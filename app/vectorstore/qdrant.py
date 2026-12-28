"""The Qdrant vector store (W4, VD1) and its idempotent setup (VD3).

Reads and writes go through the alias, never the collection name, so a
re-embed into a new collection can be switched in one step (ADR-0003).
Every call runs with a timeout. Connection failures, timeouts and 5xx answers
become ``VectorStoreUnavailableError``; they are never turned into an empty
result (spec invariant 3).
"""

import uuid
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
import structlog
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from app.core.tenancy import TenantContext
from app.vectorstore.models import (
    ScoredPoint,
    VectorPoint,
    VectorStoreSettings,
    VectorStoreUnavailableError,
)

if TYPE_CHECKING:
    from app.core.config import Settings

logger = structlog.get_logger(__name__)

# Payload fields (ADR-0003). No chunk text: Postgres holds it.
TENANT_ID = "tenant_id"
DOCUMENT_ID = "document_id"
VERSION_ID = "document_version_id"
CHUNK_INDEX = "chunk_index"

# Points per write. Qdrant refuses a request over 32 MB, and a point with 1,536
# numbers is about 33 KB of JSON, so this is about 8 MB.
_POINTS_PER_WRITE = 256

# HTTP status codes from Qdrant that mean "can't serve right now".
_UNAVAILABLE_STATUSES = {404, 408, 429}  # 404: the alias or collection is missing


def create_client(settings: "Settings") -> AsyncQdrantClient:
    return AsyncQdrantClient(
        url=str(settings.qdrant_url),
        api_key=settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None,
        timeout=settings.qdrant_timeout_seconds,
        # The version check makes a network call while the client is built;
        # server and client versions are pinned together instead.
        check_compatibility=False,
    )


async def _call[T](operation: str, awaitable: Awaitable[T]) -> T:
    try:
        return await awaitable
    except UnexpectedResponse as error:
        status = error.status_code or 0
        if status >= 500 or status in _UNAVAILABLE_STATUSES:
            raise VectorStoreUnavailableError(f"qdrant {operation}: HTTP {status}") from error
        raise  # another 4xx is a bug in our request: let it surface
    except (ResponseHandlingException, httpx.TransportError, TimeoutError) as error:
        raise VectorStoreUnavailableError(f"qdrant {operation}: {type(error).__name__}") from error


def _tenant_filter(tenant_id: uuid.UUID) -> models.Filter:
    return models.Filter(
        must=[models.FieldCondition(key=TENANT_ID, match=models.MatchValue(value=str(tenant_id)))]
    )


class QdrantVectorStore:
    def __init__(self, client: AsyncQdrantClient, settings: VectorStoreSettings) -> None:
        self._client = client
        self._settings = settings

    async def upsert(self, points: Sequence[VectorPoint]) -> None:
        """If a later part fails, the earlier ones stay. Nobody sees them before the version
        is ACTIVE, and the next try overwrites them (same IDs)."""
        for start in range(0, len(points), _POINTS_PER_WRITE):
            await self._write(points[start : start + _POINTS_PER_WRITE])

    async def _write(self, points: Sequence[VectorPoint]) -> None:
        structs = [
            models.PointStruct(
                id=str(point.id),
                vector=point.vector,
                payload={
                    TENANT_ID: str(point.tenant_id),
                    DOCUMENT_ID: str(point.document_id),
                    VERSION_ID: str(point.document_version_id),
                    CHUNK_INDEX: point.chunk_index,
                },
            )
            for point in points
        ]
        # wait=True: return only once the points are written, so a job that
        # marks the version ACTIVE next never makes unindexed chunks visible.
        await _call("upsert", self._client.upsert(self._settings.alias, points=structs, wait=True))

    async def delete_version(self, tenant_id: uuid.UUID, version_id: uuid.UUID) -> None:
        selector = models.FilterSelector(
            filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key=TENANT_ID, match=models.MatchValue(value=str(tenant_id))
                    ),
                    models.FieldCondition(
                        key=VERSION_ID, match=models.MatchValue(value=str(version_id))
                    ),
                ]
            )
        )
        await _call(
            "delete", self._client.delete(self._settings.alias, points_selector=selector, wait=True)
        )

    async def query(
        self, tenant: TenantContext, vector: Sequence[float], limit: int
    ) -> list[ScoredPoint]:
        response = await _call(
            "query",
            self._client.query_points(
                self._settings.alias,
                query=list(vector),
                query_filter=_tenant_filter(tenant.tenant_id),  # always; built here (C3)
                limit=limit,
                with_payload=False,  # we only need IDs and scores; Postgres has the rest
            ),
        )
        return [ScoredPoint(id=uuid.UUID(str(hit.id)), score=hit.score) for hit in response.points]


@dataclass(frozen=True, slots=True)
class SetupResult:
    created_collection: bool
    created_alias: bool
    alias_target: str  # the collection the alias points at after setup


async def ensure_collection(
    client: AsyncQdrantClient, settings: VectorStoreSettings
) -> SetupResult:
    """Create the collection, its payload indexes and the alias if missing (VD3).

    Safe to run again and from two processes at once: everything is created
    only if absent, and "already exists" answers are accepted. An alias that
    already points at **another** collection is left alone: switching it to
    a new, empty collection would empty search. Switch it after re-embedding.
    """
    created_collection = False
    if not await _call("exists", client.collection_exists(settings.collection)):
        try:
            await client.create_collection(
                settings.collection,
                vectors_config=models.VectorParams(
                    size=settings.dimensions, distance=models.Distance.COSINE
                ),
            )
            created_collection = True
        except UnexpectedResponse as error:
            if error.status_code != 409:  # 409: another process created it first
                raise

    # The tenant key (ADR-0008): Qdrant stores each tenant's points together
    # and filters on it inside the graph walk. Creating an existing index is a
    # no-op.
    await _call(
        "index",
        client.create_payload_index(
            settings.collection,
            TENANT_ID,
            field_schema=models.KeywordIndexParams(
                type=models.KeywordIndexType.KEYWORD, is_tenant=True
            ),
        ),
    )
    await _call(
        "index",
        client.create_payload_index(
            settings.collection, VERSION_ID, field_schema=models.PayloadSchemaType.KEYWORD
        ),
    )

    aliases = await _call("aliases", client.get_aliases())
    target = next(
        (a.collection_name for a in aliases.aliases if a.alias_name == settings.alias), None
    )
    created_alias = False
    if target is None:
        await _call(
            "alias",
            client.update_collection_aliases(
                change_aliases_operations=[
                    models.CreateAliasOperation(
                        create_alias=models.CreateAlias(
                            collection_name=settings.collection, alias_name=settings.alias
                        )
                    )
                ]
            ),
        )
        created_alias, target = True, settings.collection
    elif target != settings.collection:
        logger.warning(
            "vectorstore.alias_points_elsewhere",
            alias=settings.alias,
            target=target,
            configured=settings.collection,
        )
    return SetupResult(
        created_collection=created_collection, created_alias=created_alias, alias_target=target
    )
