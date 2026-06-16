"""Agent audio mixer: routes TTS deltas to the WebSocket client callback.
Pipeline mode does not forward human PCM to agents. Ports server/audioMixer.ts.
"""

from __future__ import annotations

import asyncio
import base64
from collections import defaultdict
from typing import Any, Callable

from council_backend.conference.agent_turn import AgentSession
from council_backend.logging import get_logger

log = get_logger("MIXER")

ClientAudioCallback = Callable[[str, str], None]


class AudioMixer:
    def __init__(self) -> None:
        self._sessions: dict[str, AgentSession] = {}
        self._stats: dict[str, dict[str, int]] = {}
        self._client_audio_listeners: list[ClientAudioCallback] = []
        self._stats_task: asyncio.Task | None = None
        self._start_stats_reporter()

    def on_client_audio(self, callback: ClientAudioCallback) -> None:
        self._client_audio_listeners.append(callback)

    def register_agent(self, session: AgentSession) -> None:
        self._sessions[session.agent_id] = session
        self._stats[session.agent_id] = {"sent": 0, "received": 0}
        session.on("audio_delta", self._route_agent_audio)
        log.info("Registered agent: %s", session.agent_id)

    def unregister_agent(self, agent_id: str) -> None:
        self._sessions.pop(agent_id, None)
        self._stats.pop(agent_id, None)
        log.info("Unregistered agent: %s", agent_id)

    def route_human_audio(self, _audio_buffer: bytes) -> None:
        """Pipeline mode: human audio is transcribed separately, not forwarded."""

    def _route_agent_audio(self, base64_chunk: str, source_agent_id: str) -> None:
        for listener in self._client_audio_listeners:
            listener(base64_chunk, source_agent_id)

        decoded = base64.b64decode(base64_chunk)
        stat = self._stats.get(source_agent_id)
        if stat is not None:
            stat["received"] += len(decoded)

    def clear_all_buffers(self) -> None:
        for session in self._sessions.values():
            session.clear_audio_buffer()
        log.info("All agent input buffers cleared.")

    def clear_agent_buffer(self, agent_id: str) -> None:
        session = self._sessions.get(agent_id)
        if session:
            session.clear_audio_buffer()

    def _start_stats_reporter(self) -> None:
        async def _loop() -> None:
            while True:
                await asyncio.sleep(10)
                if not self._sessions:
                    continue
                for stat in self._stats.values():
                    stat["sent"] = 0
                    stat["received"] = 0

        try:
            self._stats_task = asyncio.create_task(_loop())
        except RuntimeError:
            self._stats_task = None

    def destroy(self) -> None:
        if self._stats_task:
            self._stats_task.cancel()
            self._stats_task = None
        self._client_audio_listeners.clear()
        self._sessions.clear()
        self._stats.clear()
