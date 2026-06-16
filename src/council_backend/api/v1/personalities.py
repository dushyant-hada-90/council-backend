"""GET /personalities — static catalog of 10 voice personalities.
Read by frontend planner UI and guest plan-agents flow.
Data from council_backend.personalities module.
"""

from fastapi import APIRouter

from council_backend.personalities import PERSONALITIES

router = APIRouter()


@router.get("/personalities")
async def list_personalities():
    return [
        {
            "slug": p.slug,
            "displayName": p.display_name,
            "description": p.description,
            "googleVoiceFallback": p.google_voice_fallback,
        }
        for p in PERSONALITIES
    ]
