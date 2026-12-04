"""Final processing worker: uv run python -m apps.worker"""

import asyncio
import contextlib

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from apps.log import configure_logging
from services.audio.source import SAMPLE_RATE
from services.audio.storage import AudioStorage
from services.audio.vault import load_cipher
from services.diarization.engine import Diarizer
from services.intelligence.ollama import notes_generator
from services.meetings.service import MeetingService
from services.meetings.worker import Worker
from services.transcription.engine import AsrOptions, Transcriber
from services.transcription.whisper import WhisperTranscriber
from services.vad.silero import SileroVad
from shared.settings import Settings


async def main(settings: Settings) -> None:
    engine = create_async_engine(settings.database_url.get_secret_value(), pool_pre_ping=True)
    storage = AudioStorage(
        settings.storage_dir, load_cipher(settings.audio_encryption, settings.audio_key_file)
    )

    def make_service(session: AsyncSession) -> MeetingService:
        return MeetingService(
            session, storage, settings.max_upload_bytes, settings.max_duration_seconds
        )

    def load() -> Transcriber:
        return WhisperTranscriber(
            settings.models_dir / settings.final_model,
            settings.final_device,
            settings.final_compute_type,
        )

    def load_diarizer() -> Diarizer:
        from services.diarization.pyannote import PyannoteDiarizer

        return PyannoteDiarizer(
            settings.models_dir / "diarization",
            settings.diarization_device,
            settings.diarization_batch_size,
        )

    worker = Worker(
        async_sessionmaker(engine, expire_on_commit=False),
        make_service,
        load,
        SileroVad(),
        AsrOptions(
            beam_size=settings.final_beam_size,
            skip_silence=True,
            languages=tuple(settings.languages),
            relisten_below=settings.final_relisten_below,
        ),
        {
            "model": settings.final_model,
            "device": settings.final_device,
            "compute_type": settings.final_compute_type,
            "beam_size": settings.final_beam_size,
            "aligner": "whisper",
            "diarization": "pyannote/speaker-diarization-community-1"
            if settings.diarization
            else None,
        },
        settings.max_duration_seconds * SAMPLE_RATE,
        load_diarizer if settings.diarization else None,
        notes_generator(settings),
    )
    try:
        await worker.run()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    configure_logging()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main(Settings()))
