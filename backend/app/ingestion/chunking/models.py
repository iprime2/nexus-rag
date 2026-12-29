"""Data shapes for the chunking stage (docs/specs/w2-chunker.md)."""

from dataclasses import dataclass

# Below this, one character can already be more tokens than a chunk may hold,
# and the hard cut could not make progress.
MIN_CHUNK_SIZE = 8


@dataclass(frozen=True, slots=True)
class ChunkingSettings:
    """Sizes in tokens. Validated here so the pure function can't be misused."""

    chunk_size: int = 500
    chunk_overlap: int = 50

    def __post_init__(self) -> None:
        if self.chunk_size < MIN_CHUNK_SIZE:
            raise ValueError(f"chunk_size must be at least {MIN_CHUNK_SIZE}, got {self.chunk_size}")
        if not 0 <= self.chunk_overlap < self.chunk_size:
            raise ValueError(
                f"chunk_overlap must be >= 0 and smaller than chunk_size "
                f"({self.chunk_size}), got {self.chunk_overlap}"
            )


@dataclass(frozen=True, slots=True)
class Chunk:
    """One piece of a document, ready to be embedded (W3) and cited (W5).

    ``chunk_index`` is the chunk's position in the document (0-based). With the
    document version ID it forms the deterministic chunk ID (database-design D-7),
    so the chunker must return the same chunks for the same input.
    """

    chunk_index: int
    content: str
    token_count: int
    page_start: int
    page_end: int
    # Heading path such as "Chapter 4 > Rivets". Not detected in v1.
    section_path: str | None = None
