"""REST API v1 route aggregator.
Mounts health, agents, meetings, guest, transcripts, dashboard, personalities.
Included from main.py under /api/v1 prefix.
"""

from fastapi import APIRouter

from council_backend.api.v1 import (
    agents,
    dashboard,
    guest,
    health,
    meetings,
    personalities,
    transcripts,
)

api_router = APIRouter()
api_router.include_router(health.router, tags=["health"])
api_router.include_router(personalities.router, tags=["personalities"])
api_router.include_router(agents.router, prefix="/agents", tags=["agents"])
api_router.include_router(meetings.router, prefix="/meetings", tags=["meetings"])
api_router.include_router(transcripts.router, prefix="/transcripts", tags=["transcripts"])
api_router.include_router(dashboard.router, prefix="/dashboard", tags=["dashboard"])
api_router.include_router(guest.router, prefix="/guest", tags=["guest"])
