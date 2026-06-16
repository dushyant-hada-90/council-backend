"""In-memory per-IP rate limiter for guest endpoints.
Used by api/v1/guest.py to throttle plan-agents and meeting creation.
Single-process only; replace with Redis for multi-instance deploys.
"""

from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass
class _Entry:
    count: int
    reset_at: float


_hits: dict[str, _Entry] = {}


def rate_limit(key: str, limit: int = 60, window_ms: int = 60_000) -> tuple[bool, int]:
    now = time.time() * 1000
    entry = _hits.get(key)
    if not entry or now > entry.reset_at:
        _hits[key] = _Entry(1, now + window_ms)
        return True, 0
    if entry.count >= limit:
        return False, int(entry.reset_at - now)
    entry.count += 1
    return True, 0
