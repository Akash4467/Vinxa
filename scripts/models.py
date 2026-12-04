"""Download speech models for offline use. Nothing is downloaded at any other time.

Usage: uv run python scripts/models.py NAME

NAME: tiny, base, small, medium, large-v3, large-v3-turbo, diarization or sample.

`sample` fetches a short public-domain recording used by the model tests, and writes it as a WAV
with two seconds of silence added, which the dashboard's browser tests play as the microphone.
`diarization` is gated: accept its terms on Hugging Face first and log in with `hf auth login`
(or set HF_TOKEN). The token is used for this download only.
"""

import hashlib
import os
import sys
import urllib.request
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL = ROOT / ".local"
MODELS = LOCAL / "models"
SAMPLE = LOCAL / "samples" / "jfk.flac"
FAKE_MICROPHONE = LOCAL / "samples" / "jfk-fake-mic.wav"
SAMPLE_URL = "https://raw.githubusercontent.com/openai/whisper/v20240930/tests/jfk.flac"
SAMPLE_SHA256 = "63a4b1e4c1dc655ac70961ffbf518acd249df237e5a0152faae9a4a836949715"

# Repository and commit, as recorded in THIRD_PARTY_LICENSES.md.
REPOSITORIES = {
    "tiny": ("Systran/faster-whisper-tiny", "d90ca5fe26"),
    "base": ("Systran/faster-whisper-base", "ebe41f70d5"),
    "small": ("Systran/faster-whisper-small", "536b066274"),
    "medium": ("Systran/faster-whisper-medium", "08e178d487"),
    "large-v3": ("Systran/faster-whisper-large-v3", "edaa852ec7"),
    "large-v3-turbo": ("deepdml/faster-whisper-large-v3-turbo-ct2", "4df90f7532"),
    "diarization": ("pyannote/speaker-diarization-community-1", "3533c8cf8e"),
}
WHISPER_FILES = [
    "config.json",
    "preprocessor_config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.*",
]
PYANNOTE_FILES = ["config.yaml", "embedding/pytorch_model.bin", "plda/*.npz", "segmentation/*.bin"]


def download_model(name: str) -> Path:
    # The login token stays where `hf auth login` saved it; only the cache leaves the system drive.
    os.environ.setdefault("HF_TOKEN_PATH", str(Path.home() / ".cache" / "huggingface" / "token"))
    # Set before import: the library would otherwise cache on the system drive.
    os.environ["HF_HOME"] = str(LOCAL / "hf")
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    from huggingface_hub import HfApi, snapshot_download

    gated = name == "diarization"
    token = None if gated else False
    repository, commit = REPOSITORIES[name]
    revision = next(
        item.commit_id
        for item in HfApi(token=token).list_repo_commits(repository)
        if item.commit_id.startswith(commit)
    )
    target = MODELS / name
    snapshot_download(
        repository,
        revision=revision,
        local_dir=target,
        token=token,
        allow_patterns=PYANNOTE_FILES if gated else WHISPER_FILES,
    )
    return target


def download_sample() -> Path:
    with urllib.request.urlopen(SAMPLE_URL, timeout=60) as response:  # noqa: S310 (fixed https URL)
        content = response.read()
    digest = hashlib.sha256(content).hexdigest()
    if digest != SAMPLE_SHA256:
        sys.exit(f"The sample does not match its checksum (got {digest}); nothing was saved.")
    SAMPLE.parent.mkdir(parents=True, exist_ok=True)
    SAMPLE.write_bytes(content)
    write_fake_microphone()
    return SAMPLE


def write_fake_microphone() -> None:
    import av

    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    pcm = bytearray()

    def add(frame: av.AudioFrame | None) -> None:
        for out in resampler.resample(frame):
            pcm.extend(bytes(out.planes[0])[: out.samples * 2])

    with av.open(str(SAMPLE)) as container:
        for frame in container.decode(audio=0):
            add(frame)
    add(None)  # flush the resampler
    pcm += bytes(2 * 16000 * 2)  # silence, so each repetition ends as an utterance
    with wave.open(str(FAKE_MICROPHONE), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(16000)
        file.writeframes(bytes(pcm))


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {*REPOSITORIES, "sample"}:
        sys.exit(__doc__)
    print(download_sample() if sys.argv[1] == "sample" else download_model(sys.argv[1]))
