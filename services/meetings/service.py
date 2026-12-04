import asyncio
import logging
import os
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import BinaryIO, Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from services.audio.recording import ChannelView, RecordingWriter
from services.audio.source import SAMPLE_RATE, WAV, FileAudioSource, detect_format
from services.audio.storage import AudioStorage
from services.meetings.models import (
    AssetKind,
    AudioAsset,
    JobKind,
    JobStatus,
    Meeting,
    MeetingSource,
    MeetingStatus,
    MeetingSummary,
    ProcessingJob,
    Speaker,
    TranscriptSegment,
)
from services.meetings.notifications import CHANNEL
from shared.schemas.meetings import (
    JobOut,
    MeetingCreate,
    MeetingDetail,
    MeetingListItem,
    MeetingOut,
    MeetingPage,
    Stats,
)
from shared.schemas.transcripts import SpeakerOut

logger = logging.getLogger(__name__)


AudioTrack = Literal["mixed", "mic", "computer"]


class MeetingNotFoundError(Exception):
    pass


class MeetingConflictError(Exception):
    """The meeting's state does not allow the action. The message is safe to show to users."""


class UploadTooLargeError(Exception):
    pass


class MeetingSort(StrEnum):
    NEWEST = "newest"
    OLDEST = "oldest"
    TITLE = "title"
    LONGEST = "longest"


SORT_ORDER = {
    MeetingSort.NEWEST: Meeting.created_at.desc(),
    MeetingSort.OLDEST: Meeting.created_at.asc(),
    MeetingSort.TITLE: func.lower(Meeting.title).asc(),
    MeetingSort.LONGEST: Meeting.duration_ms.desc().nulls_last(),
}

HAS_TRANSCRIPT = exists().where(TranscriptSegment.meeting_id == Meeting.id)
HAS_SUMMARY = exists().where(MeetingSummary.meeting_id == Meeting.id)


class MeetingService:
    """Each public method that changes data is one transaction."""

    def __init__(
        self,
        session: AsyncSession,
        storage: AudioStorage,
        max_upload_bytes: int,
        max_duration_seconds: int,
    ) -> None:
        self._session = session
        self._storage = storage
        self._max_upload_bytes = max_upload_bytes
        self._max_samples = max_duration_seconds * SAMPLE_RATE

    async def create(
        self,
        data: MeetingCreate,
        source: MeetingSource = MeetingSource.BROWSER,
    ) -> MeetingOut:
        meeting = Meeting(
            title=data.title,
            language=data.language,
            source=source,
            status=MeetingStatus.CREATED,
        )
        self._session.add(meeting)
        await self._session.flush()
        result = MeetingOut.model_validate(meeting)
        await self._session.commit()
        return result

    async def create_from_upload(
        self, data: MeetingCreate, body: AsyncIterator[bytes]
    ) -> MeetingOut:
        incoming = self._storage.new_incoming()
        try:
            size = await self._receive(body, incoming)
            audio_format = await asyncio.to_thread(detect_format, incoming, self._storage.open)
            samples = await self._decoded_length(incoming)
            meeting = Meeting(
                id=uuid4(),
                title=data.title,
                language=data.language,
                source=MeetingSource.UPLOAD,
                status=MeetingStatus.PROCESSING,
                duration_ms=to_ms(samples),
            )
            stored = self._storage.adopt(incoming, meeting.id, audio_format.extension)
            try:
                self._session.add(meeting)
                await self._session.flush()
                self._add_asset(meeting.id, stored, audio_format.media_type, size)
                self._session.add(ProcessingJob(meeting_id=meeting.id, kind=JobKind.TRANSCRIBE))
                await self._session.flush()
                result = MeetingOut.model_validate(meeting)
                await self._session.commit()
            except BaseException:
                self._discard_audio(meeting.id)
                raise
            return result
        finally:
            incoming.unlink(missing_ok=True)

    async def start_recording(self, meeting_id: UUID) -> MeetingOut:
        meeting = await self._locked(meeting_id)
        if meeting.status != MeetingStatus.CREATED:
            raise MeetingConflictError("Only a new meeting can start recording.")
        meeting.status = MeetingStatus.RECORDING
        meeting.started_at = datetime.now(UTC)
        return await self._commit_change(meeting)

    async def stop(self, meeting_id: UUID) -> MeetingOut:
        """End recording and queue final processing. Repeating it changes nothing."""
        meeting = await self._locked(meeting_id)
        if meeting.status == MeetingStatus.CREATED:
            raise MeetingConflictError("This meeting has not started recording.")
        if meeting.status != MeetingStatus.RECORDING:
            return MeetingOut.model_validate(meeting)

        path = self._storage.original(meeting_id, WAV.extension)
        samples, size = await asyncio.to_thread(self._finalize, path)
        await asyncio.to_thread(self._finalize, self._storage.sources(meeting_id), 2)
        meeting.ended_at = datetime.now(UTC)
        meeting.duration_ms = to_ms(samples)
        job = ProcessingJob(meeting_id=meeting_id, kind=JobKind.TRANSCRIBE)
        if samples:
            meeting.status = MeetingStatus.PROCESSING
            self._add_asset(meeting_id, path, WAV.media_type, size)
        else:
            meeting.status = MeetingStatus.FAILED
            job.status = JobStatus.FAILED
            job.error = "No audio was recorded."
        self._session.add(job)
        return await self._commit_change(meeting)

    async def reprocess(self, meeting_id: UUID) -> MeetingOut:
        meeting = await self._locked(meeting_id)
        if meeting.status not in (MeetingStatus.COMPLETED, MeetingStatus.FAILED):
            raise MeetingConflictError("Only a finished meeting can be processed again.")
        has_audio = await self._session.scalar(
            select(exists().where(AudioAsset.meeting_id == meeting_id))
        )
        if not has_audio:
            raise MeetingConflictError("This meeting has no audio to process.")
        meeting.status = MeetingStatus.PROCESSING
        self._session.add(ProcessingJob(meeting_id=meeting_id, kind=JobKind.TRANSCRIBE))
        return await self._commit_change(meeting)

    async def rename_speaker(
        self, meeting_id: UUID, speaker_id: UUID, display_name: str | None
    ) -> SpeakerOut:
        """Changes how the transcript shows a speaker. Notes already written keep the old name."""
        await self._locked(meeting_id)
        speaker = await self._session.get(Speaker, speaker_id)
        if speaker is None or speaker.meeting_id != meeting_id:
            raise MeetingNotFoundError
        speaker.display_name = display_name
        await self._session.flush()
        await bump_revision(self._session, meeting_id)
        result = SpeakerOut.model_validate(speaker)
        await self._session.commit()
        return result

    async def search(
        self,
        q: str | None,
        status: MeetingStatus | None,
        sort: MeetingSort,
        limit: int,
        offset: int,
    ) -> MeetingPage:
        filters = []
        if q:
            filters.append(Meeting.title.icontains(q, autoescape=True))
        if status:
            filters.append(Meeting.status == status)
        total = await self._session.scalar(select(func.count(Meeting.id)).where(*filters))
        rows = await self._session.execute(
            select(Meeting, HAS_TRANSCRIPT, HAS_SUMMARY)
            .where(*filters)
            .order_by(SORT_ORDER[sort], Meeting.id)
            .limit(limit)
            .offset(offset)
        )
        return MeetingPage(items=[list_item(*row) for row in rows], total=total or 0)

    async def detail(self, meeting_id: UUID) -> MeetingDetail:
        row = (
            await self._session.execute(
                select(Meeting, HAS_TRANSCRIPT, HAS_SUMMARY).where(Meeting.id == meeting_id)
            )
        ).one_or_none()
        if row is None:
            raise MeetingNotFoundError
        has_audio = await self._session.scalar(
            select(exists().where(AudioAsset.meeting_id == meeting_id))
        )
        jobs = await self._session.scalars(
            select(ProcessingJob)
            .where(ProcessingJob.meeting_id == meeting_id)
            .order_by(ProcessingJob.created_at)
        )
        has_tracks = await asyncio.to_thread(self._storage.sources(meeting_id).is_file)
        return MeetingDetail(
            **list_item(*row).model_dump(),
            has_audio=bool(has_audio),
            has_tracks=has_tracks,
            jobs=jobs_out(jobs.all()),
        )

    async def stats(self) -> Stats:
        rows = await self._session.execute(
            select(
                Meeting.status,
                func.count(Meeting.id),
                func.coalesce(func.sum(Meeting.duration_ms), 0),
            ).group_by(Meeting.status)
        )
        groups = [(status, count, int(duration or 0)) for status, count, duration in rows]
        recent = await self._session.scalars(
            select(ProcessingJob).order_by(ProcessingJob.updated_at.desc()).limit(10)
        )
        return Stats(
            total_meetings=sum(count for _, count, _ in groups),
            total_duration_ms=sum(duration for _, _, duration in groups),
            by_status={status: count for status, count, _ in groups},
            recent_jobs=jobs_out(recent.all()),
        )

    async def original_audio(self, meeting_id: UUID) -> tuple[Path, str]:
        asset = await self._session.scalar(
            select(AudioAsset).where(
                AudioAsset.meeting_id == meeting_id, AudioAsset.kind == AssetKind.ORIGINAL
            )
        )
        if asset is None:
            raise MeetingNotFoundError
        path = self._storage.resolve(asset.relative_path)
        if not path.is_file():
            logger.error("audio file missing", extra={"meeting_id": str(meeting_id)})
            raise MeetingNotFoundError
        return path, asset.media_type

    async def original_source(self, meeting_id: UUID) -> FileAudioSource:
        """The stored recording as a decoder, decrypting it when needed."""
        path, _ = await self.original_audio(meeting_id)
        return FileAudioSource(path, self._max_samples, self._storage.open)

    async def original_file(
        self, meeting_id: UUID, track: AudioTrack = "mixed"
    ) -> tuple[Callable[[], BinaryIO], int, str]:
        """How to open the recording's bytes (decrypted), their size and their media type.

        `track` "mic" or "computer" plays one source of a desktop recording, as a mono WAV.
        """
        path, media_type = await self.original_audio(meeting_id)
        if track == "mixed":
            size = await asyncio.to_thread(self._storage.size, path)
            return partial(self._storage.open, path, "rb"), size, media_type
        sources = self._storage.sources(meeting_id)
        if not await asyncio.to_thread(sources.is_file):
            raise MeetingNotFoundError
        channel = 0 if track == "mic" else 1

        def open_track() -> BinaryIO:
            return cast(BinaryIO, ChannelView(self._storage.open(sources, "rb"), channel))

        with open_track() as probe:
            size = probe.seek(0, os.SEEK_END)
        return open_track, size, WAV.media_type

    async def delete(self, meeting_id: UUID) -> None:
        meeting = await self._locked(meeting_id)
        if meeting.status == MeetingStatus.RECORDING:
            raise MeetingConflictError("Stop the recording before deleting it.")
        try:
            staged = self._storage.stage_deletion(meeting_id)
        except PermissionError as error:
            raise MeetingConflictError("The audio is in use. Try again in a moment.") from error
        try:
            await self._session.delete(meeting)
            await self._session.commit()
        except BaseException:
            if staged:
                self._storage.undo_deletion(staged)
            raise
        if staged:
            try:
                await asyncio.to_thread(self._storage.purge, staged)
            except OSError:  # removed by purge_leftovers at the next start
                logger.exception("audio purge delayed", extra={"meeting_id": meeting_id})

    async def _receive(self, body: AsyncIterator[bytes], target: Path) -> int:
        size = 0
        with await asyncio.to_thread(self._storage.open, target, "wb") as file:
            async for part in body:
                size += len(part)
                if size > self._max_upload_bytes:
                    raise UploadTooLargeError
                await asyncio.to_thread(file.write, part)
        return size

    async def _decoded_length(self, path: Path) -> int:
        samples = 0
        async for chunk in FileAudioSource(path, self._max_samples, self._storage.open).chunks():
            samples = chunk.sample_offset + chunk.samples
        return samples

    def _finalize(self, path: Path, channels: int = 1) -> tuple[int, int]:
        if not path.exists():
            return 0, 0
        with RecordingWriter(path, self._max_samples, self._storage.open, channels) as writer:
            return writer.samples, writer.finalize()

    def _discard_audio(self, meeting_id: UUID) -> None:
        if staged := self._storage.stage_deletion(meeting_id):
            self._storage.purge(staged)

    def _add_asset(self, meeting_id: UUID, path: Path, media_type: str, size: int) -> None:
        self._session.add(
            AudioAsset(
                meeting_id=meeting_id,
                kind=AssetKind.ORIGINAL,
                relative_path=self._storage.relative(path),
                media_type=media_type,
                size_bytes=size,
            )
        )

    async def _locked(self, meeting_id: UUID) -> Meeting:
        meeting = await self._session.get(Meeting, meeting_id, with_for_update=True)
        if meeting is None:
            raise MeetingNotFoundError
        return meeting

    async def _commit_change(self, meeting: Meeting) -> MeetingOut:
        await self._session.flush()
        await bump_revision(self._session, meeting.id)
        await self._session.refresh(meeting)
        result = MeetingOut.model_validate(meeting)
        await self._session.commit()
        return result


async def bump_revision(session: AsyncSession, meeting_id: UUID) -> int:
    """Take the meeting's next revision.

    The row lock is held until commit, so revisions become visible in order and a reader asking
    for changes after N cannot miss one.
    """
    await notify(session, meeting_id)
    revision = await session.scalar(
        update(Meeting)
        .where(Meeting.id == meeting_id)
        .values(revision=Meeting.revision + 1)
        .returning(Meeting.revision)
        .execution_options(synchronize_session=False)
    )
    if revision is None:
        raise MeetingNotFoundError
    return revision


async def notify(session: AsyncSession, meeting_id: UUID) -> None:
    """Wake the meeting's viewers in every process. Delivered only if the transaction commits."""
    await session.execute(select(func.pg_notify(CHANNEL, str(meeting_id))))


def to_ms(samples: int) -> int:
    return samples * 1000 // SAMPLE_RATE


def list_item(meeting: Meeting, has_transcript: bool, has_summary: bool) -> MeetingListItem:
    return MeetingListItem(
        **MeetingOut.model_validate(meeting).model_dump(),
        has_transcript=has_transcript,
        has_summary=has_summary,
    )


def jobs_out(jobs: Sequence[ProcessingJob]) -> list[JobOut]:
    return [JobOut.model_validate(job) for job in jobs]
