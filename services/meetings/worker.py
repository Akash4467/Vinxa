"""Final processing after a recording ends. Runs in its own process: `python -m apps.worker`."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.audio.source import SAMPLE_RATE, FileAudioSource, InvalidAudioError
from services.diarization.engine import Diarizer, assign_speakers
from services.intelligence.engine import TextGenerator
from services.intelligence.notes import write_notes
from services.meetings.jobs import ClaimedJob, JobLostError, JobQueue
from services.meetings.live import is_connection_error
from services.meetings.models import JobKind, Meeting, ProcessingJob
from services.meetings.service import MeetingNotFoundError, MeetingService
from services.meetings.summaries import SummaryStore
from services.meetings.transcripts import TranscriptStore, transcript_lines
from services.meetings.vocabulary import VocabularyService
from services.transcription.engine import AsrOptions, AsrSegment, ModelUnavailableError, Transcriber
from services.transcription.final import transcribe_recording
from services.vad.silero import VoiceActivityDetector

logger = logging.getLogger(__name__)

POLL_SECONDS = 2.0
HEARTBEAT_SECONDS = 10.0


FAILURES = {JobKind.TRANSCRIBE: "Transcription failed.", JobKind.SUMMARIZE: "Summary failed."}


class Worker:
    """Takes one job at a time, transcripts first.

    `transcribe` replaces the live transcript with a final one and, when a text generator is
    configured, queues `summarize`, which writes meeting notes.
    """

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        make_service: Callable[[AsyncSession], MeetingService],
        load_transcriber: Callable[[], Transcriber],
        vad: VoiceActivityDetector,
        options: AsrOptions,
        config: dict[str, Any],
        max_samples: int,
        load_diarizer: Callable[[], Diarizer] | None = None,
        generator: TextGenerator | None = None,
    ) -> None:
        """`config` describes the models in use and is stored with each finished job.

        Without `load_diarizer` segments get no speaker; without `generator` there are no notes.
        """
        self._sessions = sessions
        self._make_service = make_service
        self._load = load_transcriber
        self._transcriber: Transcriber | None = None
        self._vad = vad
        self._options = options
        self._config = config
        self._max_samples = max_samples
        self._load_diarizer = load_diarizer
        self._diarizer: Diarizer | None = None
        self._generator = generator
        self._queue = JobQueue(sessions)
        self._step, self._progress = "starting", 0

    async def run(self) -> None:
        """Run until cancelled."""
        while True:
            try:
                await self._queue.recover_stale()
                kind, job = JobKind.TRANSCRIBE, await self._queue.claim(JobKind.TRANSCRIBE)
                if job is None and self._generator:
                    kind, job = JobKind.SUMMARIZE, await self._queue.claim(JobKind.SUMMARIZE)
                if job:
                    await self.process(job, kind)
            except Exception as error:
                if not is_connection_error(error):
                    raise
                logger.warning("database unavailable", extra={"error": str(error)})
                job = None
            if job is None:
                await asyncio.sleep(POLL_SECONDS)

    async def process(self, job: ClaimedJob, kind: JobKind = JobKind.TRANSCRIBE) -> None:
        self._step, self._progress = "starting", 0
        heartbeat = asyncio.create_task(self._beat(job))
        try:
            await (self._transcribe(job) if kind == JobKind.TRANSCRIBE else self._summarize(job))
            logger.info("job finished", extra={"job_id": str(job.id), "kind": kind})
        except JobLostError:
            logger.info("job cancelled or taken over", extra={"job_id": str(job.id)})
        except (ModelUnavailableError, InvalidAudioError) as error:
            await self._fail(job, str(error), retry=False)
        except MeetingNotFoundError:
            await self._fail(job, "The recording's audio file is missing.", retry=False)
        except Exception:  # a retry may succeed, e.g. after GPU memory runs out
            logger.exception("job failed", extra={"job_id": str(job.id), "kind": kind})
            await self._fail(job, FAILURES[kind], retry=True)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _transcribe(self, job: ClaimedJob) -> None:
        async with self._sessions() as session:
            meeting = await session.get(Meeting, job.meeting_id)
            if meeting is None:
                raise JobLostError
            source = await self._make_service(session).original_source(job.meeting_id)
            glossary = await VocabularyService(session).glossary()
        if self._transcriber is None:
            self._transcriber = await asyncio.to_thread(self._load)
        total = max(1, (meeting.duration_ms or 0) * SAMPLE_RATE // 1000)

        async def progress(samples: int) -> None:
            await self._report(job, "transcribing", min(99, samples * 100 // total))

        await self._report(job, "transcribing", 0)
        options = replace(self._options, language=meeting.language, hotwords=glossary.hotwords)
        segments = await transcribe_recording(
            source, self._transcriber, self._vad, options, progress
        )
        speakers, warnings = await self._speakers(job, source, segments)
        await self._report(job, "saving", 99)

        async def write(session: AsyncSession, revision: int) -> None:
            store = TranscriptStore(session)
            await store.add_final(job.meeting_id, job.id, revision, segments, glossary, speakers)
            if self._generator:
                session.add(ProcessingJob(meeting_id=job.meeting_id, kind=JobKind.SUMMARIZE))

        config = self._config | {"language": meeting.language, "hotwords": glossary.hotwords}
        await self._queue.complete(job, config, write, warnings)

    async def _speakers(
        self, job: ClaimedJob, source: FileAudioSource, segments: list[AsrSegment]
    ) -> tuple[list[str | None], list[str]]:
        """Speaker per segment, and a warning instead of failing the job when labelling fails."""
        unlabelled: list[str | None] = [None] * len(segments)
        if self._load_diarizer is None or not segments:
            return unlabelled, []
        await self._report(job, "identifying speakers", 99)
        try:
            if self._diarizer is None:
                self._diarizer = await asyncio.to_thread(self._load_diarizer)
            pcm = np.frombuffer(b"".join([chunk.pcm async for chunk in source.chunks()]), np.int16)
            turns = await asyncio.to_thread(self._diarizer.diarize, pcm)
        except ModelUnavailableError as error:
            return unlabelled, [str(error)]
        except Exception:  # the transcript is still worth saving without speakers
            logger.exception("speaker labelling failed", extra={"job_id": str(job.id)})
            return unlabelled, ["Speaker labels failed."]
        return assign_speakers(segments, turns), []

    async def _summarize(self, job: ClaimedJob) -> None:
        generator = self._generator
        if generator is None:
            raise ModelUnavailableError("Meeting notes are turned off.")
        async with self._sessions() as session:
            transcript = await TranscriptStore(session).read(job.meeting_id)
        lines = transcript_lines(transcript)
        config = {"model": generator.name, "transcript": transcript.source}
        if not lines:
            await self._queue.complete(job, config, _nothing, ["There is no speech to summarize."])
            return

        def done(finished: int, requests: int) -> None:  # runs in the model's thread
            self._progress = finished * 100 // requests

        await self._report(job, "summarizing", 0)
        notes = await asyncio.to_thread(write_notes, lines, generator, done)

        async def write(session: AsyncSession, revision: int) -> None:
            await SummaryStore(session).add(job.meeting_id, job.id, notes, generator.name)

        await self._queue.complete(job, config, write)

    async def _report(self, job: ClaimedJob, step: str, progress: int) -> None:
        self._step, self._progress = step, progress
        await self._queue.report(job, step, progress)

    async def _beat(self, job: ClaimedJob) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            try:
                await self._queue.report(job, self._step, self._progress)
            except JobLostError:
                return
            except Exception as error:
                if not is_connection_error(error):
                    raise
                logger.warning("heartbeat failed", extra={"job_id": str(job.id)})

    async def _fail(self, job: ClaimedJob, message: str, retry: bool) -> None:
        try:
            await self._queue.fail(job, message, retry)
        except JobLostError:
            logger.info("job gone before its failure was saved", extra={"job_id": str(job.id)})


async def _nothing(session: AsyncSession, revision: int) -> None:
    pass
