"""Sending a meeting's decisions and action items to a CRM record, once per record."""

from datetime import datetime
from html import escape
from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.integrations.hubspot import CrmRecord
from services.meetings.models import CrmNote, Meeting
from services.meetings.service import MeetingNotFoundError
from services.meetings.summaries import SummaryStore
from shared.schemas.crm import CrmNoteOut, CrmObjectType, CrmSendIn
from shared.schemas.summaries import SummaryOut


class CrmClient(Protocol):
    name: str

    async def search(self, object_type: CrmObjectType, query: str) -> list[CrmRecord]: ...

    async def add_note(
        self, object_type: CrmObjectType, object_id: str, body: str, when: datetime
    ) -> str: ...


def note_body(title: str, when: datetime, summary: SummaryOut) -> str:
    """The note as HubSpot's simple HTML. Everything from the meeting is escaped."""
    parts = [
        f"<p><strong>Meeting: {escape(title)}</strong> ({when:%d %b %Y, %H:%M} UTC)</p>",
        f"<p>{escape(summary.summary)}</p>" if summary.summary.strip() else "",
    ]
    if summary.decisions:
        items = "".join(f"<li>{escape(decision.text)}</li>" for decision in summary.decisions)
        parts.append(f"<p><strong>Decisions</strong></p><ul>{items}</ul>")
    if summary.action_items:
        items = ""
        for action in summary.action_items:
            details = [f"owner: {action.owner}"] if action.owner else []
            details += [f"due: {action.due_text}"] if action.due_text else []
            suffix = f" ({escape(', '.join(details))})" if details else ""
            items += f"<li>{escape(action.text)}{suffix}</li>"
        parts.append(f"<p><strong>Action items</strong></p><ul>{items}</ul>")
    parts.append("<p><em>From Vinxa meeting notes, written from the transcript.</em></p>")
    return "".join(parts)


class CrmExports:
    def __init__(self, session: AsyncSession, client: CrmClient) -> None:
        self._session = session
        self._client = client

    async def sent(self, meeting_id: UUID) -> list[CrmNoteOut]:
        rows = await self._session.scalars(
            select(CrmNote).where(CrmNote.meeting_id == meeting_id).order_by(CrmNote.created_at)
        )
        return [CrmNoteOut.model_validate(row) for row in rows]

    async def send(self, meeting_id: UUID, target: CrmSendIn) -> tuple[CrmNoteOut, bool]:
        """Add the meeting's notes to the record; returns the note and whether it is new.

        The meeting row stays locked while the CRM is called, so two clicks cannot send twice.
        Raises SummaryNotFoundError when the meeting has no notes yet, CrmError when the CRM fails.
        """
        meeting = await self._session.scalar(
            select(Meeting).where(Meeting.id == meeting_id).with_for_update()
        )
        if meeting is None:
            raise MeetingNotFoundError
        existing = await self._session.scalar(
            select(CrmNote).where(
                CrmNote.meeting_id == meeting_id,
                CrmNote.provider == self._client.name,
                CrmNote.object_type == target.object_type,
                CrmNote.object_id == target.object_id,
            )
        )
        if existing:
            earlier = CrmNoteOut.model_validate(existing)
            await self._session.rollback()  # releases the meeting lock
            return earlier, False
        summary = await SummaryStore(self._session).latest(meeting_id)
        when = meeting.started_at or meeting.created_at
        body = note_body(meeting.title, when, summary)
        note_id = await self._client.add_note(target.object_type, target.object_id, body, when)
        row = CrmNote(
            meeting_id=meeting_id,
            provider=self._client.name,
            object_type=target.object_type,
            object_id=target.object_id,
            label=target.label,
            note_id=note_id,
        )
        self._session.add(row)
        await self._session.flush()
        result = CrmNoteOut.model_validate(row)
        await self._session.commit()
        return result, True
