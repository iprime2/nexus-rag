"""An in-memory vector store for tests: exact cosine search, no server."""

import math
import uuid
from collections.abc import Sequence

from app.core.tenancy import TenantContext
from app.vectorstore.models import ScoredPoint, VectorPoint, VectorStoreUnavailableError


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


class InMemoryVectorStore:
    """Same behaviour as the Qdrant store, but exact and in a dict.

    Set ``unavailable = True`` to make every call fail like an outage.
    ``queries`` records each query's tenant ID and limit.
    """

    def __init__(self) -> None:
        self.points: dict[uuid.UUID, VectorPoint] = {}
        self.unavailable = False
        self.queries: list[tuple[uuid.UUID, int]] = []

    def _check(self) -> None:
        if self.unavailable:
            raise VectorStoreUnavailableError("in-memory store set unavailable")

    async def upsert(self, points: Sequence[VectorPoint]) -> None:
        self._check()
        for point in points:
            self.points[point.id] = point

    async def delete_version(self, tenant_id: uuid.UUID, version_id: uuid.UUID) -> None:
        self._check()
        self.points = {
            key: point
            for key, point in self.points.items()
            if not (point.tenant_id == tenant_id and point.document_version_id == version_id)
        }

    async def query(
        self, tenant: TenantContext, vector: Sequence[float], limit: int
    ) -> list[ScoredPoint]:
        self._check()
        self.queries.append((tenant.tenant_id, limit))
        hits = [
            ScoredPoint(id=point.id, score=cosine(vector, point.vector))
            for point in self.points.values()
            if point.tenant_id == tenant.tenant_id
        ]
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:limit]
