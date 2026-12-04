from uuid import uuid4

import pytest

from services.intelligence import notes as notes_module
from services.intelligence.ask import NOT_FOUND, AnswerDraft, ask
from services.intelligence.notes import Line
from tests.test_notes import ScriptedGenerator

LINES = [
    Line(uuid4(), "Speaker 1", "The demo is on Monday."),
    Line(uuid4(), "Speaker 2", "Asha will book the room."),
]


def reply(answer: str, found: bool, lines: list[int]) -> AnswerDraft:
    return AnswerDraft(answer=answer, found=found, lines=lines)


class TestGrounding:
    def test_answer_keeps_only_lines_it_was_shown(self) -> None:
        result = ask(
            LINES, "When is the demo?", ScriptedGenerator(reply(" Monday. ", True, [1, 7, 1]))
        )
        assert (result.text, result.found, result.segment_ids) == (
            "Monday.",
            True,
            [LINES[0].segment_id],
        )

    @pytest.mark.parametrize(
        "draft",
        [
            reply("Tuesday", True, []),  # no citation
            reply("Tuesday", True, [5]),  # a line it was never shown
            reply("Monday", False, [1]),  # the model says it is not there
            reply("  ", True, [1]),
        ],
    )
    def test_ungrounded_answers_become_not_found(self, draft: AnswerDraft) -> None:
        result = ask(LINES, "When?", ScriptedGenerator(draft))
        assert (result.text, result.found, result.segment_ids) == (NOT_FOUND, False, [])

    def test_no_transcript_needs_no_request(self) -> None:
        generator = ScriptedGenerator()
        assert ask([], "When?", generator).found is False
        assert generator.requests == []


class TestLongMeetings:
    def test_the_part_sharing_most_words_is_sent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(notes_module, "PART_CHARS", 60)
        lines = [
            Line(uuid4(), None, "We talked about the budget for hiring."),
            Line(uuid4(), None, "The customer demo moves to Monday."),
            Line(uuid4(), None, "Lunch was good."),
        ]
        generator = ScriptedGenerator(reply("Monday", True, [2]))
        result = ask(lines, "When is the customer demo?", generator)
        [(_, prompt, _)] = generator.requests
        assert "[2] Unknown speaker: The customer demo moves to Monday." in prompt
        assert "budget" not in prompt
        assert result.segment_ids == [lines[1].segment_id]  # numbers stay meeting-wide
