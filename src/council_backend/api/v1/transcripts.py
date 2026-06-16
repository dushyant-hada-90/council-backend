"""Transcript fetch for authenticated user's meetings.
Returns meeting row plus transcript_messages ordered by timestamp.
"""

from fastapi import APIRouter, Depends, HTTPException

from council_backend.deps.auth import AuthUser, require_user
from council_backend.deps.db import get_supabase

router = APIRouter()


@router.get("/{meeting_id}")
async def get_transcript(meeting_id: str, user: AuthUser = Depends(require_user)):
    sb = get_supabase()
    meeting = (
        sb.table("meetings")
        .select("*")
        .eq("id", meeting_id)
        .eq("user_id", user.id)
        .maybe_single()
        .execute()
        .data
    )
    if not meeting:
        raise HTTPException(404, "Not found")

    messages = (
        sb.table("transcript_messages")
        .select("*")
        .eq("meeting_id", meeting_id)
        .order("message_timestamp")
        .execute()
        .data
        or []
    )
    return {"meeting": meeting, "messages": messages}
