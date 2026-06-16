"""Tests for Gemini merged-turn routing helpers."""

from __future__ import annotations

from council_backend.pipeline.next_speaker_router import (
    ConversationTurn,
    MergedSpeakerPick,
    _format_turn,
    merged_pick_to_dict,
)


def test_format_turn_accepts_dataclass() -> None:
    turn = ConversationTurn(role="human", speaker_id="human", speaker="Dev", text="Hello everyone.")
    assert _format_turn(turn) == "Dev: Hello everyone."


def test_format_turn_accepts_dict() -> None:
    assert _format_turn({"speaker": "Alpha", "text": "Hi"}) == "Alpha: Hi"


def test_merged_pick_to_dict() -> None:
    pick = MergedSpeakerPick(
        "gemini",
        "agent",
        agent_id="a1",
        agent_name="Alpha",
        response="Welcome.",
    )
    d = merged_pick_to_dict(pick)
    assert d["source"] == "gemini"
    assert d["kind"] == "agent"
    assert d.get("response") == "Welcome."
