"""Health endpoint smoke test."""

import pytest


@pytest.mark.asyncio
async def test_health_ok(client):
    res = await client.get("/api/v1/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert "timestamp" in body
