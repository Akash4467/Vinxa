# Vinxa Desktop

"Speak, and it is already writing."

A Windows tray app that records any meeting (Zoom, Teams, Meet, Webex, a call on speaker) from the
microphone and the computer's audio together, and transcribes it live. Everything runs on this
computer: open-source models, no paid APIs, no cloud.

**Status (2026-12-04):** desktop app working. Live transcript in a window or an always-on-top floating
view, global hotkeys, a translucent bar while recording, and a popup offering to record when a meeting
app starts using the microphone. After stopping, a worker writes the final transcript with speaker
labels and glossary spellings, then meeting notes (summary, decisions, action items, questions) from a
local model, each linked to the transcript lines it came from. Past meetings are searchable in the
local library. Recordings are encrypted on disk, and a meeting's decisions can be sent to HubSpot.
English only for now (`VINXA_LANGUAGES=["en"]` in `.env`). The earlier ESP32 hardware recorder was
dropped on 2026-12-04.

## Architecture

A modular monolith: one Python codebase, one PostgreSQL database, two Python processes, and an Electron
shell around the web dashboard. Full design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

```mermaid
flowchart LR
  subgraph Desktop["Desktop app (Electron, apps/desktop)"]
    Tray[Tray, hotkeys, recording bar,<br/>meeting popup]
    UI[Dashboard window<br/>Next.js static pages]
  end
  Mic[Microphone] --> UI
  Sys[Computer audio<br/>Windows loopback] --> UI
  UI -- "WebSocket: 2-channel PCM frames<br/>(mic left, computer right)" --> API
  UI -- REST --> API
  API["API process (FastAPI, apps/api)<br/>live VAD + Whisper small, REST, WebSockets"]
  API -- encrypted WAV --> FS[("storage/<br/>original.wav + sources.wav")]
  API --> PG[(PostgreSQL<br/>meetings, transcripts, notes, jobs)]
  PG -- job queue --> W["Worker process (apps/worker)<br/>Whisper large-v3-turbo, pyannote,<br/>notes via Ollama"]
  W -- decrypts --> FS
  W --> PG
  W --> O[Ollama qwen3:4b<br/>loopback only]
  API -. "Send to HubSpot (on click)" .-> HS[HubSpot API]
```

**What happens during a meeting**

1. **Capture.** The desktop app records the microphone (with noise suppression) and the computer's
   audio (unprocessed, Windows loopback) as two channels, in 100 ms frames.
2. **Live.** The API mixes the channels, writes the mix to `original.wav` and both channels to
   `sources.wav` (both encrypted), detects speech with Silero VAD and transcribes each utterance with
   Whisper `small` on the GPU. Lines appear in the window, the floating view and the recording bar.
3. **Final pass.** After Stop, the worker re-transcribes the whole recording with `large-v3-turbo`,
   re-listens to unsure lines, labels speakers (pyannote) and applies glossary spellings.
4. **Notes.** The worker asks the local LLM (Ollama `qwen3:4b`) for a summary, decisions, action items
   and questions; every item must cite transcript lines or it is dropped.
5. **Library.** Meetings, transcripts and notes live in PostgreSQL; search, export, ask questions, play
   either track, or send decisions to HubSpot.

| Part | Folder | Role |
|---|---|---|
| Desktop shell | `apps/desktop` | Starts the servers, tray, hotkeys, recording bar, meeting detection (`mic-sessions.ps1`) |
| Dashboard | `apps/dashboard` | Next.js pages: home, record, meeting, meetings, glossary |
| API | `apps/api` | REST, WebSockets, live transcription, serves the dashboard |
| Worker | `apps/worker` | Final transcription, speakers, notes (job queue in PostgreSQL) |
| Audio | `services/audio` | Writer, decoder, encrypted storage (`vault.py`) |
| Speech | `services/vad`, `services/transcription`, `services/diarization` | Silero VAD, faster-whisper, pyannote |
| Notes | `services/intelligence` | Ollama client, grounded notes, questions |
| Meetings | `services/meetings` | Database models, use cases, jobs, HubSpot exports |
| Integrations | `services/integrations` | HubSpot client |
| Contracts | `shared` | Settings, schemas, WebSocket and frame formats |
| Schema | `migrations` | Alembic migrations |

## Start and stop (daily use)

From the project folder `D:\Escape Velocity 2.0\Vinxa Device`:

```
cd apps\desktop
npm start            # starts PostgreSQL, API and worker if needed, then the app (about 40 s)
```

**Stop:** right-click the tray icon (near the clock) → **Quit**. That stops the API and worker it
started. Closing the window only hides it. PostgreSQL keeps running; stop it with
`uv run python scripts/db.py stop`.

Without the desktop app (browser only): run `uv run python -m apps.api` and, in a second terminal,
`uv run python -m apps.worker`, then open **http://127.0.0.1:8000/**. Stop each with Ctrl+C.

## First-time setup

Needs Python 3.12, [uv](https://docs.astral.sh/uv/), PostgreSQL 15 or newer binaries (set
`VINXA_PG_BIN` if they are not found), and Node.js 20.9 or newer (without one on PATH, unpack the
Windows zip of the current Node LTS into `.local/node`; the scripts use it). No administrator rights,
no Docker.

```
uv sync                                       # Python packages
uv run python scripts/db.py init              # private database in .local/, writes .env
uv run alembic upgrade head                   # create the tables
uv run python scripts/models.py small         # live model (base = smaller, for CPU only)
uv run python scripts/models.py large-v3-turbo  # final model, 1.6 GB
uv run python scripts/dashboard.py install    # dashboard packages
uv run python scripts/dashboard.py build      # dashboard pages the API serves
ollama pull qwen3:4b                          # meeting notes (needs Ollama running)
cd apps\desktop
npm install                                   # Electron, about 100 MB
```

Optional speaker labels: accept the terms of
[pyannote/speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1),
log in with `uv run hf auth login`, then `uv sync --group diarization` (PyTorch and pyannote, about
3 GB) and `uv run python scripts/models.py diarization` (32 MB), and set `VINXA_DIARIZATION=true`.
Speaker models run offline; pyannote's usage reporting is switched off.

## All commands

Run from the project folder unless a folder is given.

**Run**

| Command | What it does |
|---|---|
| `cd apps\desktop` then `npm start` | Desktop app (starts everything it needs) |
| `uv run python -m apps.api` | API and dashboard on http://127.0.0.1:8000 |
| `uv run python -m apps.worker` | Final transcripts, speakers and notes |
| http://127.0.0.1:8000/docs | Interactive API reference (Swagger) |

**Database**

| Command | What it does |
|---|---|
| `uv run python scripts/db.py init` | Create the private PostgreSQL cluster (once) |
| `uv run python scripts/db.py start` / `stop` | Start or stop it (e.g. after a reboot) |
| `uv run alembic upgrade head` | Apply new migrations |
| `uv run alembic current` | Show the schema version |

**Models** (`uv run python scripts/models.py NAME`)

| NAME | Use |
|---|---|
| `tiny`, `base`, `small`, `medium`, `large-v3`, `large-v3-turbo` | Whisper models (live: `small`; final: `large-v3-turbo`) |
| `diarization` | Speaker labels (gated, needs a Hugging Face login) |
| `sample` | Public-domain test recording for model and browser tests |

**Dashboard** (`uv run python scripts/dashboard.py COMMAND`)

| COMMAND | What it does |
|---|---|
| `install` | Install packages (once) |
| `build` | Build the pages the API serves (after every dashboard change) |
| `test` | Unit and component tests |
| `typecheck` | TypeScript check |
| `e2e` | Browser tests in Edge (API and worker running; needs `models.py sample`) |

**Desktop app** (in `apps\desktop`)

| Command | What it does |
|---|---|
| `npm install` | Install Electron (once) |
| `npm start` | Run the app |
| `npm test` | Unit tests (meeting detection, microphone sessions helper) |
| `npm run test:loopback` | Plays a quiet tone; checks computer audio is captured unprocessed |

End-to-end checks on this machine, from the project folder, speakers on:

| Command | What it checks |
|---|---|
| `node apps\desktop\tests\desktop-e2e.mjs` | No Vinxa server running: cold start, hotkeys, recording bar, floating view, both tracks, live and final transcript, quit (plays a speech sample aloud) |
| `node apps\desktop\tests\meeting-prompt-e2e.mjs` | Meeting popup with Edge using the real microphone, including a meeting already running at start |

**Backend checks**

| Command | What it does |
|---|---|
| `uv run pytest` | All Python tests (uses a separate `vinxa_test` database, reset every run) |
| `uv run ruff check .` and `uv run ruff format --check .` | Lint and formatting |
| `uv run mypy apps services shared scripts tests evaluation migrations/env.py` | Type check |

Model tests are skipped until `scripts/models.py base` and `sample` have been run.

**Maintenance and evaluation**

| Command | What it does |
|---|---|
| `uv run python scripts/encrypt_audio.py` | Encrypt recordings made before encryption (API and worker stopped) |
| `uv run python -m evaluation.run MANIFEST [--speakers]` | Accuracy (WER, CER, DER) on your own recordings, see [docs/EVALUATION.md](docs/EVALUATION.md) |
| `uv run python -m evaluation.benchmark_asr AUDIO MODEL:DEVICE:COMPUTE_TYPE` | Speed of a model on this machine |

**API examples**

```
curl.exe -X POST --data-binary @meeting.mp3 "http://127.0.0.1:8000/api/meetings/upload?title=Demo"
curl.exe -X POST -H "Content-Type: application/json" -d "{\"term\":\"Vinxa\",\"category\":\"product\",\"variants\":[\"vinksa\"]}" http://127.0.0.1:8000/api/vocabulary
```

Uploads accept WAV, MP3, M4A, FLAC, OGG and WebM. Glossary terms are hints for the final pass, and
listed misrecognitions are corrected in the normalized text (the verbatim text is kept).

## Using the desktop app

It lives in the tray. Microphone and computer audio are recorded as two tracks and mixed for the
transcript; on the meeting page **Listen to** plays your microphone or the computer audio alone. Use
headphones, or the microphone also hears the other people through the speakers and their words can
appear twice. Choose the spoken language before recording.

- **Hotkeys, from any app:** Ctrl+Alt+R start/stop, Ctrl+Alt+P pause/continue, Ctrl+Alt+F float a
  small always-on-top transcript window.
- **While recording:** a translucent bar at the top of the screen with the time, the last transcript
  lines, Pause, Stop, Float and Open (✕ hides it until the recording ends). The floating window shows
  only the live transcript; its own close button returns it to normal size.
- **Meeting detection:** when Zoom, Teams, Webex, Slack, Discord, Skype, WhatsApp, Telegram or a
  browser (Meet) is recording from the microphone, a corner popup offers to record, also for a meeting
  already running when Vinxa starts. It reads the active capture sessions Windows uses for its
  microphone icon; turn it off in the tray menu.
- **Logs:** `.local/logs/`.

### Encrypted recordings

New recordings and uploads are stored encrypted (AES-256-GCM in 64 KiB blocks, `services/audio/vault.py`);
playback, the final pass and speaker labels decrypt on the fly. The key is created on first start in
`.local/keys/audio.key`, protected by Windows DPAPI so only your Windows account on this computer can use
it. **If the key or your Windows account is lost, encrypted recordings cannot be recovered.** Transcripts
and notes in PostgreSQL are not encrypted. `VINXA_AUDIO_ENCRYPTION=false` stores new audio unencrypted.

### HubSpot

Create a HubSpot private app with read and write access to contacts, companies, deals and notes, and put
its token in `.env` as `VINXA_HUBSPOT_TOKEN=...`, then restart. The meeting page then shows **Send to
HubSpot**: pick a deal, company or contact, and the summary, decisions and action items are added as a
note on its timeline. Nothing is sent unless you press Send, and the same record never gets the note twice.

## Configuration (`.env`)

All settings start with `VINXA_`; `.env.example` lists them with defaults. The ones that matter most:

| Setting | This laptop | Meaning |
|---|---|---|
| `VINXA_LIVE_MODEL` / `_DEVICE` / `_COMPUTE_TYPE` | `small` / `cuda` / `int8_float16` | Live transcription (default `base` on CPU) |
| `VINXA_FINAL_MODEL` / `_DEVICE` / `_COMPUTE_TYPE` | `large-v3-turbo` / `cuda` / `int8_float16` | Final pass (default `small` on CPU) |
| `VINXA_LANGUAGES` | `["en"]` | Languages to choose from when none is set |
| `VINXA_DIARIZATION` | `true` | Speaker labels (needs the diarization group) |
| `VINXA_NOTES_MODEL` | `qwen3:4b` | Local notes model; empty turns notes off |
| `VINXA_AUDIO_ENCRYPTION` | `true` | Encrypt new audio |
| `VINXA_HUBSPOT_TOKEN` | not set | Turns on Send to HubSpot |
| `VINXA_HOST` / `VINXA_ACCESS_TOKEN` | `127.0.0.1` / not set | Listening on the network requires an access token |

Only loopback Ollama addresses and local models are accepted; cloud models are refused. Using another
PostgreSQL server: copy `.env.example` to `.env`, set `VINXA_DATABASE_URL` and skip `db.py init`.

## Documents

- [Project plan and status](docs/PROJECT_PLAN.md)
- [Architecture, interfaces and API](docs/ARCHITECTURE.md)
- [Database schema](docs/DATABASE.md)
- [Model configurations](docs/MODELS.md)
- [Evaluation: measuring accuracy on your own recordings](docs/EVALUATION.md)
- [Third-party licenses](THIRD_PARTY_LICENSES.md)
- [Engineering rules](CLAUDE.md)
