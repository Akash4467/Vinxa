from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

Title = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]
Language = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}$")]
"""ISO 639 code. Absent means automatic detection."""


class MeetingCreate(BaseModel):
    title: Title
    language: Language | None = None


class FromRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class JobOut(FromRow):
    id: UUID
    meeting_id: UUID
    kind: str
    status: str
    step: str | None
    progress: int
    error: str | None
    warnings: list[str]
    created_at: datetime
    updated_at: datetime


class MeetingOut(FromRow):
    id: UUID
    title: str
    source: str
    status: str
    language: str | None
    created_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    duration_ms: int | None
    revision: int


class MeetingListItem(MeetingOut):
    has_transcript: bool
    has_summary: bool


class MeetingPage(BaseModel):
    items: list[MeetingListItem]
    total: int


class MeetingDetail(MeetingListItem):
    has_audio: bool
    has_tracks: bool = False
    """The microphone and the computer's audio can also be played apart (desktop recordings)."""
    jobs: list[JobOut]


class Stats(BaseModel):
    total_meetings: int
    total_duration_ms: int
    by_status: dict[str, int]
    recent_jobs: list[JobOut]
