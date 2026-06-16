"""HTTP client for tts-model GPU inference service.
Called by pipeline/tts.py when agent has personality_slug.
Returns PCM16 mono 24kHz bytes; empty on failure.
"""

from __future__ import annotations

import httpx

from council_backend.logging import get_logger
from council_backend.settings import get_settings

log = get_logger("TTS")

TIMEOUT = 120.0


async def synthesize_clone(text: str, voice_name: str) -> bytes:
    settings = get_settings()
    if not settings.tts_model_url:
        log.warn("TTS_MODEL_URL not set — clone synthesis skipped")
        return b""

    url = f"{settings.tts_model_url.rstrip('/')}/v1/synthesize"
    headers = {"Content-Type": "application/json"}
    if settings.tts_model_api_key:
        headers["X-API-Key"] = settings.tts_model_api_key

    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.post(url, json={"text": text, "voice_name": voice_name}, headers=headers)
            res.raise_for_status()
            return res.content
    except Exception as exc:
        log.warn("tts-model request failed: %s", exc)
        return b""
