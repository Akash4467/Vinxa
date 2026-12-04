"""Deterministic stand-ins for the AI models. Real models are covered by tests/test_models.py."""

import threading

import numpy as np
from numpy.typing import NDArray

from services.transcription.engine import AsrOptions, AsrSegment, AsrWord
from services.vad.silero import WINDOW


class LoudnessVad:
    """Speech probability is the window's mean level relative to 5000, capped at 1."""

    def probabilities(self, pcm: NDArray[np.int16]) -> list[float]:
        windows = np.abs(pcm.astype(np.float32)).reshape(-1, WINDOW)
        return [min(1.0, float(level) / 5000) for level in windows.mean(axis=1)]

    def reset(self) -> None:
        pass


class LengthTranscriber:
    """Reports one word per half second of audio, so text depends only on the audio received."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.allowed = threading.Event()
        self.allowed.set()
        self.languages: set[str | None] = set()
        self.calls = 0

    def transcribe(self, pcm: NDArray[np.int16], options: AsrOptions) -> list[AsrSegment]:
        self.allowed.wait(10)
        self.calls += 1
        self.languages.add(options.language)
        if self.error:
            raise self.error
        count = len(pcm) // 8000
        words = [AsrWord(f" w{i}", i / 2, i / 2 + 0.4, 0.9) for i in range(count)]
        text = "".join(word.text for word in words)
        return [AsrSegment(text, 0, count / 2, -0.1, 0.0, "en", words)] if words else []
