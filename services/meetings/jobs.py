"""The processing queue is the `processing_jobs` table; no broker is needed.

Lock order is meeting, then job, everywhere, so deleting a meeting cannot deadlock with a worker.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.meetings.models import JobKind, JobStatus, Meeting, MeetingStatus, ProcessingJob
from services.meetings.service import MeetingNotFoundError, bump_revision, notify

MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(minutes=1)
"""A running job without a heartbeat for this long is assumed dead and given to another attempt."""


class JobLostError(Exception):
    """The job was deleted with its meeting, or handed to another attempt after going stale."""


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    id: UUID
    meeting_id: UUID
    attempt: int


type WriteResults = Callable[[AsyncSession, int], Awaitable[None]]
"""Writes a job's results inside its completion transaction, stamped with the given revision."""


class JobQueue:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def claim(self, kind: JobKind) -> ClaimedJob | None:
        """Take the oldest queued job. Several workers never take the same one."""
        async with self._sessions() as session:
            job = await session.scalar(
                select(ProcessingJob)
                .where(ProcessingJob.status == JobStatus.QUEUED, ProcessingJob.kind == kind)
                .order_by(ProcessingJob.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            claimed = ClaimedJob(job.id, job.meeting_id, job.attempts + 1)
            job.status = JobStatus.RUNNING
            job.attempts = claimed.attempt
            job.step, job.progress = None, 0
            job.started_at = job.heartbeat_at = func.now()
            await notify(session, job.meeting_id)
            await session.commit()
            return claimed

    async def report(self, job: ClaimedJob, step: str, progress: int) -> None:
        """Record progress, which also serves as the heartbeat."""
        async with self._sessions() as session:
            found = await session.scalar(
                update(ProcessingJob)
                .where(*current(job))
                .values(step=step, progress=progress, heartbeat_at=func.now())
                .returning(ProcessingJob.id)
            )
            if found is None:
                raise JobLostError
            await notify(session, job.meeting_id)
            await session.commit()

    async def complete(
        self,
        job: ClaimedJob,
        config: dict[str, Any],
        write: WriteResults,
        warnings: list[str] | None = None,
    ) -> None:
        """`warnings` name optional steps that were skipped; the job still counts as completed."""
        async with self._sessions() as session:
            revision, locked = await self._lock(session, job)
            await write(session, revision)
            locked.status = JobStatus.COMPLETED
            locked.step, locked.progress = None, 100
            locked.error = None  # earlier attempts remain visible in `attempts`
            locked.completed_at = func.now()
            locked.config = config
            locked.warnings = warnings or []
            await settle_meeting(session, job.meeting_id)
            await session.commit()

    async def recover_stale(self) -> int:
        """Give jobs whose worker stopped responding another attempt. Returns how many."""
        async with self._sessions() as session:
            rows = await session.execute(
                select(ProcessingJob.id, ProcessingJob.meeting_id, ProcessingJob.attempts).where(
                    ProcessingJob.status == JobStatus.RUNNING, is_stale()
                )
            )
            stale = [ClaimedJob(*row) for row in rows]
        recovered = 0
        for job in stale:
            try:
                await self.fail(job, "Processing stopped responding.", True, is_stale())
                recovered += 1
            except JobLostError:
                pass  # finished, deleted or recovered by someone else meanwhile
        return recovered

    async def fail(
        self, job: ClaimedJob, message: str, retry: bool, *conditions: ColumnElement[bool]
    ) -> None:
        """Queue the job again if `retry` and attempts remain, otherwise mark it failed.

        `message` is shown to users. `conditions` must also hold, or JobLostError is raised.
        """
        async with self._sessions() as session:
            _, locked = await self._lock(session, job, *conditions)
            locked.error = message
            locked.step = None
            if retry and locked.attempts < MAX_ATTEMPTS:
                locked.status = JobStatus.QUEUED
            else:
                locked.status = JobStatus.FAILED
                locked.completed_at = func.now()
                await settle_meeting(session, job.meeting_id)
            await session.commit()

    async def _lock(
        self, session: AsyncSession, job: ClaimedJob, *conditions: ColumnElement[bool]
    ) -> tuple[int, ProcessingJob]:
        try:
            revision = await bump_revision(session, job.meeting_id)
        except MeetingNotFoundError as error:
            raise JobLostError from error
        locked = await session.scalar(
            select(ProcessingJob).where(*current(job), *conditions).with_for_update()
        )
        if locked is None:
            await session.rollback()
            raise JobLostError
        return revision, locked


def current(job: ClaimedJob) -> tuple[ColumnElement[bool], ...]:
    """Still this attempt of the job, so a stale worker cannot overwrite its successor."""
    return (
        ProcessingJob.id == job.id,
        ProcessingJob.status == JobStatus.RUNNING,
        ProcessingJob.attempts == job.attempt,
    )


def is_stale() -> ColumnElement[bool]:
    return ProcessingJob.heartbeat_at < func.now() - STALE_AFTER


async def settle_meeting(session: AsyncSession, meeting_id: UUID) -> None:
    """A processing meeting is completed once any transcript job succeeded, otherwise failed."""
    await session.flush()
    meeting = await session.get(Meeting, meeting_id)
    if meeting is None or meeting.status != MeetingStatus.PROCESSING:
        return
    transcribed = await session.scalar(
        select(
            exists().where(
                ProcessingJob.meeting_id == meeting_id,
                ProcessingJob.kind == JobKind.TRANSCRIBE,
                ProcessingJob.status == JobStatus.COMPLETED,
            )
        )
    )
    meeting.status = MeetingStatus.COMPLETED if transcribed else MeetingStatus.FAILED
