"""Recursive, token-aware chunking (docs/specs/w2-chunker.md).

Two passes over the pages W1 extracted:

1. **Split** every page into *pieces* that each fit in one chunk. A piece is cut
   at the most natural separator that works: blank line → new line → sentence
   end → space. A piece that is still too big goes one rung down the ladder;
   only a single "word" longer than a whole chunk gets a hard cut.
2. **Pack** pieces in order into chunks of at most ``chunk_size`` tokens. When
   the next piece doesn't fit, the chunk is closed and the next one starts with
   the last whole words of the previous chunk (the overlap, at most
   ``chunk_overlap`` tokens).

Rules that always hold: every chunk is non-empty and at most ``chunk_size``
tokens; no text is lost; order is kept; every chunk adds new text (a tail made
only of overlap is never emitted); the same input gives the same chunks.

The function is pure: no database, no network, no clock. The wrapper that
loads pages and saves chunks comes in PR W2b.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.ingestion.chunking.models import Chunk, ChunkingSettings
from app.ingestion.chunking.tokenizer import TokenCounter
from app.ingestion.extraction.models import PageText

# The separator ladder, most natural cut first. Each pattern matches the
# separator *including* the whitespace after it; the cut is made after the
# match, so every piece keeps its own trailing separator and joining the pieces
# gives back the original text.
SEPARATORS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\n[ \t]*\n\s*"),  # blank line: a paragraph break
    re.compile(r"\n\s*"),  # single new line
    re.compile(r"[.?!][\"')\]]*\s+"),  # sentence end, e.g. `. ` or `?" `
    re.compile(r"\s+"),  # space: a word boundary
)

# Pages were stripped, so the last word of a page touches the first word of the
# next one. A page break is joined as a paragraph break.
PAGE_BREAK = "\n\n"

_WORD = re.compile(r"\S+")


@dataclass(frozen=True, slots=True)
class _Piece:
    page: int
    text: str


def chunk_pages(
    pages: Sequence[PageText], settings: ChunkingSettings, counter: TokenCounter
) -> list[Chunk]:
    """Turn W1's pages into chunks ready for embedding."""
    pieces = [
        _Piece(page.page_number, part)
        for page in pages
        if page.text.strip()  # whitespace-only pages produce nothing
        for part in _split(page.text.strip(), counter, settings.chunk_size)
        if part.strip()
    ]

    chunks: list[Chunk] = []
    current: list[_Piece] = []
    for piece in pieces:
        if current and counter.count(_join([*current, piece])) > settings.chunk_size:
            chunks.append(_make_chunk(len(chunks), current, counter))
            current = _overlap(current, piece, settings, counter)
        # Every chunk gets at least one new piece, so no chunk is only overlap.
        current.append(piece)
    if current:
        chunks.append(_make_chunk(len(chunks), current, counter))
    return chunks


# --------------------------------------------------------------- 1. splitting


def _split(text: str, counter: TokenCounter, limit: int, level: int = 0) -> list[str]:
    """Cut ``text`` into parts of at most ``limit`` tokens, going down the ladder."""
    if counter.count(text) <= limit:
        return [text]
    if level == len(SEPARATORS):
        return _hard_cut(text, counter, limit)

    parts = _cut_after(text, SEPARATORS[level])
    if len(parts) == 1:  # this separator doesn't occur: try the next rung
        return _split(text, counter, limit, level + 1)
    result: list[str] = []
    for part in parts:
        result.extend(_split(part, counter, limit, level + 1))
    return result


def _cut_after(text: str, separator: re.Pattern[str]) -> list[str]:
    parts: list[str] = []
    start = 0
    for match in separator.finditer(text):
        if 0 < match.end() < len(text):
            parts.append(text[start : match.end()])
            start = match.end()
    parts.append(text[start:])
    return [part for part in parts if part]


def _hard_cut(text: str, counter: TokenCounter, limit: int) -> list[str]:
    """Last resort for one "word" longer than a chunk (e.g. a run with no spaces).

    Cuts by characters, choosing the longest prefix that fits (binary search),
    so the text itself is never changed, only divided.
    """
    parts: list[str] = []
    while counter.count(text) > limit:
        low, high = 1, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if counter.count(text[:middle]) <= limit:
                low = middle
            else:
                high = middle - 1
        if counter.count(text[:low]) > limit:
            raise ValueError("chunk_size is too small to hold a single character")
        parts.append(text[:low])
        text = text[low:]
    parts.append(text)
    return parts


# ----------------------------------------------------------------- 2. packing


def _join(pieces: Sequence[_Piece]) -> str:
    out: list[str] = []
    for index, piece in enumerate(pieces):
        previous = pieces[index - 1] if index else None
        if previous and previous.page != piece.page and not previous.text[-1:].isspace():
            out.append(PAGE_BREAK)
        out.append(piece.text)
    return "".join(out)


def _overlap(
    previous: Sequence[_Piece],
    next_piece: _Piece,
    settings: ChunkingSettings,
    counter: TokenCounter,
) -> list[_Piece]:
    """The last whole words of ``previous``, at most ``chunk_overlap`` tokens.

    Grows one word at a time from the end. It is also shrunk if the overlap and
    ``next_piece`` together would not fit in one chunk; it can end up empty.
    """
    if settings.chunk_overlap == 0:
        return []

    word_starts = [
        (index, match.start())
        for index, piece in enumerate(previous)
        for match in _WORD.finditer(piece.text)
    ]
    candidates: list[list[_Piece]] = []
    for index, start in reversed(word_starts):
        first = _Piece(previous[index].page, previous[index].text[start:])
        candidate = [first, *previous[index + 1 :]]
        if counter.count(_join(candidate)) > settings.chunk_overlap:
            break
        candidates.append(candidate)

    # Longest overlap first; drop words until it fits together with next_piece.
    for candidate in reversed(candidates):
        if counter.count(_join([*candidate, next_piece])) <= settings.chunk_size:
            return candidate
    return []


def _make_chunk(index: int, pieces: Sequence[_Piece], counter: TokenCounter) -> Chunk:
    content = _join(pieces).strip()
    return Chunk(
        chunk_index=index,
        content=content,
        token_count=counter.count(content),
        page_start=pieces[0].page,
        page_end=pieces[-1].page,
    )
