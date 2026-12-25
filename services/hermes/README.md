# 5.2.19. Hermes Agent

**Port:** 63072 (API); 63073 is reserved for dashboard compatibility, without a container host publish.
**SOURCE variable:** `HERMES_SOURCE`
**SOURCE options:** container, localhost, disabled

## 1. Overview

Hermes is a programmable AI-agent runtime from Nous Research. It adds the
agent loop between raw LLM chat and channel adapters such as OpenClaw. It
exposes an OpenAI-compatible API on container port 8642 and a web dashboard on
container port 9119.

Key facts:

- **File-based persistence** — all state lives under `/opt/data` (the
  `hermes-data` named volume). Hermes needs no Postgres or Redis.
- **No GPU** — Hermes orchestrates; the model endpoint in `model.base_url`
  does the inference. The stack default is the LiteLLM gateway.
- **MCP client** — Hermes can call any MCP server.
- **64K context floor** — Hermes checks the model's context window at
  preflight. `HERMES_DEFAULT_MODEL` must have a context window of at least
  64K. Stock Ollama default contexts depend on VRAM (4K/32K/256K) and are
  often lower. `HERMES_CONTEXT_LENGTH` only tells Hermes the window size; it
  does not change Ollama's window. To raise Ollama's window:
    - `ollama-localhost`: set `OLLAMA_CONTEXT_LENGTH=65536` in the host
      Ollama daemon's environment, then restart the daemon.
    - `ollama-container-*`: Atlas does not pass `OLLAMA_CONTEXT_LENGTH` to
      the container. Save a tagged copy instead. Run
      `docker exec -it <PROJECT_NAME>-ollama ollama run <model>`, then
      `/set parameter num_ctx 65536` and `/save <model>-64k`. Add
      `<model>-64k` to `OLLAMA_CUSTOM_MODELS` so LiteLLM registers
      `ollama/<model>-64k`, and set `HERMES_DEFAULT_MODEL` to that name.
      `ollama-pull` logs a non-fatal error for this local-only tag.
      Do not save under the original name, because `ollama-pull` re-pulls
      declared models on every start and replaces the saved copy.
    - Any source: use a cloud model instead.
- **Disk** — the image is multi-arch (`linux/amd64`, `linux/arm64`) and
  large: about 3.7 GB unpacked on arm64.
- **Bundled skills** — the image ships its skills under `/opt/hermes/skills`.
  `hermes-init` adds the companion skill
  `creative/atlas-comfyui-host/SKILL.md` under `/opt/data/skills/`. It gives
  the agent the in-network ComfyUI host; it is guidance, not an override.

## 2. Access

| Path | URL | Notes |
|---|---|---|
| OpenAI-compatible API (direct) | `http://localhost:${HERMES_API_PORT}` (default 63072) | Bearer token: `${HERMES_API_KEY}`. Same surface as OpenAI's `/v1/chat/completions`. |
| Dashboard (container) | `http://hermes:9119` on the backend network | Web admin UI for skills, sessions, model config. No container dashboard host port is published. |
| Dashboard (Kong) | `http://hermes.localhost:${KONG_HTTP_PORT}` (default 63000) | Off by default; exists only with `HERMES_DASHBOARD_ENABLED=true` (see §4). Requires `./start.sh --setup-hosts`. Kong asks for the dashboard credential (`DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`); the dashboard itself has no login. |
| Internal DNS (other containers) | `http://hermes:8642` | Reachable from LiteLLM, n8n, jupyterhub; Backend and OpenClaw get the endpoint but do not call it yet (see §6). |

See the canonical port table at [Ports and Routes](../../docs/reference/ports-routes.md).

## 3. Architecture & wiring

Hermes is wired into the stack in two directions:

1. **Hermes → LiteLLM (outbound)** — Hermes calls
   `http://litellm:4000/v1/chat/completions` for every LLM operation. Pick
   the model via `HERMES_DEFAULT_MODEL` (any name LiteLLM exposes).
2. **LiteLLM → Hermes (inbound)** — `services/litellm/init/scripts/init.py` appends
   a `hermes-agent` row to LiteLLM's `model_list` when `HERMES_SOURCE !=
   disabled`. Consequence: Open WebUI, n8n, backend and JupyterHub see
   `hermes-agent` in their model lists automatically — no per-consumer
   wiring. OpenClaw sees it through its `litellm` provider (see the
   [OpenClaw README](../openclaw/README.md)).

The loop is intentional. Hermes is the agent runtime above raw chat; LiteLLM
is the single front door for LLM traffic.

### 3.1. Optional integration points (wired by `hermes-init`)

`services/hermes/init/scripts/init-hermes.sh` renders `/opt/data/config.yaml` from
environment. When the underlying service is enabled, Hermes gets:

| Hermes feature | Stack service | Mechanism |
|---|---|---|
| LLM reasoning | LiteLLM | `model.provider: custom`, `base_url: http://litellm:4000/v1` |
| TTS (text-to-speech) | Speaches (Kokoro/Piper, default) / Chatterbox (voice cloning) | `tts.provider: openai`, `tts.openai.base_url: ${TTS_ENDPOINT}/v1`, set from the active TTS engine (for example `http://speaches:8000/v1` or `http://chatterbox:4123/v1`). The key is `VOICE_TOOLS_OPENAI_KEY`, set from `TTS_INTERNAL_API_KEY` (the Speaches key, or the placeholder `not-required`), so audio never reaches api.openai.com, even when `OPENAI_API_KEY` is set. With TTS disabled, init omits the block. Hermes then uses its default `edge` provider, which sends the text to Microsoft's Edge TTS cloud service. |
| STT (speech-to-text) | Speaches (Faster-Whisper, default) / Parakeet (NVIDIA NeMo) / whisper.cpp (Apple Silicon) | `stt.provider: openai`, `stt.openai.base_url: ${STT_ENDPOINT}/v1`, `stt.openai.api_key: ${STT_INTERNAL_API_KEY}`, all set from the active STT engine. Hermes ignores the base URL without a key, so init writes the placeholder `not-required` when the key is blank. |
| Web search | SearXNG | `SEARXNG_URL=http://searxng:8080` on the hermes container plus `web.search_backend: searxng` |
| Image generation | ComfyUI | Companion skill `/opt/data/skills/creative/atlas-comfyui-host/SKILL.md` tells the agent that ComfyUI is at `http://comfyui:18188`. The bundled `creative/comfyui` skill still uses `127.0.0.1:8188`, so this is guidance, not a config override. |

When an optional speech or web-search dependency is `disabled`, init omits its
integration block from `config.yaml`. Hermes can still use [upstream
defaults](https://github.com/NousResearch/hermes-agent/blob/2bd1977d8fad185c9b4be47884f7e87f1add0ce3/tools/tts_tool.py#L347-L349).
Without a TTS block, Hermes selects the default `edge` provider. If `edge-tts`
is available, Edge synthesis sends text to Microsoft's cloud service. Startup
does not fail because an optional integration is omitted.

## 4. Configuration

```bash
HERMES_SOURCE=container             # container | localhost | disabled
HERMES_IMAGE=nousresearch/hermes-agent:v2026.6.19
HERMES_API_PORT=63072
HERMES_DASHBOARD_PORT=63073         # reserved compatibility allocation; no container host publish
HERMES_DASHBOARD_ENABLED=false      # requested setting; off by default (true enables the dashboard and its Chat tab)
HERMES_DASHBOARD_INSECURE=true      # applies only when the dashboard is enabled
HERMES_DASHBOARD_OAUTH_CLIENT_ID=    # provisioned upstream client, if using OAuth
HERMES_DASHBOARD_TUI=1              # inert in v2026.6.19 — the Chat tab is always on (see below)
HERMES_DEFAULT_MODEL=               # blank = hermes-init auto-picks from LiteLLM's model_list
HERMES_CONTEXT_LENGTH=65536         # hard floor; leave alone
HERMES_API_KEY=                     # auto-generated if empty
HERMES_LITELLM_API_KEY=             # auto-generated; Hermes's scoped LiteLLM key (never the master key)
STT_INTERNAL_API_KEY=               # Parakeet token, compatibility dummy, or blank; auto-derived
HERMES_MEMORY_LIMIT=4g
HERMES_CPU_LIMIT=2.0
```

**Auto-default model.** When `HERMES_DEFAULT_MODEL` is blank, `hermes-init`
queries `http://litellm:4000/v1/models` at startup. It picks the first match
from a priority list: `ollama/qwen3.8:latest` → `claude-sonnet-4-6` →
`claude-opus-4-7` → `gpt-5` → `gpt-5-codex` → `gpt-5-mini`. If none matches,
it picks the first remaining chat model, excluding `hermes-agent`, `lightrag`
and embedding models. If no chat model is available, `hermes-init` fails and
Hermes does not start; set `HERMES_DEFAULT_MODEL`. An operator value is never
overridden.

**Dashboard launch policy.** Atlas recomputes `HERMES_DASHBOARD_EFFECTIVE` from the requested setting and launch sources.
For container Hermes with `KONG_API_GATEWAY_SOURCE=container`, Atlas forwards `HERMES_DASHBOARD_ENABLED`; missing or empty requests retain the `false` default.
Missing Kong source retains the fixed-container default. Other Kong sources, including blank or unsupported values, disable the managed dashboard.
Localhost Hermes is an operator-run process; Atlas does not manage its dashboard.

An ordinary Atlas launch does not start the dashboard. To serve it through Kong, set `HERMES_DASHBOARD_ENABLED=true` in `.env` and run `./start.sh` again; `hermes.localhost` then routes to it. Raw Compose defaults the effective flag to `false` until Atlas computes it.
This configuration check does not monitor gateway health. It preserves the requested flag when the managed dashboard cannot run.

**Dashboard Chat tab.** Hermes v2026.6.19 always embeds a `hermes --tui`
terminal as a Chat tab (`/api/pty`, `/api/ws`) and ignores
`HERMES_DASHBOARD_TUI`. The tab is a full agent with a terminal tool, and it is off by default.
While `HERMES_DASHBOARD_INSECURE=true`, backend-network peers need no login. Kong requires the dashboard credential,
and the container publishes no dashboard host port.

The agent holds only `HERMES_LITELLM_API_KEY`, a scoped LiteLLM virtual key, never `LITELLM_MASTER_KEY`. That key
sits in the agent's environment and in `/opt/data/config.yaml`, and it reaches only the models in the scope below.

**Scoped LiteLLM key (#1377).** `hermes-init` registers `HERMES_LITELLM_API_KEY` with LiteLLM at every start, through
`/key/update`, or through `/key/delete` and `/key/generate` (alias `atlas-hermes`) when the update fails.
The scope is every model LiteLLM lists except `hermes-agent`, plus `HERMES_DEFAULT_MODEL`. It holds both names of an Ollama model, because Hermes drops the `ollama/` prefix before it calls LiteLLM.

`hermes-init` is the only container that holds the master key. It uses that key only to read the model catalog and register this key. A model pulled after startup joins the scope at the next `./start.sh`, as it joins the picker.

The key sets no spend budget. To rotate it, clear `HERMES_LITELLM_API_KEY` in `.env` and run `./start.sh`. On 2026-12-24, LiteLLM v1.84.0 refused `/key/generate`, `/key/update` and `/key/delete` with this key (HTTP 401).

Nous Portal OAuth requires an upstream authentication provider with a provisioned client ID before setting `HERMES_DASHBOARD_INSECURE=false`.

Atlas passes through `HERMES_DASHBOARD_OAUTH_CLIENT_ID` unchanged but does not provision clients.
The upstream provider uses a nonempty environment client ID before `dashboard.oauth.client_id` in persistent configuration.
With `HERMES_DASHBOARD_INSECURE=false` and no configured provider, the default container refuses dashboard startup and restarts.

See [provider registration](https://github.com/NousResearch/hermes-agent/blob/2bd1977d8fad185c9b4be47884f7e87f1add0ce3/plugins/dashboard_auth/nous/__init__.py#L601-L667),
[client resolution](https://github.com/NousResearch/hermes-agent/blob/2bd1977d8fad185c9b4be47884f7e87f1add0ce3/plugins/dashboard_auth/nous/__init__.py#L565-L584), and the [startup guard](https://github.com/NousResearch/hermes-agent/blob/2bd1977d8fad185c9b4be47884f7e87f1add0ce3/hermes_cli/web_server.py#L12776-L12825).
Reference: [upstream Web-Dashboard docs](https://hermes-agent.nousresearch.com/docs/user-guide/features/web-dashboard).

Use `./start.sh` for the guided wizard, or pass `--hermes-source <option>`
for scripted changes.

`STT_INTERNAL_API_KEY` follows the STT source. It is `PARAKEET_API_TOKEN` for Parakeet and `SPEACHES_API_KEY` for Speaches. Other enabled engines get `sk-unused`, and it is empty when STT is disabled. `hermes-init` writes it into the server-side provider configuration. It is not a browser credential; do not emit it in tool output.

`TTS_INTERNAL_API_KEY` follows the TTS source the same way. The `hermes` container sends it as `VOICE_TOOLS_OPENAI_KEY`, which falls back to `not-required`.

### 4.1. Containerize vs. localhost

| Scenario | Recommended SOURCE |
|---|---|
| Hermes consumed by Open WebUI / n8n / OpenClaw (default) | **container** |
| Hermes operates your real machine (real shell, real browser) | `localhost` |
| Microphone-driven live voice mode | `localhost` (container mic passthrough is non-trivial) |
| Resource-constrained machine | `disabled` |

With `localhost`, `hermes.localhost` targets `HERMES_LOCALHOST_DASHBOARD_PORT` (default 9119) when container Kong and the requested dashboard flag permit routing.
Set the host dashboard port in `.env`; the wizard edits only `HERMES_LOCALHOST_PORT`.

With `localhost`, LiteLLM's `hermes-agent` route sends Atlas's `HERMES_API_KEY` as the bearer token. Set `HERMES_API_KEY` in `.env` to the host instance's own `API_SERVER_KEY`, or every call through LiteLLM returns 401. Atlas renders none of the config above (TTS, STT, SearXNG, ComfyUI) for a host instance; configure it on the host.

## 5. Known caveats

- **`HERMES_UID` must be 1–65534** — the image's boot hook
  (`/opt/hermes/docker/stage2-hook.sh`) ignores `0` and other out-of-range
  values and keeps the `hermes` user at UID 10000. The stack default is
  `10000`.
- **Gateway warning on first boot** — the gateway logs
  `WARNING gateway.run: No user allowlists configured. All unauthorized
  users will be denied.` This applies to the messaging-platform allowlists
  (Telegram, Discord and others), not to the OpenAI-compatible API. When you
  connect messaging channels, set `GATEWAY_ALLOW_ALL_USERS=true` in
  `/opt/data/.env` (`HERMES_HOME` in the container). Or configure
  per-platform allowlists (`TELEGRAM_ALLOWED_USERS=...`,
  `DISCORD_ALLOWED_USERS=...`).
- **Image pin** — Atlas pins the dated release
    `nousresearch/hermes-agent:v2026.6.19`. Upstream also publishes immutable
    `sha-<commit>` tags. To pin one build, set `HERMES_IMAGE` to a `sha-` tag:

    ```bash
    # In .env — pin a specific build
    HERMES_IMAGE=nousresearch/hermes-agent:sha-e85592591e8028cceecb0ea2b4992a1643b52f93
    ```

    Tags are listed at <https://hub.docker.com/r/nousresearch/hermes-agent/tags>.

- **ComfyUI hard-coded URL** — the bundled `creative/comfyui` skill uses
  `127.0.0.1:8188`. The companion skill `creative/atlas-comfyui-host` under
  `/opt/data/skills/` gives the in-network host. If a workflow ignores it,
  add a `socat` sidecar that maps `127.0.0.1:8188 → comfyui:18188`.
- **Open WebUI model-list cache** — Open WebUI caches the LiteLLM model list
  for 5 minutes (`MODELS_CACHE_TTL=300`). After first start, `hermes-agent`
  can take up to 5 minutes to appear in the dropdown. Set
  `OPEN_WEB_UI_MODEL_CACHE_TTL=0` to disable the cache while you develop.

## 6. Integration notes

Hermes needs LiteLLM. TTS, STT, ComfyUI and SearXNG are optional (§3.1).
Open WebUI, n8n and JupyterHub reach Hermes as the `hermes-agent` LiteLLM
model. n8n and JupyterHub also get `HERMES_ENDPOINT` for direct calls. Backend
and OpenClaw receive `HERMES_ENDPOINT` and `HERMES_API_KEY` but do not call
Hermes yet.

## 7. RAG capability via LightRAG

Hermes has no direct LightRAG tool. This release cannot declare an HTTP tool in `config.yaml`; its `tools:` section holds only built-in tool settings. LightRAG is reachable as the `lightrag` model through LiteLLM. `LIGHTRAG_INTERNAL_URL` and `LIGHTRAG_API_KEY` reach hermes-init for a future MCP or skill integration.

## 8. Hermes → Airflow integration

Hermes can trigger Airflow DAG runs through the Airflow REST API. Airflow
3.x's public `/api/v2/` uses JWT bearer tokens, not HTTP basic auth.
Exchange the admin password for a JWT, then trigger the run.
Run from the repository root with the bootstrapper dependencies available through `uv`.
The parser reads `.env` by default; set `ATLAS_ENV_FILE` for a custom active file.
It preserves literal values and stops before a request if the password is missing or blank:

```bash
PYTHONPATH=bootstrapper uv run --project bootstrapper python - <<'PYAIRFLOW'
import json
import subprocess
import sys
from core.config_parser import ConfigParser

parser = ConfigParser(root_dir=".")
if not parser.env_file_path.is_file():
    sys.exit("The active Atlas env file does not exist.")
env = parser.parse_env_file()
password = env.get("AIRFLOW_ADMIN_PASSWORD", "")
if not password:
    sys.exit("Set a nonempty AIRFLOW_ADMIN_PASSWORD in the active Atlas env file.")
base = f"http://airflow.localhost:{env.get('KONG_HTTP_PORT') or '63000'}"
auth = subprocess.run(
    ["curl", "-fsS", "-X", "POST", "-H", "Content-Type: application/json",
     "--data-binary", "@-", f"{base}/auth/token"],
    input=json.dumps({"username": "admin", "password": password}),
    text=True, stdout=subprocess.PIPE, check=True,
)
token = json.loads(auth.stdout).get("access_token")
if not isinstance(token, str) or not token or any(c.isspace() for c in token):
    sys.exit("Airflow did not return an access token; the DAG was not triggered.")
subprocess.run(
    ["curl", "-fsS", "-X", "POST", "-H", f"Authorization: Bearer {token}",
     "-H", "Content-Type: application/json", "--data-binary", "@-",
     f"{base}/api/v2/dags/example_etl_with_llm/dagRuns"],
    input=json.dumps({"logical_date": None, "conf": {}}), text=True, check=True,
)
PYAIRFLOW
```

In this pattern, Hermes decides that a request needs a long-running pipeline
and triggers an Airflow DAG. See the [Airflow README](../airflow/README.md)
for the example DAG.

## 9. References

- Upstream repo — <https://github.com/NousResearch/hermes-agent>
- Official docs — <https://hermes-agent.nousresearch.com/docs/>
- Open WebUI integration guide — <https://hermes-agent.nousresearch.com/docs/user-guide/messaging/open-webui>
- Docker / bridged-network compose form — <https://hermes-agent.nousresearch.com/docs/user-guide/docker>

## 10. Capabilities & limitations

<a id="12-capabilities-limitations"></a>
<a id="12-capabilities--limitations"></a>

Support tier: **experimental** — Capability contract declared; no cited cold-start, workflow, or upgrade qualification run yet (evidence at `v0.1.0`).

| Capability | Status | Verification | Notes |
|---|---|---|---|
| LiteLLM-backed programmable agent | supported | tested | Atlas renders one usable default chat model from LiteLLM, filters recursive aliases, and exposes Hermes back through LiteLLM as hermes-agent. The agent holds a scoped LiteLLM key, not the master key. |
| Source-aware agent tools | partial | tested | Init renders enabled speech and SearXNG settings in the shape Hermes reads, plus a ComfyUI host companion skill. Unavailable services are omitted. LightRAG is reachable only through LiteLLM. Airflow triggering remains a user-authored skill or curl pattern. |
| Container and operator-host lifecycle | partial | tested | Atlas manages the container and its generated config. Localhost mode only resolves an operator-run API and dashboard, and cannot guarantee their setup, tools, or process supervision. |
| Hermes API and dashboard authentication | partial | documented | The API uses HERMES_API_KEY. The dashboard is off by default (HERMES_DASHBOARD_ENABLED=false). When enabled, configured container Kong protects it with Basic auth. No dashboard host port is published. Backend-network peers remain unauthenticated in insecure mode. |
| Agent workspace persistence | partial | documented | Sessions, memories, skills, auth, and logs persist in one hermes-data volume, with no shared database, tenant isolation, replication, or cross-service artifact store. |
| Backend and OpenClaw direct bridges | stubbed | tested | Atlas injects Hermes endpoint credentials into Backend and OpenClaw, but neither currently calls the promised direct bridge. Open WebUI and n8n use LiteLLM or manual HTTP paths instead. |
| Untrusted autonomous tool isolation | not-supported | documented | Hermes skills can execute tools and code with the runtime's mounted workspace and network access. Atlas provides no per-user sandbox or policy engine for untrusted agent execution. |

## 11. Troubleshooting

Run from the repository root with the bootstrapper dependencies available through `uv`.
The HTTP checks read the active Atlas env file: `.env` by default, or `ATLAS_ENV_FILE`.
Use your deployment’s usual Compose options for the Docker commands.

```bash
env_get() {
  PYTHONPATH=bootstrapper uv run --project bootstrapper python - "$@" <<'PYENV'
import sys
from core.config_parser import ConfigParser

parser = ConfigParser(root_dir=".")
if not parser.env_file_path.is_file():
    sys.exit("The active Atlas env file does not exist.")
key = sys.argv[1]
fallback = sys.argv[2] if len(sys.argv) == 3 else ""
value = parser.parse_env_file().get(key) or fallback
if not value:
    sys.exit(f"Set a nonempty {key} in the active Atlas env file.")
print(value)
PYENV
}
PROJECT_NAME=$(env_get PROJECT_NAME atlas) || exit 1
HERMES_API_PORT=$(env_get HERMES_API_PORT 63072) || exit 1
LITELLM_PORT=$(env_get LITELLM_PORT 63040) || exit 1
HERMES_API_KEY=$(env_get HERMES_API_KEY) || exit 1
LITELLM_MASTER_KEY=$(env_get LITELLM_MASTER_KEY) || exit 1

# Service status
docker ps --all --filter "name=^${PROJECT_NAME}-hermes"

# Logs
docker logs -f "${PROJECT_NAME}-hermes"
docker logs "${PROJECT_NAME}-hermes-init"   # one-shot config rendering

# Verify the OpenAI-compatible API is up
curl -fsS http://localhost:${HERMES_API_PORT}/v1/models \
  -H "Authorization: Bearer ${HERMES_API_KEY}" | jq .

# Verify hermes-agent appears in LiteLLM's model_list
curl -fsS http://localhost:${LITELLM_PORT}/v1/models \
  -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" | jq '.data[].id' | grep hermes

# Inspect the rendered config Hermes is using
docker exec "${PROJECT_NAME}-hermes" cat /opt/data/config.yaml
```

For general startup and routing issues, see [Troubleshooting](../../docs/quick-start/troubleshooting.md).

## 12. Dependencies & Integrations

<a id="10-dependencies-integrations"></a>
<a id="10-dependencies--integrations"></a>

### 12.1. Current — Upstream (this service calls)

<a id="101-current-upstream-this-service-calls"></a>
<a id="101-current--upstream-this-service-calls"></a>

_Rows marked planned are documented or intended, not wired yet._

| Service | Category | Status |
|---|---|---|
| litellm ↔ | llm | current |
| comfyui | media | current |
| searxng | media | current |
| stt-provider | media | current |
| tts-provider | media | current |
| airflow | agents | planned |
| lightrag | agents | planned |

### 12.2. Current — Downstream (services that call this)

<a id="102-current-downstream-services-that-call-this"></a>
<a id="102-current--downstream-services-that-call-this"></a>

| Service | Category |
|---|---|
| kong | infra |
| litellm ↔ | llm |
| n8n | agents |
| jupyterhub | apps |

### 12.3. Architecture diagram

<a id="103-architecture-diagram"></a>

![hermes architecture](./architecture.svg)

[Open the full-size diagram](./architecture.html) for a full-screen view.

### 12.4. Future — Missing pair integrations

<a id="104-future-missing-pair-integrations"></a>
<a id="104-future--missing-pair-integrations"></a>

- **hermes ↔ neo4j** — *Why:* Adds durable cross-session episodic memory (entities, relations) queryable from other services, replacing flat-file state under `/opt/data`. *Mechanism:* Custom skill over `bolt://neo4j-graph-db:7687` exposed as a `memory.graph` tool. *Effort:* medium. *Confidence:* medium.
- **hermes ↔ weaviate** — *Why:* Semantic recall across sessions and ingested docs, reusing the in-stack `multi2vec-clip` vectorizer. *Mechanism:* Skill calling `http://weaviate:8080/v1/objects` against a `HermesMemory` class. *Effort:* medium. *Confidence:* medium.
- **hermes ↔ minio** — *Why:* Skill outputs (ComfyUI images, STT transcripts) get shareable URLs other services can fetch instead of being trapped in a bind mount. *Mechanism:* New `hermes-artifacts` bucket via the existing `minio-init` IAM pattern; S3 SigV4 against `http://minio:9000`. *Effort:* small. *Confidence:* high.
- **hermes ↔ n8n** — *Why:* Reverses the one-way edge so Hermes can call n8n workflows as tools. The 400+ n8n connectors then become Hermes capabilities without per-platform skills. *Mechanism:* Generic "call-n8n" skill POSTing to `http://n8n:5678/webhook/<id>` with `N8N_WEBHOOK_TOKEN`. *Effort:* small. *Confidence:* high.
- **hermes ↔ doc-processor** — *Why:* Lets Hermes answer questions about uploaded PDFs by routing them through the in-stack Docling parser before context or vector ingest. *Mechanism:* Skill POSTing multipart to `${DOCLING_ENDPOINT}/v1/document/convert` with the Docling bearer token. Hermes does not receive `DOCLING_ENDPOINT` or `DOCLING_API_TOKEN` yet. The agent can read its environment (§4), so it would see that token. *Effort:* small. *Confidence:* medium.
- **hermes ↔ supabase** — *Why:* A JWT-scoped shared session store lets one Hermes session follow a user across Open WebUI, JupyterHub and OpenClaw. Sessions are then not pinned to single-tenant `/opt/data`. *Mechanism:* Skill writing to `hermes_sessions` via PostgREST at `http://supabase-api:3000`, keyed by Supabase JWT `sub`. *Effort:* medium. *Confidence:* medium.

### 12.5. Future — Candidate new services

<a id="105-future-candidate-new-services"></a>
<a id="105-future--candidate-new-services"></a>

_No high-confidence opportunities identified._

### 12.6. Future — Unused features in this service

<a id="106-future-unused-features-in-this-service"></a>
<a id="106-future--unused-features-in-this-service"></a>

- **MCP server mode** — *Why pursue:* Unlocks tool-use over Neo4j/Weaviate/MinIO/n8n via a uniform protocol instead of bespoke skills, leveraging Hermes's existing MCP-client support. *Effort:* medium.
- **Messaging-platform allowlists** — *Why pursue:* Wiring `GATEWAY_ALLOW_ALL_USERS`, `TELEGRAM_ALLOWED_USERS`, and `DISCORD_ALLOWED_USERS` is required before OpenClaw can safely bridge Hermes to Telegram/Discord/WhatsApp without an open relay. *Effort:* small.
- **Per-user / multi-tenant sessions** — *Why pursue:* Needed for any shared deployment beyond a single developer's laptop; current `/opt/data` layout is single-tenant. *Effort:* large.
- **Voice mode (mic passthrough)** — *Why pursue:* Enables true voice agent UX in-stack, currently gated on running Hermes via `localhost` SOURCE for mic access. *Effort:* large.
- **Skill marketplace / dynamic skill install** — *Why pursue:* Lets users add capabilities without rebuilding the image; Hermes upstream already supports dynamic skill loading. *Effort:* medium.
