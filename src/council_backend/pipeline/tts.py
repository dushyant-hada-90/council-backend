"""TTS routing: Google Cloud or tts-model clone by personality_slug.
Called by conference/agent_turn.py for agent spoken lines.
Falls back to Google voice when clone service is unavailable.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

from google.cloud import texttospeech

from council_backend.conference.types import AgentConfig
from council_backend.logging import get_logger
from council_backend.personalities import get_personality
from council_backend.pipeline import tts_client
from council_backend.pipeline.wav import strip_wav_header_if_present
from council_backend.settings import get_settings

log = get_logger("TTS")

SAMPLE_RATE = 24000
_client: texttospeech.TextToSpeechClient | None = None

GOOGLE_VOICES = {
    "en-IN-Wavenet-A",
    "en-IN-Wavenet-B",
    "en-IN-Wavenet-C",
    "en-IN-Wavenet-D",
    "en-IN-Standard-A",
    "en-IN-Standard-B",
    "en-IN-Standard-C",
    "en-IN-Standard-D",
}


def normalize_google_voice(voice: str | None, fallback: str = "en-IN-Wavenet-A") -> str:
    v = (voice or "").strip()
    return v if v in GOOGLE_VOICES else fallback


def _get_google_client() -> texttospeech.TextToSpeechClient:
    """Use a service-account JSON when provided; otherwise Application Default Credentials."""
    global _client
    if _client is None:
        settings = get_settings()
        cred_path = (settings.google_application_credentials or "").strip()
        if cred_path and Path(cred_path).is_file():
            try:
                cred_type = json.loads(Path(cred_path).read_text(encoding="utf-8")).get("type")
            except (OSError, json.JSONDecodeError):
                cred_type = None
            if cred_type == "service_account":
                _client = texttospeech.TextToSpeechClient.from_service_account_json(cred_path)
            else:
                # gcloud application-default login writes authorized_user JSON (no client_email).
                _client = texttospeech.TextToSpeechClient()
        else:
            _client = texttospeech.TextToSpeechClient()
    return _client


async def synthesize_google(text: str, voice: str) -> bytes:
    trimmed = text.strip()
    if not trimmed:
        return b""
    voice_name = normalize_google_voice(voice)
    client = _get_google_client()
    response = client.synthesize_speech(
        input=texttospeech.SynthesisInput(text=trimmed),
        voice=texttospeech.VoiceSelectionParams(language_code="en-IN", name=voice_name),
        audio_config=texttospeech.AudioConfig(
            audio_encoding=texttospeech.AudioEncoding.LINEAR16,
            sample_rate_hertz=SAMPLE_RATE,
        ),
    )
    content = response.audio_content or b""
    pcm, _ = strip_wav_header_if_present(content)
    return pcm


async def synthesize_for_agent(text: str, agent: AgentConfig) -> bytes:
    slug = getattr(agent, "personality_slug", None) or ""
    if slug:
        pcm = await tts_client.synthesize_clone(text, slug)
        if pcm:
            return pcm
        p = get_personality(slug)
        fallback = p.google_voice_fallback if p else "en-IN-Wavenet-A"
        log.warn("Clone TTS failed for %s — Google fallback", slug)
        return await synthesize_google(text, fallback)
    return await synthesize_google(text, agent.voice)


def pcm_to_base64_chunks(pcm: bytes, chunk_ms: int = 40) -> list[str]:
    bytes_per_chunk = int(SAMPLE_RATE * 2 * (chunk_ms / 1000))
    chunks: list[str] = []
    for i in range(0, len(pcm), bytes_per_chunk):
        chunks.append(base64.b64encode(pcm[i : i + bytes_per_chunk]).decode("ascii"))
    return chunks
