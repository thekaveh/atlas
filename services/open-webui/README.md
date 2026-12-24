# 5.2.38. Open WebUI

**Port:** 63096
**SOURCE variable:** `OPEN_WEB_UI_SOURCE`
**SOURCE options:** container, disabled

## 1. Overview

Main browser chat UI. It adapts to the configured LLM provider and to the enabled stack services. Its model list comes from the LiteLLM gateway.

## 2. Access

| Path | URL | Notes |
|---|---|---|
| Direct | http://localhost:63096 | Container source only. |
| Kong | http://chat.localhost:63000 | Needs `./start.sh --setup-hosts`. |

The URLs show the ports for the default `BASE_PORT=63000`. See the canonical port table at [Ports and Routes](../../docs/reference/ports-routes.md).

Sign in with the admin account that `open-webui-init` creates: `OPEN_WEB_UI_ADMIN_EMAIL` (default `admin@localhost`) and `OPEN_WEB_UI_ADMIN_PASSWORD` from `.env`. The bootstrapper replaces the placeholder password `admin` with a generated one at start.

## 3. Configuration

`OPEN_WEB_UI_SOURCE=container|disabled`. Other settings are the `OPEN_WEB_UI_*` variables in `.env` (see the [env-vars reference](../../docs/reference/env-vars.md)).

**Saved admin settings override `.env`.** Open WebUI keeps its connection, audio and image settings as persistent config. `ENABLE_PERSISTENT_CONFIG` defaults to true, and Atlas does not change it. The injected env vars only seed the first boot. After an admin saves the Connections, Audio or Images page, the stored value wins. Later STT/TTS source switches, `PARAKEET_API_TOKEN` regenerations and `LITELLM_MASTER_KEY` changes are then ignored. Update the page, or reset the value in Admin Settings.

**Healthcheck.** The compose file runs the image's `/health` check every 15 s, with a 180 s start period that also covers database migrations. A cold start on an empty data volume was healthy in 10–11 s (#1356).

**Shared Redis database.** Open WebUI's websocket store uses Redis database `OPEN_WEB_UI_REDIS_DB` (default `2`) with the key prefix `openwebui`. LightRAG's KV and doc-status storage also uses database `2`. To keep them apart, set `OPEN_WEB_UI_REDIS_DB` to another database number.

## 4. Integration notes

### 4.1. Models and Hermes

When [Hermes Agent](../hermes/README.md) is enabled (`HERMES_SOURCE != disabled`), it appears in the model dropdown as `hermes-agent` through the LiteLLM gateway; no per-WebUI wiring is needed. The model-list cache TTL is 5 minutes (`OPEN_WEB_UI_MODEL_CACHE_TTL=300`), so a newly enabled Hermes can take that long to appear. Set the TTL to `0` during development.

### 4.2. Image generation

**"Generate image" in chat needs one checkpoint.** Select `v1-5-pruned-emaonly` in the wizard, or add it to `COMFYUI_USER_MODELS`, with ComfyUI enabled. Without it, `./start.sh` sets `OPEN_WEB_UI_ENABLE_IMAGE_GENERATION=false` and the button stays hidden.

At the first start with the checkpoint, `open-webui-init` saves the image settings through Open WebUI's API: the workflow `extras/workflows/default-text-to-image.json`, its node map and the model. It writes them only while the engine is ComfyUI and no node map is saved. It keeps a model that is already set.

Open WebUI then keeps these settings in its database, and they override the environment. After you change `COMFYUI_SOURCE`, set the new ComfyUI address under Admin Settings → Images. Turn image generation off there if you disable ComfyUI.

The bundled ComfyUI tool is separate. It goes through the Backend and does not use these settings.

### 4.3. Bundled tools and Backend access

**Bundled tools.** Open WebUI offers every `Tools` method whose name does not start with `__` to the model. The bundled tools therefore keep helpers (the Backend header builder, the blocking research runner) outside the `Tools` class. Long research calls run in a worker thread, so they do not stall the server's event loop.

**Backend token.** The bundled memory and ComfyUI tools call the Backend from Open WebUI's server process with the auto-generated `BACKEND_OPEN_WEBUI_API_TOKEN`. The header goes on every Backend request and never reaches browser JavaScript. The tool code may delegate the authenticated Open WebUI user id. The Backend accepts this token only on memory and legacy ComfyUI routes.

**Identity sync.** `open-webui-init` installs an idempotent trigger and backfill that copy valid Open WebUI user UUIDs into `public.users`, so memory rows keep their foreign-key owner. `public.users` has row-level security, so `supabase-db-init` gives the Open WebUI database role its own policy ("Atlas open-webui identity sync"). In the `auth` schema, the role can read only `auth.users.id`, not password hashes or recovery tokens.

**Memory extraction** runs after the reply, in two daemon workers with a four-job queue. When the queue is full, the job is skipped with a short diagnostic. A Backend non-success response counts as an extraction failure. Chat replies never wait for extraction.

The `min_messages` filter valve (default 4) is the minimum chat length before a job starts. Each job sends the non-empty text of the last `min_messages` messages; `0` sends the whole chat. The Backend's `MemoryExtractRequest` limit caps a job at the newest 100 messages, each clipped to 20,000 characters. The Memory Assistant tool clips `remember` text to 20,000 characters and `recall` queries to 4,000 characters, the Backend request limits.

The tool and function folders are mounted read-only; `open-webui-init` registers them through the API.

### 4.4. Speech-to-text authentication

The STT API key depends on the STT source:

- For either Parakeet source, `OPEN_WEB_UI_STT_API_KEY` is derived from the generated `PARAKEET_API_TOKEN`.
- For a Speaches source, it is the generated `SPEACHES_API_KEY`.
- For other enabled STT engines, it is the compatibility value `sk-unused`.
- When STT is disabled, it is blank.

`OPEN_WEB_UI_TTS_API_KEY` (sent as `AUDIO_TTS_OPENAI_API_KEY`) follows the TTS source the same way: `SPEACHES_API_KEY` for Speaches, `sk-unused` for Chatterbox, blank when TTS is disabled.

The value is injected only into Open WebUI's server process. Do not expose it through browser-side tools or logs.

### 4.5. Atlas Safe Prompt Middleware

`extras/functions/atlas_safe_prompt_middleware.py` is the `Atlas Safe Prompt Middleware` Filter Function. `open-webui-init` registers it at startup, inactive and not global. It runs on a chat only after an admin does all three steps in Open WebUI's Functions settings:

1. Turn on its `enabled` valve (default `false`).
2. Activate the function.
3. Make it global, or attach it to models.

The same activation applies to every registered Filter Function, including `Memory Auto-Extraction`.

When enabled, the filter runs inside Open WebUI before requests reach LiteLLM. It redacts obvious accidental secrets from user messages, such as bearer tokens, `sk-...` API keys, AWS access keys and password assignments. It covers Open WebUI chat traffic only. LiteLLM remains the universal model gateway, and LiteLLM + Langfuse remains the stack-wide observability path for tracing, latency and cost. OpenLIT remains deferred as a separate service.

Atlas ships no Open WebUI Pipelines: upstream now marks Pipelines as legacy for new deployments and recommends in-process Functions, Tools, OpenAPI servers or MCP servers. So standalone Pipelines are intentionally not added, and the middleware runs in Open WebUI with no extra worker container, port, Kong alias or SOURCE variable.

## 5. Capabilities & limitations

<a id="7-capabilities-limitations"></a>
<a id="7-capabilities--limitations"></a>

Support tier: **experimental** — Capability contract declared; no cited cold-start, workflow, or upgrade qualification run yet (evidence at `v0.1.0`).

| Capability | Status | Verification | Notes |
|---|---|---|---|
| Unified browser chat through LiteLLM | supported | tested | Atlas initializes an Open WebUI administrator and routes its OpenAI-compatible model traffic through the LiteLLM catalog, including Hermes when enabled. |
| Source-aware speech and image features | partial | tested | Open WebUI receives the selected speech endpoints and ComfyUI settings. Model readiness, disabled providers, source-specific credentials, saved admin settings, and an unselected v1-5-pruned-emaonly checkpoint for built-in image generation can leave individual features unavailable. |
| Backend memory and research tools | partial | tested | Bundled server-side tools use scoped Backend tokens and synchronized user identities, but extraction is bounded best-effort and research depends on Local Deep Researcher availability. |
| Safe prompt secret redaction | partial | tested | The registered filter redacts common secret patterns only after an administrator enables its default-off valve. It covers Open WebUI user messages, not stack-wide traffic. |
| Open WebUI access control | supported | tested | Direct and CORS-only chat.localhost paths rely on Open WebUI's own account and session authentication; Kong provides routing but no additional login layer. |
| Chat data and upload persistence | partial | documented | Application state uses Postgres and a named Open WebUI data volume, but MinIO/S3 storage, replicated file state, and a tested restore workflow are not configured. |
| Shared multi-replica WebUI availability | not-supported | documented | Redis backs websocket coordination, but Atlas runs one Open WebUI process and one init job without a certified horizontally scaled application or file-storage topology. |

## 6. Troubleshooting

Replace `<project>` with `PROJECT_NAME` from `.env` (default `atlas`).

```bash
# Check service status
docker ps --all --filter "name=^<project>-open-web"

# Check logs
docker logs -f <project>-open-web-ui
docker logs <project>-open-webui-init
```

For general startup and routing issues, see [Troubleshooting](../../docs/quick-start/troubleshooting.md).

## 7. Dependencies & Integrations

<a id="5-dependencies-integrations"></a>
<a id="5-dependencies--integrations"></a>

### 7.1. Current — Upstream (this service calls)

<a id="51-current-upstream-this-service-calls"></a>
<a id="51-current--upstream-this-service-calls"></a>

| Service | Category |
|---|---|
| redis | data |
| supabase | data |
| litellm | llm |
| comfyui | media |
| stt-provider | media |
| tts-provider | media |
| backend | apps |
| local-deep-researcher | apps |

### 7.2. Current — Downstream (services that call this)

<a id="52-current-downstream-services-that-call-this"></a>
<a id="52-current--downstream-services-that-call-this"></a>

| Service | Category |
|---|---|
| kong | infra |

### 7.3. Architecture diagram

<a id="53-architecture-diagram"></a>

![open-webui architecture](./architecture.svg)

[Open the full-size diagram](./architecture.html) for a full-screen view.

### 7.4. Future — Missing pair integrations

<a id="54-future-missing-pair-integrations"></a>
<a id="54-future--missing-pair-integrations"></a>

- **open-webui ↔ searxng** — *Why:* Open WebUI can use SearXNG as a web-search provider for in-chat grounding. Atlas wires SearXNG to Hermes, mcp-servers, n8n, JupyterHub and Local Deep Researcher, not to Open WebUI. *Mechanism:* `ENABLE_WEB_SEARCH=true` + `WEB_SEARCH_ENGINE=searxng` + `SEARXNG_QUERY_URL=http://searxng:8080/search?q=<query>&format=json`. *Effort:* small. *Confidence:* high.
- **open-webui ↔ jupyterhub** — *Why:* Open WebUI ships a Jupyter-backed code-execution engine. It runs LLM-emitted Python in a real kernel with persistent state, instead of the in-browser Pyodide sandbox. *Mechanism:* `CODE_EXECUTION_ENGINE=jupyter` + `CODE_EXECUTION_JUPYTER_URL=http://jupyterhub:8888` + `CODE_EXECUTION_JUPYTER_AUTH=token` (mirror for `CODE_INTERPRETER_*`). *Effort:* medium. *Confidence:* high.
- **open-webui ↔ minio** — *Why:* Chat uploads, generated images and TTS audio live in a Docker volume and vanish on `--cold`. Open WebUI supports S3 storage natively, and MinIO is already in the stack. *Mechanism:* `STORAGE_PROVIDER=s3` + `S3_ENDPOINT_URL=http://minio:9000` + `S3_BUCKET_NAME=openwebui` with MinIO credentials, plus an `mc mb` init step. *Effort:* small. *Confidence:* high.
- **open-webui ↔ n8n** — *Why:* n8n workflows could appear in chat as Open WebUI Tools. Users could then trigger automations ("email this summary", "create a Jira ticket") without writing Python. *Mechanism:* register an OpenAPI tool server pointing at an n8n webhook that serves `openapi.json` (via a workflow-to-schema wrapper). *Effort:* medium. *Confidence:* medium.
- **open-webui ↔ neo4j** — *Why:* The existing `memory_tool.py` writes flat memories to Postgres; a Neo4j-backed graph would link entity → fact → source-conversation and power richer recall. *Mechanism:* extend `extras/tools/memory_tool.py` to call a backend endpoint that writes Cypher to `bolt://neo4j-graph-db:7687`. *Effort:* medium. *Confidence:* medium.

### 7.5. Future — Candidate new services

<a id="55-future-candidate-new-services"></a>
<a id="55-future--candidate-new-services"></a>

- **mcpo** ([details](../../docs/reference/candidate-decisions.md#candidate-mcpo)) — *Headline:* Open WebUI's MCP-to-OpenAPI proxy exposes any stdio/SSE MCP server as a REST tool server consumable by Open WebUI and LiteLLM. *Wires into:* open-webui, hermes, litellm, n8n, kong.

### 7.6. Future — Unused features in this service

<a id="56-future-unused-features-in-this-service"></a>
<a id="56-future--unused-features-in-this-service"></a>

- **OIDC / SSO via Supabase Auth** — *Why pursue:* Supabase GoTrue is already running, and Open WebUI supports generic OAuth/OIDC. One login could unify Open WebUI, n8n and JupyterHub identity. *Effort:* medium.
- **Native MCP client** — *Why pursue:* Open WebUI ships a built-in MCP client. Wiring it to stack-local MCP servers (filesystem, git) gives chat real tools without per-tool Python glue. *Effort:* small.
- **Hybrid BM25 + vector reranking** — *Why pursue:* Open WebUI's built-in hybrid search and cross-encoder reranker are off, leaving knowledge-base recall worse than it needs to be. *Effort:* small.
- **Channels / multi-user workspaces** — *Why pursue:* Channels turn the WebUI into a team space with `@model` mentions and pair naturally with the Supabase auth gap above. *Effort:* medium.
- **Notes with agentic access** — *Why pursue:* The built-in rich-text notes editor that LLMs can read and write replaces ad-hoc scratchpads with zero new infrastructure. *Effort:* small.
