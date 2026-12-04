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

## Run the backend

Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and PostgreSQL 15 or newer binaries (set
`VINXA_PG_BIN` if they are not found). Nothing needs administrator rights or Docker.

```
uv sync                              # add --group diarization for speaker labels (PyTorch, about 3 GB)
uv run python scripts/db.py init     # once: private database in .local/, writes .env
uv run alembic upgrade head
uv run python scripts/models.py base # once: speech model, 145 MB, stored in .local/
uv run python -m apps.api
uv run python -m apps.worker         # second terminal: final transcripts
```

### Dashboard

Build it once (and after changing it) with Node.js 20.9 or newer. Without a suitable Node on PATH, unpack
the Windows zip of the current Node LTS from nodejs.org into `.local/node`; the script uses it.

```
uv run python scripts/dashboard.py install   # once: packages into apps/dashboard/node_modules
uv run python scripts/dashboard.py build     # static files the API serves
```

Then open **http://127.0.0.1:8000/** in Edge or Chrome. Press **Record**, allow the microphone, speak,
and watch the live transcript; press **Stop** and open the meeting to see the final transcript, speakers
and notes when the worker has finished. The earlier bare page remains at `/live/live.html`.
API reference: `/docs`.

### Desktop app (Windows)

Build the dashboard first, then:

```
cd apps/desktop
npm install                      # once: Electron, about 100 MB
npm start                        # starts PostgreSQL, API and worker if they are not running
```

It lives in the tray; closing the window keeps it running, and quitting from the tray stops the server
it started. Microphone and computer audio are mixed into one recording; use headphones, or the
microphone also hears the other people through the speakers and their words can appear twice.

- **Hotkeys, from any app:** Ctrl+Alt+R start/stop, Ctrl+Alt+P pause/continue, Ctrl+Alt+F float a
  small always-on-top transcript window.
- **While recording:** a translucent bar at the top of the screen with the time, the last transcript
  lines, Pause, Stop, Float and Open (✕ hides it until the recording ends). The floating window
  (Ctrl+Alt+F) shows only the live transcript.
- **Meeting detection:** when Zoom, Teams, Webex, Slack, Discord, Skype, WhatsApp, Telegram or a
  browser (Meet) is recording from the microphone, a corner popup offers to record, also for a
  meeting already running when Vinxa starts. It reads the
  active capture sessions Windows uses for its microphone icon (`mic-sessions.ps1`); turn it off in
  the tray menu.

Tests, from `apps/desktop`: `npm test` (unit), `npm run test:loopback` (plays a quiet tone and checks
computer audio is captured). On this machine, from the repository root, with speakers on:
`node apps/desktop/tests/desktop-e2e.mjs` (no Vinxa server running; cold start, hotkeys, recording bar,
speech played by another program, live and final transcript, quit) and
`node apps/desktop/tests/meeting-prompt-e2e.mjs` (opens Edge with the real microphone). Server logs
go to `.local/logs/`.

Tests: `scripts/dashboard.py test` (unit and component) and, with the API and worker running,
`scripts/dashboard.py e2e` (records in Edge with a recorded voice as the microphone; first create it
with `uv run python scripts/models.py sample`, then see `apps/dashboard/playwright.config.ts`).

With an NVIDIA GPU and CUDA 12.x, add to `.env` (about 8 times faster here):

```
VINXA_LIVE_DEVICE=cuda
VINXA_LIVE_COMPUTE_TYPE=int8_float16
VINXA_LIVE_MODEL=small
VINXA_FINAL_MODEL=large-v3-turbo
VINXA_FINAL_DEVICE=cuda
VINXA_FINAL_COMPUTE_TYPE=int8_float16
```

and run `uv run python scripts/models.py small` and `... large-v3-turbo` (1.6 GB). Without a GPU the
worker uses `small` on the CPU (`scripts/models.py small`).

Speaker labels (optional): accept the terms of
[pyannote/speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1),
log in once with `uv run hf auth login`, then:

```
uv sync --group diarization                      # PyTorch and pyannote, about 3 GB
uv run python scripts/models.py diarization      # 32 MB; the only step that uses your token
```

and add `VINXA_DIARIZATION=true` (plus `VINXA_DIARIZATION_DEVICE=cuda` with a GPU) to `.env`. Speaker
models run offline, and pyannote's usage reporting is switched off.

Meeting notes need [Ollama](https://ollama.com) running on this computer and `ollama pull qwen3:4b`
(2.5 GB). Set `VINXA_NOTES_MODEL=` (empty) to turn them off. Only loopback Ollama addresses and local
models are accepted; cloud models are refused.

After a reboot run `uv run python scripts/db.py start`; `stop` shuts it down. To use an existing server
instead, copy `.env.example` to `.env`, set `VINXA_DATABASE_URL` and skip `init`.

Upload a recording (WAV, MP3, M4A, FLAC, OGG or WebM):

```
curl.exe -X POST --data-binary @meeting.mp3 "http://127.0.0.1:8000/api/meetings/upload?title=Demo"
```

Glossary terms are sent to the final pass as hints, and listed misrecognitions are corrected in the
normalized text (the verbatim text is kept):

```
curl.exe -X POST -H "Content-Type: application/json" -d "{\"term\":\"Vinxa\",\"category\":\"product\",\"variants\":[\"vinksa\"]}" http://127.0.0.1:8000/api/vocabulary
```

### Encrypted recordings

New recordings and uploads are stored encrypted (AES-256-GCM in 64 KiB blocks, `services/audio/vault.py`);
playback, the final pass and speaker labels decrypt on the fly. The key is created on first start in
`.local/keys/audio.key`, protected by Windows DPAPI so only your Windows account on this computer can use
it. **If the key or your Windows account is lost, encrypted recordings cannot be recovered.** Recordings
made before encryption stay readable; encrypt them with `uv run python scripts/encrypt_audio.py` (API
and worker stopped). `VINXA_AUDIO_ENCRYPTION=false` stores new audio unencrypted.

### HubSpot

Create a HubSpot private app with read and write access to contacts, companies, deals and notes, and put
its token in `.env` as `VINXA_HUBSPOT_TOKEN=...`, then restart. The meeting page then shows **Send to
HubSpot**: pick a deal, company or contact, and the summary, decisions and action items are added as a
note on its timeline. Nothing is sent unless you press Send, and the same record never gets the note twice.

## Check

Model tests are skipped unless you run `uv run python scripts/models.py base` and `... sample`.
Tests use a separate `vinxa_test` database that is **reset on every run**.

```
uv run pytest
uv run ruff check .
uv run mypy apps services shared scripts tests evaluation migrations/env.py
```

Accuracy on recordings with a written reference: see [docs/EVALUATION.md](docs/EVALUATION.md).

## Documents

- [Project plan and status](docs/PROJECT_PLAN.md)
- [Architecture, interfaces and API](docs/ARCHITECTURE.md)
- [Database schema](docs/DATABASE.md)
- [Model configurations](docs/MODELS.md)
- [Evaluation: measuring accuracy on your own recordings](docs/EVALUATION.md)
- [Third-party licenses](THIRD_PARTY_LICENSES.md)
- [Engineering rules](CLAUDE.md)
