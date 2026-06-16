"""Sarvam STT for human PCM16 audio.
Used by pipeline/human_segment_transcriber.py during PTT finalize.
Ports council_of_agents lib/pipeline/stt.ts via httpx multipart upload.
"""

from __future__ import annotations

import io
import math
import struct

import httpx

from council_backend.logging import get_logger
from council_backend.pipeline.wav import pcm_to_wav, strip_wav_header_if_present
from council_backend.settings import get_settings
from council_backend.utils.pcm import CAPTURE_SAMPLE_RATE

log = get_logger("STT")

STT_SAMPLE_RATE = CAPTURE_SAMPLE_RATE
MIN_BYTES = int(STT_SAMPLE_RATE * 2 * 0.1)
SARVAM_URL = "https://api.sarvam.ai/speech-to-text"


def get_human_stt_segment_bytes() -> int:
    settings = get_settings()
    return int(settings.human_stt_segment_sec * STT_SAMPLE_RATE * 2)


def get_human_stt_overlap_bytes() -> int:
    settings = get_settings()
    return int(settings.human_stt_overlap_sec * STT_SAMPLE_RATE * 2)


def get_human_stt_stride_bytes() -> int:
    return get_human_stt_segment_bytes() - get_human_stt_overlap_bytes()


def _rms_db(audio: bytes) -> int:
    if len(audio) < 2:
        return -100
    samples = struct.unpack(f"<{len(audio)//2}h", audio)
    step = max(1, len(samples) // 2000)
    sum_sq = sum((samples[i] / 32768.0) ** 2 for i in range(0, len(samples), step))
    count = max(1, math.ceil(len(samples) / step))
    rms = math.sqrt(sum_sq / count)
    return int(20 * math.log10(rms + 1e-9))


async def transcribe_pcm16(chunks: list[bytes]) -> tuple[str | None, str]:
    if not chunks:
        return None, "no audio chunks"
    raw = b"".join(chunks)
    pcm, _had_wav = strip_wav_header_if_present(raw)
    if len(pcm) < MIN_BYTES:
        return None, f"audio too short ({len(pcm)}B)"
    rms = _rms_db(pcm)
    if rms < -55:
        return None, f"silent audio ({rms} dBFS)"
    max_seg = get_human_stt_segment_bytes()
    if len(pcm) > max_seg:
        log.warn("PCM exceeds segment limit — caller must split")
    wav = pcm_to_wav(pcm, STT_SAMPLE_RATE)
    settings = get_settings()
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            files = {"file": ("audio.wav", io.BytesIO(wav), "audio/wav")}
            data = {
                "model": settings.sarvam_stt_model,
                "language_code": settings.sarvam_stt_language_code,
            }
            res = await client.post(
                SARVAM_URL,
                headers={"api-subscription-key": settings.sarvam_api_key},
                files=files,
                data=data,
            )
            res.raise_for_status()
            payload = res.json()
            text = (payload.get("transcript") or "").strip()
            if text:
                return text, "ok"
            return None, f"empty transcript ({len(pcm)}B, {rms} dBFS)"
    except Exception as exc:
        return None, f"Sarvam STT error: {exc}"
