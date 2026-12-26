# 10.8. Consumer Manifest Reference

This page is the per-key contract for `atlas.consumer.yml` and for the backend plugin manifest `plugin.yml`. For the walkthrough, the configuration layers and the operating commands, see [Reusing Atlas as Infrastructure](../operations/reusing-atlas.md).

---

## 1. Top-level keys

Pass the manifest with `--consumer` or `ATLAS_CONSUMER_MANIFEST`. Atlas does not find `atlas.consumer.yml` on its own. Relative paths in the manifest resolve from the manifest's directory, not from the Atlas checkout. Loading several manifests, merge order and conflict rules: [Reusing Atlas §6.1](../operations/reusing-atlas.md#61-registering-a-parent-project-with-atlasconsumeryml).

Atlas accepts exactly these keys. An unknown or misspelled key (for example `compose_overlay`) fails validation, and `doctor`'s `consumer-manifests` check fails.

| Key | Purpose | Section |
|---|---|---|
| `name`, `project_name` | Consumer id; Compose project name (`PROJECT_NAME`). | [§2](#2-identity-name-project_name-brand) |
| `brand` | `BRAND_*` values. | [§2](#2-identity-name-project_name-brand) |
| `env` | `file` (flat overlay) and `values` (plain, key-gated or `auto`). | [§3](#3-env) |
| `profile`, `profile_overrides` | Default deployment profile and per-profile overrides. | [§4](#4-profile-profile_overrides) |
| `compose_overlays` | External Compose files appended to the Compose command. | [§5](#5-compose_overlays) |
| `model_sidecars`, `custom_nodes` | Extra ComfyUI and Ollama models; extra ComfyUI nodes. | [§6](#6-model_sidecars-custom_nodes) |
| `storage` | Parent-owned MinIO buckets. | [§7](#7-storage) |
| `backend_plugins` | Plugin roots for the backend seam. | [§8](#8-backend_plugins-and-pluginyml) |
| `litellm_models` | Plugin routes as LiteLLM models. | [§9](#9-litellm_models) |
| `litellm_key` | One scoped LiteLLM key for this consumer (stage 1: generated and exported). | [§9.1](#91-litellm_key-stage-1) |
| `n8n_workflows` | Seeded n8n workflows. | [§10](#10-n8n_workflows) |
| `rag_ingestion_profiles` | RAG ingestion jobs. | [§11](#11-rag_ingestion_profiles) |
| `lightrag_query_profiles` | Named LightRAG query flavors. | [§12](#12-lightrag_query_profiles) |
| `managed_host_services` | Your own host processes. | [§13](#13-managed_host_services) |
| `blender_mcp` | Size of the managed Blender pool. | [§14](#14-blender_mcp) |
| `gateway_routes` | Kong routes to your own web services. | [§15](#15-gateway_routes) |

Unknown keys inside `brand`, `env`, `model_sidecars`, `custom_nodes`, `storage`, `blender_mcp` and each `storage.buckets` entry are rejected the same way.

### 1.1. Reserved names

Atlas rejects a manifest that breaks one of these rules:

- A `litellm_models` alias must not shadow a stack-owned model (`hermes-agent`, `lightrag`, `fal-image`, `tei-rerank`) or any catalog model name.
- n8n workflow ids are namespaced `atlas-consumer-<id>`. The id `plan` is reserved for the seed plan.
- A storage bucket must not reuse a built-in name. Built-in names include `comfyui`, `backend`, `n8n`, `jupyter`, `mlflow`, `lakehouse`, `spark-history`, `raw-assets`, `asset-worker` and `asset-baker`. Every default `MINIO_BUCKET_*` / `ASSET_*_MINIO_BUCKET` value in `.env.example` is also reserved.
- A store's generated `MINIO_BUCKET_<KEY>`, `MINIO_<KEY>_ACCESS_KEY` and `MINIO_<KEY>_SECRET_KEY` names must not match a stack variable or another store's. For example, consumer `asset` with store `baker` would alias asset-baker's credentials.
- A `managed_host_services` name must not match a stack host runtime or an exported service name ([§13](#13-managed_host_services)).

---

## 2. Identity: `name`, `project_name`, `brand`

- **`name`** is the consumer id. Atlas uses it for ownership stamps, storage ids and generated variable names.
- **`project_name`** sets `PROJECT_NAME`, the Docker resource namespace. Atlas validates it at load.
- **`brand`** sets `BRAND_*` values. Allowed keys: `name`, `tagline`, `version`, `author`, `author_email`, `license`, `repo_url`, `logo_file`.

Commit identity in the manifest, not in `.env`: [Reusing Atlas §7.2](../operations/reusing-atlas.md#72-pin-instance-identity-in-the-manifest-not-just-env).

---

## 3. `env`

- **`file`** names a flat overlay with `.env` syntax. `export KEY=` lines and a BOM are accepted.
- **`values`** maps variable names to plain values, key-gated values ([§3.2](#32-key-gated-values)) or the `auto` source sentinel ([§3.3](#33-the-auto-source-sentinel)).

Literal pins can carry an optional reason ([§3.5](#35-pin-reasons)).

Atlas applies `env.values` to `.env` on every start, warm and cold, before it resolves ports. A `*_SOURCE` in `env.values` keeps that service on outside the selected track; a CLI flag beats it.

Overlay files use `KEY=value` and single-line values. Single-quote literals containing backslashes or bare dollar signs; `${VAR}` remains a reference during overlay merges. Unsupported syntax fails with its file, line, and variable name; see the [reuse guide](../operations/reusing-atlas.md).

### 3.1. YAML typing

Atlas parses `env.values` as YAML 1.1. Unquoted `yes`, `no`, `on`, `off`, `true` and `false` are booleans, written to `.env` as `true` / `false`. Quote a value whose YAML type would change its text: `"0755"` (else octal 493), `"1.10"` (else 1.1), `"12:30"` (else 750).

### 3.2. Key-gated values

An `env.values` entry can enable a paid provider only when its key is present, with no wrapper script:

```yaml
env:
  values:
    FAL_SOURCE:
      enabled_if_env: FAL_API_KEY   # env var name, read from the invoking shell
      then: enabled                 # optional; value when the var is set+non-empty (default "enabled")
      else: disabled                # required; value when the var is unset/empty
```

The gate reads `FAL_API_KEY` from the environment when `./start.sh` runs. A blank value counts as absent. A missing `else`, an unknown key, or an env-var name that does not match `^[A-Z][A-Z0-9_]*$` fails validation.

### 3.3. The `auto` source sentinel

A `<SVC>_SOURCE` entry may be `auto`. It resolves once, before source validation, to the best source for this host, and then stays:

```yaml
env:
  values:
    COMFYUI_SOURCE: auto        # Apple Silicon → managed-localhost-mps; NVIDIA → container-gpu; else container-cpu
    LLM_PROVIDER_SOURCE: auto   # host Ollama → ollama-localhost; NVIDIA → ollama-container-gpu; else ollama-container-cpu
```

- **Durable keep.** `auto` keeps a concrete, valid, non-default value already in `.env`, such as a prior `auto` result or an explicit `--<svc>-source` override. The active profile must offer that value; otherwise `auto` resolves again. An override to the service default cannot be told apart from a cold regeneration, so it resolves again. To pin the default, commit the concrete id instead of `auto`.
- **Platform-adaptive.** Resolution follows the service manifest's ordered `sources.auto_prefer` list, matched against a host probe (`apple_silicon`, `nvidia_gpu`, `host_ollama`). Only options offered under the active `--profile` count. A service without `auto_prefer` falls back to its default with a warning.
- **Cold-regen safe.** A regenerated `.env` resolves again for this host. One committed manifest is right on a Metal Mac, an NVIDIA box and Linux CI.
- `doctor`'s `auto-sources` check reports each result and the capability that matched.

### 3.4. Manifest values and derived keys in `.env`

Before the first start, `doctor` and `compose validate` write the manifest values into `.env`, so the compose files resolve. An overlay that uses `${BACKEND_PLUGINS_DIR}` therefore validates on a fresh checkout.

After a start (which records `ATLAS_PROFILE_APPLIED`), they write only keys that `.env` does not have and the five derived keys. The derived keys are `BACKEND_PLUGINS_DIR`, `COMFYUI_CUSTOM_MODELS_FILE`, `COMFYUI_CUSTOM_NODES_FILE`, `OLLAMA_CUSTOM_MODELS` and `OLLAMA_CUSTOM_MODEL_PRICES`. A launch-time `--base-port`, `-p` or `--<svc>-source` therefore keeps its effect.

Do not also set a derived key in `env.values`: Atlas stops with an error that names both places.

Atlas records the derived keys it wrote in `ATLAS_DERIVED_KEYS`. When a later start with a manifest no longer derives a key (for example, you removed `model_sidecars.ollama`), Atlas blanks it. Without a manifest, nothing is blanked. A value from `.env.user` or `ATLAS_ENV_USER_FILE` is never blanked. A derived key that you edit by hand in `.env` stays Atlas-owned and is cleared with its source.

### 3.5. Pin reasons

Use `{value: ..., reason: ...}` to explain a committed literal pin. `value` follows the scalar rules in [§3.1](#31-yaml-typing). An optional `reason` must be non-empty, single-line text.

```yaml
env:
  values:
    SUPAVISOR_SOURCE:
      value: disabled
      reason: Uses session advisory locks.
```

Doctor lists each reason and manifest origin without printing pinned credential values. It warns when a saved value differs from a concrete pin. An `auto` value remains a host-dependent selection, so its resolved value does not trigger that warning.

Explicit source flags still win, with a reason warning when they replace a concrete pin. Track filtering preserves manifest-declared sources. Every start reapplies concrete manifest values before source flags. Reasons are visible operational notes; keep credentials in values.

---

## 4. `profile`, `profile_overrides`

`bootstrapper/profiles.yml` ships two bundles: `default` (alias `dev`) and `prod`. Each names `sources`, `env` values and `host_bind_ip`. The manifest can name its default profile and override bundle fields. It cannot define new profile names.

```yaml
profile: dev                          # this project's default environment
profile_overrides:
  dev:
    sources: { comfyui: auto }        # delegate to the auto resolver
    env: { WEAVIATE_MEMORY_LIMIT: 4g }
  prod:
    sources: { comfyui: container-gpu }
```

- With no `--profile` flag, `./start.sh` uses the manifest's `profile:`. `--profile prod` turns on Prometheus and Grafana and sets log rotation.
- A CLI flag in this run beats a profile source. So does a non-empty `*_SOURCE` in the manifest's `env`, `.env.user` or `ATLAS_ENV_USER_FILE`.
- A profile's `env` cannot set a `*_SOURCE` key; use `sources`.
- `doctor`'s `profile` check shows the active bundle and where each value comes from.

Field rules and switch behaviour: [SOURCE Configuration Guide §9](../operations/source-configuration.md).

---

## 5. `compose_overlays`

A list of external Compose files. Atlas validates the paths before Compose runs and appends the files to the Compose command, with no symlinks into the submodule. Pass the same manifest to `./stop.sh`; otherwise `--cold` does not remove volumes declared only in these overlays.

Compose resolves relative paths inside an overlay from the Atlas checkout, not from the overlay's directory. Use absolute paths or `${VAR}` references for bind mounts and build contexts. [§8](#8-backend_plugins-and-pluginyml) shows the `${BACKEND_PLUGINS_DIR}` form.

---

## 6. `model_sidecars`, `custom_nodes`

```yaml
model_sidecars:
  comfyui:
    - ./models/comfyui-custom-models.yaml
  ollama:
    - llama3.2:latest
custom_nodes:                         # extra ComfyUI workflow nodes; merged into COMFYUI_CUSTOM_NODES_FILE
  comfyui:
    - ./comfyui/comfyui-krea2edit.yaml
```

- `model_sidecars.comfyui` lists ComfyUI model-catalog files. `model_sidecars.ollama` lists Ollama model tags, each with an optional price ([§6.1](#61-prices-for-local-models)). Both feed derived keys ([§3.4](#34-manifest-values-and-derived-keys-in-env)).
- List-valued model declarations from several manifests merge by ordered union.
- Atlas parses each `custom_nodes.comfyui` file strictly at load. A malformed node entry, such as a bad SHA, a non-GitHub repo or an unsafe name, fails validation.

### 6.1. Prices for local models

LiteLLM reports no cost for a local model until you give it a price. An entry in `model_sidecars.ollama` can be a mapping with two prices:

```yaml
model_sidecars:
  ollama:
    - name: qwen3.8:latest
      input_cost_per_token: 1.0e-7    # 0.10 per million input tokens
      output_cost_per_token: 4.0e-7   # 0.40 per million output tokens
    - llama3.2:latest                 # a plain name has no price
```

| Field | Required | Notes |
|---|---|---|
| `name` | yes | One Ollama model tag. |
| `input_cost_per_token` | with the other price | A finite number, zero or more. The price of one token, not of a million. |
| `output_cost_per_token` | with the other price | Same rules. Use `0` for an embedding model. |

- **Set both prices or neither.** Atlas refuses one price alone. LiteLLM ignores an output price without an input price, and it treats a missing output price as free.
- **One model has one price.** If two entries price a model differently, Atlas stops and names both manifests. This also applies to two consumers. Equal prices merge, and a plain name accepts a price from another manifest. `qwen3.8` and `qwen3.8:latest` are the same model.
- **Both aliases report the cost.** Calls to `qwen3.8:latest` and `ollama/qwen3.8:latest` return it in the `x-litellm-response-cost` header.
- **Some calls have no header.** LiteLLM leaves it out when the cost is zero. It also leaves it out of a streamed answer, but it still counts that cost in its spend.

Atlas writes the prices to `OLLAMA_CUSTOM_MODEL_PRICES`. A price applies from the next `./start.sh`. A removed price is cleared at the next start with the manifest.

---

## 7. `storage`

Declare object stores in the manifest. Atlas provisions everything, with no Compose override and no URL rewriting:

```yaml
# atlas.consumer.yml
name: daydreams
storage:
  buckets:
    - name: artifacts              # store handle (unique per consumer)
      bucket: daydreams-artifacts  # optional; default "<consumer>-<name>"
```

| Field | Required | Notes |
|---|---|---|
| `name` | yes | Store handle, `[a-z0-9][a-z0-9-]*`, unique per consumer. |
| `bucket` | no | Defaults to `<consumer>-<name>`. |
| `extra_buckets` | no | More bucket names that share the store's credential. |

Bucket names must follow S3 rules: 3 to 63 characters, lowercase alphanumeric with hyphens or dots, no `..`, `.-` or `-.`, and not IP-formatted. They must not collide with built-in buckets or other consumers' buckets ([§1.1](#11-reserved-names)).

Atlas compiles each store to the `MINIO_EXTRA_CONSUMERS` grammar ([Reusing Atlas §6.1.2](../operations/reusing-atlas.md#612-adding-parent-owned-minio-buckets)). It generates a scoped service-account credential once and keeps it across restarts. It writes the `minio-init` overlay (gitignored `volumes/minio/consumer-storage.compose.yml`) and exports these fields per store:

```text
ATLAS_STORE_DAYDREAMS_ARTIFACTS_BUCKET=daydreams-artifacts
ATLAS_STORE_DAYDREAMS_ARTIFACTS_INTERNAL_ENDPOINT=http://minio:9000     # write path
ATLAS_STORE_DAYDREAMS_ARTIFACTS_PUBLIC_ENDPOINT=http://localhost:${MINIO_PORT}  # browser read base
ATLAS_STORE_DAYDREAMS_ARTIFACTS_REGION=us-east-1
ATLAS_STORE_DAYDREAMS_ARTIFACTS_ACCESS_KEY_VAR=MINIO_DAYDREAMS_ARTIFACTS_ACCESS_KEY  # reference, not a raw secret
ATLAS_STORE_DAYDREAMS_ARTIFACTS_SECRET_KEY_VAR=MINIO_DAYDREAMS_ARTIFACTS_SECRET_KEY
```

Sign presigned GET URLs against the public endpoint (`…_PUBLIC_ENDPOINT`). Never sign against `minio:9000` and then rewrite the host, because that breaks the signature. Use boto3 with `endpoint_url=<public>`, or the reference presigner `bootstrapper/utils/s3_presign.py::presign_get_url`. See [MinIO §6](../../services/minio/README.md#6-consumer-integration-recipe).

---

## 8. `backend_plugins` and `plugin.yml`

**Breaking change for plugin SQL (#1888).** The Backend role's search path is `pg_catalog, pg_temp`. Plugin SQL that names an unqualified `public` object must qualify it, for example `public.users`. Unqualified names fail with `does not exist` after init.

`backend_plugins` lists plugin roots. Atlas resolves each to an absolute host path and writes them to `.env` as `BACKEND_PLUGINS_DIR`. `doctor` and the Kong plugin-auth derivation read that value. Atlas does not mount the roots into the backend.

A `compose_overlays` file must bind each root into the `backend` service. With one root, mount it at the default container path, `/app/plugins`:

```yaml
# compose/myproject-overlay.yml — listed under compose_overlays
services:
  backend:
    volumes:
      - ${BACKEND_PLUGINS_DIR}:/app/plugins:ro
```

With several roots, the value joins the host paths with `os.pathsep`, so it cannot fill one volume entry. Give each root its own volume line, such as `/app/plugins-a` and `/app/plugins-b`. Then set the container's `BACKEND_PLUGINS_DIR` to those container paths, joined with `:`. Never pass the host-path value into the container environment.

Setup and an example plugin: [Reusing Atlas §6.3](../operations/reusing-atlas.md#63-adding-backend-api-routes-via-the-plugin-seam).

### 8.1. Loading rules

At startup the backend calls `load_plugins(app)`. It scans each root in `$BACKEND_PLUGINS_DIR` (default `/app/plugins`; several roots are separated by `os.pathsep`):

- It first installs an optional shared `requirements.txt` in the root. If that fails, Atlas skips every plugin in that root for this start.
- A plugin is each subdirectory that is an importable Python package with a module-level `router` (a FastAPI `APIRouter`). Atlas installs its optional `requirements.txt`, imports it and adds the router to the app.
- A package without a module-level `router` is imported but not mounted. The inventory reports it `skipped`.
- A plugin whose requirements fail is logged with the requirements path and pip output, then skipped. A plugin that fails to import is logged and skipped. One bad plugin never crashes the backend.
- Requirements install into a writable plugin site (`pip --target $BACKEND_PLUGINS_SITE_DIR`, default `/tmp/atlas-plugins-site`). The seam creates it and puts it first on `sys.path`. The image runs as `appuser` without `$HOME`, so you need no tmpfs or `PYTHONUSERBASE` workaround.
- The seam empties that site at each start, so a version change does not leave two `*.dist-info` copies. It empties a custom `BACKEND_PLUGINS_SITE_DIR` only when it holds the `.atlas-plugin-site` marker. The seam writes the marker into an empty directory; a custom site that already holds packages gets a warning instead.
- The seam does nothing when the directory does not exist, so base Atlas is unaffected.

**Package names.** Atlas imports the package directory name as a top-level module. It must be unique across all plugin roots and must not match a module the backend imports (for example `observability`, `rag_ingestion` or `redis`). A name that matches an already-imported module is skipped, with status `skipped` in the inventory. A name that matches a library the backend imports later shadows that library, so avoid those names too.

**Paths without `plugin.yml`.** Plugins mount before the built-in routes. So a plugin without `plugin.yml` is skipped when a route's first path segment is a reserved built-in name or a path parameter (for example `@router.get("/{slug}")`). Give its router a literal prefix.

### 8.2. `plugin.yml`

A plugin package may ship an optional `plugin.yml` next to its `__init__.py`. Without it, the plugin loads as in §8.1. With it, the plugin declares a versioned, typed contract. Operators can see what is mounted and which env it needs. A missing variable shows as a startup diagnostic instead of a runtime 500. Per-plugin Kong auth and upstream timeouts also live here.

```yaml
# my-plugins/tableau/plugin.yml
plugin_manifest_version: 1
name: tableau                       # unique, kebab-case
route_prefix: /tableau             # must not overlap another plugin or a built-in route; no `.`/`..` segments
health_path: /tableau/health
docs_url: https://example.com
auth: key-auth                     # inherit | open | key-auth
connect_timeout: 120000            # optional; milliseconds
write_timeout: 120000              # optional; milliseconds
read_timeout: 900000               # optional; milliseconds
request_buffering: false           # optional; stream uploads to the plugin
required: true                     # optional; a failed load stops Backend startup
depends_on: [litellm, weaviate]    # optional; dependency services
env:
  - name: TABLEAU_EXECUTION
    type: enum
    values: [fake, comfyui]
    default: comfyui
  - name: LITELLM_MASTER_KEY
    required: true                 # missing → startup + doctor warning
    secret: true                   # masked everywhere (inventory, doctor, logs)
```

- **Inventory.** `GET /plugins` lists each mounted plugin. It shows name, route prefix, health and docs paths, auth mode, timeouts, buffering flags (`kong_route`) and declared env. It also shows load status (`loaded` / `skipped` / `error`). Secret values show as `***`; variable names and flags are visible. `/plugins` needs a Backend service token (for example `BACKEND_INTERNAL_API_TOKEN`), whatever `BACKEND_KONG_AUTH` is.
- **Validation.** The seam validates declared env at boot, and `./start.sh doctor` checks it again before launch. Both report missing required variables and enum or type mismatches by plugin and variable name. Secret values are never printed.
- **Malformed manifest.** A malformed `plugin.yml` does not fall back to manifest-less loading. That plugin is not loaded (status `error`, with the validation message). The other plugins stay healthy.
- **Required plugin.** `required: true` makes Backend startup stop with `RequiredPluginError` when the plugin is not `loaded`. This holds in every mode. A malformed `plugin.yml` cannot declare it, and a plugin directory that is missing is not detected.
- **Conflicts.** Atlas rejects duplicate plugin names, overlapping prefixes, and prefixes that shadow a reserved built-in route name, before mounting. It skips a plugin whose router has a path outside its declared `route_prefix`. The schema lists the reserved names. A manifest-less plugin cannot mount a path under another plugin's prefix, and a manifest cannot declare a prefix over such a path. A path parameter such as `/up/{name}` counts from its literal start.
- **Route types.** Unless `auth` is `open`, a plugin router may hold only FastAPI routes (`@router.get`, `@router.websocket`, …). Atlas refuses a Starlette `router.add_route` or `add_websocket_route` handler, because the auth dependency cannot apply to it.
- **Auth.** `auth: key-auth` puts Kong key-auth on the plugin's `route_prefix`, and FastAPI checks the same `BACKEND_KONG_API_KEY`, so the direct port cannot bypass it. `auth: open` is an explicit public opt-out. `auth: inherit`, and plugins without a manifest, use the Backend identity boundary. Distinct per-prefix credentials are not supported yet.
- **Path safety.** Atlas rejects a `route_prefix` or `health_path` with a `.` or `..` segment or a trailing newline. Kong normalizes paths on load, so `/x/../api` would become an open `/api`.
- **Kong timeouts.** `connect_timeout`, `write_timeout` and `read_timeout` are optional integers in milliseconds, from `1` to `2147483646`. An omitted read or write timeout gets the backend's timeout, at least 3,630,000 ms. An omitted connect timeout keeps Kong's 60,000 ms. A plugin that sets a timeout gets its own Kong backend service; auth still applies per prefix.
- **Streaming.** `request_buffering: false` and `response_buffering: false` (Kong's default is `true`) make Kong stream bodies. The plugin can then refuse an oversized upload after the first bytes. A plugin that sets either flag also gets its own Kong service.
- **Body limit.** With `request_buffering: false`, the backend's 16 MiB body limit does not apply under the plugin's prefix. The plugin must enforce its own limit. The backend checks `inherit` or `key-auth` before it reads the body. Read `request.stream()` and count the bytes, because a `Body`, `Form` or `File` parameter reads the whole body first.

For `key-auth` HTTP requests, send the key in the `apikey` header. The header wins over a query parameter:

```bash
curl -H "apikey: ${BACKEND_KONG_API_KEY}" \
  http://api.localhost:${KONG_HTTP_PORT}/plugin-prefix/health   # default 63000
```

Browser WebSocket APIs cannot set headers, so those clients may send `apikey` as a query parameter in the handshake.

Generated Backend key-auth explicitly sets `key_names: [apikey]` and `key_in_query: true`, including plugin routes. URL-encode the value. Atlas redacts that value from Uvicorn HTTP and WebSocket logs, and Kong's access log omits query strings. Do not record full WebSocket URLs in your own client logs or telemetry.

`plugin_manifest_version` is a fixed contract version, currently `1`. A manifest with another version is not loaded (status `error`), not misread. The canonical schema is `bootstrapper/schemas/plugin.schema.json`.

### 8.3. Image mode: plugins built into the Backend image

By default (`BACKEND_CODE_MODE=bind`) the Backend runs the host source and installs plugin requirements at each start. For production, image mode builds the code, the plugins and their requirements into a local image. Startup then runs no `pip` and needs no package index.

```yaml
# atlas.consumer.yml
env:
  values:
    BACKEND_CODE_MODE: image
backend_plugins:
  - ./my-plugins
```

`./start.sh --consumer <manifest>` then adds the overlay `services/backend/compose.image.yml` and builds the image. No registry is involved.

- **One root.** Image mode supports one plugin root. No root, several roots or a missing directory stops the start with an error.
- **Requirements.** The build installs the root's `requirements.txt` and each `<directory>/requirements.txt` in one resolution. The Backend lock constrains it. A pin that conflicts with that lock or with another plugin fails the build, and the output names the packages. In `bind` mode the same pin can shadow the Backend's version instead.
- **Reproducible builds.** Pin every plugin requirement with `==`, including indirect ones. An open version range can resolve differently at a later build.
- **Lock.** The image lists every installed package in `/opt/atlas-plugins.lock`. `GET /version` returns the hash of that file as `plugin_lock_sha256`, and `code_mode: image`.
- **Changes.** A changed file in the plugin root, or a new Atlas commit, rebuilds the image at the next `./start.sh`. A container restart keeps the built code.
- **Plugin mounts.** Image mode loads plugins only from `/opt/atlas-plugins` in the image. An overlay that binds the root at `/app/plugins` or sets `BACKEND_PLUGINS_DIR` has no effect, so one overlay works in both modes. Other mounts in your overlays still apply.
- **Image contents.** The whole root is copied into the image. List secrets and other files to leave out in a `.dockerignore` in that root.
- **Celery worker.** The worker also runs the code in its image. It loads no plugins.
- **Compose version.** Image mode needs a Compose release that supports the `!override` tag. It was tested with 5.7.0.

A bare `docker compose` command leaves out the overlay, so the container falls back to the code bind. Always use `./start.sh`.

---

## 9. `litellm_models`

A plugin that serves an OpenAI-compatible route can appear as a LiteLLM model. Open WebUI, n8n, the backend and other LiteLLM clients then find it in `/v1/models`, with no registration script:

```yaml
# atlas.consumer.yml
name: rag-showcase
backend_plugins:
  - ./backend/plugins            # serves /graph-rag, /vanilla-rag, … (§8)
litellm_models:
  version: 1
  models:
    - name: graph-rag                                   # the LiteLLM alias / model_name
      api_base: "${ATLAS_BACKEND_INTERNAL}/graph-rag/v1"  # approved Atlas endpoint template
      api_key_var: RAG_SHOWCASE_API_KEY                 # a secret *reference* (env var NAME)
      description: Graph RAG over Neo4j
      tags: [rag, graph]
      model_info:
        mode: chat
    - name: vanilla-rag
      api_base: "${ATLAS_BACKEND_INTERNAL}/vanilla-rag/v1"
```

Atlas never calls the LiteLLM admin API. On `./start.sh`, the bootstrapper resolves each row and writes the gitignored `volumes/litellm/consumer-models.yaml`. `litellm-init` then appends those rows to `config.yaml`, after the stack-owned and catalog rows.

**No reload is needed.** Every `./start.sh` recreates the stack with `docker compose up --force-recreate`. LiteLLM waits for `litellm-init` (`service_completed_successfully`) before it boots. So on every start, cold or warm, your aliases appear in `/v1/models`. Do not `docker restart` LiteLLM or call its admin API from your launcher.

- **Ownership.** Rows are stamped `model_info.atlas_owner: <consumer>`. A removed manifest removes only that consumer's rows.
- **`api_base`** must resolve to a clean URL on an allowlist of in-network Atlas endpoints (only `${ATLAS_BACKEND_INTERNAL}`, that is `http://backend:8000`). An external host, userinfo credentials, a query string or a fragment is rejected at load.
- **Secrets.** Declare them by `api_key_var` (an env var name), never a literal `api_key`. The value never appears in a generated file, log or doctor output. A row without `api_key_var` sends the dummy key `sk-noauth`, never the stack's `OPENAI_API_KEY`.
- `api_key_var` must not name a variable the LiteLLM container already sets (for example `DATABASE_URL` or `OPENAI_API_KEY`), because the overlay would replace it.
- **Aliases** must be globally unique and must not shadow a stack-owned or catalog model name ([§1.1](#11-reserved-names)).
- `./start.sh doctor` checks each model's route against the plugin's `plugin.yml` `route_prefix` ([§8.2](#82-pluginyml)).

A RAG-showcase-style consumer uses this block in place of a bespoke `register_models.py`.

### 9.1. `litellm_key` (stage 1)

```yaml
litellm_key:
  models: [qwen3-chat]   # optional; omitted or empty means all models
```

Atlas declares one key per consumer. The key id is the consumer name in upper snake case (`rag-showcase` becomes `RAG_SHOWCASE`). On start, Atlas:

- writes `LITELLM_<KEY>_API_KEY` into `.env` with a generated `sk-atlas-…` value, only when the value is blank, so a restart keeps the same key;
- exports `ATLAS_LITELLM_KEY_<KEY>_VAR`, which names that env var. The reference appears in every export;
- adds the value under `ATLAS_LITELLM_KEY_<KEY>` only with `endpoints export --with-secrets`.

Stage 1 does not register the key in LiteLLM. Until stage 2 (#2321) provisions it, LiteLLM rejects the key, so consumers keep using the operator's master key. Two consumers that map to one key id fail validation, and so does an unknown key inside the block.

---

## 10. `n8n_workflows`

Atlas can import, activate and readiness-check a consumer's n8n workflows, in place of a hand-written import, restart and poll script:

```yaml
# atlas.consumer.yml
name: rag-showcase
n8n_workflows:
  version: 1
  workflows:
    - id: adaptive-rag                        # stable, consumer-scoped idempotency key
      path: ./n8n/adaptive-rag.workflow.json  # resolved relative to the manifest
      active: "true"                          # fromJson | "true" | "false"
      checksum: "sha256:…"                    # optional integrity pin
      required_webhooks:
        - path: /webhook/adaptive-rag
          method: GET
          expect_status: 200
          probe: true                         # check this webhook at every start; default false
```

On `./start.sh`, the bootstrapper normalizes each workflow JSON. It sets the activation policy and strips the runtime-state fields `staticData` and `pinData`. It writes the gitignored `volumes/n8n/consumer-workflows/` and a `plan.json`, and adds an overlay that runs an Atlas-owned `n8n-seed` container. After n8n is healthy, the seed imports each workflow with `n8n import:workflow`.

- **Ids.** Each `id` (at most 21 characters, because n8n ids are limited to 36) imports as `atlas-consumer-<id>`. A new start updates the workflow in place. It never creates a duplicate and never overwrites a workflow built by hand in the UI.
- **Removal.** A removed manifest or workflow drops only its own generated JSON on the next start. With `N8N_API_KEY` set, the seed also deactivates and deletes an undeclared `atlas-consumer-*` workflow, so no live webhook is orphaned. After the last workflow is removed, every start runs the seed with an empty plan. This continues until you declare a workflow again or delete `volumes/n8n/consumer-workflows/`.
- **Credentials** may only be referenced by an `{id, name}` mapping. A raw secret or a credential payload with extra keys is rejected. Generated files contain normalized workflow JSON; seed logs omit workflow bodies.
- **Validation.** Malformed JSON, an invalid `active` or `version`, a checksum mismatch and duplicate webhook routes are rejected at load.
- **Probes.** After the import and the n8n restart, Atlas checks each webhook that sets `probe: true`. The declared workflow must own the route, and a call must return `expect_status` (default `200`). **A failed probe fails the start.** The containers keep running, and the error names the workflow, route and status. Atlas never calls a webhook without `probe: true`.
- **What fails a probe:**
  - Another workflow has a webhook node with the same path and method. An inactive or archived copy counts too.
  - The declared workflow is inactive, or its import or activation failed.
  - The answer takes longer than `N8N_SEED_HTTP_TIMEOUT_MS`, or is larger than `N8N_SEED_MAX_RESPONSE_BYTES`. Raise the limit for a slow workflow.
- **Probe side effects.** Set `probe: true` on a `POST` webhook only when a call is safe, because every start runs the workflow. Paths are compared as exact strings, so do not probe a route with a `:param` segment.
- **Renaming a probed workflow.** If you change the `id` and keep the path, the old workflow still has the route, so the next start fails. With `N8N_API_KEY` set, the start after that removes the old workflow and passes. Without a key, delete the old workflow in n8n.
- **API key warning.** `./start.sh doctor` warns when an active workflow declares webhooks and `N8N_API_KEY` is not set.
- **Disabled n8n.** With `N8N_SOURCE=disabled`, the start skips the seed with a warning, and `./start.sh doctor` warns too. A pending empty-plan reconcile resumes once n8n is enabled.
- **Seed bounds.** Each seed HTTP request times out after `N8N_SEED_HTTP_TIMEOUT_MS` (default `10000`). Each n8n CLI command times out after `N8N_SEED_COMMAND_TIMEOUT_MS` (default `120000`). The seed drops an HTTP response larger than `N8N_SEED_MAX_RESPONSE_BYTES` (default `1048576`).
- **No API key.** n8n Community Edition cannot activate a workflow over its API without a key. Atlas then restarts the n8n container once after seeding, to register the webhook. A failed import is logged with the workflow file and n8n's error. The seed container always exits 0, so only a failed probe stops the start.

---

## 11. `rag_ingestion_profiles`

A consumer with a RAG corpus can declare ingestion profiles. Atlas then owns the ingestion lifecycle: discover → parse → chunk → embed → vector-store write → LightRAG upload → drain → finalize.

```yaml
# atlas.consumer.yml
name: rag-showcase
rag_ingestion_profiles:
  version: 1
  profiles:
    - name: showcase-default                 # stable, globally-unique profile id
      corpus:
        source: mount                         # mount | minio — NEVER an arbitrary host path
        path: corpus/raw                       # mount: relative, under the backend corpus root
        # bucket / prefix                      # minio: the object prefix to ingest
      parser_order: [docling, tika, plain_text]  # first parser that succeeds wins; plain_text (appended last) decodes text files only
      chunker: { strategy: recursive, chunk_size: 700, overlap: 120 }  # Chonkie strategy
      vector_targets:
        - { backend: weaviate, collection_prefix: RagShowcase, on_unavailable: fail }
      graph_targets:
        - { backend: lightrag, mode: upload_documents, wait_for_extraction: true, timeout_seconds: 3600, on_unavailable: skip }
```

Accepted values: `parser_order` entries `docling`, `tika`, `plain_text`; `chunker.strategy` `token`, `recursive`, `semantic`; vector backend `weaviate`; graph backend `lightrag` with mode `upload_documents`.

On `./start.sh`, the bootstrapper validates and normalizes each profile and hashes it into a stable `revision`. It writes the gitignored `volumes/backend/rag-ingestion-profiles.json` and mounts it into Backend and Celery at a reserved internal path. Both services get the same `RAG_INGESTION_PROFILES_FILE`, Redis state URL, upstream endpoints and resource limits. A MinIO corpus bucket must also be in the same consumer's `storage.buckets`. Atlas then injects only that store's credential variable names into both services.

Use the direct Backend URL as `BACKEND_URL` and send `BACKEND_INTERNAL_API_TOKEN` as the bearer token. Follow the [Backend access policy](../../services/backend/README.md#2-access) for gateway authentication.

Submit and poll jobs through the backend API:

```bash
# Submit (async when the Celery tier is enabled, else runs in-request); returns an ingestion id.
curl -XPOST "$BACKEND_URL/api/rag/ingestions" \
     -H "Authorization: Bearer ${BACKEND_INTERNAL_API_TOKEN}" \
     -H 'content-type: application/json' \
     -d '{"profile":"showcase-default"}'
# Poll machine-readable status (phases, counts, timing, per-file errors).
curl "$BACKEND_URL/api/rag/ingestions/<ingestion_id>" \
     -H "Authorization: Bearer ${BACKEND_INTERNAL_API_TOKEN}"
```

You own mounted corpora. Mount the same read-only host directory at `RAG_INGESTION_CORPUS_ROOT` in both services, so the corpus does not change when Celery is on. Set `MYPROJECT_CORPUS_DIR` to the corpus's absolute host path in `env.values`, `env.file` or `.env.user` ([§5](#5-compose_overlays)):

```yaml
# compose/myproject-overlay.yml — listed under compose_overlays
services:
  backend:
    volumes:
      - ${MYPROJECT_CORPUS_DIR}:/app/corpus:ro
  celery-worker:
    volumes:
      - ${MYPROJECT_CORPUS_DIR}:/app/corpus:ro
```

- **Corpus paths.** A `mount` corpus must be a relative path under `RAG_INGESTION_CORPUS_ROOT` (default `/app/corpus`). An absolute path, `~` or a `..` segment is rejected. A MinIO corpus must name a store the same consumer declared. A missing path is never an empty corpus: submission returns HTTP 400, and a worker without the backend's mount fails the job.
- **Bounds.** Discovery stops at `RAG_INGESTION_MAX_FILE_BYTES` (default 100 MiB), `RAG_INGESTION_MAX_CORPUS_BYTES` (default 1 GiB) and `RAG_INGESTION_MAX_FILES` (default 10,000), before content is held in memory.
- **Chunk limit.** Chunking holds about 20–25 bytes of memory per character, so Atlas chunks a document only up to 20,000,000 characters. A longer document is a per-file chunk error and is excluded from stale-object deletion. Class replacement can still remove its earlier vectors.
- **Parsing.** Parsers run in `parser_order`. The `plain_text` entry that Atlas appends last accepts only text (UTF-8, Windows-1252, or BOM-marked UTF-16/32). A binary file that Docling and Tika failed on is a per-file error. It is never indexed as raw bytes. Cleanup excludes it, but class replacement can remove its earlier vectors.
- **Targets.** A profile may declare at most one `graph_target` (Atlas has one LightRAG endpoint). Each target declares `on_unavailable: fail | skip`, so a disabled backend fails or skips visibly. With `wait_for_extraction: true`, the job waits until LightRAG has finished each document of this job, then deletes outdated documents. `timeout_seconds` covers both steps.
- **Graph targets.** Atlas records which LightRAG documents each profile uploaded. After the upload it deletes the documents of removed files. It deletes the old version of a changed file only when LightRAG has processed the new version. The job counts them as `documents_deleted`.
- **Graph documents that stay.** A file that failed in the job keeps its documents. So does a document that another file or profile still needs, because LightRAG keeps one copy of identical text. Atlas never deletes a document that it did not upload. If you remove a profile from the manifest, its documents stay.
- **Graph deletes.** LightRAG deletes only while its whole pipeline is idle, so work for another profile delays the delete. If the delete does not finish within `timeout_seconds`, the job fails, and the next job tries again. LightRAG keeps the cached extraction results of a deleted document, because other documents can share them.
- **Graph caches after a delete.** LightRAG also caches answers. The same question with the same settings can return the answer from before the delete. `POST /documents/clear_cache` in LightRAG removes the cached answers and the extraction results together. After that, a later delete cannot rebuild an entity that a deleted and a remaining document share.
- **Graph extraction errors.** A document that LightRAG could not extract is a per-file error in the `drain` phase. Its older version stays. LightRAG tries the document again when it next processes documents. Until that succeeds, or you delete the failed record in LightRAG, the next job of the profile fails in `lightrag_upload`.
- **Graph targets without a wait.** With `wait_for_extraction: false`, a job cannot delete while its new documents are in progress. Its `drain` note then says that outdated documents remain. Submit the profile again later to delete them.
- **Graph documents from before this record existed.** The first ingestion after the upgrade runs even for an unchanged corpus. Atlas then finds the document of each unchanged file by its name in LightRAG. It cannot tell which document belonged to a file that you changed or removed before that ingestion. Those documents stay until you delete them through the LightRAG document API.
- **Shared files at the upgrade.** If two profiles contain the same file, ingest both once before you remove the file from one.
- **Phases.** Each job records its phases (`discover → parse → chunk → embed → vector_write → lightrag_upload → drain → finalize`). Errors are isolated per file, so one bad file does not fail the batch.
- **Idempotency.** The job key combines consumer, profile, revision, corpus fingerprint, embedding model and declared ingestion destinations. Mount and MinIO fingerprints hash bounded file bytes. Pending and running duplicates with the same key reuse the existing job. A completed job is reused only if no later job changed its Weaviate classes or LightRAG documents. Changed content or `LITELLM_EMBEDDING_MODEL` creates a new job.
- **Destination changes.** Changing a declared Weaviate or LightRAG endpoint, or enabling a skipped destination, creates a new job. URL credentials, query strings and fragments do not affect destination identity. Discovery clears dedup eligibility if content or destination settings changed after submission. Data loss behind an unchanged endpoint still requires recovery.
- **Restoration.** A later job can change an overlapping Weaviate class or the profile's LightRAG documents. Restoring earlier corpus bytes or an embedding model then starts a new job. Empty-corpus publications follow this rule. Retained completed records alone do not prove current vectors. Missing, expired or legacy publication evidence can cause a new ingestion.
- **Publication failures.** If a class replacement, write or cleanup may have changed vectors, historical success is no longer reused. Later phase failure or cancellation does not restore its eligibility. A run that discovers files but produces no chunks refuses destructive cleanup and leaves the previous publication unchanged.
- **Leases.** Each execution holds an owner-fenced Redis lease (`RAG_INGESTION_EXECUTION_LEASE_SECONDS`, default 30) for state writes. Execution leases protect ingestion records; they do not make external writes exactly-once. The lease is per ingestion, not per profile. The guards below serialize the writes of two jobs of one profile.
- **Collection writers.** Separate guards serialize mutations of overlapping Weaviate classes, including aliases. A guard lasts only for the vector-store write phase. Uncertain interrupted writes keep those classes blocked until [operator recovery](../../services/backend/README.md#rag-collection-recovery). Retries, cancellation, lease expiry and job retention do not release an uncertain guard. A 4xx rejection from Weaviate is not uncertain.
- **LightRAG guard.** One job of a profile at a time works in LightRAG, from its vector-store write to the end of its drain. A second job waits as `pending`, and its `lightrag_upload` note names the reason. Celery retries it. Without Celery, submit the profile again. The guard ends with the execution lease of its holder, so a crash needs no operator recovery. Different profiles can use LightRAG at the same time.
- **Collection waits.** A job whose classes are already held waits as `pending` before parsing or embedding. If another job takes them while it runs, `vector_write` turns it away, and its retry repeats parsing and embedding.
- **Embedding identity.** Each Weaviate class records its embedding model and vector dimension. A class without that record is adopted when its vectors have the current size. Otherwise, the first ingestion after a model or size change drops the class and writes the whole corpus again, so two models never mix.
- **Rebuild window.** During a rebuild, queries see only the objects written so far. Failed sources are excluded from stale-object deletion, but class replacement can remove earlier vectors. Writes from a previous attempt can survive.
- **Rebuild reporting.** Saved rebuild history survives a retry after a successful class check and later write failure. Creation acknowledgement failure or lease loss before the checkpoint can leave vector availability unverified. A failed-source exclusion does not prove that vectors exist.
- **Recovery.** Correct the failed input or upstream. A completed job with file errors can still deduplicate unchanged input while its target publications remain current. If that result is still current, change the corpus or profile definition to create a new job. Run `./start.sh --consumer <manifest>` to regenerate an edited profile's revision. Each affected file must parse, chunk, embed and write successfully.
- **Class names.** Profile names that map to one class (`a-b` and `a.b` both become `{prefix}_a_b`) are rejected at load. Object ids include the profile name.

MinIO fingerprints hash bytes instead of object metadata; all fingerprints use consistent filename ordering. Upgrading fingerprint or job-key formats may cause one new ingestion for unchanged content.

**Time limits.** With the Celery tier on, one task runs the whole job, with its own soft and hard limits. When the soft limit expires, the job is recorded `failed`, so a resubmit creates a new job. Collection guards can still block its writes until operator recovery.

Atlas refuses a submission (HTTP 400, naming both values) when the graph targets' `timeout_seconds` add up to the soft limit or more. Parsing, embedding and writing use the same time, so raise both limits for large corpora. Defaults and rules: [Celery §3](../../services/celery/README.md#3-configuration).

Job listing (paged by `X-Atlas-Next-Cursor`), the shared Redis state store and the non-durable `BACKEND_STATE_STORE_MODE=memory` mode are described in [Backend API §4](../../services/backend/README.md).

The unit suite checks the contract, phases, idempotency and path safety with fake upstreams. Live ingestion against Docling, Tika, Weaviate and LightRAG is an optional live test. The field-level contract is in the backend's ingestion module and `app/app/tests/test_rag_ingestion.py`.

---

## 12. `lightrag_query_profiles`

Each profile is a named bundle of LightRAG per-query settings, such as "graph-rag local k=30". Atlas validates, compiles and mounts the profiles. A consumer plugin or integration selects one by name; Atlas does not apply profiles to queries itself.

```yaml
# atlas.consumer.yml
name: rag-showcase
lightrag_query_profiles:
  version: 1
  profiles:
    - name: graph-hybrid-default              # stable, globally-unique profile id
      mode: hybrid                             # local | global | hybrid | mix | naive
      top_k: 10                                # bounded positive ints; omit → inherit env default
      chunk_top_k: 5
      max_total_tokens: 12000
      enable_rerank: false                     # true requires LIGHTRAG_RERANK_ADAPTER_ENABLED=true
    - name: graph-local-wide
      mode: local
      top_k: 30                                # chunk_top_k / max_total_tokens omitted → env default
      query_llm_model: gpt-4o                  # optional model references (a LiteLLM alias / handle)
      litellm_alias: graph-rag-local-wide      # optional: surface this flavor as a LiteLLM model
```

On `./start.sh`, the bootstrapper validates and normalizes each profile and hashes it into a stable `revision`. It writes the gitignored `volumes/backend/lightrag-query-profiles.json`. It mounts that file into the backend at `/atlas-consumer-config/lightrag-query-profiles.json` and sets `LIGHTRAG_QUERY_PROFILES_FILE` to it. A plugin reads the registry to resolve a flavor by name. `doctor` lists the profiles and warns when profiles exist but `LIGHTRAG_SOURCE` is disabled.

**Profiles and role settings.** The `LIGHTRAG_EXTRACT_*`, `LIGHTRAG_KEYWORD_*` and `LIGHTRAG_QUERY_*` env vars set the one deployment-wide default model for each LightRAG role. A query profile is a named flavor chosen per query, and many can exist. Profiles do not replace the env defaults; they add to them.

- **Mode and bounds.** `mode` is required (`local | global | hybrid | mix | naive`). `top_k` and `chunk_top_k` are optional positive integers up to 10,000; `max_total_tokens` goes up to 2,000,000. Precedence is request, then profile, then the `LIGHTRAG_QUERY_*` env default.
- **Model references.** `query_llm_model` and `embedding_model` are model handles (a LiteLLM alias or `provider/model`), never secrets.
- **Rerank.** `enable_rerank: true` is rejected at load unless `LIGHTRAG_RERANK_ADAPTER_ENABLED=true`, in `.env` or in a manifest's `env`. Reranking also needs `LIGHTRAG_SOURCE` and `TEI_RERANKER_SOURCE` enabled; `doctor`'s `lightrag-rerank-adapter` check warns when one is disabled. Why LightRAG needs the backend adapter: [Backend API §5.1](../../services/backend/README.md).
- **Ownership.** Profile names are globally unique, and a removed manifest drops only its own profiles. With no profiles, LightRAG keeps its single default. The registry holds only settings and model names, never credentials.
- **`litellm_alias`** emits a consumer-owned [`litellm_models`](#9-litellm_models) row. Atlas does not serve it. LiteLLM posts to `http://backend:8000/chat/completions` and sends the alias as `model`. A consumer plugin serves it as follows:
    1. Declare `route_prefix: /chat` in the plugin manifest and serve `POST /completions`. Only one plugin can own `/chat`.
    2. Set `auth: open` in `plugin.yml`. Generated rows send the dummy key `sk-noauth`, which `inherit` and `key-auth` reject.
    3. Read the registry file named by `LIGHTRAG_QUERY_PROFILES_FILE`. Select the profile whose `litellm_alias` equals `model`.
    4. Answer only for profiles whose `consumer` is yours. Return HTTP 404 with an OpenAI-style error body for an unknown or foreign alias.
    5. Call LightRAG `/query` with the profile's settings. Precedence is request, then profile, then the `LIGHTRAG_QUERY_*` default.
    6. Return an OpenAI chat-completion body. For `stream: true`, return server-sent events that end with `data: [DONE]`.

  `auth: open` leaves `/chat` without authentication, so keep `HOST_BIND_IP` at its loopback default. Doctor warns for each generated alias row, because its base has no route head. The alias stays unusable until a plugin serves it. To serve under your own prefix and key, declare a `litellm_models` row with `api_key_var` instead.

---

## 13. `managed_host_services`

A Metal or MLX service cannot get the GPU through a Linux container on macOS. That is why Atlas runs ComfyUI-MPS, vLLM-Metal and the Blender MCP bridge as host processes. Declare your own (for example an MLX segmentation service) here, and Atlas manages its lifecycle, with no fork and no hand-made pid files.

```yaml
# atlas.consumer.yml
managed_host_services:
  - name: sam3-segment            # [a-z0-9][a-z0-9-]* — owns ~/.atlas/<name>
    workdir: services/sam3        # must resolve INSIDE your consumer root
    command: python -m sam3_service   # argv; never run through a shell
    port: 8799
    venv:
      python: "3.13"              # bare version → the `python3.13` binary
      metal: true                 # preflight refuses off macOS
      requirements: services/sam3/requirements.txt
    health:
      path: /health               # a declared path implies an HTTP probe; must start with /
      expect_json: { status: ok }
```

| Field | Required | Notes |
|-------|----------|-------|
| `name` | yes | `[a-z0-9][a-z0-9-]*`. Becomes `~/.atlas/<name>` and `ATLAS_<NAME>_HOST_ENDPOINT`, so two loaded consumers cannot share one. Reserved: `comfyui-mps`, `vllm-metal`, `blender-mcp`, and the export's service names (`backend`, `litellm`, `comfyui`, `asset-worker`, `ollama`, `minio`, `weaviate`, `neo4j`, `n8n`, `redis`, `supabase`). The state directory is per user, so separate consumer repos on one machine also need distinct names. |
| `command` | yes | String (POSIX-split) or list. Argv, **not** a shell line. |
| `port` | yes | Integer or integer string from 1–65535. Booleans and fractional values are rejected. |
| `workdir` | no | Defaults to the manifest's directory. Must resolve inside the consumer root. |
| `bind` | no | Defaults to `127.0.0.1`. |
| `env` | no | Extra environment for the process. A boolean is written as `true` or `false`; `null` is rejected. |
| `venv` | no | `python`, `metal`, `requirements`, `packages`. A leading `python`/`python3` in `command` is rewritten to the venv interpreter. |
| `install` | no | Extra argv steps run after dependency install. |
| `health` | no | `kind` (`tcp`/`http`), `path`, `expect_json`, `timeout`. Defaults to a TCP port knock. `timeout` must be finite and positive; booleans are rejected. Its default is 5s. During `start`, each probe uses the smaller of this timeout and the remaining wait, with a 50ms minimum. An HTTP probe connects directly and ignores `HTTP_PROXY`. |
| `allow_remote` | no | Required to bind anything other than loopback. |

> **Three deliberate constraints.** (1) A declared command is argv passed straight to `subprocess`, never a shell. A semicolon in a value is text, not a second command. (2) A non-loopback `bind` is refused without `allow_remote: true`, because these processes have no authentication. (3) `workdir` and `venv.requirements` must resolve inside your consumer root, because Atlas executes what this block declares.

> **`metal: true` does not install a Metal wheel.** It is a preflight guard that fails off macOS. Put the torch or MLX pin in your own `requirements` file, where it is visible and reviewable.

`./start.sh` and `./stop.sh` do not start or stop a declared service, and neither does `--stop-managed-hosts`. Use the `managed-host` commands:

```bash
./start.sh managed-host list                    # what is declared, and its endpoint var
./start.sh managed-host preflight sam3-segment  # read-only: bind, venv, command, port
./start.sh managed-host install   sam3-segment  # create the venv, install deps
./start.sh managed-host start     sam3-segment  # spawn, wait for the port to open; restarts a process launched on another port or bind
./start.sh managed-host status    sam3-segment  # pid / running / port-open
./start.sh managed-host health    sam3-segment  # run the declared probe
./start.sh managed-host stop      sam3-segment  # SIGTERM, then SIGKILL after a grace window
./start.sh managed-host remove    sam3-segment  # stop + delete ~/.atlas/sam3-segment
```

`./start.sh doctor` has a `managed-host-services` row that preflights each declared service. A pid file whose pid now belongs to a younger process shows as a `pid-file` warning. `start` replaces that record without signalling the process. The endpoint contract gains `ATLAS_SAM3_SEGMENT_HOST_ENDPOINT` ([Reusing Atlas §6.5](../operations/reusing-atlas.md#65-exporting-the-endpoint-contract-endpoints-export)). Its scheme follows the probe: an `http` probe exports `http://`, a `tcp` probe exports `tcp://`.

---

## 14. `blender_mcp`

`blender_mcp: {instances: N}` (1 to 16) sizes the Atlas-managed headless Blender pool under `BLENDER_MCP_SOURCE=managed-localhost` or `managed-localhost-official`. It sets `BLENDER_MCP_INSTANCES`. Instance `i` listens on `BLENDER_MCP_LOCALHOST_PORT + i`. Atlas starts and health-checks every instance, and at the next start stops instances above a smaller N.

`./stop.sh --stop-managed-hosts` stops them all. A consumer reads the instances from `ATLAS_BLENDER_MCP_HOST_ENDPOINTS` ([Reusing Atlas §6.5](../operations/reusing-atlas.md#65-exporting-the-endpoint-contract-endpoints-export)). Omitting the block, or `instances: 1`, keeps the single bridge.

---

## 15. `gateway_routes`

Kong serves `http://<name>.localhost:${KONG_HTTP_PORT}` from a web service that your Compose overlay runs. Every route requires the dashboard login (`DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`). The manifest cannot turn that off.

```yaml
gateway_routes:
  - name: shell
    upstream_host: shell-web     # the service's name on backend-network
    upstream_port: 8090          # its in-container port
```

| Field | Rule |
|---|---|
| `name` | 1 to 41 lowercase letters, digits or hyphens; starts with a letter or digit. An Atlas alias such as `mlflow` is refused, and so is a name that two manifests declare. |
| `upstream_host` | A lowercase host name. No scheme, port or path. |
| `upstream_port` | An integer from 1 to 65535. |

- Your service must join `backend-network`. Publish no host port for it: a direct port bypasses the login.
- Kong keeps the browser's `Host` and removes the dashboard credential before it forwards a request.
- Atlas reads the routes at every start. Edit the manifest and run `./start.sh` to change one.
- `--setup-hosts` does not add these names to `/etc/hosts`. Browsers resolve `*.localhost` on their own. For other clients, use for example `curl --resolve shell.localhost:63000:127.0.0.1`.
