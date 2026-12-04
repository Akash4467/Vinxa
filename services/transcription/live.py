import asyncio
import string
from collections import deque
from dataclasses import dataclass
from statistics import fmean

from services.audio.source import SAMPLE_RATE
from services.transcription.engine import AsrSegment, AsrWord
from services.transcription.segmenter import Utterance

SAME_WORD_SAMPLES = SAMPLE_RATE // 2
"""Closer than this, equal words from two overlapping decodes are one spoken word."""


@dataclass(frozen=True, slots=True)
class LiveWord:
    text: str
    start_ms: int
    end_ms: int
    probability: float | None


@dataclass(frozen=True, slots=True)
class LiveSegment:
    seq: int
    start_ms: int
    end_ms: int
    final: bool
    text: str
    language: str | None
    avg_logprob: float | None
    no_speech_prob: float | None
    words: list[LiveWord]


type Decoded = tuple[Utterance, list[AsrSegment]]


def to_live_segment(
    utterance: Utterance, results: list[AsrSegment], previous: Decoded | None = None
) -> LiveSegment:
    """Place recognized words on the recording timeline, dropping those owned by a neighbour.

    `previous` is the utterance before this one, needed when both overlap at a forced cut.
    """
    owned = _owned_words(utterance, results, previous)
    kept = [r for r in results if not r.words or any(word in owned for word in r.words)]
    texts = [
        "".join(word.text for word in result.words if word in owned)
        if result.words
        else result.text
        for result in kept
    ]
    words = [word for result in kept for word in result.words if word in owned]
    return LiveSegment(
        seq=utterance.seq,
        start_ms=utterance.start * 1000 // SAMPLE_RATE,
        end_ms=utterance.end * 1000 // SAMPLE_RATE,
        final=utterance.final,
        text="".join(texts).strip(),
        language=next((result.language for result in kept), None),
        avg_logprob=_mean([result.avg_logprob for result in kept]),
        no_speech_prob=_mean([result.no_speech_prob for result in kept]),
        words=[
            LiveWord(
                word.text.strip(),
                _to_ms(utterance, word.start),
                max(_to_ms(utterance, word.start), _to_ms(utterance, word.end)),
                word.probability,
            )
            for word in words
        ],
    )


def _owned_words(
    utterance: Utterance, results: list[AsrSegment], previous: Decoded | None
) -> list[AsrWord]:
    before, owned = _split(utterance, results)
    if previous is None or utterance.keep_from is None:
        return owned
    # Word times jitter, so a word at the cut can be claimed by both sides or by neither.
    other, other_results = previous
    _, other_owned = _split(other, other_results)
    other_after = [
        w for r in other_results for w in r.words if _middle(other, w) >= utterance.keep_from
    ]
    if owned and other_owned and _same(utterance, owned[0], other, other_owned[-1]):
        return owned[1:]
    if before and other_after and _same(utterance, before[-1], other, other_after[0]):
        return [before[-1], *owned]
    return owned


def _split(utterance: Utterance, results: list[AsrSegment]) -> tuple[list[AsrWord], list[AsrWord]]:
    """Words before `keep_from`, and words inside the utterance."""
    words = [word for result in results for word in result.words]
    start = utterance.keep_from
    before = [w for w in words if start is not None and _middle(utterance, w) < start]
    owned = [
        w
        for w in words[len(before) :]
        if utterance.keep_until is None or _middle(utterance, w) < utterance.keep_until
    ]
    return before, owned


def _same(left: Utterance, left_word: AsrWord, right: Utterance, right_word: AsrWord) -> bool:
    apart = abs(_middle(left, left_word) - _middle(right, right_word))
    return apart < SAME_WORD_SAMPLES and _plain(left_word.text) == _plain(right_word.text)


def _plain(text: str) -> str:
    # Not isalnum: it would also remove Hindi vowel signs and make different words equal.
    return text.casefold().strip(string.whitespace + string.punctuation + "।")


def _middle(utterance: Utterance, word: AsrWord) -> float:
    return utterance.audio_start + (word.start + word.end) / 2 * SAMPLE_RATE


def _to_ms(utterance: Utterance, seconds: float) -> int:
    return utterance.audio_start * 1000 // SAMPLE_RATE + round(seconds * 1000)


def _mean(values: list[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return fmean(known) if known else None


class LiveQueue[T]:
    """Work for the live transcriber, in order.

    Finals and other items are never dropped. Only the newest partial is kept, and it is discarded
    once its utterance is final, so a slow machine loses freshness but never words.
    """

    def __init__(self) -> None:
        self._items: deque[Utterance | T] = deque()
        self._partial: Utterance | None = None
        self._ready = asyncio.Event()
        self._closed = False

    @property
    def lag_ms(self) -> int:
        samples = sum(len(i.pcm) for i in self._items if isinstance(i, Utterance))
        return samples * 1000 // SAMPLE_RATE

    def put(self, item: Utterance | T) -> None:
        if isinstance(item, Utterance) and not item.final:
            self._partial = item
        else:
            self._items.append(item)
            if isinstance(item, Utterance):
                self._partial = None
        self._ready.set()

    def close(self) -> None:
        """Let `get` drain the remaining items, then return None."""
        self._closed = True
        self._ready.set()

    async def get(self) -> Utterance | T | None:
        while True:
            if self._items:
                return self._items.popleft()
            if self._partial is not None and not self._closed:
                partial, self._partial = self._partial, None
                return partial
            if self._closed:
                return None
            self._ready.clear()
            await self._ready.wait()
