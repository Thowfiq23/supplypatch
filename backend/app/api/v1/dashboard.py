"""Control Tower dashboard KPI route."""

from __future__ import annotations

from fastapi import APIRouter

from app.schemas.incident import DashboardSummary
from app.services import query_service

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/summary", response_model=DashboardSummary)
async def get_dashboard_summary() -> DashboardSummary:
    """Return open incident, SLA, ATP, and DLQ KPI counts."""
    return await query_service.dashboard_summary()
