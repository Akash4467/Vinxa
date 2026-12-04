"""Score the final pass on an evaluation set, with the same code and settings as the worker.

Usage: uv run python -m evaluation.run MANIFEST [--relisten-below X] [--speakers] [--out FILE]

Prints word error rate (WER), character error rate (CER), WER in either script (WER*), speaker
error (DER, with --speakers and
an RTTM file) and speed (real-time factor: processing time / audio time) per recording and in
total, and writes every transcript to a JSON file for inspection. Results stay on this computer.
"""

import argparse
import asyncio
import json
import sys
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

import numpy as np

from evaluation.dataset import Clip, load_manifest, read_rttm
from evaluation.metrics import (
    Errors,
    SpeakerErrors,
    Turn,
    any_script_errors,
    char_errors,
    speaker_errors,
    word_errors,
)
from services.audio.source import SAMPLE_RATE, FileAudioSource
from services.diarization.engine import Diarizer, SpeakerTurn, assign_speakers
from services.transcription.engine import AsrOptions, AsrSegment, Transcriber
from services.transcription.final import transcribe_recording
from services.transcription.whisper import WhisperTranscriber
from services.vad.silero import SileroVad
from shared.settings import Settings

MAX_SAMPLES = 4 * 3600 * SAMPLE_RATE


@dataclass(frozen=True, slots=True)
class Result:
    id: str
    seconds: float
    processing_seconds: float
    words: Errors
    chars: Errors
    any_script: Errors
    """WER that accepts a word in either script (approximate: evaluation/script.py)."""
    speakers: SpeakerErrors | None
    """Speaker labels as shown: each transcript segment's speaker over the segment's time."""
    diarizer: SpeakerErrors | None
    """pyannote's own speaker turns, before they are matched to transcript segments."""
    relistened: int
    """Segments where a closer listen replaced the first decoding."""
    hypothesis: str

    @property
    def rtf(self) -> float:
        return self.processing_seconds / self.seconds if self.seconds else 0.0


async def score(
    clip: Clip, transcriber: Transcriber, options: AsrOptions, diarizer: Diarizer | None
) -> Result:
    source = FileAudioSource(clip.audio, MAX_SAMPLES)
    done = 0

    async def progress(samples: int) -> None:
        nonlocal done
        done = samples

    began = time.perf_counter()
    segments = await transcribe_recording(
        source, transcriber, SileroVad(), replace(options, language=clip.language), progress
    )
    processing = time.perf_counter() - began
    hypothesis = " ".join(segment.text.strip() for segment in segments)
    speakers = raw = None
    if diarizer and clip.speakers:
        pcm = b"".join([chunk.pcm async for chunk in source.chunks()])  # as the worker does
        turns = await asyncio.to_thread(diarizer.diarize, np.frombuffer(pcm, np.int16))
        reference = read_rttm(clip.speakers)
        speakers = speaker_errors(reference, labelled(segments, turns))
        raw = speaker_errors(reference, [Turn(t.speaker, t.start, t.end) for t in turns])
    return Result(
        clip.id,
        done / SAMPLE_RATE,
        processing,
        word_errors(clip.reference, hypothesis),
        char_errors(clip.reference, hypothesis),
        any_script_errors(clip.reference, hypothesis),
        speakers,
        raw,
        sum(segment.first_text is not None for segment in segments),
        hypothesis,
    )


def labelled(segments: list[AsrSegment], turns: list[SpeakerTurn]) -> list[Turn]:
    """What users see: each segment's speaker label over the segment's time.

    Pauses inside a segment then count as false alarms; word times instead would count the gaps
    between words as missed (both tried on the pyannote sample, 2026-11-29). Compare `confused`.
    """
    return [
        Turn(speaker, segment.start, segment.end)
        for segment, speaker in zip(segments, assign_speakers(segments, turns), strict=True)
        if speaker is not None
    ]


def rate(errors: Errors | None) -> str:
    return "     -" if errors is None else f"{errors.rate:6.1%}"


def speakers(errors: SpeakerErrors | None) -> str:
    """DER, then the share given the wrong speaker."""
    if errors is None:
        return "     -      -"
    return f"{rate(errors.total)} {rate(errors.confusion)}"


def total[E: (Errors, SpeakerErrors)](errors: list[E | None], zero: E) -> E | None:
    known = [e for e in errors if e is not None]
    return sum(known, zero) if known else None


async def main(arguments: argparse.Namespace) -> int:
    settings = Settings()
    try:
        clips = load_manifest(arguments.manifest)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
    relisten = arguments.relisten_below
    if relisten is None:
        relisten = settings.final_relisten_below
    options = AsrOptions(
        beam_size=settings.final_beam_size,
        skip_silence=True,
        languages=tuple(settings.languages),
        relisten_below=relisten,
    )
    transcriber = WhisperTranscriber(
        settings.models_dir / settings.final_model,
        settings.final_device,
        settings.final_compute_type,
    )
    diarizer: Diarizer | None = None
    if arguments.speakers:
        from services.diarization.pyannote import PyannoteDiarizer

        diarizer = PyannoteDiarizer(
            settings.models_dir / "diarization",
            settings.diarization_device,
            settings.diarization_batch_size,
        )
    setup = (
        f"{settings.final_model} on {settings.final_device} ({settings.final_compute_type}), "
        f"beam {options.beam_size}, re-listen below {relisten}"
    )
    print(setup)
    print(
        f"{'':54} {'labels shown':13} {'pyannote turns'}\n"
        f"{'recording':24} {'seconds':>8} {'WER':>6} {'CER':>6} {'WER*':>6} "
        f"{'DER':>6} {'wrong':>6} {'DER':>6} {'wrong':>6} {'RTF':>6} re-listened"
    )
    results = []
    for clip in clips:
        r = await score(clip, transcriber, options, diarizer)
        results.append(r)
        print(
            f"{r.id[:24]:24} {r.seconds:8.1f} {rate(r.words)} {rate(r.chars)} {rate(r.any_script)} "
            f"{speakers(r.speakers)} {speakers(r.diarizer)} {r.rtf:6.2f} {r.relistened}"
        )
    seconds = sum(r.seconds for r in results)
    print(
        f"{'total':24} {seconds:8.1f} {rate(total([r.words for r in results], Errors(0, 0)))} "
        f"{rate(total([r.chars for r in results], Errors(0, 0)))} "
        f"{rate(total([r.any_script for r in results], Errors(0, 0)))} "
        f"{speakers(total([r.speakers for r in results], SpeakerErrors(0, 0, 0, 0)))} "
        f"{speakers(total([r.diarizer for r in results], SpeakerErrors(0, 0, 0, 0)))}"
    )

    out = (
        arguments.out or Path(".local/evaluation") / f"results-{datetime.now():%Y%m%d-%H%M%S}.json"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    report = {"setup": setup, "results": [asdict(r) | {"rtf": r.rtf} for r in results]}
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("WER*: a word counts as right in either script, e.g. 'plan' for प्लान (approximate).")
    print(f"Transcripts written to {out}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Score the final pass on an evaluation set.")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--relisten-below", type=float, help="override VINXA_FINAL_RELISTEN_BELOW")
    parser.add_argument("--speakers", action="store_true", help="also score speaker labels")
    parser.add_argument("--out", type=Path, help="results JSON (default: .local/evaluation/)")
    sys.exit(asyncio.run(main(parser.parse_args())))
