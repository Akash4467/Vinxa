from dataclasses import dataclass, field
from typing import Protocol

import numpy as np
from numpy.typing import NDArray


class ModelUnavailableError(Exception):
    """The message is safe to show to users."""


@dataclass(frozen=True, slots=True)
class AsrOptions:
    language: str | None = None
    beam_size: int = 5
    hotwords: str | None = None
    """Soft bias towards these spellings, never a forced replacement."""
    skip_silence: bool = False
    """Let the engine remove silence itself, for audio not already cut by our VAD."""
    languages: tuple[str, ...] = ()
    """Without a fixed `language`, the most likely of these is used; empty allows any language."""
    initial_prompt: str | None = None
    """Text said just before this audio, as context for the decoder."""
    relisten_below: float = 0.0
    """Final pass only: a segment with a word less likely than this is decoded again (0: never)."""


@dataclass(frozen=True, slots=True)
class AsrWord:
    text: str
    """Includes leading whitespace, so joining words reproduces the segment text."""
    start: float
    end: float
    probability: float | None = None


@dataclass(frozen=True, slots=True)
class AsrSegment:
    """Times are seconds from the start of the transcribed audio."""

    text: str
    start: float
    end: float
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    language: str | None = None
    words: list[AsrWord] = field(default_factory=list)
    first_text: str | None = None
    """The first decoding, kept when re-listening replaced it with a more confident one."""


class Transcriber(Protocol):
    def transcribe(self, pcm: NDArray[np.int16], options: AsrOptions) -> list[AsrSegment]: ...
