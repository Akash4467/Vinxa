from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from shared.schemas.meetings import FromRow
from shared.schemas.vocabulary import Phrase


class SegmentOut(FromRow):
    id: UUID
    seq: int
    start_ms: int
    end_ms: int
    status: str
    asr_text: str
    first_pass_text: str | None = None
    """Set when the final pass listened again and kept a more confident decoding."""
    normalized_text: str | None
    language: str | None
    avg_logprob: float | None
    speaker_id: UUID | None
    revision: int


class SpeakerOut(FromRow):
    id: UUID
    label: str
    display_name: str | None


class SpeakerRename(BaseModel):
    display_name: Phrase | None
    """None goes back to the automatic label, e.g. "Speaker 1"."""


class SilenceOut(FromRow):
    start_ms: int
    end_ms: int
    kind: str


class TranscriptOut(FromRow):
    meeting_id: UUID
    revision: int
    source: Literal["live", "final"]
    segments: list[SegmentOut]
    speakers: list[SpeakerOut]
    silences: list[SilenceOut]
