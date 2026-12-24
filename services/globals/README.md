# 5.2.17. Globals (project + branding)

## 1. Overview

`globals` is a virtual manifest in the `infra` category. It owns stack-wide settings and runs no container. Its variables appear at the top of the generated `.env.example`.

## 2. Role In Atlas

`./start.sh` and `./stop.sh` read these values from `.env`. The compose fragments use them for the project namespace, port binds, host-gateway mapping, GPU visibility and log rotation.

## 3. Tracks And Category

- Category: `infra`
- Kind: `virtual`
- Tracks: `all, data-eng, gen-ai-creative, gen-ai-eng, gen-ai-rag, ml-eng, trading`

## 4. Access

`globals` has no Kong alias and no port of its own. Allocated service ports are `BASE_PORT` plus a fixed offset. Host-service port settings with `_LOCALHOST_` in their names (for example `OLLAMA_LOCALHOST_PORT`) keep their own values.

## 5. Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `PROJECT_NAME` | `atlas` | Compose project name and the prefix for containers, volumes and networks. `./stop.sh` uses it to stop what `./start.sh` started. Set a unique name when Atlas runs as a submodule. |
| `BASE_PORT` | `63000` | Base port. Allocated service ports are this value plus a fixed offset. `_LOCALHOST_` host-service ports keep their own values. |
| `HOST_BIND_IP` | `127.0.0.1:` | Interface prefix for the administrative ports: every published port except Kong and Open WebUI. Keep the trailing colon. A non-loopback value stops `./start.sh` until you set `ADMIN_BIND_ACK`. |
| `INGRESS_BIND_IP` | empty | Interface prefix for Kong HTTP, Kong HTTPS and Open WebUI. Empty uses `HOST_BIND_IP`. Set `0.0.0.0:` to share only these ports (§8.1). |
| `ADMIN_BIND_ACK` | empty | Set it to `admin-ports-exposed` to accept a non-loopback `HOST_BIND_IP`. No other value counts. |
| `HOST_GATEWAY_IP` | `host-gateway` | Target of `host.docker.internal`. `./start.sh` computes it: `host-gateway` on Docker, the gateway IP on Podman. |
| `BRAND_NAME`, `BRAND_TAGLINE`, `BRAND_VERSION`, `BRAND_AUTHOR`, `BRAND_AUTHOR_EMAIL`, `BRAND_LICENSE`, `BRAND_REPO_URL` | Atlas values | Brand metadata in the wizard. The `--no-tui` banner shows the tagline, author, repository URL and license. Only its compact form for narrow terminals shows the name; the full form shows the logo. |
| `BRAND_LOGO_FILE` | empty | Path to a custom block-art logo. Empty uses the built-in ATLAS lockup. |
| `COMPOSE_PROFILES` | empty | Compose profile list. `./start.sh` rebuilds it on every run from the STT, TTS and doc-processor sources. Do not edit it. |
| `NVIDIA_VISIBLE_DEVICES` | `all` | Host GPU visibility for NVIDIA-runtime containers. |
| `PROD_ENV_CPUS`, `PROD_ENV_MEM_LIMIT`, `PROD_ENV_BACKEND_*`, `PROD_ENV_N8N_*`, `PROD_ENV_COMFYUI_*` | `2`, `8g`, `1`/`2g`, `1`/`2g`, `2`/`4g` | Reserved resource caps. No compose fragment reads them yet. Every ComfyUI container source, including `container-gpu`, uses `COMFYUI_CPU_LIMIT` and `COMFYUI_MEMORY_LIMIT`. |
| `LOG_MAX_SIZE`, `LOG_MAX_FILE` | `10m`, `3` | Docker `json-file` log size and file count per container. |
| `BOOTSTRAPPER_PORT_LAYOUT_VERSION` | `5` | Migration sentinel. A missing or lower value runs the chained `.env` migrations. |

The [environment variable reference](../../docs/reference/env-vars.md) has the full descriptions.

## 6. Dependencies And Topology

`globals` has no dependencies and no runtime calls.

## 7. Source Values

`globals` has no SOURCE variable. It is always active.

## 8. Runtime Integration

Compose fragments bind published ports as `${HOST_BIND_IP-127.0.0.1:}`. An unset variable binds loopback; an explicitly empty value binds all interfaces. Exceptions:

- Kong and Open WebUI use `${INGRESS_BIND_IP:-${HOST_BIND_IP-127.0.0.1:}}`.
- Ray, Zeppelin and mcp-servers always bind `127.0.0.1`.
- Supabase DB, Docling and Parakeet use `${HOST_BIND_IP:-127.0.0.1:}`, so an empty value also binds loopback there.

### 8.1. Share Atlas on your network

Keep `HOST_BIND_IP=127.0.0.1:` and set `INGRESS_BIND_IP`:

```bash
INGRESS_BIND_IP=0.0.0.0:        # or one interface, for example 192.168.1.5:
```

Kong and Open WebUI then answer on the network, and every other port stays on this machine. Two limits apply:

- **Kong serves routes that have no login**, for example `prometheus.localhost`, `comfyui.localhost` and `ollama.localhost`. Anyone who reaches the Kong port can send that Host header. The [access table](../../docs/operations/access-and-credentials.md#2-access-table) marks these routes "No login". Disable the services you do not want to share.
- The port check before a start reads `HOST_BIND_IP` only. If another program holds an ingress port on the network address alone, Docker reports the conflict and not Atlas.

To publish the administrative ports too, set `HOST_BIND_IP` and `ADMIN_BIND_ACK=admin-ports-exposed`. Some of them, for example TrueForge, have no login. `./start.sh doctor` shows the result in its `bind-exposure` row.

## 9. Operations

- Change the project name: `./start.sh --project <name>` (or `-p`). The value is written back to `.env`.
- Change the base port: `./start.sh --base-port <port>` or `--base-port auto`.
- Stop the project: `./stop.sh`.

## 10. Related Configuration

- Service manifest: `services/globals/service.yml`
- Generated environment template: `.env.example`

## 11. Capabilities & limitations

<a id="12-capabilities-limitations"></a>
<a id="12-capabilities--limitations"></a>

Support tier: **experimental** — Capability contract declared; no cited cold-start, workflow, or upgrade qualification run yet (evidence at `v0.1.0`).

| Capability | Status | Verification | Notes |
|---|---|---|---|
| Project namespace and base-port ownership | supported | tested | This virtual manifest owns the Compose project namespace, the bind and gateway settings, and the base port from which service ports derive. It launches no container of its own. |
| Branding and launch defaults | supported | tested | Atlas assembles the brand metadata, Compose profiles, GPU reservation flags, and shared logging defaults declared here into the generated environment. |
| Generic production resource limits | partial | documented | The PROD_ENV limit variables are reserved shared configuration, but most service compose fragments do not yet consume them as generic runtime caps. |

## 12. Dependencies & Integrations

<a id="11-dependencies-integrations"></a>
<a id="11-dependencies--integrations"></a>

### 12.1. Current — Upstream (this service calls)

<a id="111-current-upstream-this-service-calls"></a>
<a id="111-current--upstream-this-service-calls"></a>

_No upstream calls._

### 12.2. Current — Downstream (services that call this)

<a id="112-current-downstream-services-that-call-this"></a>
<a id="112-current--downstream-services-that-call-this"></a>

_No downstream consumers._

### 12.3. Architecture diagram

<a id="113-architecture-diagram"></a>

![globals architecture](./architecture.svg)

[Open the full-size diagram](./architecture.html) for a full-screen view.

### 12.4. Future — Missing pair integrations

<a id="114-future-missing-pair-integrations"></a>
<a id="114-future--missing-pair-integrations"></a>

_No high-confidence opportunities identified._

### 12.5. Future — Candidate new services

<a id="115-future-candidate-new-services"></a>
<a id="115-future--candidate-new-services"></a>

_No high-confidence opportunities identified._

### 12.6. Future — Unused features in this service

<a id="116-future-unused-features-in-this-service"></a>
<a id="116-future--unused-features-in-this-service"></a>

_No high-confidence opportunities identified._
