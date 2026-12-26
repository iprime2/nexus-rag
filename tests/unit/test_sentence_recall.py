"""Recall and rank by sentence: the test table of docs/specs/sr-sentence-recall.md §4."""

import pytest

from app.evaluation.metrics import (
    Page,
    Quote,
    RetrievedPages,
    RetrievedText,
    recall_at_k,
    reciprocal_rank,
)

NEW, OLD = "AC 120-16G", "AC 120-16E"
DAILY = Quote(NEW, "Check the oil level daily")


def passage(text: str, doc_id: str = NEW) -> RetrievedText:
    return RetrievedText(doc_id, text)


YES = passage("First: check the oil level daily. Then sign the log.")
NO = passage("Sign the log.")


@pytest.mark.parametrize(
    ("needed", "found", "recall", "rank"),
    [
        pytest.param([DAILY], [NO, NO, YES], 1, 1 / 3, id="1-position-3"),
        pytest.param([DAILY], [NO, NO, NO, NO, NO, YES], 0, 0, id="2-just-outside-k"),
        pytest.param([DAILY], [NO, passage(YES.text, OLD)], 0, 0, id="3-cancelled-document"),
        pytest.param([DAILY], [passage("Check the oil\nlevel dai ly.")], 1, 1, id="4-pdf-spacing"),
        pytest.param([DAILY], [passage("Check the oil level weekly.")], 0, 0, id="5-other-word"),
        pytest.param(
            [DAILY], [passage("Check the oil"), passage("level daily")], 0, 0, id="6-cut-in-two"
        ),
        pytest.param([DAILY], [NO, YES, NO, YES], 1, 0.5, id="7-in-two-passages"),
        pytest.param([DAILY, Quote(NEW, "Drain the tank")], [YES], 0.5, 1, id="8-one-of-two"),
    ],
)
def test_one_question(
    needed: list[Quote], found: list[RetrievedText], recall: float, rank: float
) -> None:
    assert recall_at_k(needed, found, k=5) == pytest.approx(recall)
    assert reciprocal_rank(needed, found, k=5) == pytest.approx(rank)


def test_2_the_page_score_says_found_where_the_sentence_score_says_no() -> None:
    top_of_page, bottom_of_page = passage("Page 37, top."), YES
    texts = [top_of_page, NO, NO, NO, NO, bottom_of_page]
    pages = [RetrievedPages(NEW, page, page) for page in (37, 1, 2, 3, 4, 37)]

    assert recall_at_k([Page(NEW, 37)], pages, k=5) == 1
    assert recall_at_k([DAILY], texts, k=5) == 0


@pytest.mark.parametrize("text", ["--", " \n", ""])
def test_9_a_sentence_without_letters_or_digits_is_rejected(text: str) -> None:
    # Cleaned, it is empty, and an empty text is inside every passage: always "found".
    with pytest.raises(ValueError, match="no letters or digits"):
        Quote(NEW, text)


def test_letters_outside_english_count_too() -> None:
    assert passage("Das Öl täg lich prüfen.").holds(Quote(NEW, "öl täglich prüfen"))
    assert not passage("Das Öl prüfen.").holds(Quote(NEW, "öl täglich prüfen"))
