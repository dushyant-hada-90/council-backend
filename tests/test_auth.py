"""Guest token sign/verify round-trip tests."""

from council_backend.deps.auth import sign_guest_token, verify_guest_token


def test_guest_token_round_trip():
    token = sign_guest_token("meeting-123", "guest-456")
    payload = verify_guest_token(token)
    assert payload is not None
    assert payload.meeting_id == "meeting-123"
    assert payload.guest_session_id == "guest-456"


def test_guest_token_rejects_garbage():
    assert verify_guest_token("not-a-jwt") is None
