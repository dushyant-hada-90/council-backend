"""Global playout epoch counter for interrupt-safe audio framing.
Stale pre-interrupt PCM chunks are dropped when epoch mismatches the client.
Mirrors council_of_agents lib/helpers/playoutEpoch.ts.
"""

_epoch = 0


def get_playout_epoch() -> int:
    return _epoch


def bump_playout_epoch() -> int:
    global _epoch
    _epoch = (_epoch + 1) % 65536
    return _epoch


def reset_playout_epoch() -> None:
    global _epoch
    _epoch = 0
