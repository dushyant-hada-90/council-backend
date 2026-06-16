"""Conference FSM: human PTT, agent turns, Gemini routing, interrupt rollback.
Ports server/orchestrator.ts; uses pipeline.next_speaker_router for turn-taking.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Literal

from council_backend.conference.agent_turn import AgentSession, PipelineHooks
from council_backend.conference.mixer import AudioMixer
from council_backend.conference.types import InterruptPlaybackReport
from council_backend.logging import get_logger
from council_backend.pipeline.next_speaker_router import (
    ConversationTurn,
    pick_speaker_and_respond_with_gemini,
    request_handoff_with_gemini,
)
from council_backend.settings import get_settings

log = get_logger("ORCHESTRATOR")

OrchestratorState = Literal["IDLE", "HUMAN_SPEAKING", "DECIDING", "AGENT_SPEAKING"]
EventHandler = Callable[..., Any]


@dataclass
class TranscriptAddresseeMeta:
    kind: Literal["everyone", "human", "agent"]
    name: str | None = None


@dataclass
class TranscriptReplyToMeta:
    kind: Literal["human", "agent"]
    name: str


@dataclass
class _AgentRecord:
    id: str
    name: str
    session: AgentSession
    system_prompt: str
    role_summary: str
    peer_profile: str
    selection_weight: float = 1.0
    last_spoke_at: float = 0.0
    speak_count: int = 0


class Orchestrator:
    """Finite state machine controlling who speaks, when, and for how long."""

    CHAIN_REACTION_DELAY_MS = 900

    def __init__(
        self,
        mixer: AudioMixer,
        recorder: Any | None = None,
        *,
        human_name: str = "You",
        max_ai_turns_before_human: int | None = None,
        topic: str = "",
        goal: str = "",
        context: str = "",
        instructions: str = "",
    ) -> None:
        settings = get_settings()
        self._state: OrchestratorState = "IDLE"
        self._agents: list[_AgentRecord] = []
        self._mixer = mixer
        self._active_agent: _AgentRecord | None = None
        self._silence_task: asyncio.Task | None = None
        self._chain_task: asyncio.Task | None = None
        self._transcript_fallback_task: asyncio.Task | None = None
        self._silence_timeout_ms = settings.post_transcript_silence_ms
        self._agents_completed_this_round: list[str] = []
        self._awaiting_human_transcript = False
        self._transcript_fallback_ms = settings.human_stt_timeout_ms
        self._transcript_status_provider: Callable[[], str] | None = None
        self._last_human_transcript: str | None = None
        self._handoff_turn_active = False
        self._conversation_turns: list[ConversationTurn] = []
        self._max_conversation_turns = 24
        self._last_finished_speaker_id: str | None = None
        self._routing_enabled = True
        self._recorder = recorder
        self._human_name = human_name
        self._meeting_topic = topic
        self._meeting_goal = goal
        self._meeting_context = context
        self._meeting_instructions = instructions
        self._max_ai_turns_before_human = (
            max_ai_turns_before_human or settings.max_ai_turns_before_human
        )
        self._ai_turns_since_human = 0
        self._selection_generation = 0
        self._selection_in_progress = False
        self._active_turn_context: Literal["human_turn", "chain"] = "chain"
        self._reply_chain_from_id: str | None = None
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)
        self._latency_timers: dict[str, float] = {}

        log.info("Gemini next-speaker router enabled")

    def on(self, event: str, handler: EventHandler) -> None:
        self._handlers[event].append(handler)

    def emit(self, event: str, *args: Any, **kwargs: Any) -> None:
        for handler in list(self._handlers.get(event, [])):
            handler(*args, **kwargs)

    def set_transcript_status_provider(self, provider: Callable[[], str]) -> None:
        self._transcript_status_provider = provider

    def register_agent(
        self,
        session: AgentSession,
        name: str,
        system_prompt: str = "",
        role_summary: str = "",
        peer_profile: str = "",
    ) -> None:
        record = _AgentRecord(
            id=session.agent_id,
            name=name,
            session=session,
            system_prompt=system_prompt,
            role_summary=role_summary,
            peer_profile=peer_profile,
        )
        self._agents.append(record)

        session.on("response_done", lambda status, agent_id: self._on_response_done(status, agent_id))
        session.on(
            "audio_delta",
            lambda _delta, agent_id: self._recorder.record_first_audio_delta(agent_id)
            if self._recorder
            else None,
        )
        session.on(
            "transcript_done",
            lambda text, agent_id: self._on_transcript_done(text, agent_id),
        )
        session.on("error", lambda err, agent_id: self._on_agent_error(err, agent_id))

        log.info("Registered agent: %s (%s)", session.agent_id, name)

    def on_human_speech_start(
        self,
        playback_report: InterruptPlaybackReport | None = None,
        playout_epoch: int | None = None,
    ) -> None:
        log.info("Human speech START detected.")
        self._clear_silence_timer()
        self._clear_chain_timer()
        self._clear_transcript_fallback_timer()
        self._awaiting_human_transcript = False
        self._handoff_turn_active = False
        self._last_human_transcript = None
        self._ai_turns_since_human = 0
        self._agents_completed_this_round = []
        self._selection_generation += 1

        if self._selection_in_progress:
            self._selection_in_progress = False

        self._handle_interrupt(playback_report, playout_epoch)
        self._transition_to("HUMAN_SPEAKING", "human PTT")

    def _handle_interrupt(
        self,
        report: InterruptPlaybackReport | None = None,
        playout_epoch: int | None = None,
    ) -> None:
        interrupted_agent = self._active_agent
        self._active_agent = None
        self._handoff_turn_active = False

        self.emit("stop_client_audio", playout_epoch or 0)

        for agent in self._agents:
            agent.session.force_cancel_response()

        self._mixer.clear_all_buffers()

        if report and report.partial:
            partial_agent = self._find_agent(report.partial.agent_id)
            if partial_agent:
                partial_text = partial_agent.session.get_transcript_up_to_ms(
                    report.partial.audio_end_ms
                )
                if partial_text:
                    if self._recorder:
                        self._recorder.record_turn(
                            speaker_id=report.partial.agent_id,
                            speaker=partial_agent.name,
                            role="agent",
                            text=partial_text,
                            partial=True,
                        )
                    self.emit(
                        "transcript",
                        report.partial.agent_id,
                        partial_agent.name,
                        partial_text,
                        True,
                    )

        rollback_summary = self._summarize_rollback(report, interrupted_agent)

        if report:
            self._rollback_unheard_context(report, interrupted_agent)
        else:
            for agent_id in self._agents_completed_this_round:
                agent = self._find_agent(agent_id)
                if agent:
                    agent.session.rollback_assistant_audio("delete")
            if interrupted_agent and interrupted_agent.id not in self._agents_completed_this_round:
                interrupted_agent.session.rollback_assistant_audio("delete")

        if interrupted_agent:
            self.emit("agent_speaking_end", interrupted_agent.id)
            self.emit("system_event", "INTERRUPTED: playback flushed, context rolled back")

        if self._recorder:
            self._recorder.record_interrupt(
                playout_epoch=playout_epoch or 0,
                interrupted_by="human",
                active_agent_id=interrupted_agent.id if interrupted_agent else None,
                active_agent_name=interrupted_agent.name if interrupted_agent else None,
                playback_report=report,
                rollback=rollback_summary,
                agents_completed_this_round=list(self._agents_completed_this_round),
            )

        self._agents_completed_this_round = []

    def _summarize_rollback(
        self,
        report: InterruptPlaybackReport | None,
        active_agent: _AgentRecord | None,
    ) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []

        def push(agent_id: str, mode: str, audio_end_ms: int | None = None) -> None:
            agent = self._find_agent(agent_id)
            entry: dict[str, Any] = {
                "agentId": agent_id,
                "agentName": agent.name if agent else agent_id,
                "mode": mode,
            }
            if audio_end_ms is not None:
                entry["audioEndMs"] = audio_end_ms
            actions.append(entry)

        if not report:
            for agent_id in self._agents_completed_this_round:
                push(agent_id, "delete")
            if active_agent and active_agent.id not in self._agents_completed_this_round:
                push(active_agent.id, "delete")
            return actions

        heard_set = set(report.fully_heard)
        if report.partial:
            heard_set.add(report.partial.agent_id)
        unheard_set = set(report.unheard)

        for agent_id in self._agents_completed_this_round:
            if agent_id in unheard_set:
                push(agent_id, "delete")
            elif report.partial and report.partial.agent_id == agent_id:
                push(agent_id, "truncate", report.partial.audio_end_ms)
            elif agent_id not in heard_set:
                push(agent_id, "delete")

        if active_agent and active_agent.id not in self._agents_completed_this_round:
            if report.partial and report.partial.agent_id == active_agent.id:
                push(active_agent.id, "truncate", report.partial.audio_end_ms)
            else:
                push(active_agent.id, "delete")

        return actions

    def _rollback_unheard_context(
        self,
        report: InterruptPlaybackReport,
        active_agent: _AgentRecord | None,
    ) -> None:
        heard_set = set(report.fully_heard)
        if report.partial:
            heard_set.add(report.partial.agent_id)
        unheard_set = set(report.unheard)

        for agent_id in self._agents_completed_this_round:
            agent = self._find_agent(agent_id)
            if not agent:
                continue
            if agent_id in unheard_set:
                agent.session.rollback_assistant_audio("delete")
                log.info("Rolled back unheard response from %s", agent.name)
            elif report.partial and report.partial.agent_id == agent_id:
                agent.session.rollback_assistant_audio("truncate", report.partial.audio_end_ms)
                log.info(
                    "Truncated %s's response at %sms",
                    agent.name,
                    report.partial.audio_end_ms,
                )
            elif agent_id not in heard_set:
                agent.session.rollback_assistant_audio("delete")
                log.info("Rolled back unreported response from %s", agent.name)

        if active_agent and active_agent.id not in self._agents_completed_this_round:
            if report.partial and report.partial.agent_id == active_agent.id:
                active_agent.session.rollback_assistant_audio(
                    "truncate", report.partial.audio_end_ms
                )
            else:
                active_agent.session.rollback_assistant_audio("delete")

    def on_human_speech_end(self, stt_timeout_ms: int | None = None) -> None:
        if self._state != "HUMAN_SPEAKING":
            return

        timeout_ms = stt_timeout_ms if stt_timeout_ms is not None else self._transcript_fallback_ms
        log.info(
            "Human speech END — awaiting transcript before selecting responder… (STT timeout %sms)",
            timeout_ms,
        )
        self._agents_completed_this_round = []
        self._awaiting_human_transcript = True
        self._transition_to("DECIDING", "human released PTT")

        self._clear_transcript_fallback_timer()
        self._transcript_fallback_task = asyncio.create_task(
            self._transcript_fallback(timeout_ms)
        )

    async def _transcript_fallback(self, timeout_ms: int) -> None:
        await asyncio.sleep(timeout_ms / 1000)
        if not self._awaiting_human_transcript or self._state != "DECIDING":
            return
        self._awaiting_human_transcript = False
        status = self._transcript_status_provider() if self._transcript_status_provider else "STT status unknown"
        log.warn("Transcript fallback after %sms — selecting responder without text. %s", timeout_ms, status)
        if self._recorder:
            self._recorder.mark_stt_timed_out()
        self._schedule_agent_selection()

    def on_human_transcript(self, text: str | None, meta: Any | None = None) -> None:
        if not self._awaiting_human_transcript or self._state != "DECIDING":
            return

        self._awaiting_human_transcript = False
        self._clear_transcript_fallback_timer()

        if not (text and text.strip()):
            if meta:
                log.warn("Human transcript empty (%s): %s", getattr(meta, "source", meta), getattr(meta, "detail", ""))
            self._last_human_transcript = None
            self._transition_to("IDLE", "empty transcript")
            detail = (getattr(meta, "detail", None) or "").strip()
            notice = (
                f"STT: {detail}"
                if detail and re.search(r"no audio|too short|silent", detail, re.I)
                else "STT: no transcript — try again"
            )
            self.emit("system_event", notice)
            self.emit("human_turn_ready", notice)
            return

        self._last_human_transcript = text
        self._append_conversation_turn("human", "human", self._human_name, text)
        if self._recorder:
            self._recorder.record_turn(
                speaker_id="human",
                speaker=self._human_name,
                role="human",
                text=text.strip(),
            )
        log.info("Human transcript accepted — scheduling Gemini speaker selection")
        self._schedule_agent_selection()

    def _schedule_agent_selection(self) -> None:
        self._clear_silence_timer()
        self._silence_task = asyncio.create_task(self._silence_then_select())
        self._silence_task.add_done_callback(self._log_background_task_error)

    def _log_background_task_error(self, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            log.error("Background orchestrator task failed: %s", exc)

    async def _silence_then_select(self) -> None:
        await asyncio.sleep(self._silence_timeout_ms / 1000)
        await self._select_and_trigger_agent("human_turn")

    def _append_conversation_turn(
        self,
        role: Literal["human", "agent"],
        speaker_id: str,
        speaker: str,
        text: str,
    ) -> None:
        trimmed = text.strip()
        if not trimmed:
            return
        self._conversation_turns.append(
            ConversationTurn(role=role, speaker_id=speaker_id, speaker=speaker, text=trimmed)
        )
        if len(self._conversation_turns) > self._max_conversation_turns:
            self._conversation_turns = self._conversation_turns[-self._max_conversation_turns :]
        self._sync_turn_to_peer_sessions(role, speaker_id, speaker, trimmed)

    def _sync_turn_to_peer_sessions(
        self,
        role: Literal["human", "agent"],
        speaker_id: str,
        speaker: str,
        text: str,
    ) -> None:
        label = self._human_name if role == "human" else speaker
        for agent in self._agents:
            if agent.session.state == "CLOSED":
                continue
            if role == "agent" and agent.id == speaker_id:
                continue
            agent.session.inject_table_speech(label, text)

    def _build_meeting_metadata(self, agents: list[_AgentRecord]) -> dict[str, Any]:
        return {
            "humanName": self._human_name,
            "topic": self._meeting_topic,
            "goal": self._meeting_goal,
            "context": self._meeting_context,
            "instructions": self._meeting_instructions,
            "agents": [
                {
                    "name": a.name,
                    "systemPrompt": a.system_prompt,
                    "roleSummary": a.role_summary,
                    "peerProfile": a.peer_profile,
                }
                for a in agents
            ],
        }

    def _isolate_agent_input(self, selected: _AgentRecord) -> None:
        for agent in self._agents:
            if agent.id != selected.id:
                agent.session.clear_audio_buffer()

    async def _select_and_trigger_agent(
        self,
        selection_context: Literal["human_turn", "chain"] = "human_turn",
        *,
        after_human: bool | None = None,
        chain_record: dict[str, str] | None = None,
    ) -> None:
        if self._selection_in_progress:
            log.warn(
                "Duplicate selection blocked (context=%s, gen=%s)",
                selection_context,
                self._selection_generation,
            )
            return

        if any(a.session.state == "SPEAKING" for a in self._agents):
            log.warn("Selection blocked — agent still generating (context=%s)", selection_context)
            return

        self._selection_in_progress = True
        generation = self._selection_generation

        try:
            if not self._agents:
                log.warn("No agents registered — returning to IDLE.")
                self._transition_to("IDLE", "no agents")
                return

            ready_agents = [a for a in self._agents if a.session.state != "CLOSED"]
            if not ready_agents:
                log.warn("All agents closed — returning to IDLE.")
                self._transition_to("IDLE", "all agents closed")
                return

            selected_agent: _AgentRecord | None = None
            selection_label = ""
            gemini_pick_reason: str | None = None
            pre_generated_text: str | None = None
            after_human_flag = after_human if after_human is not None else selection_context == "human_turn"

            if self._routing_enabled:
                self.emit("system_event", "GEMINI: routing + generating response…")
                if self._recorder:
                    self._recorder.mark_routing_start(selection_context)

                pick = await pick_speaker_and_respond_with_gemini(
                    human_name=self._human_name,
                    turns=self._conversation_turns,
                    candidates=[
                        {
                            "id": a.id,
                            "name": a.name,
                            "system_prompt": a.system_prompt,
                            "role_summary": a.role_summary,
                            "peer_profile": a.peer_profile,
                        }
                        for a in ready_agents
                    ],
                    meeting_metadata=self._build_meeting_metadata(ready_agents),
                    after_human=after_human_flag,
                    last_speaker_id=self._last_finished_speaker_id,
                    last_transcript=chain_record.get("after_transcript") if chain_record else None,
                )

                if generation != self._selection_generation:
                    return

                if pick.get("source") == "gemini" and pick.get("kind") == "pause":
                    record = chain_record
                    if record and self._recorder:
                        self._recorder.record_chain(
                            after_speaker_id=record["after_speaker_id"],
                            after_speaker=record["after_speaker"],
                            after_transcript=record["after_transcript"],
                            chain_turn_count=self._ai_turns_since_human,
                            addressee_kind="everyone",
                            decision="pause",
                            source="gemini",
                            reason=pick.get("reason"),
                        )
                    reason = pick.get("reason")
                    self.emit(
                        "system_event",
                        f"GEMINI: chain pauses{' — ' + reason if reason else ''}",
                    )
                    after_id = (
                        (record or {}).get("after_speaker_id")
                        or self._last_finished_speaker_id
                        or ""
                    )
                    self._play_handoff_line(self._find_agent(after_id), pick.get("handoff", ""))
                    return

                if pick.get("source") == "gemini" and pick.get("kind") == "human":
                    if selection_context == "chain":
                        log.info("Gemini routed to Human — inviting human to speak.")
                        if self._recorder:
                            self._recorder.record_routing(
                                context="chain",
                                selected_speaker_id="human",
                                selected_speaker=self._human_name,
                                source="human_handoff",
                                reason=pick.get("reason"),
                                label=f"GEMINI: {self._human_name}'s turn"
                                + (f" — {pick['reason']}" if pick.get("reason") else ""),
                            )
                        self.emit(
                            "system_event",
                            f"GEMINI: {self._human_name}'s turn ({pick.get('reason') or 'natural pause'})",
                        )
                        self._active_agent = None
                        self._transition_to("IDLE", "gemini human turn")
                        self.emit("human_turn_ready")
                        self._last_human_transcript = None
                        return
                    log.warn(
                        "Gemini routed to %s after %s spoke (invalid on human_turn)%s",
                        self._human_name,
                        self._human_name,
                        f" — {pick['reason']}" if pick.get("reason") else "",
                    )

                if pick.get("source") == "gemini" and pick.get("kind") == "agent":
                    agent = self._find_agent(pick.get("agent_id", ""))
                    if agent and any(a.id == agent.id for a in ready_agents):
                        selected_agent = agent
                        gemini_pick_reason = pick.get("reason")
                        pre_generated_text = pick.get("response")
                        selection_label = f"GEMINI: {agent.name}" + (
                            f" — {gemini_pick_reason}" if gemini_pick_reason else ""
                        )
                        if not after_human_flag and chain_record and self._recorder:
                            self._recorder.record_chain(
                                after_speaker_id=chain_record["after_speaker_id"],
                                after_speaker=chain_record["after_speaker"],
                                after_transcript=chain_record["after_transcript"],
                                chain_turn_count=self._ai_turns_since_human,
                                addressee_kind="everyone",
                                decision="continue",
                                source="gemini",
                                reason=gemini_pick_reason,
                            )
                            self.emit(
                                "system_event",
                                f"GEMINI: chain continues{' — ' + gemini_pick_reason if gemini_pick_reason else ''}",
                            )
                elif pick.get("source") == "failed":
                    log.warn(
                        "Merged turn failed after retries%s",
                        f": {pick['reason']}" if pick.get("reason") else "",
                    )

            if not selected_agent or not (pre_generated_text and pre_generated_text.strip()):
                if generation != self._selection_generation:
                    return
                log.warn("No valid merged turn result — inviting human.")
                self.emit("system_event", "ROUTING: failed — human turn")
                self._transition_to("IDLE", "routing failed")
                self.emit("human_turn_ready")
                return

            if generation != self._selection_generation:
                return

            log.info("Selected agent: %s", selected_agent.name)
            self.emit("system_event", f"SELECTED: {selection_label}")

            if self._recorder:
                self._recorder.record_routing(
                    context=selection_context,
                    selected_speaker_id=selected_agent.id,
                    selected_speaker=selected_agent.name,
                    source="gemini",
                    reason=gemini_pick_reason,
                    label=selection_label,
                )
                self._recorder.mark_routing_result(
                    selected_agent.id,
                    selected_agent.name,
                    "merged_gemini",
                    gemini_pick_reason,
                    True,
                )

            self._isolate_agent_input(selected_agent)
            self._last_human_transcript = None
            self._trigger_agent_speech(selected_agent, pre_generated_text, selection_context)
        except Exception as exc:
            log.error("Agent selection failed: %s", exc)
            if self._state == "DECIDING":
                self._transition_to("IDLE", "selection error")
            self.emit("human_turn_ready")
        finally:
            self._selection_in_progress = False

    def _build_reply_to_meta(self) -> TranscriptReplyToMeta | None:
        if self._active_turn_context == "human_turn":
            return TranscriptReplyToMeta(kind="human", name=self._human_name)
        if self._reply_chain_from_id:
            prev = self._find_agent(self._reply_chain_from_id)
            if prev:
                return TranscriptReplyToMeta(kind="agent", name=prev.name)
        return None

    def _trigger_agent_speech(
        self,
        agent: _AgentRecord,
        pre_generated_text: str,
        turn_context: Literal["human_turn", "chain"] = "chain",
    ) -> None:
        self._active_turn_context = turn_context
        self._reply_chain_from_id = (
            self._last_finished_speaker_id if turn_context == "chain" else None
        )
        self._active_agent = agent
        self._transition_to("AGENT_SPEAKING", f"selected {agent.name}")

        agent.speak_count += 1
        agent.last_spoke_at = time.time() * 1000

        if turn_context == "human_turn" and self._recorder:
            self._recorder.set_latency_winner(agent.id, agent.name)

        self.emit("agent_speaking_start", agent.id, agent.name)
        self.emit("system_event", f"SPEAKING: {agent.name}")

        timer_key = f"turn_latency_{agent.id}_{agent.speak_count}"
        self._latency_timers[timer_key] = time.monotonic()

        hooks: PipelineHooks | None = None
        if self._recorder:
            hooks = self._recorder.begin_agent_turn(agent.id, agent.name, turn_context, True)

        agent.session.trigger_response(pre_generated_text=pre_generated_text, hooks=hooks)

    def _on_response_done(self, status: str, agent_id: str) -> None:
        if self._active_agent is None or self._active_agent.id != agent_id:
            return
        if self._state != "AGENT_SPEAKING":
            return
        if re.search(r"cancel", status, re.I):
            return
        self._handle_agent_done(agent_id)

    def _on_transcript_done(self, text: str, agent_id: str) -> None:
        if self._state != "AGENT_SPEAKING" or self._active_agent is None:
            return
        if self._active_agent.id != agent_id:
            return
        agent = self._find_agent(agent_id)
        if agent and text.strip():
            self._append_conversation_turn("agent", agent_id, agent.name, text)
            reply_to = self._build_reply_to_meta()
            if self._recorder:
                self._recorder.record_turn(
                    speaker_id=agent_id,
                    speaker=agent.name,
                    role="agent",
                    text=text.strip(),
                    reply_to=reply_to,
                )
            self.emit("transcript", agent_id, agent.name, text, False, None, reply_to)

    def _on_agent_error(self, err: Exception, agent_id: str) -> None:
        log.error("Agent %s error: %s", agent_id, err)
        self.emit("system_event", f"ERROR [{agent_id}]: {err}")
        if self._active_agent and self._active_agent.id == agent_id and self._state == "AGENT_SPEAKING":
            self._transition_to("IDLE", "agent error")

    def _handle_agent_done(self, agent_id: str) -> None:
        speaker = self._find_agent(agent_id)
        speak_count = self._active_agent.speak_count if self._active_agent else 0
        timer_key = f"turn_latency_{agent_id}_{speak_count}"
        started = self._latency_timers.pop(timer_key, None)
        if started is not None:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            log.info("turn_latency_%s_%s: %sms", agent_id, speak_count, elapsed_ms)

        if self._handoff_turn_active:
            self._handoff_turn_active = False
            log.info("%s finished handoff invite.", speaker.name if speaker else agent_id)
            self.emit("agent_speaking_end", agent_id)
            self.emit("system_event", f"HANDOFF: {speaker.name if speaker else agent_id} invited human")
            self._active_agent = None
            self._transition_to("IDLE", "human turn")
            self.emit("human_turn_ready")
            return

        log.info("Agent %s finished speaking naturally.", agent_id)
        self._last_finished_speaker_id = agent_id
        self._agents_completed_this_round.append(agent_id)
        self.emit("agent_speaking_end", agent_id)
        self.emit("system_event", f"DONE: {speaker.name if speaker else agent_id} finished")
        self._ai_turns_since_human += 1

        transcript = speaker.session.get_last_transcript() if speaker else ""
        asyncio.create_task(self._evaluate_chain_continuation(speaker, agent_id, transcript))

    async def _evaluate_chain_continuation(
        self,
        speaker: _AgentRecord | None,
        agent_id: str,
        transcript: str,
    ) -> None:
        generation = self._selection_generation

        if self._ai_turns_since_human >= self._max_ai_turns_before_human:
            log.info(
                "AI turn threshold (%s) reached — inviting human.",
                self._max_ai_turns_before_human,
            )
            self.emit(
                "system_event",
                f"THRESHOLD: {self._max_ai_turns_before_human} AI turns — inviting human",
            )
            if self._recorder:
                self._recorder.record_chain(
                    after_speaker_id=agent_id,
                    after_speaker=speaker.name if speaker else agent_id,
                    after_transcript=transcript,
                    chain_turn_count=self._ai_turns_since_human,
                    addressee_kind="everyone",
                    decision="pause",
                    source="fallback",
                    reason=f"max AI turns ({self._max_ai_turns_before_human}) before human",
                )
            await self._request_handoff_line(speaker, transcript)
            return

        log.info("%s done — chain step pending…", speaker.name if speaker else agent_id)
        self.emit("system_event", "CHAIN: next step pending…")
        self._transition_to("IDLE", "agent done")

        chain_record = {
            "after_speaker_id": agent_id,
            "after_speaker": speaker.name if speaker else agent_id,
            "after_transcript": transcript,
        }

        self._clear_chain_timer()
        self._chain_task = asyncio.create_task(
            self._chain_delay(generation, chain_record)
        )

    async def _chain_delay(self, generation: int, chain_record: dict[str, str]) -> None:
        await asyncio.sleep(self.CHAIN_REACTION_DELAY_MS / 1000)
        if self._state == "IDLE" and generation == self._selection_generation:
            await self._select_and_trigger_agent(
                "chain",
                after_human=False,
                chain_record=chain_record,
            )

    async def _request_handoff_line(
        self,
        agent: _AgentRecord | None,
        last_transcript: str | None = None,
    ) -> None:
        generation = self._selection_generation
        if not agent or agent.session.state == "CLOSED":
            self._invite_human_turn()
            return

        ready_agents = [a for a in self._agents if a.session.state != "CLOSED"]
        pick = await request_handoff_with_gemini(
            human_name=self._human_name,
            turns=self._conversation_turns,
            candidates=[
                {
                    "id": a.id,
                    "name": a.name,
                    "system_prompt": a.system_prompt,
                    "role_summary": a.role_summary,
                    "peer_profile": a.peer_profile,
                }
                for a in ready_agents
            ],
            meeting_metadata=self._build_meeting_metadata(ready_agents),
            last_speaker_id=agent.id,
            last_transcript=last_transcript or agent.session.get_last_transcript(),
        )

        if generation != self._selection_generation:
            return

        if pick.get("source") == "gemini" and pick.get("kind") == "pause":
            self._play_handoff_line(agent, pick.get("handoff", ""))
            return

        log.warn("Handoff generation failed — opening human turn.")
        self._invite_human_turn()

    def _invite_human_turn(self) -> None:
        self._active_agent = None
        self._transition_to("IDLE", "human turn")
        self.emit("human_turn_ready")

    def _play_handoff_line(self, agent: _AgentRecord | None, handoff_text: str) -> None:
        text = handoff_text.strip()
        if not agent or agent.session.state == "CLOSED" or not text:
            self._invite_human_turn()
            return

        self._handoff_turn_active = True
        self._active_agent = agent
        self._transition_to("AGENT_SPEAKING", f"{agent.name} handoff")

        if self._recorder:
            self._recorder.record_routing(
                context="engagement",
                selected_speaker_id=agent.id,
                selected_speaker=agent.name,
                source="engagement",
                reason="handoff",
                label=f"HANDOFF: {agent.name} → human",
            )

        log.info("%s inviting human with handoff line.", agent.name)
        self.emit("system_event", f"HANDOFF: {agent.name} → question for human")
        self.emit("human_invited", agent.id, agent.name)
        self.emit("agent_speaking_start", agent.id, agent.name)

        hooks: PipelineHooks | None = None
        if self._recorder:
            hooks = self._recorder.begin_agent_turn(agent.id, agent.name, "engagement", True)

        agent.session.trigger_response(pre_generated_text=text, hooks=hooks)

    def _transition_to(self, next_state: OrchestratorState, reason: str = "") -> None:
        prev = self._state
        if prev == next_state:
            return
        self._state = next_state
        log.state(prev, next_state, reason)
        self.emit("state_change", prev, next_state)
        suffix = f" ({reason})" if reason else ""
        self.emit("system_event", f"STATE: {prev} → {next_state}{suffix}")

    def _clear_silence_timer(self) -> None:
        if self._silence_task:
            self._silence_task.cancel()
            self._silence_task = None

    def _clear_chain_timer(self) -> None:
        if self._chain_task:
            self._chain_task.cancel()
            self._chain_task = None

    def _clear_transcript_fallback_timer(self) -> None:
        if self._transcript_fallback_task:
            self._transcript_fallback_task.cancel()
            self._transcript_fallback_task = None

    def _find_agent(self, agent_id: str) -> _AgentRecord | None:
        for agent in self._agents:
            if agent.id == agent_id:
                return agent
        return None

    def get_state(self) -> OrchestratorState:
        return self._state

    def get_active_agent_id(self) -> str | None:
        return self._active_agent.id if self._active_agent else None

    def get_agent_speak_stats(self) -> list[dict[str, Any]]:
        return [
            {"id": a.id, "name": a.name, "speakCount": a.speak_count} for a in self._agents
        ]

    def destroy(self) -> None:
        self._clear_silence_timer()
        self._clear_chain_timer()
        self._clear_transcript_fallback_timer()
        self._handlers.clear()
