import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from pydantic import BaseModel

from services.intelligence.ollama import ModelBusyError, OllamaGenerator
from services.transcription.engine import ModelUnavailableError


class Answer(BaseModel):
    summary: str


class FakeOllama:
    """Records each request body and answers with `status` and `reply`."""

    def __init__(self) -> None:
        self.status = 200
        self.reply: dict[str, Any] = {
            "message": {"content": '{"summary": "ok"}'},
            "done_reason": "stop",
        }
        self.requests: list[tuple[str, dict[str, Any]]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                fake.requests.append((self.path, json.loads(body)))
                payload = json.dumps(fake.reply).encode()
                self.send_response(fake.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


@pytest.fixture
def ollama() -> Iterator[FakeOllama]:
    fake = FakeOllama()
    thread = threading.Thread(target=fake.server.serve_forever, daemon=True)
    thread.start()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def generator(url: str, model: str = "qwen3:4b") -> OllamaGenerator:
    return OllamaGenerator(url, model, 8192, timeout=5)


class TestRequests:
    def test_asks_for_schema_output_without_keeping_the_model_loaded(
        self, ollama: FakeOllama
    ) -> None:
        answer = generator(ollama.url + "/").generate("system text", "prompt text", Answer)
        assert answer == Answer(summary="ok")
        [(path, body)] = ollama.requests
        assert path == "/api/chat"
        assert body["model"] == "qwen3:4b"
        assert body["messages"] == [
            {"role": "system", "content": "system text"},
            {"role": "user", "content": "prompt text"},
        ]
        assert body["format"] == Answer.model_json_schema()
        assert (body["stream"], body["think"], body["keep_alive"]) == (False, False, 0)
        assert body["options"] == {"temperature": 0, "num_ctx": 8192}

    def test_missing_model_explains_how_to_install_it(self, ollama: FakeOllama) -> None:
        ollama.status, ollama.reply = 404, {"error": "model 'qwen3:4b' not found"}
        with pytest.raises(ModelUnavailableError, match="ollama pull qwen3:4b"):
            generator(ollama.url).generate("s", "p", Answer)

    def test_other_server_errors_can_be_retried(self, ollama: FakeOllama) -> None:
        ollama.status, ollama.reply = 500, {"error": "llama-server terminated"}
        with pytest.raises(RuntimeError, match="HTTP 500"):
            generator(ollama.url).generate("s", "p", Answer)

    def test_out_of_gpu_memory_is_explained_and_still_retried(self, ollama: FakeOllama) -> None:
        """Ollama's real reply when the speech models hold the GPU (seen 2026-11-29)."""
        ollama.status = 500
        ollama.reply = {
            "error": "llama-server reported out-of-memory during startup: cudaMalloc"
            " failed: out of memory"
        }
        with pytest.raises(ModelBusyError, match="Not enough GPU memory") as raised:
            generator(ollama.url).generate("s", "p", Answer)
        assert isinstance(raised.value, RuntimeError)  # the worker retries RuntimeErrors

    @pytest.mark.parametrize(
        "reply",
        [
            {"message": {"content": '{"summary": "cut'}, "done_reason": "length"},
            {"message": {"content": "not json"}, "done_reason": "stop"},
            {"message": {"content": '{"other": 1}'}, "done_reason": "stop"},
            {"done_reason": "stop"},
        ],
    )
    def test_unusable_answers_are_errors(self, ollama: FakeOllama, reply: dict[str, Any]) -> None:
        ollama.reply = reply
        with pytest.raises(RuntimeError, match="answer"):
            generator(ollama.url).generate("s", "p", Answer)

    def test_ollama_not_running(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with pytest.raises(ModelUnavailableError, match="Ollama is not running"):
            generator(f"http://127.0.0.1:{port}").generate("s", "p", Answer)


class TestRefused:
    @pytest.mark.parametrize(
        "url",
        [
            "http://192.168.1.5:11434",
            "http://ollama.example.com",
            "https://127.0.0.1:11434",
            "file:///x",
        ],
    )
    def test_only_this_computer(self, url: str) -> None:
        with pytest.raises(ValueError, match="loopback"):
            generator(url)

    @pytest.mark.parametrize("model", ["gpt-oss:120b-cloud", "qwen3-coder:480b-cloud", "x:cloud"])
    def test_cloud_models(self, model: str) -> None:
        with pytest.raises(ValueError, match="Cloud models"):
            generator("http://localhost:11434", model)

    def test_local_names_are_accepted(self) -> None:
        assert generator("http://[::1]:11434", "qwen3:4b").name == "qwen3:4b"
