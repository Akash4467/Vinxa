"""Answers a question about one meeting from its transcript, citing the lines it used."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from pydantic import BaseModel

from services.intelligence.engine import TextGenerator
from services.intelligence.notes import Line, format_line, split

SYSTEM = """You answer questions about one meeting using only its numbered transcript.
Never add names, dates, numbers or facts that are not in the transcript, and do not guess.
- answer: one or two complete sentences in the language of the question that answer every part
  of it (who, what, when) that the transcript states.
- lines: the numbers of the transcript lines the answer comes from.
- found: false when the transcript does not answer the question; then lines is []."""

NOT_FOUND = "The transcript does not answer this."


class AnswerDraft(BaseModel):
    answer: str
    found: bool
    lines: list[int]


@dataclass(frozen=True, slots=True)
class Answer:
    text: str
    found: bool
    segment_ids: list[UUID]


def ask(lines: Sequence[Line], question: str, generator: TextGenerator) -> Answer:
    """An answer counts only if it cites lines the model was shown; otherwise it is "not found"."""
    if not lines:
        return Answer(NOT_FOUND, False, [])
    part = relevant_part(split(lines), question)
    transcript = "\n".join(f"[{number}] {format_line(line)}" for number, line in part.items())
    draft = generator.generate(
        SYSTEM, f"Transcript:\n{transcript}\n\nQuestion: {question}", AnswerDraft
    )
    cited = [part[number].segment_id for number in dict.fromkeys(draft.lines) if number in part]
    if not draft.found or not cited or not draft.answer.strip():
        return Answer(NOT_FOUND, False, [])
    return Answer(draft.answer.strip(), True, cited)


def relevant_part(parts: list[dict[int, Line]], question: str) -> dict[int, Line]:
    """The part sharing the most words with the question.

    shortcut: one part (about 12,000 characters) is searched by shared words, so a question whose
    answer spans parts, or uses other words, can miss it; upgrade to embeddings when that shows up.
    """
    words = set(re.findall(r"\w{3,}", question.casefold()))

    def shared(part: dict[int, Line]) -> int:
        text = " ".join(format_line(line) for line in part.values()).casefold()
        return len(words & set(re.findall(r"\w{3,}", text)))

    return max(parts, key=shared)  # max keeps the earliest part on a tie
