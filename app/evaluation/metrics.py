"""Retrieval metrics (EV, the owner's spec): did search find the page with the answer?

Spec: docs/specs/ev-retrieval-metrics.md. Pure functions: no database, network or model.
They score one question; ``mean`` turns the scores into recall@k and MRR.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass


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


def recall_at_k(
    needed: Collection[Page], results: Sequence[RetrievedPages], *, k: int = 5
) -> float:
    """Share of the needed pages found in the first ``k`` results; their position is ignored."""
    _check(needed, k)
    pages = set(needed)
    found = sum(any(result.holds(page) for result in results[:k]) for page in pages)
    return found / len(pages)


def reciprocal_rank(
    needed: Collection[Page], results: Sequence[RetrievedPages], *, k: int = 5
) -> float:
    """1 / position of the first of the ``k`` results that holds a needed page, or 0."""
    _check(needed, k)
    for position, result in enumerate(results[:k], start=1):
        if any(result.holds(page) for page in needed):
            return 1 / position
    return 0.0


def mean(scores: Sequence[float]) -> float:
    if not scores:
        raise ValueError("cannot average over zero questions")
    return sum(scores) / len(scores)


def _check(needed: Collection[Page], k: int) -> None:
    if not needed:
        # Rule 6: unanswerable questions are scored on refusal, not here.
        raise ValueError("a question needs at least one needed page")
    if k < 1:
        raise ValueError(f"k must be at least 1, got {k}")
