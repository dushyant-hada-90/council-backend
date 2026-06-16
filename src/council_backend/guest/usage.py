"""Cumulative spoken-audio quota for guest users (10 min lifetime).
Tracks human+agent PCM bytes; persists to guest_sessions.minutes_used.
Used by conference/rooms.py during active meetings.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable

from council_backend.integrations import supabase_repos
from council_backend.settings import get_settings
from council_backend.utils.pcm import PCM16_BYTES_PER_MS

OnWarning = Callable[[int], None]
OnLimit = Callable[[], None]


@dataclass
class UsageCallbacks:
    on_warning: OnWarning
    on_limit: OnLimit


class GuestUsageTracker:
    def __init__(
        self,
        *,
        guest_id: str,
        meeting_id: str,
        initial_seconds: float,
        callbacks: UsageCallbacks,
    ) -> None:
        self.guest_id = guest_id
        self.meeting_id = meeting_id
        self.callbacks = callbacks
        self._human_bytes = int(initial_seconds * 1000 * PCM16_BYTES_PER_MS)
        self._agent_bytes = 0
        self._warned = False
        self._limit_reached = False
        self._persist_task: asyncio.Task | None = None
        settings = get_settings()
        self._warn_sec = settings.guest_audio_warn_seconds
        self._max_sec = settings.guest_audio_max_seconds

    @property
    def total_seconds(self) -> float:
        return (self._human_bytes + self._agent_bytes) / PCM16_BYTES_PER_MS / 1000

    @property
    def limit_reached(self) -> bool:
        return self._limit_reached

    def should_block(self) -> bool:
        return self._limit_reached

    def add_human(self, nbytes: int) -> None:
        if self._limit_reached:
            return
        self._human_bytes += nbytes
        self._check()

    def add_agent(self, nbytes: int) -> None:
        if self._limit_reached:
            return
        self._agent_bytes += nbytes
        self._check()

    def _check(self) -> None:
        total = self.total_seconds
        if not self._warned and total >= self._warn_sec:
            self._warned = True
            remaining = max(0, self._max_sec - total)
            self.callbacks.on_warning(int(remaining))
        if not self._limit_reached and total >= self._max_sec:
            self._limit_reached = True
            self.callbacks.on_limit()

    async def start_persist_loop(self) -> None:
        async def _loop() -> None:
            while not self._limit_reached:
                await asyncio.sleep(30)
                await self.persist()

        self._persist_task = asyncio.create_task(_loop())

    async def persist(self) -> None:
        seconds = self.total_seconds
        supabase_repos.update_guest_minutes_used(self.guest_id, seconds, self.meeting_id)
        supabase_repos.update_meeting_spoken_seconds(self.meeting_id, seconds)

    async def destroy(self) -> None:
        if self._persist_task:
            self._persist_task.cancel()
        await self.persist()


def is_guest_over_limit(guest_id: str) -> bool:
    row = supabase_repos.get_guest_session_by_id(guest_id)
    if not row:
        return False
    settings = get_settings()
    return float(row.get("minutes_used") or 0) >= settings.guest_audio_max_seconds
