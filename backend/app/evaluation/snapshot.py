"""Saved passages and vectors for the search check on GitHub (EV S5, decisions EV2 and EV3).

Embedding the same text twice gives slightly different numbers, enough to swap
two results with almost equal scores. Saved vectors make the check repeatable,
free and possible without a key. The text of each passage is there because the
scores by sentence look for the answer in it (SR); the guides are public FAA documents.

File: gzip of one JSON line, then every vector as signed bytes (chunks first,
then questions in the header's order). Each vector is stretched so its largest
number is 127. That changes its length, not its direction, and cosine search
compares directions only.
"""

import gzip
import json
from array import array
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

_TOLERANCE = 1e-9  # floating-point rounding, far below one position of one question


class SnapshotError(Exception):
    """The file can't be used."""


@dataclass(frozen=True, slots=True)
class SnapshotChunk:
    doc_id: str
    chunk_index: int
    page_start: int
    page_end: int
    content: str


@dataclass(frozen=True, slots=True)
class Snapshot:
    pipeline_version: str
    embedding_model: str
    dimensions: int
    chunks: tuple[SnapshotChunk, ...]
    chunk_vectors: Sequence[list[float]]  # same order as ``chunks``
    questions: Mapping[str, str]  # id → the text that was embedded
    question_vectors: Mapping[str, list[float]]


def save_snapshot(snapshot: Snapshot, path: Path) -> None:
    header = {
        "pipeline_version": snapshot.pipeline_version,
        "embedding_model": snapshot.embedding_model,
        "dimensions": snapshot.dimensions,
        "chunks": [asdict(chunk) for chunk in snapshot.chunks],
        "questions": dict(snapshot.questions),
    }
    vectors = [*snapshot.chunk_vectors, *(snapshot.question_vectors[i] for i in snapshot.questions)]
    body = b"".join(_to_bytes(vector) for vector in vectors)
    # mtime=0: the same content always gives the same file.
    path.write_bytes(gzip.compress(json.dumps(header).encode() + b"\n" + body, mtime=0))


def load_snapshot(path: Path) -> Snapshot:
    first, _, body = gzip.decompress(path.read_bytes()).partition(b"\n")
    header = json.loads(first)
    size = header["dimensions"]
    chunks = tuple(SnapshotChunk(**chunk) for chunk in header["chunks"])
    if len(body) != size * (len(chunks) + len(header["questions"])):
        raise SnapshotError(f"{path} has the wrong size for its header")
    vectors = [_from_bytes(body[i : i + size]) for i in range(0, len(body), size)]
    return Snapshot(
        pipeline_version=header["pipeline_version"],
        embedding_model=header["embedding_model"],
        dimensions=size,
        chunks=chunks,
        chunk_vectors=vectors[: len(chunks)],
        questions=header["questions"],
        question_vectors=dict(zip(header["questions"], vectors[len(chunks) :], strict=True)),
    )


def stale_reasons(
    snapshot: Snapshot,
    *,
    pipeline_version: str,
    embedding_model: str,
    dimensions: int,
    questions: Mapping[str, str],
) -> list[str]:
    """Why the snapshot no longer describes the product; empty when it still does."""
    reasons = []
    if snapshot.pipeline_version != pipeline_version:
        reasons.append(f"chunked with {snapshot.pipeline_version}, now {pipeline_version}")
    if snapshot.embedding_model != embedding_model:
        reasons.append(f"embedding model {snapshot.embedding_model}, now {embedding_model}")
    if snapshot.dimensions != dimensions:
        reasons.append(f"{snapshot.dimensions} dimensions, now {dimensions}")
    ids = sorted(set(questions) | set(snapshot.questions))
    changed = [i for i in ids if questions.get(i) != snapshot.questions.get(i)]
    if changed:
        reasons.append(f"questions added, removed or reworded: {', '.join(changed)}")
    return reasons


def below_floor(floor: Mapping[str, float], measured: Mapping[str, float]) -> list[str]:
    """Every score that dropped (EV3: any drop counts, because the vectors never change)."""
    return [
        f"{name} fell from {lowest:.4f} to {measured[name]:.4f}"
        for name, lowest in floor.items()
        if measured[name] < lowest - _TOLERANCE
    ]


def _to_bytes(vector: Sequence[float]) -> bytes:
    largest = max(abs(x) for x in vector)
    return array("b", [round(x / largest * 127) for x in vector]).tobytes()


def _from_bytes(raw: bytes) -> list[float]:
    return [float(x) for x in array("b", raw)]
