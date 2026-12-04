"""Live recording over a real server and real WebSockets. Only the AI models are replaced."""

import asyncio
import io
import json
import wave
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import numpy as np
import pytest
import uvicorn
from fastapi import FastAPI
from numpy.typing import NDArray
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from apps.api.main import create_app
from services.meetings.jobs import JobQueue
from services.meetings.models import (
    JobKind,
    SilenceInterval,
    TranscriptSegment,
    TranscriptWord,
)
from services.meetings.transcripts import TranscriptStore
from services.meetings.worker import Worker
from services.transcription.engine import AsrOptions, AsrSegment, ModelUnavailableError
from services.transcription.live import LiveSegment, LiveWord
from shared.protocols.frames import AudioFrame, FrameFlags
from shared.settings import Settings
from tests.fakes import LengthTranscriber, LoudnessVad

RATE = 16000
CHUNK = 1600
NO_FLAGS = FrameFlags(0)


def speech(seconds: float) -> bytes:
    return np.full(int(seconds * RATE), 10_000, np.int16).tobytes()


def silence(seconds: float) -> bytes:
    return bytes(int(seconds * RATE) * 2)


class Server:
    def __init__(self, app: FastAPI) -> None:
        config = uvicorn.Config(app, port=0, log_config=None, lifespan="on")
        self._server = uvicorn.Server(config)
        self.app = app

    async def __aenter__(self) -> "Server":
        self._task = asyncio.create_task(self._server.serve())
        while not self._server.started:  # noqa: ASYNC110 (uvicorn offers no event)
            await asyncio.sleep(0.01)
        port = self._server.servers[0].sockets[0].getsockname()[1]
        self.host = f"127.0.0.1:{port}"
        self.http = httpx.AsyncClient(base_url=f"http://{self.host}")
        return self

    async def __aexit__(self, *error: object) -> None:
        await self.http.aclose()
        self._server.should_exit = True
        await self._task

    async def create(self, **body: Any) -> str:
        response = await self.http.post("/api/meetings", json={"title": "Live", **body})
        return str(response.json()["id"])

    async def transcript(self, meeting_id: str, after: int = 0) -> Any:
        url = f"/api/meetings/{meeting_id}/transcript"
        return (await self.http.get(url, params={"after_revision": after})).json()

    async def meeting(self, meeting_id: str) -> Any:
        return (await self.http.get(f"/api/meetings/{meeting_id}")).json()

    @asynccontextmanager
    async def client(self, meeting_id: str, after: int = 0) -> AsyncIterator["Client"]:
        url = f"ws://{self.host}/ws/meetings/{meeting_id}?after={after}"
        async with connect(url) as socket:
            yield Client(socket)


class Client:
    def __init__(self, socket: ClientConnection) -> None:
        self.socket = socket
        self.events: list[Any] = []
        self.position = 0
        self._sequence = 0

    async def command(self, name: str) -> None:
        await self.socket.send(json.dumps({"type": name}))

    async def start(self) -> None:
        await self.command("recording.start")
        ack = await self.wait("audio.ack")
        self.position = ack["payload"]["next_sample_offset"]

    async def send(self, pcm: bytes, flags: FrameFlags = NO_FLAGS) -> None:
        for start in range(0, len(pcm), CHUNK * 2):
            await self.send_at(self.position, pcm[start : start + CHUNK * 2], flags)
            flags = NO_FLAGS

    async def send_sources(self, mic: bytes, computer: bytes) -> None:
        """Two-channel frames, as the desktop app sends them: microphone left, computer right."""
        left, right = np.frombuffer(mic, np.int16), np.frombuffer(computer, np.int16)
        stereo = np.column_stack([left, right]).astype("<i2").tobytes()
        for start in range(0, len(stereo), CHUNK * 4):
            pcm = stereo[start : start + CHUNK * 4]
            self._sequence += 1
            frame = AudioFrame(self._sequence, self.position, pcm, channels=2)
            await self.socket.send(frame.pack())
            self.position += len(pcm) // 4

    async def send_at(self, offset: int, pcm: bytes, flags: FrameFlags = NO_FLAGS) -> None:
        self._sequence += 1
        await self.socket.send(AudioFrame(self._sequence, offset, pcm, flags).pack())
        self.position = offset + len(pcm) // 2

    async def next(self) -> Any:
        event = json.loads(await asyncio.wait_for(self.socket.recv(), 10))
        self.events.append(event)
        return event

    async def wait(self, kind: str, **payload: Any) -> Any:
        while True:
            event = await self.next()
            if event["type"] == kind and payload.items() <= event["payload"].items():
                return event

    async def acked(self) -> None:
        """Wait until the server has stored everything sent."""
        await self.wait("audio.ack", next_sample_offset=self.position)

    def of(self, *kinds: str) -> list[Any]:
        return [event for event in self.events if event["type"] in kinds]


def merge(events: list[Any]) -> dict[str, Any]:
    """What the dashboard does: by id, highest revision wins."""
    merged: dict[str, Any] = {}
    for event in events:
        segment = event["payload"]
        if segment["id"] not in merged or segment["revision"] > merged[segment["id"]]["revision"]:
            merged[segment["id"]] = segment
    return merged


@pytest.fixture
def transcriber() -> LengthTranscriber:
    return LengthTranscriber()


def stored_pcm(app: FastAPI, meeting_id: str) -> bytes:
    """The recording's samples as stored, decrypted through the app's storage."""
    path = app.state.storage.original(UUID(meeting_id), "wav")
    with app.state.storage.open(path, "rb") as file:
        data: bytes = file.read()
    assert not path.read_bytes().startswith(b"RIFF")  # encrypted on disk
    return data[44:]


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        storage_dir=tmp_path / "storage",
        audio_key_file=tmp_path / "audio.key",  # encryption on, with a key of this test's own
        max_duration_seconds=60,
        access_token=None,  # whatever .env says; tests that need one set it
    )


@pytest.fixture
def make_app(settings: Settings, transcriber: LengthTranscriber, engine: AsyncEngine) -> Any:
    def make(**overrides: Any) -> FastAPI:
        return create_app(settings.model_copy(update=overrides), lambda: transcriber, LoudnessVad)

    return make


@pytest.fixture
async def server(make_app: Any) -> AsyncIterator[Server]:
    async with Server(make_app()) as server:
        yield server


class TestLiveTranscript:
    async def test_segments_appear_while_speaking_and_are_saved(
        self, server: Server, session: AsyncSession
    ) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(speech(2.5))
            partial = await client.wait("transcript.partial")
            assert partial["payload"]["status"] == "provisional"
            assert partial["payload"]["asr_text"]
            stored = await session.scalar(select(TranscriptSegment))
            assert stored is not None and str(stored.id) == partial["payload"]["id"]

            await client.send(silence(1))
            final = await client.wait("transcript.final")
            await client.send(speech(1) + silence(1))
            await client.wait("transcript.final", seq=1)

        assert final["payload"]["id"] == partial["payload"]["id"]
        assert final["payload"]["status"] == "final"
        saved = await server.transcript(meeting_id)
        assert merge(client.of("transcript.partial", "transcript.final")) == {
            segment["id"]: segment for segment in saved["segments"]
        }
        assert [segment["seq"] for segment in saved["segments"]] == [0, 1]
        words = (await session.scalars(select(TranscriptWord))).all()
        assert {word.segment_id for word in words} == {UUID(s["id"]) for s in saved["segments"]}

    async def test_event_envelope(self, server: Server) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(speech(1) + silence(1))
            event = await client.wait("transcript.final")
        assert set(event) == {"v", "type", "session_id", "seq", "ts", "payload", "error"}
        assert (event["v"], event["session_id"]) == (1, meeting_id)
        assert event["seq"] == event["payload"]["revision"]

    async def test_audio_is_stored_exactly_and_pauses_are_kept(
        self, server: Server, session: AsyncSession
    ) -> None:
        meeting_id = await server.create()
        audio = silence(1) + speech(1.2) + silence(2) + speech(1) + silence(0.7)
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(audio)
            await client.command("recording.stop")
            await client.wait("processing.started")
        path = server.app.state.storage.original(UUID(meeting_id), "wav")
        with server.app.state.storage.open(path, "rb") as stored, wave.open(stored) as file:
            assert file.readframes(file.getnframes()) == audio  # a valid WAV once decrypted
        meeting = await server.meeting(meeting_id)
        assert (meeting["status"], meeting["duration_ms"]) == ("processing", 5900)

        await settle(server, meeting_id, finals=2)
        silences = (await server.transcript(meeting_id))["silences"]
        assert {item["kind"] for item in silences} == {"pause"}
        longest = max(silences, key=lambda item: item["end_ms"] - item["start_ms"])
        assert longest["start_ms"] == pytest.approx(2200, abs=40)
        assert longest["end_ms"] == pytest.approx(4200, abs=40)

    async def test_last_words_are_transcribed_after_stop(
        self, server: Server, transcriber: LengthTranscriber
    ) -> None:
        meeting_id = await server.create()
        transcriber.allowed.clear()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(speech(1.5))
            await client.command("recording.stop")
            await client.wait("recording.stopped")
            transcriber.allowed.set()
            final = await client.wait("transcript.final")
        assert final["payload"]["asr_text"] == "w0 w1 w2"

    async def test_language_is_passed_through(
        self, server: Server, transcriber: LengthTranscriber
    ) -> None:
        meeting_id = await server.create(language="hi")
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(speech(1) + silence(1))
            await client.wait("transcript.final")
        assert transcriber.languages == {"hi"}

    async def test_second_viewer_sees_the_same_transcript(self, server: Server) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as speaker, server.client(meeting_id) as viewer:
            await viewer.wait("connection.status")  # else it may first see the meeting recording
            await speaker.start()
            await speaker.send(speech(1) + silence(1))
            seen = await viewer.wait("transcript.final")
            sent = await speaker.wait("transcript.final")
        assert seen["payload"] == sent["payload"]
        assert viewer.of("recording.started")


async def settle(server: Server, meeting_id: str, finals: int) -> Any:
    for _ in range(100):
        transcript = await server.transcript(meeting_id)
        if sum(s["status"] == "final" for s in transcript["segments"]) >= finals:
            return transcript
        await asyncio.sleep(0.05)
    raise AssertionError(f"never reached {finals} final segments: {transcript}")


class TestReconnect:
    async def test_dropped_connection_loses_and_duplicates_nothing(self, server: Server) -> None:
        meeting_id = await server.create()
        audio = (speech(1.5) + silence(0.8)) * 3
        async with server.client(meeting_id) as first:
            await first.start()
            await first.send(audio[: 2 * RATE * 3])
            await first.wait("transcript.final", seq=0)
            first.socket.transport.abort()
        revision = max(e["seq"] for e in first.of("transcript.partial", "transcript.final"))

        async with server.client(meeting_id, after=revision) as second:
            await second.start()
            resume = max(0, second.position - RATE)  # resend a second the server already has
            second.position = resume
            await second.send(audio[resume * 2 :])
            await second.wait("transcript.final", seq=2)
            await second.command("recording.stop")
            await second.wait("processing.started")

        transcript = await settle(server, meeting_id, finals=3)
        assert [s["seq"] for s in transcript["segments"]] == [0, 1, 2]
        events = first.of("transcript.partial", "transcript.final")
        events += second.of("transcript.partial", "transcript.final")
        assert merge(events) == {s["id"]: s for s in transcript["segments"]}
        assert stored_pcm(server.app, meeting_id) == audio

    async def test_missed_updates_are_delivered_on_reconnect(self, server: Server) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as speaker:
            await speaker.start()
            async with server.client(meeting_id) as viewer:
                await speaker.send(speech(1) + silence(1))
                seen = await viewer.wait("transcript.final", seq=0)
            await speaker.send(speech(1) + silence(1) + speech(1) + silence(1))
            await settle(server, meeting_id, finals=3)
            async with server.client(meeting_id, after=seen["seq"]) as viewer:
                await viewer.wait("transcript.final", seq=2)
                missed = [e["payload"]["seq"] for e in viewer.of("transcript.final")]
        assert missed == [1, 2]

    async def test_refresh_returns_saved_transcript_and_position(self, server: Server) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(speech(1) + silence(1))
            await client.wait("transcript.final")
        async with server.client(meeting_id) as refreshed:
            status = await refreshed.wait("connection.status")
            final = await refreshed.wait("transcript.final")
        assert status["payload"]["meeting_status"] == "recording"
        assert status["payload"]["next_sample_offset"] == 2 * RATE
        assert status["payload"]["elapsed_samples"] > 0
        assert [final["payload"]] == (await server.transcript(meeting_id))["segments"]

    async def test_server_restart_continues_the_same_recording(
        self, make_app: Any, session: AsyncSession
    ) -> None:
        audio = speech(1.5) + silence(0.8) + speech(4) + silence(1)
        split = 2 * RATE * 4  # inside the second utterance
        async with Server(make_app()) as server:
            meeting_id = await server.create()
            async with server.client(meeting_id) as client:
                await client.start()
                await client.send(audio[:split])
                await client.wait("transcript.partial", seq=1)

        async with Server(make_app()) as server:
            async with server.client(meeting_id) as client:
                await client.start()
                assert client.position == split // 2
                await client.send(audio[split:])
                await client.command("recording.stop")
                await client.wait("processing.started")
            transcript = await settle(server, meeting_id, finals=2)
        assert stored_pcm(server.app, meeting_id) == audio
        assert [(s["seq"], s["status"]) for s in transcript["segments"]][0] == (0, "final")
        last = transcript["segments"][-1]
        assert last["start_ms"] <= 2300
        assert last["end_ms"] == pytest.approx(6500, abs=100)
        assert all(s["status"] == "final" for s in transcript["segments"])

    async def test_newer_connection_takes_over_audio(self, server: Server) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as old, server.client(meeting_id) as new:
            await old.start()
            await old.send(speech(0.5))
            await old.acked()
            await new.start()
            assert new.position == RATE // 2
            await new.send(speech(0.5))
            await new.acked()
            await old.send(speech(0.5))
            with pytest.raises(ConnectionClosed) as closed:
                while True:
                    await old.next()
        assert closed.value.rcvd is not None and closed.value.rcvd.code == 4409

    async def test_stop_again_after_reconnect_is_harmless(self, server: Server) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(speech(1))
            await client.command("recording.stop")
            await client.wait("processing.started")
        async with server.client(meeting_id) as client:
            await client.command("recording.stop")
            await client.command("recording.start")
            error = await client.wait("error")
        assert error["error"]["code"] == "conflict"
        assert len((await server.meeting(meeting_id))["jobs"]) == 1


class TestMissingAudio:
    @pytest.mark.parametrize(
        ("flags", "kind"),
        [
            (FrameFlags(0), "gap"),
            (FrameFlags.USER_PAUSE, "user_pause"),
            (FrameFlags.DEVICE_SKIP, "device_skip"),
        ],
    )
    async def test_missing_range_is_marked_with_its_reason(
        self, server: Server, flags: FrameFlags, kind: str
    ) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(speech(1))
            client.position = 5 * RATE
            await client.send(speech(1), flags)
            await client.command("recording.stop")
            await client.wait("processing.started")
        transcript = await settle(server, meeting_id, finals=2)
        assert transcript["silences"] == [{"start_ms": 1000, "end_ms": 5000, "kind": kind}]
        assert transcript["segments"][1]["start_ms"] == 5000

    async def test_duplicate_chunks_do_not_duplicate_anything(
        self, server: Server, session: AsyncSession
    ) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            pcm = speech(1) + silence(1)
            for start in range(0, len(pcm), CHUNK * 2):
                for _ in range(3):
                    await client.send_at(start // 2, pcm[start : start + CHUNK * 2])
            await client.wait("transcript.final")
            await client.command("recording.stop")
            await client.wait("processing.started")
        assert (await server.meeting(meeting_id))["duration_ms"] == 2000
        assert len((await session.scalars(select(TranscriptSegment))).all()) == 1

    async def test_small_gap_and_overlapping_chunks_keep_the_timeline(self, server: Server) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            for offset in range(0, RATE, CHUNK // 2):  # every chunk repeats half of the previous
                await client.send_at(offset, speech(0.1))
            client.position += 400  # shorter than one chunk
            await client.send(speech(1))
            end_ms = client.position * 1000 // RATE
            await client.command("recording.stop")
            await client.wait("processing.started")
        transcript = await settle(server, meeting_id, finals=2)
        first, second = transcript["segments"]
        assert (first["start_ms"], first["end_ms"]) == (0, 1050)
        assert (second["start_ms"], second["end_ms"]) == (1075, end_ms)

    async def test_far_offset_is_refused_and_ends_the_recording(self, server: Server) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(speech(1))
            await client.send_at(2**50, speech(0.1))
            error = await client.wait("error")
            await client.wait("recording.stopped")
        assert error["error"]["code"] == "recording_limit"
        assert (await server.meeting(meeting_id))["duration_ms"] == 1000


class TestFailures:
    async def test_recording_continues_when_the_model_is_missing(self, make_app: Any) -> None:
        def missing() -> Any:
            raise ModelUnavailableError("Speech model 'base' is not installed.")

        app = make_app()
        app.state.live._transcriber._load = missing
        async with Server(app) as server:
            meeting_id = await server.create()
            async with server.client(meeting_id) as client:
                await client.start()
                await client.send(speech(2) + silence(1))
                while True:
                    status = await client.wait("connection.status")
                    if status["payload"]["transcription"]["state"] == "unavailable":
                        break
                await client.send(speech(1))
                await client.acked()
                await client.command("recording.stop")
                await client.wait("processing.started")
            assert "not installed" in status["payload"]["transcription"]["detail"]
            assert (await server.meeting(meeting_id))["duration_ms"] == 4000

    async def test_one_failed_utterance_does_not_stop_the_rest(
        self, server: Server, transcriber: LengthTranscriber, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Failure is chosen by loudness, not by time, so every decode of the first utterance
        fails however the server interleaves them with the test."""
        succeed = transcriber.transcribe

        def fail_when_loud(pcm: NDArray[np.int16], options: AsrOptions) -> list[AsrSegment]:
            if pcm.max() > 10_000:
                raise RuntimeError("secret internal path")
            return succeed(pcm, options)

        monkeypatch.setattr(transcriber, "transcribe", fail_when_loud)
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            loud = np.full(int(0.9 * RATE), 12_000, np.int16).tobytes()
            await client.send(loud + silence(1))
            while True:
                status = await client.wait("connection.status")
                if status["payload"]["transcription"]["state"] == "error":
                    break
            await client.send(speech(1) + silence(1))
            final = await client.wait("transcript.final")
        assert final["payload"]["seq"] == 1
        assert "secret" not in json.dumps(client.events)

    async def test_recording_continues_when_voice_detection_fails(
        self, server: Server, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()

            def fail(self: LoudnessVad, pcm: Any) -> list[float]:
                raise RuntimeError("broken")

            monkeypatch.setattr(LoudnessVad, "probabilities", fail)
            await client.send(speech(1))
            await client.acked()
            await client.command("recording.stop")
            await client.wait("processing.started")
        assert (await server.meeting(meeting_id))["duration_ms"] == 1000

    async def test_lost_database_connections_lose_no_transcript(
        self, server: Server, engine: AsyncEngine
    ) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            for _ in range(3):
                async with engine.begin() as admin:
                    await admin.execute(
                        text(
                            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                            "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                        )
                    )
                await client.send(speech(1) + silence(1))
            await settle(server, meeting_id, finals=3)
            await client.wait("transcript.final", seq=2)

    async def test_slow_model_drops_partials_but_no_finals(
        self, server: Server, transcriber: LengthTranscriber
    ) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            transcriber.allowed.clear()
            await client.send((speech(3) + silence(1)) * 5)
            await client.acked()
            assert server.app.state.live.get(UUID(meeting_id)).lag_ms > 0
            transcriber.allowed.set()
            await client.wait("transcript.final", seq=4)
        assert [e["payload"]["seq"] for e in client.of("transcript.final")] == [0, 1, 2, 3, 4]
        assert transcriber.calls < 12

    async def test_only_one_meeting_records_at_a_time(self, server: Server) -> None:
        first, second = await server.create(), await server.create()
        async with server.client(first) as one, server.client(second) as two:
            await one.start()
            await two.command("recording.start")
            error = await two.wait("error")
            assert error["error"]["code"] == "conflict"
            await one.send(speech(0.5))
            await one.command("recording.stop")
            await one.wait("recording.stopped")
            await two.start()

    async def test_rest_stop_ends_a_live_recording(self, server: Server) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(speech(1))
            await client.acked()
            response = await server.http.post(f"/api/meetings/{meeting_id}/stop")
            assert response.json()["status"] == "processing"
            await client.wait("recording.stopped")
            await client.send(speech(0.1))
            error = await client.wait("error")
        assert error["error"]["code"] == "not_recording"

    async def test_deleting_after_stop_works_while_words_are_pending(
        self, server: Server, transcriber: LengthTranscriber
    ) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            transcriber.allowed.clear()
            await client.send(speech(1))
            await client.command("recording.stop")
            await client.wait("recording.stopped")
            assert (await server.http.delete(f"/api/meetings/{meeting_id}")).status_code == 204
            transcriber.allowed.set()
            with pytest.raises(ConnectionClosed) as closed:
                while True:
                    await client.next()
        assert closed.value.rcvd is not None and closed.value.rcvd.code == 4404


class TestInvalidInput:
    @pytest.mark.parametrize("frame", [b"", b"junk", AudioFrame(0, 0, b"\x00").pack()])
    async def test_invalid_audio_closes_with_reason(self, server: Server, frame: bytes) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.socket.send(frame)
            error = await client.wait("error")
            with pytest.raises(ConnectionClosed) as closed:
                while True:
                    await client.next()
        assert error["error"]["code"] == "invalid_audio"
        assert closed.value.rcvd is not None and closed.value.rcvd.code == 1007

    @pytest.mark.parametrize("message", ["", "not json", '{"type":"audio.chunk"}'])
    async def test_invalid_command_is_reported(self, server: Server, message: str) -> None:
        async with server.client(await server.create()) as client:
            await client.socket.send(message)
            assert (await client.wait("error"))["error"]["code"] == "invalid_command"

    async def test_audio_before_start_is_refused(self, server: Server) -> None:
        async with server.client(await server.create()) as client:
            await client.send(speech(0.1))
            assert (await client.wait("error"))["error"]["code"] == "not_recording"

    async def test_stop_before_start_is_refused(self, server: Server) -> None:
        async with server.client(await server.create()) as client:
            await client.command("recording.stop")
            assert (await client.wait("error"))["error"]["code"] == "conflict"

    async def test_unknown_meeting(self, server: Server) -> None:
        async with server.client(str(uuid4())) as client:
            with pytest.raises(ConnectionClosed) as closed:
                await client.next()
        assert closed.value.rcvd is not None and closed.value.rcvd.code == 4404
        response = await server.http.get(f"/api/meetings/{uuid4()}/transcript")
        assert response.status_code == 404

    async def test_access_token_is_required(self, make_app: Any) -> None:
        token = "a-long-enough-access-token"
        async with Server(make_app(access_token=SecretStr(token))) as server:
            url = f"ws://{server.host}/ws/meetings/{uuid4()}"
            with pytest.raises(InvalidStatus):
                await connect(url)
            async with connect(url, additional_headers={"Authorization": f"Bearer {token}"}) as ok:
                with pytest.raises(ConnectionClosed) as closed:
                    await ok.recv()
            assert closed.value.rcvd is not None and closed.value.rcvd.code == 4404

    async def test_foreign_origin_is_refused(self, server: Server) -> None:
        url = f"ws://{server.host}/ws/meetings/{await server.create()}"
        with pytest.raises(InvalidStatus):
            await connect(url, additional_headers={"Origin": "https://evil.example"})


class TestTranscriptStore:
    def segment(self, **values: Any) -> LiveSegment:
        defaults: dict[str, Any] = {
            "seq": 0,
            "start_ms": 0,
            "end_ms": 1000,
            "final": False,
            "text": "draft",
            "language": "en",
            "avg_logprob": -0.1,
            "no_speech_prob": 0.0,
            "words": [LiveWord("draft", 0, 500, 0.9)],
        }
        return LiveSegment(**{**defaults, **values})

    @pytest.fixture
    async def meeting_id(self, server: Server) -> UUID:
        return UUID(await server.create())

    async def test_late_partial_never_overwrites_a_final(
        self, session: AsyncSession, meeting_id: UUID
    ) -> None:
        store = TranscriptStore(session)
        assert await store.save_live(meeting_id, self.segment(final=True, text="done"))
        before = await store.read(meeting_id)
        assert not await store.save_live(meeting_id, self.segment(text="late"))
        assert not await store.save_live(meeting_id, self.segment(final=True, text="again"))
        assert await store.read(meeting_id) == before

    async def test_silent_final_clears_its_provisional_text(
        self, session: AsyncSession, meeting_id: UUID
    ) -> None:
        store = TranscriptStore(session)
        await store.save_live(meeting_id, self.segment(text="noise?"))
        await store.save_live(meeting_id, self.segment(final=True, text="", words=[]))
        (segment,) = (await store.read(meeting_id)).segments
        assert (segment.status, segment.asr_text) == ("final", "")

    async def test_nothing_heard_saves_nothing(
        self, session: AsyncSession, meeting_id: UUID
    ) -> None:
        store = TranscriptStore(session)
        assert not await store.save_live(meeting_id, self.segment(final=True, text="", words=[]))
        transcript = await store.read(meeting_id)
        assert (transcript.segments, transcript.revision) == ([], 0)

    async def test_reads_only_changes_after_a_revision(
        self, session: AsyncSession, meeting_id: UUID
    ) -> None:
        store = TranscriptStore(session)
        for seq in range(3):
            await store.save_live(meeting_id, self.segment(seq=seq, final=True))
        assert [s.seq for s in (await store.read(meeting_id, 1)).segments] == [1, 2]
        assert (await store.read(meeting_id, 3)).segments == []

    async def test_repeated_silence_is_stored_once(
        self, session: AsyncSession, meeting_id: UUID
    ) -> None:
        store = TranscriptStore(session)
        for end in (900, 1500, 1200):
            await store.save_silence(meeting_id, 100, end, "pause")  # type: ignore[arg-type]
        rows = (await session.scalars(select(SilenceInterval))).all()
        assert [(row.start_ms, row.end_ms) for row in rows] == [(100, 1500)]


class TestFinalPass:
    async def test_viewers_get_progress_then_the_final_transcript(
        self, server: Server, transcriber: LengthTranscriber, session: AsyncSession
    ) -> None:
        state = server.app.state
        worker = Worker(
            state.sessions,
            state.make_service,
            lambda: transcriber,
            LoudnessVad(),
            AsrOptions(beam_size=5, skip_silence=True),
            {},
            60 * RATE,
        )
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.wait("connection.status")
            await client.start()
            await client.send(speech(2) + silence(1))
            live = await client.wait("transcript.final")
            await client.command("recording.stop")
            await client.wait("processing.started")

            transcriber.allowed.clear()
            job = await JobQueue(state.sessions).claim(JobKind.TRANSCRIBE)
            assert job is not None
            work = asyncio.create_task(worker.process(job))
            progress = await client.wait("processing.progress", step="transcribing")
            transcriber.allowed.set()
            await work
            await client.wait("transcript.updated")
            final = await client.wait("transcript.final")

        assert (progress["payload"]["kind"], progress["payload"]["id"]) == (
            "transcribe",
            str(job.id),
        )
        assert client.of("processing.completed")
        saved = await server.transcript(meeting_id)
        assert saved["source"] == "final"
        assert [final["payload"]] == saved["segments"]
        live_rows = await session.scalars(
            select(TranscriptSegment.id).where(TranscriptSegment.job_id.is_(None))
        )
        assert [str(row) for row in live_rows] == [live["payload"]["id"]]


class TestSeparateTracks:
    async def test_desktop_sources_are_mixed_for_transcription_and_kept_apart(
        self, server: Server
    ) -> None:
        mic = speech(1.5) + silence(1.5)
        computer = silence(1) + np.full(int(2 * RATE), -7000, np.int16).tobytes()
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send_sources(mic, computer)
            await client.command("recording.stop")
            await client.wait("processing.started")

        both = np.column_stack([np.frombuffer(mic, np.int16), np.frombuffer(computer, np.int16)])
        assert stored_pcm(server.app, meeting_id) == both.sum(axis=1).astype("<i2").tobytes()
        sources = server.app.state.storage.sources(UUID(meeting_id))
        with server.app.state.storage.open(sources, "rb") as stored, wave.open(stored) as file:
            assert file.getnchannels() == 2
            assert file.readframes(file.getnframes()) == both.astype("<i2").tobytes()
        assert (await server.meeting(meeting_id))["has_tracks"] is True

        for track, expected in (("mic", mic), ("computer", computer)):
            url = f"/api/meetings/{meeting_id}/audio"
            whole = await server.http.get(url, params={"track": track})
            assert whole.status_code == 200
            with wave.open(io.BytesIO(whole.content)) as file:
                assert (file.getnchannels(), file.getframerate()) == (1, RATE)
                assert file.readframes(file.getnframes()) == expected
            part = await server.http.get(
                url, params={"track": track}, headers={"Range": "bytes=45-52"}
            )
            assert (part.status_code, part.content) == (206, whole.content[45:53])

    async def test_browser_recordings_have_no_separate_tracks(self, server: Server) -> None:
        meeting_id = await server.create()
        async with server.client(meeting_id) as client:
            await client.start()
            await client.send(speech(1))
            await client.command("recording.stop")
            await client.wait("processing.started")
        assert (await server.meeting(meeting_id))["has_tracks"] is False
        url = f"/api/meetings/{meeting_id}/audio"
        assert (await server.http.get(url, params={"track": "mic"})).status_code == 404
        assert (await server.http.get(url, params={"track": "both"})).status_code == 422
