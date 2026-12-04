# Project plan

## 1. State found on 2026-11-25

The repository held only `CLAUDE.md`: no code to reuse and no Git repository.

| Item | Found | Consequence |
|---|---|---|
| Python | 3.12 (`py -3.12`), uv 0.11.28 | Ready |
| Node | System 20.17.0 (end of life, untouched); project uses 26.13.1 LTS in `.local/node` | Used for the dashboard build and tests |
| PostgreSQL | 18.1, port **5433** | Left untouched. The project runs its own cluster on port 5434 in `.local/pgdata` |
| Ollama | 0.40.17, models on `E:` | Ready; suitable model not pulled yet |
| GPU | RTX 3050 6 GB, CUDA 12.8 | Verified working with faster-whisper |
| FFmpeg program | Missing | Not needed; PyAV decodes |
| Disk | C: 1.2 GB, D: 258 GB, E: 98.9 GB free | Keep environments and caches off C: |
| RAM | 2.6 GB of 15.2 GB free | Close applications before running models |
| Hugging Face token | File present, contents not read | pyannote terms still need accepting |

Dependency resolution was checked for Windows and Python 3.12: core 51 packages, with WhisperX 126, with
pyannote alone 122. Resolution is not proof: the unconstrained core set resolved but crashed
(`av.open() ... unexpected keyword argument 'metadata_errors'`). `av==18.1.1` works.

## 2. Checklist

Each phase ends with its tests run and real results reported.

**Phase 0: design**
- [x] Inspect repository and machine
- [x] Verify licenses and model availability
- [x] Architecture, schema, interfaces, protocol, model guidance
- [x] Review and decisions (section 5)

**Phase 1: backend foundation**
- [x] `pyproject.toml` and lock file, settings, logging, `.env.example`, `.gitignore`
- [x] Models, Alembic migration, tests for upgrade, downgrade and constraints on real PostgreSQL
- [x] Meeting CRUD, stop, delete, stats, revision mechanism
- [x] Streaming upload with limits; audio endpoint with Range
- [x] `AudioSource`, `FileAudioSource`, recording writer (duplicate, overlap, gap, resume tests)
- [x] Access token, Origin and Host checks

**Phase 2: audio and transcription**
- [ ] Benchmark on the user's own recordings. Speed is measured (MODELS.md); **accuracy is not**, because
  no Indian English or Hindi-English recordings with transcripts are available yet
- [x] Streaming Silero VAD and pause intervals
- [x] faster-whisper engine, chunking, boundary-word tests
- [x] WebSocket ingest, live transcript, acknowledgements, reconnect and duplicate tests
- [x] `BrowserAudioSource`
- [x] Bare live-transcript page (approved 2026-11-25)

**Phase 3: final transcription**
- [x] Job worker with heartbeat, retry and crash recovery (also tested by killing the real worker)
- [x] Final ASR in five-minute chunks cut at quiet moments; stored word timestamps
- [x] Glossary API, hotwords, variant-to-term normalization; reprocess endpoint; progress events
- [x] Optional pyannote diarization (speaker per segment; a failure only adds a job warning)
- [x] WhisperX dropped (user decision 2026-11-26)
- [x] Guard against an LLM rewriting the transcript: not needed, see Phase 4

**Phase 4: meeting intelligence**
- [x] Ollama client (loopback only, no cloud tags), structured output
- [x] Summary, topics, decisions, actions, questions; long-transcript handling (parts, then a merge)
- [x] Grounding tests: invented owners, deadlines and citations are rejected
- [x] LLM rewrite guard: not needed, no LLM edits the transcript (decided 2026-11-26)
- [x] Insights: questions paired with the answer given (each cited), plans discussed, decisions
  (2026-11-29, migration 0002 turns old open questions into unanswered questions)
- [x] Ask the meeting: questions answered from the transcript with cited lines, else "not found";
  history in `meeting_questions` (0003). Long meetings: only the part sharing most words is read
- [x] Closer listen in the final pass for unsure segments, first decoding kept (0004); user chose
  audio-only fixing over LLM word guesses (2026-11-29)
- [ ] Quality on real meetings, and `qwen3:4b` against `qwen3.5:4b`: needs real recordings

**Phase 5: dashboard**
- [x] Shell, home, upload, consent notice (Next.js static export served by the API at `/`)
- [x] Live screen: level meter, timer, pause and stop, auto-scroll rules, connection state
- [x] Details: synced player, speakers, notes with links to their source lines, reprocess, delete
- [x] History: title search, status filter, sort, pages
- [x] Exports (`txt`, `md`, `json`, built in the browser), search inside a transcript, glossary page,
  speaker renaming (`PUT /api/meetings/{id}/speakers/{speaker_id}`)
- [x] Acceptance scenarios 1-6, 9-10 automated in Edge (`scripts/dashboard.py e2e`); 7-8 by unit and
  WebSocket tests; 11-12 by an API test that builds a fresh app on the same database and storage (an
  in-process restart, not a real process restart)

**Phase 6: evaluation and hardening**
- [x] Dataset format (`manifest.jsonl` + RTTM), WER, CER, DER with wrong-speaker share, speed;
  `evaluation/run.py` on the worker's code and settings (docs/EVALUATION.md, 2026-11-29)
- [ ] Results on the user's own English, Hindi and mixed recordings: needs references
- [ ] Live latency end to end, words lost at chunk cuts, summary consistency
- [ ] Long recordings, failures, chunk ordering, deletion, retention; limitations written up

**Phase 7: desktop app** (track changed from the ESP32 recorder on 2026-12-04; the device API, simulator,
Devices page and docs were removed, migration 0005 dropped the `devices` table)
- [x] Electron tray app (`apps/desktop`) that starts PostgreSQL, API and worker and stops what it started
- [x] Microphone plus computer audio (Windows loopback) mixed into one recording; any meeting app
- [x] Global hotkeys, floating always-on-top transcript, translucent recording bar
- [x] Popup offering to record when a meeting app starts using the microphone (WASAPI capture sessions)
- [x] Live model `small` on the GPU on this laptop; English only for now
- [x] Tests: unit (dashboard and desktop), loopback check, end-to-end on this machine (13 checks) and
  meeting-popup end-to-end with Edge on the real microphone
- [x] Last transcript lines on the recording bar; compact transcript-only floating window
- [x] Popup also for a meeting already running when Vinxa starts (tested with Edge)
- [x] Audio encrypted at rest (AES-256-GCM, DPAPI key), `scripts/encrypt_audio.py` for older files
- [x] HubSpot connector: send decisions and action items as a note on a deal, company or contact
  (tested against a local fake HubSpot; not yet against a real HubSpot account)
- [x] Microphone and computer audio kept as two tracks (`sources.wav`), playable apart; computer audio
  captured without voice processing (measured: processing off, test tone 9 dB louder)
- [x] Dashboard files sent with cache rules, versioned recorder worklet, cache cleared at app start:
  a stale cached worklet had silently dropped the computer audio (found by the end-to-end test)
- [ ] Live "You / Others" labels from the two sources
- [ ] Per-meeting context for transcription hints and notes; delete-only clean-up of fillers
- [ ] Windows installer; tested with real Zoom, Teams and Meet calls

## 3. Dashboard acceptance scenarios

| # | Scenario | Test |
|---|---|---|
| 1-3 | Start, speak, see segments without refresh | Playwright with a fake microphone WAV, real ASR |
| 4 | Every segment in PostgreSQL | Compare WebSocket events with database rows |
| 5-6 | Refresh during recording, reopen | Playwright reload; compare transcripts |
| 7-8 | Disconnect, no loss or duplicates | Drop socket mid-utterance; compare ids and revisions |
| 9-10 | Stop, final pass updates transcript | Worker run; live rows still present |
| 11-12 | Restart, transcript and audio available | Restart processes and fetch both |

**Summary factual consistency** cannot be scored automatically with confidence. The plan is citation
validity (automatic) plus a human checklist, reported separately.

## 4. Desktop risks

| Risk | Impact | Mitigation |
|---|---|---|
| Laptop microphone hears the speakers | Other people's words twice | Headphones; echo cancellation not yet applied to computer audio |
| Built-in microphone array is noisy (about 20 dB above room noise, measured) | Lower accuracy | Headset microphone |
| Windows drops always-on-top while recording | Floating views hidden | Re-asserted after 0.5 s (measured cause unknown) |
| Meeting detection relies on PowerShell | No popup where scripts are blocked | Hotkeys and the tray still work |
| RAM (about 3 GB free with the app running) | Slowdowns | Close browsers before a demo |
| Hindi on laptop microphones | Nonsense text | English only for now; a Hindi-trained model needs a license check |

## 5. Decisions

| Decision | Answer |
|---|---|
| Git | `git init` approved 2026-11-25; commits only on request |
| Disk | Everything possible on `D:` |
| Demo server | The laptop may be the networked server |
| Live page after Phase 2 | Approved |
| Demo date | Open |
| Track | Desktop app; ESP32 recorder dropped and its code removed (2026-12-04) |
| Node LTS upgrade | Done 2026-11-26 without touching the system Node 20: Node 26.13.1 LTS unpacked in `.local/node` (checksum verified), used by `scripts/dashboard.py` |
| pyannote terms | Accepted by the user 2026-11-26. PyTorch 2.11.0+cu128 and pyannote.audio 4.1.1 installed (`uv sync --group diarization`, venv 4.9 GB); turbo on CUDA still works beside it |
| WhisperX | Dropped 2026-11-26, no replacement: faster-whisper word times work in every language |
| Final model on this laptop | `large-v3-turbo` on CUDA (measured 2026-11-26); `large-v3` not downloaded |

## 6. Known limitations

- Speaker labels come only from the final pass and are off by default. A segment with two speakers
  gets no speaker rather than being split. Accuracy on real meetings is unmeasured.
- Asking reads one part (about 12,000 characters) of a long meeting, picked by shared words, so an
  answer spread over the meeting or phrased differently can be missed. Each question reloads the
  model (`keep_alive: 0`), about 8 s; while the worker holds the GPU it can fail for lack of memory
  (then the user is told to try again).
- The closer listen replaces whole segments, not single words, and its confidence test is weak: on
  noisy test audio it fixed some segments and made one worse (MODELS.md).
- Speaker names belong to one transcript: "Process again" makes new speakers, so names must be set
  again. Notes already written keep the old label (e.g. an owner "Speaker 1").
- Diarization holds the whole recording in memory (about 230 MB per hour) because pyannote's file
  reader needs FFmpeg DLLs that Windows lacks.
- The worker must be started separately; without it meetings stay in `processing`.
- Meeting notes: the summary and topics are free text and not checked line by line; a speaker who
  mentions a task can be accepted as its owner, because a speaker label in a cited line counts as
  stated. Notes are only reachable through the API until the Phase 5 dashboard. A failed summary is
  not re-run by itself; reprocessing the meeting re-runs both jobs.
- A worker that dies is noticed after one minute without a heartbeat; its job is retried up to three
  attempts in total.
- The worker does not pause while someone records. Live `small` and final turbo fit on this GPU together
  (measured); on a CPU-only machine a final pass during a recording slows the live transcript.
- A chunk cut inside continuous speech (no pause in its last 20 s) can damage the word at the cut.
- Glossary terms are a hint to the model, not a guarantee. faster-whisper keeps only about 220 tokens
  of hint text, so a very long glossary is cut short.
- The live pass does not use the glossary yet.
- Accuracy on Indian English, Hindi-English and noisy rooms is **unmeasured**. Without a chosen
  language each five-minute chunk of the final pass is written in one language (English or Hindi),
  so Hindi inside a mostly English chunk may come out as English guesses. Choose Hindi on the
  recording or upload form for Hindi and Hinglish meetings.
- The dashboard was tested in Edge with a recorded voice as the microphone, not with a live person.
  Chrome should behave the same; Firefox may refuse a 16 kHz microphone and is untested.
- The dashboard is rebuilt by hand (`scripts/dashboard.py build`) after changes; the API serves
  whatever was built last. It sets no Content-Security-Policy yet (the static export uses inline
  scripts).
- Audio spoken during a page refresh is lost (the browser closes the microphone) and marked as `gap`.
- Stopping can drop the last unfinished 0.1 s block. While disconnected, the page buffers five minutes.
- A recording abandoned by its window stays open until someone stops it, and blocks a new one.
- After a restart, replayed zero-filled ranges may also be listed as pauses in the live view.
- Audio is flushed to Windows per block but forced to disk only at stop; a power cut can lose seconds.
- Uploads are decoded once to validate them, so a large file takes a while to be accepted.
- A compressed file with internal timestamp gaps is decoded as contiguous audio, so its transcript
  times could drift from the player. To be measured in Phase 6.
- Retention by age, reprocess and export come in later phases.
- One API process per storage directory.
