"""Pytest fixtures: test env, FastAPI client, shared mocks.
Clears settings cache and rate-limit state between tests.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

# Set required env before council_backend imports Settings.
_TEST_ENV = {
    "APP_ENV": "test",
    "AUTH_SECRET": "test-auth-secret-at-least-32-chars!!",
    "SUPABASE_URL": "https://example.supabase.co",
    "SUPABASE_SERVICE_ROLE_KEY": "test-service-role-key",
    "GCP_PROJECT_ID": "test-project",
    "GOOGLE_API_KEY": "test-google-key",
    "GOOGLE_APPLICATION_CREDENTIALS": "/dev/null",
    "SARVAM_API_KEY": "test-sarvam-key",
    "AWS_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "test-aws-key",
    "AWS_SECRET_ACCESS_KEY": "test-aws-secret",
    "S3_BUCKET_NAME": "test-bucket",
    "GUEST_MIN_AGENTS": "4",
    "CORS_ORIGINS": "http://localhost:8000,http://localhost:3000",
}

for key, value in _TEST_ENV.items():
    os.environ.setdefault(key, value)


@pytest.fixture(autouse=True)
def _reset_runtime_state() -> Iterator[None]:
    from council_backend.settings import get_settings
    from council_backend.utils import rate_limit

    get_settings.cache_clear()
    rate_limit._hits.clear()
    yield
    get_settings.cache_clear()
    rate_limit._hits.clear()


@pytest.fixture
def app():
    from council_backend.main import create_app

    return create_app()


@pytest.fixture
async def client(app) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
def fake_planner_result() -> dict[str, Any]:
    return {
        "refinedPrompt": "Discuss whether to leave a job and start a SaaS company.",
        "topic": "Career pivot",
        "goal": "Weigh risks and opportunities",
        "context": "Guest trial meeting",
        "instructions": "Keep turns short and voice-friendly.",
        "agents": [
            {
                "name": f"Advisor {i + 1}",
                "systemPrompt": "You are a voice advisor. " * 30,
                "roleSummary": f"Role {i + 1}",
                "description": f"Expert angle {i + 1}",
                "personality_slug": "personality-01" if i == 0 else None,
            }
            for i in range(4)
        ],
    }


@pytest.fixture
def mock_supabase(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    sb = MagicMock()
    monkeypatch.setattr("council_backend.deps.db.get_supabase", lambda: sb)
    monkeypatch.setattr("council_backend.integrations.supabase_repos.get_supabase", lambda: sb)
    return sb
