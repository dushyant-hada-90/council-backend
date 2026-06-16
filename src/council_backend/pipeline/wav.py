"""WAV header strip/wrap for PCM16 audio.
Used by pipeline/stt.py and pipeline/tts.py when handling LINEAR16 payloads.
Ports council_of_agents lib/pipeline/wav.ts.
"""

from __future__ import annotations

import struct


def pcm_to_wav(pcm: bytes, sample_rate: int = 24000) -> bytes:
    data_size = len(pcm)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        data_size,
    )
    return header + pcm


def strip_wav_header_if_present(data: bytes) -> tuple[bytes, bool]:
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        idx = data.find(b"data")
        if idx >= 0 and len(data) >= idx + 8:
            size = struct.unpack_from("<I", data, idx + 4)[0]
            start = idx + 8
            return data[start : start + size], True
    return data, False
