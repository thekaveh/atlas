# 5.2.49. STT Provider

Pluggable speech-to-text layer. All backends speak the OpenAI
`/v1/audio/transcriptions` protocol.

## 1. Source matrix

| `STT_PROVIDER_SOURCE` | Engine | Container image | License | Hardware |
|---|---|---|---|---|
| `speaches-container-cpu` (default) | Speaches → Faster-Whisper | `ghcr.io/speaches-ai/speaches:0.9.0-rc.3-cpu` | MIT | Linux + macOS Docker, CPU |
| `speaches-container-gpu` | Speaches → Faster-Whisper | `ghcr.io/speaches-ai/speaches:0.9.0-rc.3-cuda` | MIT | Not usable yet: CUDA image, but no GPU device is attached (#1373) |
| `parakeet-container-gpu` | NVIDIA Parakeet-TDT (NeMo) | (built from `services/parakeet/provider/gpu/Dockerfile` on `nvcr.io/nvidia/pytorch`) | Model CC-BY-4.0; container base NVIDIA-DLC | NVIDIA |
| `parakeet-localhost` | Parakeet-MLX (Mac) or another operator-run Parakeet server | — | Model CC-BY-4.0 | macOS 14+ MLX / Linux |
| `whisper-cpp-localhost` | whisper.cpp | — (host build of `whisper-server`) | MIT | macOS Metal (Core ML optional) / Linux |
| `disabled` | — | — | — | — |

When STT and TTS both select Speaches, one container serves both endpoints.
If one selects the CPU variant and the other the GPU variant, the GPU variant
wins and the bootstrapper prints a notice.

> **GPU limitation:** the `speaches` compose service requests no NVIDIA runtime
> or device (issue #1373, open). `speaches-container-gpu` therefore gets no GPU:
> it runs on CPU or fails CUDA initialisation. Use `speaches-container-cpu`, or
> `parakeet-container-gpu` for GPU transcription.

**Recommended on macOS hosts (decision 2026-11-25).** `parakeet-localhost` (Parakeet-MLX) is the recommended transcription engine on Apple Silicon. It ties Qwen3-ASR-1.7B for the best result on the 297 conversational clips we scored, and whisper large-v3-turbo scored lower. The container default stays `speaches-container-cpu`, because Parakeet has no CPU container path.

**Voice-activity gate (#2148).** With a `speaches-container-*` source, the [speech gate](../speech-gate/README.md) sits in front of Speaches by default. It answers silence with an empty transcript and forwards speech unchanged. `SPEECH_GATE_SOURCE=disabled` calls Speaches directly. Parakeet and whisper.cpp do not pass through the gate.

## 2. Engine comparison

Speaches is the portable container option. Parakeet has NVIDIA and Apple
Silicon implementations. whisper.cpp is a native host build with Metal on
Apple Silicon.
Language coverage, accuracy, throughput and memory depend on the model, the
audio, the options and the hardware. Atlas publishes no hardware-independent
ranking; benchmark representative inputs on the deployment host.

## 3. Quick start

The default Speaches container starts without a model:

```bash
./start.sh
curl http://localhost:63060/health
```

`/health` reports process liveness only. Speaches preloads
`Systran/faster-whisper-large-v3`, the `whisper-1` target, at boot (see
`services/speaches/compose.yml`), so the first start downloads about 3 GB.
Speaches does not download a model when a request names it (verified against
`speaches @ v0.9.0-rc.3`). A transcription request for any other uncached model
returns HTTP 404 ("Model is not installed locally"); issue #799 tracks this.

To use another model, download it once:

```bash
curl -X POST http://localhost:63060/v1/models/<repo-id>
```

The model persists in the `speaches-cache` volume. To preload it at boot
instead, add its ID to the JSON array in `PRELOAD_MODELS` in
`services/speaches/compose.yml`. That list applies only on a cold cache: once
the two pinned models are cached, the compose command runs offline with an
empty list. The direct endpoint is `http://localhost:63060/v1/audio/transcriptions`.

NVIDIA Parakeet (run from the repository root, which holds `.env`):

```bash
./start.sh --stt-provider-source parakeet-container-gpu
```

After startup, read the configured token before the transcription request.
Run from the repository root with the bootstrapper dependencies available through `uv`.
The parser reads `.env` by default; use `ATLAS_ENV_FILE` for the active custom file.
Missing or blank tokens stop the request:

```bash
PYTHONPATH=bootstrapper uv run --project bootstrapper python - <<'PYSTT'
import subprocess
import sys
from core.config_parser import ConfigParser

parser = ConfigParser(root_dir=".")
if not parser.env_file_path.is_file():
    sys.exit("The active Atlas env file does not exist.")
env = parser.parse_env_file()
token = env.get("PARAKEET_API_TOKEN", "")
if not token:
    sys.exit("Set a nonempty PARAKEET_API_TOKEN in the active Atlas env file.")
port = env.get("STT_PROVIDER_PORT") or "63055"
subprocess.run(
    ["curl", "-X", "POST", f"http://localhost:{port}/v1/audio/transcriptions",
     "-H", f"Authorization: Bearer {token}",
     "-F", "file=@sample.wav", "-F", "model=whisper-1"], check=True,
)
PYSTT
```

macOS native acceleration:

```bash
# Option A: whisper.cpp (Metal). Build whisper-server and download a model
# first: see the whisper-cpp README.
# Terminal 1: in the whisper.cpp checkout
./build/bin/whisper-server --host 0.0.0.0 --port 63042 \
  --model models/ggml-large-v3.bin \
  --inference-path /v1/audio/transcriptions \
  --convert

# Terminal 2: from the Atlas repository root
./start.sh --stt-provider-source whisper-cpp-localhost
```

Before you launch Option B, prepare the active Atlas env file (`.env` by
default; copy `.env.example` only if the target does not exist). Set a nonempty
`PARAKEET_API_TOKEN` there; preserve an existing token. To generate a new value,
run `python3.12 -c 'import secrets; print(secrets.token_urlsafe(32))'`.

Run the preflight from the Atlas repository root. Use the same `ATLAS_ENV_FILE`
setting in both terminals. The preflight reads the configured value and stops
if it is missing or blank. Restart the native provider after changing its token.

```bash
# Option B: Parakeet-MLX (MLX-native)
# Terminal 1: from the Atlas repository root
python3.12 -m venv .venv-parakeet-mlx
. .venv-parakeet-mlx/bin/activate
python -m pip install -r services/parakeet/provider/mlx/requirements-locked.txt
PARAKEET_API_TOKEN=$(
  PYTHONPATH=bootstrapper python - <<'PYTOKEN'
import sys
from core.config_parser import ConfigParser

token = ConfigParser().parse_env_file().get("PARAKEET_API_TOKEN", "")
if not token:
    sys.exit("Set a nonempty PARAKEET_API_TOKEN in the active Atlas env file.")
print(token, end="")
PYTOKEN
) &&
export PARAKEET_API_TOKEN &&
export PARAKEET_LOCALHOST_BIND_HOST=127.0.0.1 &&
export PARAKEET_LOCALHOST_PORT=63042 &&
cd services/parakeet/provider && python -m mlx.api_server

# Terminal 2: from the Atlas repository root
./start.sh --stt-provider-source parakeet-localhost
```

See [the whisper-cpp README](../parakeet/provider/whisper-cpp/README.md)
for the whisper.cpp build, models and options, or
[the MLX README](../parakeet/provider/mlx/README.md) for Parakeet-MLX.

## 4. Environment variables

| Variable | Default | Notes |
|---|---|---|
| `STT_PROVIDER_SOURCE` | `speaches-container-cpu` | Engine selector. |
| `STT_PROVIDER_PORT` | `63055` | Host port of the Parakeet container and the wizard display slot. When a Speaches source is active, the bootstrapper sets it to `SPEACHES_PORT`. |
| `STT_ENDPOINT` | (auto) | Internal URL containers reach STT on. |
| `STT_PROVIDER_SCALE` | (auto) | 1 when any container variant is active. |
| `SPEACHES_STT_MODEL` | `Systran/faster-distil-whisper-large-v3` | Inert: `PRELOAD_MODELS` is hard-coded in the Speaches compose file (#799). Open WebUI always sends `whisper-1`, which Speaches maps to `Systran/faster-whisper-large-v3`, not the distil build. |
| `PARAKEET_MODEL` | `nvidia/parakeet-tdt-0.6b-v3` | NeMo model ID for the Parakeet GPU container. `nvidia/parakeet-tdt-0.6b-v2` is English-only. |
| `PARAKEET_GPU_DEVICE` | `cuda` | Torch device for the Parakeet GPU container. |
| `PARAKEET_GPU_IMAGE` | `nvcr.io/nvidia/pytorch:26.06-py3` | Base for the Parakeet GPU Dockerfile. |
| `PARAKEET_MAX_UPLOAD_BYTES` | `104857600` | Maximum upload size in bytes for the Parakeet GPU and localhost APIs. The body is capped before parsing (plus 1 MiB framing). Larger requests return `413`. An invalid value stops startup. |
| `PARAKEET_UPLOAD_TIMEOUT_SECONDS` | `120` | Total seconds (1-3600) allowed to receive an upload body before `408` releases provider admission capacity. |
| `PARAKEET_CONCURRENCY` | `1` | Maximum concurrent inference calls per Parakeet provider process. |
| `PARAKEET_API_TOKEN` | generated | Auto-generated bearer required by Atlas-managed Parakeet routes except `/health`. |
| `PARAKEET_AUTH_MODE` | `required` | Set `disabled` only for an explicit emergency/local rollback. |
| `PARAKEET_CORS_ORIGINS` | (empty) | Comma-separated browser origin allowlist; wildcard is invalid with required authentication. |
| `PARAKEET_INFERENCE_TIMEOUT_SECONDS` | `900` | Model-load and inference deadline in seconds (1-3600); timeout returns `504` and terminates the process for restart. |
| `PARAKEET_LOCALHOST_BIND_HOST` | `127.0.0.1` | Native Parakeet listen address. |
| `PARAKEET_LOCALHOST_PORT` | `63042` | Host port where a host-side Parakeet server listens. URL is derived as `http://host.docker.internal:63042`. |
| `WHISPER_CPP_LOCALHOST_PORT` | `63042` | Host port where a host-side whisper.cpp server listens. It shares the Parakeet slot because the two modes are mutually exclusive. URL is derived as `http://host.docker.internal:63042`. |
| `HUGGING_FACE_HUB_TOKEN` | (empty) | For gated models. |

Parakeet and whisper.cpp load their model at startup. Speaches needs the model
download in §3.

## 5. OpenAI-compatible API

Every engine implements the same call shape:

```http
POST http://<endpoint>/v1/audio/transcriptions
Content-Type: multipart/form-data

file=<binary audio>
model=whisper-1
language=en               (optional)
response_format=json      (optional: json, text, verbose_json)
```

Parakeet and whisper.cpp ignore `model` and use the loaded checkpoint.
Speaches resolves `model` and returns HTTP 404 if it is not downloaded (see
§3). Send `whisper-1`: Speaches maps it to `Systran/faster-whisper-large-v3`.

Both Atlas-managed Parakeet providers:

- accept exactly `json`, `text` or `verbose_json` (`srt` and `vtt` are not supported);
- stream request bodies to bounded temporary files, and delete them after success, rejection or failure;
- run inference off the API event loop.

Atlas-managed Parakeet also applies these rules:

- `GET /health` is public. All other routes need `Authorization: Bearer <PARAKEET_API_TOKEN>`.
- Capacity is reserved before multipart parsing. When the provider is full, it returns `429` before it reads the body.
- Model load and inference share one deadline (`PARAKEET_INFERENCE_TIMEOUT_SECONDS`). On timeout the provider returns `504` and exits with status 70.
- Docker restarts the container. Run native Parakeet under a service manager with restart-on-failure.
- The container publishes on loopback. Set `HOST_BIND_IP=0.0.0.0:` and `ADMIN_BIND_ACK=admin-ports-exposed` only for separately protected external access.
- Native mode needs a non-loopback `PARAKEET_LOCALHOST_BIND_HOST` only for remote clients. Docker Desktop containers reach a loopback bind through `host.docker.internal`.

These guarantees do not apply to Speaches or whisper.cpp.

GPU Parakeet `verbose_json` returns only `text` and `language`. MLX Parakeet
also returns `task`, `duration` and `segments`. For independent segment and
word timing on GPU Parakeet, see
[GPU advanced timing](../parakeet/provider/README.md#31-gpu-advanced-timing).

## 6. Open WebUI integration

The bootstrapper writes `OPEN_WEB_UI_STT_ENGINE` (`openai`),
`OPEN_WEB_UI_STT_API_URL` (`${STT_ENDPOINT}/v1`) and `OPEN_WEB_UI_STT_API_KEY`
to `.env`. The Open WebUI compose file maps them to `AUDIO_STT_ENGINE`,
`AUDIO_STT_OPENAI_API_BASE_URL` and `AUDIO_STT_OPENAI_API_KEY`. It hard-codes
`AUDIO_STT_MODEL=whisper-1`.

When the microphone button works depends on the engine:

- Parakeet and whisper.cpp: once the service is healthy.
- Speaches: only after `Systran/faster-whisper-large-v3` (the `whisper-1` target) is downloaded (see §3).

`OPEN_WEB_UI_STT_API_KEY` is the Parakeet provider token for a Parakeet source,
and `SPEACHES_API_KEY` for a Speaches source. It is `sk-unused` for other STT
engines, and empty when STT is disabled. The
key stays in the Open WebUI server process; browser code does not see it.

For the managed Parakeet GPU source, healthy means the model is loaded. The
API starts a deadline-bounded background load, and `/health` returns `503`
until inference is available. Speaches `/health` reports process liveness only.

## 7. Supported audio formats

- Parakeet providers do not check the audio format. They pass the upload, with a short file extension, to the model library. A file the library cannot decode returns HTTP 500 `Transcription failed`.
- whisper.cpp accepts WAV, MP3 and FLAC. Other formats need `--convert` and `ffmpeg` on the `PATH`.
- Open WebUI (`v0.6.32`) converts AAC audio to MP3 before it sends it. It also converts any codec other than FLAC, M4A, MP3, MP4, MPEG, WAV or WebM. Browser microphone recordings (Opus or AAC) therefore arrive as MP3.

## 8. References

- [Speaches](https://github.com/speaches-ai/speaches)
- [Faster-Whisper](https://github.com/SYSTRAN/faster-whisper)
- [Parakeet-TDT v3 model card](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3)
- [Parakeet-MLX](https://github.com/senstella/parakeet-mlx)
- [whisper.cpp](https://github.com/ggml-org/whisper.cpp)
- [OpenAI Whisper API spec](https://platform.openai.com/docs/guides/speech-to-text)

## 9. Capabilities & limitations

<a id="11-capabilities-limitations"></a>
<a id="11-capabilities--limitations"></a>

`parakeet` — Support tier: **experimental** — Capability contract declared; no cited cold-start, workflow, or upgrade qualification run yet (evidence at `v0.1.0`).
`speaches` — Support tier: **experimental** — Capability contract declared; no cited cold-start, workflow, or upgrade qualification run yet (evidence at `v0.1.0`).

| Service | Capability | Status | Verification | Notes |
|---|---|---|---|---|
| parakeet | NVIDIA Parakeet transcription | supported | tested | The GPU source loads the configured Parakeet-TDT checkpoint and serves standard and advanced OpenAI-shaped transcription routes with truthful readiness. |
| parakeet | Host speech-to-text variants | partial | tested | Atlas can route to operator-run Parakeet MLX or whisper.cpp endpoints, but installation, model provisioning, process supervision, and host acceleration remain operator-owned. |
| parakeet | Timestamp-rich transcription | partial | tested | Atlas-managed Parakeet providers expose segment and word timing when the selected implementation returns alignment data; plain results honestly report timestamps unavailable. |
| parakeet | Provider authentication and workload bounds | partial | tested | Atlas Parakeet requires a bearer token and bounds uploads, admission, and inference by default; those guarantees do not extend to selected Speaches or whisper.cpp upstreams. |
| parakeet | Cross-architecture Parakeet container | not-supported | tested | The only Parakeet container is NVIDIA GPU. Apple Silicon uses the separately installed MLX localhost provider; no CPU container or GPU quantization knob is advertised. |
| speaches | OpenAI-compatible text-to-speech | partial | tested | Atlas preloads speaches-ai/Kokoro-82M-v1.0-ONNX (the SPEACHES_TTS_MODEL default and tts-1 alias target). The first start downloads it from Hugging Face; once it is cached, Speaches restarts offline. Open WebUI text-to-speech returned audio from a cold cache on 2026-11-09. |
| speaches | OpenAI-compatible speech-to-text | partial | tested | Atlas preloads Systran/faster-whisper-large-v3, the whisper-1 alias target Open WebUI and Hermes request. Open WebUI transcribed Speaches-generated audio from a cold cache, and again after an offline restart, on 2026-11-09. |
| speaches | Configurable STT model selection | stubbed | documented | SPEACHES_STT_MODEL is declared but inert: PRELOAD_MODELS pins the whisper-1 alias target, and Open WebUI and Hermes request whisper-1. |

## 10. Troubleshooting

**Speaches returns 404 "Model is not installed locally"** — download the model
(see §3). The healthcheck passes as soon as Uvicorn is up; it does
not wait for a model.

**Open WebUI mic button does nothing** — check the env vars:

```bash
docker exec <project>-open-web-ui env | grep AUDIO_STT
```

If `AUDIO_STT_ENGINE` and `AUDIO_STT_OPENAI_API_BASE_URL` are empty,
`STT_PROVIDER_SOURCE` is `disabled`. With Speaches, also check that the model
is downloaded.

**Parakeet GPU container OOMs** — the default model's weights alone are about
2.5 GB; Atlas has not measured total VRAM use. Use
`speaches-container-cpu` or a localhost engine. NeMo's Parakeet loader has no
`int8` compute-type control.

**whisper.cpp not detected as localhost** — make sure it's serving the
`/v1/audio/transcriptions` path (use `--inference-path`).

## 11. Dependencies & Integrations

<a id="9-dependencies-integrations"></a>
<a id="9-dependencies--integrations"></a>

### 11.1. Current — Upstream (this service calls)

<a id="91-current-upstream-this-service-calls"></a>
<a id="91-current--upstream-this-service-calls"></a>

_No upstream calls._

### 11.2. Current — Downstream (services that call this)

<a id="92-current-downstream-services-that-call-this"></a>
<a id="92-current--downstream-services-that-call-this"></a>

| Service | Category | Status |
|---|---|---|
| kong | infra | current |
| speech-gate | media | optional: SPEECH_GATE_SOURCE=container and STT_PROVIDER_SOURCE=speaches-container-cpu or speaches-container-gpu |
| hermes | agents | current |
| n8n | agents | current |
| jupyterhub | apps | current |
| open-webui | apps | current |

### 11.3. Architecture diagram

<a id="93-architecture-diagram"></a>

![stt-provider architecture](./architecture.svg)

[Open the full-size diagram](./architecture.html) for a full-screen view.

### 11.4. Future — Missing pair integrations

<a id="94-future-missing-pair-integrations"></a>
<a id="94-future--missing-pair-integrations"></a>

- **stt-provider ↔ minio** — *Why:* transcripts vanish with the HTTP response — nothing persists source audio or transcript JSON. Pushing both to MinIO gives every service a stable URL and enables re-transcription on engine swap. *Mechanism:* new `stt-transcripts` bucket provisioned by `minio-init`; post-transcribe hook puts `s3://stt-transcripts/<sha256>.wav` plus sidecar `.json` via S3 SigV4 over `http://minio:9000`. *Effort:* small. *Confidence:* high.
- **stt-provider ↔ weaviate** — *Why:* indexing durable transcripts turns long-form audio (meetings, podcasts, voice notes) into a semantically searchable corpus alongside the docling pipeline. *Mechanism:* `Transcript` class with `text`, `start_ms`, `end_ms`, `source_audio_uri`, vectorized by the active `text2vec-openai` module via `http://weaviate:8080/v1/objects`. *Effort:* medium. *Confidence:* medium.
- **stt-provider ↔ redis** — *Why:* transcription is expensive and deterministic in `(audio-sha256, model, language)`. A cache cuts repeat cost to ~zero for n8n loops, re-runs, demos. *Mechanism:* a Redis database index that no other consumer uses ([Redis README](../redis/README.md)), with key `stt:{sha256}:{model}:{lang}` → transcript JSON, TTL 30d. A backend wrapper or a Kong plugin in front of `STT_ENDPOINT` does the lookup. *Effort:* small. *Confidence:* medium.
- **stt-provider ↔ doc-processor** — *Why:* docling parses PDFs/Office docs but does not handle audio. Composing `stt → docling` gives a unified "any media → markdown" ingest. *Mechanism:* caller hits `STT_ENDPOINT`, then POSTs transcript text to `${DOCLING_ENDPOINT}/v1/document/convert` as `text/plain`. No new service. *Effort:* small. *Confidence:* medium.
- **stt-provider ↔ openclaw** — *Why:* Telegram/WhatsApp/Discord deliver voice notes as audio. OpenClaw's default text path uses LiteLLM. Atlas does not wire a direct Hermes bridge. *Mechanism:* Proposed OpenClaw middleware would POST incoming audio to `${STT_ENDPOINT}/v1/audio/transcriptions` (multipart), then forward the transcript to its configured LLM path. *Effort:* small. *Confidence:* medium.
- **stt-provider ↔ supabase** — *Why:* transcript metadata (user, session, source URI, model, language, duration) belongs in a relational store. It gives open-webui and backend a "my transcripts" view keyed by Supabase JWT `sub`. *Mechanism:* `transcripts` table via PostgREST at `http://supabase-api:3000`, RLS on `auth.uid()`; post-transcribe hook writes rows pointing at MinIO URIs. *Effort:* medium. *Confidence:* medium.

### 11.5. Future — Candidate new services

<a id="95-future-candidate-new-services"></a>
<a id="95-future--candidate-new-services"></a>

- **WhisperX** ([details](../../docs/reference/candidate-decisions.md#candidate-whisperx)) — *Headline:* fourth STT engine adding speaker diarization and word-aligned timestamps behind the existing OpenAI shape. *Wires into:* backend, n8n, open-webui, hermes, openclaw, minio, weaviate.

### 11.6. Future — Unused features in this service

<a id="96-future-unused-features-in-this-service"></a>
<a id="96-future--unused-features-in-this-service"></a>

- **Streaming / Realtime SSE+WebSocket** — *Why pursue:* Speaches ships SSE-streamed transcription and a WebSocket realtime API; we only expose the batch `/v1/audio/transcriptions`. Enables live captions in open-webui and live agent voice loops in Hermes. *Effort:* medium.
- **Translation endpoint** — *Why pursue:* Speaches serves `/v1/audio/translations`, but no Atlas consumer calls it. Cheap multilingual UX gain. *Effort:* small.
- **Per-engine model hot-swap** — *Why pursue:* Speaches loads/unloads models on demand; we hard-pin one model per engine. Lets users A/B `distil-large-v3` vs `large-v3` without restarting. *Effort:* small.
- **Word/segment timestamps in API responses** — *Why pursue:* Parakeet and Speaches both expose them; open-webui wiring requests plain `json` and discards them. Needed for click-to-seek UX and for Weaviate chunking by utterance. *Effort:* small.
- **Diarization** — *Why pursue:* Speaches 0.9.0-rc.3 serves `/v1/audio/diarization`, but Atlas preloads no diarization model and no consumer calls it. It is a prerequisite for meeting-grade transcripts (see also the WhisperX candidate). *Effort:* medium.
