import random

import pytest

from services.diarization.engine import MIN_SHARE, SpeakerTurn, assign_speakers
from services.transcription.engine import AsrSegment, AsrWord

A, B = "SPEAKER_00", "SPEAKER_01"


def segment(*words: tuple[float, float]) -> AsrSegment:
    items = [AsrWord(" w", start, end) for start, end in words]
    return AsrSegment("w" * len(words), words[0][0], words[-1][1], words=items)


class TestAssignSpeakers:
    def test_each_segment_gets_the_speaker_covering_it(self) -> None:
        turns = [SpeakerTurn(B, 0, 2), SpeakerTurn(A, 2, 5), SpeakerTurn(B, 5, 9)]
        segments = [segment((0, 1), (1, 2)), segment((2.5, 4.5)), segment((6, 8))]
        assert assign_speakers(segments, turns) == ["Speaker 1", "Speaker 2", "Speaker 1"]

    def test_a_short_interjection_does_not_change_the_speaker(self) -> None:
        turns = [SpeakerTurn(A, 0, 3.6), SpeakerTurn(B, 3.6, 4), SpeakerTurn(A, 4, 9)]
        assert assign_speakers([segment((0, 9))], turns) == ["Speaker 1"]

    @pytest.mark.parametrize(("change", "labelled"), [(5, False), (3.1, False), (3, True)])
    def test_no_clear_majority_gives_no_speaker(self, change: float, labelled: bool) -> None:
        """The second speaker covers 9 - change of 9 seconds; below 2/3 is ambiguous."""
        turns = [SpeakerTurn(B, 0, change), SpeakerTurn(A, change, 9)]
        assert ((9 - change) / 9 >= MIN_SHARE) == labelled
        assert assign_speakers([segment((0, 9))], turns) == ["Speaker 1" if labelled else None]

    def test_speech_without_any_speaker_turn_gets_none(self) -> None:
        turns = [SpeakerTurn(A, 10, 12)]
        assert assign_speakers([segment((0, 2)), segment((10, 11))], turns) == [None, "Speaker 1"]
        assert assign_speakers([segment((0, 2))], []) == [None]

    def test_words_count_rather_than_silence_inside_the_segment(self) -> None:
        """The segment spans 0-10 s, but its words are only spoken while B talks."""
        turns = [SpeakerTurn(A, 0, 8), SpeakerTurn(B, 8, 10)]
        words = AsrSegment("x", 0, 10, words=[AsrWord(" x", 8.2, 8.6), AsrWord(" y", 9, 10)])
        assert assign_speakers([words], turns) == ["Speaker 1"]
        assert assign_speakers([AsrSegment("x", 0, 10)], turns) == ["Speaker 1"]  # A, by span

    def test_matches_a_direct_overlap_count(self) -> None:
        rng = random.Random(7)
        edges = sorted(rng.uniform(0, 600) for _ in range(400))
        turns = [
            SpeakerTurn(f"S{rng.randrange(4)}", start, end)
            for start, end in zip(edges[::2], edges[1::2], strict=True)
        ]
        segments = []
        for _ in range(300):
            start = rng.uniform(0, 590)
            count = rng.randint(1, 8)
            segments.append(segment(*[(start + i, start + i + 0.8) for i in range(count)]))

        def direct(item: AsrSegment) -> str | None:
            overlap: dict[str, float] = {}
            for word in item.words:
                for turn in turns:
                    shared = min(word.end, turn.end) - max(word.start, turn.start)
                    if shared > 0:
                        overlap[turn.speaker] = overlap.get(turn.speaker, 0) + shared
            if not overlap:
                return None
            best = max(overlap, key=overlap.__getitem__)
            return best if overlap[best] >= MIN_SHARE * sum(overlap.values()) else None

        names: dict[str, str] = {}
        expected = []
        for speaker in map(direct, segments):
            if speaker:
                names.setdefault(speaker, f"Speaker {len(names) + 1}")
            expected.append(names[speaker] if speaker else None)
        assert assign_speakers(segments, turns) == expected
        assert len(set(expected)) == 5  # four speakers and some ambiguous segments
