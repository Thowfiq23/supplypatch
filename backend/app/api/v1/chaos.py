"""Chaos Lab routes, mounted only when ``ENABLE_CHAOS_LAB=true``."""

from __future__ import annotations

from fastapi import APIRouter

from app.schemas.chaos import ChaosResetResponse, ChaosTriggerResponse
from app.services import chaos_service

router = APIRouter(prefix="/chaos", tags=["chaos"])


@router.post("/trigger/{scenario_id}", response_model=ChaosTriggerResponse)
async def trigger_scenario(scenario_id: str) -> ChaosTriggerResponse:
    """Inject one deterministic fault scenario into the sandbox."""
    return await chaos_service.trigger_scenario(scenario_id)


@router.post("/reset", response_model=ChaosResetResponse)
async def reset_chaos() -> ChaosResetResponse:
    """Restore the sandbox to its baseline state."""
    return await chaos_service.reset_chaos()
