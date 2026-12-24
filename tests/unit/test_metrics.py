"""Retrieval metrics: the test table of docs/specs/ev-retrieval-metrics.md §4."""

import pytest

from app.evaluation.metrics import Page, RetrievedPages, mean, recall_at_k, reciprocal_rank

NEEDED = Page("AC 43-9D", 9)


def hit(doc_id: str = "AC 43-9D", start: int = 9, end: int | None = None) -> RetrievedPages:
    return RetrievedPages(doc_id, start, start if end is None else end)


def results(*hit_positions: int, total: int = 5) -> list[RetrievedPages]:
    """`total` results; the needed page sits at the given positions, page 1 elsewhere."""
    return [hit() if i in hit_positions else hit(start=1) for i in range(1, total + 1)]


@pytest.mark.parametrize(
    ("needed", "found", "recall", "rank"),
    [
        pytest.param([NEEDED], results(1), 1, 1, id="1-position-1"),
        pytest.param([NEEDED], results(3), 1, 1 / 3, id="2-position-3"),
        pytest.param([NEEDED], results(4), 1, 0.25, id="3-position-4"),
        pytest.param([NEEDED], results(), 0, 0, id="4-not-found"),
        pytest.param([NEEDED], results(2, 4), 1, 0.5, id="5-same-page-twice"),
        pytest.param([NEEDED], results(6, total=6), 0, 0, id="6-just-outside-k"),
        pytest.param([Page("AC 43-9D", 449)], [hit(start=448, end=450)], 1, 1, id="7-page-range"),
        pytest.param([NEEDED], [hit(doc_id="AC 43-9C")], 0, 0, id="8-cancelled-document"),
        pytest.param(
            [Page("AC 43-9D", 3), NEEDED],
            [hit(start=1), hit(start=3)],
            0.5,
            0.5,
            id="9-one-of-two-pages",
        ),
        pytest.param([NEEDED], [], 0, 0, id="10-no-results"),
    ],
)
def test_one_question(
    needed: list[Page], found: list[RetrievedPages], recall: float, rank: float
) -> None:
    assert recall_at_k(needed, found, k=5) == pytest.approx(recall)
    assert reciprocal_rank(needed, found, k=5) == pytest.approx(rank)


def test_11_a_question_without_needed_pages_is_a_caller_bug() -> None:
    with pytest.raises(ValueError, match="needed page"):
        recall_at_k([], results(1))
    with pytest.raises(ValueError, match="needed page"):
        reciprocal_rank([], results(1))


def test_12_averages_over_three_questions() -> None:
    runs = [results(1), results(4), results()]
    assert mean([recall_at_k([NEEDED], r) for r in runs]) == pytest.approx(2 / 3)
    assert mean([reciprocal_rank([NEEDED], r) for r in runs]) == pytest.approx(1.25 / 3)


def test_an_average_over_nothing_is_an_error_not_zero() -> None:
    with pytest.raises(ValueError, match="zero questions"):
        mean([])


def test_the_same_needed_page_listed_twice_counts_once() -> None:
    # Two quotes from one page: finding one page must not become 1 of 2, or 2 of 2 by luck.
    assert recall_at_k([NEEDED, NEEDED, Page("AC 43-9D", 3)], results(1)) == pytest.approx(0.5)


def test_k_below_one_is_rejected() -> None:
    with pytest.raises(ValueError, match="k must be"):
        recall_at_k([NEEDED], results(1), k=0)
    with pytest.raises(ValueError, match="k must be"):
        reciprocal_rank([NEEDED], results(1), k=0)
