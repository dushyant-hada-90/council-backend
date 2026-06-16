"""Conference room lifecycle: WebSocket protocol, mixer, orchestrator wiring.
Ports server/roomManager.ts; one room per meeting with guest usage and persistence.
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import time
from dataclasses import asdict, dataclass
from typing import Any, Literal

from starlette.websockets import WebSocket, WebSocketState

from council_backend.conference.agent_turn import PipelineAgentSession
from council_backend.conference.mixer import AudioMixer
from council_backend.conference.orchestrator import Orchestrator
from council_backend.conference.playout_epoch import (
    bump_playout_epoch,
    get_playout_epoch,
    reset_playout_epoch,
)
from council_backend.conference.session_recorder import SessionRecorder
from council_backend.conference.types import (
    AgentConfig,
    InterruptPartialPlayback,
    InterruptPlaybackReport,
    MeetingConfig,
)
from council_backend.deps.db import get_supabase
from council_backend.guest.usage import GuestUsageTracker, UsageCallbacks
from council_backend.integrations.s3_uploader import S3AudioUploader, set_meeting_s3_prefix
from council_backend.integrations.transcript_persister import (
    TranscriptPersister,
    register_persister,
    unregister_persister,
)
from council_backend.logging import get_logger
from council_backend.pipeline.human_segment_transcriber import HumanSegmentTranscriber
from council_backend.settings import get_settings
from council_backend.utils.pcm import estimate_final_stt_timeout_ms

log = get_logger("ROOM")

MeetingEndReason = Literal["user", "idle", "audio_limit"]


@dataclass
class RoomClient:
    ws: WebSocket
    user_id: str | None


@dataclass
class ConferenceRoomCallbacks:
    on_permanent_end: Any


def _build_agent_configs(human_name: str, base_agents: list[AgentConfig]) -> list[AgentConfig]:
    del human_name
    return [AgentConfig(**asdict(agent)) for agent in base_agents]


def _ws_open(ws: WebSocket) -> bool:
    return ws.client_state == WebSocketState.CONNECTED


def _parse_playback_report(raw: dict[str, Any] | None) -> InterruptPlaybackReport | None:
    if not raw:
        return None
    partial_raw = raw.get("partial")
    partial = None
    if isinstance(partial_raw, dict):
        partial = InterruptPartialPlayback(
            agent_id=str(partial_raw.get("agentId", "")),
            audio_end_ms=int(partial_raw.get("audioEndMs", 0)),
        )
    return InterruptPlaybackReport(
        fully_heard=[str(x) for x in raw.get("fullyHeard", [])],
        partial=partial,
        unheard=[str(x) for x in raw.get("unheard", [])],
    )


class ConferenceRoom:
    def __init__(
        self,
        meeting_config: MeetingConfig,
        callbacks: ConferenceRoomCallbacks,
        idle_timeout_ms: int,
    ) -> None:
        self.on_permanent_end = callbacks.on_permanent_end
        self.idle_timeout_ms = idle_timeout_ms
        self.meeting_id = meeting_config.meeting_id
        self.config = meeting_config
        self.agents = _build_agent_configs(meeting_config.human_name, meeting_config.agents)

        self._mixer = AudioMixer()
        self._session_recorder = SessionRecorder(
            meeting_config.meeting_id,
            [{"id": a.id, "name": a.name} for a in self.agents],
            meeting_config.human_name,
        )

        settings = get_settings()
        self._transcript_persister = TranscriptPersister(
            meeting_config.meeting_id,
            meeting_config.user_id,
            settings.transcript_flush_interval_ms,
        )
        register_persister(self._transcript_persister)
        asyncio.create_task(self._transcript_persister.start())

        self._s3_uploader = S3AudioUploader(meeting_config.meeting_id)
        set_meeting_s3_prefix(meeting_config.meeting_id)

        self._audio_usage: GuestUsageTracker | None = None
        self._client: RoomClient | None = None
        self._pending_audio_limit_end = False
        self._human_segment_transcriber: HumanSegmentTranscriber | None = None
        self._human_transcript_delivered = False
        self._human_transcript_status = "idle"
        self._last_activity_at = time.time() * 1000
        self._idle_task: asyncio.Task | None = None
        self._destroyed = False
        self._agent_sessions: list[PipelineAgentSession] = []

        if meeting_config.is_guest and meeting_config.guest_session_id:
            self._audio_usage = GuestUsageTracker(
                guest_id=meeting_config.guest_session_id,
                meeting_id=meeting_config.meeting_id,
                initial_seconds=meeting_config.initial_spoken_seconds,
                callbacks=UsageCallbacks(
                    on_warning=self._on_audio_warning,
                    on_limit=self._on_audio_limit,
                ),
            )
            asyncio.create_task(self._audio_usage.start_persist_loop())

        self._orchestrator = Orchestrator(
            self._mixer,
            self._session_recorder,
            human_name=meeting_config.human_name,
            max_ai_turns_before_human=meeting_config.max_ai_turns_before_human,
            topic=meeting_config.topic,
            goal=meeting_config.goal,
            context=meeting_config.context,
            instructions=meeting_config.instructions,
        )
        self._orchestrator.set_transcript_status_provider(lambda: self._human_transcript_status)

        self._wire_orchestrator()
        self._wire_mixer()
        self._init_agent_sessions()
        asyncio.create_task(self._mark_meeting_active())
        self._start_idle_watch()

    def touch_activity(self) -> None:
        if self._destroyed:
            return
        self._last_activity_at = time.time() * 1000

    def _on_audio_warning(self, remaining: int) -> None:
        self._send_to_client(
            {
                "type": "AUDIO_LIMIT_WARNING",
                "remainingSeconds": remaining,
                "timestamp": int(time.time() * 1000),
            }
        )

    def _on_audio_limit(self) -> None:
        self._pending_audio_limit_end = True
        if self._orchestrator.get_state() != "AGENT_SPEAKING":
            self.request_user_end("audio_limit")

    async def _idle_watch(self) -> None:
        while not self._destroyed:
            await asyncio.sleep(30)
            if self._destroyed:
                return
            if time.time() * 1000 - self._last_activity_at >= self.idle_timeout_ms:
                log.info("Meeting %s idle for %sms — ending", self.meeting_id, self.idle_timeout_ms)
                self.request_user_end("idle")

    def _start_idle_watch(self) -> None:
        self.touch_activity()
        self._idle_task = asyncio.create_task(self._idle_watch())

    async def _mark_meeting_active(self) -> None:
        try:
            sb = get_supabase()
            query = sb.table("meetings").select("started_at").eq("id", self.meeting_id)
            if self.config.user_id:
                query = query.eq("user_id", self.config.user_id)
            else:
                query = query.eq("is_guest", True)

            row = query.maybe_single().execute().data
            started_at = (row or {}).get("started_at")
            patch: dict[str, Any] = {"status": "active"}
            if not started_at:
                patch["started_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

            sb.table("meetings").update(patch).eq("id", self.meeting_id).execute()
        except Exception as exc:
            log.warn("Failed to mark meeting active: %s", exc)

    def _wire_orchestrator(self) -> None:
        self._orchestrator.on(
            "stop_client_audio",
            lambda epoch: self._send_to_client({"type": "STOP_CLIENT_AUDIO", "epoch": epoch}),
        )
        self._orchestrator.on("agent_speaking_start", self._on_agent_speaking_start)
        self._orchestrator.on("agent_speaking_end", self._on_agent_speaking_end)
        self._orchestrator.on("transcript", self._on_orchestrator_transcript)
        self._orchestrator.on(
            "state_change",
            lambda prev, nxt: self._send_to_client(
                {
                    "type": "STATE_CHANGE",
                    "prev": prev,
                    "next": nxt,
                    "timestamp": int(time.time() * 1000),
                }
            ),
        )
        self._orchestrator.on(
            "human_invited",
            lambda agent_id, agent_name: self._send_to_client(
                {
                    "type": "HUMAN_INVITED",
                    "agentId": agent_id,
                    "agentName": agent_name,
                    "timestamp": int(time.time() * 1000),
                }
            ),
        )
        self._orchestrator.on(
            "human_turn_ready",
            lambda stt_notice=None: self._send_to_client(
                {
                    "type": "HUMAN_TURN_READY",
                    "timestamp": int(time.time() * 1000),
                    **({"sttNotice": stt_notice} if stt_notice else {}),
                }
            ),
        )

    def _on_agent_speaking_start(self, agent_id: str, agent_name: str) -> None:
        if self._audio_usage and self._audio_usage.should_block():
            return
        self._send_to_client(
            {"type": "AGENT_SPEAKING_START", "agentId": agent_id, "agentName": agent_name}
        )

    def _on_agent_speaking_end(self, agent_id: str) -> None:
        self._send_to_client({"type": "AGENT_SPEAKING_END", "agentId": agent_id})
        if self._pending_audio_limit_end:
            self.request_user_end("audio_limit")

    def _on_orchestrator_transcript(
        self,
        agent_id: str,
        agent_name: str,
        text: str,
        partial: bool = False,
        addressee: Any = None,
        reply_to: Any = None,
    ) -> None:
        metadata: dict[str, Any] = {}
        if addressee is not None:
            metadata["addressee"] = asdict(addressee) if hasattr(addressee, "__dataclass_fields__") else addressee
        if reply_to is not None:
            metadata["replyTo"] = asdict(reply_to) if hasattr(reply_to, "__dataclass_fields__") else reply_to

        self._persist_transcript(
            {
                "speakerId": agent_id,
                "speakerName": agent_name,
                "speakerType": "human" if agent_id == "human" else "agent",
                "message": text,
                "timestamp": int(time.time() * 1000),
                "partial": partial,
                "metadata": metadata,
            }
        )
        payload: dict[str, Any] = {
            "type": "TRANSCRIPT",
            "agentId": agent_id,
            "agentName": agent_name,
            "text": text,
            "timestamp": int(time.time() * 1000),
            "partial": bool(partial),
        }
        if addressee is not None:
            payload["addressee"] = metadata.get("addressee")
        if reply_to is not None:
            payload["replyTo"] = metadata.get("replyTo")
        self._send_to_client(payload)

    def _wire_mixer(self) -> None:
        def on_client_audio(base64_chunk: str, agent_id: str) -> None:
            if not self._client or not _ws_open(self._client.ws):
                return
            self.touch_activity()

            audio_bytes = base64.b64decode(base64_chunk)
            if self._audio_usage:
                self._audio_usage.add_agent(len(audio_bytes))
            self._s3_uploader.append_pcm("agent", agent_id, audio_bytes)

            agent_index = next((i for i, a in enumerate(self.agents) if a.id == agent_id), 0)
            if agent_index < 0:
                agent_index = 0
            frame = bytes([agent_index & 0xFF]) + struct.pack("<H", get_playout_epoch() & 0xFFFF) + audio_bytes
            asyncio.create_task(self._send_binary(frame))

        self._mixer.on_client_audio(on_client_audio)

    async def _send_binary(self, data: bytes) -> None:
        if self._client and _ws_open(self._client.ws):
            await self._client.ws.send_bytes(data)

    def _init_agent_sessions(self) -> None:
        for agent_config in self.agents:
            session = PipelineAgentSession(agent_config, self.agents, self.config.human_name)
            self._agent_sessions.append(session)
            self._mixer.register_agent(session)
            self._orchestrator.register_agent(
                session,
                agent_config.name,
                agent_config.system_prompt,
                agent_config.role_summary,
                agent_config.peer_profile,
            )

            def on_delta(delta: str, agent_id: str, name: str = agent_config.name) -> None:
                self.touch_activity()
                self._send_to_client(
                    {
                        "type": "TRANSCRIPT_DELTA",
                        "agentId": agent_id,
                        "agentName": name,
                        "delta": delta,
                        "timestamp": int(time.time() * 1000),
                    }
                )

            session.on("transcript_delta", on_delta)
            session.connect()

    def _persist_transcript(self, entry: dict[str, Any]) -> None:
        if not str(entry.get("message", "")).strip() or entry.get("partial"):
            return
        self.touch_activity()
        from council_backend.integrations.transcript_persister import TranscriptBufferEntry

        self._transcript_persister.append(
            TranscriptBufferEntry(
                speaker_id=str(entry.get("speakerId", "")),
                speaker_name=str(entry.get("speakerName", "")),
                speaker_type=str(entry.get("speakerType", "agent")),
                message=str(entry.get("message", "")),
                timestamp=int(entry.get("timestamp", 0)),
                partial=bool(entry.get("partial")),
                metadata=entry.get("metadata") or {},
            )
        )

    def attach_client(self, client: RoomClient) -> None:
        self._client = client
        self.touch_activity()
        reset_playout_epoch()
        asyncio.create_task(self._send_room_ready_delayed())

    async def _send_room_ready_delayed(self) -> None:
        await asyncio.sleep(0.2)
        agent_meta = [
            {"id": a.id, "name": a.name, "voice": a.voice, "color": a.color} for a in self.agents
        ]
        self._send_to_client(
            {
                "type": "ROOM_READY",
                "agents": agent_meta,
                "meetingId": self.meeting_id,
                "humanName": self.config.human_name,
                "isGuest": self.config.is_guest,
                "refinedPrompt": self.config.refined_prompt,
                "playoutEpoch": get_playout_epoch(),
            }
        )

    def detach_client(self) -> None:
        self._client = None
        asyncio.create_task(self._transcript_persister.flush())

    def get_client(self) -> RoomClient | None:
        return self._client

    def evict_client(self) -> None:
        existing = self._client
        if not existing:
            return
        self._client = None
        if _ws_open(existing.ws):
            asyncio.create_task(existing.ws.close(code=1000, reason="Replaced by new connection"))

    def has_client(self) -> bool:
        return self._client is not None and _ws_open(self._client.ws)

    @property
    def user_id(self) -> str | None:
        return self.config.user_id

    def _send_to_client(self, event: dict[str, Any]) -> None:
        if self._client and _ws_open(self._client.ws):
            asyncio.create_task(self._client.ws.send_json(event))

    def _deliver_human_transcript(self, text: str | None, meta: Any) -> None:
        if self._human_transcript_delivered:
            return
        self._human_transcript_delivered = True
        self._human_transcript_status = getattr(meta, "detail", str(meta))

        if self._audio_usage and self._audio_usage.should_block():
            from types import SimpleNamespace

            blocked = SimpleNamespace(
                source="error",
                detail="guest audio limit reached before transcript could be used",
            )
            self._human_transcript_status = blocked.detail
            self._orchestrator.on_human_transcript(None, blocked)
            self.request_user_end("audio_limit")
            return

        self._orchestrator.on_human_transcript(text, meta)
        if text and text.strip():
            self._persist_transcript(
                {
                    "speakerId": "human",
                    "speakerName": self.config.human_name,
                    "speakerType": "human",
                    "message": text.strip(),
                    "timestamp": int(time.time() * 1000),
                }
            )
            self._send_to_client(
                {
                    "type": "TRANSCRIPT",
                    "agentId": "human",
                    "agentName": self.config.human_name,
                    "text": text.strip(),
                    "timestamp": int(time.time() * 1000),
                }
            )
            log.info('Human transcript (%s): "%s"', getattr(meta, "source", ""), text)
        else:
            log.warn(
                "Human transcript empty (%s): %s",
                getattr(meta, "source", ""),
                getattr(meta, "detail", ""),
            )

    def handle_message(self, data: bytes | str, is_binary: bool) -> None:
        if is_binary:
            if self._audio_usage and self._audio_usage.should_block():
                return
            self.touch_activity()
            audio_buf = data if isinstance(data, bytes) else data.encode()
            if self._human_segment_transcriber:
                self._human_segment_transcriber.append_chunk(audio_buf)
            if self._audio_usage:
                self._audio_usage.add_human(len(audio_buf))
            self._s3_uploader.append_pcm("human", "human", audio_buf)
            self._mixer.route_human_audio(audio_buf)
            return

        try:
            event = json.loads(data)
        except (json.JSONDecodeError, TypeError):
            return

        event_type = event.get("type")
        if event_type == "START_SPEECH":
            if self._audio_usage and self._audio_usage.should_block():
                return
            self.touch_activity()
            if self._human_segment_transcriber:
                self._human_segment_transcriber.abort()
            self._human_segment_transcriber = None
            self._human_transcript_delivered = False
            report = _parse_playback_report(event.get("playbackReport"))
            new_epoch = bump_playout_epoch()
            self._session_recorder.mark_ptt_start()
            self._orchestrator.on_human_speech_start(report, new_epoch)
            self._human_segment_transcriber = HumanSegmentTranscriber(
                on_first_segment_submit=self._session_recorder.mark_stt_submit,
            )
            return

        if event_type == "END_SPEECH":
            if self._audio_usage and self._audio_usage.should_block():
                self.request_user_end("audio_limit")
                return
            self.touch_activity()
            transcriber = self._human_segment_transcriber
            self._human_segment_transcriber = None
            byte_count = transcriber.bytes_received if transcriber else 0
            chunk_count = transcriber.chunk_count if transcriber else 0
            self._session_recorder.mark_ptt_end(chunk_count, byte_count)
            settings = get_settings()
            self._orchestrator.on_human_speech_end(
                estimate_final_stt_timeout_ms(settings.human_stt_timeout_ms)
            )
            self._human_transcript_status = (
                f"awaiting Sarvam STT ({chunk_count} chunks, {byte_count} bytes)"
            )

            if not transcriber or byte_count == 0:
                self._session_recorder.mark_stt_result(
                    None, "none", "no audio chunks captured on END_SPEECH"
                )
                from types import SimpleNamespace

                self._deliver_human_transcript(
                    None,
                    SimpleNamespace(
                        source="none",
                        detail="no audio chunks captured on END_SPEECH",
                    ),
                )
                return

            async def _finalize() -> None:
                try:
                    text, meta = await transcriber.finalize()
                    self._human_transcript_status = meta.get("detail", "")
                    self._session_recorder.mark_stt_result(
                        text,
                        meta.get("source", "none"),
                        meta.get("detail", ""),
                    )
                    from types import SimpleNamespace

                    self._deliver_human_transcript(
                        text, SimpleNamespace(**meta)
                    )
                except Exception as exc:
                    detail = f"transcription promise rejected: {exc}"
                    self._human_transcript_status = detail
                    log.warn(detail)
                    self._session_recorder.mark_stt_result(None, "error", detail)
                    if not self._human_transcript_delivered:
                        from types import SimpleNamespace

                        self._deliver_human_transcript(
                            None, SimpleNamespace(source="error", detail=detail)
                        )

            asyncio.create_task(_finalize())
            return

        if event_type == "PING":
            self.touch_activity()
            if self._client and _ws_open(self._client.ws):
                asyncio.create_task(
                    self._client.ws.send_json({"type": "PONG", "ts": int(time.time() * 1000)})
                )
            return

        if event_type == "END_MEETING":
            self.request_user_end("user")

    def request_user_end(self, reason: MeetingEndReason) -> None:
        if self._destroyed:
            return
        self._send_to_client({"type": "MEETING_ENDED", "reason": reason})
        ws = self._client.ws if self._client else None
        self.detach_client()
        self.on_permanent_end(reason)
        if ws and _ws_open(ws):
            close_reason = {
                "idle": "Meeting idle timeout",
                "audio_limit": "Audio limit reached",
                "user": "Meeting ended",
            }[reason]
            asyncio.create_task(ws.close(code=1000, reason=close_reason))

    async def destroy(self, *, mark_ended: bool) -> None:
        if self._destroyed:
            return
        self._destroyed = True

        if self._idle_task:
            self._idle_task.cancel()
            self._idle_task = None

        self._session_recorder.flush()
        unregister_persister(self._transcript_persister)
        await self._transcript_persister.destroy()
        if self._audio_usage:
            await self._audio_usage.destroy()
        await self._s3_uploader.destroy()

        self._orchestrator.destroy()
        self._mixer.destroy()
        for session in self._agent_sessions:
            session.destroy()
        self._agent_sessions = []
        reset_playout_epoch()

        if mark_ended:
            try:
                sb = get_supabase()
                sb.table("meetings").update(
                    {"status": "ended", "ended_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                ).eq("id", self.meeting_id).execute()
            except Exception as exc:
                log.warn("Failed to mark meeting ended: %s", exc)

        log.info("Room %s destroyed (markEnded=%s)", self.meeting_id, mark_ended)


class RoomManager:
    def __init__(self) -> None:
        self._rooms: dict[str, ConferenceRoom] = {}
        self._accepting_new_meetings = True

    def set_accepting_new_meetings(self, accept: bool) -> None:
        self._accepting_new_meetings = accept

    def can_accept_new_meetings(self) -> bool:
        return self._accepting_new_meetings

    def get_room(self, meeting_id: str) -> ConferenceRoom | None:
        return self._rooms.get(meeting_id)

    def create_room(self, config: MeetingConfig) -> ConferenceRoom:
        if not self._accepting_new_meetings:
            raise RuntimeError("Server is shutting down — not accepting new meetings")
        existing = self._rooms.get(config.meeting_id)
        if existing:
            return existing

        settings = get_settings()
        room = ConferenceRoom(
            config,
            ConferenceRoomCallbacks(
                on_permanent_end=lambda reason: asyncio.create_task(
                    self.end_meeting_permanently(config.meeting_id, reason)
                )
            ),
            settings.meeting_idle_timeout_ms,
        )
        self._rooms[config.meeting_id] = room
        return room

    async def destroy_room(self, meeting_id: str, *, mark_ended: bool) -> None:
        room = self._rooms.pop(meeting_id, None)
        if room:
            await room.destroy(mark_ended=mark_ended)

    async def end_meeting_permanently(self, meeting_id: str, _reason: MeetingEndReason) -> None:
        await self.destroy_room(meeting_id, mark_ended=True)

    async def destroy_all(self) -> None:
        ids = list(self._rooms.keys())
        await asyncio.gather(*(self.destroy_room(mid, mark_ended=True) for mid in ids))

    @property
    def active_room_count(self) -> int:
        return len(self._rooms)

    def end_meeting(self, meeting_id: str, user_id: str) -> bool:
        room = self._rooms.get(meeting_id)
        if not room or room.user_id != user_id:
            return False
        room.request_user_end("user")
        return True


room_manager = RoomManager()
