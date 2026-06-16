"""Pipeline agent session: TTS-only spoken turns from pre-generated routing text.
Ports server/pipelineAgentSession.ts; emits lifecycle events via on()/emit() callbacks.
"""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from typing import Any, Callable, Literal, Protocol

from council_backend.conference.types import AgentConfig
from council_backend.logging import get_logger
from council_backend.pipeline.tts import pcm_to_base64_chunks, synthesize_for_agent
from council_backend.utils.pcm import PCM16_BYTES_PER_MS

log = get_logger("PIPELINE")

SessionState = Literal["CONNECTING", "READY", "SPEAKING", "CLOSED"]
ResponseStatus = Literal["completed", "cancelled", "failed"]

_SENTENCE_END = re.compile(r"([.!?]+)\s+")


class PipelineHooks(Protocol):
    def on_gemini_start(self) -> None: ...

    def on_gemini_end(self, text: str) -> None: ...

    def on_tts_start(self) -> None: ...

    def on_tts_end(self, pcm_bytes: int) -> None: ...

    def on_first_audio_sent(self) -> None: ...

    def on_last_audio_sent(self) -> None: ...

    def on_done(self, status: ResponseStatus) -> None: ...


EventHandler = Callable[..., Any]


def split_into_speech_chunks(text: str, min_chunk_chars: int = 10) -> list[str]:
    trimmed = re.sub(r"\s+", " ", text).strip()
    if not trimmed:
        return []

    parts: list[str] = []
    last_index = 0
    for match in _SENTENCE_END.finditer(trimmed):
        end = match.start() + len(match.group(1))
        sentence = trimmed[last_index:end].strip()
        if sentence:
            parts.append(sentence)
        last_index = match.end()

    tail = trimmed[last_index:].strip()
    if tail:
        if len(tail) < min_chunk_chars and parts:
            parts[-1] = f"{parts[-1]} {tail}".strip()
        else:
            parts.append(tail)

    return parts or [trimmed]


class PipelineAgentSession:
    """TTS-only agent session — spoken text comes from merged-turn routing."""

    def __init__(
        self,
        config: AgentConfig,
        all_agents: list[AgentConfig],
        human_name: str = "You",
    ) -> None:
        self.config = config
        self.agent_id = config.id
        self.state: SessionState = "CONNECTING"
        self._all_agents = all_agents
        self._human_name = human_name
        self._destroyed = False
        self._turn_task: asyncio.Task | None = None
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)

        self._conversation_history: list[dict[str, str]] = []
        self._current_transcript_text = ""
        self._last_completed_transcript = ""
        self._current_response_audio_bytes = 0
        self._last_completed_audio_bytes = 0

    def on(self, event: str, handler: EventHandler) -> None:
        self._handlers[event].append(handler)

    def emit(self, event: str, *args: Any, **kwargs: Any) -> None:
        for handler in list(self._handlers.get(event, [])):
            handler(*args, **kwargs)

    def connect(self) -> None:
        if self._destroyed:
            return
        self.state = "READY"
        self.emit("ready")
        log.info("%s session READY", self.agent_id)

    def destroy(self) -> None:
        self._destroyed = True
        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()
        self.state = "CLOSED"
        log.info("%s session destroyed", self.agent_id)

    def append_audio(self, _audio_buffer: bytes) -> None:
        pass

    def append_audio_base64(self, _base64: str) -> None:
        pass

    def clear_audio_buffer(self) -> None:
        pass

    def inject_table_speech(self, speaker_label: str, text: str) -> None:
        trimmed = text.strip()
        if not trimmed:
            return
        self._conversation_history.append({"role": "user", "text": f"{speaker_label}: {trimmed}"})
        if len(self._conversation_history) > 48:
            self._conversation_history = self._conversation_history[-48:]

    def commit_audio_buffer(self) -> bool:
        return False

    def trigger_response(
        self,
        *,
        pre_generated_text: str,
        hooks: PipelineHooks | None = None,
    ) -> None:
        if self._destroyed or self.state == "SPEAKING":
            return

        text = pre_generated_text.strip()
        if not text:
            log.error("%s trigger_response missing pre_generated_text", self.agent_id)
            self.emit("response_done", "failed", self.agent_id)
            return

        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()

        self.state = "SPEAKING"
        self._current_transcript_text = ""
        self._current_response_audio_bytes = 0

        self._turn_task = asyncio.create_task(self._run_pipeline(text, hooks))

    async def _run_pipeline(self, text: str, hooks: PipelineHooks | None) -> None:
        is_first_audio = True
        total_pcm_bytes = 0
        try:
            self._current_transcript_text = text
            self._last_completed_transcript = text
            self.emit("transcript_delta", text, self.agent_id)
            self.emit("transcript_done", text, self.agent_id)

            if hooks:
                hooks.on_tts_start()

            for sentence in split_into_speech_chunks(text):
                if self._destroyed or self._is_cancelled():
                    break

                pcm = await synthesize_for_agent(sentence, self.config)
                total_pcm_bytes += len(pcm)

                if self._destroyed or self._is_cancelled():
                    break

                for chunk in pcm_to_base64_chunks(pcm):
                    if self._destroyed or self._is_cancelled():
                        break
                    if is_first_audio:
                        if hooks:
                            hooks.on_first_audio_sent()
                        is_first_audio = False
                    self.emit("audio_delta", chunk, self.agent_id)

            if hooks:
                hooks.on_tts_end(total_pcm_bytes)

            if self._destroyed or self._is_cancelled():
                if hooks:
                    hooks.on_done("cancelled")
                self.state = "READY"
                return

            self._current_response_audio_bytes = total_pcm_bytes
            self._last_completed_audio_bytes = total_pcm_bytes

            if not is_first_audio and hooks:
                hooks.on_last_audio_sent()

            if text.strip():
                self._conversation_history.append({"role": "model", "text": text})

            self.state = "READY"
            if hooks:
                hooks.on_done("completed")
            self.emit("response_done", "completed", self.agent_id)
        except asyncio.CancelledError:
            if hooks:
                hooks.on_done("cancelled")
            self.state = "READY"
            raise
        except Exception as exc:
            if not self._is_cancelled():
                log.error("%s pipeline failed: %s", self.agent_id, exc)
                self.emit("error", exc, self.agent_id)
            if hooks:
                hooks.on_done("cancelled" if self._is_cancelled() else "failed")
            self.state = "READY"
            self.emit("response_done", "failed", self.agent_id)

    def _is_cancelled(self) -> bool:
        return self._turn_task is not None and self._turn_task.cancelled()

    def cancel_response(self) -> None:
        if self.state != "SPEAKING":
            return
        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()
        self.state = "READY"
        self._current_transcript_text = ""
        self._current_response_audio_bytes = 0

    def force_cancel_response(self) -> None:
        self.cancel_response()

    def rollback_assistant_audio(
        self,
        mode: Literal["delete", "truncate"],
        audio_end_ms: int | None = None,
    ) -> None:
        del mode, audio_end_ms
        if (
            self._conversation_history
            and self._conversation_history[-1].get("role") == "model"
        ):
            self._conversation_history.pop()
        self._current_transcript_text = ""
        self._current_response_audio_bytes = 0

    def get_last_transcript(self) -> str:
        return self._last_completed_transcript or self._current_transcript_text

    def get_transcript_up_to_ms(self, audio_end_ms: int) -> str:
        text = self._current_transcript_text or self._last_completed_transcript
        nbytes = self._current_response_audio_bytes or self._last_completed_audio_bytes
        if not text or nbytes <= 0 or audio_end_ms <= 0:
            return ""

        total_ms = nbytes // PCM16_BYTES_PER_MS
        if total_ms <= 0:
            return ""

        ratio = min(1.0, audio_end_ms / total_ms)
        if ratio >= 0.995:
            return text

        cut_len = int(len(text) * ratio)
        if cut_len < len(text):
            last_space = text.rfind(" ", 0, cut_len)
            if last_space > cut_len * 0.5:
                cut_len = last_space

        partial = text[:cut_len].strip()
        return f"{partial}…" if partial else ""


AgentSession = PipelineAgentSession
