"""Agents CRUD for authenticated Supabase users.
Requires Bearer JWT via deps/auth.py; data in public.agents table.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from council_backend.deps.auth import AuthUser, require_user
from council_backend.deps.db import get_supabase
from council_backend.integrations.supabase_repos import first_inserted_row
from council_backend.pipeline.tts import normalize_google_voice

router = APIRouter()

GOOGLE_VOICES = {
    "en-IN-Wavenet-A",
    "en-IN-Wavenet-B",
    "en-IN-Wavenet-C",
    "en-IN-Wavenet-D",
    "en-IN-Standard-A",
    "en-IN-Standard-B",
    "en-IN-Standard-C",
    "en-IN-Standard-D",
}


class AgentBody(BaseModel):
    name: str
    system_prompt: str
    description: str = ""
    voice: str = "en-IN-Wavenet-A"
    color: str = "#3b82f6"
    role_summary: str = ""
    peer_profile: str = ""
    personality_slug: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


@router.get("")
async def list_agents(user: AuthUser = Depends(require_user)):
    sb = get_supabase()
    res = (
        sb.table("agents")
        .select("*")
        .eq("user_id", user.id)
        .order("updated_at", desc=True)
        .execute()
    )
    return res.data or []


@router.post("", status_code=201)
async def create_agent(body: AgentBody, user: AuthUser = Depends(require_user)):
    sb = get_supabase()
    res = (
        sb.table("agents")
        .insert(
            {
                "user_id": user.id,
                "name": body.name,
                "description": body.description,
                "system_prompt": body.system_prompt,
                "voice": normalize_google_voice(body.voice),
                "color": body.color,
                "role_summary": body.role_summary or body.description,
                "peer_profile": body.peer_profile,
                "personality_slug": body.personality_slug,
                "metadata": body.metadata,
            }
        )
        .select()
        .execute()
    )
    row = first_inserted_row(res)
    if not row:
        raise HTTPException(400, "Failed to create agent")
    return row


@router.get("/{agent_id}")
async def get_agent(agent_id: str, user: AuthUser = Depends(require_user)):
    sb = get_supabase()
    res = (
        sb.table("agents")
        .select("*")
        .eq("id", agent_id)
        .eq("user_id", user.id)
        .maybe_single()
        .execute()
    )
    if not res.data:
        raise HTTPException(404, "Not found")
    return res.data


@router.put("/{agent_id}")
async def update_agent(agent_id: str, body: AgentBody, user: AuthUser = Depends(require_user)):
    sb = get_supabase()
    res = (
        sb.table("agents")
        .update(
            {
                "name": body.name,
                "description": body.description,
                "system_prompt": body.system_prompt,
                "voice": normalize_google_voice(body.voice),
                "color": body.color,
                "role_summary": body.role_summary,
                "peer_profile": body.peer_profile,
                "personality_slug": body.personality_slug,
                "metadata": body.metadata,
            }
        )
        .eq("id", agent_id)
        .eq("user_id", user.id)
        .select()
        .maybe_single()
        .execute()
    )
    if not res.data:
        raise HTTPException(404, "Not found")
    return res.data


@router.delete("/{agent_id}")
async def delete_agent(agent_id: str, user: AuthUser = Depends(require_user)):
    sb = get_supabase()
    sb.table("agents").delete().eq("id", agent_id).eq("user_id", user.id).execute()
    return {"ok": True}


@router.post("/{agent_id}/duplicate")
async def duplicate_agent(agent_id: str, user: AuthUser = Depends(require_user)):
    sb = get_supabase()
    src = (
        sb.table("agents")
        .select("*")
        .eq("id", agent_id)
        .eq("user_id", user.id)
        .maybe_single()
        .execute()
        .data
    )
    if not src:
        raise HTTPException(404, "Not found")
    res = (
        sb.table("agents")
        .insert(
            {
                "user_id": user.id,
                "name": f"{src['name']} (copy)",
                "description": src.get("description") or "",
                "system_prompt": src["system_prompt"],
                "voice": src.get("voice") or "en-IN-Wavenet-A",
                "color": src.get("color") or "#3b82f6",
                "role_summary": src.get("role_summary") or "",
                "peer_profile": src.get("peer_profile") or "",
                "personality_slug": src.get("personality_slug"),
                "metadata": src.get("metadata") or {},
            }
        )
        .select()
        .execute()
    )
    return first_inserted_row(res)
