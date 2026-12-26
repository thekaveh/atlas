# 5.2.6. Blender MCP

## 1. Overview

Blender MCP is a disabled-by-default host integration for MCP-assisted 3D scene work. It never runs as a container. There are three host sources:

- `localhost`: you run the Blender GUI, install the add-on and click Connect. Atlas only records the endpoint.
- **`managed-localhost`**: Atlas installs the pinned add-on and runs **headless** `blender --background` as a managed host process. Its lifecycle commands follow the same pattern as ComfyUI MPS.
- **`managed-localhost-official`**: the same managed lifecycle with the official Blender Foundation add-on. It needs Blender 5.1 or newer.

`managed-localhost` uses the community add-on `ahujasid/blender-mcp`. Section 4.1 compares the two add-ons.

This integration is intentionally conservative. Current Blender MCP workflows depend on a local Blender add-on, an MCP client/server process, and a socket opened by Blender. They can execute generated Python code inside Blender, so Atlas keeps the bridge disabled by default and does not publish it through Kong.

## 2. Access

| Surface | URL or command | Notes |
|---|---|---|
| Atlas SOURCE | `BLENDER_MCP_SOURCE=disabled` | Default. No Blender MCP bridge is active. |
| Host Blender MCP | `BLENDER_MCP_SOURCE=localhost` | Development-only source. Requires host-installed Blender, Blender MCP add-on, and MCP server/client configuration — all user-run (GUI + Connect click). |
| Managed headless | `BLENDER_MCP_SOURCE=managed-localhost` | Atlas installs the pinned add-on (sha256-verified), then starts and health-checks headless `blender --background`. A warm start runs a read-only check first: if the bridge would not start, the running containers stay up. A change to `BLENDER_MCP_LOCALHOST_PORT` or `BLENDER_MCP_BIND` restarts an Atlas-owned bridge at the next start. Requires a host Blender install (`BLENDER_MCP_BLENDER_PATH` overrides detection). Lifecycle: `./start.sh blender-mcp preflight\|install\|start\|stop\|status\|health\|remove`. |
| Managed headless, official add-on | `BLENDER_MCP_SOURCE=managed-localhost-official` | Atlas downloads the pinned `mcp-1.0.3.zip` (sha256-verified). Blender installs it into a profile inside the state directory, not into your own Blender profile. Requires a host Blender 5.1 or newer. Same lifecycle commands, warm-start check and restart rules as `managed-localhost`. |
| Blender socket | `${BLENDER_MCP_HOST}:${BLENDER_MCP_LOCALHOST_PORT}` | Defaults to `localhost:9876`, matching common Blender MCP socket defaults. |
| Kong | No Kong route | There is no `blender-mcp.localhost` route and no `blender.localhost` route by design. |

Select a Blender MCP host source with:

```bash
./start.sh --blender-mcp-source localhost           # user-run GUI add-on
./start.sh --blender-mcp-source managed-localhost   # Atlas-managed headless
./start.sh --blender-mcp-source managed-localhost-official   # the same with the official add-on, Blender 5.1+
```

All host sources are development-only: `--profile prod` hides and rejects them.

The `./start.sh blender-mcp` commands act on the managed source that `BLENDER_MCP_SOURCE` names in `.env`. The two managed sources share the port and the state directory. When you switch between them, the next start stops the running bridge and starts the other one.

## 3. Configuration

| Variable | Default | Purpose |
|---|---:|---|
| `BLENDER_MCP_SOURCE` | `disabled` | Enables the host-only Blender MCP profile when set to `localhost` (user-run GUI), `managed-localhost` (Atlas-managed headless) or `managed-localhost-official` (the same with the official add-on). |
| `BLENDER_MCP_HOST` | `localhost` | Hostname written into the `BLENDER_MCP_ENDPOINT` hint for MCP clients. It does not change where the socket binds. |
| `BLENDER_MCP_LOCALHOST_PORT` | `9876` | Host-tool socket port. This is not allocated from Atlas topology because Atlas does not own the Blender process. |
| `BLENDER_MCP_ENDPOINT` | generated | Runtime endpoint hint for MCP-client integrations. For every host source, `./start.sh` resolves it to `tcp://<BLENDER_MCP_HOST>:<BLENDER_MCP_LOCALHOST_PORT>` in `.env`; it is empty when disabled. `./start.sh endpoints export` also emits `ATLAS_BLENDER_MCP_HOST_ENDPOINT=tcp://localhost:<BLENDER_MCP_LOCALHOST_PORT>`; that value always uses `localhost`. |
| `BLENDER_MCP_STATE_DIR` | `~/.atlas/blender-mcp` | State of both managed sources: pinned add-on, pid/log, and the generated headless launcher or, for the official add-on, a Blender profile (`blender-user/`). `./start.sh blender-mcp remove` deletes all of it. |
| `BLENDER_MCP_INSTANCES` | `1` | Managed pool size, 1 to 16 (consumer manifest `blender_mcp.instances`). See the pool note below this table. |
| `BLENDER_MCP_BIND` | `127.0.0.1` | Managed bridge bind. `execute_code` runs arbitrary Python and the bridge has no authentication, so non-loopback values are refused unless `BLENDER_MCP_ALLOW_REMOTE=true`. Loopback does not keep containers out. On Docker Desktop they reach it through `host.docker.internal`; Linux Docker Engine maps that name to the bridge gateway (untested by Atlas). Atlas refuses to start the managed bridge while JupyterHub or n8n is enabled, unless `BLENDER_MCP_ALLOW_CONTAINER_REACH=true`. The default `all` track enables both, so its managed start refuses. |
| `BLENDER_MCP_ALLOW_REMOTE` | `false` | Second opt-in required before `BLENDER_MCP_BIND` can be non-loopback. Leave `false` unless you own the network boundary. |
| `BLENDER_MCP_ALLOW_CONTAINER_REACH` | `false` | Lets the managed bridge start (preflight warns instead of failing) while `JUPYTERHUB_SOURCE` or `N8N_SOURCE` is not `disabled`. Their containers can then run arbitrary Python on the host through the bridge. Leave `false` unless you accept that. |
| `BLENDER_MCP_BLENDER_PATH` | auto-detect | Explicit Blender binary. Atlas manages the MCP **bridge**, not the Blender application — install Blender yourself (preflight fails with guidance otherwise). Preflight reports the version. Below 5.1 it fails for `managed-localhost-official`. `managed-localhost` has no minimum; an unreadable version only warns. |
| `BLENDER_MCP_ADDON_REF` / `_SHA256` | pinned | The exact upstream `ahujasid/blender-mcp` `addon.py` the managed source provisions; a sha mismatch refuses installation. Move both together. |
| `BLENDER_MCP_ADDON_FILE` | empty | Escape hatch for `managed-localhost`: a local add-on file instead of the pinned download (no sha verification; preflight warns). `managed-localhost-official` ignores it. |
| `BLENDER_MCP_OFFICIAL_ADDON_URL` / `_SHA256` | pinned | The exact release zip of the official add-on that `managed-localhost-official` installs; a sha mismatch refuses installation. Move both together. |

**Managed pool (`BLENDER_MCP_INSTANCES`).** Instance `i` uses port `BLENDER_MCP_LOCALHOST_PORT + i` and directory `<state dir>/instances/i`; instance 0 uses the state dir itself. All instances reuse instance 0's sha-verified add-on and share one launch lock. With the official add-on, each instance also has its own Blender profile. A warm start preflights every instance; a busy port or a port above 65535 stops the launch.

`status`/`health` report each instance; `stop`/`remove` act on all. With more than one instance, `./start.sh endpoints export` adds `ATLAS_BLENDER_MCP_HOST_ENDPOINTS`. A port or bind change restarts the whole pool. Instances above the pool size stop at the next start. `./start.sh doctor` warns about an invalid `BLENDER_MCP_INSTANCES` and an instance running above the pool size. It also warns about a pool pid file whose process is gone or unverifiable.

## 4. Architecture & Wiring

Atlas models Blender MCP as a virtual media service:

- Track membership: `gen-ai-creative` and `all`.
- Service category: `media`.
- Source values: `disabled`, dev-only `localhost`, and Atlas-managed headless `managed-localhost` and `managed-localhost-official`.
- Wizard placement: the creative track prompt appears as “Blender MCP”.
- Port strategy: `BLENDER_MCP_LOCALHOST_PORT` is a host-tool override and does not consume an Atlas topology slot.
- Kong behavior: no alias, no route, no extra host entry, and no gateway proxy by default.
- Direct access: configure the host MCP client/server according to the Blender MCP implementation you choose, then point it at `${BLENDER_MCP_HOST}:${BLENDER_MCP_LOCALHOST_PORT}`.
- Downstream consumers: none. No Atlas service calls the bridge.
- Init companion: none for `localhost`. For `managed-localhost`, Atlas provisions the **add-on + launcher** (not Blender itself, not `uvx`, not client config) into `BLENDER_MCP_STATE_DIR`. For `managed-localhost-official` it provisions the add-on only.
- Headless mechanism (`managed-localhost`, verified live on Blender 5.2.6, 4.5.16 and 4.3.2): the stock add-on runs commands on Blender's main thread via `bpy.app.timers.register`. Those timers fire only when the GUI event loop pumps them, so upstream guards against `--background`. Atlas's generated launcher shims timer registration into a queue drained by its own main-thread loop: same main-thread execution contract, no GUI, no add-on patching. Caveat: `get_viewport_screenshot` has no viewport headless and will error; scene/object/code commands work fully.
- Headless mechanism (`managed-localhost-official`, verified live on Blender 5.2.6): the add-on has its own background server command, so Atlas generates no launcher. Atlas runs `blender --background --online-mode --command blender_mcp --host <bind> --port <port>`. Without `--online-mode` the add-on exits, because a new Blender profile starts offline.
- Blender profile (`managed-localhost-official`): Atlas sets `BLENDER_USER_RESOURCES` to `<state dir>/blender-user`. Your own Blender preferences, startup file and add-ons are not read or changed.
- Health check: a real scene query through the socket, for both managed sources. An open port alone is not enough, because it also accepts connections while Blender is busy.
- Volumes and secrets: none by default. Asset-provider credentials such as Sketchfab, Poly Haven, Hyper3D, or Hunyuan-style keys remain host-side user configuration until Atlas adopts a dedicated integration.

### 4.1. The two managed add-ons

| | `managed-localhost` | `managed-localhost-official` |
|---|---|---|
| Add-on | Community [`ahujasid/blender-mcp`](https://github.com/ahujasid/blender-mcp), pinned by commit | Blender Foundation [`lab/blender_mcp`](https://projects.blender.org/lab/blender_mcp), release `v1.0.3` |
| Blender version | No minimum checked | 5.1 or newer |
| MCP server to install on the client side | `uvx --with "mcp<2" blender-mcp@1.6.0` (PyPI), the version at the pinned commit. Set `BLENDER_HOST` and `BLENDER_PORT`. | `uvx --from "git+https://projects.blender.org/lab/blender_mcp.git@v1.0.3#subdirectory=mcp" blender-mcp`. Set `BLENDER_MCP_HOST` and `BLENDER_MCP_PORT`. |
| Socket protocol | JSON commands such as `get_scene_info`, with no delimiter | JSON `execute` requests that carry Python code; a NUL byte ends each message |
| Asset tools | Polyhaven, Sketchfab, Hyper3D-Rodin and Hunyuan (each needs its own setup) | None |
| Long-running jobs | A command blocks until it is done | Background mode rejects deferred responses, so each request must finish before it returns |
| License | MIT | GPL-3.0-or-later |

- Both MCP servers use the command name `blender-mcp`, but they are different programs. The socket protocols differ, so one add-on's server cannot talk to the other add-on. Install the server that matches the source.
- Community version 1.6.0 does not start with `mcp` 2.x, so its command pins `mcp<2`. Upstream has since renamed the package to `mcp-for-blender`; Atlas has not tested that version with the pinned add-on.
- Atlas does not install or configure the client side. A Claude Desktop bundle, `blender-1.0.3.mcpb`, is on the official [release page](https://projects.blender.org/lab/blender_mcp/releases/tag/v1.0.3).
- The official server's `*_for_cli` tools start a second Blender process. Set `BLENDER_PATH` in the client configuration to use them.
- The official add-on is GPL-3.0-or-later. Atlas only downloads and runs it, as a separate program. Never copy its code into Atlas's MIT-licensed components.
- The official add-on listens on IPv4 only, so its preflight refuses `BLENDER_MCP_BIND=::1`. It serves one client at a time. A client that connects and sends nothing holds the socket for up to 10 seconds.

## 5. Capabilities & limitations

<a id="9-capabilities-limitations"></a>
<a id="9-capabilities--limitations"></a>

Support tier: **experimental** — Capability contract declared; no cited cold-start, workflow, or upgrade qualification run yet (evidence at `v0.1.0`).

| Capability | Status | Verification | Notes |
|---|---|---|---|
| Host-only Blender MCP bridge | supported | documented | Atlas configures user-run GUI and managed headless host sources; it does not run Blender in a container. |
| Managed headless scene control | partial | tested | Scene inspection and generated-code commands work through the managed bridge, but GUI-dependent operations are unavailable. |
| Managed-bridge loopback guard for arbitrary Python execution | partial | tested | Atlas refuses non-loopback binds for both managed sources without an explicit override; the user-run localhost GUI source remains operator-controlled. Atlas refuses to start the managed bridge while JupyterHub or n8n is enabled, unless `BLENDER_MCP_ALLOW_CONTAINER_REACH=true`. |
| Viewport screenshots in managed headless mode | not-supported | documented | Headless Blender has no VIEW_3D context, so use the user-run GUI source when viewport screenshots are required. |
| Official Blender Foundation add-on in managed headless mode | partial | tested | Needs Blender 5.1 or newer. Background mode rejects deferred responses, and the add-on has no asset-library tools. |

## 6. Security & Guardrails

- Treat Blender MCP as a code-execution bridge. Current workflows can execute generated Python code inside Blender, which may read, modify, delete, or exfiltrate local data accessible to that Blender process.
- Use a separate OS account, VM, or machine without sensitive files for experiments.
- Keep `BLENDER_MCP_SOURCE=disabled` unless you are actively using a trusted local Blender session.
- Do not expose the Blender MCP socket on public interfaces. For both managed sources, keep `BLENDER_MCP_BIND=127.0.0.1` and `BLENDER_MCP_ALLOW_REMOTE=false`. For the user-run `localhost` source, the Blender add-on sets the bind; keep it on loopback. `BLENDER_MCP_HOST` sets only the endpoint hint, not the bind address.
- Loopback does not keep stack containers out: they reach the bridge through `host.docker.internal`. Preflight and start of both managed sources fail while `JUPYTERHUB_SOURCE` or `N8N_SOURCE` is not `disabled`. Disable both (the `gen-ai-creative` track does) rather than set `BLENDER_MCP_ALLOW_CONTAINER_REACH=true`. An enabled Open WebUI gets a `container-reach-warn` preflight warning, not a refusal; let only trusted admins add Open WebUI tools and functions.
- Do not add a Kong route without a separate design review covering auth, network reachability, tool approval, and prompt-injection behavior.
- Do not paste Atlas database, cloud-provider, Supabase, MinIO, or GitHub credentials into host MCP client configuration for this bridge.

## 7. glTF-Transform Asset Postprocess

Atlas includes a helper for inspecting and optimizing GLB assets without adding a long-running service:

```bash
scripts/gltf-transform-postprocess.sh input.glb output.glb
```

Run it from the repository root with paths relative to it; absolute paths are rejected. It requires Docker. The script runs `@gltf-transform/cli`, at the version locked in `services/asset-worker/app/package-lock.json`, in a temporary Node container. It performs:

- `gltf-transform inspect`
- `gltf-transform validate`
- `gltf-transform optimize --compress meshopt --texture-compress webp`

Use this as a postprocess step for exported Blender assets, ComfyUI-assisted 3D experiments, or future creative-3D pipelines. Inspect the output visually before treating it as production-ready; optimization can change geometry, textures, and extension usage.

## 8. Troubleshooting

- If the Blender MCP prompt is missing, confirm you selected the `gen-ai-creative` or `all` track, or pass `--blender-mcp-source localhost` explicitly.
- If `--profile prod` rejects the source, that is expected: every Blender MCP host source is development-only.
- If preflight says that Blender "is below 5.1", point `BLENDER_MCP_BLENDER_PATH` at a newer Blender, or use `managed-localhost`. On macOS, Atlas picks `/Applications/Blender.app` by default.
- If an MCP client connects but every tool call fails, its server belongs to the other add-on (section 4.1). The official add-on answers `Unknown request type` or, after 10 seconds, `Client timed out`.
- If a client cannot connect, confirm the Blender add-on is installed, enabled, and listening on `${BLENDER_MCP_HOST}:${BLENDER_MCP_LOCALHOST_PORT}`.
- If `uvx` is not found by a GUI MCP client, configure the absolute path to `uvx` or the installed Blender MCP command in that client.
- If `scripts/gltf-transform-postprocess.sh` fails before optimization, inspect the validation output first; invalid GLB input should be fixed at the source.
- If the managed source warns that its pid file "has no start_utc identity stamp", an older Atlas version wrote it. Atlas does not signal a process it cannot prove it launched. It leaves that Blender running and starts the rest of the stack. Confirm the pid is that Blender. Then run the `kill -TERM <pid>` and `rm -f <pid file>` commands from the warning, and re-run `./start.sh`.
- If `./start.sh doctor` warns that the pid file names a pid that "now belongs to a different, younger process", the OS recycled the pid. The record is stale; the next start replaces it and never signals that process.

## 9. Dependencies & Integrations

<a id="5-dependencies-integrations"></a>
<a id="5-dependencies--integrations"></a>

### 9.1. Current — Upstream (this service calls)

<a id="51-current-upstream-this-service-calls"></a>
<a id="51-current--upstream-this-service-calls"></a>

_No upstream calls._

### 9.2. Current — Downstream (services that call this)

<a id="52-current-downstream-services-that-call-this"></a>
<a id="52-current--downstream-services-that-call-this"></a>

_No downstream consumers._

### 9.3. Architecture diagram

<a id="53-architecture-diagram"></a>

![blender-mcp architecture](./architecture.svg)

[Open the full-size diagram](./architecture.html) for a full-screen view.

### 9.4. Future — Missing pair integrations

<a id="54-future-missing-pair-integrations"></a>
<a id="54-future--missing-pair-integrations"></a>

- Optional MCP-client registration for Open WebUI or Hermes once Atlas has a policy for host-side code-execution tools.
- Optional asset export path from ComfyUI-generated concepts to Blender scene construction, with explicit human approval before code execution.

### 9.5. Future — Candidate new services

<a id="55-future-candidate-new-services"></a>
<a id="55-future--candidate-new-services"></a>

- A drivable, in-network **`container` source** (headed-but-virtual Blender via Xvfb/EGL) for the agentic composition stage — under evaluation, gated behind a validation spike and go/no-go thresholds. See the [container-source evaluation](https://github.com/thekaveh/atlas/blob/main/docs/strategy/blender-mcp-container-source-evaluation.md). Until that spike passes, this service has host sources only.
- Asset validation queue that runs glTF-Transform checks on generated GLB files before publication.

### 9.6. Future — Unused features in this service

<a id="56-future-unused-features-in-this-service"></a>
<a id="56-future--unused-features-in-this-service"></a>

- Remote Blender MCP access is intentionally out of scope for this profile.
- Asset-provider credentials are not projected into Atlas services yet.
