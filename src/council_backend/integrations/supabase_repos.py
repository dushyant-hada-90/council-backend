"""Thin Supabase query helpers for meetings, guests, agents, transcripts.
Used by api routes, guest layer, and conference room lifecycle.
All access via service-role client from deps/db.py.
"""

from __future__ import annotations

from typing import Any

from council_backend.deps.db import get_supabase


def first_inserted_row(res: Any) -> dict[str, Any] | None:
    """First row from insert(...).select(...).execute() (supabase-py 2.x list response)."""
    if res is None:
        return None
    data = res.data
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        return data[0] if data else None
    return None


def get_guest_session_by_id(guest_id: str) -> dict[str, Any] | None:
    sb = get_supabase()
    res = sb.table("guest_sessions").select("*").eq("guest_id", guest_id).maybe_single().execute()
    if res is None:
        return None
    return res.data


def get_guest_session_by_ip(ip_address: str) -> dict[str, Any] | None:
    sb = get_supabase()
    res = (
        sb.table("guest_sessions")
        .select("*")
        .eq("ip_address", ip_address)
        .order("last_active", desc=True)
        .limit(1)
        .execute()
    )
    if res is None:
        return None
    rows = res.data or []
    return rows[0] if rows else None


def create_guest_session(
    guest_id: str, ip_address: str, fingerprint: str | None
) -> None:
    sb = get_supabase()
    sb.table("guest_sessions").insert(
        {
            "guest_id": guest_id,
            "ip_address": ip_address,
            "browser_fingerprint": fingerprint,
        }
    ).execute()


def update_guest_session(
    guest_id: str,
    *,
    ip_address: str | None = None,
    fingerprint: str | None = None,
    last_active: str | None = None,
    guest_id_new: str | None = None,
) -> None:
    patch: dict[str, Any] = {}
    if ip_address:
        patch["ip_address"] = ip_address
    if fingerprint is not None:
        patch["browser_fingerprint"] = fingerprint
    if last_active:
        patch["last_active"] = last_active
    if guest_id_new:
        patch["guest_id"] = guest_id_new
    if patch:
        sb = get_supabase()
        sb.table("guest_sessions").update(patch).eq("guest_id", guest_id).execute()


def update_guest_minutes_used(
    guest_id: str, minutes_used: float, meeting_id: str | None = None
) -> None:
    patch: dict[str, Any] = {"minutes_used": minutes_used, "last_active": "now()"}
    if meeting_id:
        patch["last_meeting_id"] = meeting_id
    sb = get_supabase()
    sb.table("guest_sessions").update(patch).eq("guest_id", guest_id).execute()


def update_meeting_spoken_seconds(meeting_id: str, seconds: float) -> None:
    sb = get_supabase()
    sb.table("meetings").update({"spoken_audio_seconds": seconds}).eq("id", meeting_id).execute()


def get_meeting_by_id(meeting_id: str) -> dict[str, Any] | None:
    sb = get_supabase()
    res = sb.table("meetings").select("*").eq("id", meeting_id).maybe_single().execute()
    if res is None:
        return None
    return res.data


def get_active_guest_meeting_by_guest_id(guest_id: str) -> dict[str, Any] | None:
    sb = get_supabase()
    res = (
        sb.table("meetings")
        .select("*")
        .eq("is_guest", True)
        .eq("guest_session_id", guest_id)
        .in_("status", ["scheduled", "active"])
        .order("created_at", desc=True)
        .limit(1)
        .execute()
    )
    if res is None:
        return None
    rows = res.data or []
    return rows[0] if rows else None


def get_active_guest_meeting_for_session(guest_id: str, ip_address: str) -> dict[str, Any] | None:
    meeting = get_active_guest_meeting_by_guest_id(guest_id)
    if meeting:
        return meeting

    ip_row = get_guest_session_by_ip(ip_address)
    if not ip_row:
        return None
    last_id = ip_row.get("last_meeting_id")
    if not last_id:
        return None
    row = get_meeting_by_id(str(last_id))
    if not row or not row.get("is_guest"):
        return None
    if row.get("status") not in ("scheduled", "active"):
        return None
    return row
