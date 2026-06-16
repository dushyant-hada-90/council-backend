"""Guest audio usage tracker unit tests."""

from __future__ import annotations

from council_backend.guest.usage import GuestUsageTracker, UsageCallbacks
from council_backend.utils.pcm import PCM16_BYTES_PER_MS


def _tracker(initial_seconds: float = 0.0) -> tuple[GuestUsageTracker, list[str]]:
    events: list[str] = []

    tracker = GuestUsageTracker(
        guest_id="g1",
        meeting_id="m1",
        initial_seconds=initial_seconds,
        callbacks=UsageCallbacks(
            on_warning=lambda remaining: events.append(f"warn:{remaining}"),
            on_limit=lambda: events.append("limit"),
        ),
    )
    return tracker, events


def test_usage_warning_and_limit():
    tracker, events = _tracker(initial_seconds=479.0)
    tracker.add_human(int(2 * PCM16_BYTES_PER_MS * 1000))
    assert any(e.startswith("warn:") for e in events)
    tracker.add_agent(int(120 * PCM16_BYTES_PER_MS * 1000))
    assert "limit" in events
    assert tracker.limit_reached


def test_is_guest_over_limit(monkeypatch):
    from council_backend.guest import usage

    monkeypatch.setattr(
        usage.supabase_repos,
        "get_guest_session_by_id",
        lambda _gid: {"minutes_used": 600},
    )
    assert usage.is_guest_over_limit("g1") is True

    monkeypatch.setattr(
        usage.supabase_repos,
        "get_guest_session_by_id",
        lambda _gid: {"minutes_used": 10},
    )
    assert usage.is_guest_over_limit("g1") is False
