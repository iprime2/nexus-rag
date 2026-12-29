"""Problem-details error responses (docs/api-specification.md §8, RFC 9457).

Every error the API itself raises has the same shape, so clients branch on a
stable ``code`` instead of parsing messages::

    {"type": ".../errors/file-too-large", "title": "File too large", "status": 413,
     "detail": "...", "code": "FILE_TOO_LARGE", "request_id": "..."}

Ingestion code raises its own errors and knows nothing about HTTP; the status for
each is decided here.
"""

from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.generation.service import AnswerError
from app.ingestion.submission import TooManyJobsError
from app.ingestion.upload import UploadError
from app.storage.s3 import StorageError

log = structlog.get_logger(__name__)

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
# A guess: with work going on, some jobs of a full line finish within a minute.
_FULL_LINE_RETRY_AFTER_SECONDS = 60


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


def log_answer_failure(error: AnswerError) -> None:
    """The operator's record of a failed answer; the caller only gets the code."""
    if _ANSWER_STATUS.get(error.code) != 422:  # a wrong question is not our failure
        log.warning("answer.failed", code=error.code, reason=error.reason or error.message)


def answer_problem(error: AnswerError) -> dict[str, Any]:
    return problem(_ANSWER_STATUS.get(error.code, 500), error.code, error.message)


async def _api_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, ApiError)  # noqa: S101 - registered for ApiError only
    return problem_response(error.status, error.code, error.detail)


async def _upload_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, UploadError)  # noqa: S101 - registered for UploadError only
    return problem_response(_UPLOAD_STATUS.get(error.code, 400), error.code, error.message)


async def _storage_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, StorageError)  # noqa: S101 - registered for StorageError only
    log.error("storage.failed", code=error.code, reason=repr(error.__cause__))
    if error.code == "STORAGE_UNAVAILABLE":
        detail = "The file could not be saved. Upload it again later."
        return problem_response(503, error.code, detail)
    return problem_response(500, error.code, "The file could not be saved: a problem on our side.")


async def _too_many_jobs(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, TooManyJobsError)  # noqa: S101 - registered for TooManyJobsError only
    detail = f"{error.limit} files are still waiting or being worked on. Try again later."
    response = problem_response(429, "TENANT_QUOTA_EXCEEDED", detail)
    response.headers["Retry-After"] = str(_FULL_LINE_RETRY_AFTER_SECONDS)
    return response


async def _answer_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, AnswerError)  # noqa: S101 - registered for AnswerError only
    log_answer_failure(error)
    return problem_response(_ANSWER_STATUS.get(error.code, 500), error.code, error.message)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(UploadError, _upload_error)
    app.add_exception_handler(StorageError, _storage_error)
    app.add_exception_handler(TooManyJobsError, _too_many_jobs)
    app.add_exception_handler(AnswerError, _answer_error)
