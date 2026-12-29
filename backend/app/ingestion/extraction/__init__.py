"""Extract → clean → guard (docs/ingestion-workflow.md §1, ADR-0012)."""

from app.ingestion.extraction.models import ExtractedDocument, ExtractionError, PageText
from app.ingestion.extraction.pipeline import (
    MIME_TYPES_BY_SUFFIX,
    SUPPORTED_MIME_TYPES,
    extract_document,
)

__all__ = [
    "MIME_TYPES_BY_SUFFIX",
    "SUPPORTED_MIME_TYPES",
    "ExtractedDocument",
    "ExtractionError",
    "PageText",
    "extract_document",
]
