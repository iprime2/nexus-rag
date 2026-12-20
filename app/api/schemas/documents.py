"""Response models for ``/v1/documents`` (H1)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.db.models import Document, DocumentVersion


class VersionView(BaseModel):
    id: uuid.UUID
    status: str
    original_filename: str
    mime_type: str
    size_bytes: int
    page_count: int | None
    created_at: datetime


class DocumentView(BaseModel):
    id: uuid.UUID
    title: str | None
    created_at: datetime
    version: VersionView

    @classmethod
    def build(cls, document: Document, version: DocumentVersion) -> "DocumentView":
        return cls(
            id=document.id,
            title=document.title,
            created_at=document.created_at,
            version=VersionView(
                id=version.id,
                status=version.status,
                original_filename=version.original_filename,
                mime_type=version.mime_type,
                size_bytes=version.size_bytes,
                page_count=version.page_count,
                created_at=version.created_at,
            ),
        )


class UploadResponse(BaseModel):
    # "created" → 201; "duplicate" → 200 with the existing document (decision U3).
    outcome: Literal["created", "duplicate"]
    # The type read from the file's bytes, which decides the parser (decision U2).
    detected_type: str
    document: DocumentView
