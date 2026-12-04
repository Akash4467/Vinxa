from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from services.audio.source import SAMPLE_RATE
from services.vad.silero import WINDOW, VoiceActivityDetector


def _samples(ms: int) -> int:
    return ms * SAMPLE_RATE // 1000


@dataclass(frozen=True, slots=True)
class SegmenterConfig:
    threshold: float = 0.5
    end_threshold: float = 0.35
    min_silence_ms: int = 600
    min_speech_ms: int = 100
    lead_ms: int = 500
    """Silero can react a third of a second late after a pause."""
    tail_ms: int = 200
    partial_interval_ms: int = 1000
    max_utterance_ms: int = 15_000
    cut_search_ms: int = 4000
    cut_overlap_ms: int = 1000


@dataclass(frozen=True, slots=True)
class Utterance:
    """Audio to transcribe. When `keep_from`/`keep_until` are set, the audio extends past the
    utterance and words outside that range belong to its neighbour."""

    seq: int
    start: int
    end: int
    audio_start: int
    pcm: NDArray[np.int16]
    final: bool
    keep_from: int | None = None
    keep_until: int | None = None


@dataclass(frozen=True, slots=True)
class Pause:
    start: int
    end: int


type SegmenterOutput = Utterance | Pause


class LiveSegmenter:
    """Splits a stream into utterances at pauses. All positions are sample offsets.

    Speech longer than the maximum is cut at its least speech-like moment. If that is not silence,
    both sides are decoded with overlapping audio and each word is kept by the side its midpoint
    falls on, so a word at the cut is neither lost nor repeated.
    """

    def __init__(
        self,
        vad: VoiceActivityDetector,
        config: SegmenterConfig,
        start: int = 0,
        first_seq: int = 0,
    ) -> None:
        self._vad = vad
        self._config = config
        self._seq = first_seq
        self._silence_start = start
        self._restart(start)

    def _restart(self, position: int) -> None:
        self._vad.reset()
        self._buffer = np.empty(0, np.int16)
        self._base = position
        self._position = position
        self._last_end = position
        self._clear_utterance()

    def _clear_utterance(self) -> None:
        self._start: int | None = None
        self._audio_start = 0
        self._keep_from: int | None = None
        self._quiet_since: int | None = None
        self._last_partial = 0
        self._probabilities: list[float] = []

    def feed(self, pcm: NDArray[np.int16]) -> list[SegmenterOutput]:
        self._buffer = np.concatenate([self._buffer, pcm])
        pending = self._buffer[self._position - self._base :]
        usable = pending[: len(pending) // WINDOW * WINDOW]
        outputs: list[SegmenterOutput] = []
        for probability in self._vad.probabilities(usable):
            self._position += WINDOW
            if self._start is None:
                self._listen(probability, outputs)
            else:
                self._follow(self._start, probability, outputs)
        self._trim()
        return outputs

    def jump_to(self, position: int) -> list[SegmenterOutput]:
        """Close the current utterance because audio up to `position` was never received."""
        outputs = self.flush()
        self._silence_start = position
        self._restart(position)
        return outputs

    def flush(self) -> list[SegmenterOutput]:
        outputs: list[SegmenterOutput] = []
        end = self._base + len(self._buffer)
        if self._start is not None:
            self._close(end, self._quiet_since or end, outputs)
        if self._silence_start < end:
            self._add_pause(end, outputs)
        self._silence_start = end
        return outputs

    def _listen(self, probability: float, outputs: list[SegmenterOutput]) -> None:
        if probability < self._config.threshold:
            return
        window_start = self._position - WINDOW
        self._add_pause(window_start, outputs)
        lead = window_start - _samples(self._config.lead_ms)
        self._start = self._audio_start = max(lead, self._base, self._last_end)
        self._last_partial = self._position
        self._probabilities = [probability]

    def _follow(self, start: int, probability: float, outputs: list[SegmenterOutput]) -> None:
        config = self._config
        self._probabilities.append(probability)
        if probability >= config.threshold:
            self._quiet_since = None
        elif probability < config.end_threshold and self._quiet_since is None:
            self._quiet_since = self._position - WINDOW

        if self._quiet_since is not None and self._position - self._quiet_since >= _samples(
            config.min_silence_ms
        ):
            end = min(self._quiet_since + _samples(config.tail_ms), self._position)
            self._close(end, self._quiet_since, outputs)
        elif self._position - start >= _samples(config.max_utterance_ms):
            self._cut(outputs)
        elif self._position - self._last_partial >= _samples(config.partial_interval_ms):
            self._last_partial = self._position
            outputs.append(self._utterance(self._position, self._position, final=False))

    def _close(self, end: int, speech_end: int, outputs: list[SegmenterOutput]) -> None:
        speech = sum(p >= self._config.threshold for p in self._probabilities) * WINDOW
        if speech >= _samples(self._config.min_speech_ms) or self._keep_from is not None:
            outputs.append(self._utterance(end, end, final=True))
            self._seq += 1
            self._silence_start = speech_end
            self._last_end = end
        self._clear_utterance()

    def _cut(self, outputs: list[SegmenterOutput]) -> None:
        config = self._config
        overlap = _samples(config.cut_overlap_ms)
        newest = overlap // WINDOW
        oldest = _samples(config.cut_search_ms) // WINDOW
        # Distance back from the current position, in windows, of the quietest candidate.
        back = min(range(newest, oldest + 1), key=lambda n: self._probabilities[-n])
        cut = self._position - back * WINDOW + WINDOW // 2
        in_silence = self._probabilities[-back] < config.end_threshold
        if in_silence:
            # No word can span the cut. Overlap would do harm here: recognizers stretch word times
            # into silence, so the time rule could lose or repeat the words around it.
            outputs.append(self._utterance(cut, cut, final=True))
            self._keep_from = None
            self._audio_start = cut
        else:
            outputs.append(self._utterance(cut, cut + overlap, final=True, keep_until=cut))
            self._keep_from = cut
            self._audio_start = cut - overlap
        self._seq += 1
        self._start = cut
        self._probabilities = self._probabilities[-back:]
        self._last_partial = self._position

    def _utterance(
        self, end: int, audio_end: int, final: bool, keep_until: int | None = None
    ) -> Utterance:
        start = self._audio_start if self._start is None else self._start
        audio_end = min(audio_end, self._base + len(self._buffer))
        pcm = self._buffer[self._audio_start - self._base : audio_end - self._base].copy()
        return Utterance(
            self._seq, start, end, self._audio_start, pcm, final, self._keep_from, keep_until
        )

    def _add_pause(self, end: int, outputs: list[SegmenterOutput]) -> None:
        if end - self._silence_start >= _samples(self._config.min_silence_ms):
            outputs.append(Pause(self._silence_start, end))

    def _trim(self) -> None:
        if self._start is None:
            keep_from = self._position - _samples(self._config.lead_ms) - WINDOW
        else:
            keep_from = self._audio_start
        if keep_from > self._base:
            self._buffer = self._buffer[keep_from - self._base :]
            self._base = keep_from
