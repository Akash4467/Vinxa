from pathlib import Path

import pytest

from evaluation.dataset import load_manifest, read_rttm
from evaluation.metrics import (
    Errors,
    SpeakerErrors,
    Turn,
    any_script_errors,
    char_errors,
    edit_distance,
    normalize,
    speaker_errors,
    word_errors,
)
from evaluation.script import romanize, sound_key


class TestText:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Ask NOT, what your country can do!", "ask not what your country can do"),
            ("I didn't know — you were there?", "i didnt know you were there"),
            ("मैं ठीक हूँ। आप कैसे हैं?", "मैं ठीक हूँ आप कैसे हैं"),  # vowel signs kept, danda dropped
            ("  ", ""),
        ],
    )
    def test_normalize(self, text: str, expected: str) -> None:
        assert normalize(text) == expected

    def test_edit_distance(self) -> None:
        assert edit_distance("kitten", "sitting") == 3
        assert edit_distance([], ["a"]) == 1

    def test_word_errors_count_substitutions_deletions_and_insertions(self) -> None:
        errors = word_errors("ask not what your country", "Ask what you're country can")
        # not deleted, your -> youre, can inserted
        assert (errors.edits, errors.length) == (3, 5)
        assert errors.rate == pytest.approx(0.6)

    def test_char_errors_ignore_word_splits(self) -> None:
        assert char_errors("back end", "backend").edits == 0
        assert word_errors("back end", "backend").edits == 2

    def test_rates_add_up_over_a_corpus(self) -> None:
        total = Errors(1, 10) + Errors(3, 10)
        assert total.rate == pytest.approx(0.2)
        assert Errors(0, 0).rate == 0 and Errors(2, 0).rate == 1


class TestSpeakers:
    REFERENCE = [Turn("diane", 0, 2), Turn("sheila", 2, 4)]

    def test_perfect_with_other_names(self) -> None:
        hypothesis = [Turn("Speaker 2", 0, 2), Turn("Speaker 1", 2, 4)]
        assert speaker_errors(self.REFERENCE, hypothesis).total.edits == 0

    def test_missed_false_alarm_and_confusion(self) -> None:
        hypothesis = [
            Turn("A", 0, 1.5),  # 0.5 s of diane missed
            Turn("A", 2, 3),  # 1 s of sheila given diane's label: confusion
            Turn("B", 3, 5),  # sheila 3-4 correct, 4-5 false alarm
        ]
        errors = speaker_errors(self.REFERENCE, hypothesis)
        assert errors == SpeakerErrors(missed=50, false_alarm=100, confused=100, length=400)
        assert errors.total.rate == pytest.approx(250 / 400)
        assert errors.confusion.rate == pytest.approx(100 / 400)

    def test_overlapping_reference_speech_counts_both_speakers(self) -> None:
        reference = [Turn("x", 0, 2), Turn("y", 1, 2)]
        errors = speaker_errors(reference, [Turn("S1", 0, 2)])
        assert (errors.missed, errors.total.edits, errors.length) == (
            100,
            100,
            300,
        )  # y's overlapped second is missed

    def test_mapping_is_one_to_one_and_optimal(self) -> None:
        """A greedy mapping would give S1 to x (best single overlap) and lose more overall."""
        reference = [Turn("x", 0, 3), Turn("y", 3, 5)]
        hypothesis = [Turn("S1", 0, 2), Turn("S1", 3, 5), Turn("S2", 2, 3)]
        # Best: S1->y (2 s), S2->x (1 s) = 3 s correct; greedy S1->x (2 s) + S2->nothing = 2 s.
        assert speaker_errors(reference, hypothesis).confused == 500 - 300

    def test_no_speech(self) -> None:
        assert speaker_errors([], []) == SpeakerErrors(0, 0, 0, 0)
        assert SpeakerErrors(1, 2, 3, 10) + SpeakerErrors(1, 0, 0, 10) == SpeakerErrors(2, 2, 3, 20)


class TestDataset:
    def write(self, folder: Path, *lines: str) -> Path:
        (folder / "a.wav").write_bytes(b"RIFF")
        (folder / "a.rttm").write_text(
            "SPEAKER a 1 0.50 1.25 <NA> <NA> diane <NA> <NA>\n"
            "SPEAKER a 1 2.00 0.50 <NA> <NA> sheila <NA> <NA>\n",
            encoding="utf-8",
        )
        manifest = folder / "manifest.jsonl"
        manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return manifest

    def test_paths_are_relative_to_the_manifest(self, tmp_path: Path) -> None:
        manifest = self.write(
            tmp_path,
            '{"id": "a", "audio": "a.wav", "reference": "नमस्ते", "language": "hi", '
            '"speakers": "a.rttm"}',
            "",
            '{"id": "b", "audio": "a.wav", "reference": "hello"}',
        )
        a, b = load_manifest(manifest)
        assert (a.audio, a.speakers, a.language) == (tmp_path / "a.wav", tmp_path / "a.rttm", "hi")
        assert (b.language, b.speakers) == (None, None)
        assert a.speakers is not None
        assert read_rttm(a.speakers) == [Turn("diane", 0.5, 1.75), Turn("sheila", 2.0, 2.5)]

    @pytest.mark.parametrize(
        ("line", "problem"),
        [
            ('{"id": "a", "audio": "missing.wav", "reference": "x"}', "does not exist"),
            ('{"id": "a", "audio": "a.wav", "reference": ""}', "line 1"),
            ('{"id": "a", "audio": "a.wav", "reference": "x", "language": "French"}', "line 1"),
            ('{"id": "a", "audio": "a.wav", "reference": "x", "speaker": "a.rttm"}', "line 1"),
            ("not json", "line 1"),
        ],
    )
    def test_mistakes_name_the_line(self, tmp_path: Path, line: str, problem: str) -> None:
        with pytest.raises(ValueError, match=problem):
            load_manifest(self.write(tmp_path, line))

    def test_ids_are_unique(self, tmp_path: Path) -> None:
        line = '{"id": "a", "audio": "a.wav", "reference": "x"}'
        with pytest.raises(ValueError, match="line 2: id 'a' is used twice"):
            load_manifest(self.write(tmp_path, line, line))


class TestAnyScript:
    @pytest.mark.parametrize(
        ("latin", "devanagari"),
        [
            ("plan", "प्लान"),
            ("meeting", "मीटिंग"),
            ("aaj", "आज"),
            ("ka", "का"),
            ("phone", "फ़ोन"),
            ("theek", "ठीक"),
            ("hai", "है"),
            ("bhai", "भाई"),
            ("zaroori", "ज़रूरी"),
            ("2", "२"),
        ],
    )
    def test_same_word_in_either_script_has_one_key(self, latin: str, devanagari: str) -> None:
        assert sound_key(latin) == sound_key(devanagari)

    @pytest.mark.parametrize(
        ("one", "other"), [("kal", "aaj"), ("plan", "प्लेन"), ("का", "की"), ("के", "को"), ("se", "so")]
    )
    def test_different_words_differ(self, one: str, other: str) -> None:
        assert sound_key(one) != sound_key(other)

    def test_romanize(self) -> None:
        assert romanize("नमस्ते") == "namaste"  # inner virama, final vowel sign
        assert romanize("कल") == "kal"  # final inherent vowel silent
        assert romanize("हिंदी") == "hindii"

    def test_hinglish_reference_in_latin_scores_a_devanagari_transcript(self) -> None:
        reference = "Aaj ka plan theek hai, meeting kal subah hai."
        transcript = "आज का प्लान ठीक है, मीटिंग कल सुबह है।"
        assert word_errors(reference, transcript).rate == 1.0  # every word "wrong" by letters
        assert any_script_errors(reference, transcript).edits == 0
        # Still counts real errors: "nahin" for "hai", and "meeting kal subah" missing.
        assert any_script_errors(reference, "आज का प्लान ठीक नहीं है").edits == 4

    def test_known_miss(self) -> None:
        """English spelling is not phonetic; such words still count as errors (conservative)."""
        assert sound_key("friday") != sound_key("फ्राइडे")
        assert sound_key("monday") != sound_key("मंडे")
