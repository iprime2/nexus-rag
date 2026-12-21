"""Types for search (W4). Spec: docs/specs/w4-vector-search.md."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

MAX_TOP_K = 10  # spec §2 (owner: default 5, at most 10)


@dataclass(frozen=True, slots=True)
class SearchResult:
    """One chunk the tenant may see, with what W5 needs to cite it (spec §3)."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    chunk_index: int
    title: str | None
    content: str
    page_start: int
    page_end: int
    section_path: str | None
    score: float  # cosine similarity, higher = closer


@dataclass(frozen=True, slots=True)
class ChunkRow:
    """A chunk as Postgres sees it, with the facts the check needs (spec §4.3)."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    chunk_index: int
    title: str | None
    content: str
    page_start: int
    page_end: int
    section_path: str | None
    is_current_version: bool  # documents.current_version_id == this chunk's version
    version_active: bool  # document_versions.status == ACTIVE
    document_active: bool  # documents.status == ACTIVE and deleted_at IS NULL


class ChunkReader(Protocol):
    async def fetch(self, tenant_id: uuid.UUID, chunk_ids: Sequence[uuid.UUID]) -> list[ChunkRow]:
        """Rows for these IDs **of this tenant only**; unknown IDs are absent."""
        ...


class SearchError(Exception):
    """A search failure with a stable code (spec §6)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
