"""Health endpoints.

Liveness answers one question: "is this process able to respond at all?"
It deliberately checks **no dependencies**. If liveness checked Postgres, a
database outage would make the orchestrator (Docker, ECS) restart every API
container. The restarts can't fix the database; they only add a restart storm
on top of the outage.

Readiness answers "can this instance serve real requests right now?" and
checks every dependency. A failing required check (HTTP 503) takes the
instance out of load-balancer rotation *without* killing it. When the
dependency recovers, the next check passes and traffic returns.

Redis is reported but not required (owner decision, 2026-12-27): it only tells
workers about new files, and without it the sweeper does that later. If it were
required, a Redis outage would take *every* instance out at the same moment,
although uploads, search and answers still work.
"""

from fastapi import APIRouter, Request, Response, status

from app import __version__
from app.api.schemas.health import CheckStatus, LivenessResponse, ReadinessResponse
from app.core.readiness import ReadinessCheck, run_checks

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live", response_model=LivenessResponse)
async def live() -> LivenessResponse:
    """Report that the process is up and serving requests."""
    return LivenessResponse(version=__version__)


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse, "description": "A dependency is not ready"}},
)
async def ready(request: Request, response: Response) -> ReadinessResponse:
    """Check every dependency concurrently; 503 if a required one isn't usable."""
    checks: list[ReadinessCheck] = request.app.state.readiness_checks
    per_check_timeout_s: float = request.app.state.settings.readiness_timeout_seconds

    results = await run_checks(checks, per_check_timeout_s)

    is_ready = all(results[check.name].status == "ok" for check in checks if check.required)
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(
        status="ready" if is_ready else "not_ready",
        checks={
            name: CheckStatus(status=r.status, latency_ms=r.latency_ms, error=r.error)
            for name, r in results.items()
        },
    )
