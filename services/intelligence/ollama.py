import json
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from services.transcription.engine import ModelUnavailableError
from shared.settings import Settings, is_loopback


class ModelBusyError(RuntimeError):
    """Temporary, so the worker retries it. The message is safe to show to users."""


class OllamaGenerator:
    """Ollama on this computer only. Cloud models and remote hosts are refused."""

    def __init__(self, url: str, model: str, context_tokens: int, timeout: float = 600) -> None:
        parts = urlsplit(url)
        if parts.scheme != "http" or not is_loopback(parts.hostname or ""):
            raise ValueError("Ollama must be reached over http on a loopback address")
        if model.endswith("cloud"):  # e.g. "gpt-oss:120b-cloud" runs on Ollama's servers
            raise ValueError("Cloud models are not allowed; choose a local model")
        self._url = url.rstrip("/") + "/api/chat"
        self.name = self._model = model
        self._context_tokens = context_tokens
        self._timeout = timeout

    def generate[T: BaseModel](self, system: str, prompt: str, schema: type[T]) -> T:
        reply = self._post(
            {
                "model": self._model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "format": schema.model_json_schema(),
                "stream": False,
                "think": False,
                "keep_alive": 0,  # frees GPU memory for the speech models
                "options": {"temperature": 0, "num_ctx": self._context_tokens},
            }
        )
        if reply.get("done_reason") == "length":
            raise RuntimeError("The model's answer was cut off.")
        try:
            return schema.model_validate_json(reply["message"]["content"])
        except (KeyError, TypeError, ValidationError) as error:
            raise RuntimeError("The model's answer did not match the expected format.") from error

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 (scheme checked in __init__)
            self._url, json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                result: dict[str, Any] = json.load(response)
                return result
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise ModelUnavailableError(
                    f"Model '{self._model}' is not installed. Run: ollama pull {self._model}"
                ) from error
            if "out of memory" in error.read().decode(errors="replace").lower():
                raise ModelBusyError(
                    "Not enough GPU memory for the notes model right now, for example while a "
                    "recording is being transcribed. Try again in a minute."
                ) from error
            raise RuntimeError(f"Ollama answered with HTTP {error.code}.") from error
        except urllib.error.URLError as error:
            if isinstance(error.reason, ConnectionRefusedError):
                raise ModelUnavailableError(
                    "Ollama is not running. Start it and try again."
                ) from error
            raise


def notes_generator(settings: Settings) -> OllamaGenerator | None:
    """The configured notes model, or None when meeting notes are turned off."""
    if not settings.notes_model:
        return None
    return OllamaGenerator(settings.ollama_url, settings.notes_model, settings.notes_context_tokens)
