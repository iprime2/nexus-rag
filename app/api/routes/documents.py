"""``POST /v1/documents`` and ``GET /v1/documents/{id}`` (H1, ADR-0015).

Upload flow, cheapest check first:

1. ``Content-Length`` far over the limit → 413 before reading a byte (a hint
   only: it can be missing or wrong, so the stream is counted too).
2. Stream the multipart body: byte limit (413), real type (415), SHA-256,
   temp file. A deadline covers this phase only (slowloris → 408).
3. ``ingest_upload``: duplicate → 200; otherwise parse in a killable child
   process (unreadable → 422, nothing stored), chunk, store, register → 201.

The tenant always comes from the API key (``CurrentTenant``), never from
the request.
"""

import asyncio
import uuid

import structlog
from fastapi import APIRouter, Request, Response, status
from starlette.requests import ClientDisconnect

from app.api.dependencies.auth import CurrentTenant
from app.api.dependencies.db import DbSession
from app.api.errors import ApiError
from app.api.schemas.documents import DocumentView, UploadResponse
from app.core.config import Settings
from app.ingestion.chunking import TiktokenCounter, TokenCounter
from app.ingestion.documents import get_document
from app.ingestion.ingest import ingest_upload
from app.ingestion.upload import FORM_OVERHEAD_BYTES, UploadError, receive_upload

router = APIRouter(prefix="/v1/documents", tags=["documents"])
log = structlog.get_logger(__name__)

_NOT_FOUND = ApiError(status.HTTP_404_NOT_FOUND, "DOCUMENT_NOT_FOUND", "No such document.")


async def _token_counter(request: Request, settings: Settings) -> TokenCounter:
    """Loaded on first use, in a thread: tiktoken reads (or downloads) its data file."""
    counter: TokenCounter | None = getattr(request.app.state, "token_counter", None)
    if counter is None:
        counter = await asyncio.to_thread(TiktokenCounter, settings.tokenizer_encoding)
        request.app.state.token_counter = counter
    return counter


def _reject_declared_oversize(declared: str | None, max_file_bytes: int) -> None:
    if (
        declared is not None
        and declared.isdigit()
        and int(declared) > max_file_bytes + FORM_OVERHEAD_BYTES
    ):
        raise UploadError("FILE_TOO_LARGE", f"The file is larger than {max_file_bytes} bytes.")


def _media_type(value: str) -> str:
    return value.split(";", 1)[0].strip().lower()


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=UploadResponse,
    summary="Upload one PDF or plain-text file (multipart field 'file')",
)
async def upload_document(
    request: Request, response: Response, tenant: CurrentTenant, session: DbSession
) -> UploadResponse:
    settings: Settings = request.app.state.settings
    _reject_declared_oversize(request.headers.get("content-length"), settings.max_upload_bytes)
    counter = await _token_counter(request, settings)

    deadline = asyncio.timeout(settings.upload_deadline_seconds)
    try:
        async with (
            deadline,
            receive_upload(
                request.stream(),
                request.headers.get("content-type"),
                max_file_bytes=settings.max_upload_bytes,
                tmp_dir=settings.upload_tmp_dir,
            ) as upload,
        ):
            deadline.reschedule(None)  # body received: parsing has its own timeout
            claimed = _media_type(upload.claimed_type)
            log.info(
                "upload.received",
                filename=upload.filename,
                bytes=upload.size_bytes,
                detected_type=upload.mime_type,
                claimed_type=upload.claimed_type,
                # Logged, never blocking (decision U2).
                type_mismatch=claimed not in ("", "application/octet-stream", upload.mime_type),
            )
            result = await ingest_upload(
                session,
                request.app.state.s3,
                settings,
                tenant_id=tenant.tenant_id,
                upload=upload,
                extractor=request.app.state.extractor,
                counter=counter,
            )
            await session.commit()
            detected_type = upload.mime_type
    except TimeoutError:
        if deadline.expired():
            raise UploadError(
                "UPLOAD_TIMEOUT",
                f"The upload took longer than {settings.upload_deadline_seconds:g} s.",
            ) from None
        raise
    except ClientDisconnect:
        log.info("upload.client_disconnected")
        raise ApiError(400, "UPLOAD_ABORTED", "The client closed the connection.") from None

    found = await get_document(session, tenant.tenant_id, result.document_id)
    if found is None:  # pragma: no cover - committed above, in this tenant
        raise _NOT_FOUND
    if result.outcome == "duplicate":
        response.status_code = status.HTTP_200_OK
    return UploadResponse(
        outcome=result.outcome,
        detected_type=detected_type,
        document=DocumentView.build(*found),
    )


@router.get("/{document_id}", response_model=DocumentView)
async def read_document(
    document_id: uuid.UUID, tenant: CurrentTenant, session: DbSession
) -> DocumentView:
    found = await get_document(session, tenant.tenant_id, document_id)
    if found is None:
        # The same answer for "doesn't exist" and "another tenant's" (decision U4).
        raise _NOT_FOUND
    return DocumentView.build(*found)
