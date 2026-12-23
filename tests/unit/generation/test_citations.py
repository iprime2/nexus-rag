"""Citation parsing (W5 spec Part B, docs/specs/w5-cited-answers.md §3 and §5)."""

import uuid

from app.generation.citations import parse_citations
from app.generation.models import INSUFFICIENT_EVIDENCE_TEXT, SourceRef


def ref(source_id: str, pages: tuple[int, int] = (1, 1)) -> SourceRef:
    return SourceRef(
        source_id=source_id,
        document_id=uuid.uuid4(),
        version_id=uuid.uuid4(),
        chunk_ids=(uuid.uuid4(), uuid.uuid4()),
        title=f"Doc {source_id}",
        page_start=pages[0],
        page_end=pages[1],
        text=f"text of {source_id}",
    )


SOURCES = {s: ref(s) for s in ("S1", "S2", "S3")}


def ids(answer: str) -> list[str]:
    return [c.source_id for c in parse_citations(answer, SOURCES).citations]


# Case 1: an unknown ID is dropped and counted; the valid one stays.
def test_unknown_id_is_dropped_and_counted() -> None:
    out = parse_citations("Inspect [S2][S9].", SOURCES)

    assert [c.source_id for c in out.citations] == ["S2"]
    assert out.invalid_citations_removed == 1
    assert out.uncited is False
    assert out.answer == "Inspect [S2]."


# Case 2: each source once, in order of first appearance; the comma form counts.
def test_sources_are_listed_once_in_order_of_first_appearance() -> None:
    assert ids("A [S3]. B [S1, S2]. C [S3].") == ["S3", "S1", "S2"]


# Case 3: the model's fixed signal means "the sources don't answer this".
def test_insufficient_evidence_signal() -> None:
    out = parse_citations("  INSUFFICIENT_EVIDENCE\n", SOURCES)

    assert out.insufficient_evidence is True
    assert out.citations == ()
    assert out.uncited is False
    assert out.answer == INSUFFICIENT_EVIDENCE_TEXT


def test_the_signal_inside_a_longer_answer_is_not_the_signal() -> None:
    out = parse_citations("INSUFFICIENT_EVIDENCE, but inspect daily.", SOURCES)
    assert (out.insufficient_evidence, out.uncited) == (False, True)


# Case 4: facts without any citation are flagged, not hidden.
def test_an_answer_without_citations_is_flagged_uncited() -> None:
    out = parse_citations("Inspect every 50 hours.", SOURCES)
    assert (out.citations, out.uncited, out.invalid_citations_removed) == ((), True, 0)
    assert out.answer == "Inspect every 50 hours."


# Case 5: only invalid markers leaves nothing valid: flagged, and the marker removed.
def test_only_invalid_markers_is_uncited() -> None:
    out = parse_citations("Rule [S9].", SOURCES)
    assert (out.citations, out.invalid_citations_removed, out.uncited) == ((), 1, True)
    assert out.answer == "Rule."


# Case 6: forms outside B2 are plain text, not markers (and not counted as invalid).
def test_other_forms_are_not_markers() -> None:
    out = parse_citations("[s1] [S01] [S0] [S1;S2] [S1 S2]", SOURCES)
    assert (out.citations, out.invalid_citations_removed, out.uncited) == ((), 0, True)
    assert out.answer == "[s1] [S01] [S0] [S1;S2] [S1 S2]"


def test_comma_form_with_and_without_a_space() -> None:
    assert ids("X [S1,S2] Y [S3, S1]") == ["S1", "S2", "S3"]


def test_an_invalid_id_inside_a_group_is_removed_from_the_group() -> None:
    out = parse_citations("Inspect daily [S9, S1].", SOURCES)
    assert out.answer == "Inspect daily [S1]."
    assert out.invalid_citations_removed == 1


def test_each_invalid_occurrence_is_counted() -> None:
    assert parse_citations("A [S9]. B [S9]. C [S1].", SOURCES).invalid_citations_removed == 2


def test_a_citation_resolves_only_through_the_source_map() -> None:
    sources = {"S1": ref("S1", pages=(4, 5))}
    (citation,) = parse_citations("Rule [S1].", sources).citations

    expected = sources["S1"]
    assert citation.document_id == expected.document_id
    assert citation.version_id == expected.version_id
    assert citation.chunk_ids == expected.chunk_ids
    assert (citation.title, citation.page_start, citation.page_end) == ("Doc S1", 4, 5)


def test_an_empty_answer_is_uncited() -> None:
    out = parse_citations("", SOURCES)
    assert (out.insufficient_evidence, out.uncited) == (False, True)
