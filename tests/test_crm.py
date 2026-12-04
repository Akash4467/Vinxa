"""HubSpot connector, tested against a local fake HubSpot (real HTTP; nothing leaves the PC)."""

import json
import threading
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from apps.api.main import create_app
from services.audio.source import SAMPLE_RATE
from services.integrations.hubspot import CrmError, HubSpotClient
from services.meetings.crm import note_body
from shared.schemas.summaries import ActionItemOut, CitedOut, SummaryOut
from shared.settings import Settings
from tests.audio_samples import make_wav, pcm_ramp
from tests.test_api import TestSummary, connect, upload

TOKEN = "pat-test-token"


class FakeHubSpot:
    """Answers like HubSpot's CRM API and remembers every request."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.replies: dict[tuple[str, str], tuple[int, Any]] = {
            ("POST", "/crm/v3/objects/notes"): (201, {"id": "901"}),
        }
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                fake.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "body": body,
                    }
                )
                code, reply = fake.replies.get((self.command, self.path), (200, {}))
                data = json.dumps(reply).encode() if reply is not None else b""
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = handle_any

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def calls(self, method: str, prefix: str = "") -> list[dict[str, Any]]:
        return [r for r in self.requests if r["method"] == method and r["path"].startswith(prefix)]


@pytest.fixture
def hubspot() -> Iterator[FakeHubSpot]:
    fake = FakeHubSpot()
    yield fake
    fake.close()


@pytest.fixture
def client_api(hubspot: FakeHubSpot) -> HubSpotClient:
    return HubSpotClient(TOKEN, hubspot.url)


def summary(**changes: Any) -> SummaryOut:
    values: dict[str, Any] = {
        "id": uuid4(),
        "meeting_id": uuid4(),
        "job_id": uuid4(),
        "summary": "We agreed the launch plan.",
        "topics": [],
        "decisions": [CitedOut(text="Launch on <Friday>", segment_ids=[])],
        "plans": [],
        "questions": [],
        "action_items": [
            ActionItemOut(
                id=uuid4(),
                text="Email Asha",
                owner="Ravi",
                due_text="Monday",
                segment_id=None,
                done=False,
            ),  # fmt: skip
            ActionItemOut(
                id=uuid4(), text="Book room", owner=None, due_text=None, segment_id=None, done=False
            ),
        ],
        "model": "qwen3:4b",
        "dropped_items": 0,
        "created_at": datetime.now(UTC),
    }
    return SummaryOut(**(values | changes))


class TestHubSpotClient:
    async def test_search_sends_the_token_and_reads_names(
        self, client_api: HubSpotClient, hubspot: FakeHubSpot
    ) -> None:
        hubspot.replies[("POST", "/crm/v3/objects/contacts/search")] = (
            200,
            {
                "results": [
                    {
                        "id": "11",
                        "properties": {"firstname": "Asha", "lastname": "Rao", "email": "a@x.in"},
                    },
                    {"id": "12", "properties": {"email": "only@x.in"}},
                    {"id": "13", "properties": {}},
                ]
            },
        )  # fmt: skip
        found = await client_api.search("contacts", "asha")
        assert [(r.id, r.label, r.detail) for r in found] == [
            ("11", "Asha Rao", "a@x.in"),
            ("12", "only@x.in", None),
            ("13", "#13", None),
        ]
        [request] = hubspot.requests
        assert request["auth"] == f"Bearer {TOKEN}"
        assert request["body"] == {
            "query": "asha",
            "limit": 10,
            "properties": ["firstname", "lastname", "email"],
        }

    async def test_add_note_creates_then_links_it(
        self, client_api: HubSpotClient, hubspot: FakeHubSpot
    ) -> None:
        when = datetime(2026, 12, 4, 9, 30, tzinfo=UTC)
        assert await client_api.add_note("deals", "123", "<p>Hi</p>", when) == "901"
        create, link = hubspot.requests
        stamp = str(int(when.timestamp() * 1000))
        assert create["body"] == {
            "properties": {"hs_note_body": "<p>Hi</p>", "hs_timestamp": stamp}
        }
        assert (link["method"], link["path"]) == (
            "PUT",
            "/crm/v4/objects/notes/901/associations/default/deals/123",
        )

    async def test_a_note_that_cannot_be_linked_is_removed(
        self, client_api: HubSpotClient, hubspot: FakeHubSpot
    ) -> None:
        link = "/crm/v4/objects/notes/901/associations/default/contacts/5"
        hubspot.replies[("PUT", link)] = (404, {"message": "no such contact"})
        with pytest.raises(CrmError, match="could not find"):
            await client_api.add_note("contacts", "5", "x", datetime.now(UTC))
        assert [r["path"] for r in hubspot.calls("DELETE")] == ["/crm/v3/objects/notes/901"]

    @pytest.mark.parametrize(
        ("code", "message"), [(401, "refused the token"), (429, "Try again"), (500, "HTTP 500")]
    )
    async def test_errors_are_explained(
        self, client_api: HubSpotClient, hubspot: FakeHubSpot, code: int, message: str
    ) -> None:
        hubspot.replies[("POST", "/crm/v3/objects/deals/search")] = (code, {"message": "no"})
        with pytest.raises(CrmError, match=message):
            await client_api.search("deals", "x")

    async def test_unreachable(self) -> None:
        with pytest.raises(CrmError, match="could not be reached"):
            await HubSpotClient(TOKEN, "http://127.0.0.1:9", timeout=2).search("deals", "x")

    def test_the_token_only_travels_over_https(self) -> None:
        with pytest.raises(ValueError, match="https"):
            HubSpotClient(TOKEN, "http://api.example.com")
        HubSpotClient(TOKEN, "http://127.0.0.1:1")  # a local test server is fine


class TestNoteBody:
    def test_lists_decisions_and_actions_and_escapes_everything(self) -> None:
        when = datetime(2026, 12, 4, 9, 30, tzinfo=UTC)
        body = note_body("Board <call>", when, summary())
        assert "Meeting: Board &lt;call&gt;" in body
        assert "04 Dec 2026, 09:30 UTC" in body
        assert "<li>Launch on &lt;Friday&gt;</li>" in body
        assert "<li>Email Asha (owner: Ravi, due: Monday)</li>" in body
        assert "<li>Book room</li>" in body
        assert "<call>" not in body and "<Friday>" not in body

    def test_leaves_out_empty_sections(self) -> None:
        body = note_body("M", datetime.now(UTC), summary(decisions=[], action_items=[], summary=""))
        assert "Decisions" not in body and "Action items" not in body


@pytest.fixture
def settings(database_url: str, tmp_path: Path, hubspot: FakeHubSpot) -> Settings:
    return Settings(
        database_url=database_url,
        storage_dir=tmp_path / "storage",
        audio_key_file=tmp_path / "audio.key",
        dashboard_dir=tmp_path / "no-dashboard",
        max_upload_bytes=1_000_000,
        max_duration_seconds=20,
        notes_model="",
        access_token=None,
        hubspot_token=TOKEN,
        hubspot_url=hubspot.url,
    )


@pytest.fixture
async def app(settings: Settings, engine: AsyncEngine) -> AsyncIterator[FastAPI]:
    app = create_app(settings)
    yield app
    await app.state.engine.dispose()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with connect(app) as client:
        yield client


@pytest.fixture
def wav(tmp_path: Path) -> bytes:
    return make_wav(tmp_path / "sample.wav", pcm_ramp(2 * SAMPLE_RATE)).read_bytes()


async def meeting_with_notes(app: FastAPI, client: httpx.AsyncClient, wav: bytes) -> str:
    meeting_id: str = (await upload(client, wav)).json()["id"]
    await TestSummary().finish(app, meeting_id, "We agreed the plan.")
    return meeting_id


class TestCrmApi:
    async def test_status_and_search(self, client: httpx.AsyncClient, hubspot: FakeHubSpot) -> None:
        assert (await client.get("/api/crm")).json() == {"provider": "hubspot", "configured": True}
        hubspot.replies[("POST", "/crm/v3/objects/companies/search")] = (
            200,
            {"results": [{"id": "7", "properties": {"name": "Acme", "domain": "acme.in"}}]},
        )
        found = await client.get("/api/crm/records", params={"type": "companies", "q": " acme "})
        assert found.json() == [{"id": "7", "label": "Acme", "detail": "acme.in"}]
        assert hubspot.requests[-1]["body"]["query"] == "acme"
        bad = await client.get("/api/crm/records", params={"type": "tickets", "q": "x"})
        assert bad.status_code == 422
        assert (
            await client.get("/api/crm/records", params={"type": "deals", "q": ""})
        ).status_code == 422

    async def test_hubspot_errors_reach_the_user(
        self, client: httpx.AsyncClient, hubspot: FakeHubSpot
    ) -> None:
        hubspot.replies[("POST", "/crm/v3/objects/deals/search")] = (401, {})
        response = await client.get("/api/crm/records", params={"type": "deals", "q": "x"})
        assert response.status_code == 502
        assert "refused the token" in response.json()["detail"]

    async def test_sends_once_per_record(
        self, app: FastAPI, client: httpx.AsyncClient, hubspot: FakeHubSpot, wav: bytes
    ) -> None:
        meeting_id = await meeting_with_notes(app, client, wav)
        target = {"object_type": "deals", "object_id": "123", "label": "Acme renewal"}
        first = await client.post(f"/api/meetings/{meeting_id}/crm", json=target)
        assert first.status_code == 201, first.text
        note = first.json()
        assert (note["provider"], note["object_id"], note["label"], note["note_id"]) == (
            "hubspot", "123", "Acme renewal", "901",
        )  # fmt: skip
        [created] = hubspot.calls("POST", "/crm/v3/objects/notes")
        assert "<li>Decided</li>" in created["body"]["properties"]["hs_note_body"]

        again = await client.post(f"/api/meetings/{meeting_id}/crm", json=target)
        assert (again.status_code, again.json()["id"]) == (200, note["id"])
        assert len(hubspot.calls("POST", "/crm/v3/objects/notes")) == 1  # not sent twice

        other = await client.post(
            f"/api/meetings/{meeting_id}/crm",
            json={"object_type": "contacts", "object_id": "9", "label": "Asha"},
        )
        assert other.status_code == 201
        sent = (await client.get(f"/api/meetings/{meeting_id}/crm")).json()
        assert [s["label"] for s in sent] == ["Acme renewal", "Asha"]

    async def test_nothing_is_sent_without_notes(
        self, client: httpx.AsyncClient, hubspot: FakeHubSpot, wav: bytes
    ) -> None:
        meeting_id = (await upload(client, wav)).json()["id"]
        target = {"object_type": "deals", "object_id": "1", "label": "X"}
        response = await client.post(f"/api/meetings/{meeting_id}/crm", json=target)
        assert response.status_code == 409
        assert hubspot.requests == []
        assert (await client.post(f"/api/meetings/{uuid4()}/crm", json=target)).status_code == 404

    async def test_a_failed_send_is_not_recorded(
        self, app: FastAPI, client: httpx.AsyncClient, hubspot: FakeHubSpot, wav: bytes
    ) -> None:
        meeting_id = await meeting_with_notes(app, client, wav)
        hubspot.replies[("POST", "/crm/v3/objects/notes")] = (500, {})
        target = {"object_type": "deals", "object_id": "1", "label": "X"}
        assert (
            await client.post(f"/api/meetings/{meeting_id}/crm", json=target)
        ).status_code == 502
        assert (await client.get(f"/api/meetings/{meeting_id}/crm")).json() == []

    @pytest.mark.parametrize(
        "target",
        [
            {"object_type": "deals", "object_id": "12a", "label": "X"},
            {"object_type": "deals", "object_id": "1", "label": "  "},
            {"object_type": "tickets", "object_id": "1", "label": "X"},
        ],
    )
    async def test_rejects_bad_targets(
        self, client: httpx.AsyncClient, hubspot: FakeHubSpot, target: dict[str, str]
    ) -> None:
        response = await client.post(f"/api/meetings/{UUID(int=1)}/crm", json=target)
        assert response.status_code == 422
        assert hubspot.requests == []


async def test_without_a_token_the_connector_is_off(
    database_url: str, tmp_path: Path, engine: AsyncEngine
) -> None:
    settings = Settings(
        database_url=database_url,
        storage_dir=tmp_path / "storage",
        audio_key_file=tmp_path / "audio.key",
        access_token=None,
        hubspot_token=None,
    )
    app = create_app(settings)
    try:
        async with connect(app) as client:
            assert (await client.get("/api/crm")).json()["configured"] is False
            response = await client.get("/api/crm/records", params={"type": "deals", "q": "x"})
            assert response.status_code == 503
            assert "VINXA_HUBSPOT_TOKEN" in response.json()["detail"]
    finally:
        await app.state.engine.dispose()
