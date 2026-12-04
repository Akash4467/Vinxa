import io
import os
import wave
from contextlib import aclosing
from pathlib import Path
from typing import Any
from uuid import uuid4

import av
import numpy as np
import pytest

from services.audio.browser import mix
from services.audio.recording import ChannelView, RecordingWriter
from services.audio.source import (
    SAMPLE_RATE,
    AudioChunk,
    AudioTooLongError,
    FileAudioSource,
    InvalidAudioError,
    detect_format,
)
from services.audio.storage import AudioStorage
from services.audio.vault import AudioCipher
from tests.audio_samples import make_audio, make_wav, pcm_ramp

HOUR = 3600 * SAMPLE_RATE


async def decode(path: Path, max_samples: int = HOUR) -> list[AudioChunk]:
    return [chunk async for chunk in FileAudioSource(path, max_samples).chunks()]


def read_wav(path: Path) -> bytes:
    with wave.open(str(path)) as file:
        assert (file.getframerate(), file.getnchannels(), file.getsampwidth()) == (16000, 1, 2)
        return bytes(file.readframes(file.getnframes()))


class TestFileAudioSource:
    @pytest.mark.parametrize(
        ("extension", "codec"),
        [
            ("wav", "pcm_s16le"),
            ("mp3", "libmp3lame"),
            ("flac", "flac"),
            ("ogg", "libopus"),
            ("webm", "libopus"),
            ("m4a", "aac"),
        ],
    )
    async def test_decodes_supported_formats_to_contract(
        self, tmp_path: Path, extension: str, codec: str
    ) -> None:
        path = make_audio(tmp_path / f"in.{extension}", codec, seconds=2, rate=48000, channels=2)
        assert detect_format(path).extension == extension

        chunks = await decode(path)

        expected_offset = 0
        for chunk in chunks:
            assert chunk.sample_offset == expected_offset
            expected_offset += chunk.samples
        assert expected_offset == pytest.approx(2 * SAMPLE_RATE, abs=SAMPLE_RATE // 10)
        assert any(any(chunk.pcm) for chunk in chunks)

    async def test_16khz_mono_wav_is_bit_exact(self, tmp_path: Path) -> None:
        pcm = pcm_ramp(SAMPLE_RATE)
        path = make_wav(tmp_path / "in.wav", pcm)
        assert b"".join(chunk.pcm for chunk in await decode(path)) == pcm

    async def test_stops_at_maximum_length(self, tmp_path: Path) -> None:
        path = make_wav(tmp_path / "in.wav", pcm_ramp(SAMPLE_RATE))
        with pytest.raises(AudioTooLongError):
            await decode(path, max_samples=SAMPLE_RATE - 1)

    async def test_abandoning_iteration_releases_the_file(self, tmp_path: Path) -> None:
        path = make_wav(tmp_path / "in.wav", pcm_ramp(SAMPLE_RATE))
        async with aclosing(FileAudioSource(path, HOUR).chunks()) as chunks:
            await anext(chunks)
        path.unlink()

    @pytest.mark.parametrize(
        "content",
        [
            b"",
            b"plain text, not audio",
            b"#EXTM3U\n#EXTINF:1,\nfile:///C:/Windows/win.ini\n",
            b"ffconcat version 1.0\nfile secret.wav\n",
            b"RIFF\x00\x00\x00\x00WAVE" + b"garbage" * 20,
            b"fLaC" + b"\x00" * 200,
            b"\x1a\x45\xdf\xa3" + b"\x00" * 200,
            b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 200,
        ],
    )
    async def test_rejects_invalid_content(self, tmp_path: Path, content: bytes) -> None:
        path = tmp_path / "bad.wav"
        path.write_bytes(content)
        with pytest.raises(InvalidAudioError):
            await decode(path)

    async def test_never_lets_ffmpeg_guess_the_format(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened = []
        real_open = av.open

        def spy(file: str, **options: Any) -> Any:
            opened.append(options)
            return real_open(file, **options)

        monkeypatch.setattr(av, "open", spy)
        await decode(make_wav(tmp_path / "in.mp3", pcm_ramp(100)))
        assert opened == [{"mode": "r", "format": "wav"}]

    async def test_rejects_video_without_audio(self, tmp_path: Path) -> None:
        path = tmp_path / "silent.webm"
        with av.open(str(path), "w", format="matroska") as container:
            stream = container.add_stream("libvpx", rate=1)
            stream.width = stream.height = 16
            stream.pix_fmt = "yuv420p"
            container.mux(stream.encode(av.VideoFrame(16, 16, "yuv420p")))
            container.mux(stream.encode())
        with pytest.raises(InvalidAudioError, match="no audio"):
            await decode(path)


class TestAudioChunk:
    def test_rejects_partial_sample(self) -> None:
        with pytest.raises(InvalidAudioError):
            AudioChunk(0, b"\x00")

    def test_rejects_negative_offset(self) -> None:
        with pytest.raises(InvalidAudioError):
            AudioChunk(-1, b"")


class TestRecordingWriter:
    def test_writes_contiguous_chunks(self, tmp_path: Path) -> None:
        path, pcm = tmp_path / "r.wav", pcm_ramp(300)
        with RecordingWriter(path, HOUR) as writer:
            for start in range(0, 300, 100):
                assert writer.write(AudioChunk(start, pcm[start * 2 : (start + 100) * 2])) is None
            assert writer.finalize() == path.stat().st_size
        assert read_wav(path) == pcm

    def test_ignores_duplicates_and_keeps_only_the_new_tail(self, tmp_path: Path) -> None:
        path, pcm = tmp_path / "r.wav", pcm_ramp(300)
        with RecordingWriter(path, HOUR) as writer:
            writer.write(AudioChunk(0, pcm[:400]))
            writer.write(AudioChunk(0, pcm[:400]))
            writer.write(AudioChunk(50, pcm[100:200]))
            writer.write(AudioChunk(100, pcm[200:600]))
            assert writer.samples == 300
            writer.finalize()
        assert read_wav(path) == pcm

    @pytest.mark.parametrize("skip_kind", [None, "user_pause"])
    def test_fills_missing_range_and_reports_it(
        self, tmp_path: Path, skip_kind: str | None
    ) -> None:
        path, pcm = tmp_path / "r.wav", pcm_ramp(100)
        with RecordingWriter(path, HOUR) as writer:
            writer.write(AudioChunk(0, pcm))
            filled = writer.write(AudioChunk(500, pcm, skip_kind))
            assert filled is not None
            assert (filled.start_sample, filled.end_sample) == (100, 500)
            assert filled.skip_kind == skip_kind
            writer.finalize()
        assert read_wav(path) == pcm + bytes(800) + pcm

    @pytest.mark.parametrize("torn_bytes", [0, 1])
    def test_resumes_after_crash_without_finalize(self, tmp_path: Path, torn_bytes: int) -> None:
        path, pcm = tmp_path / "r.wav", pcm_ramp(300)
        with RecordingWriter(path, HOUR) as writer:
            writer.write(AudioChunk(0, pcm[:400]))
        with path.open("ab") as file:
            file.write(b"\x7f" * torn_bytes)

        with RecordingWriter(path, HOUR) as writer:
            assert writer.samples == 200
            writer.write(AudioChunk(100, pcm[200:]))
            writer.finalize()
        assert read_wav(path) == pcm

    def test_data_is_visible_before_finalize(self, tmp_path: Path) -> None:
        path = tmp_path / "r.wav"
        with RecordingWriter(path, HOUR) as writer:
            writer.write(AudioChunk(0, pcm_ramp(100)))
            assert path.stat().st_size == 44 + 200

    def test_limit_blocks_huge_offset_without_filling_disk(self, tmp_path: Path) -> None:
        path = tmp_path / "r.wav"
        with RecordingWriter(path, 1000) as writer:
            with pytest.raises(AudioTooLongError):
                writer.write(AudioChunk(2**60, pcm_ramp(1)))
            assert path.stat().st_size == 44

    def test_refuses_to_overwrite_another_file(self, tmp_path: Path) -> None:
        path = tmp_path / "r.wav"
        path.write_bytes(b"important notes " * 10)
        with pytest.raises(InvalidAudioError):
            RecordingWriter(path, HOUR)
        assert path.read_bytes() == b"important notes " * 10

    def test_finalize_without_audio_is_valid_wav(self, tmp_path: Path) -> None:
        path = tmp_path / "r.wav"
        with RecordingWriter(path, HOUR) as writer:
            writer.finalize()
        assert read_wav(path) == b""


class TestAudioStorage:
    def test_adopt_resolve_and_delete(self, tmp_path: Path) -> None:
        storage, meeting_id = AudioStorage(tmp_path), uuid4()
        incoming = storage.new_incoming()
        incoming.write_bytes(b"audio")

        stored = storage.adopt(incoming, meeting_id, "wav")
        assert storage.resolve(storage.relative(stored)).read_bytes() == b"audio"

        staged = storage.stage_deletion(meeting_id)
        assert staged is not None and not stored.exists()
        storage.undo_deletion(staged)
        assert stored.exists()

        staged = storage.stage_deletion(meeting_id)
        assert staged is not None
        storage.purge(staged)
        assert not staged.exists()

    def test_staging_a_meeting_without_audio_is_a_no_op(self, tmp_path: Path) -> None:
        assert AudioStorage(tmp_path).stage_deletion(uuid4()) is None

    @pytest.mark.parametrize("path", ["../secret", "meetings/../../x", "incoming/x", "C:/Windows"])
    def test_rejects_paths_outside_meetings(self, tmp_path: Path, path: str) -> None:
        with pytest.raises(ValueError):
            AudioStorage(tmp_path).resolve(path)

    def test_purge_leftovers_keeps_meeting_audio(self, tmp_path: Path) -> None:
        storage = AudioStorage(tmp_path)
        kept = storage.original(uuid4(), "wav")
        kept.parent.mkdir()
        kept.write_bytes(b"keep")
        storage.new_incoming().write_bytes(b"partial")
        removed_id = uuid4()
        storage.original(removed_id, "wav").parent.mkdir()
        staged = storage.stage_deletion(removed_id)

        storage.purge_leftovers()

        assert kept.exists()
        assert staged is not None and not staged.exists()
        assert not any((tmp_path / "incoming").iterdir())


class TestEncryptedStorage:
    """Stored audio goes through `AudioStorage.open`; with a key it is encrypted on disk."""

    @pytest.fixture
    def storage(self, tmp_path: Path) -> AudioStorage:
        return AudioStorage(tmp_path / "storage", AudioCipher(os.urandom(32)))

    async def test_live_recording_is_encrypted_and_decodes_like_plain(
        self, storage: AudioStorage, tmp_path: Path
    ) -> None:
        pcm = pcm_ramp(3 * SAMPLE_RATE)
        path = storage.original(uuid4(), "wav")
        with RecordingWriter(path, HOUR, storage.open) as writer:
            for start in range(0, len(pcm), 3200):
                writer.write(AudioChunk(start // 2, pcm[start : start + 3200]))
        with RecordingWriter(path, HOUR, storage.open) as writer:  # reopened, as after a restart
            assert writer.samples == 3 * SAMPLE_RATE
            writer.finalize()
        assert b"RIFF" not in path.read_bytes()
        chunks = [c async for c in FileAudioSource(path, HOUR, storage.open).chunks()]
        assert b"".join(c.pcm for c in chunks) == pcm
        assert detect_format(path, storage.open).extension == "wav"

    async def test_compressed_upload_decodes_through_encryption(
        self, storage: AudioStorage, tmp_path: Path
    ) -> None:
        plain = make_audio(tmp_path / "a.mp3", "libmp3lame", 2, 44100, 2)
        stored = tmp_path / "storage" / "incoming" / "a.part"
        with storage.open(stored, "wb") as file:
            file.write(plain.read_bytes())
        encrypted = [c.pcm async for c in FileAudioSource(stored, HOUR, storage.open).chunks()]
        assert encrypted == [c.pcm for c in await decode(plain)]
        assert storage.size(stored) == plain.stat().st_size

    async def test_damaged_encrypted_audio_is_invalid_audio(self, storage: AudioStorage) -> None:
        path = storage.original(uuid4(), "wav")
        with RecordingWriter(path, HOUR, storage.open) as writer:
            writer.write(AudioChunk(0, pcm_ramp(SAMPLE_RATE)))
            writer.finalize()
        raw = bytearray(path.read_bytes())
        raw[40] ^= 1
        path.write_bytes(raw)
        with pytest.raises(InvalidAudioError, match="damaged"):
            [c async for c in FileAudioSource(path, HOUR, storage.open).chunks()]


class TestSeparateTracks:
    def test_mix_sums_and_clips(self) -> None:
        stereo = np.array([[1000, 2000], [30000, 10000], [-30000, -10000]], "<i2").tobytes()
        assert np.frombuffer(mix(stereo), "<i2").tolist() == [3000, 32767, -32768]

    def test_chunk_sources_must_match_the_mix(self) -> None:
        with pytest.raises(InvalidAudioError, match="same samples"):
            AudioChunk(0, b"\x00\x00", sources=b"\x00\x00")

    def test_two_channel_writer_resumes_and_finalizes(self, tmp_path: Path) -> None:
        path = tmp_path / "sources.wav"
        stereo = np.arange(2 * 3200, dtype="<i2").tobytes()  # 3200 frames
        with RecordingWriter(path, HOUR, channels=2) as writer:
            assert writer.write(AudioChunk(0, stereo[:6400])) is None
            assert writer.samples == 1600
        with RecordingWriter(path, HOUR, channels=2) as writer:
            assert writer.samples == 1600
            writer.write(AudioChunk(1600, stereo[6400:]))
            assert writer.samples == 3200
            writer.finalize()
        with wave.open(str(path)) as file:
            assert (file.getnchannels(), file.getnframes()) == (2, 3200)
            assert file.readframes(3200) == stereo
        with RecordingWriter(path, HOUR, channels=2) as writer, pytest.raises(InvalidAudioError):
            writer.write(AudioChunk(3200, b"\x00\x00"))  # half a frame

    def test_channel_view_reads_one_channel_as_mono_wav_at_any_offset(self, tmp_path: Path) -> None:
        path = tmp_path / "sources.wav"
        left = np.arange(0, 1000, dtype="<i2")
        right = -left
        with RecordingWriter(path, HOUR, channels=2) as writer:
            writer.write(AudioChunk(0, np.column_stack([left, right]).astype("<i2").tobytes()))
            writer.finalize()
        for channel, expected in ((0, left), (1, right)):
            with ChannelView(path.open("rb"), channel) as view:
                whole = view.read()
                assert view.size == len(whole) == 44 + 2000
                with wave.open(io.BytesIO(whole)) as file:
                    assert file.getnchannels() == 1
                    assert file.readframes(1000) == expected.tobytes()
                for start, count in ((0, 10), (43, 4), (45, 3), (1001, 7), (2040, 100)):
                    view.seek(start)
                    assert view.read(count) == whole[start : start + count]
