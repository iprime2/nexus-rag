"""Retrieval metrics (EV and SR, the owner's specs): did search find the answer?

Specs: docs/specs/ev-retrieval-metrics.md (by page) and docs/specs/sr-sentence-recall.md
(by sentence). A page is split over several passages, so the right page can be found
without the sentence that answers the question; the model sees only the passage.

Pure functions: no database, network or model. They score one question, by page or by
sentence depending on what they are given; ``mean`` turns the scores into recall@k and MRR.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Page:
    """A page that holds the answer (golden-set evidence)."""

    doc_id: str
    page: int


@dataclass(frozen=True, slots=True)
class RetrievedPages:
    """The pages one search result covers."""

    doc_id: str
    page_start: int
    page_end: int

    def holds(self, needed: Page) -> bool:
        # Rules 4 and 5: same document, and the page lies inside the result's range.
        return self.doc_id == needed.doc_id and self.page_start <= needed.page <= self.page_end


@dataclass(frozen=True, slots=True)
class Quote:
    """The sentence that holds the answer (golden-set evidence)."""

    doc_id: str
    text: str

    def __post_init__(self) -> None:
        # SR rule 6: an empty text is inside every passage, so it would always be "found".
        if not letters_and_digits(self.text):
            raise ValueError(f"the quote {self.text!r} has no letters or digits")


@dataclass(frozen=True, slots=True)
class RetrievedText:
    """The text of one search result."""

    doc_id: str
    text: str

    def holds(self, needed: Quote) -> bool:
        # SR rules 1 and 2: same document, and the whole sentence in this one passage.
        return self.doc_id == needed.doc_id and letters_and_digits(
            needed.text
        ) in letters_and_digits(self.text)


def letters_and_digits(text: str) -> str:
    """SR rule 3: text from a PDF has line breaks and split words ("Re le ase") that the
    quote doesn't have, so only letters and digits are compared, in lower case."""
    return "".join(c for c in text.casefold() if c.isalnum())


class _Result[Needed](Protocol):
    def holds(self, needed: Needed, /) -> bool: ...


def recall_at_k[Needed](
    needed: Collection[Needed], results: Sequence[_Result[Needed]], *, k: int = 5
) -> float:
    """Share of the needed pages or quotes found in the first ``k`` results; their
    position is ignored."""
    _check(needed, k)
    wanted = set(needed)
    found = sum(any(result.holds(item) for result in results[:k]) for item in wanted)
    return found / len(wanted)


def reciprocal_rank[Needed](
    needed: Collection[Needed], results: Sequence[_Result[Needed]], *, k: int = 5
) -> float:
    """1 / position of the first of the ``k`` results that holds a needed page or quote, or 0."""
    _check(needed, k)
    for position, result in enumerate(results[:k], start=1):
        if any(result.holds(item) for item in needed):
            return 1 / position
    return 0.0


def mean(scores: Sequence[float]) -> float:
    if not scores:
        raise ValueError("cannot average over zero questions")
    return sum(scores) / len(scores)


def _check(needed: Collection[object], k: int) -> None:
    if not needed:
        # Rule 6: unanswerable questions are scored on refusal, not here.
        raise ValueError("a question needs at least one needed page or quote")
    if k < 1:
        raise ValueError(f"k must be at least 1, got {k}")
