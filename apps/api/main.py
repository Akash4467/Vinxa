import asyncio
import logging
import mimetypes
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import ClientDisconnect
from starlette.types import Scope

from apps.api import crm, meetings, security, vocabulary, websocket
from apps.log import configure_logging
from services.audio.source import SAMPLE_RATE, InvalidAudioError
from services.audio.storage import AudioStorage
from services.audio.vault import load_cipher
from services.integrations.hubspot import HubSpotClient
from services.intelligence.engine import TextGenerator
from services.intelligence.ollama import notes_generator
from services.meetings.live import LiveRecordings, SharedTranscriber
from services.meetings.notifications import MeetingChanges
from services.meetings.questions import MeetingQuestions
from services.meetings.service import (
    MeetingConflictError,
    MeetingNotFoundError,
    MeetingService,
    UploadTooLargeError,
)
from services.transcription.engine import Transcriber
from services.transcription.whisper import WhisperTranscriber
from services.vad.silero import SileroVad, VoiceActivityDetector
from shared.schemas.meetings import MeetingOut
from shared.settings import Settings

logger = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
# Windows takes types from the registry, which often has the wrong one for JavaScript modules.
mimetypes.add_type("text/javascript", ".js")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.storage.purge_leftovers()
    listener = asyncio.create_task(app.state.changes.listen())
    yield
    listener.cancel()
    await asyncio.gather(listener, return_exceptions=True)
    await app.state.live.shutdown()
    await app.state.engine.dispose()


class DashboardFiles(StaticFiles):
    """The built dashboard. Files under _next/static/ have content hashes in their names and may be
    cached for good; every other file must be checked again, or a browser (or the desktop app) can
    keep running an old page or audio worklet after a rebuild."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        immutable = path.replace("\\", "/").startswith("_next/static/")
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if immutable else "no-cache"
        )
        return response


def add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(MeetingNotFoundError)
    async def not_found(request: Request, error: MeetingNotFoundError) -> JSONResponse:
        return JSONResponse({"detail": "Not found."}, 404)

    @app.exception_handler(MeetingConflictError)
    async def conflict(request: Request, error: MeetingConflictError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 409)

    @app.exception_handler(UploadTooLargeError)
    async def too_large(request: Request, error: UploadTooLargeError) -> JSONResponse:
        return JSONResponse({"detail": "The file is too large."}, 413)

    @app.exception_handler(InvalidAudioError)
    async def invalid_audio(request: Request, error: InvalidAudioError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 422)

    @app.exception_handler(ClientDisconnect)
    async def client_left(request: Request, error: ClientDisconnect) -> Response:
        logger.info("client disconnected", extra={"path": request.url.path})
        return Response(status_code=400)

    @app.exception_handler(InterfaceError)
    @app.exception_handler(OperationalError)
    @app.exception_handler(ConnectionError)
    async def database_unavailable(request: Request, error: Exception) -> JSONResponse:
        logger.error("database error", exc_info=error)
        return JSONResponse({"detail": "The database is unavailable."}, 503)


def create_app(
    settings: Settings | None = None,
    load_transcriber: Callable[[], Transcriber] | None = None,
    create_vad: Callable[[], VoiceActivityDetector] = SileroVad,
    generator: TextGenerator | None = None,
) -> FastAPI:
    settings = settings or Settings()
    configure_logging()
    app = FastAPI(title="Vinxa Device", lifespan=lifespan)
    engine = create_async_engine(settings.database_url.get_secret_value(), pool_pre_ping=True)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessions = sessions = async_sessionmaker(engine, expire_on_commit=False)
    cipher = load_cipher(settings.audio_encryption, settings.audio_key_file)
    app.state.storage = storage = AudioStorage(settings.storage_dir, cipher)
    app.state.changes = MeetingChanges(settings.database_url.get_secret_value())

    def make_service(session: AsyncSession) -> MeetingService:
        return MeetingService(
            session, storage, settings.max_upload_bytes, settings.max_duration_seconds
        )

    def load_whisper() -> Transcriber:
        return WhisperTranscriber(
            settings.models_dir / settings.live_model,
            settings.live_device,
            settings.live_compute_type,
        )

    app.state.make_service = make_service
    app.state.questions = MeetingQuestions(sessions, generator or notes_generator(settings))
    app.state.live = live = LiveRecordings(
        sessions,
        storage,
        app.state.changes,
        SharedTranscriber(
            load_transcriber or load_whisper, settings.live_beam_size, tuple(settings.languages)
        ),
        create_vad,
        make_service,
        settings.max_live_sessions,
        settings.max_duration_seconds * SAMPLE_RATE,
    )

    async def stop_recording(meeting_id: UUID) -> MeetingOut:
        await live.stop(meeting_id)
        async with sessions() as session:
            return await make_service(session).stop(meeting_id)

    app.state.stop_recording = stop_recording
    token = settings.hubspot_token
    app.state.crm = HubSpotClient(token.get_secret_value(), settings.hubspot_url) if token else None

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type"],
    )
    app.add_middleware(security.OriginMiddleware, allowed_origins=settings.allowed_origins)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    add_error_handlers(app)
    app.include_router(security.router)
    app.include_router(meetings.router)
    app.include_router(vocabulary.router)
    app.include_router(crm.router)
    app.include_router(websocket.router)
    app.mount("/live", StaticFiles(directory=STATIC))

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        return {"status": "ok"}

    # Last, so every API route above wins. Built by `uv run python scripts/dashboard.py build`.
    if (settings.dashboard_dir / "index.html").is_file():
        app.mount("/", DashboardFiles(directory=settings.dashboard_dir, html=True))
    return app
