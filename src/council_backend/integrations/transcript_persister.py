"""Buffered transcript inserts to Supabase transcript_messages.
Used by conference/rooms.py; flushed on interval and room destroy.
Registers active persisters for graceful shutdown from main.py.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from council_backend.deps.db import get_supabase
from council_backend.logging import get_logger

log = get_logger("TRANSCRIPT")

_active: set["TranscriptPersister"] = set()


@dataclass
class TranscriptBufferEntry:
    speaker_id: str
    speaker_name: str
    speaker_type: str
    message: str
    timestamp: int
    partial: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


class TranscriptPersister:
    def __init__(self, meeting_id: str, user_id: str | None, flush_interval_ms: int) -> None:
        self.meeting_id = meeting_id
        self.user_id = user_id
        self._buffer: list[TranscriptBufferEntry] = []
        self._flushing = False
        self._destroyed = False
        self._task: asyncio.Task | None = None
        self._interval = flush_interval_ms / 1000

    def append(self, entry: TranscriptBufferEntry) -> None:
        if self._destroyed:
            return
        self._buffer.append(entry)

    async def start(self) -> None:
        async def _loop() -> None:
            while not self._destroyed:
                await asyncio.sleep(self._interval)
                await self.flush()

        self._task = asyncio.create_task(_loop())

    async def flush(self) -> int:
        if self._destroyed or self._flushing or not self._buffer:
            return 0
        self._flushing = True
        batch = self._buffer[:]
        self._buffer.clear()
        try:
            rows = [
                {
                    "meeting_id": self.meeting_id,
                    "user_id": self.user_id,
                    "speaker_id": e.speaker_id,
                    "speaker_name": e.speaker_name,
                    "speaker_type": e.speaker_type,
                    "message": e.message,
                    "message_timestamp": datetime.fromtimestamp(
                        e.timestamp / 1000, tz=UTC
                    ).isoformat(),
                    "partial": e.partial,
                    "metadata": e.metadata,
                }
                for e in batch
            ]
            sb = get_supabase()
            res = sb.table("transcript_messages").insert(rows).execute()
            if res.data is None:
                self._buffer = batch + self._buffer
                return 0
            log.info("Flushed %s messages for meeting %s", len(rows), self.meeting_id)
            return len(rows)
        except Exception as exc:
            self._buffer = batch + self._buffer
            log.error("Flush failed: %s", exc)
            return 0
        finally:
            self._flushing = False

    async def destroy(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        if self._task:
            self._task.cancel()
        await self.flush()


def register_persister(p: TranscriptPersister) -> None:
    _active.add(p)


def unregister_persister(p: TranscriptPersister) -> None:
    _active.discard(p)


async def flush_all_transcripts() -> None:
    await asyncio.gather(*[p.destroy() for p in list(_active)])
