"""Measure live speech recognition speed and GPU memory on this computer.

Usage: uv run python -m evaluation.benchmark_asr AUDIO MODEL:DEVICE:COMPUTE_TYPE [...]

Splits the audio exactly as a live recording would and times each utterance. This measures speed
only; accuracy needs reference transcripts (Phase 6).
"""

import asyncio
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from services.audio.source import SAMPLE_RATE, FileAudioSource
from services.transcription.engine import AsrOptions, ModelUnavailableError
from services.transcription.segmenter import LiveSegmenter, SegmenterConfig, Utterance
from services.transcription.whisper import WhisperTranscriber
from services.vad.silero import SileroVad
from shared.settings import Settings

REPEATS = 3


async def load(path: Path) -> NDArray[np.int16]:
    chunks = [chunk.pcm async for chunk in FileAudioSource(path, 3600 * SAMPLE_RATE).chunks()]
    return np.frombuffer(b"".join(chunks), np.int16)


def utterances(audio: NDArray[np.int16]) -> list[Utterance]:
    segmenter = LiveSegmenter(SileroVad(), SegmenterConfig())
    outputs = segmenter.feed(audio) + segmenter.flush()
    return [item for item in outputs if isinstance(item, Utterance) and item.final]


def gpu_memory_mb() -> int | None:
    """Memory in use on the whole GPU, including other programs."""
    tool = shutil.which("nvidia-smi")
    if tool is None:
        return None
    query = [tool, "--query-gpu=memory.used", "--format=csv,noheader,nounits"]
    output = subprocess.run(query, capture_output=True, text=True, check=True).stdout  # noqa: S603
    return int(output.splitlines()[0])


def measure(preset: str, work: list[Utterance], models_dir: Path) -> None:
    model, device, compute_type = preset.split(":")
    before = gpu_memory_mb()
    began = time.perf_counter()
    try:
        transcriber = WhisperTranscriber(models_dir / model, device, compute_type)
        transcriber.transcribe(work[0].pcm, AsrOptions("en", 1))
    except (ModelUnavailableError, RuntimeError) as error:
        print(f"{preset}: {error}")
        return
    ready = time.perf_counter() - began
    times = []
    for _ in range(REPEATS):
        for utterance in work:
            began = time.perf_counter()
            transcriber.transcribe(utterance.pcm, AsrOptions("en", 1))
            times.append(time.perf_counter() - began)
    after = gpu_memory_mb()
    used = f"{after - before:+d} MB GPU" if before is not None and after is not None else "no GPU"
    spoken = sum(len(u.pcm) for u in work) / SAMPLE_RATE * REPEATS
    print(
        f"{preset}: load and first decode {ready:.1f} s, per utterance median "
        f"{statistics.median(times):.2f} s, max {max(times):.2f} s, "
        f"{sum(times) / spoken:.2f}x real time, {used}"
    )


def main() -> None:
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    work = utterances(asyncio.run(load(Path(sys.argv[1]))))
    lengths = [len(u.pcm) / SAMPLE_RATE for u in work]
    print(f"{len(work)} utterances of {min(lengths):.1f}-{max(lengths):.1f} s, {REPEATS} repeats")
    for preset in sys.argv[2:]:
        measure(preset, work, Settings().models_dir)


if __name__ == "__main__":
    main()
