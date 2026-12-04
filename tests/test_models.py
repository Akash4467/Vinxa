"""Real Silero and Whisper on real speech. Skipped with a reason when assets are not downloaded."""

import importlib.util
import json
import os
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from services.audio.source import SAMPLE_RATE, FileAudioSource
from services.diarization.engine import SpeakerTurn
from services.diarization.pyannote import PyannoteDiarizer
from services.transcription.engine import AsrOptions, ModelUnavailableError
from services.transcription.final import transcribe_recording
from services.transcription.live import to_live_segment
from services.transcription.segmenter import LiveSegmenter, Pause, SegmenterConfig, Utterance
from services.transcription.whisper import WhisperTranscriber
from services.vad.silero import WINDOW, SileroVad

LOCAL = Path(__file__).resolve().parent.parent / ".local"
SAMPLE = LOCAL / "samples" / "jfk.flac"
BASE = LOCAL / "models" / "base"
JFK_WORDS = (
    "and so my fellow americans ask not what your country can do for you "
    "ask what you can do for your country"
).split()

needs_sample = pytest.mark.skipif(
    not SAMPLE.exists(), reason="run: uv run python scripts/models.py sample"
)
needs_base = pytest.mark.skipif(
    not BASE.exists(), reason="run: uv run python scripts/models.py base"
)
DIARIZATION = LOCAL / "models" / "diarization"
PYANNOTE = importlib.util.find_spec("pyannote.audio")
needs_diarization = pytest.mark.skipif(
    PYANNOTE is None or not DIARIZATION.exists(),
    reason="run: uv sync --group diarization; uv run python scripts/models.py diarization",
)


@pytest.fixture
async def jfk() -> NDArray[np.int16]:
    chunks = [chunk.pcm async for chunk in FileAudioSource(SAMPLE, 10**7).chunks()]
    return np.frombuffer(b"".join(chunks), np.int16)


@pytest.fixture(scope="module")
def whisper() -> WhisperTranscriber:
    return WhisperTranscriber(BASE, "cpu", "int8")


def words_of(text: str) -> list[str]:
    return "".join(c for c in text.lower() if c.isalnum() or c == " ").split()


@needs_sample
class TestSilero:
    def test_separates_speech_from_silence(self, jfk: NDArray[np.int16]) -> None:
        vad = SileroVad()
        speech = jfk[: len(jfk) // WINDOW * WINDOW]
        assert np.mean([p > 0.5 for p in vad.probabilities(speech)]) > 0.5
        vad.reset()
        assert max(vad.probabilities(np.zeros(WINDOW * 100, np.int16))) < 0.5

    def test_streaming_equals_one_pass(self, jfk: NDArray[np.int16]) -> None:
        audio = jfk[: WINDOW * 200]
        whole = SileroVad().probabilities(audio)
        vad = SileroVad()
        parts = [
            p
            for i in range(0, len(audio), WINDOW)
            for p in vad.probabilities(audio[i : i + WINDOW])
        ]
        assert parts == pytest.approx(whole, abs=1e-4)

    def test_agrees_with_the_reference_implementation(self, jfk: NDArray[np.int16]) -> None:
        from faster_whisper.vad import get_vad_model

        audio = jfk[: WINDOW * 200]
        reference = get_vad_model()(audio.astype(np.float32) / 32768)
        assert SileroVad().probabilities(audio) == pytest.approx(
            list(np.ravel(reference)), abs=1e-3
        )

    def test_reset_forgets_previous_audio(self, jfk: NDArray[np.int16]) -> None:
        vad = SileroVad()
        first = vad.probabilities(jfk[: WINDOW * 20])
        vad.probabilities(jfk[WINDOW * 20 : WINDOW * 100])
        vad.reset()
        assert vad.probabilities(jfk[: WINDOW * 20]) == pytest.approx(first)


@needs_sample
@needs_base
class TestWhisper:
    def test_transcribes_real_speech_with_word_times(
        self, whisper: WhisperTranscriber, jfk: NDArray[np.int16]
    ) -> None:
        segments = whisper.transcribe(jfk, AsrOptions(language="en"))
        text = " ".join(words_of("".join(s.text for s in segments)))
        assert "ask not what your country can do for you" in text
        words = [word for segment in segments for word in segment.words]
        assert all(0 <= w.start <= w.end <= 11.1 for w in words)
        assert "".join(w.text for w in words) == "".join(s.text for s in segments)

    def test_detects_language(self, whisper: WhisperTranscriber, jfk: NDArray[np.int16]) -> None:
        assert whisper.transcribe(jfk, AsrOptions())[0].language == "en"

    @pytest.mark.parametrize(
        ("languages", "expected"), [(("en", "hi"), "en"), (("hi", "en"), "en"), (("hi",), "hi")]
    )
    def test_detection_only_chooses_allowed_languages(
        self,
        whisper: WhisperTranscriber,
        jfk: NDArray[np.int16],
        languages: tuple[str, ...],
        expected: str,
    ) -> None:
        segments = whisper.transcribe(jfk, AsrOptions(languages=languages))
        assert {segment.language for segment in segments} == {expected}
        if expected == "en":
            assert "ask not what your country" in " ".join(
                words_of("".join(s.text for s in segments))
            )

    def test_a_meeting_language_overrides_the_allowed_list(
        self, whisper: WhisperTranscriber, jfk: NDArray[np.int16]
    ) -> None:
        segments = whisper.transcribe(jfk, AsrOptions(language="en", languages=("hi",)))
        assert segments[0].language == "en"

    def test_live_pipeline_gets_every_word(
        self, whisper: WhisperTranscriber, jfk: NDArray[np.int16]
    ) -> None:
        assert words_of(self._live_text(whisper, jfk, SegmenterConfig())) == JFK_WORDS

    @pytest.mark.parametrize("chunk_seconds", [4, 5, 6, 60])
    async def test_final_pass_cut_at_quiet_moments_gets_every_word(
        self, whisper: WhisperTranscriber, chunk_seconds: int
    ) -> None:
        async def ignore(samples: int) -> None:
            pass

        segments = await transcribe_recording(
            FileAudioSource(SAMPLE, 10**7),
            whisper,
            SileroVad(),
            AsrOptions("en", 5, "Americans", skip_silence=True),
            ignore,
            chunk_seconds * SAMPLE_RATE,
            60 * WINDOW,
        )
        assert words_of("".join(segment.text for segment in segments)) == JFK_WORDS
        starts = [word.start for segment in segments for word in segment.words]
        assert starts == sorted(starts) and starts[-1] < 11.1

    @pytest.mark.parametrize("max_utterance_ms", [4500, 5000, 6000])
    def test_cuts_at_short_silences_lose_and_repeat_no_words(
        self, whisper: WhisperTranscriber, jfk: NDArray[np.int16], max_utterance_ms: int
    ) -> None:
        config = SegmenterConfig(
            max_utterance_ms=max_utterance_ms, cut_search_ms=3000, min_silence_ms=3000
        )
        assert words_of(self._live_text(whisper, jfk, config)) == JFK_WORDS

    @pytest.mark.parametrize("max_utterance_ms", [4000, 4500, 5000])
    def test_cuts_inside_continuous_speech_lose_and_repeat_no_words(
        self, whisper: WhisperTranscriber, jfk: NDArray[np.int16], max_utterance_ms: int
    ) -> None:
        """Splicing out the pauses also damages some sounds, so the reference is the same spliced
        audio decoded whole. Substituted words are allowed, missing or extra words are not."""
        speech = jfk[: len(jfk) // WINDOW * WINDOW]
        voiced = np.repeat(np.array(SileroVad().probabilities(speech)) > 0.3, WINDOW)
        spliced = speech[voiced]
        whole = whisper.transcribe(spliced, AsrOptions(language="en"))
        expected = words_of("".join(segment.text for segment in whole))
        config = SegmenterConfig(
            max_utterance_ms=max_utterance_ms, cut_search_ms=1500, end_threshold=0.0
        )
        actual = words_of(self._live_text(whisper, spliced, config))
        changes = SequenceMatcher(a=expected, b=actual, autojunk=False).get_opcodes()
        assert [
            change for change in changes if change[2] - change[1] != change[4] - change[3]
        ] == [], (expected, actual)

    def _live_text(
        self, whisper: WhisperTranscriber, audio: NDArray[np.int16], config: SegmenterConfig
    ) -> str:
        segmenter = LiveSegmenter(SileroVad(), config)
        outputs = []
        for start in range(0, len(audio), SAMPLE_RATE // 10):
            outputs += segmenter.feed(audio[start : start + SAMPLE_RATE // 10])
        outputs += segmenter.flush()
        finals = [u for u in outputs if isinstance(u, Utterance) and u.final]
        assert len(finals) > 1
        texts = []
        previous = None
        for utterance in finals:
            results = whisper.transcribe(utterance.pcm, AsrOptions(language="en"))
            texts.append(to_live_segment(utterance, results, previous).text)
            previous = (utterance, results)
        return " ".join(texts)

    def test_inserted_pause_is_preserved(
        self, whisper: WhisperTranscriber, jfk: NDArray[np.int16]
    ) -> None:
        gap = 5 * SAMPLE_RATE
        audio = np.concatenate([jfk, np.zeros(gap, np.int16), jfk])
        segmenter = LiveSegmenter(SileroVad(), SegmenterConfig())
        outputs = segmenter.feed(audio) + segmenter.flush()
        covering = [
            pause
            for pause in outputs
            if isinstance(pause, Pause)
            and pause.start <= len(jfk) + SAMPLE_RATE // 10
            and pause.end >= len(jfk) + gap
        ]
        assert len(covering) == 1

    def test_silence_produces_no_utterance(self) -> None:
        segmenter = LiveSegmenter(SileroVad(), SegmenterConfig())
        outputs = segmenter.feed(np.zeros(5 * SAMPLE_RATE, np.int16)) + segmenter.flush()
        assert [o for o in outputs if isinstance(o, Utterance)] == []


class TestUnavailableModel:
    def test_missing_model_explains_how_to_install_it(self, tmp_path: Path) -> None:
        with pytest.raises(ModelUnavailableError, match=r"scripts/models.py small"):
            WhisperTranscriber(tmp_path / "small", "cpu", "int8")

    def test_corrupted_model(self, tmp_path: Path) -> None:
        folder = tmp_path / "small"
        folder.mkdir()
        (folder / "model.bin").write_bytes(b"not a model")
        with pytest.raises(ModelUnavailableError, match="cannot run"):
            WhisperTranscriber(folder, "cpu", "int8")

    @needs_base
    def test_unsupported_compute_type(self) -> None:
        with pytest.raises(ModelUnavailableError, match="cannot run"):
            WhisperTranscriber(BASE, "cpu", "nonsense")


@pytest.fixture(scope="module")
def diarizer() -> PyannoteDiarizer:
    return PyannoteDiarizer(DIARIZATION, "cpu", 4)


@needs_diarization
class TestPyannote:
    """pyannote's own two-speaker sample, scored against its reference speaker times."""

    async def test_finds_both_speakers_at_the_right_times(self, diarizer: PyannoteDiarizer) -> None:
        assert PYANNOTE is not None and PYANNOTE.submodule_search_locations
        sample = Path(PYANNOTE.submodule_search_locations[0]) / "sample"
        source = FileAudioSource(sample / "sample.wav", 10**7)
        pcm = np.frombuffer(b"".join([chunk.pcm async for chunk in source.chunks()]), np.int16)
        turns = diarizer.diarize(pcm)

        reference = [
            SpeakerTurn(fields[7], float(fields[3]), float(fields[3]) + float(fields[4]))
            for fields in map(str.split, (sample / "sample.rttm").read_text().splitlines())
        ]
        assert len({turn.speaker for turn in turns}) == 2
        assert all(a.end <= b.start for a, b in zip(turns, turns[1:], strict=False))
        # Share of reference speech whose found speaker maps to the reference speaker.
        overlap: dict[tuple[str, str], float] = {}
        for ref in reference:
            for turn in turns:
                shared = min(ref.end, turn.end) - max(ref.start, turn.start)
                if shared > 0:
                    key = (ref.speaker, turn.speaker)
                    overlap[key] = overlap.get(key, 0) + shared
        mapping: dict[str, str] = {}
        for (ref_speaker, found), _ in sorted(overlap.items(), key=lambda item: -item[1]):
            if ref_speaker not in mapping and found not in mapping.values():
                mapping[ref_speaker] = found
        matched = sum(
            v for (ref_speaker, found), v in overlap.items() if mapping[ref_speaker] == found
        )
        speech = sum(ref.end - ref.start for ref in reference)
        assert matched / speech > 0.85, (matched / speech, turns)

    def test_never_reports_usage(self, diarizer: PyannoteDiarizer) -> None:
        from pyannote.audio.telemetry.metrics import is_metrics_enabled

        assert not is_metrics_enabled()
        assert os.environ["HF_HUB_OFFLINE"] == "1"

    def test_unknown_device(self) -> None:
        with pytest.raises(ModelUnavailableError, match="cannot run on nonsense"):
            PyannoteDiarizer(DIARIZATION, "nonsense", 4)


class TestUnavailableDiarizer:
    def test_missing_model_explains_how_to_install_it(self, tmp_path: Path) -> None:
        with pytest.raises(ModelUnavailableError, match="scripts/models.py diarization"):
            PyannoteDiarizer(tmp_path, "cpu", 4)


def ollama_has(model: str) -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=2) as response:  # noqa: S310
            return model in {item["name"] for item in json.load(response)["models"]}
    except OSError:
        return False


NOTES_MODEL = "qwen3:4b"
needs_notes_model = pytest.mark.skipif(
    not ollama_has(NOTES_MODEL), reason=f"start Ollama and run: ollama pull {NOTES_MODEL}"
)


@needs_notes_model
class TestMeetingNotes:
    MEETING = [
        ("Speaker 1", "Okay, let's start. The beta release is ready for testing."),
        ("Speaker 2", "Great. I think we should ship the beta to customers on Friday."),
        ("Speaker 1", "Agreed, we ship the beta on Friday."),
        ("Speaker 2", "Priya, can you update the release notes by Thursday?"),
        ("Speaker 3", "Yes, I will update the release notes by Thursday."),
        ("Speaker 1", "Do we still support the old Android app? Nobody knows yet."),
        ("Speaker 2", "When is the customer demo?"),
        ("Speaker 3", "The demo is on Monday morning."),
    ]

    def test_real_model_gives_grounded_notes(self) -> None:
        from uuid import uuid4

        from services.intelligence.notes import Line, mentions, write_notes
        from services.intelligence.ollama import OllamaGenerator

        lines = [Line(uuid4(), speaker, text) for speaker, text in self.MEETING]
        by_id = {line.segment_id: line for line in lines}
        generator = OllamaGenerator("http://127.0.0.1:11434", NOTES_MODEL, 8192)
        notes = write_notes(lines, generator, lambda done, total: None)

        assert notes.summary
        assert any(
            lines[1].segment_id in d.segment_ids or lines[2].segment_id in d.segment_ids
            for d in notes.decisions
        ), notes
        release = [item for item in notes.action_items if "release notes" in item.text.lower()]
        assert release and release[0].owner in {"Priya", "Speaker 3"}, notes
        assert release[0].due and "thursday" in release[0].due.lower(), notes
        demo = [q for q in notes.questions if lines[6].segment_id in q.segment_ids]
        assert demo and demo[0].answer and "monday" in demo[0].answer.lower(), notes
        assert lines[7].segment_id in demo[0].answer_ids, notes
        android = [q for q in notes.questions if lines[5].segment_id in q.segment_ids]
        # "Nobody knows yet" may be taken as the answer; any other answer would be invented.
        assert android, notes
        assert android[0].answer is None or "know" in android[0].answer.lower(), notes
        for item in notes.action_items:
            cited = " ".join(f"{by_id[i].speaker}: {by_id[i].text}" for i in item.segment_ids)
            assert item.owner is None or mentions(cited, item.owner)
            assert item.due is None or mentions(cited, item.due)


class TestAskMeeting:
    def test_real_model_answers_from_the_transcript_or_says_it_cannot(self) -> None:
        from uuid import uuid4

        from services.intelligence.ask import NOT_FOUND, ask
        from services.intelligence.notes import Line
        from services.intelligence.ollama import OllamaGenerator

        lines = [Line(uuid4(), s, t) for s, t in TestMeetingNotes.MEETING]
        generator = OllamaGenerator("http://127.0.0.1:11434", NOTES_MODEL, 8192)

        who = ask(lines, "Who will update the release notes, and by when?", generator)
        assert who.found and "thursday" in who.text.lower(), who
        assert {lines[3].segment_id, lines[4].segment_id} & set(who.segment_ids), who

        budget = ask(lines, "What budget was approved for marketing?", generator)
        assert (budget.found, budget.text) == (False, NOT_FOUND), budget


class TestLanguageSetting:
    def test_defaults_to_english_and_hindi(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from shared.settings import Settings

        monkeypatch.delenv("VINXA_LANGUAGES", raising=False)
        assert Settings(database_url="postgresql://x", _env_file=None).languages == ["en", "hi"]
        monkeypatch.setenv("VINXA_LANGUAGES", '["hi"]')
        assert Settings(database_url="postgresql://x", _env_file=None).languages == ["hi"]

    def test_rejects_names_that_are_not_language_codes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pydantic import ValidationError

        from shared.settings import Settings

        monkeypatch.setenv("VINXA_LANGUAGES", '["Hindi"]')
        with pytest.raises(ValidationError):
            Settings(database_url="postgresql://x", _env_file=None)
