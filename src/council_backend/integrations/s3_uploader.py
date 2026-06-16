"""S3 PCM segment uploader for meeting audio archival.
Called from conference/rooms.py on human/agent audio chunks.
Writes meeting_audio_segments rows via Supabase.
"""

from __future__ import annotations

import boto3

from council_backend.deps.db import get_supabase
from council_backend.logging import get_logger
from council_backend.settings import get_settings
from council_backend.utils.pcm import PCM16_BYTES_PER_MS

log = get_logger("S3")

_client = None


def _get_client():
    global _client
    if _client is None:
        s = get_settings()
        _client = boto3.client(
            "s3",
            region_name=s.aws_region,
            aws_access_key_id=s.aws_access_key_id,
            aws_secret_access_key=s.aws_secret_access_key,
        )
    return _client


class S3AudioUploader:
    def __init__(self, meeting_id: str) -> None:
        self.meeting_id = meeting_id
        self.prefix = f"meetings/{meeting_id}"
        self._buffers: dict[str, list[bytes]] = {}
        self._segment_index: dict[str, int] = {}

    def append_pcm(self, speaker_type: str, speaker_id: str, pcm: bytes) -> None:
        key = f"{speaker_type}/{speaker_id}"
        self._buffers.setdefault(key, []).append(pcm)
        total = sum(len(c) for c in self._buffers[key])
        if total >= 24000 * 2 * 30:
            self.flush(key, speaker_type, speaker_id)

    def flush(self, buffer_key: str, speaker_type: str, speaker_id: str) -> None:
        chunks = self._buffers.pop(buffer_key, [])
        if not chunks:
            return
        pcm = b"".join(chunks)
        duration = pcm.__len__() / PCM16_BYTES_PER_MS / 1000
        seg = self._segment_index.get(buffer_key, 0) + 1
        self._segment_index[buffer_key] = seg
        s3_key = f"{self.prefix}/{speaker_type}/{speaker_id}/{seg}.pcm"
        try:
            _get_client().put_object(
                Bucket=get_settings().s3_bucket_name,
                Key=s3_key,
                Body=pcm,
                ContentType="application/octet-stream",
            )
            get_supabase().table("meeting_audio_segments").insert(
                {
                    "meeting_id": self.meeting_id,
                    "speaker_type": speaker_type,
                    "speaker_id": speaker_id,
                    "s3_key": s3_key,
                    "duration_seconds": duration,
                }
            ).execute()
            log.info("Uploaded %s (%.1fs)", s3_key, duration)
        except Exception as exc:
            log.warn("Upload failed for %s: %s", s3_key, exc)

    async def destroy(self) -> None:
        for key in list(self._buffers.keys()):
            st, sid = key.split("/", 1)
            self.flush(key, st, sid)


def set_meeting_s3_prefix(meeting_id: str) -> str:
    prefix = f"meetings/{meeting_id}"
    try:
        get_supabase().table("meetings").update({"s3_audio_prefix": prefix}).eq(
            "id", meeting_id
        ).execute()
    except Exception:
        pass
    return prefix
