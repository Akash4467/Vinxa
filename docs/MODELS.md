# Model configurations

**Recommended** means untested here. Only the numbers under "Measured" were measured.

## Measured on 2026-11-25

### Live speed (`evaluation/benchmark_asr.py`)

Four utterances of 1.7-3.2 s from one real recording (JFK, studio quality), beam 1, three repeats each.
Speed only. GPU memory is the change on the whole GPU and can include other programs.

| Model | CPU `int8` per utterance | CPU vs real time | CUDA `int8_float16` per utterance | CUDA vs real time | GPU memory |
|---|---|---|---|---|---|
| `base` | 0.88 s | 0.35x | 0.11 s | 0.04x | +222 MB |
| `small` | 2.65 s | **1.04x: cannot keep up** | 0.24 s | 0.09x | +411 MB |
| `large-v3-turbo` | 6.81 s | **3.24x: unusable live** | 0.40 s | 0.16x | +1019 MB |

`large-v3-turbo` (measured 2026-11-26, 2.4-2.8 GB RAM free): GPU load and first decode 10.0 s (CPU 17.4 s).
Whole 11 s clip at beam 5 with word timestamps: 0.68 s, every word correct. `small` and turbo loaded on
the GPU together: +1501 MB (3.1 of 6 GB in use), turbo 0.77 s and `small` 0.45 s for the clip, so live
and final passes can share this GPU. `large-v3` is not downloaded, so not measured.

With Edge, PostgreSQL and the server competing for the same CPU, `base` took a median of 1.7 s per
utterance in the browser test. Text appears after the 0.6 s end-of-speech wait plus decoding.

On this clip `base` got every word right when fed directly; `tiny` did not ("As NOT!" for "ask not").
Through the browser microphone `base` also made mistakes ("is not." for "ask not", "American" for
"Americans", and in one pass "ask not" was missed). Browser noise suppression and gain control are a
possible cause, not yet investigated. One clip from one speaker is not an accuracy result.

Shipped default: `base` on CPU, because it runs everywhere. **On this laptop set `VINXA_LIVE_DEVICE=cuda`,
`VINXA_LIVE_COMPUTE_TYPE=int8_float16` and `VINXA_LIVE_MODEL=small`.**

### First compatibility check

Development machine: Ryzen 5 7640HS (6 cores), 15.2 GB RAM (2.6 GB free), RTX 3050 Laptop 6 GB
(about 1.9 GB already used by the desktop), Windows 11, CUDA toolkit 12.8.

Compatibility test only: one 13.1 s **synthetic** Windows voice, model `tiny`, `int8`, beam 5,
word timestamps on, two runs. It says nothing about accuracy on real or Indian-accented speech.

| Device | Load, first run includes download | Run 1 | Run 2 |
|---|---|---|---|
| CPU | 21.49 s | 0.88 s | 0.71 s |
| CUDA | 1.67 s (cached) | 2.18 s | 0.33 s |

Also observed: Silero found three speech spans with a 3.7 s pause preserved between the first two.
The words matched the script except "backend", transcribed as "back end".

## Presets to benchmark

Model weights are configurable; no module names a model in code.

| Preset | Live | Final | LLM (Ollama) |
|---|---|---|---|
| GPU 6 GB (this machine) | `small`, CUDA `int8_float16` | `large-v3-turbo`, CUDA `int8_float16`, beam 5 | `qwen3:4b`, loaded after ASR exits |
| GPU 8 GB or more | `large-v3-turbo`, CUDA `int8_float16` | `large-v3`, CUDA `float16` | `qwen3:8b` |
| CPU, 16 GB RAM | `base`, `int8`, beam 1 (`small` is too slow) | `small` or `medium`, `int8` | `qwen3:4b`, or skip |
| CPU, 8 GB RAM | `tiny` or `base`, `int8`, beam 1 | `small`, `int8` | `qwen3:1.7b`, or skip |

Reasoning:

- Third-party figures for `large-v3` int8 vary from about 1.7 to 3.1 GB of VRAM. With about 4.1 GB free
  here it should fit alone, not beside another large model. Not measured: only turbo was downloaded.
- Live `small` and final turbo fit together (measured). The LLM still takes its turn and unloads with
  `keep_alive: 0`.
- `large-v3-turbo` fits here (+1 GB GPU) and is the working final-pass model until WER data on real
  meetings says `large-v3` is worth its extra 3 GB download and memory.
- `qwen3.5:4b` is a newer Apache-2.0 alternative, not yet compared.

Meeting notes, measured 2026-11-26 with `qwen3:4b` (Q4_K_M, 2.5 GB download, packaged license
Apache-2.0), context 8192, thinking off, temperature 0:

- Six-line test meeting, quiet machine: 7.5-9.9 s including the model load; Ollama reported 3.9 GB,
  100% on the GPU. Correct decision, owner ("Priya"), deadline ("Thursday") and open question.
- Full run on pyannote's 30 s sample (turbo, pyannote and qwen3 on the GPU in turn): notes took 12 s;
  upload to notes 54 s including all model loads. The chat has no decisions or tasks, and none were
  invented.
- The model unloads after each request (`keep_alive: 0`), so the next transcript gets the GPU back.
- Questions with answers and plans (2026-11-29), 8-line test meeting: 15-18 s per run including the
  load; in all 6 runs where the model loaded it answered the demo question with its own cited line and left the unanswered one
  open. Ask (two questions per run): about 8 s each; after the prompt fix all 7 runs answered from the cited lines and
  said "not found" for a budget that was never mentioned. An early prompt answered only "Priya" to
  "who and by when"; the prompt now asks for every part.
- With the test process holding the speech models and a game on the same 6 GB GPU, Ollama failed
  with CUDA out of memory (HTTP 500); the same tests passed alone and in a later full run.
- Language choice (2026-11-29): without a meeting language, Whisper's language scores pick the likelier
  of `VINXA_LANGUAGES` (default English and Hindi) once per decode: per utterance live, per five-minute
  chunk in the final pass. Before this, open detection took a user's mixed Hindi-English laptop
  recording for Icelandic (0.93) and wrote Icelandic, plus a Japanese hallucination at the end.
- Hindi-English: earlier plan was auto language and faster-whisper `multilingual=True`. Whisper may translate
  or transliterate mixed speech. Expect this to be the weakest area and measure it.

## Closer listen (final pass)

A segment with a word below `VINXA_FINAL_RELISTEN_BELOW` (default 0.5) is decoded again: its own audio
plus 0.25 s each side, its language fixed, beam 10, the previous 200 characters as the prompt. The new
text is kept only if its mean word probability is higher, it is not identical, and it has at most
2x+2 the words (a prompt can make Whisper repeat itself). Clear segments cost nothing extra.

Measured 2026-11-29, RTX 3050, JFK clip (22 words, one clear English speaker) with white noise at a
given SNR, three noise seeds each; WER is for the whole clip. **Synthetic noise on one clip, not an
accuracy result for meetings, Indian English or Hindi.**

| Model | SNR 10 to 0 dB | -4 dB | -7 dB | -10 dB |
|---|---|---|---|---|
| `large-v3-turbo` | 0% off and on, nothing flagged | 0, 9.1, 0% (nothing flagged) | off 13.6, 9.1, 22.7%; on 13.6, 9.1, **9.1%** | off 68.2, 27.3, 36.4%; on **13.6**, 27.3, **54.5%** |
| `small` | 0-4.5%, unchanged | off 13.6, 27.3, 22.7%; on 13.6, **22.7**, 22.7% | off 31.8, 31.8, 40.9%; on **40.9**, 31.8, **36.4%** | not run |

- Re-listened segments: turbo 3 (2 better, 1 worse), `small` 4 (2 better, 1 worse, 1 same text).
  Confidence gain did not separate good from bad replacements (+0.04 to +0.21 for both), so no
  margin was tuned on this one clip.
- Errors the model is confident about are never flagged (turbo -7 dB, seed 0: 13.6%, 0 flagged).
- Cost: about 0.7 s (turbo) or 0.5-3.4 s (`small`) per re-listened segment on this GPU.
- Turn it off with `VINXA_FINAL_RELISTEN_BELOW=0`. Untried: re-listening with `large-v3`, which is
  downloaded here.

## Alignment and diarization

- Word times: faster-whisper only. WhisperX was dropped (2026-11-26): it aligned English only here, its
  default Hindi model declares no license, and it added 75 packages.
- Diarization: `pyannote/speaker-diarization-community-1` @ 3533c8cf8e (CC-BY-4.0, gated), off by
  default (`VINXA_DIARIZATION=true`). pyannote telemetry (on by default, sends to `otel.pyannote.ai`) and
  Hugging Face network access are switched off before pyannote is imported; a model test checks this.
- Speaker per segment: the speaker covering at least 2/3 of the segment's word time, else none.
  Uses pyannote's exclusive (non-overlapping) turns. Segments are not split at speaker changes.

Measured 2026-11-26 on the RTX 3050 6 GB laptop, pyannote's bundled 30 s two-speaker sample:

| Device, batch size | Time per run (after the first) | Peak GPU memory |
|---|---|---|
| cuda, 1 | 1.3 s | 119 MB |
| cuda, 4 (default) | 1.05 s | 239 MB |
| cuda, 8 | 105 s | 8918 MB (spills into system RAM) |
| cuda, 32 (pyannote's default) | 20-33 s, one run crashed with `CUDA error: device not ready` | 10702 MB |
| cpu, 32 | 10.6 s | - |

The same sample repeated to 10 minutes: cuda batch 4 took 33-38 s (239 MB), batch 2 took 47-67 s.
Found speakers matched the reference for more than 85% of speech (tested in `tests/test_models.py`).
End to end (API + worker, turbo and pyannote both on CUDA, same sample uploaded): finished 28 s after
upload including both model loads; GPU use rose from 993 MB to 2515 MB; 12 of 13 sentences got the
reference speaker (the first, a 0.5 s "Hello?", got the other speaker).
Not yet measured on a real meeting or on Indian English or Hindi-English speech.
- pyannote receives an in-memory waveform, avoiding `torchcodec` and its FFmpeg DLLs on Windows. This
  loads the whole 16 kHz track (about 230 MB per hour as float32), a deliberate exception.
- On Windows, GPU PyTorch must come from the PyTorch `cu128` index; PyPI wheels are CPU-only.

## Storage

Keep model caches off `C:` on this machine (1.2 GB free): set `HF_HOME` and `UV_CACHE_DIR` to `D:`.
Ollama already uses `E:\Ollama Models`.
