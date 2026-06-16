"""Meetings CRUD and end-meeting for authenticated users.
Creates meeting_agents junction rows; end triggers in-process room_manager.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from council_backend.conference.rooms import room_manager
from council_backend.deps.auth import AuthUser, require_user
from council_backend.deps.db import get_supabase
from council_backend.integrations.supabase_repos import first_inserted_row
from council_backend.settings import get_settings

router = APIRouter()


class CreateMeetingBody(BaseModel):
    topic: str = ""
    goal: str = ""
    context: str = ""
    instructions: str = ""
    agent_ids: list[str] = Field(default_factory=list)


@router.get("")
async def list_meetings(user: AuthUser = Depends(require_user)):
    sb = get_supabase()
    res = (
        sb.table("meetings")
        .select("*, meeting_agents(agent_id)")
        .eq("user_id", user.id)
        .order("created_at", desc=True)
        .execute()
    )
    return res.data or []


@router.post("", status_code=201)
async def create_meeting(body: CreateMeetingBody, user: AuthUser = Depends(require_user)):
    sb = get_supabase()
    settings = get_settings()
    res = (
        sb.table("meetings")
        .insert(
            {
                "user_id": user.id,
                "topic": body.topic,
                "goal": body.goal,
                "context": body.context,
                "instructions": body.instructions,
                "max_ai_turns_before_human": settings.max_ai_turns_before_human,
                "status": "scheduled",
            }
        )
        .select()
        .execute()
    )
    meeting = first_inserted_row(res)
    if not meeting:
        raise HTTPException(400, "Failed to create meeting")

    if body.agent_ids:
        rows = [
            {"meeting_id": meeting["id"], "agent_id": aid, "sort_order": i}
            for i, aid in enumerate(body.agent_ids)
        ]
        junction = sb.table("meeting_agents").insert(rows).execute()
        if junction.data is None:
            sb.table("meetings").delete().eq("id", meeting["id"]).execute()
            raise HTTPException(400, "Failed to link agents")

    return meeting


@router.post("/{meeting_id}/end")
async def end_meeting(meeting_id: str, user: AuthUser = Depends(require_user)):
    ended = room_manager.end_meeting(meeting_id, user.id)
    if not ended:
        sb = get_supabase()
        sb.table("meetings").update({"status": "ended"}).eq("id", meeting_id).eq(
            "user_id", user.id
        ).execute()
    return {"ok": True}
