# Architecture

Status: design of 2026-11-25, updated 2026-12-04 for the desktop app (the ESP32 recorder was dropped).
See PROJECT_PLAN.md for progress.

## 1. Shape

A modular monolith: one Python codebase, one PostgreSQL database, two processes.

```mermaid
flowchart LR
  DA[Desktop app: mic + computer audio] -- WS --> API
  B[Browser mic] -- WS --> API
  U[File upload] -- HTTP --> API
  API[API process<br/>ingest, live VAD + ASR, REST, WS] --> FS[(Local audio files)]
  API --> PG[(PostgreSQL)]
  PG -- job queue --> W[Worker process<br/>final ASR, diarize, refine, summarize]
  W --> PG
  W --> O[Ollama, loopback only]
  W -- reads --> FS
  PG -- NOTIFY --> API
  API -- WS events --> UI[Next.js dashboard]
```

**Why a second process.** Final ASR and diarization run for minutes. In the API process they would
compete with live recording and keep GPU memory allocated. A worker also isolates crashes. It needs
no broker: the queue is the `processing_jobs` table, claimed with `FOR UPDATE SKIP LOCKED`.

## 2. Layout

Follows section 12 of the specification, which replaces the earlier `backend/` + `frontend/` sketch.

```
apps/api/            FastAPI app, routes, WebSocket endpoints, settings wiring
apps/worker/         Worker process entry point (addition: the second process needs one)
apps/dashboard/      Next.js app
apps/desktop/        Electron tray app: starts the server, shows the dashboard, computer-audio capture,
                     hotkeys, recording bar, meeting detection (mic-sessions.ps1)
services/audio/      AudioSource implementations, recording writer, decoding, storage paths
services/vad/        Silero VAD
services/transcription/  Transcriber interface, faster-whisper engine, live segmenter
services/diarization/    Diarizer interface, pyannote engine (optional)
services/intelligence/   TextGenerator interface, Ollama client, grounded meeting notes
services/meetings/   ORM models, repositories, meeting use cases, job worker, CRM exports
services/integrations/  HubSpot client (standard-library HTTP)
shared/schemas/      Pydantic domain schemas
shared/protocols/    WebSocket event and binary frame definitions
migrations/          Alembic (addition: the spec requires migrations but gives them no folder)
storage/             Runtime audio, gitignored
evaluation/ tests/ docs/ scripts/
```

Dependency rule: `apps` -> `services` -> `shared`, never the reverse. Only `services/meetings` touches
the ORM. Each optional engine imports its ML library lazily, so the app runs without it.

## 3. Audio contract and timeline

Everything inside the system is **16 kHz, mono, signed 16-bit little-endian PCM**.

`sample_offset` (samples since recording start) is the only timeline. Segment, word, pause and player
positions are all `sample_offset / 16000`. Wall-clock time is `meetings.started_at + offset`.

The recording file is the source of truth for progress:

| Incoming chunk | Action |
|---|---|
| offset equals file length | append, flush, acknowledge |
| ends at or before file length | duplicate: acknowledge, do not write |
| overlaps the end | write only the new tail |
| starts past file length | zero-fill and record an interval (WebSocket delivery is ordered, so no reorder buffer) |

A chunk is acknowledged only after the OS write is flushed, so reconnecting means "resume at file
length". This is idempotent without a chunk table. Flush is not `fsync`: an OS or power failure can
lose buffered writes. That limit will be documented, not hidden.

Zero-filled ranges go to `silence_intervals` with a `kind`, so a real pause is never confused with
missing audio: `pause` (VAD heard silence), `device_skip` (the sender skipped silence; frame flag bit 0,
named after the dropped hardware recorder and kept for schema compatibility), `user_pause`, `gap`
(audio lost).

Browser and desktop capture use an AudioWorklet that sends PCM frames. The desktop app sends the
microphone and the computer's audio (Windows loopback, granted by the app without a picker) as two
channels; the server sums them into the usual mono recording, which live and final transcription use,
and also keeps both channels in `sources.wav` next to it (encrypted like all audio). The computer audio
is captured without noise suppression, echo cancellation or gain control. `GET .../audio?track=mic` or
`?track=computer` plays one channel. Uploads are stored
byte-for-byte as received, then stream-decoded with PyAV (already required by faster-whisper, so no
separate FFmpeg program).

## 4. Pipelines

**Live:** chunk -> file -> streaming VAD -> utterance buffer -> faster-whisper -> segment upsert -> event.

- Growing utterances are re-decoded periodically and upserted as `provisional`.
- VAD end of speech, or a maximum length, closes the utterance and marks it `final` for the live pass.
- Over-long speech is cut at its quietest moment. A cut in silence is clean. A cut inside speech is
  decoded with one second of overlap on both sides, words are assigned by time, and a word claimed by
  both sides or by neither is matched by text and kept once. Time alone was measured to fail: Whisper
  stretches word times into silence.
- An utterance starts 0.5 s before detected speech. Silero was measured reacting up to 0.35 s late
  after a pause, which would have clipped first words.
- The previous text is **not** given to the model as context. On the test clip it made `base` invent
  words ("Thank you.") and decode three times slower.
- After a restart, audio stored since the last finished segment is transcribed again, so a crash leaves
  no hole in the live transcript.
- Writing audio never waits for ASR. Under load, provisional re-decodes are skipped first; closed
  utterances are never dropped and the lag is reported.
- If the model is missing, transcription or voice detection fails, or the database is unreachable,
  audio is still written and the client is told. Finished segments are retried until saved.
- ASR runs in a one-thread executor. `MAX_LIVE_SESSIONS` (default 1) rejects more with a clear error.

**Final:** two jobs, so an LLM failure cannot lose a transcript.

1. `transcribe`: full-file ASR in chunks -> word timestamps -> optional diarization.
   Its segments commit in one transaction. Diarization (pyannote) labels each segment with the speaker
   covering at least 2/3 of its word time; unavailable or failing diarization only adds a warning.
   Implemented so far: the file is decoded as a stream and cut every five minutes at the least
   speech-like moment of the last 20 s (Silero), so an hour needs about 20 MB of audio in memory.
   faster-whisper's own VAD skips silence inside each chunk. Glossary terms are passed as `hotwords`;
   variants become the approved term in `normalized_text`.
2. `summarize`: queued in that same transaction when notes are on (`VINXA_NOTES_MODEL`). The final
   transcript goes to Ollama as numbered lines, in parts of about 12,000 characters; with several parts
   a last request merges their summaries. The answer must match a JSON schema. Items are then grounded
   (section 8) and stored with the summary in the job's completion transaction. The worker always
   claims waiting `transcribe` jobs before `summarize` jobs.

No LLM edits the transcript: `normalized_text` comes only from the glossary, so there is nothing for an
LLM to rewrite.

Optional steps that are unavailable or fail add an entry to `processing_jobs.warnings` and continue.
The meeting stays readable throughout. Re-running creates a new job with new rows, so live and earlier
final transcripts are kept. Readers see the newest completed `transcribe` job, else the live pass.
Not implemented: the worker does not wait for live recordings. Live `small` and final turbo were
measured to fit on the 6 GB GPU together, and a meeting left open would block the worker forever.

## 5. Persistence and real-time events

Each change to a meeting runs in one transaction that increments `meetings.revision` and stamps changed
rows with it. The row lock makes revision order equal commit order, so "everything after N" cannot
skip a change. After commit, `NOTIFY` carries only meeting id and revision; the API loads the rows.

Envelope for every JSON event:

```json
{"v":1,"type":"transcript.partial","session_id":"<meeting uuid>","seq":42,
 "ts":"2026-11-25T10:32:04.120Z","payload":{},"error":null}
```

`seq` is the meeting revision. Ephemeral events (`processing.progress`, `connection.status`) repeat the
current value and do not advance it.

| Event | Direction | Persisted |
|---|---|---|
| `recording.started` / `recording.stopped` | both | yes |
| `audio.chunk` (binary frame, below) | client to server | audio file |
| `audio.ack` | server to client | no |
| `transcript.partial` / `transcript.final` | server to client | yes |
| `transcript.updated` (final job replaced the view; refetch) | server to client | yes |
| `speaker.detected` | server to client | yes |
| `processing.started` / `processing.completed` / `processing.failed` | server to client | yes |
| `processing.progress` / `connection.status` | server to client | no |

`audio.ack` and `error` are additions to the specified list; resume cannot work without the first.
Clients send `{"type":"recording.start"}` (also used to resume) and `{"type":"recording.stop"}`.
Close codes: 4404 meeting not found, 4409 another connection took over sending audio, 1007 invalid audio.
`after=<revision>` on the WebSocket URL returns everything missed since that revision.

**Audio frame** (binary WebSocket message): little-endian, 24-byte header, then PCM (16 kHz, mono,
signed 16-bit), even length, 2 B to 64 KiB; 100 ms (3200 bytes) is what the clients send. A malformed
frame gets an `invalid_audio` error and close code 1007.

| Offset | Type | Field |
|---|---|---|
| 0 | u8 | protocol version = 1 |
| 1 | u8 | frame type: 1 = mono; 2 = two channels interleaved, microphone left and computer audio right (desktop app) |
| 2 | u16 | flags: bit 0 = preceding range skipped as silence, bit 1 = preceding range was a user pause |
| 4 | u32 | sequence number (diagnostics) |
| 8 | u64 | sample offset of the first sample (authoritative) |
| 16 | u64 | sender uptime in microseconds (clock-drift diagnostics) |

Client rule: subscribe first, buffer events, fetch `GET /transcript?after_revision=N`, then merge by
segment id keeping the higher revision. This gives no loss and no duplicates across refresh,
reconnect and restart. Updates are guarded with `WHERE status = 'provisional'`, so a late partial
cannot overwrite a final.

Speaker labels appear only after the final pass. Live labels would need streaming diarization, which
the chosen stack does not provide reliably; the live view shows "Speaker pending" instead of a guess.

## 6. REST API

| Method and path | Purpose |
|---|---|
| `POST /api/meetings` | create (title, language, source) |
| `POST /api/session` | exchange the access token for a cookie |
| `POST /api/meetings/upload` | raw file as body, `title` and `language` as query; streamed to disk so the size limit applies while it arrives |
| `GET /api/meetings` | list: `q`, `status`, `sort`, `limit`, `offset` |
| `GET /api/stats` | home totals |
| `GET /api/meetings/{id}` | detail with job state |
| `POST /api/meetings/{id}/stop` | idempotent stop and queue |
| `POST /api/meetings/{id}/reprocess` | queue a new job (finished meetings with audio; 409 otherwise) |
| `GET /api/meetings/{id}/transcript` | `after_revision`; newest finished final transcript, else the live one |
| `GET /api/meetings/{id}/summary` | summary, topics, questions with answers, plans, decisions, action items |
| `GET`, `POST /api/meetings/{id}/questions` | ask about a meeting; answered from its transcript by the local model, with cited lines; history kept |
| `PUT /api/meetings/{id}/speakers/{speaker_id}` | name a speaker (`null` restores the label) |
| `GET /api/meetings/{id}/audio` | authenticated, HTTP Range |
| `GET /api/meetings/{id}/export` | `format=txt\|md\|json` |
| `DELETE /api/meetings/{id}` | delete rows and audio |
| `GET /api/crm` | whether HubSpot is set up |
| `GET /api/crm/records?type=deals\|companies\|contacts&q=` | search HubSpot (502 with HubSpot's reason) |
| `GET`, `POST /api/meetings/{id}/crm` | notes sent to records; send to one (201, or 200 if that record already has it; 409 without notes) |
| `GET`/`POST /api/vocabulary`, `DELETE /api/vocabulary/{id}` | glossary (term, category, up to 20 variants) |
| `WS /ws/meetings/{id}` | live recording and transcript (browser and desktop app) |

## 7. Module interfaces

```python
class AudioSource(Protocol):
    def chunks(self) -> AsyncIterator[AudioChunk]: ...  # sample_offset, pcm, flags


class VoiceActivityDetector(Protocol):
    def probabilities(self, pcm: NDArray[np.int16]) -> list[float]: ...  # one per 32 ms
    def reset(self) -> None: ...


class Transcriber(Protocol):
    def transcribe(self, pcm: NDArray[np.int16], options: AsrOptions) -> list[AsrSegment]: ...


class Diarizer(Protocol):
    def diarize(self, pcm: NDArray[np.int16]) -> list[SpeakerTurn]: ...  # non-overlapping turns


class TextGenerator(Protocol):
    name: str
    def generate[T: BaseModel](self, system: str, prompt: str, schema: type[T]) -> T: ...
```

Sources: `BrowserAudioSource` (browser and desktop app) and `FileAudioSource` (uploads).

Streaming VAD runs the Silero v6 ONNX file shipped inside faster-whisper through onnxruntime. The
`silero-vad` package requires PyTorch, which the core install otherwise avoids.

## 8. Transcript integrity

- `asr_text` is write-once; `normalized_text` is separate and nullable.
- Normalization is limited to punctuation, casing and glossary-approved spelling. Output that changes
  the word sequence beyond a threshold is rejected and the verbatim text is shown.
- Glossary terms go to ASR as `hotwords`, a soft bias. No forced replacement.
- Raw `avg_logprob`, `no_speech_prob` and word probability are stored as reported. They are not
  calibrated and are never shown as "accuracy %".
- A segment whose speaker overlap is ambiguous gets `speaker_id = NULL`.
- Every LLM decision, action item and open question must cite transcript lines the model was shown.
  Owner and deadline must appear as whole words in the cited lines (a speaker label counts) or they
  are set to null. Items without a valid citation are dropped and counted in `dropped_items`.
- The free-text summary and topics are not checked sentence by sentence.

## 9. Security and privacy

- Binds to loopback by default. A non-loopback bind refuses to start without `VINXA_ACCESS_TOKEN`
  (login sets an HttpOnly, SameSite=Strict cookie) and expects TLS.
- WebSockets check authentication **and** Origin; TrustedHost limits Host headers. Without these, any
  website could connect to a localhost recorder.
- Audio at rest is encrypted (AES-256-GCM, 64 KiB blocks each with a fresh random nonce, the file id and
  block index as associated data); the key is protected by Windows DPAPI for the user. Older plain files
  stay readable. Transcripts and notes in PostgreSQL are not encrypted.
- HubSpot receives a meeting's summary, decisions and action items only when the user presses Send; the
  token stays in `.env` and is only sent over HTTPS.
- Uploads: size and duration limits, decoded rather than trusted by extension, server-generated file
  names. Audio is served only through the authenticated endpoint.
- Deletion moves the audio aside, deletes rows in a transaction, then erases the audio; a failed
  transaction moves it back. Startup erases only audio already staged for deletion and partial uploads.
  It never removes audio merely for lacking a row: a wrong database would then erase every recording.
- `RETENTION_DAYS=0` means keep forever; deletion by age is opt-in.
- Model libraries run offline after download (`HF_HUB_OFFLINE=1`) with telemetry disabled.

**Browser microphone limit:** browsers allow it only on `https://` or `localhost`. Viewing from a
phone works over the LAN; recording *from* a phone browser needs TLS.

## 10. Technology decisions

| Decision | Reason |
|---|---|
| asyncpg, not psycopg | Apache-2.0 instead of LGPL-3.0; async; supports LISTEN |
| faster-whisper word timestamps only; WhisperX dropped (2026-11-26) | Works for every language. WhisperX grew the install by 75 packages, aligned English only, and its Hindi model has no license |
| Ollama over loopback HTTP via httpx | Already installed; no SDK needed |
| `av<19` constraint | PyAV 19 breaks faster-whisper 1.2.1 (reproduced) |
| No Docker, Redis, vector database or message broker | No demonstrated need |
