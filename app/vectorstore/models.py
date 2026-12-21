"""Types shared by the vector store, its implementations and search (W4).

Spec: docs/specs/w4-vector-search.md. Decisions VD1 to VD4:
docs/learning/04-vector-search-concepts.md. Design: ADR-0003 (one point per
chunk, no chunk text in the vector store) and ADR-0008 (a shared collection,
a mandatory tenant filter).
"""

import uuid
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class VectorPoint:
    """One chunk's vector plus the fields search filters on.

    ``id`` is the chunk ID, ``uuid5(version_id:chunk_index)`` from W2, so
    writing the same chunk again overwrites its point instead of adding a
    duplicate (VS3).
    """

    id: uuid.UUID
    vector: list[float]
    tenant_id: uuid.UUID
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    chunk_index: int


@dataclass(frozen=True, slots=True)
class ScoredPoint:
    """A search hit: the chunk ID and its cosine similarity (higher = closer)."""

    id: uuid.UUID
    score: float


@dataclass(frozen=True, slots=True)
class VectorStoreSettings:
    """Built from ``Settings.vector_store``."""

    alias: str  # what reads and writes use; points at the current collection
    collection: str  # chunks__<model>__v<n> (ADR-0003)
    dimensions: int
    timeout_seconds: int


class VectorStoreUnavailableError(Exception):
    """The vector store could not be reached, timed out or failed.

    Search turns this into ``VECTOR_STORE_UNAVAILABLE`` (503) and indexing
    into a retryable job failure. It is never swallowed into an empty result
    (spec invariant 3, Q22).
    """
