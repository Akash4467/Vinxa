"""An evaluation set: `manifest.jsonl` with one recording per line, paths relative to it.

    {"id": "standup-1", "audio": "standup-1.wav", "language": "hi",
     "reference": "the exact words spoken", "speakers": "standup-1.rttm"}

`language` ("en", "hi" or null to detect) and `speakers` (an RTTM file of who spoke when) are
optional. Write the reference as you want the transcript to read, Hindi words in Devanagari:
a reference in another script than the output counts every word as wrong.
"""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from evaluation.metrics import Turn
from shared.schemas.meetings import Language


class Clip(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    audio: Path
    reference: str = Field(min_length=1)
    language: Language | None = None
    speakers: Path | None = None


def load_manifest(path: Path) -> list[Clip]:
    """Clips with paths made absolute. Raises ValueError naming the line that is wrong."""
    clips: list[Clip] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            clip = Clip.model_validate_json(line)
        except ValueError as error:
            raise ValueError(f"{path.name} line {number}: {error}") from error
        clip = clip.model_copy(
            update={
                "audio": path.parent / clip.audio,
                "speakers": path.parent / clip.speakers if clip.speakers else None,
            }
        )
        for file in (clip.audio, clip.speakers):
            if file is not None and not file.is_file():
                raise ValueError(f"{path.name} line {number}: {file} does not exist")
        if clip.id in {seen.id for seen in clips}:
            raise ValueError(f"{path.name} line {number}: id '{clip.id}' is used twice")
        clips.append(clip)
    return clips


def read_rttm(path: Path) -> list[Turn]:
    """SPEAKER <file> <channel> <start> <duration> <NA> <NA> <speaker> ..."""
    turns = []
    for line in path.read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if fields and fields[0] == "SPEAKER":
            start, duration = float(fields[3]), float(fields[4])
            turns.append(Turn(fields[7], start, start + duration))
    return turns
