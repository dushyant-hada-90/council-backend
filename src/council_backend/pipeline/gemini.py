"""Vertex Gemini generateContent client for planner and live turns.
Used by pipeline/next_speaker_router.py and api/v1/guest.py.
Ports council_of_agents lib/pipeline/geminiChat.ts.
"""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from council_backend.logging import get_logger
from council_backend.prompts import (
    JSON_SYSTEM_SUFFIX,
    append_chat_voice_rules,
    build_live_turn_prompt,
)
from council_backend.settings import get_settings

log = get_logger("GEMINI")

API_ENDPOINT = "aiplatform.googleapis.com"
SAFETY = [
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "OFF"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "OFF"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "OFF"},
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "OFF"},
]
NO_THINKING = {"thinkingConfig": {"thinkingBudget": 0}}


def _extract_json_object(raw: str) -> dict[str, Any]:
    start = raw.find("{")
    if start < 0:
        raise ValueError(f"No JSON object in response: {raw[:120]}")
    depth = 0
    for i in range(start, len(raw)):
        if raw[i] == "{":
            depth += 1
        elif raw[i] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(raw[start : i + 1])
    raise ValueError(f"Unclosed JSON in response: {raw[:120]}")


def _extract_text(data: dict[str, Any]) -> str:
    candidates = data.get("candidates") or []
    if not candidates:
        return ""
    parts = (candidates[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts).strip()


async def _gemini_post(model: str, body: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
    settings = get_settings()
    url = (
        f"https://{API_ENDPOINT}/v1/publishers/google/models/{model}:generateContent"
        f"?key={settings.google_api_key}"
    )
    async with httpx.AsyncClient(timeout=timeout) as client:
        res = await client.post(url, json=body, headers={"Content-Type": "application/json"})
        res.raise_for_status()
        return res.json()


async def generate_structured_json(
    *,
    system_prompt: str,
    user_prompt: str,
    model_override: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    model = model_override or settings.gemini_chat_model
    body = {
        "systemInstruction": {"parts": [{"text": f"{system_prompt}\n\n{JSON_SYSTEM_SUFFIX}"}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.7,
            "maxOutputTokens": 4096,
            "topP": 0.95,
            **NO_THINKING,
        },
        "safetySettings": SAFETY,
    }
    data = await _gemini_post(model, body)
    raw = _extract_text(data)
    if not raw:
        raise ValueError("Empty structured_json response")
    return _extract_json_object(raw)


async def pick_speaker_and_respond(
    *,
    human_name: str,
    chat_transcript: str,
    candidates: list[dict[str, Any]],
    meeting_metadata: dict[str, Any],
    after_human: bool,
    handoff_only: bool = False,
    last_speaker_name: str | None = None,
    last_transcript: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    model = settings.gemini_chat_model
    agent_names = ", ".join(c["name"] for c in candidates)
    from council_backend.prompts import format_live_meeting_metadata

    meta_block = format_live_meeting_metadata(
        human_name=meeting_metadata.get("humanName", human_name),
        topic=meeting_metadata.get("topic", ""),
        goal=meeting_metadata.get("goal", ""),
        context=meeting_metadata.get("context", ""),
        instructions=meeting_metadata.get("instructions", ""),
        agents=meeting_metadata.get("agents", candidates),
    )
    live = build_live_turn_prompt(
        human_name=human_name,
        agent_names=agent_names,
        after_human=after_human,
        handoff_only=handoff_only,
        meeting_metadata=meta_block,
        chat_transcript=chat_transcript,
        last_speaker_name=last_speaker_name,
        last_transcript=last_transcript,
    )
    system = append_chat_voice_rules(live[0])
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": live[1]}]}],
        "generationConfig": {
            "temperature": 0.7,
            "maxOutputTokens": 1024,
            "topP": 0.95,
            **NO_THINKING,
        },
        "safetySettings": SAFETY,
    }
    timeout = settings.gemini_merged_turn_timeout_ms / 1000
    data = await _gemini_post(model, body, timeout=timeout)
    raw = _extract_text(data)
    if not raw:
        raise ValueError("Empty merged turn response")
    return _extract_json_object(raw)
