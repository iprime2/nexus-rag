"""Problem-details error responses (docs/api-specification.md §8, RFC 9457).

Every error the API itself raises has the same shape, so clients branch on a
stable ``code`` instead of parsing messages::

    {"type": ".../errors/file-too-large", "title": "File too large", "status": 413,
     "detail": "...", "code": "FILE_TOO_LARGE", "request_id": "..."}

Ingestion code raises ``UploadError`` / ``ExtractionError`` with a code and
knows nothing about HTTP; the status for each code is decided here.
"""

from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.generation.service import AnswerError
from app.ingestion.extraction import ExtractionError
from app.ingestion.upload import UploadError

ERROR_TYPE_BASE = "https://nexusrag.dev/errors/"

_UPLOAD_STATUS = {
    "MALFORMED_UPLOAD": 400,
    "UPLOAD_TIMEOUT": 408,
    "FILE_TOO_LARGE": 413,
    "UNSUPPORTED_TYPE": 415,
    "EMPTY_FILE": 422,
}
# W5: the client's input → 422; a dependency down (retrying later can work) →
# 503; a dependency that answered but failed → 502.
_ANSWER_STATUS = {
    "INVALID_QUESTION": 422,
    "INVALID_TOP_K": 422,
    "EMBEDDING_UNAVAILABLE": 503,
    "VECTOR_STORE_UNAVAILABLE": 503,
    "LLM_UNAVAILABLE": 503,
    "EMBEDDING_FAILED": 502,
    "LLM_FAILED": 502,
    "LLM_REFUSED": 502,
}
# Every ExtractionError is a problem with the document itself: 422 (decision U5).
_EXTRACTION_STATUS = 422


class ApiError(Exception):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.status = status
        self.code = code
        self.detail = detail


def problem(status: int, code: str, detail: str) -> dict[str, Any]:
    """The problem object, for a response body or an SSE ``error`` event."""
    return {
        "type": ERROR_TYPE_BASE + code.lower().replace("_", "-"),
        "title": code.replace("_", " ").capitalize(),
        "status": status,
        "detail": detail,
        "code": code,
        "request_id": structlog.contextvars.get_contextvars().get("request_id"),
    }


def problem_response(status: int, code: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        media_type="application/problem+json",
        content=problem(status, code, detail),
    )


def answer_problem(error: AnswerError) -> dict[str, Any]:
    return problem(_ANSWER_STATUS.get(error.code, 500), error.code, error.message)


async def _api_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, ApiError)  # noqa: S101 - registered for ApiError only
    return problem_response(error.status, error.code, error.detail)


async def _upload_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, UploadError)  # noqa: S101 - registered for UploadError only
    return problem_response(_UPLOAD_STATUS.get(error.code, 400), error.code, error.message)


async def _extraction_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, ExtractionError)  # noqa: S101 - registered for ExtractionError only
    return problem_response(_EXTRACTION_STATUS, error.code, error.message)


async def _answer_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, AnswerError)  # noqa: S101 - registered for AnswerError only
    return problem_response(_ANSWER_STATUS.get(error.code, 500), error.code, error.message)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(UploadError, _upload_error)
    app.add_exception_handler(ExtractionError, _extraction_error)
    app.add_exception_handler(AnswerError, _answer_error)
