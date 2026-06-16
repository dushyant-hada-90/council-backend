"""WebSocket gateway at /ws — auth, room attach, message routing.
Ports server/wsServer.ts; verifies Supabase JWT or guestToken on connect.
Delegates live meeting traffic to conference/rooms.py.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from council_backend.conference.rooms import room_manager
from council_backend.conference.types import AgentConfig, MeetingConfig
from council_backend.deps.auth import verify_guest_token, verify_supabase_jwt
from council_backend.deps.db import get_supabase
from council_backend.guest.usage import is_guest_over_limit
from council_backend.integrations import supabase_repos
from council_backend.logging import get_logger
from council_backend.personalities import get_personality

log = get_logger("GATEWAY")
ws_router = APIRouter()


GOOGLE_VOICES = {
    "en-IN-Wavenet-A",
    "en-IN-Wavenet-B",
    "en-IN-Wavenet-C",
    "en-IN-Wavenet-D",
}


def _normalize_voice(voice: str | None) -> str:
    v = (voice or "").strip()
    return v if v in GOOGLE_VOICES else "en-IN-Wavenet-A"


def _snapshot_to_agent(s: dict[str, Any]) -> AgentConfig:
    slug = s.get("personality_slug") or s.get("personalitySlug")
    return AgentConfig(
        id=str(s["id"]),
        name=str(s["name"]),
        voice=_normalize_voice(s.get("voice")),
        role_summary=str(s.get("roleSummary") or s.get("role_summary") or ""),
        peer_profile=str(s.get("description") or ""),
        system_prompt=str(s.get("systemPrompt") or s.get("system_prompt") or ""),
        color=str(s.get("color") or "#3b82f6"),
        personality_slug=str(slug) if slug else None,
    )


def _agent_row_to_config(row: dict[str, Any]) -> AgentConfig:
    return AgentConfig(
        id=str(row["id"]),
        name=str(row["name"]),
        voice=_normalize_voice(row.get("voice")),
        role_summary=str(row.get("role_summary") or ""),
        peer_profile=str(row.get("peer_profile") or ""),
        system_prompt=str(row.get("system_prompt") or ""),
        color=str(row.get("color") or "#3b82f6"),
        personality_slug=row.get("personality_slug"),
    )


async def _load_auth_meeting(meeting_id: str, user_id: str) -> MeetingConfig | None:
    sb = get_supabase()
    meeting = (
        sb.table("meetings")
        .select("*")
        .eq("id", meeting_id)
        .eq("user_id", user_id)
        .maybe_single()
        .execute()
        .data
    )
    if not meeting or meeting.get("status") == "ended":
        return None

    ma = (
        sb.table("meeting_agents")
        .select("agent_id, sort_order")
        .eq("meeting_id", meeting_id)
        .order("sort_order")
        .execute()
        .data
        or []
    )
    if not ma:
        return None

    agent_ids = [r["agent_id"] for r in ma]
    agents = (
        sb.table("agents").select("*").in_("id", agent_ids).eq("user_id", user_id).execute().data
        or []
    )
    by_id = {a["id"]: a for a in agents}
    sorted_agents = [_agent_row_to_config(by_id[r["agent_id"]]) for r in ma if r["agent_id"] in by_id]

    profile = (
        sb.table("profiles").select("display_name, email").eq("id", user_id).maybe_single().execute().data
    )
    human = (
        meeting.get("participant_name")
        or (profile or {}).get("display_name")
        or (profile or {}).get("email")
        or "You"
    )

    return MeetingConfig(
        meeting_id=meeting_id,
        user_id=user_id,
        human_name=str(human).strip() or "You",
        topic=meeting.get("topic") or "",
        goal=meeting.get("goal") or "",
        context=meeting.get("context") or "",
        instructions=meeting.get("instructions") or "",
        max_ai_turns_before_human=meeting.get("max_ai_turns_before_human") or 4,
        agents=sorted_agents,
        is_guest=False,
    )


async def _load_guest_meeting(meeting_id: str, guest_session_id: str) -> MeetingConfig | None:
    sb = get_supabase()
    meeting = (
        sb.table("meetings")
        .select("*")
        .eq("id", meeting_id)
        .eq("is_guest", True)
        .eq("guest_session_id", guest_session_id)
        .maybe_single()
        .execute()
        .data
    )
    if not meeting or meeting.get("status") == "ended":
        return None

    snapshots = meeting.get("agents_snapshot") or []
    if not snapshots:
        return None

    guest_id = meeting.get("guest_id") or guest_session_id
    row = supabase_repos.get_guest_session_by_id(str(guest_id))
    initial = float((row or {}).get("minutes_used") or 0)

    return MeetingConfig(
        meeting_id=meeting_id,
        user_id=None,
        human_name=(meeting.get("participant_name") or "You").strip() or "You",
        topic=meeting.get("topic") or "",
        goal=meeting.get("goal") or "",
        context=meeting.get("context") or "",
        instructions=meeting.get("instructions") or "",
        max_ai_turns_before_human=meeting.get("max_ai_turns_before_human") or 4,
        agents=[_snapshot_to_agent(s) for s in snapshots],
        is_guest=True,
        guest_session_id=guest_session_id,
        guest_ip=meeting.get("guest_ip"),
        refined_prompt=meeting.get("refined_prompt"),
        initial_spoken_seconds=initial,
    )


@ws_router.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    meetingId: str = Query(...),
    token: str = Query(...),
) -> None:
    if not meetingId or not token:
        await websocket.close(code=4000, reason="Missing meetingId or token")
        return

    if not room_manager.can_accept_new_meetings():
        await websocket.close(code=4003, reason="Server shutting down")
        return

    user = await verify_supabase_jwt(token)
    guest = verify_guest_token(token) if not user else None

    if user:
        auth_kind = "user"
        auth_user_id = user.id
        auth_guest_session = None
    elif guest and guest.meeting_id == meetingId:
        auth_kind = "guest"
        auth_user_id = None
        auth_guest_session = guest.guest_session_id
        if is_guest_over_limit(auth_guest_session):
            await websocket.close(code=4003, reason="Guest audio limit reached")
            return
    else:
        await websocket.close(code=4001, reason="Unauthorized")
        return

    room = room_manager.get_room(meetingId)
    if not room:
        config = (
            await _load_auth_meeting(meetingId, auth_user_id)
            if auth_kind == "user"
            else await _load_guest_meeting(meetingId, auth_guest_session or "")
        )
        if not config:
            await websocket.close(code=4004, reason="Meeting not found or ended")
            return
        try:
            room = room_manager.create_room(config)
        except RuntimeError as exc:
            await websocket.close(code=4003, reason=str(exc))
            return
    else:
        if auth_kind == "user" and room.user_id != auth_user_id:
            await websocket.close(code=4002, reason="Forbidden")
            return
        if auth_kind == "guest" and (
            room.user_id is not None or room.config.guest_session_id != auth_guest_session
        ):
            await websocket.close(code=4002, reason="Forbidden")
            return

    if room.has_client():
        same_user = auth_kind == "user" and room.user_id == auth_user_id
        same_guest = (
            auth_kind == "guest"
            and room.config.is_guest
            and room.config.guest_session_id == auth_guest_session
        )
        if same_user or same_guest:
            room.evict_client()
        else:
            await websocket.close(code=4001, reason="Room is occupied")
            return

    await websocket.accept()
    from council_backend.conference.rooms import RoomClient

    room.attach_client(RoomClient(ws=websocket, user_id=auth_user_id))
    log.info("Client joined meeting %s (%s)", meetingId, auth_kind)

    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if "bytes" in message and message["bytes"] is not None:
                room.handle_message(message["bytes"], True)
            elif "text" in message and message["text"] is not None:
                room.handle_message(message["text"], False)
    except WebSocketDisconnect:
        pass
    finally:
        log.info("Client disconnected from meeting %s", meetingId)
        room.detach_client()
