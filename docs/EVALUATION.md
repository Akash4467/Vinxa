# Evaluation

Measures the final pass with the same code and settings as the worker (`.env`), on recordings
whose correct transcript you have written out. Nothing leaves this computer.

```
uv run python -m evaluation.sample_set                 # small check set (English only)
uv run --group diarization python -m evaluation.run .local/evaluation/sample/manifest.jsonl --speakers
uv run python -m evaluation.run MANIFEST --relisten-below 0   # compare with the closer listen off
```

## Your own recordings

Put the recordings and a `manifest.jsonl` in a folder under `.local/` (ignored by Git). One line per
recording, paths relative to the manifest:

```
{"id": "standup-1", "audio": "standup-1.wav", "language": "hi", "reference": "आज का plan यह है ...", "speakers": "standup-1.rttm"}
```

- `reference`: every word actually said, in whichever script is natural to you: "aaj ka plan
  theek hai" and "आज का plan ठीक है" both work. The exact WER compares letters, so a word in the
  other script than the transcript counts as wrong there; WER\* accepts either script.
- `language`: `"en"`, `"hi"`, or leave it out to detect, as for a meeting with no language set.
- `speakers` (optional): an RTTM file of who spoke when, one line per turn:
  `SPEAKER standup-1 1 <start s> <duration s> <NA> <NA> <name> <NA> <NA>`. Names are matched to
  "Speaker 1", "Speaker 2"... automatically.

A useful first set: 5-10 recordings of 1-3 minutes each, made on this laptop's microphone, with
English, Hindi and mixed speech, one and several speakers, quiet and noisy rooms. Writing a reference
takes about 5-10 minutes per minute of speech.

## What is reported

| Column | Meaning |
|---|---|
| WER | Word error rate: substituted + missing + extra words over reference words, after case, punctuation and apostrophes are removed. "5" against "five" counts as an error. |
| CER | The same over characters with spaces removed, kinder to Hindi spelling variants and words split differently. |
| WER\* | WER where a word right in either script counts as right ("plan" = प्लान, "meeting" = मीटिंग, "aaj" = आज). Approximate: both sides are romanized and lose vowel length, aspiration, w/v, ph/f and a final silent e. It misses English spellings that are not phonetic ("friday" against फ्राइडे still counts as wrong) and joins a few Hindi words (कर, करे). Use it beside WER, not instead. |
| DER, labels shown | Speaker error of the labels the dashboard shows (each segment's speaker over its time), 10 ms frames, no collar. |
| wrong | The part of DER where speech has the wrong speaker; the rest is speech said to start or stop at another time. |
| DER, pyannote turns | The same for pyannote's own turns, before they are matched to transcript segments. |
| RTF | Processing time over audio time (0.1 = ten times faster than real time), models already loaded. |
| re-listened | Segments where the closer listen kept a new decoding. |

The results JSON in `.local/evaluation/` has every transcript, to see what went wrong.

## Results

2026-11-29, RTX 3050 6 GB, `large-v3-turbo` int8_float16 on CUDA, beam 5, re-listen below 0.5,
pyannote community-1 batch 4. Sample set only: two English clips, 41 s. **Not a result for Indian
English, Hindi or real meetings.**

| Recording | Seconds | WER | CER | WER\* | DER labels (wrong) | DER pyannote (wrong) | RTF |
|---|---|---|---|---|---|---|---|
| jfk | 11.0 | 0.0% | 0.0% | 0.0% | - | - | 0.18 |
| pyannote-call (2 speakers, phone) | 30.0 | 1.2% | 1.3% | 1.2% | 20.5% (1.6%) | 10.3% (1.4%) | 0.07 |

- The labels shown get the speaker wrong for only 1.6% of speech; most of their 20.5% DER is
  pauses inside transcript segments counted as speech. Scoring word times instead gave 25.1%, the
  gaps between words then counting as missed speech, so neither timing is a fair DER on its own.
- No segment was re-listened: turbo was confident throughout.

Not measured yet: live latency end to end (speed alone is in MODELS.md), words lost where five-
minute chunks are cut, and summary consistency (only citation validity is automatic).
