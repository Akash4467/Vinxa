from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shared.schemas.vocabulary import VocabularyCategory


class MeetingSource(StrEnum):
    BROWSER = "browser"
    UPLOAD = "upload"


class MeetingStatus(StrEnum):
    CREATED = "created"
    RECORDING = "recording"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class JobKind(StrEnum):
    TRANSCRIBE = "transcribe"
    SUMMARIZE = "summarize"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class AssetKind(StrEnum):
    ORIGINAL = "original"
    NORMALIZED = "normalized"


class SegmentStatus(StrEnum):
    PROVISIONAL = "provisional"
    FINAL = "final"


class WordAlignerName(StrEnum):
    WHISPER = "whisper"
    WHISPERX = "whisperx"


class IntervalKind(StrEnum):
    PAUSE = "pause"
    DEVICE_SKIP = "device_skip"
    USER_PAUSE = "user_pause"
    GAP = "gap"


def one_of(column: str, values: type[StrEnum]) -> CheckConstraint:
    allowed = ", ".join(f"'{value}'" for value in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=column)


def ordered_range() -> CheckConstraint:
    return CheckConstraint("start_ms >= 0 AND end_ms >= start_ms", name="range")


def owned_by(target: str) -> ForeignKey:
    return ForeignKey(f"{target}.id", ondelete="CASCADE")


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
        list[Any]: JSONB,
    }

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class Meeting(Base):
    __tablename__ = "meetings"
    __table_args__ = (
        one_of("source", MeetingSource),
        one_of("status", MeetingStatus),
        Index(None, "created_at"),
        Index(None, "status"),
    )

    title: Mapped[str]
    source: Mapped[str]
    status: Mapped[str] = mapped_column(default=MeetingStatus.CREATED)
    language: Mapped[str | None]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    duration_ms: Mapped[int | None]
    revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class AudioAsset(Base):
    __tablename__ = "audio_assets"
    __table_args__ = (one_of("kind", AssetKind), UniqueConstraint("meeting_id", "kind"))

    meeting_id: Mapped[UUID] = mapped_column(owned_by("meetings"))
    kind: Mapped[str]
    relative_path: Mapped[str] = mapped_column(unique=True)
    media_type: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(BigInteger)


class ProcessingJob(Base):
    __tablename__ = "processing_jobs"
    __table_args__ = (
        one_of("kind", JobKind),
        one_of("status", JobStatus),
        CheckConstraint("progress BETWEEN 0 AND 100", name="progress"),
        Index(None, "status", "created_at"),
        Index(
            "uq_processing_jobs_active",
            "meeting_id",
            "kind",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    meeting_id: Mapped[UUID] = mapped_column(owned_by("meetings"))
    kind: Mapped[str]
    status: Mapped[str] = mapped_column(default=JobStatus.QUEUED)
    step: Mapped[str | None]
    progress: Mapped[int] = mapped_column(default=0)
    attempts: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None]
    warnings: Mapped[list[Any]] = mapped_column(default=list)
    config: Mapped[dict[str, Any]] = mapped_column(default=dict)
    heartbeat_at: Mapped[datetime | None]
    started_at: Mapped[datetime | None]
    completed_at: Mapped[datetime | None]


class Speaker(Base):
    __tablename__ = "speakers"
    __table_args__ = (UniqueConstraint("job_id", "label"), Index(None, "meeting_id"))

    meeting_id: Mapped[UUID] = mapped_column(owned_by("meetings"))
    job_id: Mapped[UUID] = mapped_column(owned_by("processing_jobs"))
    label: Mapped[str]
    display_name: Mapped[str | None]


class TranscriptSegment(Base):
    """`job_id` is NULL for segments produced by the live pass."""

    __tablename__ = "transcript_segments"
    __table_args__ = (
        one_of("status", SegmentStatus),
        ordered_range(),
        UniqueConstraint("meeting_id", "job_id", "seq", postgresql_nulls_not_distinct=True),
        Index(None, "meeting_id", "revision"),
        Index(None, "job_id"),
        Index(None, "speaker_id"),
    )

    meeting_id: Mapped[UUID] = mapped_column(owned_by("meetings"))
    job_id: Mapped[UUID | None] = mapped_column(owned_by("processing_jobs"))
    seq: Mapped[int]
    start_ms: Mapped[int]
    end_ms: Mapped[int]
    status: Mapped[str]
    asr_text: Mapped[str]
    first_pass_text: Mapped[str | None]
    """The first decoding, when a closer listen replaced `asr_text` (both are ASR output)."""
    normalized_text: Mapped[str | None]
    language: Mapped[str | None]
    avg_logprob: Mapped[float | None]
    no_speech_prob: Mapped[float | None]
    speaker_id: Mapped[UUID | None] = mapped_column(ForeignKey("speakers.id", ondelete="SET NULL"))
    revision: Mapped[int] = mapped_column(BigInteger)


class TranscriptWord(Base):
    __tablename__ = "transcript_words"
    __table_args__ = (
        one_of("aligner", WordAlignerName),
        ordered_range(),
        UniqueConstraint("segment_id", "seq"),
    )

    segment_id: Mapped[UUID] = mapped_column(owned_by("transcript_segments"))
    seq: Mapped[int]
    text: Mapped[str]
    start_ms: Mapped[int]
    end_ms: Mapped[int]
    probability: Mapped[float | None]
    aligner: Mapped[str]


class SilenceInterval(Base):
    __tablename__ = "silence_intervals"
    __table_args__ = (
        one_of("kind", IntervalKind),
        ordered_range(),
        UniqueConstraint("meeting_id", "kind", "start_ms"),
    )

    meeting_id: Mapped[UUID] = mapped_column(owned_by("meetings"))
    start_ms: Mapped[int]
    end_ms: Mapped[int]
    kind: Mapped[str]


class MeetingSummary(Base):
    __tablename__ = "meeting_summaries"
    __table_args__ = (Index(None, "meeting_id"),)

    meeting_id: Mapped[UUID] = mapped_column(owned_by("meetings"))
    job_id: Mapped[UUID] = mapped_column(owned_by("processing_jobs"), unique=True)
    summary: Mapped[str]
    topics: Mapped[list[Any]] = mapped_column(default=list)
    decisions: Mapped[list[Any]] = mapped_column(default=list)
    plans: Mapped[list[Any]] = mapped_column(default=list)
    questions: Mapped[list[Any]] = mapped_column(default=list)
    """[{text, segment_ids, answer, answer_segment_ids}]; answer is null when none was given."""
    model: Mapped[str]
    dropped_items: Mapped[int] = mapped_column(default=0)


class ActionItem(Base):
    __tablename__ = "action_items"
    __table_args__ = (
        Index(None, "meeting_id"),
        Index(None, "summary_id"),
        Index(None, "segment_id"),
    )

    meeting_id: Mapped[UUID] = mapped_column(owned_by("meetings"))
    summary_id: Mapped[UUID] = mapped_column(owned_by("meeting_summaries"))
    segment_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("transcript_segments.id", ondelete="SET NULL")
    )
    text: Mapped[str]
    owner: Mapped[str | None]
    due_text: Mapped[str | None]
    done: Mapped[bool] = mapped_column(default=False)


class VocabularyTerm(Base):
    __tablename__ = "vocabulary_terms"
    __table_args__ = (
        one_of("category", VocabularyCategory),
        Index("uq_vocabulary_terms_term", text("lower(term)"), unique=True),
    )

    term: Mapped[str]
    category: Mapped[str]
    variants: Mapped[list[Any]] = mapped_column(default=list)


class MeetingQuestion(Base):
    """A question about a meeting and the model's answer: the meeting's chat history."""

    __tablename__ = "meeting_questions"
    __table_args__ = (Index(None, "meeting_id", "created_at"),)

    meeting_id: Mapped[UUID] = mapped_column(owned_by("meetings"))
    question: Mapped[str]
    answer: Mapped[str]
    found: Mapped[bool]
    segment_ids: Mapped[list[Any]] = mapped_column(default=list)
    """Transcript segments the answer cites. Not foreign keys: a reprocess replaces segments."""
    model: Mapped[str]


class CrmNote(Base):
    """Meeting notes sent to a CRM record: shown on the meeting page, and never sent twice."""

    __tablename__ = "crm_notes"
    __table_args__ = (
        UniqueConstraint("meeting_id", "provider", "object_type", "object_id"),
        CheckConstraint("object_type IN ('contacts', 'companies', 'deals')", name="object_type"),
    )

    meeting_id: Mapped[UUID] = mapped_column(owned_by("meetings"))
    provider: Mapped[str]
    object_type: Mapped[str]
    object_id: Mapped[str]
    label: Mapped[str]
    note_id: Mapped[str]
