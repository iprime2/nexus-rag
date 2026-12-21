"""The vector store interface (ADR-0003: all access goes through it)."""

import uuid
from collections.abc import Sequence
from typing import Protocol

from app.core.tenancy import TenantContext
from app.vectorstore.models import ScoredPoint, VectorPoint


class VectorStore(Protocol):
    async def upsert(self, points: Sequence[VectorPoint]) -> None:
        """Write points; a point whose ID exists is overwritten."""
        ...

    async def delete_version(self, tenant_id: uuid.UUID, version_id: uuid.UUID) -> None:
        """Delete every point of one document version of one tenant."""
        ...

    async def query(
        self, tenant: TenantContext, vector: Sequence[float], limit: int
    ) -> list[ScoredPoint]:
        """The ``limit`` closest points **of this tenant**, best first.

        The tenant filter is built inside the implementation from ``tenant``;
        there is no parameter for any other filter, so a caller cannot leave
        it out or replace it (spec §2, C3).
        """
        ...
