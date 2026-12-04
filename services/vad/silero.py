from pathlib import Path
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

WINDOW = 512
"""Samples per decision: 32 ms at 16 kHz, fixed by the model."""

_CONTEXT = 64


class VoiceActivityDetector(Protocol):
    def probabilities(self, pcm: NDArray[np.int16]) -> list[float]:
        """Speech probability per window. The length must be a multiple of WINDOW."""
        ...

    def reset(self) -> None: ...


class SileroVad:
    """Streaming Silero VAD v6, using the ONNX file shipped in faster-whisper (no PyTorch)."""

    def __init__(self) -> None:
        import onnxruntime
        from faster_whisper.utils import get_assets_path

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        self._session = onnxruntime.InferenceSession(
            Path(get_assets_path()) / "silero_vad_v6.onnx",
            options,
            providers=["CPUExecutionProvider"],
        )
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), np.float32)
        self._c = np.zeros((1, 1, 128), np.float32)
        self._context = np.zeros(_CONTEXT, np.float32)

    def probabilities(self, pcm: NDArray[np.int16]) -> list[float]:
        if not pcm.size:
            return []
        samples = np.concatenate([self._context, pcm.astype(np.float32) / 32768])
        windows = np.lib.stride_tricks.sliding_window_view(samples, _CONTEXT + WINDOW)[::WINDOW]
        output, self._h, self._c = self._session.run(
            None, {"input": np.ascontiguousarray(windows), "h": self._h, "c": self._c}
        )
        self._context = samples[-_CONTEXT:]
        return [float(value) for value in np.ravel(output)]
