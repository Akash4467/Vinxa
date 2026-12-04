"""JSON messages on /ws/meetings/{id} (docs/ARCHITECTURE.md section 5)."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class EventType(StrEnum):
    RECORDING_STARTED = "recording.started"
    RECORDING_STOPPED = "recording.stopped"
    AUDIO_ACK = "audio.ack"
    TRANSCRIPT_PARTIAL = "transcript.partial"
    TRANSCRIPT_FINAL = "transcript.final"
    TRANSCRIPT_UPDATED = "transcript.updated"
    SPEAKER_DETECTED = "speaker.detected"
    PROCESSING_STARTED = "processing.started"
    PROCESSING_PROGRESS = "processing.progress"
    PROCESSING_COMPLETED = "processing.completed"
    PROCESSING_FAILED = "processing.failed"
    CONNECTION_STATUS = "connection.status"
    ERROR = "error"


class EventError(BaseModel):
    code: str
    message: str
    retryable: bool


class Event(BaseModel):
    v: Literal[1] = 1
    type: EventType
    session_id: UUID
    seq: int
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    payload: dict[str, Any] = {}
    error: EventError | None = None


class Command(BaseModel):
    """Client message. Unknown fields are refused so typos are not silently ignored."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["recording.start", "recording.stop"]
