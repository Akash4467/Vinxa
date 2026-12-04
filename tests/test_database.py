import asyncio
import json
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from services.meetings.models import (
    ActionItem,
    AudioAsset,
    Base,
    JobStatus,
    Meeting,
    MeetingSummary,
    ProcessingJob,
    SilenceInterval,
    Speaker,
    TranscriptSegment,
    TranscriptWord,
    VocabularyTerm,
)
from tests.conftest import alembic_config


async def add_meeting(session: AsyncSession, **overrides: Any) -> Meeting:
    meeting = Meeting(**{"title": "Standup", "source": "browser", **overrides})
    session.add(meeting)
    await session.flush()
    return meeting


def segment(meeting: Meeting, **overrides: Any) -> TranscriptSegment:
    values = {
        "meeting_id": meeting.id,
        "seq": 0,
        "start_ms": 0,
        "end_ms": 1000,
        "status": "final",
        "asr_text": "hello",
        "revision": 1,
    }
    return TranscriptSegment(**{**values, **overrides})


async def run_sql(database_url: str, statement: str, **values: Any) -> Any:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(statement), values)
            return result.scalar() if result.returns_rows else None
    finally:
        await engine.dispose()


def test_migration_matches_models_and_round_trips(database_url: str) -> None:
    config = alembic_config(database_url)
    command.check(config)
    command.downgrade(config, "base")
    command.upgrade(config, "head")


def test_open_questions_survive_the_questions_migration(database_url: str) -> None:
    """0002 turns open questions into unanswered questions; going back keeps every question."""
    config = alembic_config(database_url)
    meeting, job, segment_id = uuid4(), uuid4(), str(uuid4())
    old = [{"text": "Who owns it?", "segment_ids": [segment_id]}]

    async def sql(statement: str, **values: Any) -> Any:
        return await run_sql(database_url, statement, **values)

    command.downgrade(config, "0001")
    try:
        asyncio.run(
            sql(
                "INSERT INTO meetings (id, title, source, status)"
                " VALUES (:m, 'M', 'upload', 'completed')",
                m=meeting,
            )
        )
        asyncio.run(
            sql(
                "INSERT INTO processing_jobs (id, meeting_id, kind, status, progress, attempts,"
                " warnings, config) VALUES (:j, :m, 'summarize', 'completed', 100, 1, '[]', '{}')",
                j=job,
                m=meeting,
            )
        )
        asyncio.run(
            sql(
                "INSERT INTO meeting_summaries (id, meeting_id, job_id, summary, topics, decisions,"
                " open_questions, model, dropped_items) VALUES (:s, :m, :j, 'S', '[]', '[]',"
                " CAST(:q AS jsonb), 'x', 0)",
                s=uuid4(),
                m=meeting,
                j=job,
                q=json.dumps(old),
            )
        )
        command.upgrade(config, "head")
        questions = asyncio.run(
            sql("SELECT questions FROM meeting_summaries WHERE job_id = :j", j=job)
        )
        plans = asyncio.run(sql("SELECT plans FROM meeting_summaries WHERE job_id = :j", j=job))
        assert questions == [old[0] | {"answer": None, "answer_segment_ids": []}]
        assert plans == []

        command.downgrade(config, "0001")
        back = asyncio.run(
            sql("SELECT open_questions FROM meeting_summaries WHERE job_id = :j", j=job)
        )
        assert back == old
    finally:
        command.upgrade(config, "head")
        asyncio.run(sql("DELETE FROM meetings WHERE id = :m", m=meeting))


def test_dropping_devices_refuses_while_a_device_recording_exists(database_url: str) -> None:
    """0005 removes the 'device' source; it must not run over a recording that still has it."""
    config = alembic_config(database_url)
    meeting = uuid4()
    command.downgrade(config, "0004")
    try:
        asyncio.run(
            run_sql(
                database_url,
                "INSERT INTO meetings (id, title, source, status)"
                " VALUES (:m, 'M', 'device', 'completed')",
                m=meeting,
            )
        )
        with pytest.raises(RuntimeError, match="recorded by a device"):
            command.upgrade(config, "head")
        kept = asyncio.run(
            run_sql(database_url, "SELECT count(*) FROM meetings WHERE id = :m", m=meeting)
        )
        assert kept == 1
    finally:
        asyncio.run(run_sql(database_url, "DELETE FROM meetings WHERE id = :m", m=meeting))
        command.upgrade(config, "head")


@pytest.mark.parametrize(
    "bad", [{"source": "pigeon"}, {"source": "device"}, {"status": "sleeping"}]
)
async def test_rejects_invalid_meeting(session: AsyncSession, bad: dict[str, Any]) -> None:
    with pytest.raises(IntegrityError):
        await add_meeting(session, **bad)


@pytest.mark.parametrize(
    "bad", [{"start_ms": -1}, {"start_ms": 2000}, {"status": "maybe"}, {"meeting_id": uuid4()}]
)
async def test_rejects_invalid_segment(session: AsyncSession, bad: dict[str, Any]) -> None:
    session.add(segment(await add_meeting(session), **bad))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_rejects_duplicate_live_segment(session: AsyncSession) -> None:
    meeting = await add_meeting(session)
    session.add(segment(meeting))
    await session.flush()
    session.add(segment(meeting))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_live_and_final_segments_with_same_sequence_coexist(session: AsyncSession) -> None:
    meeting = await add_meeting(session)
    job = ProcessingJob(meeting_id=meeting.id, kind="transcribe")
    session.add(job)
    await session.flush()
    session.add_all([segment(meeting), segment(meeting, job_id=job.id)])
    await session.flush()


async def test_only_one_active_job_per_kind(session: AsyncSession) -> None:
    meeting = await add_meeting(session)
    session.add_all(
        ProcessingJob(meeting_id=meeting.id, kind="transcribe", status=status)
        for status in (JobStatus.COMPLETED, JobStatus.QUEUED)
    )
    await session.flush()
    session.add(ProcessingJob(meeting_id=meeting.id, kind="transcribe", status=JobStatus.RUNNING))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_vocabulary_is_unique_ignoring_case(session: AsyncSession) -> None:
    session.add(VocabularyTerm(term="Vinxa", category="product"))
    await session.flush()
    session.add(VocabularyTerm(term="VINXA", category="product"))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_deleting_meeting_removes_what_it_owns(session: AsyncSession) -> None:
    meeting = await add_meeting(session)
    job = ProcessingJob(meeting_id=meeting.id, kind="summarize")
    session.add(job)
    await session.flush()
    speaker = Speaker(meeting_id=meeting.id, job_id=job.id, label="SPEAKER_00")
    summary = MeetingSummary(meeting_id=meeting.id, job_id=job.id, summary="s", model="m")
    session.add_all([speaker, summary])
    await session.flush()
    line = segment(meeting, job_id=job.id, speaker_id=speaker.id)
    session.add(line)
    await session.flush()
    asset = AudioAsset(
        meeting_id=meeting.id,
        kind="original",
        relative_path="a",
        media_type="audio/wav",
        size_bytes=1,
    )
    word = TranscriptWord(
        segment_id=line.id, seq=0, text="hello", start_ms=0, end_ms=9, aligner="whisper"
    )
    pause = SilenceInterval(meeting_id=meeting.id, start_ms=0, end_ms=5, kind="pause")
    action = ActionItem(
        meeting_id=meeting.id, summary_id=summary.id, segment_id=line.id, text="Ship it"
    )
    session.add_all([asset, word, pause, action])
    await session.flush()

    await session.delete(meeting)
    await session.flush()

    for table in Base.metadata.sorted_tables:
        remaining = await session.scalar(select(func.count()).select_from(table))
        assert remaining == 0, table.name
