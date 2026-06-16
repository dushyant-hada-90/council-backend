"""Gemini prompt templates in one file.
Used by pipeline/gemini.py and api/v1/guest.py for planner and live turns.
Ports council_of_agents lib/prompts/prompts.ts with personality catalog block.
"""

from __future__ import annotations

from council_backend.personalities import format_personality_block

JSON_SYSTEM_SUFFIX = "Respond with valid JSON only. No explanation, no markdown."

CHAT_VOICE_APPEND = "Keep responses under 15 seconds of speech. Be conversational, not listy."

LIVE_TURN_VOICE_RULES = """Voice rules for all spoken lines:
- Under 60 words (~20 seconds). First person when speaking as an agent.
- React directly to what was just said. Never read instructions aloud.
- Name one person when addressing them. Push back when you disagree."""

GOOGLE_SEARCH_GROUNDING_RULES = """You can use Google Search for current or time-sensitive facts.
If the human asks for up-to-date information, search before you answer.
Weave verified facts into your spoken line naturally; never say "I searched" aloud."""


def append_chat_voice_rules(system: str) -> str:
    return f"{system}\n\n{CHAT_VOICE_APPEND}"


def build_planner_prompt(user_prompt: str, min_agents: int) -> tuple[str, str]:
    personality_block = format_personality_block()
    system = f"""You are an expert facilitator for multi-agent voice councils.
Given a user's discussion prompt, refine their agenda and propose exactly {min_agents} AI advisors.
Each advisor needs a distinct personality, expertise angle, and speaking style suited to voice conversation.
Keep system prompts focused on voice discussion behavior — short responses, name-based routing, push back when needed.

Available voice personalities (set personality_slug only when a good fit):
{personality_block}
If you pick a personality, set personality_slug on that agent. Otherwise omit it (Google voice)."""
    user = f"""User prompt: "{user_prompt}"

Return JSON with:
- refinedPrompt: clear 2-3 sentence meeting agenda
- topic, goal, context, instructions: meeting metadata strings
- agents: array of exactly {min_agents} objects with name, systemPrompt (150-300 words), roleSummary (one line), description (one line), optional personality_slug"""
    return system, user


def format_live_meeting_metadata(
    *,
    human_name: str,
    topic: str,
    goal: str,
    context: str,
    instructions: str,
    agents: list[dict],
) -> str:
    human = human_name.strip() or "You"
    agent_names = ", ".join(a["name"] for a in agents)
    lines = [
        "## Meeting",
        f"Topic: {topic}" if topic else "",
        f"Goal: {goal}" if goal else "",
        f"Context: {context}" if context else "",
        f"Instructions: {instructions}" if instructions else "",
        f"Human participant: {human} (push-to-talk)",
        f"Advisors at the table: {agent_names}",
        "",
        "## Advisors",
    ]
    lines = [ln for ln in lines if ln]
    for agent in agents:
        lines.append(f"### {agent['name']}")
        if agent.get("roleSummary"):
            lines.append(f"Role: {agent['roleSummary']}")
        if agent.get("peerProfile"):
            lines.append(f"Profile: {agent['peerProfile']}")
        lines.append(agent["systemPrompt"])
        lines.append("")
    return "\n".join(lines).strip()


def build_live_turn_prompt(
    *,
    human_name: str,
    agent_names: str,
    after_human: bool,
    handoff_only: bool,
    meeting_metadata: str,
    chat_transcript: str,
    last_speaker_name: str | None = None,
    last_transcript: str | None = None,
) -> tuple[str, str]:
    human = human_name.strip() or "You"
    transcript = chat_transcript or "(session just started)"

    if handoff_only:
        routing_rules = (
            f"The exchange is pausing — {last_speaker_name or 'the last speaker'} addresses {human} with one short engaging line.\n"
            f'Speak AS that last speaker in "handoff". One line only.'
        )
        json_shape = '{"handoff":"<engaging line, first person, under 40 words>"}'
        dynamic = f"Write {last_speaker_name or 'the last speaker'}'s single engaging line for {human}."
    elif after_human:
        routing_rules = (
            f"{human} just spoke — pick one AGENT to reply (never route back to {human}).\n"
            f'"next" must be one of: {agent_names}.\n'
            f"If {human} named an agent, pick that agent.\n"
            'Speak AS the chosen agent in "response".'
        )
        json_shape = (
            '{"next":"<AgentFirstName>","reason":"<12 words>","response":"<spoken line, first person, under 60 words>"}'
        )
        dynamic = f"{human} just spoke. Pick an agent and write their reply."
    else:
        routing_rules = (
            "An agent just spoke — decide what happens next.\n"
            'Another agent reacts: {"next":"<AgentFirstName>","reason":"<12 words>","response":"<spoken line>"}\n'
            f'Invite {human} back: {{"handoff":"<one line, first person, under 40 words>"}}\n'
            f'Open the mic silently: {{"next":"{human}" or "human","reason":"<12 words>","response":""}}\n'
            'Use "handoff" OR silent human routing — not both.'
        )
        json_shape = (
            '{"next":"<AgentFirstName>","reason":"<12 words>","response":"<spoken line>"}\n'
            'OR {"handoff":"<engaging line as last speaker, first person, under 40 words>"}\n'
            f'OR {{"next":"{human}|human","reason":"<12 words>","response":""}}'
        )
        dynamic = "Continue the exchange, invite the human back with one line, or open the human's turn."

    system = "\n\n".join(
        [
            "You route turns and write spoken replies for a live voice council.",
            f"Agent first names: {agent_names}. Human: {human}.",
            routing_rules,
            LIVE_TURN_VOICE_RULES,
            f"Reply with JSON only:\n{json_shape}",
        ]
    )

    user_parts = [meeting_metadata, f"Conversation:\n{transcript}"]
    if last_speaker_name:
        user_parts.append(f"Last speaker: {last_speaker_name}")
    if last_transcript:
        user_parts.append(f'Last line: "{last_transcript}"')
    user_parts.append(dynamic)
    return system, "\n\n".join(user_parts)
