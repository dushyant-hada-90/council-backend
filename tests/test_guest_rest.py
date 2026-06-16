"""Guest REST endpoint tests with mocked Supabase and Gemini."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from council_backend.guest.identity import GuestSession


def _guest_agent(i: int) -> dict:
    return {
        "name": f"Advisor {i + 1}",
        "systemPrompt": "Voice advisor prompt. " * 25,
        "roleSummary": f"Role {i + 1}",
        "description": f"Angle {i + 1}",
    }


@pytest.mark.asyncio
async def test_create_guest_meeting(client, monkeypatch):
    monkeypatch.setattr(
        "council_backend.api.v1.guest.resolve_guest_session",
        lambda *_a, **_k: GuestSession("guest-1", "127.0.0.1", 0.0),
    )
    monkeypatch.setattr("council_backend.api.v1.guest.is_guest_over_limit", lambda _gid: False)
    monkeypatch.setattr(
        "council_backend.api.v1.guest.supabase_repos.get_active_guest_meeting_for_session",
        lambda *_a, **_k: None,
    )

    sb = MagicMock()
    table = MagicMock()
    sb.table.return_value = table
    insert = MagicMock()
    table.insert.return_value = insert
    insert.select.return_value = insert
    insert.execute.return_value = SimpleNamespace(data=[{"id": "meet-abc"}])
    monkeypatch.setattr("council_backend.api.v1.guest.get_supabase", lambda: sb)

    body = {
        "originalPrompt": "prompt",
        "refinedPrompt": "refined",
        "participantName": "Dushyant",
        "topic": "Topic",
        "goal": "Goal",
        "context": "Context",
        "instructions": "Instructions",
        "agents": [_guest_agent(i) for i in range(4)],
    }

    res = await client.post(
        "/api/v1/guest/meetings",
        json=body,
        headers={
            "X-Guest-Session-Id": "guest-1",
            "X-Guest-Fingerprint": "fp_test",
        },
    )

    assert res.status_code == 200
    payload = res.json()
    assert payload["meetingId"] == "meet-abc"
    assert payload["guestSessionId"] == "guest-1"
    assert payload["guestToken"]


@pytest.mark.asyncio
async def test_create_guest_meeting_blocks_over_limit(client, monkeypatch):
    monkeypatch.setattr(
        "council_backend.api.v1.guest.resolve_guest_session",
        lambda *_a, **_k: GuestSession("guest-1", "127.0.0.1", 600.0),
    )
    monkeypatch.setattr("council_backend.api.v1.guest.is_guest_over_limit", lambda _gid: True)

    res = await client.post(
        "/api/v1/guest/meetings",
        json={
            "participantName": "Guest",
            "agents": [_guest_agent(i) for i in range(4)],
        },
        headers={"X-Guest-Session-Id": "guest-1"},
    )
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "GUEST_AUDIO_LIMIT"


@pytest.mark.asyncio
async def test_create_guest_meeting_resumes_active(client, monkeypatch):
    monkeypatch.setattr(
        "council_backend.api.v1.guest.resolve_guest_session",
        lambda *_a, **_k: GuestSession("guest-1", "127.0.0.1", 0.0),
    )
    monkeypatch.setattr("council_backend.api.v1.guest.is_guest_over_limit", lambda _gid: False)
    monkeypatch.setattr(
        "council_backend.api.v1.guest.supabase_repos.get_active_guest_meeting_for_session",
        lambda *_a, **_k: {"id": "meet-existing", "participant_name": "Dev", "agents_snapshot": []},
    )

    body = {
        "participantName": "Dushyant",
        "agents": [_guest_agent(i) for i in range(4)],
    }

    res = await client.post(
        "/api/v1/guest/meetings",
        json=body,
        headers={"X-Guest-Session-Id": "guest-1"},
    )

    assert res.status_code == 200
    payload = res.json()
    assert payload["meetingId"] == "meet-existing"
    assert payload["resumed"] is True


@pytest.mark.asyncio
async def test_get_active_guest_meeting(client, monkeypatch):
    monkeypatch.setattr(
        "council_backend.api.v1.guest.resolve_guest_session",
        lambda *_a, **_k: GuestSession("guest-1", "127.0.0.1", 0.0),
    )
    monkeypatch.setattr(
        "council_backend.api.v1.guest.supabase_repos.get_active_guest_meeting_for_session",
        lambda *_a, **_k: {"id": "meet-active", "participant_name": "Dev", "agents_snapshot": []},
    )

    res = await client.get("/api/v1/guest/meetings/active", headers={"X-Guest-Session-Id": "guest-1"})
    assert res.status_code == 200
    payload = res.json()
    assert payload["active"] is True
    assert payload["meetingId"] == "meet-active"
    assert payload["guestToken"]


@pytest.mark.asyncio
async def test_get_active_guest_meeting_none(client, monkeypatch):
    monkeypatch.setattr(
        "council_backend.api.v1.guest.resolve_guest_session",
        lambda *_a, **_k: GuestSession("guest-1", "127.0.0.1", 0.0),
    )
    monkeypatch.setattr(
        "council_backend.api.v1.guest.supabase_repos.get_active_guest_meeting_for_session",
        lambda *_a, **_k: None,
    )

    res = await client.get("/api/v1/guest/meetings/active", headers={"X-Guest-Session-Id": "guest-1"})
    assert res.status_code == 200
    assert res.json() == {"active": False}


@pytest.mark.asyncio
async def test_personalities_list(client):
    res = await client.get("/api/v1/personalities")
    assert res.status_code == 200
    items = res.json()
    assert len(items) == 10
    assert items[0]["slug"] == "personality-01"
