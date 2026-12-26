# 5.2.56. TrueForge (agent runtime: MCP + approvals + schedules)

## 1. Overview

TrueForge ([truefoundry/trueforge](https://github.com/truefoundry/trueforge)) is Atlas's general agent runtime. It is the first `agents`-family service where agents are **saved configurations, not code**. You pick a model, attach MCP tool connectors, set an approval policy, and optionally add a schedule. It complements the fixed-purpose agents (Local Deep Researcher, Hermes, OpenClaw). Atlas adopted it at upstream v0.2.0 as an `experimental`-tier service after the [#1159](https://github.com/thekaveh/atlas/issues/1159) evaluation.

The family runs three containers off one image:

- `trueforge` — the server: API, chat UI, session/turn execution.
- `trueforge-controller` — the schedule dispatcher (hourly/daily/weekly unattended runs).
- `trueforge-init` — one-shot settings seeding on every start (model provider + MCP connector), then exits.

**Boundary vs Open WebUI:** Open WebUI is the RAG *chat* surface — conversations, knowledge collections, document Q&A. TrueForge is the agent *harness* — tool-using agents with human approval gates, schedules, and per-session cost accounting. For "talk to my documents", use Open WebUI. For "an agent that acts through tools, on demand or on a schedule", use TrueForge.

**Platform note:** upstream publishes a linux/amd64 image only; on Apple Silicon, Docker Desktop runs it under emulation (same arrangement as chatterbox and docling).

## 2. Access

| Surface | URL | Notes |
| --- | --- | --- |
| Kong | `http://trueforge.localhost:${KONG_HTTP_PORT}` | Routed only when `TRUEFORGE_SOURCE=container`; guarded by the dashboard-user basic-auth/ACL pair like Langfuse and MLflow. |
| Direct | `http://localhost:${TRUEFORGE_PORT}` | Bound through `HOST_BIND_IP`, which is an interface prefix. The default `127.0.0.1:` is loopback-only. Any other value, or an empty one, opens the port to the network, and `./start.sh` stops until `ADMIN_BIND_ACK=admin-ports-exposed` accepts it. `INGRESS_BIND_IP` shares Kong and Open WebUI and leaves this port on loopback. |

TrueForge has no login of its own. The OIDC triple is unset, so the server runs with its fixed local admin identity: **anyone who can reach it is admin** (see §4.3). An empty or `0.0.0.0:` `HOST_BIND_IP` therefore hands that admin identity to every network the host is on. Keep the default unless you have a firewall in front of the port, and use `INGRESS_BIND_IP` to share Atlas ([globals §8.1](../globals/README.md#81-share-atlas-on-your-network)).

## 3. Configuration

```dotenv
TRUEFORGE_SOURCE=disabled             # container | disabled
TRUEFORGE_IMAGE=tfy.jfrog.io/tfy-images/trueforge:0.2.0-8b1d98e   # pinned upstream image
TRUEFORGE_PORT=                       # topology-assigned
TRUEFORGE_ENDPOINT=                   # auto-managed
TRUEFORGE_API_KEY=                    # auto-generated
TRUEFORGE_DB_NAME=trueforge           # dedicated database on supabase-db
TRUEFORGE_DB_USER=trueforge
TRUEFORGE_DB_PASSWORD=atlas-db-password   # placeholder; replaced on first start
```

Enable with `./start.sh --trueforge-source container` or through the wizard (track `gen-ai-eng`). Everything else is derived:

- The Supabase init chain creates the database and its owner role (idempotent).
- The bootstrapper keeps the `*_URI` DSN twins in sync.
- `TRUEFORGE_API_KEY` (the controller→server credential) is generated on first run and then kept.

Model, MCP, skill and sandbox configuration does **not** use env catalogs. `trueforge-init` seeds the live settings API instead (§4.2). That survives image upgrades and follows what the LiteLLM gateway serves.

## 4. Architecture & wiring

### 4.1. Storage and runtime plumbing

- **Postgres**: a dedicated `trueforge` database on the shared `supabase-db`, owned by a restricted `trueforge` role (the litellm/langfuse isolation pattern). The tables are in a `trueforge` schema.
- **Redis**: the shared stack Redis on logical database `5`, used only for executor peering (cross-replica turn cancellation).
- **Kong**: `trueforge.localhost` fronts the UI/API; `PUBLIC_BASE_URL` points at the Kong URL so MCP OAuth/DCR callbacks resolve.

### 4.2. What trueforge-init seeds (idempotent, every start)

1. Reads the gateway's live `/v1/models` catalog. It rejects an empty or unusable catalog before key generation. A failed read also stops init. TrueForge keeps its working key.
2. Reads all key-inventory pages and captures only settled generations with the exact Atlas ownership metadata and generation-alias format. If inventory is unavailable, it defers retirement and still tries to mint a key.
3. Mints a **LiteLLM virtual key** with a unique `trueforge-<uuid>` alias and marks it `pending`. Previous keys stay valid. A failed mint stops init before the provider write, so TrueForge keeps the key it had.
4. Writes one `custom` provider (`atlas-litellm` → `http://litellm:4000/v1`) with the new key and catalog. It checks the provider confirmation before marking the key settled.

    All enabled Ollama and cloud models arrive through this provider. **Ollama needs no direct wiring**. Model availability follows the gateway at every restart.

5. Marks the replacement `confirmed`, then deletes only settled hashes captured before minting. It re-reads inventory to verify their removal. User-owned keys remain untouched.
6. When `MCP_SERVERS_SOURCE=container`, registers the in-stack `atlas-tools` MCP connector (`http://mcp-servers:8000/mcp`, streamable HTTP, no auth on the internal network). Its tools (Supabase Postgres queries, Neo4j graph queries, SearXNG web search) sit behind TrueForge's per-tool-call approvals and `@write`/`@destructive` gating.

    When the family is **disabled**, the pinned v0.2.0 settings API has no DELETE. The init therefore *parks* the connector on an unresolvable RFC 2606 `.invalid` address with a `[disabled by Atlas]` description. Re-enabling restores it without duplicates.

    Saved agents that reference the parked connector still start. Upstream rejects a session only when a referenced connector name is missing from settings (`Unknown MCP server … — not configured`). Calls to the parked tools fail at connect time, after upstream's `MCP_CONNECT_TIMEOUT_MS` (default 30 s).

    `atlas-tools` is reserved for Atlas; do not create a connector with that name. Atlas never changes user-created connectors.

A timed-out provider write can still finish on the server. Its key stays pending and remains valid. Legacy alias keys also remain valid. Reconcile these keys only after all earlier provider writes are known to have finished. The initializer never deletes pending or legacy keys automatically.

An install from before the key-rotation fix can still hold a LiteLLM key with the exact alias `trueforge`. After the first start of the new init, TrueForge uses a `trueforge-<uuid>` key and no longer uses the legacy key.

To retire the legacy key, first check two things. The init log must end with `trueforge-init: done`, and the `atlas-litellm` provider must work. Then delete the key with the alias `trueforge` in the LiteLLM admin UI, under Virtual Keys. Do not delete a `trueforge-<uuid>` key.

Successful serialized runs retire settled generation keys. Concurrent successes can leave additional confirmed generations, which a later serialized run retires. Logs report retained-key counts without credential values or hashes.

The pinned [LiteLLM key API](https://github.com/BerriAI/litellm/blob/b36fb1dc191620e8ff2b3a43854c05f5189cd813/litellm/proxy/management_endpoints/key_management_endpoints.py) and [TrueForge provider API](https://github.com/truefoundry/trueforge/blob/8b1d98e/packages/trueforge/src/apis/modelProviders.ts#L101) define the endpoint contracts.

Settings writes replace by name. Each HTTP call has a per-request timeout, and the whole init has a 5-minute budget. A hung peer fails the init with the operation name. SIGTERM aborts in-flight work at once.

### 4.3. Security posture

- No OIDC (fixed admin identity): the same network-trusted tier as the other Atlas UIs. Two mitigations apply:
    - The Kong route has the dashboard-user basic-auth/ACL guard.
    - The model provider holds a dedicated LiteLLM virtual key, not raw provider credentials. That key has no model or budget limit, but it cannot manage LiteLLM. If key minting fails, init stops with an error (§4.2).
- Wire the `OIDC_*` triple to an external IdP before any exposure beyond a trusted host.
- Skills and sandbox execution are **off**: no skill sources or sandbox provider are configured. The pinned [settings API](https://github.com/truefoundry/trueforge/blob/8b1d98e4d06a6214d5ea2e977c8d9dae46006c62/packages/trueforge/src/schemas/sandboxProvider.ts#L51) exposes Daytona only. TrueForge rejects agent specs that request either at session creation, so the boundary is explicit.

### 4.4. Observability

TrueForge is not wired to Langfuse directly — and does not need to be. All model traffic transits LiteLLM, so the existing LiteLLM→Langfuse success-callback path captures cost, tokens, and latency per agent turn whenever `LANGFUSE_SOURCE=container`. TrueForge also records token counts for each turn. Its own `total_cost_in_usd` stayed empty for the seeded LiteLLM provider in the live run (#1159), even with a price set for the model. Read the cost in Langfuse.

### 4.5. Schedules vs n8n vs Airflow

Schedules run **agents** (goal-seeking, tool-using, non-deterministic) hourly, daily or weekly. Neither n8n (event-driven deterministic workflows) nor Airflow (data DAGs) covers this. Deterministic multi-step automation belongs in n8n. Data pipelines belong in Airflow. n8n's MCP Server Trigger can expose a workflow as an agent tool; that is the intended bridge.

### 4.6. Restart and retry behavior

Measured on 2026-12-25 with image `0.2.0-8b1d98e` (#1159). A test agent wrote one report through an MCP tool that needs approval.

| Case | Result |
|---|---|
| Reject the call | The tool does not run. The agent ends its turn. |
| Restart TrueForge during the pause, then approve | The pause survives. The tool runs once. |
| Restart TrueForge while the approved tool runs | The tool runs once. The turn becomes `cancelled`. In the next turn the agent asks for approval again. |
| Kill TrueForge while the approved tool runs | The tool runs once. The turn later becomes `cancelled`. The session then refuses every message and every approval, so start a new session. |

**Tool side effects are at-most-once for each approval.** TrueForge never repeats an approved call by itself. After an interruption it does not know whether the tool finished. Check the result before you approve the same action again.

- **Approval rules.** Without `require_approval_for_tools`, a tool that its server marks destructive waits for approval. `@write` covers only writes that are not marked destructive. With `["@write"]` alone, a destructive tool ran with no approval. Use `["@write", "@destructive"]`, `["@all"]` or the tool names.
- **Set `iteration_limit`.** The local `qwen3.8` model sometimes repeated the same tool call until the limit. One such turn used about 990,000 input and output tokens, and an unapproved write tool ran about 100 times.
- **Audit record.** `GET /api/v1/sessions/<id>/events` keeps each `tool.approval_required` event with its time. The decision is the `user.tool_approval` input of the next `turn.created` event. TrueForge has one fixed admin identity, so the record does not say who approved.

## 5. Capabilities & limitations

<a id="7-capabilities-limitations"></a>
<a id="7-capabilities--limitations"></a>

Support tier: **experimental** — Live run on 2026-12-25 with image 0.2.0-8b1d98e (#1159). It covered chat, tools, approvals, a schedule and restarts. No upgrade run yet (evidence at `v0.1.0`).
  - Limitation: TrueForge records no cost for the seeded LiteLLM provider; read it in Langfuse.
  - Limitation: A session whose server is killed during an approved tool call accepts no further message.

| Capability | Status | Verification | Notes |
|---|---|---|---|
| User-composable saved agents over LiteLLM models | supported | documented | trueforge-init seeds a single `custom` model provider pointed at the in-stack LiteLLM gateway. Every enabled Ollama and cloud model is therefore available to agents. Keys never live in agent configs. Streaming and tool calls ran live on 2026-12-25 (#1159). |
| MCP tool calling with per-call human approvals | supported | documented | Remote streamable-HTTP MCP connectors with per-tool-call approvals. By default a tool marked destructive waits for approval. The rule `@write` alone does not cover such a tool. trueforge-init registers the in-stack mcp-servers endpoint when that family is enabled; other connectors are user-added. |
| Scheduled unattended agent runs | supported | documented | The trueforge-controller container dispatches hourly/daily/weekly schedules through the server API. Raw cron expressions and webhook/event triggers are not part of upstream v0.2. |
| Git-backed skills and code sandbox execution | not-supported | documented | Atlas configures no skill sources or sandbox provider. The pinned settings API exposes Daytona only. TrueForge rejects agent specs that request skills or a sandbox at session creation, so the boundary is explicit rather than silently degraded. |
| Authenticated multi-user access | not-supported | documented | The OIDC triple is unset, so TrueForge runs with a fixed local admin identity. Anyone who reaches the server or the Kong route is admin, like the other Atlas UIs. The seeded provider holds a dedicated LiteLLM virtual key with no model or budget limit. If init cannot mint that key, for example while LiteLLM's database is down, it stops with an error and the provider stays as it was. |

## 6. Troubleshooting

Set `PROJECT_NAME` in your shell to the value in `.env` (default `atlas`) before you run these commands.

- **`trueforge` exits immediately at boot**: the server validates its full env contract at startup and refuses any invalid value. `docker logs ${PROJECT_NAME}-trueforge` names the variable. Usual causes:
    - an unprovisioned database: check that `supabase-db-init` completed;
    - an empty `TRUEFORGE_API_KEY`: run `./start.sh` once so the bootstrapper generates it. Do not hand-write `.env` from scratch.
- **No models in the UI**: `trueforge-init` seeds the provider from LiteLLM's live catalog; check `docker logs ${PROJECT_NAME}-trueforge-init`. An empty gateway catalog fails the seed on purpose rather than registering a dead provider.
- **`trueforge-init: FAILED at litellm key generate`**: LiteLLM did not issue a key. This usually means its database is down or still starting.
    - TrueForge keeps the provider it had, and init does not update the `atlas-tools` connector. A new install has no models until init succeeds.
    - An Atlas version before #2280 could store the LiteLLM master key in the provider. That key also stays until a mint succeeds.
    - `./start.sh` shows the last log lines of the failed init and stops with an error. `./start.sh --detach` reports it and exits nonzero.
    - Check `docker logs ${PROJECT_NAME}-litellm`, then run `./start.sh` again.
- **Agent creation rejected with a skills/sandbox error**: expected: Atlas configures neither (§4.3). Remove the skills/sandbox blocks from the agent spec.
- **Schedules never fire**: the controller is a separate container. Check `docker logs ${PROJECT_NAME}-trueforge-controller`. It runs `node_modules/@truefoundry/trueforge/dist/controller-main.js`, the path the pinned image keeps it at; `Cannot find module` there means the image layout changed. Check that `TRUEFORGE_API_KEY` is the same for server and controller; it is, unless `.env` was edited by hand.
- **Slow first boot on Apple Silicon**: the amd64 image runs emulated; allow extra start-up time before the healthcheck settles (the compose healthcheck budgets for this).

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
| mcp-servers | agents |

### 7.2. Current — Downstream (services that call this)

<a id="52-current-downstream-services-that-call-this"></a>
<a id="52-current--downstream-services-that-call-this"></a>

| Service | Category | Status |
|---|---|---|
| kong | infra | optional: TRUEFORGE_SOURCE=container |

### 7.3. Architecture diagram

<a id="53-architecture-diagram"></a>

![trueforge architecture](./architecture.svg)

[Open the full-size diagram](./architecture.html) for a full-screen view.

### 7.4. Future — Missing pair integrations

<a id="54-future-missing-pair-integrations"></a>
<a id="54-future--missing-pair-integrations"></a>

_No high-confidence opportunities identified._

### 7.5. Future — Candidate new services

<a id="55-future-candidate-new-services"></a>
<a id="55-future--candidate-new-services"></a>

_No high-confidence opportunities identified._

### 7.6. Future — Unused features in this service

<a id="56-future-unused-features-in-this-service"></a>
<a id="56-future--unused-features-in-this-service"></a>

_No high-confidence opportunities identified._
