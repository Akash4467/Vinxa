from ipaddress import ip_address
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from shared.schemas.meetings import Language


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VINXA_", env_file=".env", extra="ignore")

    database_url: SecretStr
    storage_dir: Path = Path("storage")
    audio_encryption: bool = True
    """New recordings and uploads are stored encrypted (AES-256-GCM, services/audio/vault.py)."""
    audio_key_file: Path = Path(".local/keys/audio.key")
    hubspot_token: SecretStr | None = None
    """HubSpot private app token; without it the "Send to HubSpot" button is hidden."""
    hubspot_url: str = "https://api.hubapi.com"
    """Protected by Windows DPAPI for this user; losing it makes encrypted recordings unreadable."""

    host: str = "127.0.0.1"
    port: int = 8000
    access_token: SecretStr | None = Field(default=None, min_length=16)
    allowed_hosts: list[str] = ["localhost", "127.0.0.1"]
    allowed_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    max_upload_bytes: int = Field(default=1024**3, gt=0)
    max_duration_seconds: int = Field(default=4 * 3600, gt=0)

    languages: list[Language] = ["en", "hi"]
    """Languages to choose from when a meeting has none set; [] allows all that Whisper knows."""
    models_dir: Path = Path(".local/models")
    dashboard_dir: Path = Path("apps/dashboard/out")
    live_model: str = "base"
    live_device: Literal["cpu", "cuda"] = "cpu"
    live_compute_type: str = "int8"
    live_beam_size: int = Field(default=1, ge=1, le=10)
    max_live_sessions: int = Field(default=1, ge=1)

    final_model: str = "small"
    final_device: Literal["cpu", "cuda"] = "cpu"
    final_compute_type: str = "int8"
    final_beam_size: int = Field(default=5, ge=1, le=10)
    final_relisten_below: float = Field(default=0.5, ge=0, le=1)
    """A segment with a word less likely than this is decoded again; 0 turns it off."""

    diarization: bool = False
    diarization_device: Literal["cpu", "cuda"] = "cpu"
    diarization_batch_size: int = Field(default=4, ge=1, le=32)

    notes_model: str = "qwen3:4b"
    """Ollama model for summaries and action items; empty turns meeting notes off."""
    ollama_url: str = "http://127.0.0.1:11434"
    notes_context_tokens: int = Field(default=8192, ge=2048, le=131072)

    @model_validator(mode="after")
    def require_token_on_network(self) -> Self:
        if not is_loopback(self.host) and self.access_token is None:
            raise ValueError("VINXA_ACCESS_TOKEN is required when VINXA_HOST is not loopback")
        return self
