import asyncio
import logging
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, WebSocket, status
from pydantic import BaseModel, ValidationError
from starlette.websockets import WebSocketDisconnect

from apps.api.security import access_denied
from services.audio.browser import BrowserAudioSource
from services.audio.source import SAMPLE_RATE, AudioChunk, AudioTooLongError, InvalidAudioError
from services.meetings.live import (
    RETRY_SECONDS,
    LiveRecording,
    LiveRecordings,
    RecordingFinishedError,
    TranscriptionState,
    is_connection_error,
)
from services.meetings.models import JobStatus, MeetingStatus, SegmentStatus
from services.meetings.service import MeetingConflictError, MeetingNotFoundError
from services.meetings.transcripts import TranscriptStore
from shared.protocols.events import Command, Event, EventError, EventType
from shared.protocols.frames import InvalidFrameError
from shared.schemas.meetings import JobOut, MeetingDetail
from shared.schemas.transcripts import TranscriptOut

logger = logging.getLogger(__name__)

router = APIRouter()

NOT_FOUND = 4404
REPLACED = 4409

STATUS_EVENTS = {
    MeetingStatus.RECORDING: [EventType.RECORDING_STARTED],
    MeetingStatus.PROCESSING: [EventType.RECORDING_STOPPED, EventType.PROCESSING_STARTED],
    MeetingStatus.COMPLETED: [EventType.PROCESSING_COMPLETED],
    MeetingStatus.FAILED: [EventType.PROCESSING_FAILED],
}


class ReplacedError(Exception):
    """Another connection took over sending audio for this meeting."""


@router.websocket("/ws/meetings/{meeting_id}")
async def meeting_socket(
    websocket: WebSocket,
    meeting_id: UUID,
    after: Annotated[int, Query(ge=0, le=2**62)] = 0,
) -> None:
    if access_denied(websocket):
        await websocket.close(status.WS_1008_POLICY_VIOLATION)
        return
    await websocket.accept()
    connection = MeetingConnection(websocket, meeting_id, after)
    with websocket.app.state.changes.subscribe(meeting_id) as changed:
        await connection.run(changed)


class MeetingConnection:
    """One client watching a meeting and optionally sending its audio."""

    def __init__(self, websocket: WebSocket, meeting_id: UUID, after: int) -> None:
        self._websocket = websocket
        self._meeting_id = meeting_id
        self._revision = after
        self._live: LiveRecordings = websocket.app.state.live
        self._recording: LiveRecording | None = None
        self._status: str | None = None
        self._source: str | None = None
        self._announced: TranscriptionState | None = None
        self._job: JobOut | None = None
        self._sending = asyncio.Lock()

    async def run(self, changed: asyncio.Event) -> None:
        changed.set()
        publisher = asyncio.create_task(self._publish(changed))
        receiver = asyncio.create_task(self._receive())
        try:
            done, _ = await asyncio.wait({publisher, receiver}, return_when=asyncio.FIRST_COMPLETED)
            await self._close_for(next((t.exception() for t in done if t.exception()), None))
        finally:
            for task in (publisher, receiver):
                task.cancel()
            await asyncio.gather(publisher, receiver, return_exceptions=True)

    async def _close_for(self, error: BaseException | None) -> None:
        if error is None or isinstance(error, WebSocketDisconnect):
            return
        if isinstance(error, MeetingNotFoundError):
            await self._websocket.close(NOT_FOUND)
        elif isinstance(error, ReplacedError):
            await self._websocket.close(REPLACED)
        elif isinstance(error, InvalidFrameError | InvalidAudioError):
            await self._send_error("invalid_audio", str(error), retryable=False)
            await self._websocket.close(status.WS_1007_INVALID_FRAME_PAYLOAD_DATA)
        else:
            logger.error("meeting socket failed", exc_info=error)
            await self._websocket.close(status.WS_1011_INTERNAL_ERROR)

    # Receiving

    async def _receive(self) -> None:
        source = BrowserAudioSource(self._next_message, self._on_command)
        async for chunk in source.chunks():
            await self._on_audio(chunk)

    async def _next_message(self) -> bytes | str | None:
        message = await self._websocket.receive()
        if message["type"] == "websocket.disconnect":
            return None
        content: bytes | str | None = message.get("bytes")
        return message["text"] if content is None else content

    async def _on_command(self, text: str) -> None:
        try:
            command = Command.model_validate_json(text)
        except ValidationError:
            await self._send_error("invalid_command", "Unknown command.", retryable=False)
            return
        try:
            if command.type == "recording.start":
                self._recording = await self._live.open(self._meeting_id)
                self._recording.owner = self
                await self._send_ack(self._recording.next_offset)
            else:
                await self._stop()
        except MeetingConflictError as error:
            await self._send_error("conflict", str(error), retryable=False)
        except Exception as error:
            if not is_connection_error(error):
                raise
            logger.warning("command failed", extra={"command": command.type}, exc_info=error)
            await self._send_error("unavailable", "Try again in a moment.", retryable=True)

    async def _on_audio(self, chunk: AudioChunk) -> None:
        if self._recording and self._recording.owner is not self:
            raise ReplacedError
        try:
            if self._recording is None:
                raise RecordingFinishedError
            await self._send_ack(await self._recording.accept(chunk))
        except RecordingFinishedError:
            await self._send_error("not_recording", "Recording is not active.", retryable=False)
        except AudioTooLongError as error:
            await self._send_error("recording_limit", str(error), retryable=False)
            await self._stop()

    async def _stop(self) -> None:
        await self._websocket.app.state.stop_recording(self._meeting_id)

    # Publishing

    async def _publish(self, changed: asyncio.Event) -> None:
        while True:
            await changed.wait()
            changed.clear()
            try:
                async with self._websocket.app.state.sessions() as session:
                    meeting = await self._websocket.app.state.make_service(session).detail(
                        self._meeting_id
                    )
                    transcript = await TranscriptStore(session).read(
                        self._meeting_id, self._revision
                    )
            except Exception as error:
                if not is_connection_error(error):
                    raise
                logger.warning("database unavailable", extra={"meeting_id": self._meeting_id})
                await asyncio.sleep(RETRY_SECONDS)
                changed.set()
                continue
            await self._publish_status(meeting)
            await self._publish_progress(meeting)
            await self._publish_transcript(transcript)

    async def _publish_status(self, meeting: MeetingDetail) -> None:
        recording = self._live.get(self._meeting_id)
        transcription = recording.transcription if recording else None
        first = self._status is None
        if not first and meeting.status != self._status:
            for event in STATUS_EVENTS.get(MeetingStatus(meeting.status), []):
                await self._send(event, meeting.revision, meeting)
        if first or transcription != self._announced or meeting.status != self._status:
            await self._send(
                EventType.CONNECTION_STATUS,
                meeting.revision,
                {
                    "state": "connected",
                    "meeting_status": meeting.status,
                    "next_sample_offset": await self._live.next_offset(self._meeting_id),
                    "elapsed_samples": elapsed_samples(meeting.started_at),
                    "transcription": {
                        "state": transcription.state if transcription else "idle",
                        "detail": transcription.detail if transcription else None,
                        "lag_ms": recording.lag_ms if recording else 0,
                    },
                },
            )
        self._status, self._announced = meeting.status, transcription

    async def _publish_progress(self, meeting: MeetingDetail) -> None:
        job = next((job for job in meeting.jobs if job.status == JobStatus.RUNNING), None)
        changed = (job.id, job.step, job.progress) if job else None
        known = (self._job.id, self._job.step, self._job.progress) if self._job else None
        if job and changed != known:
            await self._send(EventType.PROCESSING_PROGRESS, meeting.revision, job)
        self._job = job

    async def _publish_transcript(self, transcript: TranscriptOut) -> None:
        if self._source not in (None, transcript.source):
            await self._send(EventType.TRANSCRIPT_UPDATED, transcript.revision, {})
        self._source = transcript.source
        for segment in sorted(transcript.segments, key=lambda item: item.revision):
            final = segment.status == SegmentStatus.FINAL
            event = EventType.TRANSCRIPT_FINAL if final else EventType.TRANSCRIPT_PARTIAL
            await self._send(event, segment.revision, segment)
        self._revision = max(self._revision, transcript.revision)

    # Sending

    async def _send_ack(self, next_offset: int) -> None:
        await self._send(EventType.AUDIO_ACK, self._revision, {"next_sample_offset": next_offset})

    async def _send_error(self, code: str, message: str, retryable: bool) -> None:
        error = EventError(code=code, message=message, retryable=retryable)
        await self._send(EventType.ERROR, self._revision, {}, error)

    async def _send(
        self,
        event_type: EventType,
        seq: int,
        payload: dict[str, Any] | BaseModel,
        error: EventError | None = None,
    ) -> None:
        if isinstance(payload, BaseModel):
            payload = payload.model_dump(mode="json")
        event = Event(
            type=event_type, session_id=self._meeting_id, seq=seq, payload=payload, error=error
        )
        async with self._sending:
            await self._websocket.send_text(event.model_dump_json())


def elapsed_samples(started_at: datetime | None) -> int:
    if started_at is None:
        return 0
    return int((datetime.now(UTC) - started_at).total_seconds() * SAMPLE_RATE)
