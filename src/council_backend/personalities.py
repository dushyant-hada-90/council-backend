"""Static catalog of 10 voice personalities for planner and TTS routing.
Read by prompts.py, api/v1/personalities.py, and pipeline/tts.py.
Each slug maps to tts-model voice_name when clone synthesis is used.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Personality:
    slug: str
    display_name: str
    description: str
    google_voice_fallback: str = "en-IN-Wavenet-A"


PERSONALITIES: tuple[Personality, ...] = (
    Personality("personality-01", "Advisor Alpha", "Strategic business thinker with direct communication style."),
    Personality("personality-02", "Advisor Beta", "Creative product visionary focused on user experience."),
    Personality("personality-03", "Advisor Gamma", "Technical architect who values clarity and trade-offs."),
    Personality("personality-04", "Advisor Delta", "Operations expert emphasizing execution and metrics."),
    Personality("personality-05", "Advisor Epsilon", "Finance-minded analyst with risk-aware perspective."),
    Personality("personality-06", "Advisor Zeta", "Marketing strategist skilled at narrative and positioning."),
    Personality("personality-07", "Advisor Eta", "Legal and compliance oriented careful communicator."),
    Personality("personality-08", "Advisor Theta", "HR and culture advocate with empathetic tone."),
    Personality("personality-09", "Advisor Iota", "Sales leader focused on persuasion and objection handling."),
    Personality("personality-10", "Advisor Kappa", "Research scientist who cites evidence and uncertainty."),
)


def get_personality(slug: str) -> Personality | None:
    for p in PERSONALITIES:
        if p.slug == slug:
            return p
    return None


def format_personality_block() -> str:
    lines = []
    for p in PERSONALITIES:
        lines.append(f"- {p.slug}: {p.display_name} — {p.description}")
    return "\n".join(lines)
