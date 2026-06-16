"""PCM16 audio constants and duration helpers.
Shared by guest/usage.py, conference rooms, and pipeline STT.
Ports council_of_agents lib/helpers/audio/pcm.ts.
"""

CAPTURE_SAMPLE_RATE = 24000
PCM16_BYTES_PER_MS = 48


def pcm16_duration_sec(byte_length: int, sample_rate: int = CAPTURE_SAMPLE_RATE) -> float:
    return byte_length / (sample_rate * 2)


def estimate_final_stt_timeout_ms(base_ms: int) -> int:
    return base_ms + 8000
