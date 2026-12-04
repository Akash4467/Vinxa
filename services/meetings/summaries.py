from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.intelligence.notes import MeetingNotes
from services.meetings.models import ActionItem, Meeting, MeetingSummary, TranscriptSegment
from services.meetings.service import MeetingNotFoundError
from shared.schemas.summaries import ActionItemOut, CitedOut, QuestionOut, SummaryOut


class SummaryNotFoundError(Exception):
    pass


class SummaryStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, meeting_id: UUID, job_id: UUID, notes: MeetingNotes, model: str) -> None:
        """Not committed: it belongs to the job's completion transaction."""
        summary_id = uuid4()
        self._session.add(
            MeetingSummary(
                id=summary_id,
                meeting_id=meeting_id,
                job_id=job_id,
                summary=notes.summary,
                topics=notes.topics,
                decisions=[_cited(item.text, item.segment_ids) for item in notes.decisions],
                plans=[_cited(item.text, item.segment_ids) for item in notes.plans],
                questions=[
                    _cited(q.text, q.segment_ids)
                    | {"answer": q.answer, "answer_segment_ids": [str(i) for i in q.answer_ids]}
                    for q in notes.questions
                ],
                model=model,
                dropped_items=notes.dropped,
            )
        )
        await self._session.flush()  # no ORM relationship orders the action items after it
        self._session.add_all(
            ActionItem(
                meeting_id=meeting_id,
                summary_id=summary_id,
                segment_id=item.segment_ids[0],
                text=item.text,
                owner=item.owner,
                due_text=item.due,
            )
            for item in notes.action_items
        )

    async def latest(self, meeting_id: UUID) -> SummaryOut:
        """The newest summary. Action items are in the order they came up in the meeting."""
        if await self._session.get(Meeting, meeting_id) is None:
            raise MeetingNotFoundError
        summary = await self._session.scalar(
            select(MeetingSummary)
            .where(MeetingSummary.meeting_id == meeting_id)
            .order_by(MeetingSummary.created_at.desc())
            .limit(1)
        )
        if summary is None:
            raise SummaryNotFoundError
        items = await self._session.scalars(
            select(ActionItem)
            .outerjoin(TranscriptSegment, TranscriptSegment.id == ActionItem.segment_id)
            .where(ActionItem.summary_id == summary.id)
            .order_by(TranscriptSegment.start_ms, ActionItem.text)
        )
        return SummaryOut(
            id=summary.id,
            meeting_id=summary.meeting_id,
            job_id=summary.job_id,
            summary=summary.summary,
            topics=summary.topics,
            decisions=[CitedOut.model_validate(item) for item in summary.decisions],
            plans=[CitedOut.model_validate(item) for item in summary.plans],
            questions=[QuestionOut.model_validate(item) for item in summary.questions],
            action_items=[ActionItemOut.model_validate(item) for item in items],
            model=summary.model,
            dropped_items=summary.dropped_items,
            created_at=summary.created_at,
        )


def _cited(text: str, segment_ids: list[UUID]) -> dict[str, object]:
    return {"text": text, "segment_ids": [str(segment_id) for segment_id in segment_ids]}
