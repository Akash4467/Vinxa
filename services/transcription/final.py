"""Transcription of a whole recording after it ends, in bounded memory."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace

import numpy as np
from numpy.typing import NDArray

from services.audio.source import BYTES_PER_SAMPLE, SAMPLE_RATE, AudioSource
from services.transcription.engine import AsrOptions, AsrSegment, Transcriber
from services.transcription.relisten import relisten
from services.vad.silero import WINDOW, VoiceActivityDetector

CHUNK_SAMPLES = 300 * SAMPLE_RATE
SEARCH_SAMPLES = 20 * SAMPLE_RATE
"""A chunk is cut at the quietest moment of its last 20 seconds."""


async def transcribe_recording(
    source: AudioSource,
    transcriber: Transcriber,
    vad: VoiceActivityDetector,
    options: AsrOptions,
    progress: Callable[[int], Awaitable[None]],
    chunk_samples: int = CHUNK_SAMPLES,
    search_samples: int = SEARCH_SAMPLES,
) -> list[AsrSegment]:
    """Segments timed from the start of the recording.

    The audio is decoded in chunks of about five minutes, so an hour needs about 20 MB instead of
    230 MB. `progress` receives the number of samples transcribed so far.
    """
    segments: list[AsrSegment] = []
    pending = bytearray()
    done = 0

    def listen(pcm: NDArray[np.int16]) -> list[AsrSegment]:
        return relisten(transcriber.transcribe(pcm, options), pcm, transcriber, options)

    async def decode(pcm: NDArray[np.int16]) -> None:
        nonlocal done
        results = await asyncio.to_thread(listen, pcm)
        segments.extend(shifted(result, done / SAMPLE_RATE) for result in results)
        done += len(pcm)
        await progress(done)

    async for chunk in source.chunks():
        pending += chunk.pcm
        while len(pending) >= chunk_samples * BYTES_PER_SAMPLE:
            pcm = np.frombuffer(bytes(pending[: chunk_samples * BYTES_PER_SAMPLE]), np.int16)
            cut = await asyncio.to_thread(quietest_cut, pcm, vad, search_samples)
            await decode(pcm[:cut])
            del pending[: cut * BYTES_PER_SAMPLE]
    if pending:
        await decode(np.frombuffer(bytes(pending), np.int16))
    return segments


def quietest_cut(pcm: NDArray[np.int16], vad: VoiceActivityDetector, search_samples: int) -> int:
    """Sample position of the least speech-like window within the last `search_samples`."""
    start = len(pcm) - search_samples
    vad.reset()
    probabilities = vad.probabilities(pcm[start:])
    return start + int(np.argmin(probabilities)) * WINDOW + WINDOW // 2


def shifted(segment: AsrSegment, seconds: float) -> AsrSegment:
    return replace(
        segment,
        start=segment.start + seconds,
        end=segment.end + seconds,
        words=[
            replace(word, start=word.start + seconds, end=word.end + seconds)
            for word in segment.words
        ],
    )
