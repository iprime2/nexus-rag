"""Request and response models for ``POST /v1/query`` (W5, api-specification §4).

W5 builds ``question`` and ``retrieval.top_k``. The specification's other
fields exist here only to be **refused** with a clear 422 when sent: an
ignored filter would return answers from documents the caller excluded.
Fields that appear in no version of the spec are rejected by pydantic.
"""

import uuid
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.generation.models import Citation, SourceRef
from app.generation.service import MAX_QUESTION_CHARS, Answer, Usage
from app.retrieval.models import MAX_TOP_K


class RetrievalOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    top_k: int = Field(default=5, ge=1, le=MAX_TOP_K)
    use_reranker: bool | None = None  # spec field, not built yet (H4)


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    retrieval: RetrievalOptions = Field(default_factory=RetrievalOptions)
    # Spec fields that later steps build; refused until then.
    conversation_id: str | None = None
    filters: dict[str, Any] | None = None
    generation: dict[str, Any] | None = None

    def unsupported_fields(self) -> list[str]:
        sent = [
            name
            for name in ("conversation_id", "filters", "generation")
            if getattr(self, name) is not None
        ]
        if self.retrieval.use_reranker is not None:
            sent.append("retrieval.use_reranker")
        return sent


class CitationView(BaseModel):
    source_id: str
    document_id: uuid.UUID
    version_id: uuid.UUID
    title: str | None
    pages: tuple[int, int]
    chunk_ids: list[uuid.UUID]

    @classmethod
    def build(cls, citation: Citation) -> "CitationView":
        return cls(
            source_id=citation.source_id,
            document_id=citation.document_id,
            version_id=citation.version_id,
            title=citation.title,
            pages=(citation.page_start, citation.page_end),
            chunk_ids=list(citation.chunk_ids),
        )


class UsageView(BaseModel):
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None

    @classmethod
    def build(cls, usage: Usage | None) -> "UsageView | None":
        if usage is None:
            return None
        return cls(
            provider=usage.provider,
            model=usage.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
        )


class QueryResponse(BaseModel):
    answer: str
    insufficient_evidence: bool
    citations: list[CitationView]
    # Not in the first draft of the spec: what the citation check found (CA1).
    uncited: bool
    invalid_citations_removed: int
    usage: UsageView | None  # null: the evidence gate answered, no model was called
    degraded: list[str]
    timings_ms: dict[str, int]

    @classmethod
    def build(cls, result: Answer) -> "QueryResponse":
        return cls(
            answer=result.answer,
            insufficient_evidence=result.insufficient_evidence,
            citations=[CitationView.build(c) for c in result.citations],
            uncited=result.uncited,
            invalid_citations_removed=result.invalid_citations_removed,
            usage=UsageView.build(result.usage),
            degraded=list(result.degraded),
            timings_ms=result.timings_ms,
        )


# --- SSE event payloads (api-specification §4, W5b) ---------------------------


class MetaEvent(BaseModel):
    request_id: str | None  # conversation_id and message_id come with conversations


class SourceView(BaseModel):
    source_id: str
    document_id: uuid.UUID
    title: str | None
    pages: tuple[int, int]


class SourcesEvent(BaseModel):
    sources: list[SourceView]

    @classmethod
    def build(cls, sources: Iterable[SourceRef]) -> "SourcesEvent":
        return cls(
            sources=[
                SourceView(
                    source_id=s.source_id,
                    document_id=s.document_id,
                    title=s.title,
                    pages=(s.page_start, s.page_end),
                )
                for s in sources
            ]
        )


class TokenEvent(BaseModel):
    text: str


class CitationsEvent(BaseModel):
    citations: list[CitationView]
    insufficient_evidence: bool
    uncited: bool
    invalid_citations_removed: int


class DoneEvent(BaseModel):
    usage: UsageView | None
    degraded: list[str]  # known only now: a fallback model or a cut-off answer
    timings_ms: dict[str, int]
