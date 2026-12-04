import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Generator
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Protocol

import av
from av.audio.resampler import AudioResampler

from services.audio.vault import EncryptedAudioError, Opener, open_plain

SAMPLE_RATE = 16_000
BYTES_PER_SAMPLE = 2


class InvalidAudioError(Exception):
    """The audio cannot be read. The message is safe to show to users."""


class AudioTooLongError(InvalidAudioError):
    pass


@dataclass(frozen=True, slots=True)
class AudioChunk:
    """16 kHz mono signed 16-bit little-endian PCM at a position in the recording."""

    sample_offset: int
    pcm: bytes
    skip_kind: str | None = None
    """Why the range before this chunk was deliberately not sent, if it was."""
    sources: bytes | None = None
    """The same samples as two interleaved channels, microphone and computer audio, when the
    client sent them apart (the desktop app); `pcm` is then their mix."""

    def __post_init__(self) -> None:
        if self.sample_offset < 0:
            raise InvalidAudioError("Sample offset must not be negative.")
        if len(self.pcm) % BYTES_PER_SAMPLE:
            raise InvalidAudioError("PCM data must contain whole 16-bit samples.")
        if self.sources is not None and len(self.sources) != 2 * len(self.pcm):
            raise InvalidAudioError("The two source channels must hold the same samples.")

    @property
    def samples(self) -> int:
        return len(self.pcm) // BYTES_PER_SAMPLE


class AudioSource(Protocol):
    def chunks(self) -> AsyncIterator[AudioChunk]: ...


@dataclass(frozen=True, slots=True)
class AudioFormat:
    demuxer: str
    extension: str
    media_type: str


WAV = AudioFormat("wav", "wav", "audio/wav")
MP3 = AudioFormat("mp3", "mp3", "audio/mpeg")
FLAC = AudioFormat("flac", "flac", "audio/flac")
OGG = AudioFormat("ogg", "ogg", "audio/ogg")
WEBM = AudioFormat("matroska", "webm", "audio/webm")
MP4 = AudioFormat("mov", "m4a", "audio/mp4")


def detect_format(path: Path, opener: Opener = open_plain) -> AudioFormat:
    """Identify the container by content.

    The demuxer is always forced from this list: letting FFmpeg guess would accept playlist formats
    that make it open other local files or URLs.
    """
    with opener(path, "rb") as file:
        head = file.read(12)
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return WAV
    if head[4:8] == b"ftyp":
        return MP4
    for magic, audio_format in (
        (b"fLaC", FLAC),
        (b"OggS", OGG),
        (b"\x1a\x45\xdf\xa3", WEBM),
        (b"ID3", MP3),
    ):
        if head.startswith(magic):
            return audio_format
    is_mpeg_frame = len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0
    if is_mpeg_frame and head[1] & 0x06:  # layer bits are zero for AAC
        return MP3
    raise InvalidAudioError("Unsupported file type. Use WAV, MP3, M4A, FLAC, OGG or WebM.")


class FileAudioSource:
    """Stream-decodes a stored audio file without loading it into memory."""

    def __init__(self, path: Path, max_samples: int, opener: Opener = open_plain) -> None:
        self._path = path
        self._max_samples = max_samples
        self._opener = opener

    async def chunks(self) -> AsyncGenerator[AudioChunk]:
        decoded = self._decode()
        try:
            while (chunk := await asyncio.to_thread(next, decoded, None)) is not None:
                yield chunk
        finally:
            await asyncio.to_thread(decoded.close)

    def _decode(self) -> Generator[AudioChunk]:
        try:
            demuxer = detect_format(self._path, self._opener).demuxer
            with (
                self._opener(self._path, "rb") as file,
                av.open(file, mode="r", format=demuxer) as container,
            ):
                if not container.streams.audio:
                    raise InvalidAudioError("The file contains no audio track.")
                resampler = AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
                offset = 0
                for frame in chain(container.decode(audio=0), (None,)):
                    for resampled in resampler.resample(frame):
                        size = resampled.samples * BYTES_PER_SAMPLE
                        chunk = AudioChunk(offset, bytes(resampled.planes[0])[:size])
                        offset += chunk.samples
                        if offset > self._max_samples:
                            raise AudioTooLongError("The recording is longer than allowed.")
                        yield chunk
        except av.error.FFmpegError as error:
            raise InvalidAudioError("The audio file is corrupted or unreadable.") from error
        except EncryptedAudioError as error:
            raise InvalidAudioError(str(error)) from error
