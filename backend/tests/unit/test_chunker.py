"""W2 chunker (docs/specs/w2-chunker.md).

Most tests use ``WordCounter`` (1 word = 1 token) and a tiny chunk size, so an
expected result can be checked by counting words. One test at the end uses the
real ``cl100k_base`` tokenizer.

Spec decisions were chosen by the owner from Claude's recommendations
(2026-12-17). T1-T3 are the spec's test cases; E1-E7 its edge cases.
"""

import re
from itertools import pairwise

import pytest

from app.ingestion.chunking import Chunk, ChunkingSettings, chunk_pages
from app.ingestion.chunking.tokenizer import TiktokenCounter
from app.ingestion.extraction.models import PageText

SMALL = ChunkingSettings(chunk_size=10, chunk_overlap=2)


class WordCounter:
    """Fake tokenizer: one whitespace-separated word is one token."""

    def count(self, text: str) -> int:
        return len(text.split())


WORDS = WordCounter()


def words(prefix: str, n: int, start: int = 1) -> str:
    """Unique, numbered words ("w01 w02 ...") so every word can be traced."""
    return " ".join(f"{prefix}{i:02d}" for i in range(start, start + n))


def page(number: int, text: str) -> PageText:
    return PageText(page_number=number, text=text)


def chunk_words(chunks: list[Chunk]) -> list[list[str]]:
    return [c.content.split() for c in chunks]


# ------------------------------------------------------------ spec tests T1-T3


def test_t1_short_page_gives_one_chunk() -> None:
    chunks = chunk_pages([page(1, words("w", 8))], SMALL, WORDS)

    assert chunks == [
        Chunk(chunk_index=0, content=words("w", 8), token_count=8, page_start=1, page_end=1)
    ]


def test_t2_chunk_spans_a_page_break() -> None:
    pages = [page(1, words("a", 6)), page(2, words("b", 3))]

    chunks = chunk_pages(pages, SMALL, WORDS)

    assert len(chunks) == 1
    assert (chunks[0].page_start, chunks[0].page_end) == (1, 2)
    assert chunks[0].token_count == 9
    # The page break becomes a paragraph break, so the last word of page 1
    # and the first word of page 2 are not glued together.
    assert chunks[0].content.split() == words("a", 6).split() + words("b", 3).split()


def test_t3_long_text_without_punctuation_overlaps_by_two_words() -> None:
    chunks = chunk_pages([page(1, words("w", 25))], SMALL, WORDS)

    assert chunk_words(chunks) == [
        words("w", 10).split(),  # w01-w10
        words("w", 10, start=9).split(),  # w09-w18: starts with w09 w10 (overlap)
        words("w", 9, start=17).split(),  # w17-w25: no tail made only of overlap
    ]
    assert [c.chunk_index for c in chunks] == [0, 1, 2]


# ----------------------------------------------------------- edge cases E1-E7


def test_e1_no_pages_gives_no_chunks() -> None:
    assert chunk_pages([], SMALL, WORDS) == []


def test_whitespace_only_pages_are_skipped() -> None:
    pages = [page(1, "  \n\n\t "), page(2, words("w", 3)), page(3, "\n")]

    chunks = chunk_pages(pages, SMALL, WORDS)

    assert len(chunks) == 1
    assert (chunks[0].page_start, chunks[0].page_end) == (2, 2)


def test_e2_document_shorter_than_one_chunk_is_kept_whole() -> None:
    chunks = chunk_pages([page(1, words("w", 3))], SMALL, WORDS)

    assert chunk_words(chunks) == [words("w", 3).split()]


def test_e3_tail_made_only_of_overlap_is_not_emitted() -> None:
    # 19 words, size 10, overlap 2: chunk 2 = w09-w18 would leave only w19.
    # 18 words: chunk 2 = w09-w18 reaches the end, so no third chunk at all.
    chunks = chunk_pages([page(1, words("w", 18))], SMALL, WORDS)

    assert chunk_words(chunks) == [words("w", 10).split(), words("w", 10, start=9).split()]


def test_e3_small_tail_with_new_text_is_kept() -> None:
    chunks = chunk_pages([page(1, words("w", 19))], SMALL, WORDS)

    assert chunk_words(chunks)[-1] == ["w17", "w18", "w19"]


def test_e4_sentence_longer_than_the_limit_is_split_at_words() -> None:
    sentence = words("w", 15) + "."
    chunks = chunk_pages([page(1, sentence)], SMALL, WORDS)

    assert all(c.token_count <= 10 for c in chunks)
    assert chunk_words(chunks)[0] == words("w", 10).split()


def test_e4_single_word_longer_than_the_limit_gets_a_hard_cut() -> None:
    # A counter where every character is a token: one 25-character "word"
    # can only be split by the last-resort hard cut.
    class CharCounter:
        def count(self, text: str) -> int:
            return len(text.strip())

    chunks = chunk_pages([page(1, "x" * 25)], ChunkingSettings(10, 2), CharCounter())

    assert [c.content for c in chunks] == ["x" * 10, "x" * 10, "x" * 5]


def test_e5_part_numbers_are_never_split_in_half() -> None:
    parts = " ".join(f"MS20470AD4-{i}" for i in range(1, 26))

    chunks = chunk_pages([page(1, parts)], SMALL, WORDS)

    for chunk in chunks:
        assert all(re.fullmatch(r"MS20470AD4-\d+", w) for w in chunk.content.split())


def test_e6_text_without_line_breaks_or_full_stops_splits_at_spaces() -> None:
    chunks = chunk_pages([page(1, words("w", 12))], SMALL, WORDS)

    assert chunk_words(chunks) == [words("w", 10).split(), words("w", 4, start=9).split()]


def test_e7_exactly_the_limit_gives_one_chunk() -> None:
    assert len(chunk_pages([page(1, words("w", 10))], SMALL, WORDS)) == 1


def test_e7_one_over_the_limit_gives_two_chunks() -> None:
    chunks = chunk_pages([page(1, words("w", 11))], SMALL, WORDS)

    assert chunk_words(chunks) == [words("w", 10).split(), ["w09", "w10", "w11"]]


# ------------------------------------------------- separator ladder and pages


def test_paragraphs_are_kept_whole_when_they_fit() -> None:
    text = words("a", 6) + ".\n\n" + words("b", 6) + "."

    chunks = chunk_pages([page(1, text)], SMALL, WORDS)

    # Cut at the blank line, not in the middle of a paragraph. Chunk 2 starts
    # with the last 2 words of paragraph a (overlap), then all of paragraph b.
    assert chunk_words(chunks)[0] == (words("a", 6) + ".").split()
    assert chunk_words(chunks)[1][-6:] == (words("b", 6) + ".").split()


def test_sentences_are_kept_whole_when_a_paragraph_is_too_long() -> None:
    text = f"{words('a', 4)}. {words('b', 4)}. {words('c', 4)}."

    chunks = chunk_pages([page(1, text)], SMALL, WORDS)

    # Sentences a+b fit (8 words); c starts a new chunk after the overlap.
    assert chunks[0].content == f"{words('a', 4)}. {words('b', 4)}."
    assert chunks[1].content.endswith(f"{words('c', 4)}.")


def test_overlap_crossing_a_page_break_starts_on_the_earlier_page() -> None:
    pages = [page(1, words("a", 9)), page(2, words("b", 5))]

    chunks = chunk_pages(pages, SMALL, WORDS)

    assert chunk_words(chunks)[1][:2] == ["a08", "a09"]
    assert (chunks[1].page_start, chunks[1].page_end) == (1, 2)


def test_zero_overlap_is_allowed() -> None:
    chunks = chunk_pages([page(1, words("w", 20))], ChunkingSettings(10, 0), WORDS)

    assert chunk_words(chunks) == [words("w", 10).split(), words("w", 10, start=11).split()]


# ------------------------------------------- properties that must always hold


LONG_PAGES = [
    page(1, f"{words('a', 7)}. {words('b', 13)}.\n\n{words('c', 3)}"),
    page(2, "   "),
    page(3, f"{words('d', 30)}\n{words('e', 4)}. {words('f', 9)}?"),
]


def test_every_chunk_is_within_the_limit_and_not_empty() -> None:
    chunks = chunk_pages(LONG_PAGES, SMALL, WORDS)

    assert chunks
    assert all(0 < c.token_count <= 10 and c.content.strip() for c in chunks)
    assert all(c.token_count == WORDS.count(c.content) for c in chunks)


def test_no_text_is_lost_and_order_is_kept() -> None:
    chunks = chunk_pages(LONG_PAGES, SMALL, WORDS)

    expected = [w for p in LONG_PAGES for w in p.text.split()]
    seen: list[str] = []
    for chunk in chunks:
        for w in chunk.content.split():
            if not seen or expected.index(w) > expected.index(seen[-1]):
                seen.append(w)
    assert seen == expected


def test_every_chunk_adds_new_text() -> None:
    chunks = chunk_pages(LONG_PAGES, SMALL, WORDS)

    for previous, current in pairwise(chunks):
        assert set(current.content.split()) - set(previous.content.split())


def test_same_input_gives_the_same_chunks() -> None:
    assert chunk_pages(LONG_PAGES, SMALL, WORDS) == chunk_pages(LONG_PAGES, SMALL, WORDS)


def test_page_numbers_never_go_backwards() -> None:
    chunks = chunk_pages(LONG_PAGES, SMALL, WORDS)

    for c in chunks:
        assert c.page_start <= c.page_end
    assert [c.page_start for c in chunks] == sorted(c.page_start for c in chunks)


# ------------------------------------------------------------------- settings


@pytest.mark.parametrize(
    ("size", "overlap"),
    [(10, 10), (10, 11), (10, -1), (4, 1)],
)
def test_invalid_settings_are_rejected(size: int, overlap: int) -> None:
    with pytest.raises(ValueError):
        ChunkingSettings(chunk_size=size, chunk_overlap=overlap)


# ------------------------------------------------------------ real tokenizer


def test_real_tokenizer_counts_part_numbers_as_more_tokens_than_words() -> None:
    """Q6 from the lesson: part numbers cost more tokens than plain English.

    Needs the cl100k_base data file (downloaded once by tiktoken).
    """
    counter = TiktokenCounter("cl100k_base")
    english = "The rivets must be spaced evenly along the seam."
    parts = "MS20470AD4-5 AN3-5A NAS1149F0363P"

    assert len(english) / counter.count(english) > len(parts) / counter.count(parts)
    # Special-token text in a document is counted as ordinary text, not rejected.
    assert counter.count("<|endoftext|>") > 0
