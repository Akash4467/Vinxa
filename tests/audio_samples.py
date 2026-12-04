"""Generated audio for tests."""

import struct
import wave
from pathlib import Path

import av
from av.audio.resampler import AudioResampler
from av.audio.stream import AudioStream


def pcm_ramp(samples: int) -> bytes:
    """Non-repeating, never-zero samples, so misplaced audio is detectable."""
    return struct.pack(f"<{samples}h", *(i % 30000 + 1 for i in range(samples)))


def make_wav(path: Path, pcm: bytes, rate: int = 16000, channels: int = 1) -> Path:
    with wave.open(str(path), "wb") as file:
        file.setframerate(rate)
        file.setnchannels(channels)
        file.setsampwidth(2)
        file.writeframes(pcm)
    return path


def make_audio(path: Path, codec: str, seconds: int, rate: int, channels: int) -> Path:
    wav = make_wav(path.with_suffix(".src"), pcm_ramp(seconds * rate * channels), rate, channels)
    with av.open(str(wav), format="wav") as source, av.open(str(path), "w") as target:
        stream = target.add_stream(codec, rate=rate)
        assert isinstance(stream, AudioStream)
        resampler = AudioResampler(
            format=stream.codec_context.format or "s16", layout="stereo", rate=rate
        )
        for frame in (*source.decode(audio=0), None):
            for resampled in resampler.resample(frame):
                target.mux(stream.encode(resampled))
        target.mux(stream.encode(None))
    return path
