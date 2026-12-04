import pytest
from pydantic import ValidationError

from shared.protocols.events import Command
from shared.protocols.frames import MAX_PCM_BYTES, AudioFrame, FrameFlags, InvalidFrameError


def test_frame_round_trip() -> None:
    frame = AudioFrame(7, 2**40, b"\x01\x02" * 1600, FrameFlags.USER_PAUSE, 123)
    assert AudioFrame.unpack(frame.pack()) == frame


def test_frame_layout_matches_the_documented_protocol() -> None:
    packed = AudioFrame(0x01020304, 0x1122, b"\xaa\xbb", FrameFlags.DEVICE_SKIP, 5).pack()
    assert packed.hex() == "010101000403020122110000000000000500000000000000aabb"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x01" * 23,
        AudioFrame(0, 0, b"").pack(),
        AudioFrame(0, 0, b"\x00").pack(),
        AudioFrame(0, 0, bytes(MAX_PCM_BYTES + 2)).pack(),
        b"\x02" + AudioFrame(0, 0, b"\x00\x00").pack()[1:],
        b"\x01\x09" + AudioFrame(0, 0, b"\x00\x00").pack()[2:],
    ],
)
def test_rejects_malformed_frames(data: bytes) -> None:
    with pytest.raises(InvalidFrameError):
        AudioFrame.unpack(data)


def test_unknown_flags_are_ignored_for_forward_compatibility() -> None:
    packed = bytearray(AudioFrame(0, 0, b"\x00\x00").pack())
    packed[2] = 0b1101
    assert AudioFrame.unpack(bytes(packed)).flags == FrameFlags.DEVICE_SKIP


@pytest.mark.parametrize(
    "text", ["", "{}", "[]", '{"type":"x"}', '{"type":"recording.start","extra":1}']
)
def test_rejects_malformed_commands(text: str) -> None:
    with pytest.raises(ValidationError):
        Command.model_validate_json(text)


def test_two_channel_frames_round_trip_and_need_whole_frames() -> None:
    stereo = bytes(range(8))  # two frames: left and right 16-bit samples
    frame = AudioFrame.unpack(AudioFrame(3, 160, stereo, channels=2).pack())
    assert (frame.channels, frame.sample_offset, frame.pcm) == (2, 160, stereo)
    assert AudioFrame.unpack(AudioFrame(3, 160, stereo).pack()).channels == 1
    with pytest.raises(InvalidFrameError, match="whole"):
        AudioFrame.unpack(AudioFrame(3, 0, b"\x01\x02", channels=2).pack())
