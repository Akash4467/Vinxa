"""Accuracy metrics computed the same way for every model and setting.

Word and character error rates compare normalized text: case, punctuation (including the Devanagari
danda) and apostrophes are ignored; letters, digits and combining vowel signs are kept. Numbers
written as words on one side and digits on the other still count as errors.
"""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from evaluation.script import sound_key

FRAME_SECONDS = 0.01


def normalize(text: str) -> str:
    kept = [
        ch if unicodedata.category(ch)[0] in "LNM" else " "
        for ch in text.casefold().replace("'", "").replace("’", "")
    ]
    return " ".join("".join(kept).split())


def edit_distance[T](reference: Sequence[T], hypothesis: Sequence[T]) -> int:
    """Substitutions + deletions + insertions (Levenshtein)."""
    row = list(range(len(hypothesis) + 1))
    for i, ref in enumerate(reference, 1):
        diagonal, row[0] = row[0], i
        for j, hyp in enumerate(hypothesis, 1):
            diagonal, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, diagonal + (ref != hyp))
    return row[-1]


@dataclass(frozen=True, slots=True)
class Errors:
    edits: int
    length: int
    """Reference words (or characters)."""

    @property
    def rate(self) -> float:
        return self.edits / self.length if self.length else float(self.edits > 0)

    def __add__(self, other: "Errors") -> "Errors":
        return Errors(self.edits + other.edits, self.length + other.length)


def word_errors(reference: str, hypothesis: str) -> Errors:
    ref = normalize(reference).split()
    return Errors(edit_distance(ref, normalize(hypothesis).split()), len(ref))


def char_errors(reference: str, hypothesis: str) -> Errors:
    """Spaces removed, so a word split differently costs little; useful for Hindi spellings."""
    ref = normalize(reference).replace(" ", "")
    return Errors(edit_distance(ref, normalize(hypothesis).replace(" ", "")), len(ref))


def any_script_errors(reference: str, hypothesis: str) -> Errors:
    """WER on sound keys: a word right in either script counts as right (approximate)."""
    ref = [sound_key(word) for word in normalize(reference).split()]
    return Errors(
        edit_distance(ref, [sound_key(w) for w in normalize(hypothesis).split()]), len(ref)
    )


@dataclass(frozen=True, slots=True)
class Turn:
    speaker: str
    start: float
    end: float


@dataclass(frozen=True, slots=True)
class SpeakerErrors:
    """Frame counts. `confused` (speech given the wrong speaker) is what labels get wrong; missed
    and false alarm also depend on where speech is said to start and stop."""

    missed: int
    false_alarm: int
    confused: int
    length: int
    """Reference speaker time."""

    @property
    def total(self) -> Errors:
        """Diarization error rate (DER)."""
        return Errors(self.missed + self.false_alarm + self.confused, self.length)

    @property
    def confusion(self) -> Errors:
        return Errors(self.confused, self.length)

    def __add__(self, other: "SpeakerErrors") -> "SpeakerErrors":
        return SpeakerErrors(
            self.missed + other.missed,
            self.false_alarm + other.false_alarm,
            self.confused + other.confused,
            self.length + other.length,
        )


def speaker_errors(reference: list[Turn], hypothesis: list[Turn]) -> SpeakerErrors:
    """Diarization error in 10 ms frames, no collar, with hypothesis speakers mapped one-to-one to
    reference speakers so as to match the most time."""
    end = max((turn.end for turn in reference + hypothesis), default=0.0)
    frames = int(np.ceil(end / FRAME_SECONDS))
    ref = _activity(reference, frames)
    hyp = _activity(hypothesis, frames)
    ref_count, hyp_count = ref.sum(axis=0), hyp.sum(axis=0)
    overlap = hyp.astype(np.int64) @ ref.T.astype(np.int64)  # frames each pair speaks together
    correct = _best_mapping(overlap.tolist())
    missed = np.maximum(ref_count - hyp_count, 0).sum()
    false_alarm = np.maximum(hyp_count - ref_count, 0).sum()
    confused = np.minimum(ref_count, hyp_count).sum() - correct
    return SpeakerErrors(int(missed), int(false_alarm), int(confused), int(ref_count.sum()))


def _activity(turns: list[Turn], frames: int) -> np.ndarray:
    speakers = sorted({turn.speaker for turn in turns})
    active = np.zeros((len(speakers), frames), bool)
    for turn in turns:
        start, stop = round(turn.start / FRAME_SECONDS), round(turn.end / FRAME_SECONDS)
        active[speakers.index(turn.speaker), start:stop] = True
    return active


def _best_mapping(overlap: list[list[int]]) -> int:
    """Largest total overlap over one-to-one hypothesis-to-reference mappings (exact, bitmask)."""
    best: dict[int, int] = {0: 0}  # used reference speakers -> best total so far
    for row in overlap:
        step = dict(best)  # this hypothesis speaker may stay unmapped
        for used, total in best.items():
            for ref, frames in enumerate(row):
                if not used & (1 << ref):
                    key = used | (1 << ref)
                    step[key] = max(step.get(key, 0), total + frames)
        best = step
    return max(best.values())
