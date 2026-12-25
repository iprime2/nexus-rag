"""From outcomes to the scores of docs/evaluation-plan.md §3 (EV S3).

A question that ended in an error is left out of every answer score and
counted separately: an outage is neither a refusal nor a wrong answer.
"""

import math
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from app.evaluation.metrics import Page, mean, recall_at_k, reciprocal_rank
from app.evaluation.runner import Outcome


@dataclass(frozen=True, slots=True)
class Share:
    count: int
    of: int

    def __str__(self) -> str:
        # Always with the counts: "75%" of 4 questions is not "75%" of 400.
        if self.of == 0:
            return "not measured"
        return f"{self.count} of {self.of} ({self.count / self.of:.0%})"


@dataclass(frozen=True, slots=True)
class Scores:
    k: int
    searched: int  # answerable questions whose search ran: recall and MRR average over these
    recall: float | None
    mrr: float | None
    wrong_refusals: Share  # answerable questions refused (lower is better)
    right_refusals: Share  # unanswerable questions refused
    citations_correct: Share  # answers that cite a needed page
    cancelled_avoided: Share  # superseded answers that cite no cancelled document
    errors: int
    latency_p50_ms: int | None
    latency_p95_ms: int | None


def needed_pages(outcome: Outcome) -> list[Page]:
    return [Page(e.doc_id, e.page) for e in outcome.question.evidence]


def cites_needed_page(outcome: Outcome) -> bool:
    return any(cited.holds(page) for cited in outcome.cited for page in needed_pages(outcome))


def score(outcomes: Sequence[Outcome], cancelled: Collection[str], *, k: int) -> Scores:
    recalls: list[float] = []
    ranks: list[float] = []
    for o in outcomes:
        if o.question.answerable and o.retrieved is not None:
            pages = [r.pages for r in o.retrieved]
            recalls.append(recall_at_k(needed_pages(o), pages, k=k))
            ranks.append(reciprocal_rank(needed_pages(o), pages, k=k))

    finished = [(o, o.answer) for o in outcomes if o.answer is not None]
    answerable = [(o, a) for o, a in finished if o.question.answerable]
    unanswerable = [a for o, a in finished if not o.question.answerable]
    answered = [o for o, a in answerable if not a.insufficient_evidence]
    superseded = [o for o in answered if o.question.type == "superseded"]
    times = sorted(a.timings_ms["total"] for _, a in finished)

    return Scores(
        k=k,
        searched=len(recalls),
        recall=mean(recalls) if recalls else None,
        mrr=mean(ranks) if ranks else None,
        wrong_refusals=Share(len(answerable) - len(answered), len(answerable)),
        right_refusals=Share(sum(a.insufficient_evidence for a in unanswerable), len(unanswerable)),
        citations_correct=Share(sum(cites_needed_page(o) for o in answered), len(answered)),
        cancelled_avoided=Share(
            sum(all(c.doc_id not in cancelled for c in o.cited) for o in superseded),
            len(superseded),
        ),
        errors=sum(o.error is not None for o in outcomes),
        latency_p50_ms=_percentile(times, 50),
        latency_p95_ms=_percentile(times, 95),
    )


def _percentile(ordered: Sequence[int], percent: int) -> int | None:
    """Nearest rank: always a time that was really measured, never an interpolation."""
    if not ordered:
        return None
    return ordered[math.ceil(percent / 100 * len(ordered)) - 1]
