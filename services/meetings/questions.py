import asyncio
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.intelligence.ask import ask
from services.intelligence.engine import TextGenerator
from services.meetings.models import Meeting, MeetingQuestion
from services.meetings.service import MeetingNotFoundError
from services.meetings.transcripts import TranscriptStore, transcript_lines
from services.transcription.engine import ModelUnavailableError
from shared.schemas.summaries import AskedOut


class MeetingQuestions:
    """Questions about a meeting, answered from its transcript by the local model."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], generator: TextGenerator | None
    ) -> None:
        self._sessions = sessions
        self._generator = generator

    async def history(self, meeting_id: UUID) -> list[AskedOut]:
        async with self._sessions() as session:
            if await session.get(Meeting, meeting_id) is None:
                raise MeetingNotFoundError
            rows = await session.scalars(
                select(MeetingQuestion)
                .where(MeetingQuestion.meeting_id == meeting_id)
                .order_by(MeetingQuestion.created_at, MeetingQuestion.id)
            )
            return [AskedOut.model_validate(row) for row in rows]

    async def ask(self, meeting_id: UUID, question: str) -> AskedOut:
        generator = self._generator
        if generator is None:
            raise ModelUnavailableError("Asking needs a notes model. Set VINXA_NOTES_MODEL.")
        async with self._sessions() as session:  # closed before the slow model call
            lines = transcript_lines(await TranscriptStore(session).read(meeting_id))
        answer = await asyncio.to_thread(ask, lines, question, generator)
        async with self._sessions() as session:
            row = MeetingQuestion(
                meeting_id=meeting_id,
                question=question,
                answer=answer.text,
                found=answer.found,
                segment_ids=[str(segment_id) for segment_id in answer.segment_ids],
                model=generator.name,
            )
            session.add(row)
            try:
                await session.flush()
            except IntegrityError as error:  # the meeting was deleted while the model answered
                raise MeetingNotFoundError from error
            await session.refresh(row)
            result = AskedOut.model_validate(row)
            await session.commit()
        return result
