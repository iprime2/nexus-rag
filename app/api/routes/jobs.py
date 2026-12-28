"""``GET /v1/jobs/{id}``: how far is my file? (H2, S4)"""

import uuid

from fastapi import APIRouter, status

from app.api.dependencies.auth import CurrentTenant
from app.api.dependencies.db import DbSession
from app.api.errors import ApiError
from app.api.schemas.jobs import JobView
from app.ingestion.documents import get_job

router = APIRouter(prefix="/v1/jobs", tags=["jobs"])


@router.get("/{job_id}", response_model=JobView)
async def read_job(job_id: uuid.UUID, tenant: CurrentTenant, session: DbSession) -> JobView:
    found = await get_job(session, tenant.tenant_id, job_id)
    if found is None:
        # The same answer for "doesn't exist" and "another tenant's" (rule 5).
        raise ApiError(status.HTTP_404_NOT_FOUND, "JOB_NOT_FOUND", "No such job.")
    return JobView.build(*found)
