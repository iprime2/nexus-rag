"""Prompt assembly (W5 spec Part A, docs/specs/w5-cited-answers.md §2).

Flow: gate → deduplicate → merge neighbours → order → token budget → label.
Pure: no I/O, so every rule is unit-tested without a database or an LLM.
"""

import hashlib
import html
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from app.generation.models import (
    AssembledPrompt,
    AssemblySettings,
    InsufficientEvidence,
    SourceRef,
)
from app.ingestion.chunking.tokenizer import TokenCounter
from app.llm.prompts import SYSTEM_PROMPT
from app.retrieval.models import SearchResult

__all__ = ["AssemblySettings", "assemble"]

# An overlap shorter than this is treated as a coincidence ("…s" / "s…"), not
# the chunker's overlap: removing it would delete real text. The chunker's
# overlap is whole words, up to chunk_overlap tokens, so it is far longer.
MIN_OVERLAP_CHARS = 16

_SOURCE_TAG = re.compile(r"<(/?)source", re.IGNORECASE)


@dataclass(slots=True)
class _Passage:
    results: list[SearchResult] = field(default_factory=list)
    text: str = ""
    tokens: int = 0

    @property
    def score(self) -> float:
        return max(r.score for r in self.results)  # A4: the best of its chunks


def assemble(
    question: str,
    results: Sequence[SearchResult],
    *,
    settings: AssemblySettings,
    counter: TokenCounter,
) -> AssembledPrompt | InsufficientEvidence:
    # Step 1, the evidence gate (A2): below τ the LLM is never called.
    if not results:
        return InsufficientEvidence(reason="no_results", best_score=None)
    best = max(r.score for r in results)
    if best < settings.evidence_threshold:
        return InsufficientEvidence(reason="below_threshold", best_score=best)

    unique = _deduplicate(results)
    passages = _merge_neighbours(unique, settings.context_token_budget, counter)
    # Step 4: best first; ties broken by position so the same input gives the same prompt.
    passages.sort(
        key=lambda p: (-p.score, str(p.results[0].document_version_id), p.results[0].chunk_index)
    )

    # Step 5, the token budget (A5): whole passages only; skip one that
    # doesn't fit and try the next, which may be shorter.
    used: list[_Passage] = []
    total = 0
    for passage in passages:
        if total + passage.tokens <= settings.context_token_budget:
            used.append(passage)
            total += passage.tokens
    dropped = len(passages) - len(used)

    # Step 6, labels (A6): S1 = best, no gaps, dropped passages get no number.
    sources: dict[str, SourceRef] = {}
    blocks: list[str] = []
    for number, passage in enumerate(used, start=1):
        ref = _source_ref(f"S{number}", passage)
        sources[ref.source_id] = ref
        blocks.append(_render(ref))

    user_message = "Sources:\n\n" + "\n\n".join(blocks) + f"\n\nQuestion: {_neutralise(question)}"
    return AssembledPrompt(
        system_prompt=SYSTEM_PROMPT,
        user_message=user_message,
        sources=MappingProxyType(sources),
        passages_used=len(used),
        passages_dropped=dropped,
        context_tokens=total,
    )


def _deduplicate(results: Sequence[SearchResult]) -> list[SearchResult]:
    """Step 2 (A3): the same text twice keeps the higher score.

    Chunks have no stored hash, so the hash is computed here from the text.
    """
    kept: dict[str, SearchResult] = {}
    for r in sorted(results, key=lambda r: -r.score):
        kept.setdefault(hashlib.sha256(r.content.encode()).hexdigest(), r)
    return list(kept.values())


def _merge_neighbours(
    results: list[SearchResult], budget: int, counter: TokenCounter
) -> list[_Passage]:
    """Step 3 (A4): consecutive chunks of one version become one passage.

    Merging stops before a passage would exceed the budget, so the best
    passage always fits (with the startup rule budget ≥ chunk size).
    """
    by_version: dict[object, list[SearchResult]] = {}
    for r in results:
        by_version.setdefault(r.document_version_id, []).append(r)

    passages: list[_Passage] = []
    for group in by_version.values():
        group.sort(key=lambda r: r.chunk_index)
        current: _Passage | None = None
        for r in group:
            if current is not None and r.chunk_index == current.results[-1].chunk_index + 1:
                text = _join(current.text, r.content)
                tokens = counter.count(text)
                if tokens <= budget:
                    current.results.append(r)
                    current.text, current.tokens = text, tokens
                    continue
            current = _Passage(results=[r], text=r.content, tokens=counter.count(r.content))
            passages.append(current)
    return passages


def _join(left: str, right: str) -> str:
    """Join two neighbours, keeping the overlap once; never lose text."""
    for size in range(min(len(left), len(right)), MIN_OVERLAP_CHARS - 1, -1):
        if left.endswith(right[:size]):
            return left + right[size:]
    return f"{left}\n\n{right}"


def _source_ref(source_id: str, passage: _Passage) -> SourceRef:
    first = passage.results[0]
    return SourceRef(
        source_id=source_id,
        document_id=first.document_id,
        version_id=first.document_version_id,
        chunk_ids=tuple(r.chunk_id for r in passage.results),
        title=first.title,
        page_start=min(r.page_start for r in passage.results),
        page_end=max(r.page_end for r in passage.results),
        text=passage.text,
    )


def _render(ref: SourceRef) -> str:
    pages = (
        str(ref.page_start)
        if ref.page_start == ref.page_end
        else f"{ref.page_start}-{ref.page_end}"
    )
    title = html.escape(ref.title or "Untitled", quote=True)
    # Only title and pages: internal IDs never reach the model (CA1, Q24).
    opening = f'<source id="{ref.source_id}" title="{title}" pages="{pages}">'
    return f"{opening}\n{_neutralise(ref.text)}\n</source>"


def _neutralise(text: str) -> str:
    """Stop text from opening or closing a source tag (prompt injection, A6)."""
    return _SOURCE_TAG.sub(r"&lt;\1source", text)
