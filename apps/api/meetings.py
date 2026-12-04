import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from typing import Annotated, BinaryIO
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response, StreamingResponse

from apps.api.security import require_access
from services.intelligence.ollama import ModelBusyError
from services.meetings.models import MeetingStatus
from services.meetings.questions import MeetingQuestions
from services.meetings.service import AudioTrack, MeetingService, MeetingSort
from services.meetings.summaries import SummaryNotFoundError, SummaryStore
from services.meetings.transcripts import TranscriptStore
from services.transcription.engine import ModelUnavailableError
from shared.schemas.meetings import (
    Language,
    MeetingCreate,
    MeetingDetail,
    MeetingOut,
    MeetingPage,
    Stats,
    Title,
)
from shared.schemas.summaries import AskedOut, AskIn, SummaryOut
from shared.schemas.transcripts import SpeakerOut, SpeakerRename, TranscriptOut

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", dependencies=[Depends(require_access)])


async def meeting_service(request: Request) -> AsyncIterator[MeetingService]:
    state = request.app.state
    async with state.sessions() as session:
        yield state.make_service(session)


Service = Annotated[MeetingService, Depends(meeting_service)]


@router.post("/meetings", status_code=status.HTTP_201_CREATED)
async def create_meeting(data: MeetingCreate, service: Service) -> MeetingOut:
    return await service.create(data)


@router.post("/meetings/upload", status_code=status.HTTP_201_CREATED)
async def upload_meeting(
    request: Request, service: Service, title: Title, language: Language | None = None
) -> MeetingOut:
    """The request body is the audio file itself, so its size is checked while it arrives."""
    return await service.create_from_upload(
        MeetingCreate(title=title, language=language), request.stream()
    )


@router.get("/meetings")
async def list_meetings(
    service: Service,
    q: Annotated[str | None, Query(max_length=200, pattern=r"^[^\x00]*$")] = None,
    status: MeetingStatus | None = None,
    sort: MeetingSort = MeetingSort.NEWEST,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> MeetingPage:
    return await service.search(q, status, sort, limit, offset)


@router.get("/meetings/{meeting_id}")
async def get_meeting(meeting_id: UUID, service: Service) -> MeetingDetail:
    return await service.detail(meeting_id)


@router.post("/meetings/{meeting_id}/stop")
async def stop_meeting(meeting_id: UUID, request: Request) -> MeetingOut:
    result: MeetingOut = await request.app.state.stop_recording(meeting_id)
    return result


@router.post("/meetings/{meeting_id}/reprocess")
async def reprocess_meeting(meeting_id: UUID, service: Service) -> MeetingOut:
    """Transcribe again, e.g. after changing the glossary. Earlier transcripts are kept."""
    return await service.reprocess(meeting_id)


@router.get("/meetings/{meeting_id}/transcript")
async def get_transcript(
    meeting_id: UUID,
    request: Request,
    after_revision: Annotated[int, Query(ge=0, le=2**62)] = 0,
) -> TranscriptOut:
    async with request.app.state.sessions() as session:
        return await TranscriptStore(session).read(meeting_id, after_revision)


@router.put("/meetings/{meeting_id}/speakers/{speaker_id}")
async def rename_speaker(
    meeting_id: UUID, speaker_id: UUID, data: SpeakerRename, service: Service
) -> SpeakerOut:
    return await service.rename_speaker(meeting_id, speaker_id, data.display_name)


@router.get("/meetings/{meeting_id}/questions")
async def list_questions(meeting_id: UUID, request: Request) -> list[AskedOut]:
    """Questions asked about this meeting, oldest first."""
    questions: MeetingQuestions = request.app.state.questions
    return await questions.history(meeting_id)


@router.post(
    "/meetings/{meeting_id}/questions",
    status_code=status.HTTP_201_CREATED,
    responses={502: {"description": "The model failed"}, 503: {"description": "No model"}},
)
async def ask_question(meeting_id: UUID, data: AskIn, request: Request) -> AskedOut:
    """Answered by the local model from the transcript only; the answer cites its lines."""
    questions: MeetingQuestions = request.app.state.questions
    try:
        return await questions.ask(meeting_id, data.question)
    except (ModelUnavailableError, ModelBusyError) as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error
    except (RuntimeError, OSError) as error:  # bad output, cut off, or Ollama timed out
        logger.exception("question failed", extra={"meeting_id": str(meeting_id)})
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "The model could not answer. Please try again."
        ) from error


@router.get(
    "/meetings/{meeting_id}/summary",
    responses={404: {"description": "No such meeting, or no summary yet"}},
)
async def get_summary(meeting_id: UUID, request: Request) -> SummaryOut:
    """The newest meeting notes. Every decision and action item cites transcript segments."""
    async with request.app.state.sessions() as session:
        try:
            return await SummaryStore(session).latest(meeting_id)
        except SummaryNotFoundError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No summary yet.") from error


AUDIO_PIECE = 64 * 1024


def byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Inclusive (start, end) for a single `bytes=` range; the whole file without one.

    Raises ValueError for a range that cannot be served (answered with 416).
    """
    if not header or not header.startswith("bytes=") or "," in header:
        return None  # several ranges are rare for audio players; the whole file is served
    first, _, last = header.removeprefix("bytes=").partition("-")
    if not first:  # suffix: the last N bytes
        start, end = max(0, size - int(last)), size - 1
    else:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    if start >= size or start > end:
        raise ValueError(header)
    return start, end


async def read_range(
    open_file: Callable[[], BinaryIO], start: int, end: int
) -> AsyncIterator[bytes]:
    file = await asyncio.to_thread(open_file)
    try:
        await asyncio.to_thread(file.seek, start)
        remaining = end - start + 1
        while remaining > 0:
            piece = await asyncio.to_thread(file.read, min(AUDIO_PIECE, remaining))
            if not piece:
                break
            remaining -= len(piece)
            yield piece
    finally:
        await asyncio.to_thread(file.close)


@router.get("/meetings/{meeting_id}/audio")
async def get_audio(
    meeting_id: UUID, request: Request, service: Service, track: AudioTrack = "mixed"
) -> Response:
    """Streams the recording, decrypted when stored encrypted, with Range support for seeking.

    `track=mic` or `track=computer` plays one source of a desktop recording (404 if it has none).
    """
    open_file, size, media_type = await service.original_file(meeting_id, track)
    headers = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Accept-Ranges": "bytes",
    }
    try:
        wanted = byte_range(request.headers.get("range"), size)
    except ValueError:
        headers["Content-Range"] = f"bytes */{size}"
        return Response(status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE, headers=headers)
    start, end = wanted or (0, size - 1)
    if wanted:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(max(0, end - start + 1))
    return StreamingResponse(
        read_range(open_file, start, end),
        status_code=status.HTTP_206_PARTIAL_CONTENT if wanted else status.HTTP_200_OK,
        media_type=media_type,
        headers=headers,
    )


@router.delete("/meetings/{meeting_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_meeting(meeting_id: UUID, service: Service) -> None:
    await service.delete(meeting_id)


@router.get("/stats")
async def get_stats(service: Service) -> Stats:
    return await service.stats()
