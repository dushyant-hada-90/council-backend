"""Planner prompt and /guest/plan-agents endpoint tests."""

from __future__ import annotations

import pytest

from council_backend.personalities import PERSONALITIES
from council_backend.prompts import build_planner_prompt


def test_planner_prompt_includes_personality_catalog():
    system, user = build_planner_prompt("Should I start a SaaS company?", 4)
    assert "personality_slug" in system
    assert PERSONALITIES[0].slug in system
    assert "Should I start a SaaS company?" in user
    assert "exactly 4" in user


@pytest.mark.asyncio
async def test_plan_agents_success(client, monkeypatch, fake_planner_result):
    async def _fake_json(**_kwargs):
        return fake_planner_result

    monkeypatch.setattr(
        "council_backend.api.v1.guest.generate_structured_json",
        _fake_json,
    )

    res = await client.post(
        "/api/v1/guest/plan-agents",
        json={"prompt": "I want advisors for a career change decision."},
    )
    assert res.status_code == 200
    body = res.json()
    assert len(body["agents"]) == 4
    assert body["topic"] == "Career pivot"
    assert body["agents"][0]["personality_slug"] == "personality-01"


@pytest.mark.asyncio
async def test_plan_agents_rejects_short_prompt(client):
    res = await client.post("/api/v1/guest/plan-agents", json={"prompt": "too short"})
    assert res.status_code == 400


@pytest.mark.asyncio
async def test_plan_agents_gemini_failure(client, monkeypatch):
    async def _boom(**_kwargs):
        raise RuntimeError("gemini down")

    monkeypatch.setattr(
        "council_backend.api.v1.guest.generate_structured_json",
        _boom,
    )

    res = await client.post(
        "/api/v1/guest/plan-agents",
        json={"prompt": "Need help planning a product launch strategy."},
    )
    assert res.status_code == 502
