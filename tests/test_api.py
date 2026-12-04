import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel, SecretStr, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from apps.api.main import create_app
from services.audio.recording import RecordingWriter
from services.audio.source import SAMPLE_RATE, AudioChunk
from services.intelligence.notes import Action, Cited, MeetingNotes, Question
from services.intelligence.ollama import ModelBusyError
from services.meetings.jobs import JobQueue
from services.meetings.models import (
    AudioAsset,
    JobKind,
    Meeting,
    MeetingQuestion,
    MeetingSummary,
    ProcessingJob,
    TranscriptSegment,
)
from services.meetings.service import MeetingService, bump_revision
from services.meetings.summaries import SummaryStore
from services.meetings.transcripts import TranscriptStore
from services.transcription.engine import AsrSegment, ModelUnavailableError
from services.transcription.glossary import Glossary
from shared.settings import Settings
from tests.audio_samples import make_audio, make_wav, pcm_ramp

TOKEN = "a-long-enough-access-token"
LOCAL = ("127.0.0.1", 5000)
REMOTE = ("192.168.1.50", 5000)


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        storage_dir=tmp_path / "storage",
        audio_key_file=tmp_path / "audio.key",  # encryption on, with a key of this test's own
        dashboard_dir=tmp_path / "no-dashboard",
        max_upload_bytes=1_000_000,
        max_duration_seconds=20,
        notes_model="",  # tests never reach a real Ollama; TestQuestions passes its own model
        access_token=None,  # whatever .env says; tests that need one set it
    )


@pytest.fixture
async def app(settings: Settings, engine: AsyncEngine) -> AsyncIterator[FastAPI]:
    app = create_app(settings)
    yield app
    await app.state.engine.dispose()


def connect(app: FastAPI, client: tuple[str, int] = LOCAL) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app, client=client)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost")


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with connect(app) as client:
        yield client


async def create(client: httpx.AsyncClient, title: str = "Standup") -> str:
    response = await client.post("/api/meetings", json={"title": title})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def upload(client: httpx.AsyncClient, content: bytes, title: str = "Call") -> httpx.Response:
    return await client.post("/api/meetings/upload", params={"title": title}, content=content)


@pytest.fixture
def wav(tmp_path: Path) -> bytes:
    return make_wav(tmp_path / "sample.wav", pcm_ramp(2 * SAMPLE_RATE)).read_bytes()


def service_for(app: FastAPI, session: AsyncSession) -> MeetingService:
    return MeetingService(session, app.state.storage, 1_000_000, 20)


async def start_recording(app: FastAPI, meeting_id: str, seconds: int) -> None:
    """Stands in for the Phase 2 WebSocket, using the same service and writer."""
    async with app.state.sessions() as session:
        await service_for(app, session).start_recording(UUID(meeting_id))
    if seconds:
        path = app.state.storage.original(UUID(meeting_id), "wav")
        with RecordingWriter(path, 20 * SAMPLE_RATE, app.state.storage.open) as writer:
            writer.write(AudioChunk(0, pcm_ramp(seconds * SAMPLE_RATE)))


class TestMeetings:
    async def test_create_and_read(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/meetings", json={"title": "  योजना  ", "language": "hi"})
        assert response.status_code == 201
        detail = (await client.get(f"/api/meetings/{response.json()['id']}")).json()
        assert (detail["title"], detail["language"]) == ("योजना", "hi")
        assert (detail["status"], detail["source"]) == ("created", "browser")
        assert (detail["has_audio"], detail["has_transcript"], detail["jobs"]) == (False, False, [])

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"title": ""},
            {"title": "   "},
            {"title": "x" * 201},
            {"title": "nul\x00byte"},
            {"title": "ok", "language": "english"},
        ],
    )
    async def test_rejects_invalid_input(
        self, client: httpx.AsyncClient, body: dict[str, Any]
    ) -> None:
        assert (await client.post("/api/meetings", json=body)).status_code == 422

    @pytest.mark.parametrize(
        ("method", "path"),
        [("GET", ""), ("DELETE", ""), ("POST", "/stop"), ("GET", "/audio")],
    )
    async def test_unknown_meeting(self, client: httpx.AsyncClient, method: str, path: str) -> None:
        response = await client.request(method, f"/api/meetings/{uuid4()}{path}")
        assert response.status_code == 404

    async def test_search_sort_filter_and_page(self, client: httpx.AsyncClient) -> None:
        for title in ("beta 100%", "Alpha", "gamma"):
            await create(client, title)

        async def titles(**params: Any) -> list[str]:
            page = (await client.get("/api/meetings", params=params)).json()
            return [item["title"] for item in page["items"]]

        assert await titles() == ["gamma", "Alpha", "beta 100%"]
        assert await titles(sort="oldest") == ["beta 100%", "Alpha", "gamma"]
        assert await titles(sort="title") == ["Alpha", "beta 100%", "gamma"]
        assert await titles(q="ALPHA") == ["Alpha"]
        assert await titles(q="%") == ["beta 100%"]
        assert await titles(q="_") == []
        assert await titles(status="completed") == []
        assert await titles(limit=1, offset=1) == ["Alpha"]
        assert (await client.get("/api/meetings", params={"limit": 1})).json()["total"] == 3

    @pytest.mark.parametrize(
        "params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"sort": "x"}, {"status": "x"}]
    )
    async def test_rejects_invalid_listing(
        self, client: httpx.AsyncClient, params: dict[str, Any]
    ) -> None:
        assert (await client.get("/api/meetings", params=params)).status_code == 422

    async def test_listing_reports_summary_availability(
        self, client: httpx.AsyncClient, session: AsyncSession
    ) -> None:
        meeting_id = UUID(await create(client))
        job = ProcessingJob(meeting_id=meeting_id, kind="summarize")
        session.add(job)
        await session.flush()
        session.add(MeetingSummary(meeting_id=meeting_id, job_id=job.id, summary="s", model="m"))
        await session.commit()
        item = (await client.get("/api/meetings")).json()["items"][0]
        assert (item["has_summary"], item["has_transcript"]) == (True, False)

    async def test_stats(self, client: httpx.AsyncClient, wav: bytes) -> None:
        empty = (await client.get("/api/stats")).json()
        assert (empty["total_meetings"], empty["total_duration_ms"]) == (0, 0)
        await create(client)
        await upload(client, wav)
        stats = (await client.get("/api/stats")).json()
        assert stats["total_meetings"] == 2
        assert stats["total_duration_ms"] == 2000
        assert stats["by_status"] == {"created": 1, "processing": 1}
        assert [job["kind"] for job in stats["recent_jobs"]] == ["transcribe"]


class TestStop:
    async def test_stop_saves_audio_and_queues_processing(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        meeting_id = await create(client)
        await start_recording(app, meeting_id, seconds=3)

        stopped = (await client.post(f"/api/meetings/{meeting_id}/stop")).json()

        assert (stopped["status"], stopped["duration_ms"]) == ("processing", 3000)
        assert stopped["ended_at"] is not None
        detail = (await client.get(f"/api/meetings/{meeting_id}")).json()
        assert [(job["kind"], job["status"]) for job in detail["jobs"]] == [
            ("transcribe", "queued")
        ]
        audio = await client.get(f"/api/meetings/{meeting_id}/audio")
        assert audio.content[44:] == pcm_ramp(3 * SAMPLE_RATE)

    async def test_stop_twice_changes_nothing(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        meeting_id = await create(client)
        await start_recording(app, meeting_id, seconds=1)
        first = await client.post(f"/api/meetings/{meeting_id}/stop")
        second = await client.post(f"/api/meetings/{meeting_id}/stop")
        assert second.status_code == 200
        assert first.json() == second.json()

    async def test_concurrent_stops_queue_one_job(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        meeting_id = await create(client)
        await start_recording(app, meeting_id, seconds=1)
        url = f"/api/meetings/{meeting_id}/stop"
        responses = await asyncio.gather(*(client.post(url) for _ in range(5)))
        assert {response.status_code for response in responses} == {200}
        detail = (await client.get(f"/api/meetings/{meeting_id}")).json()
        assert len(detail["jobs"]) == 1

    async def test_stop_without_audio_fails_visibly(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        meeting_id = await create(client)
        await start_recording(app, meeting_id, seconds=0)
        assert (await client.post(f"/api/meetings/{meeting_id}/stop")).json()["status"] == "failed"
        detail = (await client.get(f"/api/meetings/{meeting_id}")).json()
        assert detail["jobs"][0]["error"] == "No audio was recorded."

    async def test_cannot_stop_before_start(self, client: httpx.AsyncClient) -> None:
        meeting_id = await create(client)
        assert (await client.post(f"/api/meetings/{meeting_id}/stop")).status_code == 409


class TestUpload:
    async def test_stores_the_exact_file_and_queues_processing(
        self, client: httpx.AsyncClient, wav: bytes
    ) -> None:
        response = await upload(client, wav)
        assert response.status_code == 201, response.text
        meeting = response.json()
        assert (meeting["status"], meeting["source"]) == ("processing", "upload")
        assert meeting["duration_ms"] == 2000
        audio = await client.get(f"/api/meetings/{meeting['id']}/audio")
        assert audio.content == wav
        assert audio.headers["content-type"] == "audio/wav"
        assert audio.headers["cache-control"] == "private, no-store"

    async def test_compressed_upload(self, client: httpx.AsyncClient, tmp_path: Path) -> None:
        content = make_audio(tmp_path / "a.mp3", "libmp3lame", 2, 44100, 2).read_bytes()
        meeting = (await upload(client, content)).json()
        assert meeting["duration_ms"] == pytest.approx(2000, abs=100)
        audio = await client.get(f"/api/meetings/{meeting['id']}/audio")
        assert (audio.headers["content-type"], audio.content) == ("audio/mpeg", content)

    @pytest.mark.parametrize(
        ("range_header", "status", "expected"),
        [
            ("bytes=0-3", 206, b"RIFF"),
            ("bytes=8-11", 206, b"WAVE"),
            ("bytes=999999999-", 416, None),
            ("bytes=-4", 206, None),  # suffix: checked below against the file's last bytes
            ("bytes=abc", 416, None),
        ],
    )
    async def test_audio_supports_seeking(
        self,
        client: httpx.AsyncClient,
        wav: bytes,
        range_header: str,
        status: int,
        expected: bytes | None,
    ) -> None:
        meeting_id = (await upload(client, wav)).json()["id"]
        response = await client.get(
            f"/api/meetings/{meeting_id}/audio", headers={"Range": range_header}
        )
        assert response.status_code == status
        if expected:
            assert response.content == expected
        if range_header == "bytes=-4":
            assert response.content == wav[-4:]
            assert (
                response.headers["content-range"]
                == f"bytes {len(wav) - 4}-{len(wav) - 1}/{len(wav)}"
            )

    async def test_audio_is_encrypted_on_disk(
        self, client: httpx.AsyncClient, settings: Settings, wav: bytes
    ) -> None:
        meeting_id = (await upload(client, wav)).json()["id"]
        [stored] = stored_files(settings)
        raw = stored.read_bytes()
        assert raw.startswith(b"VNXA")
        assert b"RIFF" not in raw
        assert wav[1000:1100] not in raw
        whole = await client.get(f"/api/meetings/{meeting_id}/audio")
        assert (whole.status_code, whole.content) == (200, wav)
        assert whole.headers["content-length"] == str(len(wav))

    async def test_older_plain_recording_still_plays(
        self, client: httpx.AsyncClient, settings: Settings, wav: bytes
    ) -> None:
        meeting_id = (await upload(client, wav)).json()["id"]
        [stored] = stored_files(settings)
        stored.write_bytes(wav)  # as written before encryption existed
        response = await client.get(
            f"/api/meetings/{meeting_id}/audio", headers={"Range": "bytes=0-3"}
        )
        assert (response.status_code, response.content) == (206, b"RIFF")

    @pytest.mark.parametrize("content", [b"", b"not audio", b"#EXTM3U\nfile:///etc/passwd"])
    async def test_invalid_file_leaves_nothing_behind(
        self, client: httpx.AsyncClient, settings: Settings, content: bytes
    ) -> None:
        response = await upload(client, content)
        assert response.status_code == 422
        assert (await client.get("/api/meetings")).json()["total"] == 0
        assert stored_files(settings) == []

    async def test_too_large(self, client: httpx.AsyncClient, settings: Settings) -> None:
        assert (await upload(client, bytes(1_000_001))).status_code == 413
        assert stored_files(settings) == []

    async def test_too_long(
        self, client: httpx.AsyncClient, settings: Settings, tmp_path: Path
    ) -> None:
        long = make_wav(tmp_path / "long.wav", pcm_ramp(21 * SAMPLE_RATE)).read_bytes()
        response = await upload(client, long)
        assert (response.status_code, "longer" in response.text) == (422, True)
        assert stored_files(settings) == []

    async def test_interrupted_upload_leaves_nothing_behind(
        self, client: httpx.AsyncClient, settings: Settings
    ) -> None:
        async def broken() -> AsyncIterator[bytes]:
            yield b"RIFF"
            raise OSError("network lost")

        with pytest.raises(OSError, match="network lost"):
            await client.post("/api/meetings/upload", params={"title": "x"}, content=broken())
        assert stored_files(settings) == []

    async def test_client_disconnect_leaves_nothing_behind(
        self, app: FastAPI, settings: Settings
    ) -> None:
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/meetings/upload",
            "query_string": b"title=x",
            "headers": [(b"host", b"localhost")],
            "client": LOCAL,
        }
        incoming: list[Any] = [
            {"type": "http.request", "body": b"RIFF", "more_body": True},
            {"type": "http.disconnect"},
        ]
        sent: list[Any] = []

        async def receive() -> Any:
            return incoming.pop(0)

        async def send(message: Any) -> None:
            sent.append(message)

        await app(scope, receive, send)
        assert sent[0]["status"] == 400
        assert stored_files(settings) == []

    async def test_database_failure_removes_stored_audio(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings: Settings,
        wav: bytes,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def fail(self: AsyncSession) -> None:
            raise RuntimeError("commit failed")

        monkeypatch.setattr(AsyncSession, "commit", fail)
        with pytest.raises(RuntimeError, match="commit failed"):
            await upload(client, wav)
        assert stored_files(settings) == []


def stored_files(settings: Settings) -> list[Path]:
    return [path for path in settings.storage_dir.rglob("*") if path.is_file()]


class TestDelete:
    async def test_removes_audio_and_records(
        self, client: httpx.AsyncClient, settings: Settings, session: AsyncSession, wav: bytes
    ) -> None:
        kept = (await upload(client, wav, "kept")).json()["id"]
        removed = (await upload(client, wav, "removed")).json()["id"]

        assert (await client.delete(f"/api/meetings/{removed}")).status_code == 204

        assert (await client.get(f"/api/meetings/{removed}")).status_code == 404
        assert (await client.get(f"/api/meetings/{kept}/audio")).content == wav
        assert [path.parent.name for path in stored_files(settings)] == [kept]
        assert await session.scalar(select(func.count()).select_from(AudioAsset)) == 1

    async def test_refused_while_recording(
        self, app: FastAPI, client: httpx.AsyncClient, settings: Settings
    ) -> None:
        meeting_id = await create(client)
        await start_recording(app, meeting_id, seconds=1)
        assert (await client.delete(f"/api/meetings/{meeting_id}")).status_code == 409
        assert len(stored_files(settings)) == 1

    async def test_database_failure_restores_audio(
        self,
        client: httpx.AsyncClient,
        wav: bytes,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        meeting_id = (await upload(client, wav)).json()["id"]

        async def fail(self: AsyncSession) -> None:
            raise RuntimeError("commit failed")

        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", fail)
            with pytest.raises(RuntimeError):
                await client.delete(f"/api/meetings/{meeting_id}")
        assert (await client.get(f"/api/meetings/{meeting_id}/audio")).content == wav

    @pytest.mark.skipif(os.name != "nt", reason="open files block renaming only on Windows")
    async def test_file_in_use_loses_nothing(
        self, client: httpx.AsyncClient, settings: Settings, wav: bytes
    ) -> None:
        meeting_id = (await upload(client, wav)).json()["id"]
        with stored_files(settings)[0].open("rb"):
            assert (await client.delete(f"/api/meetings/{meeting_id}")).status_code == 409
        assert (await client.get(f"/api/meetings/{meeting_id}/audio")).content == wav


class TestAudioLookup:
    async def test_missing_file_is_not_found(
        self, client: httpx.AsyncClient, settings: Settings, wav: bytes
    ) -> None:
        meeting_id = (await upload(client, wav)).json()["id"]
        stored_files(settings)[0].unlink()
        assert (await client.get(f"/api/meetings/{meeting_id}/audio")).status_code == 404


class TestRevision:
    async def test_every_change_advances_it(self, app: FastAPI, client: httpx.AsyncClient) -> None:
        meeting_id = await create(client)
        await start_recording(app, meeting_id, seconds=1)
        started = (await client.get(f"/api/meetings/{meeting_id}")).json()["revision"]
        stopped = (await client.post(f"/api/meetings/{meeting_id}/stop")).json()["revision"]
        assert (started, stopped) == (1, 2)

    async def test_concurrent_writers_get_distinct_consecutive_revisions(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        meeting_id = UUID(await create(client))

        async def write() -> int:
            async with app.state.sessions() as session:
                revision = await bump_revision(session, meeting_id)
                await session.commit()
                return revision

        revisions = await asyncio.gather(*(write() for _ in range(10)))
        assert sorted(revisions) == list(range(1, 11))

    async def test_next_writer_waits_for_commit(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        meeting_id = UUID(await create(client))
        async with app.state.sessions() as first, app.state.sessions() as second:
            await bump_revision(first, meeting_id)
            waiting = asyncio.create_task(bump_revision(second, meeting_id))
            await asyncio.sleep(0.2)
            assert not waiting.done()
            await first.commit()
            assert await waiting == 2
            await second.commit()

    async def test_rolled_back_change_leaves_no_gap(
        self, app: FastAPI, client: httpx.AsyncClient, session: AsyncSession
    ) -> None:
        meeting_id = UUID(await create(client))
        async with app.state.sessions() as writer:
            await bump_revision(writer, meeting_id)
            await writer.rollback()
        assert await bump_revision(session, meeting_id) == 1
        await session.commit()


class TestSecurity:
    async def test_network_client_is_refused_without_token(self, app: FastAPI) -> None:
        async with connect(app, REMOTE) as client:
            assert (await client.get("/api/meetings")).status_code == 403

    def test_network_host_requires_token(self, database_url: str) -> None:
        with pytest.raises(ValidationError, match="VINXA_ACCESS_TOKEN"):
            Settings(database_url=database_url, host="0.0.0.0", access_token=None)  # noqa: S104

    def test_short_token_is_refused(self, database_url: str) -> None:
        with pytest.raises(ValidationError):
            Settings(database_url=database_url, access_token="short")

    def test_settings_do_not_reveal_secrets(self, database_url: str) -> None:
        settings = Settings(database_url=database_url, access_token=TOKEN)
        assert TOKEN not in repr(settings)
        assert database_url not in repr(settings)

    async def test_token_and_cookie(self, settings: Settings, engine: AsyncEngine) -> None:
        app = create_app(settings.model_copy(update={"access_token": SecretStr(TOKEN)}))
        async with connect(app, REMOTE) as client:
            assert (await client.get("/api/stats")).status_code == 401
            wrong = {"Authorization": "Bearer wrong"}
            assert (await client.get("/api/stats", headers=wrong)).status_code == 401
            right = {"Authorization": f"Bearer {TOKEN}"}
            assert (await client.get("/api/stats", headers=right)).status_code == 200

            assert (await client.post("/api/session", json={"token": "no"})).status_code == 401
            signed_in = await client.post("/api/session", json={"token": TOKEN})
            assert signed_in.status_code == 204
            cookie = signed_in.headers["set-cookie"].lower()
            assert "httponly" in cookie and "samesite=strict" in cookie
            assert (await client.get("/api/stats")).status_code == 200
        async with connect(app, LOCAL) as local:
            assert (await local.get("/api/stats")).status_code == 401
        await app.state.engine.dispose()

    async def test_sign_in_is_refused_when_no_token_is_configured(
        self, client: httpx.AsyncClient
    ) -> None:
        assert (await client.post("/api/session", json={"token": ""})).status_code == 401

    @pytest.mark.parametrize(
        ("origin", "status"),
        [
            ("https://evil.example", 403),
            ("null", 403),
            ("http://localhost:3000.evil.example", 403),
            ("http://localhost:3000", 201),
            ("http://localhost", 201),
        ],
    )
    async def test_origin(self, client: httpx.AsyncClient, origin: str, status: int) -> None:
        response = await client.post(
            "/api/meetings", json={"title": "x"}, headers={"Origin": origin}
        )
        assert response.status_code == status

    async def test_foreign_host_header_is_refused(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/api/meetings", headers={"Host": "evil.example"})
        assert response.status_code == 400

    async def test_foreign_websocket_is_refused(self, app: FastAPI) -> None:
        scope = {
            "type": "websocket",
            "path": "/ws",
            "headers": [(b"host", b"localhost"), (b"origin", b"https://evil.example")],
        }
        sent: list[Any] = []

        async def receive() -> Any:
            return {"type": "websocket.connect"}

        async def send(message: Any) -> None:
            sent.append(message)

        await app(scope, receive, send)
        assert [(message["type"], message["code"]) for message in sent] == [
            ("websocket.close", 1008)
        ]

    async def test_dashboard_preflight(self, client: httpx.AsyncClient) -> None:
        response = await client.options(
            "/api/meetings",
            headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST"},
        )
        assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
        assert response.headers["access-control-allow-credentials"] == "true"


class TestLivePage:
    @pytest.mark.parametrize(
        ("file", "media_type"),
        [
            ("live.html", "text/html"),
            ("live.js", "text/javascript"),
            ("recorder-worklet.js", "text/javascript"),
        ],
    )
    async def test_is_served(self, client: httpx.AsyncClient, file: str, media_type: str) -> None:
        response = await client.get(f"/live/{file}")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith(media_type)

    async def test_serves_nothing_else(self, client: httpx.AsyncClient) -> None:
        for path in ("../main.py", "%2e%2e/main.py", "..%5cmain.py", ""):
            assert (await client.get(f"/live/{path}")).status_code == 404


class TestDashboard:
    @pytest.fixture
    def built(self, settings: Settings, tmp_path: Path) -> Settings:
        out = tmp_path / "out"
        (out / "meeting").mkdir(parents=True)
        (out / "index.html").write_text("<p>home</p>")
        (out / "meeting" / "index.html").write_text("<p>meeting</p>")
        return settings.model_copy(update={"dashboard_dir": out})

    async def test_pages_are_revalidated_and_hashed_files_cached(
        self, built: Settings, engine: AsyncEngine
    ) -> None:
        out = built.dashboard_dir
        (out / "recorder-worklet.js").write_text("// worklet")
        (out / "_next" / "static" / "chunks").mkdir(parents=True)
        (out / "_next" / "static" / "chunks" / "a1b2.js").write_text("// chunk")
        app = create_app(built)
        try:
            async with connect(app) as client:
                for path in ("/", "/meeting/", "/recorder-worklet.js"):
                    response = await client.get(path)
                    assert (response.status_code, response.headers["cache-control"]) == (
                        200,
                        "no-cache",
                    ), path
                chunk = await client.get("/_next/static/chunks/a1b2.js")
                assert "immutable" in chunk.headers["cache-control"]
        finally:
            await app.state.engine.dispose()

    async def test_pages_are_served_and_the_api_still_wins(
        self, built: Settings, engine: AsyncEngine
    ) -> None:
        app = create_app(built)
        try:
            async with connect(app) as client:
                assert (await client.get("/")).text == "<p>home</p>"
                assert (await client.get("/meeting/?id=x")).text == "<p>meeting</p>"
                assert (await client.get("/api/meetings")).json()["total"] == 0
                assert (await client.get("/live/live.html")).status_code == 200
                assert (await client.get("/../pyproject.toml")).status_code == 404
                assert (await client.get("/%2e%2e/main.py")).status_code == 404
        finally:
            await app.state.engine.dispose()

    async def test_not_built_means_not_served(
        self, client: httpx.AsyncClient, settings: Settings
    ) -> None:
        assert not (settings.dashboard_dir / "index.html").exists()
        assert (await client.get("/")).status_code == 404

    async def test_pages_need_no_sign_in_but_data_does(
        self, built: Settings, engine: AsyncEngine
    ) -> None:
        app = create_app(built.model_copy(update={"access_token": SecretStr(TOKEN)}))
        try:
            async with connect(app, REMOTE) as remote:
                assert (await remote.get("/")).status_code == 200  # shows the sign-in form
                assert (await remote.get("/api/meetings")).status_code == 401
        finally:
            await app.state.engine.dispose()


class TestAvailability:
    async def test_health(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/api/health")).json() == {"status": "ok"}

    async def test_database_down_gives_clear_error(self, settings: Settings) -> None:
        unreachable = "postgresql+asyncpg://vinxa:hidden-password@127.0.0.1:1/vinxa"
        app = create_app(settings.model_copy(update={"database_url": SecretStr(unreachable)}))
        async with connect(app) as client:
            for path in ("/api/health", "/api/meetings"):
                response = await client.get(path)
                assert response.status_code == 503
                assert response.json() == {"detail": "The database is unavailable."}
        await app.state.engine.dispose()

    async def test_data_survives_restart(
        self, app: FastAPI, client: httpx.AsyncClient, settings: Settings, wav: bytes
    ) -> None:
        meeting_id = (await upload(client, wav)).json()["id"]
        settings.storage_dir.joinpath("incoming", "left.part").write_bytes(b"partial")

        restarted = create_app(settings)
        async with restarted.router.lifespan_context(restarted), connect(restarted) as again:
            assert (await again.get(f"/api/meetings/{meeting_id}")).status_code == 200
            assert (await again.get(f"/api/meetings/{meeting_id}/audio")).content == wav
        assert len(stored_files(settings)) == 1

    async def test_meeting_is_not_created_by_rejected_upload(
        self, client: httpx.AsyncClient, session: AsyncSession
    ) -> None:
        await upload(client, b"junk")
        assert await session.scalar(select(func.count()).select_from(Meeting)) == 0


class TestReprocess:
    async def test_failed_meeting_can_be_processed_again_once(
        self, app: FastAPI, client: httpx.AsyncClient, wav: bytes
    ) -> None:
        meeting_id = (await upload(client, wav)).json()["id"]
        queue = JobQueue(app.state.sessions)
        job = await queue.claim(JobKind.TRANSCRIBE)
        assert job is not None
        await queue.fail(job, "Broken.", retry=False)

        again = await client.post(f"/api/meetings/{meeting_id}/reprocess")
        repeated = await client.post(f"/api/meetings/{meeting_id}/reprocess")

        assert (again.status_code, again.json()["status"]) == (200, "processing")
        assert repeated.status_code == 409
        detail = (await client.get(f"/api/meetings/{meeting_id}")).json()
        assert [job["status"] for job in detail["jobs"]] == ["failed", "queued"]

    async def test_unfinished_meetings_are_refused(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        meeting_id = await create(client)
        assert (await client.post(f"/api/meetings/{meeting_id}/reprocess")).status_code == 409
        await start_recording(app, meeting_id, seconds=0)
        assert (await client.post(f"/api/meetings/{meeting_id}/reprocess")).status_code == 409
        await client.post(f"/api/meetings/{meeting_id}/stop")  # no audio: failed, nothing stored
        response = await client.post(f"/api/meetings/{meeting_id}/reprocess")
        assert response.json() == {"detail": "This meeting has no audio to process."}
        assert (await client.post(f"/api/meetings/{uuid4()}/reprocess")).status_code == 404


class TestSummary:
    async def finish(self, app: FastAPI, meeting_id: str, *summaries: str) -> list[UUID]:
        """A final transcript of two segments, then one summary job per text, oldest first."""
        queue = JobQueue(app.state.sessions)
        job = await queue.claim(JobKind.TRANSCRIBE)
        assert job is not None
        segments = [AsrSegment(" First.", 0, 1), AsrSegment(" Second.", 1, 2)]

        async def transcript(session: AsyncSession, revision: int) -> None:
            store = TranscriptStore(session)
            await store.add_final(
                job.meeting_id, job.id, revision, segments, Glossary([]), [None] * 2
            )

        await queue.complete(job, {}, transcript)
        async with app.state.sessions() as session:
            ids = list(
                await session.scalars(select(TranscriptSegment.id).order_by(TranscriptSegment.seq))
            )
        for text in summaries:
            async with app.state.sessions() as session:
                session.add(ProcessingJob(meeting_id=UUID(meeting_id), kind=JobKind.SUMMARIZE))
                await session.commit()
            claimed = await queue.claim(JobKind.SUMMARIZE)
            assert claimed is not None
            notes = MeetingNotes(
                text,
                ["Topic"],
                [Cited("Decided", [ids[0]])],
                [Cited("Plan", [ids[1]])],
                [
                    Action("Late task", [ids[1]], "Speaker 2", None),
                    Action("Task", [ids[0]], None, "Friday"),
                ],
                [Question("Asked?", [ids[0]], "Answered.", [ids[1]])],
                2,
            )

            async def write(
                session: AsyncSession,
                revision: int,
                notes: MeetingNotes = notes,
                job_id: UUID = claimed.id,
            ) -> None:
                await SummaryStore(session).add(UUID(meeting_id), job_id, notes, "qwen3:4b")

            await queue.complete(claimed, {}, write)
        return ids

    async def test_newest_summary_with_items_in_meeting_order(
        self, app: FastAPI, client: httpx.AsyncClient, wav: bytes
    ) -> None:
        meeting_id = (await upload(client, wav)).json()["id"]
        ids = await self.finish(app, meeting_id, "Old.", "New.")
        response = await client.get(f"/api/meetings/{meeting_id}/summary")
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["summary"], body["topics"], body["model"], body["dropped_items"]) == (
            "New.",
            ["Topic"],
            "qwen3:4b",
            2,
        )
        assert body["decisions"] == [{"text": "Decided", "segment_ids": [str(ids[0])]}]
        assert body["plans"] == [{"text": "Plan", "segment_ids": [str(ids[1])]}]
        assert body["questions"] == [
            {
                "text": "Asked?",
                "segment_ids": [str(ids[0])],
                "answer": "Answered.",
                "answer_segment_ids": [str(ids[1])],
            }
        ]
        assert [
            (i["text"], i["owner"], i["due_text"], i["segment_id"], i["done"])
            for i in body["action_items"]
        ] == [
            ("Task", None, "Friday", str(ids[0]), False),
            ("Late task", "Speaker 2", None, str(ids[1]), False),
        ]
        listed = (await client.get("/api/meetings")).json()["items"][0]
        assert listed["has_summary"] is True

    async def test_not_found(self, client: httpx.AsyncClient) -> None:
        meeting_id = await create(client)
        response = await client.get(f"/api/meetings/{meeting_id}/summary")
        assert (response.status_code, response.json()) == (404, {"detail": "No summary yet."})
        missing = await client.get(f"/api/meetings/{uuid4()}/summary")
        assert (missing.status_code, missing.json()) == (404, {"detail": "Not found."})

    async def test_needs_access(self, app: FastAPI, client: httpx.AsyncClient) -> None:
        meeting_id = await create(client)
        async with connect(app, REMOTE) as remote:
            response = await remote.get(f"/api/meetings/{meeting_id}/summary")
        assert response.status_code in (401, 403)


async def transcribed(app: FastAPI, client: httpx.AsyncClient, wav: bytes) -> str:
    """An uploaded meeting with a final transcript of two segments, the first by "Speaker 1"."""
    meeting_id: str = (await upload(client, wav)).json()["id"]
    queue = JobQueue(app.state.sessions)
    job = await queue.claim(JobKind.TRANSCRIBE)
    assert job is not None
    segments = [AsrSegment(" First.", 0, 1), AsrSegment(" Second.", 1, 2)]

    async def transcript(session: AsyncSession, revision: int) -> None:
        await TranscriptStore(session).add_final(
            job.meeting_id, job.id, revision, segments, Glossary([]), ["Speaker 1", None]
        )

    await queue.complete(job, {}, transcript)
    return meeting_id


async def test_restart_keeps_transcript_and_audio(
    app: FastAPI, client: httpx.AsyncClient, settings: Settings, wav: bytes
) -> None:
    """Acceptance 11-12: a new process sees everything; nothing lived only in memory."""
    meeting_id = await transcribed(app, client, wav)
    before = (await client.get(f"/api/meetings/{meeting_id}/transcript")).json()

    restarted = create_app(settings)
    try:
        async with connect(restarted) as fresh:
            after = await fresh.get(f"/api/meetings/{meeting_id}/transcript")
            audio = await fresh.get(f"/api/meetings/{meeting_id}/audio")
            detail = (await fresh.get(f"/api/meetings/{meeting_id}")).json()
    finally:
        await restarted.state.engine.dispose()
    assert after.json() == before
    assert [s["asr_text"] for s in before["segments"]] == ["First.", "Second."]
    assert (audio.status_code, audio.content) == (200, wav)
    assert (detail["status"], detail["has_audio"]) == ("completed", True)


class TestSpeakers:
    async def speaker(self, app: FastAPI, client: httpx.AsyncClient, wav: bytes) -> tuple[str, str]:
        meeting_id = await transcribed(app, client, wav)
        speakers = (await client.get(f"/api/meetings/{meeting_id}/transcript")).json()["speakers"]
        return meeting_id, speakers[0]["id"]

    async def test_rename_shows_in_transcript_and_bumps_revision(
        self, app: FastAPI, client: httpx.AsyncClient, wav: bytes
    ) -> None:
        meeting_id, speaker_id = await self.speaker(app, client, wav)
        url = f"/api/meetings/{meeting_id}/speakers/{speaker_id}"
        before = (await client.get(f"/api/meetings/{meeting_id}")).json()["revision"]

        response = await client.put(url, json={"display_name": "  Asha "})
        assert (response.status_code, response.json()["display_name"]) == (200, "Asha")
        transcript = (await client.get(f"/api/meetings/{meeting_id}/transcript")).json()
        assert [(s["label"], s["display_name"]) for s in transcript["speakers"]] == [
            ("Speaker 1", "Asha")
        ]
        assert transcript["revision"] > before

        reset = await client.put(url, json={"display_name": None})
        assert reset.json()["display_name"] is None

    @pytest.mark.parametrize("name", ["", "x" * 101, "bad\nname"])
    async def test_invalid_names_are_refused(
        self, app: FastAPI, client: httpx.AsyncClient, wav: bytes, name: str
    ) -> None:
        meeting_id, speaker_id = await self.speaker(app, client, wav)
        response = await client.put(
            f"/api/meetings/{meeting_id}/speakers/{speaker_id}", json={"display_name": name}
        )
        assert response.status_code == 422

    async def test_speaker_of_another_meeting_is_not_found(
        self, app: FastAPI, client: httpx.AsyncClient, wav: bytes
    ) -> None:
        _, speaker_id = await self.speaker(app, client, wav)
        other = await create(client)
        for meeting_id, speaker in ((other, speaker_id), (other, str(uuid4()))):
            response = await client.put(
                f"/api/meetings/{meeting_id}/speakers/{speaker}", json={"display_name": "Asha"}
            )
            assert response.status_code == 404

    async def test_needs_access(self, app: FastAPI, client: httpx.AsyncClient) -> None:
        meeting_id = await create(client)
        async with connect(app, REMOTE) as remote:
            response = await remote.put(
                f"/api/meetings/{meeting_id}/speakers/{uuid4()}", json={"display_name": "A"}
            )
        assert response.status_code in (401, 403)


class TestVocabulary:
    async def test_create_list_and_delete(self, client: httpx.AsyncClient) -> None:
        body = {"term": " Vinxa ", "category": "product", "variants": ["vinksa", "vin xa"]}
        created = await client.post("/api/vocabulary", json=body)
        await client.post("/api/vocabulary", json={"term": "asyncpg", "category": "technical"})
        assert created.status_code == 201
        term = created.json()
        assert (term["term"], term["variants"]) == ("Vinxa", ["vinksa", "vin xa"])
        listed = (await client.get("/api/vocabulary")).json()
        assert [item["term"] for item in listed] == ["asyncpg", "Vinxa"]

        assert (await client.delete(f"/api/vocabulary/{term['id']}")).status_code == 204
        assert (await client.delete(f"/api/vocabulary/{term['id']}")).status_code == 404
        assert [item["term"] for item in (await client.get("/api/vocabulary")).json()] == [
            "asyncpg"
        ]

    async def test_duplicate_term_ignoring_case(self, client: httpx.AsyncClient) -> None:
        await client.post("/api/vocabulary", json={"term": "Vinxa", "category": "product"})
        response = await client.post(
            "/api/vocabulary", json={"term": "VINXA", "category": "company"}
        )
        assert (response.status_code, response.json()) == (
            409,
            {"detail": "This term already exists."},
        )
        await client.post("/api/vocabulary", json={"term": "Other", "category": "product"})
        assert len((await client.get("/api/vocabulary")).json()) == 2  # session still usable

    @pytest.mark.parametrize(
        "body",
        [
            {"term": "", "category": "product"},
            {"term": "x" * 101, "category": "product"},
            {"term": "bad\nterm", "category": "product"},
            {"term": "Vinxa", "category": "person"},
            {"term": "Vinxa", "category": "product", "variants": ["vinxa"]},
            {"term": "Vinxa", "category": "product", "variants": ["a", "A"]},
            {"term": "Vinxa", "category": "product", "variants": [""]},
            {"term": "Vinxa", "category": "product", "variants": [f"v{i}" for i in range(21)]},
        ],
    )
    async def test_invalid_terms_are_refused(
        self, client: httpx.AsyncClient, body: dict[str, Any]
    ) -> None:
        assert (await client.post("/api/vocabulary", json=body)).status_code == 422

    async def test_requires_access(self, settings: Settings, engine: AsyncEngine) -> None:
        app = create_app(settings.model_copy(update={"access_token": SecretStr(TOKEN)}))
        async with connect(app) as client:
            assert (await client.get("/api/vocabulary")).status_code == 401
        await app.state.engine.dispose()


class ScriptedModel:
    """Answers with the next prepared reply, or raises it; records each prompt."""

    name = "scripted"

    def __init__(self, *replies: dict[str, Any] | Exception) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    def generate[T: BaseModel](self, system: str, prompt: str, schema: type[T]) -> T:
        self.prompts.append(prompt)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return schema.model_validate(reply)


class TestQuestions:
    async def ask(
        self, settings: Settings, wav: bytes, *replies: dict[str, Any] | Exception
    ) -> tuple[FastAPI, ScriptedModel, str]:
        model = ScriptedModel(*replies)
        app = create_app(settings, generator=model)
        async with connect(app) as client:
            meeting_id = await transcribed(app, client, wav)
        return app, model, meeting_id

    async def test_grounded_answer_is_saved_as_history(
        self, settings: Settings, engine: AsyncEngine, wav: bytes
    ) -> None:
        app, model, meeting_id = await self.ask(
            settings,
            wav,
            {"answer": "It came second.", "found": True, "lines": [2, 9]},
            {"answer": "Probably Tuesday.", "found": True, "lines": []},  # cites nothing
        )
        try:
            async with connect(app) as client:
                url = f"/api/meetings/{meeting_id}/questions"
                first = await client.post(url, json={"question": "  What came second? "})
                second = await client.post(url, json={"question": "When is the launch?"})
                history = (await client.get(url)).json()
                segments = (await client.get(f"/api/meetings/{meeting_id}/transcript")).json()
        finally:
            await app.state.engine.dispose()
        assert first.status_code == 201, first.text
        assert model.prompts[0].endswith("Question: What came second?")
        assert "[1] Speaker 1: First.\n[2] Unknown speaker: Second." in model.prompts[0]
        assert (first.json()["answer"], first.json()["found"], first.json()["model"]) == (
            "It came second.",
            True,
            "scripted",
        )
        assert first.json()["segment_ids"] == [segments["segments"][1]["id"]]
        assert (second.json()["answer"], second.json()["found"]) == (
            "The transcript does not answer this.",
            False,
        )
        assert [item["question"] for item in history] == [
            "What came second?",
            "When is the launch?",
        ]

    @pytest.mark.parametrize(
        ("error", "status", "detail"),
        [
            (ModelUnavailableError("Ollama is not running."), 503, "Ollama is not running."),
            (ModelBusyError("Not enough GPU memory."), 503, "Not enough GPU memory."),
            (RuntimeError("cut off"), 502, "The model could not answer. Please try again."),
            (TimeoutError(), 502, "The model could not answer. Please try again."),
        ],
    )
    async def test_model_failures_are_explained_and_not_saved(
        self,
        settings: Settings,
        engine: AsyncEngine,
        wav: bytes,
        error: Exception,
        status: int,
        detail: str,
    ) -> None:
        app, _, meeting_id = await self.ask(settings, wav, error)
        try:
            async with connect(app) as client:
                url = f"/api/meetings/{meeting_id}/questions"
                response = await client.post(url, json={"question": "Why?"})
                assert (response.status_code, response.json()) == (status, {"detail": detail})
                assert (await client.get(url)).json() == []
        finally:
            await app.state.engine.dispose()

    async def test_turned_off_without_a_notes_model(
        self, client: httpx.AsyncClient, wav: bytes, app: FastAPI
    ) -> None:
        meeting_id = await transcribed(app, client, wav)
        response = await client.post(
            f"/api/meetings/{meeting_id}/questions", json={"question": "Why?"}
        )
        assert (response.status_code, response.json()["detail"]) == (
            503,
            "Asking needs a notes model. Set VINXA_NOTES_MODEL.",
        )

    @pytest.mark.parametrize("question", ["", "   ", "x" * 501, "bad\x00"])
    async def test_invalid_questions_are_refused(
        self, client: httpx.AsyncClient, question: str
    ) -> None:
        meeting_id = await create(client)
        url = f"/api/meetings/{meeting_id}/questions"
        assert (await client.post(url, json={"question": question})).status_code == 422

    async def test_unknown_meeting(self, client: httpx.AsyncClient) -> None:
        assert (await client.get(f"/api/meetings/{uuid4()}/questions")).status_code == 404

    async def test_deleting_the_meeting_deletes_its_questions(
        self, settings: Settings, engine: AsyncEngine, wav: bytes
    ) -> None:
        app, _, meeting_id = await self.ask(
            settings, wav, {"answer": "First.", "found": True, "lines": [1]}
        )
        try:
            async with connect(app) as client:
                await client.post(f"/api/meetings/{meeting_id}/questions", json={"question": "Q?"})
                assert (await client.delete(f"/api/meetings/{meeting_id}")).status_code == 204
            async with app.state.sessions() as session:
                assert await session.scalar(select(func.count(MeetingQuestion.id))) == 0
        finally:
            await app.state.engine.dispose()

    async def test_needs_access(self, app: FastAPI) -> None:
        async with connect(app, REMOTE) as remote:
            response = await remote.get(f"/api/meetings/{uuid4()}/questions")
        assert response.status_code in (401, 403)


async def test_first_decoding_is_kept_beside_a_closer_listen(
    app: FastAPI, client: httpx.AsyncClient, wav: bytes
) -> None:
    meeting_id = (await upload(client, wav)).json()["id"]
    queue = JobQueue(app.state.sessions)
    job = await queue.claim(JobKind.TRANSCRIBE)
    assert job is not None
    segments = [
        AsrSegment(" Ship it Friday.", 0, 1, first_text=" Ship it fry day."),
        AsrSegment(" Clear.", 1, 2),
    ]

    async def transcript(session: AsyncSession, revision: int) -> None:
        await TranscriptStore(session).add_final(
            job.meeting_id, job.id, revision, segments, Glossary([]), [None, None]
        )

    await queue.complete(job, {}, transcript)
    body = (await client.get(f"/api/meetings/{meeting_id}/transcript")).json()
    assert [(s["asr_text"], s["first_pass_text"]) for s in body["segments"]] == [
        ("Ship it Friday.", "Ship it fry day."),
        ("Clear.", None),
    ]
