import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg.exceptions as pg
import numpy as np
import pytest
from numpy.typing import NDArray
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql.asyncpg import AsyncAdapt_asyncpg_dbapi
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from services.audio.source import SAMPLE_RATE
from services.audio.storage import AudioStorage
from services.audio.vault import AudioCipher
from services.diarization.engine import SpeakerTurn
from services.meetings import worker as worker_module
from services.meetings.jobs import MAX_ATTEMPTS, STALE_AFTER, JobLostError, JobQueue
from services.meetings.live import is_connection_error
from services.meetings.models import (
    JobKind,
    JobStatus,
    Meeting,
    ProcessingJob,
    TranscriptSegment,
    TranscriptWord,
)
from services.meetings.service import MeetingService
from services.meetings.summaries import SummaryNotFoundError, SummaryStore
from services.meetings.transcripts import TranscriptStore
from services.meetings.vocabulary import VocabularyService
from services.meetings.worker import Worker
from services.transcription.engine import (
    AsrOptions,
    AsrSegment,
    ModelUnavailableError,
    Transcriber,
)
from services.transcription.live import LiveSegment
from shared.schemas.meetings import MeetingCreate
from shared.schemas.vocabulary import VocabularyCategory, VocabularyTermIn
from tests.audio_samples import make_wav
from tests.fakes import LengthTranscriber, LoudnessVad

MAX_SECONDS = 60


def speech(seconds: float) -> bytes:
    return np.full(int(seconds * SAMPLE_RATE), 10_000, np.int16).tobytes()


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def storage(tmp_path: Path) -> AudioStorage:
    return AudioStorage(tmp_path / "storage", AudioCipher(os.urandom(32)))  # recordings encrypted


@pytest.fixture
def queue(sessions: async_sessionmaker[AsyncSession]) -> JobQueue:
    return JobQueue(sessions)


@pytest.fixture
def transcriber() -> LengthTranscriber:
    return LengthTranscriber()


class Setup:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], storage: AudioStorage, tmp_path: Path
    ) -> None:
        self.sessions = sessions
        self.storage = storage
        self.tmp_path = tmp_path

    def service(self, session: AsyncSession) -> MeetingService:
        return MeetingService(session, self.storage, 10_000_000, MAX_SECONDS)

    async def upload(self, seconds: float = 3, language: str | None = None) -> UUID:
        wav = make_wav(self.tmp_path / "upload.wav", speech(seconds)).read_bytes()

        async def body() -> AsyncIterator[bytes]:
            yield wav

        async with self.sessions() as session:
            data = MeetingCreate(title="Call", language=language)
            return (await self.service(session).create_from_upload(data, body())).id

    def worker(
        self,
        transcriber: Transcriber | None = None,
        load: Any = None,
        diarizer: Any = None,
        generator: Any = None,
    ) -> Worker:
        return Worker(
            self.sessions,
            self.service,
            load or (lambda: transcriber or LengthTranscriber()),
            LoudnessVad(),
            AsrOptions(beam_size=5, skip_silence=True),
            {"model": "fake"},
            MAX_SECONDS * SAMPLE_RATE,
            diarizer,
            generator,
        )

    async def jobs(self, meeting_id: UUID) -> list[ProcessingJob]:
        async with self.sessions() as session:
            rows = await session.scalars(
                select(ProcessingJob)
                .where(ProcessingJob.meeting_id == meeting_id)
                .order_by(ProcessingJob.created_at)
            )
            return list(rows)

    async def meeting(self, meeting_id: UUID) -> Meeting:
        async with self.sessions() as session:
            meeting = await session.get(Meeting, meeting_id)
            assert meeting is not None
            return meeting

    async def make_stale(self) -> None:
        async with self.sessions() as session:
            await session.execute(
                update(ProcessingJob).values(heartbeat_at=func.now() - STALE_AFTER * 2)
            )
            await session.commit()


@pytest.fixture
def setup(
    sessions: async_sessionmaker[AsyncSession], storage: AudioStorage, tmp_path: Path
) -> Setup:
    return Setup(sessions, storage, tmp_path)


def wrapped(error: Exception) -> DBAPIError:
    """As SQLAlchemy raises an asyncpg error: translated, then wrapped (no OperationalError)."""
    translated = AsyncAdapt_asyncpg_dbapi.Error(str(error), error)  # type: ignore[no-untyped-call]
    return DBAPIError("connect", None, translated)


class TestConnectionErrors:
    @pytest.mark.parametrize(
        "error",
        [
            pg.CannotConnectNowError("the database system is starting up"),  # 57P03
            pg.AdminShutdownError("terminating connection due to administrator command"),  # 57P01
            pg.ConnectionFailureError("connection failure"),  # 08006
        ],
    )
    def test_server_starting_or_stopping_is_retried(self, error: Exception) -> None:
        assert is_connection_error(wrapped(error))

    def test_errors_in_the_query_are_not(self) -> None:
        assert not is_connection_error(wrapped(pg.UndefinedTableError("no such table")))
        assert not is_connection_error(ValueError("bug"))


class TestQueue:
    async def test_claims_oldest_first_and_never_twice(self, setup: Setup, queue: JobQueue) -> None:
        first, second = await setup.upload(), await setup.upload()
        claims = await asyncio.gather(*(queue.claim(JobKind.TRANSCRIBE) for _ in range(3)))
        claimed = [claim.meeting_id for claim in claims if claim]
        assert sorted(claimed) == sorted([first, second])
        assert claims.count(None) == 1
        assert await queue.claim(JobKind.TRANSCRIBE) is None
        job = (await setup.jobs(first))[0]
        assert (job.status, job.attempts) == (JobStatus.RUNNING, 1)
        assert job.heartbeat_at is not None

    async def test_a_job_being_claimed_does_not_block_the_next(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        first, second = await setup.upload(), await setup.upload()
        async with setup.sessions() as other_worker:
            await other_worker.execute(
                select(ProcessingJob).where(ProcessingJob.meeting_id == first).with_for_update()
            )
            job = await asyncio.wait_for(queue.claim(JobKind.TRANSCRIBE), 5)
        assert job and job.meeting_id == second

    async def test_other_kinds_are_not_claimed(self, setup: Setup, queue: JobQueue) -> None:
        await setup.upload()
        assert await queue.claim(JobKind.SUMMARIZE) is None

    async def test_failures_are_retried_until_the_limit(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        meeting_id = await setup.upload()
        for attempt in range(1, MAX_ATTEMPTS + 1):
            job = await queue.claim(JobKind.TRANSCRIBE)
            assert job and job.attempt == attempt
            await queue.fail(job, "Out of memory.", retry=True)
            expected = JobStatus.QUEUED if attempt < MAX_ATTEMPTS else JobStatus.FAILED
            assert (await setup.jobs(meeting_id))[0].status == expected
        assert await queue.claim(JobKind.TRANSCRIBE) is None
        assert (await setup.jobs(meeting_id))[0].error == "Out of memory."
        assert (await setup.meeting(meeting_id)).status == "failed"

    async def test_failed_reprocessing_keeps_the_meeting_completed(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        meeting_id = await setup.upload()
        await setup.worker().process(await self.claim(queue))
        async with setup.sessions() as session:
            await setup.service(session).reprocess(meeting_id)
        await queue.fail(await self.claim(queue), "Broken.", retry=False)
        assert (await setup.meeting(meeting_id)).status == "completed"

    async def test_stale_jobs_are_recovered(self, setup: Setup, queue: JobQueue) -> None:
        meeting_id = await setup.upload()
        stale = await self.claim(queue)
        assert await queue.recover_stale() == 0
        await setup.make_stale()
        assert await queue.recover_stale() == 1
        job = (await setup.jobs(meeting_id))[0]
        assert (job.status, job.error) == (JobStatus.QUEUED, "Processing stopped responding.")
        successor = await self.claim(queue)
        assert successor.attempt == 2
        with pytest.raises(JobLostError):  # the old attempt cannot report or finish
            await queue.report(stale, "transcribing", 50)
        with pytest.raises(JobLostError):
            await queue.complete(stale, {}, self.never_called)
        await queue.report(successor, "transcribing", 50)

    async def test_stale_jobs_fail_after_the_limit(self, setup: Setup, queue: JobQueue) -> None:
        meeting_id = await setup.upload()
        for _ in range(MAX_ATTEMPTS):
            await self.claim(queue)
            await setup.make_stale()
            await queue.recover_stale()
        assert (await setup.jobs(meeting_id))[0].status == JobStatus.FAILED
        assert (await setup.meeting(meeting_id)).status == "failed"

    async def test_deleted_meeting_loses_its_job(self, setup: Setup, queue: JobQueue) -> None:
        meeting_id = await setup.upload()
        job = await self.claim(queue)
        async with setup.sessions() as session:
            await session.execute(delete(Meeting).where(Meeting.id == meeting_id))
            await session.commit()
        for action in (
            queue.report(job, "transcribing", 1),
            queue.fail(job, "x", retry=True),
            queue.complete(job, {}, self.never_called),
        ):
            with pytest.raises(JobLostError):
                await action

    @staticmethod
    async def claim(queue: JobQueue) -> Any:
        job = await queue.claim(JobKind.TRANSCRIBE)
        assert job is not None
        return job

    @staticmethod
    async def never_called(session: AsyncSession, revision: int) -> None:
        raise AssertionError("results written for a lost job")


class TestWorker:
    async def test_final_transcript_replaces_the_live_one(
        self, setup: Setup, queue: JobQueue, transcriber: LengthTranscriber
    ) -> None:
        meeting_id = await setup.upload(seconds=3, language="hi")
        async with setup.sessions() as session:
            live = LiveSegment(0, 0, 3000, True, "live words", "hi", None, None, [])
            await TranscriptStore(session).save_live(meeting_id, live)
            await VocabularyService(session).create(
                VocabularyTermIn(
                    term="Word-One", category=VocabularyCategory.TECHNICAL, variants=["w1"]
                )
            )
        await setup.worker(transcriber).process(await TestQueue.claim(queue))

        assert transcriber.languages == {"hi"}
        job = (await setup.jobs(meeting_id))[0]
        assert (job.status, job.progress, job.step, job.error) == ("completed", 100, None, None)
        assert job.config == {"model": "fake", "language": "hi", "hotwords": "Word-One"}
        assert (await setup.meeting(meeting_id)).status == "completed"
        async with setup.sessions() as session:
            transcript = await TranscriptStore(session).read(meeting_id)
            words = (
                await session.scalars(select(TranscriptWord).order_by(TranscriptWord.seq))
            ).all()
            all_segments = (await session.scalars(select(TranscriptSegment))).all()
        assert transcript.source == "final"
        [segment] = transcript.segments
        assert (segment.asr_text, segment.normalized_text) == (
            "w0 w1 w2 w3 w4 w5",
            "w0 Word-One w2 w3 w4 w5",
        )
        assert (segment.start_ms, segment.end_ms, segment.status) == (0, 3000, "final")
        assert [(w.text, w.start_ms, w.end_ms, w.aligner) for w in words][:2] == [
            (" w0", 0, 400, "whisper"),
            (" w1", 500, 900, "whisper"),
        ]
        assert len(all_segments) == 2  # the live segment is kept
        assert transcript.revision == (await setup.meeting(meeting_id)).revision

    async def test_reprocessing_keeps_earlier_transcripts(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        meeting_id = await setup.upload()
        await setup.worker().process(await TestQueue.claim(queue))
        async with setup.sessions() as session:
            await setup.service(session).reprocess(meeting_id)
        assert (await setup.meeting(meeting_id)).status == "processing"
        await setup.worker().process(await TestQueue.claim(queue))
        jobs = await setup.jobs(meeting_id)
        async with setup.sessions() as session:
            transcript = await TranscriptStore(session).read(meeting_id)
            rows = (await session.scalars(select(TranscriptSegment.job_id))).all()
        assert [job.status for job in jobs] == ["completed", "completed"]
        assert sorted(map(str, rows)) == sorted(str(job.id) for job in jobs)
        assert all(segment.revision > 0 for segment in transcript.segments)

    async def test_missing_model_fails_without_retrying(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        def missing() -> Transcriber:
            raise ModelUnavailableError("Speech model 'small' is not installed.")

        meeting_id = await setup.upload()
        await setup.worker(load=missing).process(await TestQueue.claim(queue))
        job = (await setup.jobs(meeting_id))[0]
        assert (job.status, job.error) == ("failed", "Speech model 'small' is not installed.")
        assert (await setup.meeting(meeting_id)).status == "failed"

    async def test_unexpected_errors_are_retried(
        self, setup: Setup, queue: JobQueue, transcriber: LengthTranscriber
    ) -> None:
        transcriber.error = RuntimeError("CUDA out of memory")
        meeting_id = await setup.upload()
        await setup.worker(transcriber).process(await TestQueue.claim(queue))
        job = (await setup.jobs(meeting_id))[0]
        assert (job.status, job.error) == ("queued", "Transcription failed.")
        assert (await setup.meeting(meeting_id)).status == "processing"
        transcriber.error = None
        await setup.worker(transcriber).process(await TestQueue.claim(queue))
        assert (await setup.meeting(meeting_id)).status == "completed"
        job = (await setup.jobs(meeting_id))[0]
        assert (job.status, job.error, job.attempts) == ("completed", None, 2)

    @pytest.mark.parametrize(
        ("damage", "message"),
        [
            ("corrupt", "Unsupported file type. Use WAV, MP3, M4A, FLAC, OGG or WebM."),
            ("remove", "The recording's audio file is missing."),
        ],
    )
    async def test_bad_audio_fails_without_retrying(
        self, setup: Setup, queue: JobQueue, damage: str, message: str
    ) -> None:
        meeting_id = await setup.upload()
        path = setup.storage.original(meeting_id, "wav")
        if damage == "corrupt":
            path.write_bytes(b"not audio at all")
        else:
            path.unlink()
        await setup.worker().process(await TestQueue.claim(queue))
        job = (await setup.jobs(meeting_id))[0]
        assert (job.status, job.error) == ("failed", message)

    async def test_meeting_deleted_while_transcribing(
        self, setup: Setup, queue: JobQueue, transcriber: LengthTranscriber
    ) -> None:
        meeting_id = await setup.upload()
        transcriber.allowed.clear()
        work = asyncio.create_task(setup.worker(transcriber).process(await TestQueue.claim(queue)))
        await asyncio.sleep(0.2)
        async with setup.sessions() as session:
            await session.execute(delete(Meeting).where(Meeting.id == meeting_id))
            await session.commit()
        transcriber.allowed.set()
        await work
        async with setup.sessions() as session:
            assert (await session.scalars(select(TranscriptSegment))).all() == []

    async def test_heartbeat_while_the_model_is_busy(
        self,
        setup: Setup,
        queue: JobQueue,
        transcriber: LengthTranscriber,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(worker_module, "HEARTBEAT_SECONDS", 0.05)
        meeting_id = await setup.upload()
        transcriber.allowed.clear()
        work = asyncio.create_task(setup.worker(transcriber).process(await TestQueue.claim(queue)))
        await asyncio.sleep(0.2)
        first = (await setup.jobs(meeting_id))[0].heartbeat_at
        await asyncio.sleep(0.3)
        later = (await setup.jobs(meeting_id))[0].heartbeat_at
        transcriber.allowed.set()
        await work
        assert first and later and later > first

    async def test_run_processes_queued_jobs(
        self, setup: Setup, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(worker_module, "POLL_SECONDS", 0.05)
        running = asyncio.create_task(setup.worker().run())
        try:
            meeting_id = await setup.upload()
            for _ in range(100):
                if (await setup.meeting(meeting_id)).status == "completed":
                    break
                await asyncio.sleep(0.05)
            assert (await setup.meeting(meeting_id)).status == "completed"
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)


class SegmentPerWord(LengthTranscriber):
    def transcribe(self, pcm: NDArray[np.int16], options: AsrOptions) -> list[AsrSegment]:
        return [
            AsrSegment(word.text, word.start, word.end, -0.1, 0.0, "en", [word])
            for segment in super().transcribe(pcm, options)
            for word in segment.words
        ]


class TwoSpeakers:
    """Raw names in reverse order, so renaming by first appearance is visible."""

    def __init__(self, change_at: float) -> None:
        self.change_at = change_at
        self.samples: list[int] = []
        self.error: Exception | None = None

    def diarize(self, pcm: NDArray[np.int16]) -> list[SpeakerTurn]:
        self.samples.append(len(pcm))
        if self.error:
            raise self.error
        end = len(pcm) / SAMPLE_RATE
        return [SpeakerTurn("SPK_9", 0, self.change_at), SpeakerTurn("SPK_1", self.change_at, end)]


class TestSpeakers:
    async def read(self, setup: Setup, meeting_id: UUID) -> tuple[list[str | None], Any]:
        async with setup.sessions() as session:
            transcript = await TranscriptStore(session).read(meeting_id)
        names = {speaker.id: speaker.label for speaker in transcript.speakers}
        labels = [names.get(s.speaker_id) if s.speaker_id else None for s in transcript.segments]
        return labels, transcript

    async def test_segments_get_speakers_in_order_of_appearance(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        diarizer = TwoSpeakers(change_at=1.45)
        meeting_id = await setup.upload(seconds=3)
        worker = setup.worker(SegmentPerWord(), diarizer=lambda: diarizer)
        await worker.process(await TestQueue.claim(queue))

        labels, transcript = await self.read(setup, meeting_id)
        assert labels == ["Speaker 1"] * 3 + ["Speaker 2"] * 3
        assert sorted(speaker.label for speaker in transcript.speakers) == [
            "Speaker 1",
            "Speaker 2",
        ]
        assert diarizer.samples == [3 * SAMPLE_RATE]  # the whole recording
        job = (await setup.jobs(meeting_id))[0]
        assert (job.status, job.warnings) == ("completed", [])

    async def test_the_model_is_loaded_once(self, setup: Setup, queue: JobQueue) -> None:
        loads: list[TwoSpeakers] = []

        def load() -> TwoSpeakers:
            loads.append(TwoSpeakers(change_at=1))
            return loads[-1]

        worker = setup.worker(diarizer=load)
        for _ in range(2):
            await setup.upload()
            await worker.process(await TestQueue.claim(queue))
        assert len(loads) == 1 and len(loads[0].samples) == 2

    async def test_missing_model_keeps_the_transcript_and_warns(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        def missing() -> TwoSpeakers:
            raise ModelUnavailableError("Speaker model is not installed.")

        meeting_id = await setup.upload()
        worker = setup.worker(SegmentPerWord(), diarizer=missing)
        await worker.process(await TestQueue.claim(queue))
        labels, transcript = await self.read(setup, meeting_id)
        assert transcript.source == "final" and len(labels) == 6
        assert set(labels) == {None} and transcript.speakers == []
        job = (await setup.jobs(meeting_id))[0]
        assert (job.status, job.warnings) == ("completed", ["Speaker model is not installed."])
        assert (await setup.meeting(meeting_id)).status == "completed"

    async def test_failure_keeps_the_transcript_and_warns(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        diarizer = TwoSpeakers(change_at=1)
        diarizer.error = RuntimeError("CUDA out of memory")
        meeting_id = await setup.upload()
        await setup.worker(diarizer=lambda: diarizer).process(await TestQueue.claim(queue))
        labels, _ = await self.read(setup, meeting_id)
        assert labels == [None]
        job = (await setup.jobs(meeting_id))[0]
        assert (job.status, job.warnings) == ("completed", ["Speaker labels failed."])

    async def test_off_by_default(self, setup: Setup, queue: JobQueue) -> None:
        meeting_id = await setup.upload()
        await setup.worker().process(await TestQueue.claim(queue))
        labels, transcript = await self.read(setup, meeting_id)
        assert (labels, transcript.speakers) == ([None], [])
        assert (await setup.jobs(meeting_id))[0].warnings == []


class NotesGenerator:
    """Cites transcript lines 1 and 2; the owner is stated in line 1, the deadline nowhere."""

    name = "fake-llm"

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.prompts: list[str] = []

    def generate[T: BaseModel](self, system: str, prompt: str, schema: type[T]) -> T:
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return schema.model_validate(
            {
                "summary": "Words were said.",
                "topics": ["Words"],
                "decisions": [{"text": "Say more words", "lines": [2]}],
                "action_items": [
                    {"text": "Write w0 down", "lines": [1], "owner": "Speaker 1", "due": "Monday"},
                    {"text": "Invented", "lines": [99], "owner": None, "due": None},
                ],
                "plans": [{"text": "Keep talking", "lines": [1]}],
                "questions": [
                    {"text": "What is w0?", "lines": [1], "answer": "w1", "answer_lines": [2]},
                    {"text": "Why?", "lines": [2], "answer": None, "answer_lines": []},
                ],
            }
        )


class TestNotes:
    async def transcribe(self, setup: Setup, queue: JobQueue, generator: Any) -> UUID:
        meeting_id = await setup.upload(seconds=3)
        worker = setup.worker(
            SegmentPerWord(), diarizer=lambda: TwoSpeakers(10), generator=generator
        )
        await worker.process(await TestQueue.claim(queue))
        return meeting_id

    async def summarize(self, setup: Setup, queue: JobQueue, generator: Any) -> None:
        job = await queue.claim(JobKind.SUMMARIZE)
        assert job is not None
        await setup.worker(generator=generator).process(job, JobKind.SUMMARIZE)

    async def test_grounded_notes_follow_the_final_transcript(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        generator = NotesGenerator()
        meeting_id = await self.transcribe(setup, queue, generator)
        [transcribe, summarize] = await setup.jobs(meeting_id)
        assert (transcribe.kind, summarize.kind, summarize.status) == (
            "transcribe",
            "summarize",
            "queued",
        )
        assert (await setup.meeting(meeting_id)).status == "completed"  # readable meanwhile

        await self.summarize(setup, queue, generator)
        assert generator.prompts[0].splitlines()[1:3] == ["[1] Speaker 1: w0", "[2] Speaker 1: w1"]
        async with setup.sessions() as session:
            notes = await SummaryStore(session).latest(meeting_id)
            transcript = await TranscriptStore(session).read(meeting_id)
        first, second = (segment.id for segment in transcript.segments[:2])
        assert (notes.summary, notes.topics, notes.model) == (
            "Words were said.",
            ["Words"],
            "fake-llm",
        )
        assert [(d.text, d.segment_ids) for d in notes.decisions] == [("Say more words", [second])]
        assert [(p.text, p.segment_ids) for p in notes.plans] == [("Keep talking", [first])]
        assert [(q.text, q.answer, q.answer_segment_ids) for q in notes.questions] == [
            ("What is w0?", "w1", [second]),
            ("Why?", None, []),
        ]
        [item] = notes.action_items
        assert (item.text, item.owner, item.due_text, item.segment_id) == (
            "Write w0 down",
            "Speaker 1",
            None,  # "Monday" is not in the cited line
            first,
        )
        assert notes.dropped_items == 1
        job = (await setup.jobs(meeting_id))[1]
        assert (job.status, job.config) == (
            "completed",
            {"model": "fake-llm", "transcript": "final"},
        )

    async def test_no_notes_without_a_generator(self, setup: Setup, queue: JobQueue) -> None:
        meeting_id = await self.transcribe(setup, queue, None)
        assert [job.kind for job in await setup.jobs(meeting_id)] == ["transcribe"]

    async def test_missing_model_fails_without_retrying(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        generator = NotesGenerator()
        meeting_id = await self.transcribe(setup, queue, generator)
        generator.error = ModelUnavailableError("Model 'qwen3:4b' is not installed.")
        await self.summarize(setup, queue, generator)
        job = (await setup.jobs(meeting_id))[1]
        assert (job.status, job.error) == ("failed", "Model 'qwen3:4b' is not installed.")
        assert (await setup.meeting(meeting_id)).status == "completed"  # the transcript stands

    async def test_other_failures_are_retried(self, setup: Setup, queue: JobQueue) -> None:
        generator = NotesGenerator()
        meeting_id = await self.transcribe(setup, queue, generator)
        generator.error = RuntimeError("The model's answer was cut off.")
        await self.summarize(setup, queue, generator)
        job = (await setup.jobs(meeting_id))[1]
        assert (job.status, job.error) == ("queued", "Summary failed.")
        generator.error = None
        await self.summarize(setup, queue, generator)
        job = (await setup.jobs(meeting_id))[1]
        assert (job.status, job.error, job.attempts) == ("completed", None, 2)

    async def test_silence_gives_a_warning_instead_of_notes(
        self, setup: Setup, queue: JobQueue
    ) -> None:
        generator = NotesGenerator()
        meeting_id = await setup.upload(seconds=0.4)  # too short for a single fake word
        await setup.worker(generator=generator).process(await TestQueue.claim(queue))
        await self.summarize(setup, queue, generator)
        job = (await setup.jobs(meeting_id))[1]
        assert (job.status, job.warnings) == ("completed", ["There is no speech to summarize."])
        assert generator.prompts == []
        async with setup.sessions() as session:
            with pytest.raises(SummaryNotFoundError):
                await SummaryStore(session).latest(meeting_id)

    async def test_turned_off_notes_fail_queued_jobs(self, setup: Setup, queue: JobQueue) -> None:
        meeting_id = await self.transcribe(setup, queue, NotesGenerator())
        await self.summarize(setup, queue, None)
        job = (await setup.jobs(meeting_id))[1]
        assert (job.status, job.error) == ("failed", "Meeting notes are turned off.")

    async def test_transcripts_are_claimed_before_notes(
        self, setup: Setup, queue: JobQueue, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        generator = NotesGenerator()
        await self.transcribe(setup, queue, generator)  # leaves a summarize job queued
        second = await setup.upload()
        worker = setup.worker(SegmentPerWord(), generator=generator)
        order: list[JobKind] = []

        async def record(job: Any, kind: JobKind = JobKind.TRANSCRIBE) -> None:
            order.append(kind)
            if len(order) == 2:
                raise asyncio.CancelledError

        monkeypatch.setattr(worker, "process", record)
        with pytest.raises(asyncio.CancelledError):
            await worker.run()
        assert order == [JobKind.TRANSCRIBE, JobKind.SUMMARIZE]
        assert (await setup.jobs(second))[0].status == "running"
