# 2.1. Launch Atlas

## 1. Requirements and launch

Install these before the first launch:

- Docker with Docker Compose **v2.23.1 or newer** (v2.26+ recommended). The top-level `docker-compose.yml` merges the per-service fragments with Compose's `include:` directive. Some fragments use inline `configs` content, which older releases do not support. `./start.sh` checks the version and stops if it is too old.
- `uv`, or Python 3.11 or newer. `./start.sh` prefers `uv run` and falls back to the system `python3`.
- Git.

When upgrading an existing checkout without `uv`, a cached environment may still use Python 3.10. `./start.sh` cannot repair it in place, because `python3 -m venv` keeps the old interpreter. Delete `bootstrapper/.venv`, or the directory that `ATLAS_BOOTSTRAPPER_VENV` names, and rerun `./start.sh`. You can also set `ATLAS_BOOTSTRAPPER_VENV` to a fresh path, or install `uv`.

Clone the repository and run every command from its root (`atlas/`):

```bash
git clone https://github.com/thekaveh/atlas && cd atlas
./start.sh
```

The setup wizard asks for track and profile, base port and project name, service SOURCE choices and host aliases. It then shows the launch summary.

## 2. Common Paths

```bash
./start.sh
./start.sh --track gen-ai-rag
./start.sh --track data-eng
./start.sh --base-port 64000
./start.sh --setup-hosts
```

Flags such as `--base-port`, `--setup-hosts`, `--detach` or any `--*-source`
skip the wizard. Atlas then launches what `.env` holds (the `.env.example`
defaults on a fresh clone), not a track's subset. Add `--track <key>` to apply one.

## 3. First Services To Visit

After the launch, open the Atlas root dashboard at `http://localhost:<BASE_PORT>`. The default is `http://localhost:63000`; after `./start.sh --base-port 64000` it is `http://localhost:64000`. `KONG_HTTP_PORT` in `.env` holds the dashboard port, which is derived from `BASE_PORT`. Direct URLs and Kong aliases are in the [service catalog](../services.md) and the [ports and routes reference](../reference/ports-routes.md).

There is no single login. Most dashboards open with an administrator password that Atlas writes to `.env` on first start:

- Open WebUI: `OPEN_WEB_UI_ADMIN_EMAIL` / `OPEN_WEB_UI_ADMIN_PASSWORD`.
- LiteLLM: `admin` / `LITELLM_MASTER_KEY`.
- Grafana: `admin` / `GRAFANA_ADMIN_PASSWORD`.
- n8n: `N8N_OWNER_EMAIL` / `N8N_OWNER_PASSWORD`.
- Supabase Studio and several other dashboards: the Kong pair `DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`.

With an empty `JUPYTERHUB_TOKEN` (the default), JupyterHub generates a token and prints it in its container log. [Access and Credentials](../operations/access-and-credentials.md) lists every surface and the credential that opens it.
