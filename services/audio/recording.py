import os
import struct
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Self

from services.audio.source import (
    BYTES_PER_SAMPLE,
    SAMPLE_RATE,
    AudioChunk,
    AudioTooLongError,
    InvalidAudioError,
)
from services.audio.vault import Opener, open_plain

HEADER_SIZE = 44


def wav_header(data_size: int) -> bytes:
    byte_rate = SAMPLE_RATE * BYTES_PER_SAMPLE
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", HEADER_SIZE - 8 + data_size, b"WAVE",
        b"fmt ", 16, 1, 1, SAMPLE_RATE, byte_rate, BYTES_PER_SAMPLE, 16,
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

    def __init__(self, path: Path, max_samples: int, opener: Opener = open_plain) -> None:
        """`opener` is `AudioStorage.open` for stored recordings, so they can be encrypted."""
        self._max_samples = max_samples
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = opener(path, "r+b")
        size = self._file.seek(0, os.SEEK_END)
        if size < HEADER_SIZE:
            self._file.seek(0)
            self._file.write(wav_header(0))
            self._file.flush()
            size = HEADER_SIZE
        else:
            self._file.seek(0)
            if self._file.read(4) != b"RIFF":
                self._file.close()
                raise InvalidAudioError("The existing recording file is not a WAV file.")
        self.samples = (size - HEADER_SIZE) // BYTES_PER_SAMPLE
        self._seek_end()

    def write(self, chunk: AudioChunk) -> FilledRange | None:
        """Write the unseen part of a chunk. Afterwards `samples` is the next expected offset."""
        end = chunk.sample_offset + chunk.samples
        if end > self._max_samples:
            raise AudioTooLongError("The recording reached the maximum duration.")
        if end <= self.samples:
            return None
        filled = None
        if chunk.sample_offset > self.samples:
            filled = FilledRange(self.samples, chunk.sample_offset, chunk.skip_kind)
            self.samples = chunk.sample_offset
            self._file.truncate(HEADER_SIZE + self.samples * BYTES_PER_SAMPLE)
            self._seek_end()
        already_stored = (self.samples - chunk.sample_offset) * BYTES_PER_SAMPLE
        self._file.write(chunk.pcm[already_stored:])
        self._file.flush()
        self.samples = end
        return filled

    def read(self, start_sample: int, samples: int) -> bytes:
        """Read stored audio back, for resuming transcription after a restart."""
        self._file.seek(HEADER_SIZE + start_sample * BYTES_PER_SAMPLE)
        data = self._file.read(min(samples, self.samples - start_sample) * BYTES_PER_SAMPLE)
        self._seek_end()
        return data

    def finalize(self) -> int:
        """Make the file a complete WAV on disk and return its size in bytes."""
        data_size = self.samples * BYTES_PER_SAMPLE
        self._file.truncate(HEADER_SIZE + data_size)
        self._file.seek(0)
        self._file.write(wav_header(data_size))
        self._file.flush()
        os.fsync(self._file.fileno())
        self._seek_end()
        return HEADER_SIZE + data_size

    def close(self) -> None:
        self._file.close()

    def _seek_end(self) -> None:
        self._file.seek(HEADER_SIZE + self.samples * BYTES_PER_SAMPLE)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
