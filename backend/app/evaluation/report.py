"""One evaluation run as Markdown (docs/evaluation-plan.md §4)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from app.evaluation.metrics import RetrievedPages
from app.evaluation.runner import Outcome
from app.evaluation.scores import (
    Scores,
    SearchScores,
    cites_needed_page,
    needed_pages,
    page_rank,
    sentence_rank,
)


@dataclass(frozen=True, slots=True)
class RunInfo:
    label: str
    day: date
    split: str
    commit: str
    golden_set_commit: str
    settings: Mapping[str, str]


def render(info: RunInfo, scores: Scores, outcomes: Sequence[Outcome]) -> str:
    lines = [f"# Evaluation {info.day}: {info.label}", ""]
    if scores.errors:
        lines += [
            f"**INCOMPLETE: {scores.errors} of {len(outcomes)} questions ended in an error.** "
            "They are left out of the answer scores. Don't quote or compare this run.",
            "",
        ]
    lines += [
        f"{len(outcomes)} questions from the `{info.split}` set. They were written by an LLM and "
        "checked by a person, so the scores can look better than real use.",
        "",
        "## Scores",
        "",
        "| Score | Result | Better |",
        "|---|---|---|",
        *_search_rows("sentence", scores.by_sentence, scores.k),
        *_search_rows("page", scores.by_page, scores.k),
        f"| Answers that cite a needed page | {scores.citations_correct} | higher |",
        f"| Unanswerable questions refused | {scores.right_refusals} | higher |",
        f"| Answerable questions refused | {scores.wrong_refusals} | lower |",
        "| Superseded answers citing no cancelled document "
        f"| {scores.cancelled_avoided} | higher |",
        f"| Time per question, p50 / p95 | {_ms(scores.latency_p50_ms)} / "
        f"{_ms(scores.latency_p95_ms)} | lower |",
        "",
        f"Recall and MRR average over {scores.searched} answerable questions. By sentence: a "
        "passage held the sentence with the answer, so the model saw it. By page: a passage came "
        "from its page. Reports before 2026-12-26 have the page scores only.",
        "",
        "## What ran",
        "",
        "| Setting | Value |",
        "|---|---|",
        f"| code commit | {info.commit} |",
        f"| golden set commit | {info.golden_set_commit} |",
        *(f"| {_cell(name)} | {_cell(value)} |" for name, value in info.settings.items()),
        "",
        "## Questions",
        "",
        "| Id | Type | Sentence at | Page at | Best score | Result |",
        "|---|---|---|---|---|---|",
        *(_row(o, scores.k) for o in outcomes),
        "",
        "## Answers, for grading by hand",
        "",
    ]
    for o in outcomes:
        given = o.answer.answer if o.answer else f"(error: {o.error})"
        needed = [RetrievedPages(p.doc_id, p.page, p.page) for p in needed_pages(o)]
        lines += [
            f"### {o.question.id}: {_cell(o.question.question)}",
            "",
            f"- **Expected:** {_cell(o.question.expected_answer or 'a refusal')}",
            f"- **Given:** {_cell(given)}",
            f"- **Needed:** {_list(needed)}",
            f"- **Cited:** {_list(o.cited)}",
            f"- **Found:** {_list([r.pages for r in o.retrieved or ()])}",
            "",
        ]
    return "\n".join(lines)


def _row(o: Outcome, k: int) -> str:
    sentence = page = "-"
    if o.question.answerable and o.retrieved is not None:
        sentence, page = _position(sentence_rank(o, k)), _position(page_rank(o, k))
    best = f"{o.retrieved[0].score:.3f}" if o.retrieved else "-"
    return f"| {o.question.id} | {o.question.type} | {sentence} | {page} | {best} | {_result(o)} |"


def _position(rank: float) -> str:
    return str(round(1 / rank)) if rank else "not found"


def _result(o: Outcome) -> str:
    if o.answer is None:
        return f"error {o.error}"
    if o.answer.insufficient_evidence:
        # No usage: the score limit stopped it and the model was never called.
        by = "score limit" if o.answer.usage is None else "model"
        return f"{'WRONGLY refused' if o.question.answerable else 'refused'} ({by})"
    if not o.question.answerable:
        return "ANSWERED, should refuse"
    return "cites a needed page" if cites_needed_page(o) else "cites NO needed page"


def _list(pages: Sequence[RetrievedPages]) -> str:
    return (
        "; ".join(
            f"{_cell(p.doc_id)} p. {p.page_start}"
            + (f"-{p.page_end}" if p.page_end != p.page_start else "")
            for p in pages
        )
        or "none"
    )


def _cell(text: str) -> str:
    """One line, no table breaks: model text must not be able to change the layout."""
    return " ".join(text.split()).replace("|", "\\|")


def _search_rows(kind: str, scores: SearchScores | None, k: int) -> list[str]:
    recall, mrr = (
        ("not measured", "not measured")
        if scores is None
        else (f"{scores.recall:.2f}", f"{scores.mrr:.2f}")
    )
    return [
        f"| Recall@{k} by {kind} | {recall} | higher |",
        f"| MRR by {kind} | {mrr} | higher |",
    ]


def _ms(value: int | None) -> str:
    return "not measured" if value is None else f"{value / 1000:.1f} s"
