# Third-party licenses

Checked 2026-11-25 (diarization group 2026-11-26) against PyPI, npm, Hugging Face and GitHub metadata. These are **proposed** direct
dependencies; Only the packages listed at the end are installed. This is an engineering record, not legal advice.

## Issues needing attention

1. **PyAV wheels contain GPL code.** PyAV is BSD-3-Clause and its FFmpeg reports LGPL v3+, but the
   Windows 18.1.1 build enables x264 and x265, which are GPL. Running locally is fine; redistributing
   a bundled installer triggers GPL obligations. faster-whisper imports PyAV unconditionally.
   Alternative before any binary distribution: build PyAV against an LGPL-only FFmpeg.
2. **Hindi alignment model has no declared license** (`theainerd/Wav2Vec2-large-xlsr-hindi`, the
   WhisperX default). **Excluded.** Alternative: faster-whisper word timestamps.
3. **pyannote.audio telemetry is on by default** and sends audio duration and speaker counts to
   `otel.pyannote.ai`. Conflicts with the local-only rule. `PYANNOTE_METRICS_ENABLED=false` must be set
   before import and covered by a test. It also installs `pyannoteai-sdk`, a client for a paid API,
   which we never call.
4. **pyannote community-1 is gated.** Download requires a Hugging Face account, sharing contact details
   and accepting terms that allow occasional emails. Must be done by the person installing it.
5. **`Qwen2.5-3B-Instruct` uses a research license, not Apache-2.0.** Excluded. **Llama 3.2** uses a
   custom community license. Excluded.
6. **Ollama also offers cloud-hosted models.** The server is MIT, but only local models are allowed;
   the client must reject cloud tags and non-loopback hosts.
7. **Whisper large-v3 metadata differs:** Hugging Face lists `openai/whisper-large-v3` as Apache-2.0 and
   the Systran conversion as MIT. Both are permissive; retain both notices.
8. **Resolved 2026-11-26:** the installed `pyannote-core` 6.1.0 ships an MIT license file. The NLTK
   `punkt_tab` question only applied to WhisperX, which is not installed.

## Backend core

| Dependency | Version | License |
|---|---|---|
| Python | 3.12 | PSF-2.0 |
| fastapi | 0.165.0 | MIT |
| uvicorn | 0.54.0 | BSD-3-Clause |
| pydantic / pydantic-settings | 2.14.4 / 2.16.3 | MIT |
| sqlalchemy | 2.1.9 | MIT |
| alembic | 1.20.1 | MIT |
| asyncpg | 0.32.0 | Apache-2.0 |
| websockets | 17.4 | BSD-3-Clause |
| httpx | 0.28.1 | BSD-3-Clause |
| numpy | 2.5.5 | BSD-3-Clause and bundled permissive licenses |
| soundfile | 0.14.0 | BSD-3-Clause (bundles libsndfile, LGPL-2.1) |
| faster-whisper | 1.2.1 | MIT |
| ctranslate2 | 4.9.1 | MIT (bundles NVIDIA cuDNN, proprietary redistributable) |
| onnxruntime | 1.32.0 | MIT |
| av (PyAV) | 18.1.1, constrained `<19` | BSD-3-Clause, see issue 1 |

GPU use also needs NVIDIA CUDA 12.x, which is proprietary but optional; CPU mode is fully supported.
Logging uses the standard library. `psycopg` and `soxr` were avoided as unnecessary LGPL dependencies.

## Optional and development

| Dependency | Version | License | Use |
|---|---|---|---|
| whisperx | 3.8.6 | BSD-2-Clause | not installed, proposed to drop |
| pyannote.audio | 4.1.1 | MIT | diarization, issues 3 and 4; group `diarization` |
| torch / torchaudio | 2.11.0+cu128 | BSD-3-Clause / BSD-2-Clause | required by pyannote; CUDA 12.8 wheels from download.pytorch.org |
| pyannote.metrics | 4.2.0 | MIT | DER |
| jiwer | 4.0.0 | Apache-2.0 | WER, CER |
| pytest / pytest-asyncio | 9.2.0 / 1.5.0 | MIT / Apache-2.0 | tests |
| ruff / mypy | 0.17.6 / 2.4.1 | MIT | lint, types |

## Frontend (installed 2026-11-26, `apps/dashboard`)

| Dependency | Version | License | Use |
|---|---|---|---|
| Node.js | 26.13.1 LTS, unpacked in `.local/node` | MIT (bundles others, see its LICENSE) | build and tests only |
| next | 16.4.6 | MIT | static export served by the API |
| react / react-dom | 19.3.1 | MIT | UI |
| typescript | 6.0.3 | Apache-2.0 | type checks (7.x not used: Next.js type checking expects the JS compiler) |
| vitest / @vitejs/plugin-react / jsdom | 5.1.2 / 6.3.0 / 31.0.1 | MIT | unit and component tests |
| @testing-library/react / dom / user-event | 16.3.3 / 10.4.2 / 14.6.13 | MIT | component tests |
| @playwright/test | 1.65.1 | Apache-2.0 | browser tests with the installed Edge; no browser download |

All 107 installed npm packages were checked from their package.json: 83 MIT, 11 Apache-2.0, 3 ISC,
2 BSD-2-Clause, 2 BSD-3-Clause, 1 0BSD, 1 BlueOak-1.0.0, 1 CC-BY-4.0 (`caniuse-lite` data), and:

- `@img/sharp-win32-x64` 0.35.5: Apache-2.0 AND LGPL-3.0-or-later (bundled libvips). Installed by Next.js
  for image resizing, which is turned off (`images.unoptimized`); nothing of it is in the built files.
- `lightningcss` and its Windows binary 1.33.0: MPL-2.0, used by the test toolchain (Vite) only.

Next.js telemetry is disabled by `scripts/dashboard.py` (`NEXT_TELEMETRY_DISABLED=1`).
Tailwind CSS is not used; styles are plain CSS.

## Audio encryption (installed 2026-12-04)

| Dependency | Version | License | Use |
|---|---|---|---|
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | AES-256-GCM for recordings at rest (`services/audio/vault.py`) |
| cffi | 2.1.1 | MIT-0 | installed by cryptography |
| pycparser | 3.12 | BSD-3-Clause | installed by cffi |

The key is protected with Windows DPAPI (`crypt32.dll`, part of Windows) through `ctypes`; no package.
HubSpot is called with the standard library (`urllib`), so the connector adds no dependency.

## Desktop app (installed 2026-12-04, `apps/desktop`)

| Dependency | Version | License | Use |
|---|---|---|---|
| electron | 45.3.4 | MIT (bundles Chromium and Node.js, see its LICENSES.chromium.html) | desktop shell, system-audio capture |

All 13 installed npm packages were checked from their package.json: 10 MIT, 1 ISC, 1 Apache-2.0,
1 BlueOak-1.0.0. Any packaged installer must ship Electron's license files.

## Runtime services

| Service | Installed | License |
|---|---|---|
| PostgreSQL | 18.1 | PostgreSQL License |
| Ollama | 0.40.17 | MIT |

## Models

| Model | License | Gated | Attribution or restriction |
|---|---|---|---|
| [Systran/faster-whisper-large-v3](https://huggingface.co/Systran/faster-whisper-large-v3) @ edaa852ec7 | MIT | no | see issue 7 |
| [faster-whisper-medium](https://huggingface.co/Systran/faster-whisper-medium) @ 08e178d487, [small](https://huggingface.co/Systran/faster-whisper-small) @ 536b066274, [base](https://huggingface.co/Systran/faster-whisper-base) @ ebe41f70d5, [tiny](https://huggingface.co/Systran/faster-whisper-tiny) @ d90ca5fe26 | MIT | no | retain notice |
| [deepdml/faster-whisper-large-v3-turbo-ct2](https://huggingface.co/deepdml/faster-whisper-large-v3-turbo-ct2) @ 4df90f7532 | MIT | no | third-party conversion of an MIT model |
| Silero VAD v6 ONNX, shipped in faster-whisper 1.2.1 | MIT | no | credit Silero Team |
| Test recording `jfk.flac` from openai/whisper v20240930 | public domain (US government speech) | no | downloaded by `scripts/models.py sample`, not stored in Git |
| torchaudio `WAV2VEC2_ASR_BASE_960H` | MIT | no | credit fairseq wav2vec 2.0 |
| [pyannote/speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1) @ 3533c8cf8e | CC-BY-4.0 | yes | attribution required; issue 4 |
| [Qwen/Qwen3-4B](https://huggingface.co/Qwen/Qwen3-4B) @ 1cfa9a7208, [Qwen3-8B](https://huggingface.co/Qwen/Qwen3-8B) @ b968826d9c, [Qwen3-1.7B](https://huggingface.co/Qwen/Qwen3-1.7B) | Apache-2.0 | no | Ollama tags `qwen3:*`; `qwen3:4b` (359d7dd4bcda) pulled 2026-11-26, packaged license Apache-2.0 |
| [Qwen/Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B) | Apache-2.0 | no | alternative, Phase 4 |

## Installed Python packages (from package metadata)

| Package | Version | License |
|---|---|---|
| alembic | 1.20.1 | MIT |
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| ast_serialize | 0.13.1 | MIT |
| asyncpg | 0.32.0 | Apache-2.0 |
| av | 18.1.1 | BSD-3-Clause |
| certifi | 2026.11.20 | Mozilla Public License 2.0 (MPL 2.0) |
| click | 8.5.1 | BSD-3-Clause |
| colorama | 0.4.6 | BSD License |
| ctranslate2 | 4.9.1 | MIT |
| fastapi | 0.165.0 | MIT |
| faster-whisper | 1.2.1 | MIT License |
| filelock | 4.3.1 | MIT |
| flatbuffers | 25.12.19 | Apache Software License |
| fsspec | 2026.9.0 | BSD-3-Clause |
| greenlet | 3.5.6 | MIT AND PSF-2.0 |
| h11 | 0.16.0 | MIT License |
| hf-xet | 1.8.0 | Apache-2.0 |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpcore2 | 2.16.2 | BSD-3-Clause |
| httpx | 0.28.1 | BSD License |
| httpx2 | 2.16.2 | BSD-3-Clause |
| huggingface_hub | 2.4.0 | Apache Software License |
| idna | 3.20 | BSD-3-Clause |
| iniconfig | 2.3.1 | MIT |
| librt | 0.17.0 | MIT |
| Mako | 1.4.3 | MIT |
| MarkupSafe | 3.0.4 | BSD-3-Clause |
| mypy | 2.4.1 | MIT |
| mypy_extensions | 1.2.0 | MIT |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| onnxruntime | 1.32.0 | MIT License |
| opentelemetry-api | 1.45.2 | Apache-2.0 |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| pathspec | 1.1.1 | Mozilla Public License 2.0 (MPL 2.0) |
| pluggy | 1.7.0 | MIT License |
| protobuf | 7.36.2 | 3-Clause BSD License |
| pydantic | 2.14.4 | MIT |
| pydantic-settings | 2.16.3 | MIT |
| pydantic_core | 2.50.5 | MIT |
| Pygments | 2.21.0 | BSD-2-Clause |
| pytest | 9.2.0 | MIT |
| pytest-asyncio | 1.5.0 | Apache-2.0 |
| python-dotenv | 1.2.4 | BSD-3-Clause |
| PyYAML | 6.0.4 | MIT License |
| ruff | 0.17.6 | MIT |
| SQLAlchemy | 2.1.9 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| tokenizers | 0.23.3 | Apache Software License |
| tqdm | 4.70.1 | MPL-2.0 AND MIT |
| truststore | 0.10.5 | MIT |
| typing-inspection | 0.4.5 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| uvicorn | 0.54.0 | BSD-3-Clause |
| websockets | 17.4 | BSD-3-Clause |

## Installed with `uv sync --group diarization` (from package metadata and license files)

| Package | Version | License |
|---|---|---|
| aiohappyeyeballs | 2.7.1 | PSF-2.0 |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT |
| aiosignal | 1.4.0 | Apache-2.0 |
| asteroid-filterbanks | 0.4.0 | MIT |
| attrs | 26.1.0 | MIT |
| charset-normalizer | 3.5.3 | MIT |
| cloudpickle | 3.1.3 | BSD-3-Clause |
| colorlog | 6.12.0 | MIT |
| contourpy | 1.4.0 | BSD-3-Clause |
| cycler | 0.12.1 | BSD-3-Clause |
| einops | 0.8.2 | MIT |
| fonttools | 4.69.1 | MIT |
| frozenlist | 1.8.0 | Apache-2.0 |
| googleapis-common-protos | 1.76.0 | Apache-2.0 |
| grpcio | 1.85.4 | Apache-2.0 |
| jinja2 | 3.1.6 | BSD-3-Clause |
| joblib | 1.6.0 | BSD-3-Clause |
| julius | 0.2.8 | MIT |
| kiwisolver | 1.5.1 | BSD-3-Clause |
| lightning | 2.6.6 | Apache-2.0 |
| lightning-utilities | 0.15.3 | Apache-2.0 |
| markdown-it-py | 4.3.0 | MIT |
| matplotlib | 3.11.2 | PSF-based matplotlib license |
| mdurl | 0.1.2 | MIT |
| mpmath | 1.3.0 | BSD-3-Clause |
| multidict | 7.2.1 | Apache-2.0 |
| narwhals | 2.29.0 | MIT |
| networkx | 3.7 | BSD-3-Clause |
| opentelemetry-exporter-http-transport | 0.66b2 | Apache-2.0 |
| opentelemetry-exporter-otlp | 1.45.2 | Apache-2.0 |
| opentelemetry-exporter-otlp-common | 0.66b2 | Apache-2.0 |
| opentelemetry-exporter-otlp-proto-common | 1.45.2 | Apache-2.0 |
| opentelemetry-exporter-otlp-proto-grpc | 1.45.2 | Apache-2.0 |
| opentelemetry-exporter-otlp-proto-http | 1.45.2 | Apache-2.0 |
| opentelemetry-proto | 1.45.2 | Apache-2.0 |
| opentelemetry-sdk | 1.45.2 | Apache-2.0 |
| opentelemetry-semantic-conventions | 0.66b2 | Apache-2.0 |
| optuna | 5.1.0 | MIT |
| pandas | 3.1.1 | BSD-3-Clause |
| pillow | 13.0.0 | MIT-CMU |
| primepy | 1.3 | MIT (classifier only, no license file) |
| propcache | 0.5.4 | Apache-2.0 |
| pyannoteai-sdk | 0.4.0 | MIT |
| pyannote-audio | 4.1.1 | MIT |
| pyannote-core | 6.1.0 | MIT |
| pyannote-database | 6.3.0 | MIT |
| pyannote-metrics | 4.2.0 | MIT |
| pyannote-pipeline | 4.1.0 | MIT |
| pyparsing | 3.3.3 | MIT |
| python-dateutil | 4.0.0 | BSD-3-Clause |
| pytorch-lightning | 2.6.6 | Apache-2.0 |
| pytorch-metric-learning | 2.9.0 | MIT |
| requests | 2.34.2 | Apache-2.0 |
| rich | 15.0.0 | MIT |
| safetensors | 0.8.0 | Apache-2.0 |
| scikit-learn | 1.9.1 | BSD-3-Clause |
| scipy | 1.18.1 | BSD-3-Clause |
| setuptools | 81.0.0 | MIT |
| sortedcontainers | 2.4.0 | Apache-2.0 |
| sympy | 1.14.0 | BSD-3-Clause |
| threadpoolctl | 3.8.0 | BSD-3-Clause |
| torch | 2.11.0+cu128 | BSD-3-Clause |
| torchaudio | 2.11.0+cu128 | BSD-2-Clause |
| torch-audiomentations | 0.12.0 | MIT |
| torchcodec | 0.17.0 | BSD-3-Clause |
| torchmetrics | 1.9.0 | Apache-2.0 |
| torch-pitch-shift | 1.2.5 | MIT |
| tzdata | 2026.6 | Apache-2.0 |
| urllib3 | 2.8.0 | MIT |
| yarl | 1.25.1 | Apache-2.0 |
