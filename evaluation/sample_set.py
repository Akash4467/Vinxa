"""Build a small evaluation set from audio that comes with references, to check the harness.

Usage: uv run python -m evaluation.sample_set   (writes .local/evaluation/sample/manifest.jsonl)

- jfk: the JFK clip from `scripts/models.py sample`; one speaker, studio quality, English.
- pyannote: pyannote's bundled two-speaker phone call with its own transcript and speaker times
  (needs `uv sync --group diarization`).
Neither is Indian English or Hindi: add your own recordings to a manifest for that.
"""

import importlib.util
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / ".local" / "evaluation" / "sample"
JFK = ROOT / ".local" / "samples" / "jfk.flac"
JFK_TEXT = (
    "And so, my fellow Americans, ask not what your country can do for you, "
    "ask what you can do for your country."
)


def main() -> int:
    TARGET.mkdir(parents=True, exist_ok=True)
    clips = []
    if JFK.is_file():
        shutil.copyfile(JFK, TARGET / "jfk.flac")
        clips.append({"id": "jfk", "audio": "jfk.flac", "language": "en", "reference": JFK_TEXT})
    else:
        print("Skipping jfk: run `uv run python scripts/models.py sample` first.", file=sys.stderr)
    spec = importlib.util.find_spec("pyannote.audio")
    if spec and spec.submodule_search_locations:
        sample = Path(spec.submodule_search_locations[0]) / "sample"
        for name in ("sample.wav", "sample.rttm"):
            shutil.copyfile(sample / name, TARGET / f"pyannote-{name}")
        # STM: file channel speaker start end words...
        lines = (sample / "sample.stm").read_text(encoding="utf-8").splitlines()
        text = " ".join(" ".join(line.split()[5:]) for line in lines if line.strip())
        clips.append(
            {
                "id": "pyannote-call",
                "audio": "pyannote-sample.wav",
                "language": "en",
                "reference": text,
                "speakers": "pyannote-sample.rttm",
            }
        )
    else:
        print("Skipping pyannote: run `uv sync --group diarization` first.", file=sys.stderr)
    manifest = TARGET / "manifest.jsonl"
    manifest.write_text("".join(json.dumps(clip) + "\n" for clip in clips), encoding="utf-8")
    print(f"{len(clips)} recordings in {manifest}")
    return 0 if clips else 1


if __name__ == "__main__":
    sys.exit(main())
