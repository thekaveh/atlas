# 5.2.64. Local LLM (attach to a host server)

Use a model server that you already run on the host, such as LM Studio or llama.cpp's `llama-server`, through the LiteLLM gateway. Atlas registers the server. It never installs, starts or stops it. The source is `disabled` by default.

## 1. Overview

Atlas needs three facts: the port, the model id, and the API key if the server requires one. Every service then reaches the model through LiteLLM under its own id. There is no container, no Kong route and no stack port.

You set a port, not a URL. The host is always the Docker host, so this setting cannot send gateway traffic to another address.

For Ollama on the host, use `LLM_PROVIDER_SOURCE=ollama-localhost` ([Ollama](../ollama/README.md)). For a server that Atlas runs for you on Apple silicon, use [vLLM Metal](../vllm-metal/README.md).

## 2. Access

- **Services:** ask LiteLLM for the model named in `LOCAL_LLM_ATTACH_MODEL`.
- **Your server, from the host:** `curl http://127.0.0.1:1234/v1/models`

## 3. Configuration

| Variable | Default | Description |
|---|---|---|
| `LOCAL_LLM_ATTACH_SOURCE` | `disabled` | `localhost` or `disabled`. |
| `LOCAL_LLM_ATTACH_LOCALHOST_PORT` | `1234` | Port of your server. LM Studio uses 1234 and `llama-server` uses 8080. |
| `LOCAL_LLM_ATTACH_MODEL` | _(blank)_ | A model id that your server lists at `/v1/models`. Blank registers nothing. |
| `LOCAL_LLM_ATTACH_API_KEY` | _(blank)_ | Only if your server requires a key. |
| `LOCAL_LLM_ATTACH_ENDPOINT` | _(auto-managed)_ | `http://host.docker.internal:<port>`, or blank when disabled. |
| `LOCAL_LLM_ATTACH_SCALE` | _(auto-managed)_ | Always `0`. |

1. Start your server and load a model.
2. Copy the model's id from `/v1/models` into `LOCAL_LLM_ATTACH_MODEL` in `.env`.
3. Run `./start.sh --local-llm-attach-source localhost`.

The attached server counts as a LiteLLM upstream, so `./start.sh` accepts `LLM_PROVIDER_SOURCE=none` with it. Atlas registers it as a chat model only. If no other upstream offers an embedding model, set `LANGMEM_ENABLED=false`: the Backend cannot start with memory on and no embedding model ([#2446](https://github.com/thekaveh/atlas/issues/2446)). RAG also needs an embedding model.

On Linux, containers reach the host through a bridge address. The server must therefore listen beyond loopback. Start `llama-server` with `--host 0.0.0.0`, or turn on "Serve on Local Network" in LM Studio. Protect the port with a firewall or an API key. Docker Desktop reaches a loopback server as it is (checked on macOS).

### 3.1. Doctor check

`./start.sh doctor` has a `local-llm-attach` row. It sends one `GET /v1/models` from the host and never prints the key.

| Status | Meaning |
|---|---|
| `pass` | The server answers and lists your model. |
| `warn` | The server answers, but the model is blank or not in its list. The details show the ids it lists. |
| `fail` | No server answers, it refuses the key (HTTP 401 or 403), or the reply is not an OpenAI model list. |
| `skipped` | The source is not `localhost`. |

A failed check does not stop `./start.sh`. The check runs on the host, so on Linux it can pass while containers still cannot reach a loopback server. `./start.sh models probe` tests what the model can do (tools, JSON, vision).

## 4. Architecture & wiring

- `bootstrapper/services/service_config.py::_generate_local_llm_attach_config` resolves the endpoint from the port.
- `services/litellm/init/scripts/init.py::local_llm_attach_model_entry` adds the `openai/<model>` row to LiteLLM.
- With a key set, that row refers to the `LOCAL_LLM_ATTACH_API_KEY` environment variable. The key is not written to LiteLLM's config file.
- `./stop.sh` leaves your server running.

## 5. Capabilities & limitations

Support tier: **experimental** — Capability contract declared; no cited cold-start, workflow, or upgrade qualification run yet (evidence at `v0.1.0`).

| Capability | Status | Verification | Notes |
|---|---|---|---|
| Attach an existing OpenAI-compatible host server | supported | tested | Atlas registers the host server with LiteLLM. It never installs, starts or stops it. |

## 6. Troubleshooting

- **The model is missing from LiteLLM's `/v1/models`:** the source must be `localhost` and the model must be set. Run `./start.sh` again after a change.
- **LiteLLM answers with a connection error:** run `./start.sh doctor`. If it passes on Linux, make the server listen beyond loopback (§3).
- **LiteLLM answers "model not found":** load the model in your server, or copy its exact id from `/v1/models`.

## 7. Dependencies & Integrations

### 7.1. Current — Upstream (this service calls)

_No upstream calls._

### 7.2. Current — Downstream (services that call this)

| Service | Category |
|---|---|
| litellm | llm |

### 7.3. Architecture diagram

![local-llm-attach architecture](./architecture.svg)

[Open the full-size diagram](./architecture.html) for a full-screen view.

### 7.4. Future — Missing pair integrations

_No high-confidence opportunities identified._

### 7.5. Future — Candidate new services

_No high-confidence opportunities identified._

### 7.6. Future — Unused features in this service

_No high-confidence opportunities identified._
