import os
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from services.transcription.engine import AsrOptions, AsrSegment, AsrWord, ModelUnavailableError


class WhisperTranscriber:
    """faster-whisper with a model directory downloaded beforehand. Never uses the network."""

    def __init__(self, model_path: Path, device: str, compute_type: str) -> None:
        if not (model_path / "model.bin").is_file():
            raise ModelUnavailableError(
                f"Speech model '{model_path.name}' is not installed. "
                f"Run: uv run python scripts/models.py {model_path.name}"
            )
        if device == "cuda":
            _expose_cuda_libraries()
        from faster_whisper import WhisperModel

        try:
            self._model = WhisperModel(
                str(model_path), device=device, compute_type=compute_type, local_files_only=True
            )
        except (RuntimeError, ValueError) as error:
            raise ModelUnavailableError(
                f"Speech model '{model_path.name}' cannot run on {device} with {compute_type}."
            ) from error

    def transcribe(self, pcm: NDArray[np.int16], options: AsrOptions) -> list[AsrSegment]:
        audio = (pcm / 32768).astype(np.float32)
        language = options.language or self._likeliest(audio, options)
        segments, info = self._model.transcribe(
            audio,
            language=language,
            beam_size=options.beam_size,
            multilingual=language is None,
            word_timestamps=True,
            hotwords=options.hotwords,
            initial_prompt=options.initial_prompt,
            vad_filter=options.skip_silence,
            condition_on_previous_text=False,  # stops an error repeating across segments
        )
        return [
            AsrSegment(
                text=segment.text,
                start=segment.start,
                end=segment.end,
                avg_logprob=segment.avg_logprob,
                no_speech_prob=segment.no_speech_prob,
                language=info.language,
                words=[
                    AsrWord(word.word, float(word.start), float(word.end), float(word.probability))
                    for word in segment.words or []
                ],
            )
            for segment in segments
        ]

    def _likeliest(self, audio: NDArray[np.float32], options: AsrOptions) -> str | None:
        """Restricted detection: otherwise Hindi can be taken for e.g. Icelandic and written so."""
        if not options.languages:
            return None
        _, _, probabilities = self._model.detect_language(audio, vad_filter=options.skip_silence)
        scores = dict(probabilities)
        return max(options.languages, key=lambda code: scores.get(code, 0.0))


def _expose_cuda_libraries() -> None:
    if os.name == "nt" and (cuda := os.environ.get("CUDA_PATH")):
        folder = str(Path(cuda) / "bin")
        if folder not in os.environ["PATH"].split(os.pathsep):
            os.environ["PATH"] = folder + os.pathsep + os.environ["PATH"]
