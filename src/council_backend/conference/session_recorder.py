"""No-op session recorder stub for orchestrator latency hooks.
Ports server/sessionRecorder.ts interface without file I/O for v1.
Used by conference/rooms.py and orchestrator.py.
"""

from __future__ import annotations

from typing import Any


class SessionRecorder:
    def __init__(self, meeting_id: str, agents: list[dict], human_name: str) -> None:
        del meeting_id, agents, human_name

    def mark_ptt_start(self) -> None: ...

    def mark_ptt_end(self, chunk_count: int, byte_count: int) -> None:
        del chunk_count, byte_count

    def mark_stt_submit(self) -> None: ...

    def mark_stt_result(self, text: str | None, source: str, detail: str) -> None:
        del text, source, detail

    def record_turn(self, **kwargs: Any) -> None:
        del kwargs

    def record_interrupt(self, **kwargs: Any) -> None:
        del kwargs

    def record_routing(self, **kwargs: Any) -> None:
        del kwargs

    def record_chain(self, **kwargs: Any) -> None:
        del kwargs

    def mark_routing_start(self, context: str) -> None:
        del context

    def mark_routing_result(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs

    def mark_stt_timed_out(self) -> None: ...

    def set_latency_winner(self, agent_id: str, agent_name: str) -> None:
        del agent_id, agent_name

    def begin_agent_turn(self, agent_id: str, agent_name: str, context: str, _: bool) -> None:
        del agent_id, agent_name, context
        return None

    def record_first_audio_delta(self, agent_id: str) -> None:
        del agent_id

    def flush(self) -> None: ...
