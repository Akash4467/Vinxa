import os
import sys
from pathlib import Path

import pytest

from services.audio.vault import (
    BLOCK_SIZE,
    NONCE_SIZE,
    TAG_SIZE,
    AudioCipher,
    EncryptedAudioError,
    EncryptedFile,
    is_encrypted,
    load_or_create_key,
    open_audio,
    plaintext_size,
)

HEADER = 28
STRIDE = NONCE_SIZE + BLOCK_SIZE + TAG_SIZE


@pytest.fixture
def cipher() -> AudioCipher:
    return AudioCipher(os.urandom(32))


def write_chunks(path: Path, cipher: AudioCipher, data: bytes, size: int = 3200) -> None:
    with EncryptedFile.create(path, cipher) as file:
        for start in range(0, len(data), size):
            file.write(data[start : start + size])
            file.flush()


def read_all(path: Path, cipher: AudioCipher) -> bytes:
    with open_audio(path, "rb", cipher) as file:
        return file.read()


class TestEncryptedFile:
    def test_round_trip_and_random_access_across_blocks(
        self, tmp_path: Path, cipher: AudioCipher
    ) -> None:
        data = os.urandom(3 * BLOCK_SIZE + 1234)
        path = tmp_path / "a.wav"
        write_chunks(path, cipher, data)
        assert read_all(path, cipher) == data
        with open_audio(path, "rb", cipher) as file:
            for offset in (0, BLOCK_SIZE - 3, BLOCK_SIZE, 2 * BLOCK_SIZE + 77, len(data) - 5):
                file.seek(offset)
                assert file.read(10) == data[offset : offset + 10]
            assert file.seek(0, os.SEEK_END) == len(data)

    def test_rewriting_keeps_content_and_never_reuses_a_nonce(
        self, tmp_path: Path, cipher: AudioCipher
    ) -> None:
        path = tmp_path / "a.wav"
        data = bytearray(os.urandom(2 * BLOCK_SIZE + 10))
        write_chunks(path, cipher, bytes(data))
        first_nonce = path.read_bytes()[HEADER : HEADER + NONCE_SIZE]
        with open_audio(path, "r+b", cipher) as file:
            file.seek(4)
            file.write(b"HDR!")  # like the WAV header update at the end of a recording
        data[4:8] = b"HDR!"
        assert read_all(path, cipher) == bytes(data)
        assert path.read_bytes()[HEADER : HEADER + NONCE_SIZE] != first_nonce

    def test_grows_with_zeros_and_shrinks_exactly(
        self, tmp_path: Path, cipher: AudioCipher
    ) -> None:
        path = tmp_path / "a.wav"
        write_chunks(path, cipher, b"x" * 100)
        with open_audio(path, "r+b", cipher) as file:
            file.truncate(BLOCK_SIZE + 50)
            file.seek(BLOCK_SIZE + 60)
            file.write(b"end")  # past the end: the gap is zero-filled
        assert read_all(path, cipher) == b"x" * 100 + bytes(BLOCK_SIZE - 50) + bytes(10) + b"end"
        with open_audio(path, "r+b", cipher) as file:
            file.truncate(BLOCK_SIZE + 2)
        assert read_all(path, cipher) == b"x" * 100 + bytes(BLOCK_SIZE - 98)
        assert plaintext_size(path, cipher) == BLOCK_SIZE + 2
        with open_audio(path, "r+b", cipher) as file:
            file.truncate(BLOCK_SIZE)
        assert read_all(path, cipher) == b"x" * 100 + bytes(BLOCK_SIZE - 100)
        assert path.stat().st_size == HEADER + STRIDE

    def test_no_plaintext_on_disk(self, tmp_path: Path, cipher: AudioCipher) -> None:
        path = tmp_path / "a.wav"
        write_chunks(path, cipher, b"RIFF-VINXA-SECRET" * 5000)
        raw = path.read_bytes()
        assert b"VINXA-SECRET" not in raw
        assert b"RIFF" not in raw
        assert is_encrypted(path)

    def test_detects_tampering_swapped_blocks_and_a_wrong_key(
        self, tmp_path: Path, cipher: AudioCipher
    ) -> None:
        path = tmp_path / "a.wav"
        write_chunks(path, cipher, os.urandom(3 * BLOCK_SIZE))
        raw = bytearray(path.read_bytes())

        flipped = tmp_path / "flipped.wav"
        damaged = bytearray(raw)
        damaged[HEADER + STRIDE + 100] ^= 1
        flipped.write_bytes(damaged)
        with pytest.raises(EncryptedAudioError, match="damaged"):
            read_all(flipped, cipher)

        swapped = tmp_path / "swapped.wav"
        first, second = raw[HEADER : HEADER + STRIDE], raw[HEADER + STRIDE : HEADER + 2 * STRIDE]
        swapped.write_bytes(raw[:HEADER] + second + first + raw[HEADER + 2 * STRIDE :])
        with pytest.raises(EncryptedAudioError):
            read_all(swapped, cipher)

        with pytest.raises(EncryptedAudioError, match="another key"):
            read_all(path, AudioCipher(os.urandom(32)))

    def test_a_file_cut_inside_a_block_is_refused(
        self, tmp_path: Path, cipher: AudioCipher
    ) -> None:
        path = tmp_path / "a.wav"
        write_chunks(path, cipher, os.urandom(BLOCK_SIZE + 10))
        path.write_bytes(path.read_bytes()[: HEADER + STRIDE + 5])
        with pytest.raises(EncryptedAudioError, match="cut"):
            read_all(path, cipher)


class TestOpenAudio:
    def test_older_plain_files_stay_readable_and_plain(
        self, tmp_path: Path, cipher: AudioCipher
    ) -> None:
        path = tmp_path / "old.wav"
        path.write_bytes(b"RIFF....plain")
        assert read_all(path, cipher) == b"RIFF....plain"
        with open_audio(path, "r+b", cipher) as file:
            file.seek(0, os.SEEK_END)
            file.write(b"+more")
        assert path.read_bytes() == b"RIFF....plain+more"
        assert plaintext_size(path, cipher) == len(b"RIFF....plain+more")

    def test_new_files_are_encrypted_when_a_key_is_set(
        self, tmp_path: Path, cipher: AudioCipher
    ) -> None:
        for mode in ("r+b", "wb"):
            path = tmp_path / f"new-{mode[0]}.wav"
            with open_audio(path, mode, cipher) as file:
                file.write(b"RIFFdata")
            assert is_encrypted(path)
            assert read_all(path, cipher) == b"RIFFdata"

    def test_without_a_key_new_files_are_plain_and_encrypted_ones_refused(
        self, tmp_path: Path, cipher: AudioCipher
    ) -> None:
        plain = tmp_path / "plain.wav"
        with open_audio(plain, "r+b", None) as file:
            file.write(b"RIFF")
        assert plain.read_bytes() == b"RIFF"
        secret = tmp_path / "secret.wav"
        write_chunks(secret, cipher, b"RIFF")
        with pytest.raises(EncryptedAudioError, match="turned off"):
            open_audio(secret, "rb", None)

    def test_missing_file_for_reading(self, tmp_path: Path, cipher: AudioCipher) -> None:
        with pytest.raises(FileNotFoundError):
            open_audio(tmp_path / "none.wav", "rb", cipher)


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows only")
class TestKey:
    def test_created_once_protected_and_never_replaced(self, tmp_path: Path) -> None:
        path = tmp_path / "keys" / "audio.key"
        key = load_or_create_key(path)
        assert len(key) == 32
        assert key not in path.read_bytes()  # stored protected, not raw
        assert load_or_create_key(path) == key

        path.write_bytes(b"not a dpapi blob")
        with pytest.raises(OSError, match="could not be read"):
            load_or_create_key(path)
        assert (
            path.read_bytes() == b"not a dpapi blob"
        )  # a bad key file is reported, not overwritten


class TestEncryptExisting:
    def test_encrypts_plain_recordings_once_and_keeps_their_content(
        self, tmp_path: Path, cipher: AudioCipher
    ) -> None:
        from scripts.encrypt_audio import encrypt_existing

        meetings = tmp_path / "meetings"
        old = meetings / "a" / "original.wav"
        old.parent.mkdir(parents=True)
        content = os.urandom(2 * BLOCK_SIZE + 99)
        old.write_bytes(content)
        new = meetings / "b" / "original.mp3"
        new.parent.mkdir()
        write_chunks(new, cipher, b"ID3already")
        stale = meetings / "a" / "original.wav.encrypting"
        stale.write_bytes(b"half")

        assert encrypt_existing(tmp_path, cipher) == [old]
        assert is_encrypted(old)
        assert read_all(old, cipher) == content
        assert read_all(new, cipher) == b"ID3already"
        assert not stale.exists()
        assert encrypt_existing(tmp_path, cipher) == []  # running again changes nothing
