from dataclasses import asdict
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from services.intelligence.notes import Line
from services.meetings.models import (
    IntervalKind,
    JobKind,
    JobStatus,
    Meeting,
    ProcessingJob,
    SegmentStatus,
    SilenceInterval,
    Speaker,
    TranscriptSegment,
    TranscriptWord,
    WordAlignerName,
)
from services.meetings.service import MeetingNotFoundError, bump_revision
from services.transcription.engine import AsrSegment
from services.transcription.glossary import Glossary
from services.transcription.live import LiveSegment
from shared.schemas.transcripts import SegmentOut, SilenceOut, SpeakerOut, TranscriptOut


class TranscriptStore:
    """Each method that changes data is one transaction and safe to repeat."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save_live(self, meeting_id: UUID, segment: LiveSegment) -> bool:
        """Insert or update a live segment. A segment that is already final is never changed."""
        revision = await bump_revision(self._session, meeting_id)
        if not segment.text and not await self._live_exists(meeting_id, segment.seq):
            await self._session.rollback()
            return False
        values = {
            "start_ms": segment.start_ms,
            "end_ms": segment.end_ms,
            "status": SegmentStatus.FINAL if segment.final else SegmentStatus.PROVISIONAL,
            "asr_text": segment.text,
            "language": segment.language,
            "avg_logprob": segment.avg_logprob,
            "no_speech_prob": segment.no_speech_prob,
            "revision": revision,
        }
        saved_id = await self._session.scalar(
            insert(TranscriptSegment)
            .values(id=uuid4(), meeting_id=meeting_id, job_id=None, seq=segment.seq, **values)
            .on_conflict_do_update(
                index_elements=["meeting_id", "job_id", "seq"],
                set_={**values, "updated_at": func.now()},
                where=TranscriptSegment.status == SegmentStatus.PROVISIONAL,
            )
            .returning(TranscriptSegment.id)
        )
        if saved_id is None:
            await self._session.rollback()
            return False
        if segment.final:
            self._session.add_all(
                TranscriptWord(
                    segment_id=saved_id, seq=index, aligner=WordAlignerName.WHISPER, **asdict(word)
                )
                for index, word in enumerate(segment.words)
            )
        await self._session.commit()
        return True

    async def add_final(
        self,
        meeting_id: UUID,
        job_id: UUID,
        revision: int,
        segments: list[AsrSegment],
        glossary: Glossary,
        speakers: list[str | None],
    ) -> None:
        """Add a final pass with one speaker label (or None) per segment.

        Not committed: it belongs to the job's completion transaction.
        """
        speaker_ids = {label: uuid4() for label in dict.fromkeys(speakers) if label is not None}
        rows: list[dict[str, Any]] = []
        words: list[dict[str, Any]] = []
        for segment, speaker in zip(segments, speakers, strict=True):
            text = segment.text.strip()
            if not text:
                continue
            start_ms = seconds_to_ms(segment.start)
            row = {
                "id": uuid4(),
                "meeting_id": meeting_id,
                "job_id": job_id,
                "seq": len(rows),
                "start_ms": start_ms,
                "end_ms": max(start_ms, seconds_to_ms(segment.end)),
                "status": SegmentStatus.FINAL,
                "asr_text": text,
                "first_pass_text": segment.first_text.strip() if segment.first_text else None,
                "normalized_text": glossary.normalize(text),
                "language": segment.language,
                "avg_logprob": segment.avg_logprob,
                "no_speech_prob": segment.no_speech_prob,
                "speaker_id": speaker_ids.get(speaker) if speaker else None,
                "revision": revision,
            }
            rows.append(row)
            for seq, word in enumerate(segment.words):
                word_start = seconds_to_ms(word.start)
                words.append(
                    {
                        "id": uuid4(),
                        "segment_id": row["id"],
                        "seq": seq,
                        "text": word.text,
                        "start_ms": word_start,
                        "end_ms": max(word_start, seconds_to_ms(word.end)),
                        "probability": word.probability,
                        "aligner": WordAlignerName.WHISPER,
                    }
                )
        labels = [
            {"id": speaker_id, "meeting_id": meeting_id, "job_id": job_id, "label": label}
            for label, speaker_id in speaker_ids.items()
        ]
        for model, values in (
            (Speaker, labels),
            (TranscriptSegment, rows),
            (TranscriptWord, words),
        ):
            if values:
                await self._session.execute(insert(model), values)

    async def save_silence(
        self, meeting_id: UUID, start_ms: int, end_ms: int, kind: IntervalKind
    ) -> None:
        await bump_revision(self._session, meeting_id)
        await self._session.execute(
            insert(SilenceInterval)
            .values(id=uuid4(), meeting_id=meeting_id, start_ms=start_ms, end_ms=end_ms, kind=kind)
            .on_conflict_do_update(
                index_elements=["meeting_id", "kind", "start_ms"],
                set_={
                    "end_ms": func.greatest(SilenceInterval.end_ms, end_ms),
                    "updated_at": func.now(),
                },
            )
        )
        await self._session.commit()

    async def live_position(self, meeting_id: UUID) -> tuple[int, int]:
        """Next sequence number, and the end of the last finished live segment in ms."""
        row = (
            await self._session.execute(
                select(TranscriptSegment.seq, TranscriptSegment.end_ms)
                .where(
                    TranscriptSegment.meeting_id == meeting_id,
                    TranscriptSegment.job_id.is_(None),
                    TranscriptSegment.status == SegmentStatus.FINAL,
                )
                .order_by(TranscriptSegment.seq.desc())
                .limit(1)
            )
        ).one_or_none()
        return (row[0] + 1, row[1]) if row else (0, 0)

    async def read(self, meeting_id: UUID, after_revision: int = 0) -> TranscriptOut:
        """The newest finished final transcript, or the live one until there is one."""
        meeting = await self._session.get(Meeting, meeting_id, populate_existing=True)
        if meeting is None:
            raise MeetingNotFoundError
        # Read first: changes committed later are picked up by the next read instead of skipped.
        revision = meeting.revision
        job_id = await self._session.scalar(
            select(ProcessingJob.id)
            .where(
                ProcessingJob.meeting_id == meeting_id,
                ProcessingJob.kind == JobKind.TRANSCRIBE,
                ProcessingJob.status == JobStatus.COMPLETED,
            )
            .order_by(ProcessingJob.completed_at.desc())
            .limit(1)
        )
        segments = await self._session.scalars(
            select(TranscriptSegment)
            .where(
                TranscriptSegment.meeting_id == meeting_id,
                TranscriptSegment.job_id.is_not_distinct_from(job_id),
                TranscriptSegment.revision > after_revision,
                TranscriptSegment.revision <= revision,
            )
            .order_by(TranscriptSegment.seq)
            .execution_options(populate_existing=True)
        )
        speakers = await self._session.scalars(
            select(Speaker)
            .where(Speaker.job_id == job_id)
            .order_by(Speaker.label)
            .execution_options(populate_existing=True)
        )
        silences = await self._session.scalars(
            select(SilenceInterval)
            .where(SilenceInterval.meeting_id == meeting_id)
            .order_by(SilenceInterval.start_ms)
            .execution_options(populate_existing=True)
        )
        return TranscriptOut(
            meeting_id=meeting_id,
            revision=revision,
            source="final" if job_id else "live",
            segments=[SegmentOut.model_validate(row) for row in segments],
            speakers=[SpeakerOut.model_validate(row) for row in speakers],
            silences=[SilenceOut.model_validate(row) for row in silences],
        )

    async def _live_exists(self, meeting_id: UUID, seq: int) -> bool:
        found = await self._session.scalar(
            select(TranscriptSegment.id).where(
                TranscriptSegment.meeting_id == meeting_id,
                TranscriptSegment.job_id.is_(None),
                TranscriptSegment.seq == seq,
            )
        )
        return found is not None


def seconds_to_ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


def transcript_lines(transcript: TranscriptOut) -> list[Line]:
    """What the language model reads: the cleaned-up text with each segment's speaker name."""
    names = {speaker.id: speaker.display_name or speaker.label for speaker in transcript.speakers}
    return [
        Line(
            segment.id,
            names.get(segment.speaker_id) if segment.speaker_id else None,
            segment.normalized_text or segment.asr_text,
        )
        for segment in transcript.segments
    ]
