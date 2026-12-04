import os
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from services.audio.source import SAMPLE_RATE
from services.diarization.engine import SpeakerTurn
from services.transcription.engine import ModelUnavailableError

# pyannote sends usage data to its servers unless this is set before it is imported.
os.environ["PYANNOTE_METRICS_ENABLED"] = "false"
os.environ["HF_HUB_OFFLINE"] = "1"


class PyannoteDiarizer:
    """pyannote community-1 from a directory downloaded beforehand. Never uses the network."""

    def __init__(self, model_path: Path, device: str, batch_size: int) -> None:
        """Batch 8 needed 9 GB of GPU memory on Windows, batch 4 needed 240 MB (docs/MODELS.md)."""
        if not (model_path / "config.yaml").is_file():
            raise ModelUnavailableError(
                "Speaker model is not installed. Run: uv run python scripts/models.py diarization"
            )
        try:
            import torch
            from pyannote.audio import Pipeline
        except ImportError as error:
            raise ModelUnavailableError(
                "Speaker labels need extra packages. Run: uv sync --group diarization"
            ) from error
        try:
            pipeline = Pipeline.from_pretrained(model_path)
            if pipeline is None:
                raise ValueError("no pipeline in the model directory")
            pipeline.embedding_batch_size = pipeline.segmentation_batch_size = batch_size
            self._pipeline = pipeline.to(torch.device(device))
        except (RuntimeError, ValueError, OSError) as error:
            raise ModelUnavailableError(f"Speaker model cannot run on {device}.") from error
        self._torch = torch

    def diarize(self, pcm: NDArray[np.int16]) -> list[SpeakerTurn]:
        # shortcut: the whole recording is held as float32 (230 MB per hour) because pyannote's own
        # file reader needs FFmpeg DLLs that Windows lacks; stream once those are available.
        waveform = self._torch.from_numpy(pcm.astype(np.float32) / 32768).unsqueeze(0)
        output: Any = self._pipeline({"waveform": waveform, "sample_rate": SAMPLE_RATE})
        return [
            SpeakerTurn(speaker, turn.start, turn.end)
            for turn, speaker in output.exclusive_speaker_diarization
        ]
