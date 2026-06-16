"""Gemini merged-turn result parsing and retry logic.
Used by conference/orchestrator.py for speaker selection each turn.
Ports council_of_agents lib/pipeline/nextSpeakerRouter.ts.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from typing import Any, Literal

from council_backend.logging import get_logger
from council_backend.pipeline import gemini
from council_backend.settings import get_settings

log = get_logger("GEMINI")

MergedKind = Literal["agent", "human", "pause", "invalid"]


@dataclass
class ConversationTurn:
    role: str
    speaker_id: str
    speaker: str
    text: str


@dataclass
class MergedSpeakerPick:
    source: Literal["gemini", "failed"]
    kind: MergedKind
    agent_id: str | None = None
    agent_name: str | None = None
    reason: str | None = None
    response: str | None = None
    handoff: str | None = None


def merged_pick_to_dict(pick: MergedSpeakerPick) -> dict[str, Any]:
    return asdict(pick)


def _format_turn(t: ConversationTurn | dict[str, Any]) -> str:
    if isinstance(t, dict):
        return f"{t['speaker']}: {t['text']}"
    return f"{t.speaker}: {t.text}"


def _is_human_pick(next_val: str, human_name: str) -> bool:
    n = next_val.strip().lower()
    if not n or n == "random":
        return False
    if n in ("human", "you"):
        return True
    human = human_name.strip().lower()
    if not human:
        return False
    if n == human or human in n or n in human:
        return True
    first = human.split()[0]
    return bool(first and len(first) >= 2 and n == first)


def _resolve_speaker(
    next_val: str, human_name: str, candidates: list[dict[str, Any]]
) -> tuple[Literal["human", "agent", "invalid"], dict | None]:
    if next_val.strip().lower() == "random":
        return "invalid", None
    if _is_human_pick(next_val, human_name):
        return "human", None
    for c in candidates:
        if c["name"].lower() == next_val.lower():
            return "agent", c
    for c in candidates:
        if next_val.lower() in c["name"].lower() or c["name"].lower() in next_val.lower():
            return "agent", c
    return "invalid", None


def _parse_result(
    parsed: dict[str, Any],
    human_name: str,
    after_human: bool,
    candidates: list[dict[str, Any]],
    handoff_only: bool,
) -> MergedSpeakerPick:
    if handoff_only:
        handoff = str(parsed.get("handoff", "")).strip()
        if not handoff:
            return MergedSpeakerPick("failed", "invalid", reason="empty handoff")
        return MergedSpeakerPick("gemini", "pause", handoff=handoff)

    if "handoff" in parsed and not handoff_only:
        handoff = str(parsed.get("handoff", "")).strip()
        if handoff:
            return MergedSpeakerPick("gemini", "pause", handoff=handoff)

    next_val = str(parsed.get("next", "")).strip()
    reason = str(parsed.get("reason", "")) or None
    response = str(parsed.get("response", "")).strip()
    if not next_val:
        return MergedSpeakerPick("failed", "invalid", reason="empty next")

    kind, agent = _resolve_speaker(next_val, human_name, candidates)
    if kind == "human":
        if after_human:
            return MergedSpeakerPick("failed", "invalid", reason="human after human")
        return MergedSpeakerPick("gemini", "human", reason=reason)
    if kind == "invalid" or not agent:
        return MergedSpeakerPick("failed", "invalid", reason=f"invalid next: {next_val}")
    if not response:
        return MergedSpeakerPick("failed", "invalid", reason="empty response")
    return MergedSpeakerPick(
        "gemini",
        "agent",
        agent_id=agent["id"],
        agent_name=agent["name"],
        reason=reason,
        response=response,
    )


async def pick_speaker_and_respond_with_gemini(
    *,
    human_name: str,
    turns: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    meeting_metadata: dict[str, Any],
    after_human: bool,
    handoff_only: bool = False,
    last_speaker_id: str | None = None,
    last_transcript: str | None = None,
) -> dict[str, Any]:
    if not candidates:
        return merged_pick_to_dict(MergedSpeakerPick("failed", "invalid", reason="no candidates"))

    settings = get_settings()
    timeout = settings.gemini_merged_turn_timeout_ms / 1000
    chat = "\n".join(_format_turn(t) for t in turns) or "(session just started)"
    last_name = None
    if last_speaker_id:
        for c in candidates:
            if c["id"] == last_speaker_id:
                last_name = c["name"]
                break

    for attempt in range(1, 3):
        try:
            parsed = await asyncio.wait_for(
                gemini.pick_speaker_and_respond(
                    human_name=human_name,
                    chat_transcript=chat,
                    candidates=candidates,
                    meeting_metadata=meeting_metadata,
                    after_human=after_human,
                    handoff_only=handoff_only,
                    last_speaker_name=last_name,
                    last_transcript=last_transcript,
                ),
                timeout=timeout,
            )
            return merged_pick_to_dict(
                _parse_result(parsed, human_name, after_human, candidates, handoff_only)
            )
        except asyncio.TimeoutError:
            log.warn("Merged turn attempt %s timed out", attempt)
        except Exception as exc:
            log.warn("Merged turn attempt %s failed: %s", attempt, exc)

    return merged_pick_to_dict(
        MergedSpeakerPick("failed", "invalid", reason="timeout or empty payload")
    )


async def request_handoff_with_gemini(**kwargs: Any) -> dict[str, Any]:
    return await pick_speaker_and_respond_with_gemini(
        handoff_only=True, after_human=False, **kwargs
    )
