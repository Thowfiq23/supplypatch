"""Triage Copilot API route with free-tier quota protection."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status

from app.copilot.graph import run_triage
from app.core.config import settings
from app.core.rate_limit import SlidingWindowRateLimiter
from app.schemas.triage_run import TriageRunRead

router = APIRouter(prefix="/incidents", tags=["triage"])

# Single-process in-memory limiter: 12 triage requests per client per minute by
# default. Tests replace or reset this object explicitly.
triage_rate_limiter = SlidingWindowRateLimiter(
    limit=settings.rate_limit_triage_per_minute,
)


@router.post("/{incident_id}/triage", response_model=TriageRunRead)
async def triage_incident(incident_id: UUID, request: Request) -> TriageRunRead:
    """Run the five-node triage pipeline and return the persisted triage run."""
    client_key = request.client.host if request.client is not None else "unknown"
    decision = triage_rate_limiter.check(client_key)
    if not decision.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Triage rate limit exceeded. Retry in {decision.retry_after_seconds} seconds."
            ),
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )

    return await run_triage(incident_id)
