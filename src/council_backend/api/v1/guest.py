"""Guest plan-agents and meeting creation endpoints.
Uses Gemini planner, guest identity resolution, and guest usage caps.
Returns guestToken for WebSocket auth (no Supabase user session).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from council_backend.deps.auth import (
    get_client_ip,
    get_guest_fingerprint,
    get_guest_session_header,
    sign_guest_token,
    verify_guest_token,
)
from council_backend.deps.db import get_supabase
from council_backend.guest.identity import resolve_guest_session
from council_backend.guest.usage import is_guest_over_limit
from council_backend.personalities import get_personality
from council_backend.pipeline.gemini import generate_structured_json
from council_backend.pipeline.tts import normalize_google_voice
from council_backend.prompts import build_planner_prompt
from council_backend.integrations.supabase_repos import first_inserted_row
from council_backend.integrations import supabase_repos
from council_backend.settings import get_settings
from council_backend.utils.rate_limit import rate_limit

router = APIRouter()

AGENT_COLORS = [
    "#3b82f6",
    "#8b5cf6",
    "#ec4899",
    "#f59e0b",
    "#10b981",
    "#06b6d4",
    "#ef4444",
    "#6366f1",
]

VOICE_POOL = list(normalize_google_voice(v) for v in [
    "en-IN-Wavenet-A",
    "en-IN-Wavenet-B",
    "en-IN-Wavenet-C",
    "en-IN-Wavenet-D",
    "en-IN-Standard-A",
    "en-IN-Standard-B",
    "en-IN-Standard-C",
    "en-IN-Standard-D",
])


def _active_meeting_payload(meeting: dict[str, Any], guest_session_id: str) -> dict[str, Any]:
    meeting_id = str(meeting["id"])
    return {
        "active": True,
        "meetingId": meeting_id,
        "guestToken": sign_guest_token(meeting_id, guest_session_id),
        "guestSessionId": guest_session_id,
        "participantName": meeting.get("participant_name"),
        "topic": meeting.get("topic"),
        "agents": meeting.get("agents_snapshot") or [],
        "resumed": True,
    }


class PlanAgentsBody(BaseModel):
    prompt: str


class GuestAgentSnapshot(BaseModel):
    name: str
    systemPrompt: str
    roleSummary: str
    description: str
    personality_slug: str | None = None


class CreateGuestMeetingBody(BaseModel):
    originalPrompt: str = ""
    refinedPrompt: str = ""
    participantName: str
    topic: str = ""
    goal: str = ""
    context: str = ""
    instructions: str = ""
    agents: list[GuestAgentSnapshot]


@router.post("/plan-agents")
async def plan_agents(request: Request, body: PlanAgentsBody):
    ip = get_client_ip(request)
    ok, retry = rate_limit(f"plan-agents:{ip}", 10, 60_000)
    if not ok:
        raise HTTPException(429, "Too many requests.")

    prompt = body.prompt.strip()
    if len(prompt) < 10:
        raise HTTPException(400, "Please provide a prompt of at least 10 characters.")

    settings = get_settings()
    min_agents = settings.guest_min_agents
    system, user = build_planner_prompt(prompt, min_agents)

    try:
        result = await generate_structured_json(
            system_prompt=system,
            user_prompt=user,
            model_override=settings.gemini_planner_model,
        )
    except Exception:
        raise HTTPException(502, "Failed to plan advisors.")

    raw_agents = (result.get("agents") or [])[:min_agents]
    agents: list[dict[str, Any]] = []
    for i, agent in enumerate(raw_agents):
        slug = agent.get("personality_slug")
        if slug and not get_personality(str(slug)):
            slug = None
        agents.append(
            {
                "id": str(uuid.uuid4()),
                "name": agent.get("name", f"Advisor {i+1}"),
                "systemPrompt": agent.get("systemPrompt", ""),
                "roleSummary": agent.get("roleSummary", ""),
                "description": agent.get("description", ""),
                "personality_slug": slug,
                "voice": VOICE_POOL[i % len(VOICE_POOL)],
                "color": AGENT_COLORS[i % len(AGENT_COLORS)],
            }
        )

    if len(agents) < min_agents:
        raise HTTPException(502, f"Could not plan {min_agents} advisors.")

    return {
        "refinedPrompt": result.get("refinedPrompt", ""),
        "topic": result.get("topic", ""),
        "goal": result.get("goal", ""),
        "context": result.get("context", ""),
        "instructions": result.get("instructions", ""),
        "agents": agents,
    }


@router.get("/meetings/active")
async def get_active_guest_meeting(
    request: Request,
    guest_id: str | None = Depends(get_guest_session_header),
    fingerprint: str | None = Depends(get_guest_fingerprint),
):
    ip = get_client_ip(request)
    session = resolve_guest_session(guest_id, ip, fingerprint)
    meeting = supabase_repos.get_active_guest_meeting_for_session(session.guest_id, ip)
    if not meeting:
        return {"active": False}
    return _active_meeting_payload(meeting, session.guest_id)


@router.post("/meetings")
async def create_guest_meeting(
    request: Request,
    body: CreateGuestMeetingBody,
    guest_id: str | None = Depends(get_guest_session_header),
    fingerprint: str | None = Depends(get_guest_fingerprint),
):
    ip = get_client_ip(request)
    ok, _ = rate_limit(f"guest-meeting:{ip}", 5, 60_000)
    if not ok:
        raise HTTPException(429, "Too many requests.")

    session = resolve_guest_session(guest_id, ip, fingerprint)
    if is_guest_over_limit(session.guest_id):
        raise HTTPException(
            403,
            detail={
                "error": "You've reached the free guest audio limit. Please sign up to continue.",
                "code": "GUEST_AUDIO_LIMIT",
            },
        )

    name = body.participantName.strip()
    if not name or len(name) > 40:
        raise HTTPException(400, "Please enter your name (1–40 characters).")

    settings = get_settings()
    if len(body.agents) < settings.guest_min_agents:
        raise HTTPException(400, f"At least {settings.guest_min_agents} agents required.")

    existing = supabase_repos.get_active_guest_meeting_for_session(session.guest_id, ip)
    if existing:
        return _active_meeting_payload(existing, session.guest_id)

    snapshots = [
        {
            "id": str(uuid.uuid4()),
            "name": a.name,
            "systemPrompt": a.systemPrompt,
            "roleSummary": a.roleSummary,
            "description": a.description,
            "personality_slug": a.personality_slug,
            "voice": VOICE_POOL[i % len(VOICE_POOL)],
            "color": AGENT_COLORS[i % len(AGENT_COLORS)],
        }
        for i, a in enumerate(body.agents)
    ]

    sb = get_supabase()
    res = (
        sb.table("meetings")
        .insert(
            {
                "is_guest": True,
                "guest_session_id": session.guest_id,
                "guest_id": session.guest_id,
                "guest_ip": ip,
                "user_id": None,
                "original_prompt": body.originalPrompt,
                "refined_prompt": body.refinedPrompt,
                "agents_snapshot": snapshots,
                "topic": body.topic,
                "goal": body.goal,
                "context": body.context,
                "instructions": body.instructions,
                "participant_name": name,
                "max_ai_turns_before_human": settings.max_ai_turns_before_human,
                "status": "scheduled",
            }
        )
        .select("id")
        .execute()
    )
    row = first_inserted_row(res)
    if not row:
        raise HTTPException(500, "Failed to create meeting.")

    meeting_id = row["id"]
    guest_token = sign_guest_token(meeting_id, session.guest_id)
    return {"meetingId": meeting_id, "guestToken": guest_token, "guestSessionId": session.guest_id}


@router.get("/transcripts/{meeting_id}")
async def guest_transcript(
    meeting_id: str,
    token: str,
    guest_id: str | None = Depends(get_guest_session_header),
):
    guest = verify_guest_token(token)
    if not guest or guest.meeting_id != meeting_id:
        raise HTTPException(401, "Unauthorized")
    if guest_id and guest.guest_session_id != guest_id:
        raise HTTPException(401, "Unauthorized")

    sb = get_supabase()
    res = (
        sb.table("meetings")
        .select("*")
        .eq("id", meeting_id)
        .eq("is_guest", True)
        .eq("guest_session_id", guest.guest_session_id)
        .maybe_single()
        .execute()
    )
    meeting = res.data if res else None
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
