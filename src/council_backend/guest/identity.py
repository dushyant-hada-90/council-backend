"""Guest session identity resolution (guest_id + IP + fingerprint).
Called from api/v1/guest.py and ws/handler.py before usage checks.
Persists to guest_sessions via integrations/supabase_repos.py.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from council_backend.integrations import supabase_repos


@dataclass
class GuestSession:
    guest_id: str
    ip_address: str
    minutes_used: float
    browser_fingerprint: str | None = None


def resolve_guest_session(
    guest_id: str | None,
    ip_address: str,
    fingerprint: str | None = None,
) -> GuestSession:
    now = datetime.now(UTC).isoformat()

    if guest_id:
        row = supabase_repos.get_guest_session_by_id(guest_id)
        if row:
            supabase_repos.update_guest_session(
                guest_id,
                ip_address=ip_address,
                fingerprint=fingerprint,
                last_active=now,
            )
            return GuestSession(
                guest_id=row["guest_id"],
                ip_address=ip_address,
                minutes_used=float(row.get("minutes_used") or 0),
                browser_fingerprint=fingerprint,
            )

    ip_row = supabase_repos.get_guest_session_by_ip(ip_address)
    if ip_row and guest_id:
        supabase_repos.update_guest_session(
            ip_row["guest_id"],
            guest_id_new=guest_id,
            ip_address=ip_address,
            fingerprint=fingerprint,
            last_active=now,
        )
        return GuestSession(
            guest_id=guest_id,
            ip_address=ip_address,
            minutes_used=float(ip_row.get("minutes_used") or 0),
            browser_fingerprint=fingerprint,
        )

    if ip_row and not guest_id:
        return GuestSession(
            guest_id=ip_row["guest_id"],
            ip_address=ip_address,
            minutes_used=float(ip_row.get("minutes_used") or 0),
            browser_fingerprint=fingerprint,
        )

    new_id = guest_id or str(uuid.uuid4())
    supabase_repos.create_guest_session(new_id, ip_address, fingerprint)
    return GuestSession(new_id, ip_address, 0.0, fingerprint)


def new_guest_id() -> str:
    return str(uuid.uuid4())
