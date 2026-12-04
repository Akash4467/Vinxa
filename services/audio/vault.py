"""Audio encrypted at rest with AES-256-GCM in independent blocks.

Blocks let a recording grow while it is captured, have its WAV header rewritten at the end and be
read at any offset by the player, without decrypting the whole file.

File:     header | block 0 | block 1 | ...
header  = b"VNXA", version (u8), 3 zero bytes, block size (u32 LE), file id (16 random bytes)
block i = nonce (12 random bytes, new on every write) | ciphertext | tag (16 bytes)

The associated data is the file id and the block index, so blocks cannot be moved between positions
or files unnoticed. Every block holds `block size` bytes except the last, whose length follows from
the file size. The key is protected by Windows DPAPI for the current user
(see `load_or_create_key`).
"""

import io
import os
import struct
import sys
from collections.abc import Buffer, Callable
from pathlib import Path
from typing import BinaryIO, cast

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"VNXA"
VERSION = 1
BLOCK_SIZE = 64 * 1024
NONCE_SIZE = 12
TAG_SIZE = 16
KEY_SIZE = 32
_HEADER = struct.Struct("<4sB3xI16s")


class EncryptedAudioError(Exception):
    """Damaged audio, or the key does not match it. Safe to show to users."""


class AudioCipher:
    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_SIZE:
            raise ValueError("The audio key must be 32 bytes.")
        self._aead = AESGCM(key)

    def seal(self, file_id: bytes, index: int, plaintext: bytes) -> bytes:
        nonce = os.urandom(NONCE_SIZE)
        return nonce + self._aead.encrypt(nonce, plaintext, file_id + index.to_bytes(8, "little"))

    def open(self, file_id: bytes, index: int, sealed: bytes) -> bytes:
        nonce, ciphertext = sealed[:NONCE_SIZE], sealed[NONCE_SIZE:]
        try:
            return self._aead.decrypt(nonce, ciphertext, file_id + index.to_bytes(8, "little"))
        except InvalidTag as error:
            raise EncryptedAudioError(
                "The recording is damaged or was encrypted with another key."
            ) from error


class EncryptedFile(io.RawIOBase):
    """A readable, writable, seekable view of the plaintext of an encrypted file."""

    def __init__(self, raw: BinaryIO, cipher: AudioCipher, writable: bool) -> None:
        super().__init__()
        self._raw = raw
        self._cipher = cipher
        self._writable = writable
        header = raw.read(_HEADER.size)
        magic, version, block_size, file_id = _HEADER.unpack(header)
        if magic != MAGIC or version != VERSION:
            raise EncryptedAudioError("Unknown encrypted audio format.")
        self._block_size: int = block_size
        self._stride = NONCE_SIZE + block_size + TAG_SIZE
        self._file_id: bytes = file_id
        data = raw.seek(0, os.SEEK_END) - _HEADER.size
        full, rest = divmod(data, self._stride)
        if 0 < rest <= NONCE_SIZE + TAG_SIZE:
            raise EncryptedAudioError("The recording is damaged (cut inside a block).")
        self._size: int = full * self._block_size + (rest - NONCE_SIZE - TAG_SIZE if rest else 0)
        self._position = 0
        self._cached: int | None = None
        self._block = bytearray()
        self._dirty = False

    @classmethod
    def create(cls, path: Path, cipher: AudioCipher) -> "EncryptedFile":
        raw = path.open("w+b")
        raw.write(_HEADER.pack(MAGIC, VERSION, BLOCK_SIZE, os.urandom(16)))
        raw.seek(0)
        return cls(raw, cipher, writable=True)

    @property
    def size(self) -> int:
        return self._size

    def readable(self) -> bool:
        return True

    def writable(self) -> bool:
        return self._writable

    def seekable(self) -> bool:
        return True

    def fileno(self) -> int:
        return self._raw.fileno()

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self._position, os.SEEK_END: self._size}[whence]
        if base + offset < 0:
            raise ValueError("negative seek position")
        self._position = base + offset
        return self._position

    def readinto(self, buffer: Buffer) -> int:
        view = memoryview(buffer).cast("B")
        done = 0
        while done < len(view) and self._position < self._size:
            index, start = divmod(self._position, self._block_size)
            block = self._load(index)
            count = min(len(view) - done, len(block) - start, self._size - self._position)
            view[done : done + count] = block[start : start + count]
            done += count
            self._position += count
        return done

    def write(self, data: Buffer) -> int:
        if not self._writable:
            raise io.UnsupportedOperation("not writable")
        payload = memoryview(data).cast("B")
        if self._position > self._size:
            target = self._position
            self._position = self._size
            self._write_zeros(target - self._size)
        written = 0
        while written < len(payload):
            index, start = divmod(self._position, self._block_size)
            block = self._load(index)
            count = min(len(payload) - written, self._block_size - start)
            if start > len(block):
                block.extend(bytes(start - len(block)))
            block[start : start + count] = payload[written : written + count]
            self._dirty = True
            written += count
            self._position += count
            self._size = max(self._size, self._position)
        return written

    def truncate(self, size: int | None = None) -> int:
        size = self._position if size is None else size
        if size > self._size:
            position = self._position
            self._position = self._size
            self._write_zeros(size - self._size)
            self._position = position
            return size
        self.flush()
        if size < self._size:
            blocks, rest = divmod(size, self._block_size)
            kept = bytes(self._load(blocks)[:rest]) if rest else b""
            self._raw.truncate(_HEADER.size + blocks * self._stride)
            self._cached, self._block, self._dirty = (
                (blocks, bytearray(kept), True) if rest else (None, bytearray(), False)
            )
            self.flush()  # re-encrypts the shortened last block
            self._size = size
        return size

    def flush(self) -> None:
        if self.closed:
            return
        if self._dirty and self._cached is not None:
            self._raw.seek(_HEADER.size + self._cached * self._stride)
            self._raw.write(self._cipher.seal(self._file_id, self._cached, bytes(self._block)))
            self._dirty = False
        self._raw.flush()

    def close(self) -> None:
        if self.closed:
            return
        try:
            super().close()  # flushes the last block first
        finally:
            self._raw.close()

    def _write_zeros(self, count: int) -> None:
        while count > 0:
            step = min(count, self._block_size)
            self.write(bytes(step))
            count -= step

    def _load(self, index: int) -> bytearray:
        if self._cached == index:
            return self._block
        self.flush()
        block = bytearray()
        if index * self._block_size < self._size:
            self._raw.seek(_HEADER.size + index * self._stride)
            sealed = self._raw.read(self._stride)
            block = bytearray(self._cipher.open(self._file_id, index, sealed))
        self._cached, self._block, self._dirty = index, block, False
        return block


def is_encrypted(path: Path) -> bool:
    with path.open("rb") as file:
        return file.read(len(MAGIC)) == MAGIC


def open_audio(path: Path, mode: str, cipher: AudioCipher | None) -> BinaryIO:
    """Open stored audio. "rb" reads encrypted and older plain files alike; "r+b" (created if
    missing) and "wb" encrypt new files when a cipher is given, and keep an existing plain file
    plain.
    """
    if mode not in ("rb", "r+b", "wb"):
        raise ValueError(f"unsupported mode {mode!r}")
    exists = path.exists() and path.stat().st_size > 0
    if mode == "wb" or not exists:
        if mode == "rb":
            return path.open("rb")  # missing: the usual FileNotFoundError; empty: reads nothing
        if cipher is None:
            return path.open("w+b" if mode == "r+b" else "wb")
        return cast(BinaryIO, EncryptedFile.create(path, cipher))
    if not is_encrypted(path):
        return cast(BinaryIO, path.open(mode))
    if cipher is None:
        raise EncryptedAudioError("The recording is encrypted, but audio encryption is turned off.")
    raw = cast(BinaryIO, path.open(mode))
    return cast(BinaryIO, EncryptedFile(raw, cipher, writable=mode == "r+b"))


Opener = Callable[[Path, str], BinaryIO]
"""How audio files are opened: `AudioStorage.open` for stored audio, `open_plain` otherwise."""


def open_plain(path: Path, mode: str) -> BinaryIO:
    return open_audio(path, mode, None)


def plaintext_size(path: Path, cipher: AudioCipher | None) -> int:
    if not is_encrypted(path):
        return path.stat().st_size
    with open_audio(path, "rb", cipher) as file:
        return file.seek(0, os.SEEK_END)


def load_cipher(enabled: bool, key_file: Path) -> AudioCipher | None:
    """The cipher for new audio, or None when encryption is turned off."""
    return AudioCipher(load_or_create_key(key_file)) if enabled else None


def load_or_create_key(path: Path) -> bytes:
    """The audio key, protected by Windows DPAPI: only this Windows user on this computer can
    read it.

    A missing file gets a new random key. An existing file is never replaced, because every
    recording encrypted with it would become unreadable; if it cannot be read, this fails.
    """
    if path.exists():
        return _dpapi(path.read_bytes(), protect=False)
    key = os.urandom(KEY_SIZE)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".tmp")
    partial.write_bytes(_dpapi(key, protect=True))
    os.replace(partial, path)
    return key


def _dpapi(data: bytes, protect: bool) -> bytes:
    if sys.platform != "win32":
        raise OSError("Audio encryption needs Windows (DPAPI); set VINXA_AUDIO_ENCRYPTION=false.")
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    source = ctypes.create_string_buffer(data, len(data))
    blob_in = Blob(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_char)))
    blob_out = Blob()
    no_prompt = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(blob_in), "Vinxa audio key", None, None, None, no_prompt,
            ctypes.byref(blob_out),
        )  # fmt: skip
    else:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, no_prompt, ctypes.byref(blob_out)
        )
    if not ok:
        raise OSError(
            "The audio key could not be "
            + ("protected" if protect else "read; it belongs to another Windows user or computer")
            + f" (error {ctypes.get_last_error()})."
        )
    try:
        return ctypes.string_at(blob_out.data, blob_out.size)
    finally:
        kernel32.LocalFree(blob_out.data)
