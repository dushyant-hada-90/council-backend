"""WebSocket protocol constants and helpers.
Documents binary frame layout shared by ws/handler and conference/rooms.
No runtime logic beyond frame encoding utilities.
"""

from __future__ import annotations

import struct


def encode_agent_audio_frame(agent_index: int, playout_epoch: int, pcm: bytes) -> bytes:
    header = bytes([agent_index & 0xFF]) + struct.pack("<H", playout_epoch & 0xFFFF)
    return header + pcm
