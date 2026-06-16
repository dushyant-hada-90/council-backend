"""WebSocket binary frame encoding tests."""

from council_backend.ws.protocol import encode_agent_audio_frame


def test_encode_agent_audio_frame_layout():
    pcm = b"\x00\x01" * 10
    frame = encode_agent_audio_frame(agent_index=2, playout_epoch=42, pcm=pcm)
    assert frame[0] == 2
    assert frame[1] == 42 & 0xFF
    assert frame[2] == (42 >> 8) & 0xFF
    assert frame[3:] == pcm


def test_encode_agent_audio_frame_masks_epoch_to_u16():
    pcm = b"\xab\xcd"
    frame = encode_agent_audio_frame(agent_index=0, playout_epoch=0xFFFF + 9, pcm=pcm)
    assert frame[1:3] == bytes([8, 0])  # (0xFFFF + 9) & 0xFFFF == 8
    assert frame[3:] == pcm
