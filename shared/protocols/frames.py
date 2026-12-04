"""Binary audio frame, see docs/ARCHITECTURE.md section 5."""

import struct
from dataclasses import dataclass
from enum import IntFlag

VERSION = 1
AUDIO_CHUNK = 1
AUDIO_SOURCES = 2
"""Two channels, interleaved: the microphone (left) and the computer's audio (right)."""
MAX_PCM_BYTES = 64 * 1024
_HEADER = struct.Struct("<BBHIQQ")
MAX_FRAME_BYTES = _HEADER.size + MAX_PCM_BYTES


class InvalidFrameError(Exception):
    """The message is safe to show to clients."""


class FrameFlags(IntFlag):
    DEVICE_SKIP = 1  # the sender skipped silence before this frame
    USER_PAUSE = 2


@dataclass(frozen=True, slots=True)
class AudioFrame:
    sequence: int
    sample_offset: int
    pcm: bytes
    flags: FrameFlags = FrameFlags(0)
    uptime_us: int = 0
    channels: int = 1
    """1: mono; 2: microphone and computer audio, interleaved (`AUDIO_SOURCES`)."""

    def pack(self) -> bytes:
        kind = AUDIO_SOURCES if self.channels == 2 else AUDIO_CHUNK
        header = _HEADER.pack(
            VERSION, kind, self.flags, self.sequence, self.sample_offset, self.uptime_us
        )
        return header + self.pcm

    @classmethod
    def unpack(cls, data: bytes) -> "AudioFrame":
        if len(data) < _HEADER.size:
            raise InvalidFrameError("Audio frame is shorter than its header.")
        version, kind, flags, sequence, offset, uptime = _HEADER.unpack_from(data)
        if version != VERSION or kind not in (AUDIO_CHUNK, AUDIO_SOURCES):
            raise InvalidFrameError("Unsupported audio frame version or type.")
        channels = 2 if kind == AUDIO_SOURCES else 1
        pcm = data[_HEADER.size :]
        if not pcm or len(pcm) % (2 * channels):
            raise InvalidFrameError("Audio frame must contain whole 16-bit samples.")
        if len(pcm) > MAX_PCM_BYTES:
            raise InvalidFrameError("Audio frame is too large.")
        return cls(sequence, offset, pcm, FrameFlags(flags & 3), uptime, channels)
