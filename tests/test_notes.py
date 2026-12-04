from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from services.intelligence import notes as notes_module
from services.intelligence.notes import (
    ActionDraft,
    CitedDraft,
    Line,
    MergedDraft,
    NotesDraft,
    QuestionDraft,
    mentions,
    split,
    write_notes,
)


class ScriptedGenerator:
    """Answers each request with the next prepared draft and records what it was asked."""

    name = "scripted"

    def __init__(self, *answers: BaseModel) -> None:
        self.answers = list(answers)
        self.requests: list[tuple[str, str, type[BaseModel]]] = []

    def generate[T: BaseModel](self, system: str, prompt: str, schema: type[T]) -> T:
        self.requests.append((system, prompt, schema))
        answer = self.answers.pop(0)
        assert isinstance(answer, schema)
        return answer


def draft(**fields: Any) -> NotesDraft:
    empty: dict[str, Any] = {
        "summary": "S",
        "topics": [],
        "decisions": [],
        "plans": [],
        "action_items": [],
        "questions": [],
    }
    return NotesDraft.model_validate(empty | fields)


def question(
    text: str, lines: list[int], answer: str | None = None, answer_lines: list[int] | None = None
) -> Any:
    return QuestionDraft(text=text, lines=lines, answer=answer, answer_lines=answer_lines or [])


def action(text: str, lines: list[int], owner: str | None = None, due: str | None = None) -> Any:
    return ActionDraft(text=text, lines=lines, owner=owner, due=due)


LINES = [
    Line(uuid4(), "Speaker 1", "Let's ship the beta on Friday."),
    Line(uuid4(), "Speaker 2", "Agreed. Priya will update the release notes by Thursday."),
    Line(uuid4(), None, "Who owns the database migration?"),
]


def ids(*numbers: int) -> list[UUID]:
    return [LINES[number - 1].segment_id for number in numbers]


def run(answer: NotesDraft, lines: list[Line] = LINES) -> Any:
    return write_notes(lines, ScriptedGenerator(answer), lambda finished, total: None)


class TestGrounding:
    def test_cited_items_keep_their_segments(self) -> None:
        notes = run(
            draft(
                summary=" Beta plans. ",
                topics=["Beta", "beta ", "Release notes", ""],
                decisions=[CitedDraft(text="Ship the beta on Friday", lines=[1, 2, 1])],
                plans=[CitedDraft(text="Release notes before the beta", lines=[2])],
                questions=[question("Who owns the migration?", [3])],
            )
        )
        assert notes.summary == "Beta plans."
        assert notes.topics == ["Beta", "Release notes"]
        assert [(d.text, d.segment_ids) for d in notes.decisions] == [
            ("Ship the beta on Friday", ids(1, 2))
        ]
        assert [(p.text, p.segment_ids) for p in notes.plans] == [
            ("Release notes before the beta", ids(2))
        ]
        [open_question] = notes.questions
        assert (open_question.segment_ids, open_question.answer) == (ids(3), None)
        assert notes.dropped == 0

    @pytest.mark.parametrize("lines", [[], [0], [4], [-1, 99]])
    def test_items_without_a_real_citation_are_dropped_and_counted(self, lines: list[int]) -> None:
        notes = run(
            draft(
                decisions=[CitedDraft(text="Invented decision", lines=lines)],
                action_items=[action("Invented task", lines, owner="Priya")],
                plans=[CitedDraft(text="Invented plan", lines=lines)],
                questions=[question("Invented question", lines, "Yes", [1])],
            )
        )
        assert (notes.decisions, notes.plans, notes.action_items, notes.questions) == (
            [],
            [],
            [],
            [],
        )
        assert notes.dropped == 4

    def test_answer_keeps_its_own_citation(self) -> None:
        notes = run(draft(questions=[question("When is the beta?", [1], "On Friday", [2, 1])]))
        [item] = notes.questions
        assert (item.answer, item.segment_ids, item.answer_ids) == ("On Friday", ids(1), ids(2, 1))

    @pytest.mark.parametrize(("answer", "lines"), [("Friday", []), ("Friday", [9]), (" ", [1])])
    def test_answer_without_a_real_citation_leaves_the_question_unanswered(
        self, answer: str, lines: list[int]
    ) -> None:
        notes = run(draft(questions=[question("When is the beta?", [1], answer, lines)]))
        [item] = notes.questions
        assert (item.answer, item.answer_ids) == (None, [])
        assert notes.dropped == (0 if not answer.strip() else 1)

    def test_blank_items_are_dropped(self) -> None:
        notes = run(draft(decisions=[CitedDraft(text="  ", lines=[1])]))
        assert (notes.decisions, notes.dropped) == ([], 1)

    def test_owner_and_deadline_stated_in_the_cited_line_are_kept(self) -> None:
        notes = run(
            draft(action_items=[action("Update release notes", [2], "Priya", "by  thursday")])
        )
        [item] = notes.action_items
        assert (item.owner, item.due, item.segment_ids) == ("Priya", "by  thursday", ids(2))

    def test_owner_and_deadline_not_in_the_cited_lines_become_unknown(self) -> None:
        """Priya and Thursday appear in line 2, but the item cites only line 1."""
        notes = run(draft(action_items=[action("Ship the beta", [1], "Priya", "Thursday")]))
        [item] = notes.action_items
        assert (item.text, item.owner, item.due) == ("Ship the beta", None, None)

    def test_invented_owner_and_deadline_become_unknown(self) -> None:
        notes = run(draft(action_items=[action("Ship", [1], "Rahul", "next Monday")]))
        assert (notes.action_items[0].owner, notes.action_items[0].due) == (None, None)

    def test_speaker_label_can_be_the_owner(self) -> None:
        notes = run(draft(action_items=[action("Ship the beta", [1], "Speaker 1", "Friday")]))
        assert (notes.action_items[0].owner, notes.action_items[0].due) == ("Speaker 1", "Friday")

    def test_blank_owner_is_unknown(self) -> None:
        notes = run(draft(action_items=[action("Ship the beta", [1], " ", "")]))
        assert (notes.action_items[0].owner, notes.action_items[0].due) == (None, None)


class TestMentions:
    @pytest.mark.parametrize(
        ("text", "phrase", "expected"),
        [
            ("Priya will do it", "priya", True),
            ("Priyanka will do it", "Priya", False),
            ("see you on Fridays", "Friday", False),
            ("by next\n Friday.", "next friday", True),
            ("राम करेगा", "राम", True),
            ("रामू करेगा", "राम", False),  # the vowel sign makes it a different name
            ("anything", "", False),
        ],
    )
    def test_whole_words_only(self, text: str, phrase: str, expected: bool) -> None:
        assert mentions(text, phrase) is expected


class TestPrompt:
    def test_lines_are_numbered_with_speakers(self) -> None:
        generator = ScriptedGenerator(draft())
        write_notes(LINES, generator, lambda finished, total: None)
        [(system, prompt, schema)] = generator.requests
        assert schema is NotesDraft and "Never add names" in system
        assert prompt.splitlines()[1:] == [
            "[1] Speaker 1: Let's ship the beta on Friday.",
            "[2] Speaker 2: Agreed. Priya will update the release notes by Thursday.",
            "[3] Unknown speaker: Who owns the database migration?",
        ]

    def test_no_lines_needs_no_request(self) -> None:
        generator = ScriptedGenerator()
        notes = write_notes([], generator, lambda finished, total: None)
        assert (notes.summary, generator.requests) == ("", [])


class TestLongMeetings:
    def test_parts_are_consecutive_and_numbered_across_the_meeting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(notes_module, "PART_CHARS", 100)
        lines = [Line(uuid4(), "Speaker 1", f"sentence {i:02} " + "x" * 10) for i in range(7)]
        parts = split(lines)
        assert [list(part) for part in parts] == [[1, 2], [3, 4], [5, 6], [7]]
        assert [line for part in parts for line in part.values()] == lines

    def test_parts_are_summarized_then_merged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(notes_module, "PART_CHARS", 100)
        lines = [Line(uuid4(), "Speaker 1", f"Point {i}. " + "x" * 20) for i in range(1, 5)]
        assert [list(part) for part in split(lines)] == [[1, 2], [3, 4]]
        generator = ScriptedGenerator(
            draft(
                summary="First half", topics=["Alpha"], decisions=[CitedDraft(text="A", lines=[1])]
            ),
            # Line 1 belongs to the first part, so citing it from the second is invalid.
            draft(
                summary="Second half",
                topics=["alpha", "Beta"],
                decisions=[CitedDraft(text="B", lines=[3]), CitedDraft(text="C", lines=[1])],
            ),
            MergedDraft(summary="Whole meeting", topics=["Alpha", "ALPHA", "Beta"]),
        )
        progress: list[tuple[int, int]] = []
        notes = write_notes(lines, generator, lambda done, total: progress.append((done, total)))

        assert progress == [(1, 3), (2, 3), (3, 3)]
        assert (notes.summary, notes.topics) == ("Whole meeting", ["Alpha", "Beta"])
        merge_prompt = generator.requests[-1][1]
        assert "Part 1: First half" in merge_prompt and "Part 2: Second half" in merge_prompt
        assert [(d.text, d.segment_ids) for d in notes.decisions] == [
            ("A", [lines[0].segment_id]),
            ("B", [lines[2].segment_id]),
        ]
        assert notes.dropped == 1
