"""Deterministic chunk IDs (docs/database-design.md, decision D-7).

The ID of a chunk depends only on its version and its position, so a retry or
a re-chunk of the same version produces the same IDs. W4 reuses them as Qdrant
point IDs, which is what makes vector upserts idempotent too.
"""

import uuid

import pytest

from app.ingestion.chunk_store import CHUNK_ID_NAMESPACE, chunk_id

VERSION = uuid.UUID("0193f4a2-0000-7000-8000-000000000001")
OTHER_VERSION = uuid.UUID("0193f4a2-0000-7000-8000-000000000002")


def test_same_version_and_index_give_the_same_id() -> None:
    assert chunk_id(VERSION, 3) == chunk_id(VERSION, 3)


def test_index_and_version_both_change_the_id() -> None:
    ids = {chunk_id(VERSION, 0), chunk_id(VERSION, 1), chunk_id(OTHER_VERSION, 0)}
    assert len(ids) == 3


def test_id_is_uuid5_of_version_and_index() -> None:
    expected = uuid.uuid5(CHUNK_ID_NAMESPACE, f"{VERSION}:7")
    assert chunk_id(VERSION, 7) == expected
    assert expected.version == 5


def test_namespace_never_changes() -> None:
    """Pinned value. If this fails, every stored chunk and vector ID would change.

    Changing the namespace silently orphans all existing Qdrant points: the
    next run would upsert new IDs next to the old ones. Only change it with a
    migration plan that re-indexes everything.
    """
    assert chunk_id(VERSION, 0) == uuid.UUID("09d2840c-aa3f-5167-88a9-cf9a64f87870")


def test_negative_index_is_rejected() -> None:
    with pytest.raises(ValueError, match="chunk_index"):
        chunk_id(VERSION, -1)
