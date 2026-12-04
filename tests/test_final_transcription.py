from collections.abc import AsyncIterator

import numpy as np
import pytest
from numpy.typing import NDArray

from services.audio.source import SAMPLE_RATE, AudioChunk
from services.transcription.engine import AsrOptions, AsrSegment
from services.transcription.final import transcribe_recording
from services.transcription.glossary import Glossary, GlossaryTerm
from tests.fakes import LengthTranscriber, LoudnessVad

CHUNK = 10 * SAMPLE_RATE
SEARCH = 4 * SAMPLE_RATE


def loud(seconds: float) -> bytes:
    return np.full(int(seconds * SAMPLE_RATE), 10_000, np.int16).tobytes()


def quiet(seconds: float) -> bytes:
    return bytes(int(seconds * SAMPLE_RATE) * 2)


class Source:
    def __init__(self, pcm: bytes) -> None:
        self._pcm = pcm

    async def chunks(self) -> AsyncIterator[AudioChunk]:
        for start in range(0, len(self._pcm), 3200):
            yield AudioChunk(start // 2, self._pcm[start : start + 3200])


class RecordingTranscriber(LengthTranscriber):
    def __init__(self) -> None:
        super().__init__()
        self.lengths: list[int] = []
        self.options: list[AsrOptions] = []

    def transcribe(self, pcm: NDArray[np.int16], options: AsrOptions) -> list[AsrSegment]:
        self.lengths.append(len(pcm))
        self.options.append(options)
        return super().transcribe(pcm, options)


async def run(pcm: bytes, transcriber: RecordingTranscriber) -> tuple[list[AsrSegment], list[int]]:
    reported: list[int] = []

    async def progress(samples: int) -> None:
        reported.append(samples)

    segments = await transcribe_recording(
        Source(pcm),
        transcriber,
        LoudnessVad(),
        AsrOptions("en", 5, "Vinxa", True),
        progress,
        CHUNK,
        SEARCH,
    )
    return segments, reported


class TestTranscribeRecording:
    async def test_cuts_in_silence_and_keeps_the_timeline(self) -> None:
        transcriber = RecordingTranscriber()
        segments, reported = await run(loud(7) + quiet(1) + loud(6), transcriber)
        first, rest = transcriber.lengths
        assert 7 * SAMPLE_RATE <= first <= 8 * SAMPLE_RATE
        assert first + rest == 14 * SAMPLE_RATE
        assert reported == [first, first + rest]
        assert segments[1].start == first / SAMPLE_RATE
        assert segments[1].words[0].start == first / SAMPLE_RATE
        starts = [word.start for segment in segments for word in segment.words]
        assert starts == sorted(starts)

    async def test_continuous_speech_is_still_cut_without_losing_audio(self) -> None:
        transcriber = RecordingTranscriber()
        await run(loud(25), transcriber)
        assert len(transcriber.lengths) == 4  # no quiet moment: cut where the search begins
        assert all(length <= CHUNK for length in transcriber.lengths)
        assert sum(transcriber.lengths) == 25 * SAMPLE_RATE

    async def test_short_recording_is_one_chunk(self) -> None:
        transcriber = RecordingTranscriber()
        segments, reported = await run(loud(3), transcriber)
        assert transcriber.lengths == [3 * SAMPLE_RATE]
        assert reported == [3 * SAMPLE_RATE]
        assert len(segments) == 1 and segments[0].start == 0

    async def test_options_reach_the_model(self) -> None:
        transcriber = RecordingTranscriber()
        await run(loud(3), transcriber)
        assert transcriber.options == [AsrOptions("en", 5, "Vinxa", True)]

    async def test_empty_recording(self) -> None:
        transcriber = RecordingTranscriber()
        assert await run(b"", transcriber) == ([], [])
        assert transcriber.lengths == []


class TestGlossary:
    def test_variants_become_the_approved_spelling(self) -> None:
        glossary = Glossary([GlossaryTerm("Vinxa", ["vinksa", "vin xa"])])
        assert glossary.normalize("Vinksa and vin  xa, VINKSA.") == "Vinxa and Vinxa, Vinxa."

    @pytest.mark.parametrize("text", ["vinksas", "avinksa", "vinksa_x", "plain text", ""])
    def test_other_words_are_untouched(self, text: str) -> None:
        assert Glossary([GlossaryTerm("Vinxa", ["vinksa"])]).normalize(text) is None

    def test_the_term_itself_is_not_recased(self) -> None:
        assert Glossary([GlossaryTerm("IT", ["eye tee"])]).normalize("it works") is None

    def test_longest_variant_wins(self) -> None:
        glossary = Glossary(
            [GlossaryTerm("backend", ["back end"]), GlossaryTerm("Backend Team", ["back end team"])]
        )
        assert glossary.normalize("the back end team") == "the Backend Team"

    def test_special_characters_are_literal(self) -> None:
        glossary = Glossary([GlossaryTerm("C++", ["c plus plus"]), GlossaryTerm("x", ["a.b"])])
        assert glossary.normalize("learn c plus plus") == "learn C++"
        assert glossary.normalize("axb") is None

    def test_hindi_vowel_signs_are_part_of_the_word(self) -> None:
        glossary = Glossary([GlossaryTerm("राम", ["रम"])])
        assert glossary.normalize("रम आया") == "राम आया"
        assert glossary.normalize("रमा आया") is None  # "ा" is a vowel sign, not a boundary

    def test_hotwords(self) -> None:
        assert Glossary([]).hotwords is None
        assert Glossary([]).normalize("text") is None
        glossary = Glossary([GlossaryTerm("Vinxa", []), GlossaryTerm("pyannote", [])])
        assert glossary.hotwords == "Vinxa pyannote"
