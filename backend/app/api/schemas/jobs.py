"""Response model for ``/v1/jobs`` (H2, S4)."""

import uuid
from datetime import datetime

from pydantic import BaseModel

from app.db.models import IngestionJob
from app.ingestion.failures import FailureKind, kind_of


class JobProblem(BaseModel):
    code: str
    message: str


# Outages and wrong settings are ours to fix. The real reason (an unpaid bill, a
# refused key) stays in the database for the operator.
_OUR_PROBLEM = JobProblem(
    code="SERVICE_PROBLEM",
    message="There is a problem on our side. The file is saved; don't upload it again.",
)


def _problem(job: IngestionJob) -> JobProblem | None:
    if job.error_code is None:
        return None
    if kind_of(job.error_code) in (FailureKind.OUTAGE, FailureKind.SETUP):
        return _OUR_PROBLEM
    return JobProblem(code=job.error_code, message=job.error_message or "")


class JobView(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    # app/ingestion/state.py. Finished: COMPLETED, FAILED, DEAD_LETTER, CANCELLED.
    status: str
    error: JobProblem | None  # the last failure; gone once a later try gets further
    created_at: datetime
    started_at: datetime | None
    next_retry_at: datetime | None  # only while status is RETRY_PENDING
    completed_at: datetime | None

    @classmethod
    def build(cls, job: IngestionJob, document_id: uuid.UUID) -> "JobView":
        return cls(
            id=job.id,
            document_id=document_id,
            status=job.status,
            error=_problem(job),
            created_at=job.created_at,
            started_at=job.started_at,
            next_retry_at=job.next_retry_at if job.status == "RETRY_PENDING" else None,
            completed_at=job.completed_at,
        )
