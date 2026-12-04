"""A second, closer listen to segments the speech model was unsure of.

Every replacement comes from the audio: the segment is decoded again with the sentence before it as
context, its language fixed and a wider beam. The new text is kept only if the model is more
confident in it, and the first decoding is kept beside it.
"""

from dataclasses import replace

import numpy as np
from numpy.typing import NDArray

from services.audio.source import SAMPLE_RATE
from services.transcription.engine import AsrOptions, AsrSegment, AsrWord, Transcriber

PAD_SECONDS = 0.25
"""Audio kept either side of the segment, so its first and last words are not clipped."""
CONTEXT_CHARS = 200
WIDE_BEAM = 10


def relisten(
    segments: list[AsrSegment],
    pcm: NDArray[np.int16],
    transcriber: Transcriber,
    options: AsrOptions,
) -> list[AsrSegment]:
    """`segments` are timed from the start of `pcm`. Runs in the transcriber's thread."""
    if options.relisten_below <= 0:
        return segments
    result: list[AsrSegment] = []
    for segment in segments:
        if unsure(segment, options.relisten_below):
            context = "".join(s.text for s in result)[-CONTEXT_CHARS:].strip()
            segment = listen_again(segment, pcm, transcriber, options, context)
        result.append(segment)
    return result


def unsure(segment: AsrSegment, below: float) -> bool:
    return any(w.probability is not None and w.probability < below for w in segment.words)


def confidence(words: list[AsrWord]) -> float:
    probabilities = [word.probability for word in words if word.probability is not None]
    return sum(probabilities) / len(probabilities) if probabilities else 0.0


def listen_again(
    segment: AsrSegment,
    pcm: NDArray[np.int16],
    transcriber: Transcriber,
    options: AsrOptions,
    context: str,
) -> AsrSegment:
    start = max(0, int((segment.start - PAD_SECONDS) * SAMPLE_RATE))
    end = min(len(pcm), int((segment.end + PAD_SECONDS) * SAMPLE_RATE))
    retry = replace(
        options,
        language=segment.language or options.language,
        beam_size=max(WIDE_BEAM, options.beam_size),
        initial_prompt=context or None,
        skip_silence=False,  # the clip is already speech; trimming it could cut words
        relisten_below=0.0,
    )
    found = transcriber.transcribe(pcm[start:end], retry)
    offset = start / SAMPLE_RATE
    words = [
        replace(word, start=word.start + offset, end=word.end + offset)
        for again in found
        for word in again.words
    ]
    text = "".join(again.text for again in found)
    # A prompt can make Whisper repeat itself; far more words than before is not a closer listen.
    if (
        not text.strip()
        or text.strip() == segment.text.strip()
        or len(words) > 2 * len(segment.words) + 2
        or confidence(words) <= confidence(segment.words)
    ):
        return segment
    logprobs = [again.avg_logprob for again in found if again.avg_logprob is not None]
    return replace(
        segment,
        text=text,
        words=words,
        avg_logprob=sum(logprobs) / len(logprobs) if logprobs else None,
        first_text=segment.text,
    )
