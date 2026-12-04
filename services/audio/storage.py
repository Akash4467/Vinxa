import shutil
from pathlib import Path
from typing import BinaryIO
from uuid import UUID, uuid4

from services.audio.vault import AudioCipher, open_audio, plaintext_size


class AudioStorage:
    """Owns the audio directory. Every file name is generated here, never taken from a client.

    With a cipher, new audio is written encrypted; older plain files stay readable.
    """

    def __init__(self, root: Path, cipher: AudioCipher | None = None) -> None:
        self._root = root.resolve()
        self._cipher = cipher
        self._meetings = self._root / "meetings"
        self._incoming = self._root / "incoming"
        self._deleting = self._root / "deleting"
        for folder in (self._meetings, self._incoming, self._deleting):
            folder.mkdir(parents=True, exist_ok=True)

    def open(self, path: Path, mode: str) -> BinaryIO:
        """ "rb", "r+b" (created if missing) or "wb"; see `open_audio`."""
        return open_audio(path, mode, self._cipher)

    def size(self, path: Path) -> int:
        """Size of the audio itself, without encryption overhead."""
        return plaintext_size(path, self._cipher)

    def new_incoming(self) -> Path:
        return self._incoming / f"{uuid4()}.part"

    def original(self, meeting_id: UUID, extension: str) -> Path:
        return self._meetings / str(meeting_id) / f"original.{extension}"

    def sources(self, meeting_id: UUID) -> Path:
        """Microphone and computer audio as two channels, when the desktop app recorded them."""
        return self._meetings / str(meeting_id) / "sources.wav"

    def adopt(self, incoming: Path, meeting_id: UUID, extension: str) -> Path:
        target = self.original(meeting_id, extension)
        target.parent.mkdir()
        return incoming.rename(target)

    def relative(self, path: Path) -> str:
        return path.relative_to(self._root).as_posix()

    def resolve(self, relative_path: str) -> Path:
        path = (self._root / relative_path).resolve()
        if not path.is_relative_to(self._meetings):
            raise ValueError("Stored audio path is outside the storage directory")
        return path

    def stage_deletion(self, meeting_id: UUID) -> Path | None:
        """Move audio aside in one step. Raises PermissionError on Windows if a file is open."""
        source = self._meetings / str(meeting_id)
        if not source.exists():
            return None
        return source.rename(self._deleting / str(meeting_id))

    def undo_deletion(self, staged: Path) -> None:
        staged.rename(self._meetings / staged.name)

    def purge(self, staged: Path) -> None:
        shutil.rmtree(staged)

    def purge_leftovers(self) -> None:
        """Remove unfinished uploads and interrupted deletions.

        shortcut: safe only while one API process uses this directory; add file ages before
        running several.
        """
        for staged in self._deleting.iterdir():
            self.purge(staged)
        for partial in self._incoming.iterdir():
            partial.unlink()
