"""Rolling segment human STT during PTT; merges overlapping transcripts.
Used by conference/rooms.py on END_SPEECH control messages.
Wraps pipeline/stt.py with segment boundaries from settings.
"""

from __future__ import annotations

import re

from council_backend.logging import get_logger
from council_backend.pipeline.stt import (
    get_human_stt_overlap_bytes,
    get_human_stt_segment_bytes,
    get_human_stt_stride_bytes,
    transcribe_pcm16,
)

log = get_logger("TRANSCRIBE")


def merge_segment_transcripts(parts: list[str], max_overlap_words: int = 15) -> str:
    segments = [re.sub(r"\s+", " ", p).strip().split() for p in parts if p.strip()]
    segments = [s for s in segments if s]
    if not segments:
        return ""
    if len(segments) == 1:
        return " ".join(segments[0])

    merged = list(segments[0])
    for nxt in segments[1:]:
        overlap = 0
        max_len = min(len(merged), len(nxt), max_overlap_words)
        for length in range(max_len, 0, -1):
            if [w.lower() for w in merged[-length:]] == [w.lower() for w in nxt[:length]]:
                overlap = length
                break
        merged.extend(nxt[overlap:])
    return " ".join(merged)


class HumanSegmentTranscriber:
    def __init__(self, on_first_segment_submit=None) -> None:
        self._buffer = b""
        self._jobs: list[tuple[int, object]] = []
        self._segment_count = 0
        self._chunk_count = 0
        self._total_bytes = 0
        self._on_first = on_first_segment_submit
        self._first_fired = False
        self._aborted = False

    @property
    def bytes_received(self) -> int:
        return self._total_bytes

    @property
    def chunk_count(self) -> int:
        return self._chunk_count

    def append_chunk(self, chunk: bytes) -> None:
        if self._aborted:
            return
        self._chunk_count += 1
        self._total_bytes += len(chunk)
        self._buffer += chunk
        seg_bytes = get_human_stt_segment_bytes()
        stride = get_human_stt_stride_bytes()
        while len(self._buffer) >= seg_bytes:
            segment = self._buffer[:seg_bytes]
            self._buffer = self._buffer[stride:]
            self._enqueue(segment)

    def _enqueue(self, segment: bytes) -> None:
        import asyncio

        idx = self._segment_count
        self._segment_count += 1

        async def _run() -> str | None:
            if self._aborted:
                return None
            if not self._first_fired:
                self._first_fired = True
                if self._on_first:
                    self._on_first()
            text, detail = await transcribe_pcm16([segment])
            if text:
                log.info("Segment %s OK", idx)
                return text
            log.warn("Segment %s empty: %s", idx, detail)
            return None

        self._jobs.append((idx, asyncio.create_task(_run())))

    async def finalize(self) -> tuple[str | None, dict]:
        if self._buffer:
            self._enqueue(self._buffer)
            self._buffer = b""

        texts: list[str] = []
        for _, task in self._jobs:
            if hasattr(task, "__await__"):
                t = await task
                if t:
                    texts.append(t)

        if not texts:
            detail = (
                "no audio chunks captured"
                if self._total_bytes == 0
                else f"no speech in {len(self._jobs)} segment(s)"
            )
            return None, {"source": "none", "detail": detail}

        merged = merge_segment_transcripts(texts)
        if not merged:
            return None, {"source": "none", "detail": "merged transcript empty"}
        return merged, {
            "source": "sarvam",
            "detail": f"transcribed {self._total_bytes} bytes in {len(self._jobs)} segment(s)",
        }

    def abort(self) -> None:
        self._aborted = True
        self._buffer = b""
        for _, task in self._jobs:
            if hasattr(task, "cancel"):
                task.cancel()
        self._jobs.clear()
