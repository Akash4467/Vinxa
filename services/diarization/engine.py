from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

from services.transcription.engine import AsrSegment

MIN_SHARE = 2 / 3
"""A segment gets a speaker only if that speaker covers this share of its speech."""


@dataclass(frozen=True, slots=True)
class SpeakerTurn:
    """Seconds from the start of the recording. Turns never overlap and are sorted by start."""

    speaker: str
    start: float
    end: float


class Diarizer(Protocol):
    def diarize(self, pcm: NDArray[np.int16]) -> list[SpeakerTurn]: ...


def assign_speakers(segments: list[AsrSegment], turns: list[SpeakerTurn]) -> list[str | None]:
    """One speaker per segment, or None when no speaker clearly dominates it.

    Speakers are renamed "Speaker 1", "Speaker 2"... in order of first appearance.
    """
    starts = [turn.start for turn in turns]
    names: dict[str, str] = {}
    assigned: list[str | None] = []
    for segment in segments:
        spans = [(word.start, word.end) for word in segment.words] or [(segment.start, segment.end)]
        overlap: dict[str, float] = defaultdict(float)
        for start, end in spans:
            index = bisect_left(starts, end) - 1
            while index >= 0 and turns[index].end > start:
                turn = turns[index]
                overlap[turn.speaker] += min(end, turn.end) - max(start, turn.start)
                index -= 1
        total = sum(overlap.values())
        speaker = max(overlap, key=overlap.__getitem__, default=None)
        if speaker is None or overlap[speaker] < MIN_SHARE * total:
            assigned.append(None)
            continue
        assigned.append(names.setdefault(speaker, f"Speaker {len(names) + 1}"))
    return assigned
