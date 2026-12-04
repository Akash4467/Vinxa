"""Encrypt recordings stored before audio encryption was turned on.

Usage: uv run python scripts/encrypt_audio.py      (with the API and worker stopped)

Each file is encrypted next to itself, read back and compared byte for byte, and only then swapped
in, so an interruption never loses a recording. Files already encrypted are left alone.
"""

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.audio.vault import (  # noqa: E402
    AudioCipher,
    EncryptedFile,
    is_encrypted,
    load_or_create_key,
    open_audio,
)
from shared.settings import Settings  # noqa: E402

PIECE = 1024 * 1024
PARTIAL = ".encrypting"


def same_content(plain: Path, encrypted: Path, cipher: AudioCipher) -> bool:
    with plain.open("rb") as left, open_audio(encrypted, "rb", cipher) as right:
        while True:
            a, b = left.read(PIECE), right.read(PIECE)
            if a != b:
                return False
            if not a:
                return True


def encrypt_existing(storage_dir: Path, cipher: AudioCipher) -> list[Path]:
    """Encrypt every plain recording under `storage_dir/meetings`; returns the files encrypted."""
    done = []
    for stale in (storage_dir / "meetings").glob(f"*/*{PARTIAL}"):
        stale.unlink()  # left by an interrupted earlier run; the original is still in place
    for path in sorted((storage_dir / "meetings").glob("*/*.*")):  # original.* and sources.wav
        if path.name.endswith(PARTIAL) or path.stat().st_size == 0 or is_encrypted(path):
            continue
        partial = path.with_name(path.name + PARTIAL)
        with path.open("rb") as source, EncryptedFile.create(partial, cipher) as target:
            shutil.copyfileobj(source, target, PIECE)
            target.flush()
            os.fsync(target.fileno())
        if not same_content(path, partial, cipher):
            partial.unlink()
            raise RuntimeError(
                f"Encrypted copy of {path} did not read back the same; left as it was."
            )
        os.replace(partial, path)
        done.append(path)
    return done


def main() -> None:
    settings = Settings()
    if not settings.audio_encryption:
        sys.exit("Audio encryption is turned off (VINXA_AUDIO_ENCRYPTION=false); nothing to do.")
    cipher = AudioCipher(load_or_create_key(settings.audio_key_file))
    done = encrypt_existing(settings.storage_dir, cipher)
    print(f"Encrypted {len(done)} recording(s).")


if __name__ == "__main__":
    main()
