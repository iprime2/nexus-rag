"""Types for cited answers (W5 spec §2-3)."""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

# What the user reads when there is no answer in the documents (spec A2, B5).
INSUFFICIENT_EVIDENCE_TEXT = (
    "The available documents don't contain enough information to answer this question."
)


@dataclass(frozen=True, slots=True)
class AssemblySettings:
    """Spec §2: the context budget (tokens of passage text) and τ."""

    context_token_budget: int = 6000
    evidence_threshold: float = 0.30

    def __post_init__(self) -> None:
        if self.context_token_budget < 1:
            raise ValueError("context_token_budget must be at least 1")
        if not 0.0 <= self.evidence_threshold <= 1.0:
            raise ValueError("evidence_threshold must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class SourceRef:
    """One entry of the private source map: what ``S#`` really points to (A6).

    Never sent to the model; the citation parser resolves ``[S#]`` through it.
    """

    source_id: str
    document_id: uuid.UUID
    version_id: uuid.UUID
    chunk_ids: tuple[uuid.UUID, ...]
    title: str | None
    page_start: int
    page_end: int
    text: str


@dataclass(frozen=True, slots=True)
class AssembledPrompt:
    """Part A's output: messages for the LLM, the private map, and bookkeeping for the trace."""

    system_prompt: str
    user_message: str
    sources: Mapping[str, SourceRef]  # "S1" → … in label order
    passages_used: int
    passages_dropped: int
    context_tokens: int


@dataclass(frozen=True, slots=True)
class InsufficientEvidence:
    """The evidence gate stopped the request: the LLM is not called (A2)."""

    reason: Literal["no_results", "below_threshold"]
    best_score: float | None


@dataclass(frozen=True, slots=True)
class Citation:
    """A resolved ``[S#]``: what the user sees as the source (spec B4)."""

    source_id: str
    document_id: uuid.UUID
    version_id: uuid.UUID
    chunk_ids: tuple[uuid.UUID, ...]
    title: str | None
    page_start: int
    page_end: int


@dataclass(frozen=True, slots=True)
class ParsedAnswer:
    """Part B's output (spec §3).

    ``answer`` is the text to return as JSON: invalid markers removed, or the
    fixed message when the model said the sources don't answer the question.
    """

    answer: str
    citations: tuple[Citation, ...]
    invalid_citations_removed: int
    insufficient_evidence: bool
    uncited: bool
