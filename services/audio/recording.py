import io
import os
import struct
from collections.abc import Buffer
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import BinaryIO, Self

import numpy as np

from services.audio.source import (
    BYTES_PER_SAMPLE,
    SAMPLE_RATE,
    AudioChunk,
    AudioTooLongError,
    InvalidAudioError,
)
from services.audio.vault import Opener, open_plain

HEADER_SIZE = 44


def wav_header(data_size: int, channels: int = 1) -> bytes:
    frame = BYTES_PER_SAMPLE * channels
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", HEADER_SIZE - 8 + data_size, b"WAVE",
        b"fmt ", 16, 1, channels, SAMPLE_RATE, SAMPLE_RATE * frame, frame, 16,
        b"data", data_size,
    )  # fmt: skip


@dataclass(frozen=True, slots=True)
class FilledRange:
    """Samples that were never received and are stored as zeros."""

    start_sample: int
    end_sample: int
    skip_kind: str | None


class RecordingWriter:
    """Appends PCM to a WAV file whose length is the source of truth for progress.

    Reopening after a crash resumes at the last written sample. Data is flushed to the operating
    system per chunk and synced to disk only by `finalize`, so a power failure can lose audio.

    shortcut: assumes in-order delivery per connection (true for WebSocket); a chunk arriving after
    its range was filled counts as a duplicate. Add a reorder buffer before using UDP or BLE.
    """

    def __init__(
        self, path: Path, max_samples: int, opener: Opener = open_plain, channels: int = 1
    ) -> None:
        """`opener` is `AudioStorage.open` for stored recordings, so they can be encrypted.

        With `channels=2` chunks carry interleaved stereo; `samples` counts frames.
        """
        self._max_samples = max_samples
        self._channels = channels
        self._frame = BYTES_PER_SAMPLE * channels
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = opener(path, "r+b")
        size = self._file.seek(0, os.SEEK_END)
        if size < HEADER_SIZE:
            self._file.seek(0)
            self._file.write(wav_header(0, channels))
            self._file.flush()
            size = HEADER_SIZE
        else:
            self._file.seek(0)
            if self._file.read(4) != b"RIFF":
                self._file.close()
                raise InvalidAudioError("The existing recording file is not a WAV file.")
        self.samples = (size - HEADER_SIZE) // self._frame
        self._seek_end()

    def write(self, chunk: AudioChunk) -> FilledRange | None:
        """Write the unseen part of a chunk. Afterwards `samples` is the next expected offset."""
        if len(chunk.pcm) % self._frame:
            raise InvalidAudioError("PCM data must contain whole frames.")
        end = chunk.sample_offset + len(chunk.pcm) // self._frame
        if end > self._max_samples:
            raise AudioTooLongError("The recording reached the maximum duration.")
        if end <= self.samples:
            return None
        filled = None
        if chunk.sample_offset > self.samples:
            filled = FilledRange(self.samples, chunk.sample_offset, chunk.skip_kind)
            self.samples = chunk.sample_offset
            self._file.truncate(HEADER_SIZE + self.samples * self._frame)
            self._seek_end()
        already_stored = (self.samples - chunk.sample_offset) * self._frame
        self._file.write(chunk.pcm[already_stored:])
        self._file.flush()
        self.samples = end
        return filled

    def read(self, start_sample: int, samples: int) -> bytes:
        """Read stored audio back, for resuming transcription after a restart."""
        self._file.seek(HEADER_SIZE + start_sample * self._frame)
        data = self._file.read(min(samples, self.samples - start_sample) * self._frame)
        self._seek_end()
        return data

    def finalize(self) -> int:
        """Make the file a complete WAV on disk and return its size in bytes."""
        data_size = self.samples * self._frame
        self._file.truncate(HEADER_SIZE + data_size)
        self._file.seek(0)
        self._file.write(wav_header(data_size, self._channels))
        self._file.flush()
        os.fsync(self._file.fileno())
        self._seek_end()
        return HEADER_SIZE + data_size

    def close(self) -> None:
        self._file.close()

    def _seek_end(self) -> None:
        self._file.seek(HEADER_SIZE + self.samples * self._frame)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


class ChannelView(io.RawIOBase):
    """One channel of a two-channel recording, read as a mono WAV without copying the file."""

    def __init__(self, stereo: BinaryIO, channel: int) -> None:
        super().__init__()
        self._stereo = stereo
        self._channel = channel
        frames = max(0, stereo.seek(0, os.SEEK_END) - HEADER_SIZE) // (2 * BYTES_PER_SAMPLE)
        self._header = wav_header(frames * BYTES_PER_SAMPLE)
        self.size = HEADER_SIZE + frames * BYTES_PER_SAMPLE
        self._position = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self._position, os.SEEK_END: self.size}[whence]
        self._position = max(0, base + offset)
        return self._position

    def readinto(self, buffer: Buffer) -> int:
        view = memoryview(buffer).cast("B")
        start, end = self._position, min(self._position + len(view), self.size)
        if start >= end:
            return 0
        out = bytearray(self._header[start:end]) if start < HEADER_SIZE else bytearray()
        data_from = max(start, HEADER_SIZE) - HEADER_SIZE
        data_to = end - HEADER_SIZE
        if data_to > data_from:
            first, last = data_from // BYTES_PER_SAMPLE, -(-data_to // BYTES_PER_SAMPLE)
            self._stereo.seek(HEADER_SIZE + first * 2 * BYTES_PER_SAMPLE)
            frames = self._stereo.read((last - first) * 2 * BYTES_PER_SAMPLE)
            mono = np.frombuffer(frames, "<i2")[self._channel :: 2].tobytes()
            skip = data_from - first * BYTES_PER_SAMPLE
            out += mono[skip : skip + data_to - data_from]
        view[: len(out)] = out
        self._position += len(out)
        return len(out)

    def close(self) -> None:
        if not self.closed:
            self._stereo.close()
        super().close()
