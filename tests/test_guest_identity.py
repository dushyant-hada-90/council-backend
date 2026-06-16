"""Guest identity resolution with mocked Supabase repos."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from council_backend.guest import identity


@pytest.fixture
def repos(monkeypatch: pytest.MonkeyPatch) -> dict[str, MagicMock]:
    mocks = {
        "get_by_id": MagicMock(return_value=None),
        "get_by_ip": MagicMock(return_value=None),
        "create": MagicMock(),
        "update": MagicMock(),
    }
    monkeypatch.setattr(identity.supabase_repos, "get_guest_session_by_id", mocks["get_by_id"])
    monkeypatch.setattr(identity.supabase_repos, "get_guest_session_by_ip", mocks["get_by_ip"])
    monkeypatch.setattr(identity.supabase_repos, "create_guest_session", mocks["create"])
    monkeypatch.setattr(identity.supabase_repos, "update_guest_session", mocks["update"])
    return mocks


def test_resolve_existing_guest_id(repos):
    repos["get_by_id"].return_value = {"guest_id": "g1", "minutes_used": 12.5}

    session = identity.resolve_guest_session("g1", "1.2.3.4", "fp_1")

    assert session.guest_id == "g1"
    assert session.minutes_used == 12.5
    repos["update"].assert_called_once()


def test_resolve_ip_match_without_client_id(repos):
    repos["get_by_ip"].return_value = {"guest_id": "g-ip", "minutes_used": 3}

    session = identity.resolve_guest_session(None, "9.9.9.9", None)

    assert session.guest_id == "g-ip"
    repos["create"].assert_not_called()


def test_resolve_creates_new_guest(repos):
    session = identity.resolve_guest_session(None, "10.0.0.1", "fp_x")

    assert session.guest_id
    assert session.minutes_used == 0.0
    repos["create"].assert_called_once()


def test_resolve_stale_client_guest_id_creates_row(repos):
    """Browser localStorage guest_id missing from DB after reset → create session."""
    session = identity.resolve_guest_session("stale-uuid", "10.0.0.2", "fp_y")

    assert session.guest_id == "stale-uuid"
    assert session.minutes_used == 0.0
    repos["create"].assert_called_once_with("stale-uuid", "10.0.0.2", "fp_y")
