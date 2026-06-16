"""Dashboard aggregate stats for authenticated user.
Counts agents, meetings, transcripts, and total spoken minutes.
"""

from fastapi import APIRouter, Depends

from council_backend.deps.auth import AuthUser, require_user
from council_backend.deps.db import get_supabase

router = APIRouter()


@router.get("/stats")
async def dashboard_stats(user: AuthUser = Depends(require_user)):
    sb = get_supabase()
    agents = sb.table("agents").select("id", count="exact").eq("user_id", user.id).execute()
    meetings = sb.table("meetings").select("id", count="exact").eq("user_id", user.id).execute()
    transcripts = (
        sb.table("transcript_messages")
        .select("id", count="exact")
        .eq("user_id", user.id)
        .execute()
    )
    meeting_rows = (
        sb.table("meetings").select("spoken_audio_seconds").eq("user_id", user.id).execute().data
        or []
    )
    total_seconds = sum(float(m.get("spoken_audio_seconds") or 0) for m in meeting_rows)
    return {
        "agentCount": agents.count or 0,
        "meetingCount": meetings.count or 0,
        "transcriptCount": transcripts.count or 0,
        "totalMinutes": round(total_seconds / 60, 1),
    }
