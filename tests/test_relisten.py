from dataclasses import dataclass, field

import numpy as np
import pytest
from numpy.typing import NDArray

from services.audio.source import SAMPLE_RATE
from services.transcription.engine import AsrOptions, AsrSegment, AsrWord
from services.transcription.relisten import WIDE_BEAM, relisten

PCM = np.zeros(10 * SAMPLE_RATE, np.int16)
OPTIONS = AsrOptions(beam_size=5, skip_silence=True, hotwords="Vinxa", relisten_below=0.5)


def segment(text: str, start: float, *probabilities: float, language: str = "hi") -> AsrSegment:
    """One word per probability, spread evenly over one second from `start`."""
    names = text.split()
    words = [
        AsrWord(f" {name}", start + i / len(names), start + (i + 1) / len(names), p)
        for i, (name, p) in enumerate(zip(names, probabilities, strict=True))
    ]
    return AsrSegment(f" {text}", start, start + 1, -0.5, 0.0, language, words)


@dataclass
class Listener:
    """Answers each closer listen with the next prepared decoding, timed from the clip start."""

    replies: list[list[AsrSegment]]
    calls: list[tuple[int, AsrOptions]] = field(default_factory=list)

    def transcribe(self, pcm: NDArray[np.int16], options: AsrOptions) -> list[AsrSegment]:
        self.calls.append((len(pcm), options))
        return self.replies.pop(0)


class TestRelisten:
    def test_confident_segments_are_left_alone(self) -> None:
        listener = Listener([])
        clear = [segment("all clear", 1, 0.9, 0.8)]
        assert relisten(clear, PCM, listener, OPTIONS) == clear
        assert listener.calls == []

    def test_turned_off(self) -> None:
        listener = Listener([])
        unsure = [segment("mumble", 1, 0.1)]
        assert relisten(unsure, PCM, listener, AsrOptions(relisten_below=0)) == unsure

    def test_more_confident_decoding_replaces_it_and_keeps_the_first(self) -> None:
        before = segment("we meet on monday", 0, 0.9, 0.9, 0.9, 0.9)
        unsure = segment("ship it fry day", 2, 0.9, 0.9, 0.2, 0.3)
        listener = Listener([[segment("ship it Friday", 0.25, 0.9, 0.9, 0.8, language="hi")]])
        [_, again] = relisten([before, unsure], PCM, listener, OPTIONS)

        assert (again.text, again.first_text) == (" ship it Friday", " ship it fry day")
        assert [w.text for w in again.words] == [" ship", " it", " Friday"]
        # The clip starts 0.25 s before the segment, so 0.25 s into the clip is the segment start.
        assert again.words[0].start == pytest.approx(2.0)
        assert (again.start, again.end) == (2, 3)
        [(samples, options)] = listener.calls
        assert samples == int(1.5 * SAMPLE_RATE)
        assert (options.language, options.beam_size, options.skip_silence) == (
            "hi",
            WIDE_BEAM,
            False,
        )
        assert (options.initial_prompt, options.hotwords, options.relisten_below) == (
            "we meet on monday",
            "Vinxa",
            0,
        )

    @pytest.mark.parametrize(
        "reply",
        [
            [segment("ship it fry", 0.25, 0.3, 0.3, 0.3)],  # less confident
            [],  # heard nothing
            [segment("ship it", 0.25, 0.95, 0.95)],  # same words: nothing to mark as changed
            [segment("ship ship ship ship ship ship ship", 0.25, *[0.99] * 7)],  # repeating itself
        ],
    )
    def test_first_decoding_is_kept_otherwise(self, reply: list[AsrSegment]) -> None:
        unsure = segment("ship it", 2, 0.9, 0.2)
        [kept] = relisten([unsure], PCM, Listener([reply]), OPTIONS)
        assert kept == unsure

    def test_clip_stays_inside_the_audio(self) -> None:
        listener = Listener([[]])
        relisten([segment("end", 9.9, 0.1)], PCM, listener, OPTIONS)
        assert listener.calls[0][0] == len(PCM) - int(9.65 * SAMPLE_RATE)
