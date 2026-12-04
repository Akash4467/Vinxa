from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, StringConstraints

from shared.schemas.meetings import FromRow


class CitedOut(BaseModel):
    text: str
    segment_ids: list[UUID]


class QuestionOut(CitedOut):
    answer: str | None
    """None when the meeting did not answer it."""
    answer_segment_ids: list[UUID]


class AskIn(BaseModel):
    question: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=500,
            pattern=r"^[^\x00-\x08\x0b-\x1f\x7f]+$",
        ),
    ]


class AskedOut(FromRow):
    id: UUID
    question: str
    answer: str
    found: bool
    """False when the transcript does not answer the question."""
    segment_ids: list[UUID]
    model: str
    created_at: datetime


class ActionItemOut(FromRow):
    id: UUID
    text: str
    owner: str | None
    due_text: str | None
    segment_id: UUID | None
    """The first transcript segment the item was taken from."""
    done: bool


class SummaryOut(FromRow):
    id: UUID
    meeting_id: UUID
    job_id: UUID
    summary: str
    topics: list[str]
    decisions: list[CitedOut]
    """Agreed or resolved in the meeting."""
    plans: list[CitedOut]
    questions: list[QuestionOut]
    action_items: list[ActionItemOut]
    model: str
    dropped_items: int
    """Items the model gave without a valid transcript citation, which were discarded."""
    created_at: datetime
