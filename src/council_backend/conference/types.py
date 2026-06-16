"""Conference datatypes: playback reports, meeting and agent config.
Wire-compatible with council_of_agents server/conferenceTypes.ts and agents/types.ts.
Consumed by rooms, orchestrator, and WebSocket handlers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

MaxAiTurnsBeforeHuman = Literal[2, 4, 6]


@dataclass
class InterruptPartialPlayback:
    agent_id: str
    audio_end_ms: int


@dataclass
class InterruptPlaybackReport:
    """Playback report sent by the client when the human interrupts mid-queue."""

    fully_heard: list[str] = field(default_factory=list)
    partial: InterruptPartialPlayback | None = None
    unheard: list[str] = field(default_factory=list)


@dataclass
class AgentConfig:
    id: str
    name: str
    voice: str
    role_summary: str
    peer_profile: str
    system_prompt: str
    color: str
    personality_slug: str | None = None


@dataclass
class MeetingConfig:
    meeting_id: str
    user_id: str | None
    human_name: str
    topic: str
    goal: str
    context: str
    instructions: str
    max_ai_turns_before_human: MaxAiTurnsBeforeHuman
    agents: list[AgentConfig]
    is_guest: bool = False
    guest_session_id: str | None = None
    guest_ip: str | None = None
    refined_prompt: str | None = None
    initial_spoken_seconds: float = 0.0
