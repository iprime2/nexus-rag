"""Request and response models for ``POST /v1/query`` (W5, api-specification §4).

W5 builds ``question`` and ``retrieval.top_k``. The specification's other
fields exist here only to be **refused** with a clear 422 when sent: an
ignored filter would return answers from documents the caller excluded.
Fields that appear in no version of the spec are rejected by pydantic.
"""

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.generation.service import MAX_QUESTION_CHARS, Answer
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


class UsageView(BaseModel):
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None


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
            citations=[
                CitationView(
                    source_id=c.source_id,
                    document_id=c.document_id,
                    version_id=c.version_id,
                    title=c.title,
                    pages=(c.page_start, c.page_end),
                    chunk_ids=list(c.chunk_ids),
                )
                for c in result.citations
            ],
            uncited=result.uncited,
            invalid_citations_removed=result.invalid_citations_removed,
            usage=None
            if result.usage is None
            else UsageView(
                provider=result.usage.provider,
                model=result.usage.model,
                input_tokens=result.usage.input_tokens,
                output_tokens=result.usage.output_tokens,
            ),
            degraded=list(result.degraded),
            timings_ms=result.timings_ms,
        )
