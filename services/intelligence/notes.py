"""Meeting notes from a final transcript. Every cited item must point at real transcript lines."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import BaseModel

from services.intelligence.engine import TextGenerator
from services.transcription.glossary import is_word_part

PART_CHARS = 12_000
"""About 3,000 tokens of transcript per request; longer meetings are summarized in parts."""

SYSTEM = """You write meeting notes from a numbered transcript.
Use only what the transcript says. Never add names, dates, numbers or facts that are not in it.
- summary: a few sentences on what was discussed.
- topics: short names of the main subjects.
- decisions: things the participants agreed, decided or resolved.
- plans: plans, proposals and next steps discussed, including ones not yet agreed.
- action_items: tasks someone will do. owner is the person responsible, written exactly as in
  the cited lines (a name, or a speaker label such as "Speaker 2"); due is the deadline exactly
  as said. Use null when the cited lines do not say it.
- questions: questions asked in the meeting. answer is the answer given in the meeting, with
  answer_lines the lines that give it; use null and [] when nobody answered it.
Every item lists the numbers of the lines it comes from.
Return empty lists when there are none. Write in the main language of the transcript."""

MERGE_SYSTEM = """These are summaries of consecutive parts of one meeting.
Write one summary of the whole meeting and its main topics. Use only what the parts say."""


@dataclass(frozen=True, slots=True)
class Line:
    segment_id: UUID
    speaker: str | None
    text: str


@dataclass(frozen=True, slots=True)
class Cited:
    text: str
    segment_ids: list[UUID]


@dataclass(frozen=True, slots=True)
class Action(Cited):
    owner: str | None
    due: str | None


@dataclass(frozen=True, slots=True)
class Question(Cited):
    answer: str | None
    """None when the meeting did not answer it, or the model cited no line for the answer."""
    answer_ids: list[UUID]


@dataclass(frozen=True, slots=True)
class MeetingNotes:
    summary: str
    topics: list[str]
    decisions: list[Cited]
    plans: list[Cited]
    action_items: list[Action]
    questions: list[Question]
    dropped: int
    """Items (or answers) removed because they cited no line of the transcript."""


class CitedDraft(BaseModel):
    text: str
    lines: list[int]


class ActionDraft(CitedDraft):
    owner: str | None
    due: str | None


class QuestionDraft(CitedDraft):
    answer: str | None
    answer_lines: list[int]


class NotesDraft(BaseModel):
    summary: str
    topics: list[str]
    decisions: list[CitedDraft]
    plans: list[CitedDraft]
    action_items: list[ActionDraft]
    questions: list[QuestionDraft]


class MergedDraft(BaseModel):
    summary: str
    topics: list[str]


def write_notes(
    lines: Sequence[Line], generator: TextGenerator, done: Callable[[int, int], None]
) -> MeetingNotes:
    """`done(requests_finished, requests)` is called after each request to the model."""
    parts = split(lines)
    requests = len(parts) + 1 if len(parts) > 1 else len(parts)
    drafts: list[NotesDraft] = []
    notes = MeetingNotes("", [], [], [], [], [], 0)
    for part in parts:
        transcript = "\n".join(f"[{number}] {format_line(line)}" for number, line in part.items())
        drafts.append(generator.generate(SYSTEM, f"Transcript:\n{transcript}", NotesDraft))
        notes = merge(notes, ground(drafts[-1], part))
        done(len(drafts), requests)
    if not drafts:
        return notes
    text: NotesDraft | MergedDraft = drafts[0]
    if len(drafts) > 1:
        summaries = "\n\n".join(
            f"Part {i}: {d.summary}\nTopics: {', '.join(d.topics)}" for i, d in enumerate(drafts, 1)
        )
        text = generator.generate(MERGE_SYSTEM, summaries, MergedDraft)
        done(requests, requests)
    topics: dict[str, str] = {}
    for topic in map(str.strip, text.topics):
        if topic:
            topics.setdefault(topic.casefold(), topic)
    return replace(notes, summary=text.summary.strip(), topics=list(topics.values()))


def split(lines: Sequence[Line]) -> list[dict[int, Line]]:
    """Consecutive parts of at most PART_CHARS, numbered from 1 across the whole meeting."""
    parts: list[dict[int, Line]] = []
    size = PART_CHARS
    for number, line in enumerate(lines, 1):
        length = len(format_line(line)) + 8
        if size + length > PART_CHARS:
            parts.append({})
            size = 0
        parts[-1][number] = line
        size += length
    return parts


def format_line(line: Line) -> str:
    return f"{line.speaker or 'Unknown speaker'}: {line.text}"


def ground(draft: NotesDraft, part: dict[int, Line]) -> MeetingNotes:
    """Keep items citing lines of this part; keep owner and due only if those lines state them."""
    dropped = 0

    def cited(text: str, numbers: list[int]) -> list[UUID]:
        nonlocal dropped
        found = [part[number].segment_id for number in dict.fromkeys(numbers) if number in part]
        if not found or not text.strip():
            dropped += 1
            return []
        return found

    def stated(value: str | None, source: list[UUID]) -> str | None:
        if value is None or not value.strip():
            return None
        lines = [format_line(line) for line in part.values() if line.segment_id in source]
        return value.strip() if any(mentions(line, value) for line in lines) else None

    def kept(items: list[CitedDraft]) -> list[Cited]:
        return [Cited(i.text.strip(), ids) for i in items if (ids := cited(i.text, i.lines))]

    actions: list[Action] = []
    for action in draft.action_items:
        if ids := cited(action.text, action.lines):
            owner, due = stated(action.owner, ids), stated(action.due, ids)
            actions.append(Action(action.text.strip(), ids, owner, due))
    questions: list[Question] = []
    for question in draft.questions:
        if ids := cited(question.text, question.lines):
            answer = (question.answer or "").strip()
            answer_ids = cited(answer, question.answer_lines) if answer else []
            questions.append(
                Question(question.text.strip(), ids, answer if answer_ids else None, answer_ids)
            )
    return MeetingNotes(
        "", [], kept(draft.decisions), kept(draft.plans), actions, questions, dropped
    )


def mentions(text: str, phrase: str) -> bool:
    """Whole-word, case-insensitive match that ignores spacing differences."""
    haystack, needle = " ".join(text.lower().split()), " ".join(phrase.lower().split())
    start = haystack.find(needle)
    while needle and start >= 0:
        end = start + len(needle)
        before = haystack[start - 1] if start else " "
        after = haystack[end] if end < len(haystack) else " "
        if not is_word_part(before) and not is_word_part(after):
            return True
        start = haystack.find(needle, start + 1)
    return False


def merge(first: MeetingNotes, second: MeetingNotes) -> MeetingNotes:
    return replace(
        first,
        decisions=first.decisions + second.decisions,
        plans=first.plans + second.plans,
        action_items=first.action_items + second.action_items,
        questions=first.questions + second.questions,
        dropped=first.dropped + second.dropped,
    )
