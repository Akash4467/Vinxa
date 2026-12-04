import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal
from uuid import UUID

import numpy as np
from numpy.typing import NDArray
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.audio.recording import HEADER_SIZE, RecordingWriter
from services.audio.source import BYTES_PER_SAMPLE, SAMPLE_RATE, WAV, AudioChunk
from services.audio.storage import AudioStorage
from services.meetings.models import IntervalKind, MeetingStatus
from services.meetings.notifications import MeetingChanges
from services.meetings.service import (
    MeetingConflictError,
    MeetingNotFoundError,
    MeetingService,
    to_ms,
)
from services.meetings.transcripts import TranscriptStore
from services.transcription.engine import (
    AsrOptions,
    AsrSegment,
    ModelUnavailableError,
    Transcriber,
)
from services.transcription.live import Decoded, LiveQueue, to_live_segment
from services.transcription.segmenter import (
    LiveSegmenter,
    Pause,
    SegmenterConfig,
    SegmenterOutput,
    Utterance,
)
from services.vad.silero import VoiceActivityDetector

logger = logging.getLogger(__name__)

RETRY_SECONDS = 1.0
REPLAY_SAMPLES = 10 * SAMPLE_RATE


def is_connection_error(error: BaseException) -> bool:
    """True for database failures that are worth retrying."""
    if isinstance(error, DBAPIError):
        # asyncpg's errors arrive as plain DBAPIError; the SQLSTATE says what happened. Class 08 is
        # a lost connection, 57P the server starting up or shutting down.
        sqlstate = getattr(error.orig, "sqlstate", None) or ""
        return (
            error.connection_invalidated
            or isinstance(error, OperationalError | InterfaceError)
            or sqlstate.startswith(("08", "57P"))
        )
    return isinstance(error, OSError)


class RecordingFinishedError(Exception):
    pass


class SharedTranscriber:
    """One model on one thread, loaded on first use and shared by live recordings."""

    def __init__(
        self, load: Callable[[], Transcriber], beam_size: int, languages: tuple[str, ...] = ()
    ) -> None:
        self._load = load
        self._beam_size = beam_size
        self._languages = languages
        self._model: Transcriber | None = None
        self._thread = ThreadPoolExecutor(1, "live-asr")

    async def transcribe(self, pcm: NDArray[np.int16], language: str | None) -> list[AsrSegment]:
        options = AsrOptions(language, self._beam_size, languages=self._languages)
        return await asyncio.get_running_loop().run_in_executor(
            self._thread, self._run, pcm, options
        )

    def _run(self, pcm: NDArray[np.int16], options: AsrOptions) -> list[AsrSegment]:
        if self._model is None:
            self._model = self._load()
        return self._model.transcribe(pcm, options)

    def close(self) -> None:
        self._thread.shutdown(wait=False, cancel_futures=True)


@dataclass(frozen=True, slots=True)
class Silence:
    start: int
    end: int
    kind: IntervalKind


@dataclass(frozen=True, slots=True)
class TranscriptionState:
    state: Literal["starting", "ok", "unavailable", "error"]
    detail: str | None = None


class LiveRecording:
    """One meeting being recorded: writes audio first, then transcribes in the background.

    Nothing in transcription or the database can interrupt writing audio.
    """

    def __init__(
        self,
        meeting_id: UUID,
        language: str | None,
        writer: RecordingWriter,
        segmenter: LiveSegmenter,
        transcriber: SharedTranscriber,
        sessions: async_sessionmaker[AsyncSession],
        changes: MeetingChanges,
        open_sources: Callable[[], RecordingWriter] | None = None,
    ) -> None:
        """`open_sources` opens the two-track file the first time a chunk carries both sources."""
        self.meeting_id = meeting_id
        self.owner: object | None = None
        self.transcription = TranscriptionState("starting")
        self._language = language
        self._writer = writer
        self._open_sources = open_sources
        self._sources: RecordingWriter | None = None
        self._segmenter: LiveSegmenter | None = segmenter
        self._transcriber = transcriber
        self._sessions = sessions
        self._changes = changes
        self._queue: LiveQueue[Silence] = LiveQueue()
        self._previous: Decoded | None = None
        self._finished = False
        self._lock = asyncio.Lock()
        self.worker = asyncio.create_task(self._work())

    @property
    def next_offset(self) -> int:
        return self._writer.samples

    @property
    def lag_ms(self) -> int:
        return self._queue.lag_ms

    async def accept(self, chunk: AudioChunk) -> int:
        """Store a chunk and return the next expected sample offset."""
        async with self._lock:
            if self._finished:
                raise RecordingFinishedError
            for output in await asyncio.to_thread(self._store, chunk):
                self._queue.put(output)
            return self._writer.samples

    async def replay(self, start: int) -> None:
        """Transcribe audio stored before a restart that has no finished segment yet.

        shortcut: zero-filled ranges inside it are seen as pauses; pass the stored intervals here
        if that matters for live display. The final pass is unaffected.
        """
        async with self._lock:
            for position in range(start, self._writer.samples, REPLAY_SAMPLES):
                pcm = await asyncio.to_thread(self._writer.read, position, REPLAY_SAMPLES)
                for output in await asyncio.to_thread(self._segment, pcm):
                    self._queue.put(output)

    async def finish(self) -> None:
        """Stop accepting audio. Queued speech is still transcribed by `worker`."""
        async with self._lock:
            if self._segmenter:
                for output in self._segmenter.flush():
                    self._queue.put(_queued(output))
            self._finished = True
            self._writer.close()
            if self._sources:
                self._sources.close()
            self._queue.close()

    def _store(self, chunk: AudioChunk) -> list[Utterance | Silence]:
        before = self._writer.samples
        filled = self._writer.write(chunk)
        if chunk.sources is not None:
            self._store_sources(chunk.sample_offset, chunk.sources)
        outputs: list[Utterance | Silence] = []
        if filled:
            kind = IntervalKind(filled.skip_kind or IntervalKind.GAP)
            if self._segmenter:
                outputs += map(_queued, self._segmenter.jump_to(filled.end_sample))
            outputs.append(Silence(filled.start_sample, filled.end_sample, kind))
            before = filled.end_sample
        new = chunk.pcm[(before - chunk.sample_offset) * BYTES_PER_SAMPLE :]
        return outputs + (self._segment(new) if self._writer.samples > before else [])

    def _store_sources(self, offset: int, stereo: bytes) -> None:
        if self._open_sources is None:
            return
        try:
            if self._sources is None:
                self._sources = self._open_sources()
            self._sources.write(AudioChunk(offset, stereo))
        except Exception:  # the mixed recording is what counts; the separate tracks are extra
            logger.exception(
                "writing separate tracks failed", extra={"meeting_id": self.meeting_id}
            )
            if self._sources:
                self._sources.close()
            self._sources, self._open_sources = None, None

    def _segment(self, pcm: bytes) -> list[Utterance | Silence]:
        if self._segmenter is None:
            return []
        try:
            return [_queued(o) for o in self._segmenter.feed(np.frombuffer(pcm, np.int16))]
        except Exception:  # recording must go on; the final pass still covers this audio
            logger.exception("voice detection failed", extra={"meeting_id": self.meeting_id})
            self._segmenter = None
            self._set_state(TranscriptionState("error", "Voice detection failed."))
            return []

    async def _work(self) -> None:
        while (item := await self._queue.get()) is not None:
            if isinstance(item, Utterance):
                await self._transcribe(item)
            else:
                await self._save_silence(item)

    async def _save_silence(self, item: Silence) -> None:
        async def save(store: TranscriptStore) -> None:
            await store.save_silence(self.meeting_id, to_ms(item.start), to_ms(item.end), item.kind)

        await self._save(save, must_succeed=True)

    async def _transcribe(self, utterance: Utterance) -> None:
        if self.transcription.state == "unavailable":
            return
        began = time.monotonic()
        try:
            results = await self._transcriber.transcribe(utterance.pcm, self._language)
        except ModelUnavailableError as error:
            logger.error("live transcription unavailable", extra={"reason": str(error)})
            self._set_state(TranscriptionState("unavailable", str(error)))
            return
        except Exception:  # recording must go on; the final pass still covers this audio
            logger.exception("live transcription failed", extra={"meeting_id": self.meeting_id})
            self._set_state(TranscriptionState("error", "Live transcription failed."))
            return
        logger.info(
            "utterance transcribed",
            extra={
                "meeting_id": self.meeting_id,
                "seq": utterance.seq,
                "final": utterance.final,
                "audio_ms": to_ms(len(utterance.pcm)),
                "decode_ms": round((time.monotonic() - began) * 1000),
                "lag_ms": self.lag_ms,
            },
        )
        segment = to_live_segment(utterance, results, self._previous)
        if utterance.final:
            self._previous = (utterance, results)

        async def save(store: TranscriptStore) -> None:
            await store.save_live(self.meeting_id, segment)

        await self._save(save, must_succeed=utterance.final)
        if self._segmenter:
            self._set_state(TranscriptionState("ok"))

    async def _save(
        self, save: Callable[[TranscriptStore], Awaitable[Any]], must_succeed: bool
    ) -> None:
        while True:
            try:
                async with self._sessions() as session:
                    await save(TranscriptStore(session))
                return
            except MeetingNotFoundError:
                return  # deleted while its last words were being transcribed
            except Exception as error:
                if not is_connection_error(error):
                    logger.exception("saving failed", extra={"meeting_id": self.meeting_id})
                    self._set_state(TranscriptionState("error", "A transcript part was not saved."))
                    return
                logger.warning("database unavailable", extra={"meeting_id": self.meeting_id})
                if not must_succeed:
                    return
            await asyncio.sleep(RETRY_SECONDS)

    def _set_state(self, state: TranscriptionState) -> None:
        if state != self.transcription:
            self.transcription = state
            self._changes.wake(self.meeting_id)


def _queued(output: SegmenterOutput) -> Utterance | Silence:
    if isinstance(output, Pause):
        return Silence(output.start, output.end, IntervalKind.PAUSE)
    return output


class LiveRecordings:
    """The recordings in progress in this process."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        storage: AudioStorage,
        changes: MeetingChanges,
        transcriber: SharedTranscriber,
        create_vad: Callable[[], VoiceActivityDetector],
        make_service: Callable[[AsyncSession], MeetingService],
        max_sessions: int,
        max_samples: int,
        config: SegmenterConfig | None = None,
    ) -> None:
        self._sessions = sessions
        self._storage = storage
        self._changes = changes
        self._transcriber = transcriber
        self._create_vad = create_vad
        self._make_service = make_service
        self._max_sessions = max_sessions
        self._max_samples = max_samples
        self._config = config or SegmenterConfig()
        self._active: dict[UUID, LiveRecording] = {}
        self._finishing: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()

    def get(self, meeting_id: UUID) -> LiveRecording | None:
        return self._active.get(meeting_id)

    async def next_offset(self, meeting_id: UUID) -> int:
        if recording := self._active.get(meeting_id):
            return recording.next_offset
        path = self._storage.original(meeting_id, WAV.extension)
        if not await asyncio.to_thread(path.exists):
            return 0
        size = (await asyncio.to_thread(path.stat)).st_size
        return max(0, size - HEADER_SIZE) // BYTES_PER_SAMPLE

    async def open(self, meeting_id: UUID) -> LiveRecording:
        """Start recording, or continue one that is in progress or was interrupted."""
        async with self._lock:
            if recording := self._active.get(meeting_id):
                return recording
            if len(self._active) >= self._max_sessions:
                raise MeetingConflictError("Another meeting is being recorded. Stop it first.")
            async with self._sessions() as session:
                service = self._make_service(session)
                meeting = await service.detail(meeting_id)
                if meeting.status == MeetingStatus.CREATED:
                    await service.start_recording(meeting_id)
                elif meeting.status != MeetingStatus.RECORDING:
                    raise MeetingConflictError("This meeting has already ended.")
                first_seq, end_ms = await TranscriptStore(session).live_position(meeting_id)
            path = self._storage.original(meeting_id, WAV.extension)
            writer = await asyncio.to_thread(
                RecordingWriter, path, self._max_samples, self._storage.open
            )
            start = min(end_ms * SAMPLE_RATE // 1000, writer.samples)
            try:
                vad = await asyncio.to_thread(self._create_vad)
            except BaseException:
                writer.close()
                raise
            recording = LiveRecording(
                meeting_id,
                meeting.language,
                writer,
                LiveSegmenter(vad, self._config, start, first_seq),
                self._transcriber,
                self._sessions,
                self._changes,
                partial(
                    RecordingWriter,
                    self._storage.sources(meeting_id),
                    self._max_samples,
                    self._storage.open,
                    channels=2,
                ),
            )
            await recording.replay(start)
            self._active[meeting_id] = recording
            return recording

    async def stop(self, meeting_id: UUID) -> None:
        """Close the audio file. Speech still queued is transcribed in the background."""
        async with self._lock:
            if recording := self._active.pop(meeting_id, None):
                await recording.finish()
                self._finishing.add(recording.worker)
                recording.worker.add_done_callback(self._finishing.discard)

    async def shutdown(self) -> None:
        workers = [*self._finishing]
        for meeting_id in list(self._active):
            recording = self._active.pop(meeting_id)
            await recording.finish()
            workers.append(recording.worker)
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        self._transcriber.close()
