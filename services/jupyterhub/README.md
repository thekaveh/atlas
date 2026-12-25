# 5.2.22. JupyterHub - Data Science IDE

- **Port:** `JUPYTERHUB_PORT` (default 63094 with `BASE_PORT=63000`)
- **Category:** `apps`
- **Primary dependencies:** PostgreSQL, Redis, LiteLLM (gateway to Ollama and cloud LLMs), Weaviate, Neo4j, MinIO, Iceberg REST and Spark. §17 lists the full upstream set.

---

## 1. Overview

JupyterHub provides a JupyterLab server pre-configured for Atlas's declared notebook integrations. Data scientists and AI engineers use it to experiment with LLM, RAG, lakehouse and ML workloads against the running stack.

It is one shared, token-protected JupyterLab server, not a multi-user JupyterHub. §9.2 explains this limit.

## 2. Quick Start

### 2.1. Access JupyterHub

`JUPYTERHUB_SOURCE` defaults to `container`. The `gen-ai-rag` and `gen-ai-creative` tracks do not include JupyterHub and set it to `disabled`.

```bash
# Start the stack
./start.sh

# Open http://localhost:${JUPYTERHUB_PORT} (default 63094)
```

The login page asks for the Jupyter token. §4.2 shows how to read it.

### 2.2. Disable JupyterHub

```bash
# Temporarily disable
./start.sh --jupyterhub-source disabled

# Permanently disable (edit .env)
JUPYTERHUB_SOURCE=disabled
```

## 3. Features

- **Pre-installed AI Libraries**: OpenAI SDK (pointed at LiteLLM), LangChain, LlamaIndex, Transformers, Chonkie, Ragas
- **Database Clients**: Weaviate, Neo4j, PostgreSQL, Redis, Supabase
- **Lakehouse Clients**: PySpark Connect, `boto3`, `s3fs`, `pyiceberg`, `pyarrow`, and `duckdb` for MinIO + Iceberg REST workflows
- **Financial Research Kit**: OpenBB + CCXT libraries and a guarded paper-portfolio notebook for read-only market research
- **Sample Notebooks**: 16 notebooks (00-15) demonstrating service integration; Ray Client needs a compatible kernel (§5).
- **Persistent Storage**: Your work is saved in the `jupyterhub-data` volume (§7)
- **Environment Variables**: Connections follow `services/jupyterhub/service.yml`. Selected endpoints, including `MCP_SERVERS_URL`, remain empty when their source is disabled (§6).
- **Multi-kernel runtime**: Python 3 (default), R, Julia 1.12, **Scala 2.13**, and **Scala 3**. Pick one from JupyterLab's launcher or VS Code's kernel picker. See §11.
- **VS Code-ready**: configured for remote-Jupyter access out of the box. Open local `.ipynb` files in VS Code and run them on this container as the kernel. See §10.

## 4. Configuration

### 4.1. Environment Variables (`.env`)

```bash
JUPYTERHUB_SOURCE=container     # Options: container, disabled
# Maintained quay.io home of the Jupyter Docker Stacks, pinned to a reviewed release digest.
JUPYTERHUB_IMAGE=quay.io/jupyter/datascience-notebook:2026-08-24@sha256:e5029672ab8a861345f117dc466a4dab91ad7c299f3c7c853b9b193860b16aaf
JUPYTERHUB_PORT=63094
JUPYTERHUB_TOKEN=               # Optional: authentication token
BACKEND_NOTEBOOK_API_TOKEN=     # Auto-generated; scoped Backend bearer
DOCLING_API_TOKEN=              # Auto-generated Docling bearer; server-side only
PARAKEET_API_TOKEN=             # Auto-generated Parakeet bearer; server-side only
```

The base image is pinned by digest, and a base change requires a reviewed pin update. `build/Dockerfile` also installs current system-package updates. Rebuilds can therefore produce different final images.

### 4.2. Authentication

The commands on this page use `${PROJECT_NAME}`. Set it in your shell to the value in `.env` (default `atlas`).

- **No token set**: Auto-generated token shown in logs
- **Custom token**: Set `JUPYTERHUB_TOKEN` in `.env`
- **View token**: `docker logs ${PROJECT_NAME}-jupyterhub 2>&1 | grep token=`

`BACKEND_NOTEBOOK_API_TOKEN` is not the Jupyter login token. It lets the Chonkie and Ragas notebooks call the Backend's stateless `/api/chunk` and `/api/rag/evaluate`. It grants no memory, research, media, storage, workflow, job or ingestion route (see `services/backend/README.md`). Do not print it or keep it in notebook output.

JupyterHub holds direct database and service credentials. Treat it as an operator-trusted workspace, not a multi-tenant sandbox. Atlas does not inject the Supabase service-role key.

Direct notebook calls to Docling and Atlas-managed Parakeet must send the matching bearer token from the server-side environment, for example `headers={"Authorization": f"Bearer {os.environ['DOCLING_API_TOKEN']}"}`. The environment-check notebook only checks that the tokens are set. Notebooks must not print these tokens or keep them in cell output. Speaches and whisper.cpp do not consume `PARAKEET_API_TOKEN`.

## 5. Sample Notebooks

The notebooks read MinIO bucket names from the `MINIO_BUCKET_*` variables (`MINIO_BUCKET_SPARK_HISTORY`, `MINIO_BUCKET_ICEBERG_LANDING`, …) and fall back to the default names. A renamed bucket needs no notebook edit.

| Notebook | Description |
|----------|-------------|
| `00_environment_check.ipynb` | Inspect configured core integrations and probe connectivity without printing credential-bearing URLs. Timeouts cover HTTP/Redis operations and PostgreSQL/Neo4j connections. |
| `01_litellm_basics.ipynb` | Chat, streaming and embeddings through the LiteLLM gateway, using `LITELLM_DEFAULT_MODEL` / `LITELLM_EMBEDDING_MODEL`. |
| `02_langchain_rag.ipynb` | RAG pipeline with Weaviate. With Weaviate disabled it says so and skips the Weaviate cells. |
| `03_neo4j_graphs.ipynb` | Knowledge graph queries |
| `04_supabase_data.ipynb` | PostgreSQL queries and a read-only Storage bucket listing. Both use the read-only database login, because JupyterHub has no Storage service-role key. |
| `05_comfyui_images.ipynb` | AI image generation |
| `06_n8n_workflows.ipynb` | Workflow automation |
| `07_ray_cluster.ipynb` | Distributed compute on the Ray cluster. Currently fails at `ray.init()`: the kernel runs Python 3.13 and the Ray image 3.10 (see the Ray README, §6). |
| `08_scala_basics.ipynb` | Scala 3 syntax, `import $ivy` dependency loading, calling LiteLLM from Scala, Scala-3 enums + extension methods. Opens on the `scala3` kernel. |
| `09_spark_connect.ipynb` | Distributed Spark via the `spark-connect` sidecar (DataFrame/SQL + an s3a MinIO round-trip). Requires `SPARK_SOURCE != disabled`. |
| `10_spark_scala.ipynb` | The Scala counterpart to 09 — Spark Connect from the **Scala 2.13** kernel, including the same DataFrame, SQL, and MinIO round-trip checks. |
| `11_financial_research_kit.ipynb` | Read-only OpenBB + CCXT market research, paper portfolio analytics, optional MinIO datasets, MLflow paper-run metrics, and LiteLLM summaries. No live trading. |
| `12_iceberg_advanced_sql.ipynb` | Spark Connect advanced Iceberg smoke: `MERGE INTO`, `VERSION AS OF`, branch/WAP, schema evolution, nested JSON, Structured Streaming, and table maintenance. |
| `13_chonkie_chunking.ipynb` | Compare Chonkie token, recursive, and optional semantic chunking, then call the Backend `/api/chunk` runtime endpoint. |
| `14_ragas_evaluation.ipynb` | Evaluate RAG answers with Ragas metrics and the Backend `/api/rag/evaluate` runtime endpoint. |
| `15_mcp_clients.ipynb` | Discovers and invokes Curated MCP tools through FastMCP 3, exercises error handling, and prototypes an in-process tool. The bootstrapper injects `MCP_SERVERS_URL` only when `MCP_SERVERS_SOURCE=container` and leaves it empty when the curated package is disabled. |
| `16_opencv_vision.ipynb` | Classical computer vision with OpenCV 5 from the headless contrib wheel: colour conversion, resize, perspective warp, threshold and contours, ORB and a contrib-only LATCH call. Runs on generated fixtures and renders through Matplotlib, with no `cv2.imshow` (#601). Three optional probes read ComfyUI, MinIO and MLflow status with a 5-second timeout and skip when absent. |

**OpenCV.** The image installs `opencv-contrib-python-headless` 5.0.0.93. The headless build has no Qt or GTK window support, and the contrib modules (such as `cv2.xfeatures2d`) are included. Exactly one `cv2` distribution may be installed, so the build fails if a second one appears. The pin moves only with a reviewed lock refresh (#601).

**OpenCV troubleshooting.** Use `cv2.imshow` only in a desktop session, not in this image. For a display, use Matplotlib as `16_opencv_vision.ipynb` does. A second `cv2` distribution means the image drifted. Rebuild from the pinned lock.

Notebook 00 sets HTTP and Redis timeouts and PostgreSQL/Neo4j connection timeouts. These do not impose a deadline on the whole notebook.

Ragas notebook 14 requires `RUN_RAGAS_LIVE=1` for local evaluation or `RUN_BACKEND_RAGAS_LIVE=1` for Backend evaluation. Both paths can consume tokens.

The repository gate keeps this inventory in sync with the image welcome page and the environment-check notebook. It compiles every Python code cell and checks that each direct third-party import is declared in the image requirements. Service-dependent execution remains an explicit live smoke test.

## 6. Service Integration Examples

Notebooks reach LLMs only through LiteLLM's OpenAI-compatible API, never Ollama directly. `startup.sh` exports `OPENAI_API_BASE` and `OPENAI_API_KEY` from the LiteLLM settings when those aliases are unset. Existing aliases, including empty values, take precedence. The process aliases preserve literal credential values.

The script also writes `/home/jovyan/work/.env`, without quoting or escaping arbitrary values. Use the process environment for exact credential values. By default, `load_dotenv()` keeps existing process variables.

Other clients read injected process variables, so no credentials need hand-assembly. Endpoint adaptation depends on the service.

`WEAVIATE_URL`, `NEO4J_URI`, `RAY_ADDRESS`, `MLFLOW_TRACKING_URI` and `MCP_SERVERS_URL` are empty when their corresponding services are disabled. `COMFYUI_BASE_URL` and `SPARK_REMOTE` retain fallback URLs; `N8N_BASE_URL` and `SEARXNG_URL` retain fixed internal URLs. Enable each required service before using these endpoints; a nonempty URL does not confirm that it is enabled.

| Client | Variables |
|---|---|
| LiteLLM | `LITELLM_BASE_URL`, `LITELLM_API_KEY`, `LITELLM_DEFAULT_MODEL`, `LITELLM_EMBEDDING_MODEL` |
| Postgres, Redis, Supabase | `DATABASE_URL` (scoped notebook role), `REDIS_URL` (database 3), `SUPABASE_URL`, `SUPABASE_ANON_KEY` |
| Weaviate, Neo4j | `WEAVIATE_URL`, `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD` |
| Spark Connect | `SPARK_REMOTE` (default `sc://spark-connect:15002`; needs `SPARK_SOURCE=container`) |
| Ray | `RAY_ADDRESS` |
| MLflow | `MLFLOW_TRACKING_URI` (`http://mlflow:5000`) |
| Redpanda (Kafka) | `SPARK_KAFKA_BOOTSTRAP_SERVERS` |
| MinIO, Iceberg (`boto3`, `pyiceberg`, `duckdb`) | `AWS_ENDPOINT_URL_S3`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `ICEBERG_REST_URI`, `ICEBERG_WAREHOUSE`, `PYICEBERG_CATALOG__REST__*` |
| Other services | `COMFYUI_BASE_URL`, `N8N_BASE_URL`, `SEARXNG_URL`, `BACKEND_API_URL`, `HERMES_ENDPOINT`, `LABEL_STUDIO_URL`, `MCP_SERVERS_URL`, `STT_ENDPOINT`, `TTS_ENDPOINT`, `DOCLING_ENDPOINT` |

Three limits apply:

- DuckDB reads the key and region from the environment, but not the endpoint. Before `read_parquet('s3://…')`, run `CREATE SECRET (TYPE s3, ENDPOINT 'minio:9000', URL_STYLE 'path', USE_SSL false)`. Otherwise DuckDB targets AWS.
- The JupyterHub MinIO account is read-only on the `lakehouse` bucket by design. Write tables through Spark Connect, not PyIceberg or boto3.
- `ray.init()` from the notebook kernel fails: the kernel runs Python 3.13 and the Ray image Python 3.10. Submit Ray work through the Ray Jobs REST API instead. The Ray README troubleshooting section has an example.

Docling and Parakeet calls need a bearer token (§4.2). Runnable examples are in the sample notebooks (§5): `01_litellm_basics.ipynb`, `02_langchain_rag.ipynb`, `03_neo4j_graphs.ipynb` and `09_spark_connect.ipynb`.

For the advanced Iceberg/Spark validation flow (`MERGE INTO`, `VERSION AS OF`, Structured Streaming, table maintenance), see `12_iceberg_advanced_sql.ipynb`. You can also run `scripts/smoke-iceberg-advanced-sql.sh spark-connect` from the repository root. The notebook drops its tables at the end. A MinIO expiry rule removes its streaming files after a day (`MINIO_ICEBERG_SMOKE_RETENTION_DAYS`). The [Iceberg advanced smoke](../../docs/operations/iceberg-advanced-smoke.md) page has the full contract.

For a small local JSON ingestion example, use the optional [dlt and DuckDB recipe](../../docs/operations/dlt-duckdb.md). It demonstrates incremental updates, schema evolution and load recovery in a separate Python 3.12 environment.

For bounded SQL analytics over local or MinIO Parquet, use the optional [embedded DuckDB recipe](../../docs/operations/duckdb-analytics.md). It runs in-process with the image's `duckdb` and needs no Spark or Trino.

### 6.1. Connecting to the lakehouse from Python

The image ships the lakehouse clients `boto3`, `s3fs`, `pyiceberg[s3fs]`, `pyarrow` and `duckdb`, pre-wired against MinIO and the Iceberg REST catalog. `s3fs` and `fsspec` are pinned together at 2026.6.0, past CVE-2026-104851 (#1394). To confirm connectivity, load the catalog with `pyiceberg.catalog.load_catalog` and call `list_namespaces()`:

```python
import os
from pyiceberg.catalog import load_catalog

catalog = load_catalog(
    "rest",
    uri=os.environ["ICEBERG_REST_URI"],
    warehouse=os.environ["ICEBERG_WAREHOUSE"],
)
print(catalog.list_namespaces())
```

MinIO access goes through `boto3`/`s3fs` against `AWS_ENDPOINT_URL_S3`. To check from the host that the client packages import:

```bash
docker exec ${PROJECT_NAME}-jupyterhub python -c \
  "import boto3, s3fs, pyarrow, duckdb; from pyiceberg.catalog import load_catalog; print('ok')"
```


### 6.2. Optional hosted web search over MCP (data leaves the host)

This recipe sends your search queries and fetched URLs to Parallel, a third-party hosted service. Atlas does not operate or endorse it. Atlas web search stays self-hosted through SearXNG (`SEARXNG_URL`) and the curated MCP server (`MCP_SERVERS_URL`). Do not put credentials, private data or Atlas hostnames in a query or URL.

The cell below uses the public endpoint `https://mcp.parallel.ai/mcp` without a key. It lists the tools, runs one search and fetches one public page.

```python
from fastmcp import Client

async with Client("https://mcp.parallel.ai/mcp") as client:
    tools = await client.list_tools()
    print([t.name for t in tools])
    found = await client.call_tool("web_search", {
        "objective": "Find an overview of the Model Context Protocol.",
        "search_queries": ["model context protocol overview"],
    })
    print(found.content[0].text[:500])
    page = await client.call_tool("web_fetch", {
        "urls": ["https://modelcontextprotocol.io/"],
        "objective": "What is the Model Context Protocol?",
    })
    print(page.content[0].text[:500])
```

The free tier is rate limited and runs `fast` mode only. Some tools need a sign-in. A rate-limit rejection (HTTP 429) or a failed connection raises an error in the cell. This recipe sets up no account and no key.

To opt out, do not run the cell. Restart the kernel to drop the connection.

## 7. Data Persistence

- **Work Directory**: `/home/jovyan/work` - Persisted in `jupyterhub-data` volume
- **Sample Notebooks**: `/home/jovyan/notebooks` - Read-only bind mount of `services/jupyterhub/build/notebooks/`. Each start copies any missing notebook into `work/examples/` and never overwrites an existing copy. Delete a copy to get the updated version.
- **Shared Config**: `/shared` - Weaviate configuration (read-only)
- **Generated `.env`**: `startup.sh` rewrites `work/.env` (owner-only) on every start. It holds the LiteLLM key and database and MinIO secrets.

`./stop.sh --cold` removes `jupyterhub-data` and everything in `work/`.

## 8. Custom Packages

### 8.1. Temporary Installation

```bash
!pip install package-name
```

### 8.2. Permanent Installation

1. Edit `services/jupyterhub/build/requirements.txt`.
2. Run `./start.sh`. It rebuilds local images whose build inputs changed.

## 9. Advanced Configuration

### 9.1. GPU-aware workflows

JupyterHub itself is configured through `.env` and the stack startup flow. The notebook container has no GPU source. For GPU work, enable a GPU-backed upstream service through its SOURCE variable. Atlas attaches an NVIDIA device only for these sources:

- `DOC_PROCESSOR_SOURCE=docling-container-gpu`
- `STT_PROVIDER_SOURCE=parakeet-container-gpu`
- `TTS_PROVIDER_SOURCE=chatterbox-container-gpu`

Other `container-gpu` sources request no GPU device. `COMFYUI_SOURCE=container-gpu` runs on CPU (see the [ComfyUI README](../comfyui/README.md)). `MULTI2VEC_CLIP_SOURCE=container-gpu` leaves Weaviate not ready (see the [multi2vec-clip README](../multi2vec-clip/README.md)). `LLM_PROVIDER_SOURCE=ollama-container-gpu` uses a GPU only when the host's default Docker runtime is `nvidia`.

Avoid direct `docker-compose.yml` edits for normal operation; local compose edits are unsupported experiments and can be overwritten or invalidated by future stack changes.

### 9.2. Multi-user access

Not supported. Despite the service name, the container runs one `start-notebook.sh` JupyterLab server, not a JupyterHub spawner. There is no authenticator to configure, and no `jupyterhub_config.py` is read. The only access control is the `JUPYTERHUB_TOKEN` token (passed to the server as `JUPYTER_TOKEN`); everyone who has it shares one server and one home directory. See §15 (Capabilities & limitations) for the full limitation.

## 10. Connecting from VS Code (run local notebooks on this container)

VS Code's Jupyter extension can use this container as the **remote kernel** for any `.ipynb` you open on your laptop. Notebook cells execute inside the container — with the full ML toolchain — while editor, history, and source control stay on your local machine.

### 10.1. One-time setup

1. **Install Microsoft's Jupyter extension** in VS Code (`ms-toolsai.jupyter`).
2. **Start the stack** so this container is running:
   ```bash
   ./start.sh
   ```
3. **Grab the token.** `JUPYTERHUB_TOKEN` in `.env` is optional and empty by default (`service.yml`). When it is empty, Jupyter Server generates a token and prints it to the container's stdout on every restart. Use whichever applies:
   ```bash
   # If you set JUPYTERHUB_TOKEN in .env manually:
   grep '^JUPYTERHUB_TOKEN=' .env

   # Otherwise (default), grep the auto-generated value out of the logs:
   docker logs ${PROJECT_NAME}-jupyterhub 2>&1 | grep -oE 'token=[a-f0-9]+' | tail -1
   ```
   Treat the token like a password. It changes every restart unless you pin it in `.env`.

### 10.2. Connect

1. Open any local `.ipynb` in VS Code.
2. Click the **kernel selector** in the top-right of the notebook. Then choose **"Select Another Kernel"** → **"Existing Jupyter Server"** → **"Enter the URL of the running Jupyter server"**.
3. Paste one of these URLs, substituting the actual token **and your actual ports**. The ports below are the defaults for `BASE_PORT=63000`. If you launched with `--base-port`, use `JUPYTERHUB_PORT` (direct) and `KONG_HTTP_PORT` (Kong) from `.env`. For example, `--base-port 64000` gives direct port `64094`. `grep -E '^(JUPYTERHUB_PORT|KONG_HTTP_PORT)=' .env` prints both.
    - Direct port: `http://localhost:${JUPYTERHUB_PORT}/?token=<JUPYTERHUB_TOKEN>` (default `63094`)
    - Kong-aliased (after `./start.sh --setup-hosts`): `http://jupyter.localhost:${KONG_HTTP_PORT}/?token=<JUPYTERHUB_TOKEN>` (default `63000`)
4. When VS Code prompts to **remember the server**, give it a name (e.g. `atlas`). The server now appears in every future kernel-picker.
5. VS Code then asks which **kernel** to use on that server. Pick **Python 3 (ipykernel)**, **R**, **Julia 1.12**, **Scala 2.13**, or **Scala 3** depending on the notebook.

### 10.3. What's pre-configured on the stack side

The image `ENTRYPOINT` (`build/scripts/startup.sh`, set in `services/jupyterhub/build/Dockerfile`) does the Atlas setup, then hands off to upstream `start.sh`. `start.sh` runs the `/usr/local/bin/start-notebook.d/` and `before-notebook.d/` hook scripts, then the upstream `start-notebook.sh`. The base image ships one hook upstream, `before-notebook.d/10activate-conda-env.sh`. Mount your own scripts into those directories to run them at start. The compose `command:` (`services/jupyterhub/compose.yml`) adds three Jupyter Server flags for remote kernels across the Docker network:

- `--ServerApp.allow_origin=${JUPYTER_ALLOW_ORIGIN}`: empty by default, which keeps Jupyter's same-origin check. Token-authenticated clients such as VS Code skip this check.
- `--ServerApp.allow_remote_access=True`: admits connections from the Docker bridge network.
- `--ServerApp.disable_check_xsrf=False`: keeps CSRF protection on (the Jupyter default, listed explicitly).

Compose also sets `init: true`, so Docker's init process runs as PID 1. It reaps processes orphaned by kernel restarts or closed terminals.

`JUPYTERHUB_TOKEN` is the access control. Do not set `JUPYTER_ALLOW_ORIGIN` to `*`. With `*`, a page on any other localhost port can use the browser's Jupyter cookie to open a terminal websocket. To admit one browser origin, set `JUPYTER_ALLOW_ORIGIN` to that exact origin in `.env` and restart. Jupyter compares the value as one string, so a comma-separated list matches no origin.

### 10.4. Notebook layout: where files live

- The notebook file lives **on your laptop** (wherever you opened it in VS Code).
- The kernel runs **in the container**. Anything `os.getcwd()` returns is the container's filesystem, not your laptop's.
- The `/home/jovyan/work` directory is the persistent volume (`jupyterhub-data`). Use this if you need files (datasets, models) to survive container restarts.
- To edit a notebook that lives in the container (for example, a sample), open JupyterLab at `http://localhost:${JUPYTERHUB_PORT}` (default `63094`). You can also attach VS Code with the Dev Containers command **Attach to Running Container**. The remote-kernel flow above is for the inverse case: local file, remote kernel.

### 10.5. Troubleshooting

- **Token rejected.** Re-read `.env`; check the variable hasn't been hand-rotated. `docker logs ${PROJECT_NAME}-jupyterhub 2>&1 | grep -i token` shows the value the container actually started with.
- **Kernel starts but cells hang.** WebSocket upgrade failure — confirm the three `--ServerApp.*` flags are present in `docker inspect ${PROJECT_NAME}-jupyterhub --format='{{json .Config.Cmd}}'`. If the compose file was edited but the container wasn't rebuilt, run `./stop.sh && ./start.sh`.
- **CORS error in VS Code's developer console.** Connect with the token URL: token-authenticated requests skip the origin check. If a browser page on another origin must connect, set `JUPYTER_ALLOW_ORIGIN` to that one origin, not `*`.
- **"Address already in use" on 63094.** `./start.sh --base-port 64000` to relocate the whole stack.
- **Container exits at startup with `NEO4J_PASSWORD is empty`.** The script has no literal fallback. Run `./start.sh` so the bootstrapper generates `GRAPH_DB_PASSWORD`, then restart the container.
- **Scala 2.13 / Scala 3 missing from the kernel picker.** The running image predates the Almond layer in `services/jupyterhub/build/Dockerfile`. Run `./start.sh`, which rebuilds the stale image, or rebuild only this container with `atlas_compose up -d --build --no-deps jupyterhub` (helper in [Troubleshooting](../../docs/quick-start/troubleshooting.md)). Confirm via `docker exec ${PROJECT_NAME}-jupyterhub jupyter kernelspec list` — both `scala213` and `scala3` should appear alongside `python3`. See §11 for full kernel-install details.
- **Server connects but no kernels listed.** Look at the URL VS Code stored — it must include `/?token=<value>`. If you pasted the URL without the token, VS Code thinks it's connected but every kernel request 403s. `Jupyter: Specify Jupyter Server for Connections` → re-enter the URL with the token suffix.
- **Cell output appears in the wrong notebook.** VS Code occasionally caches a stale kernel binding when you switch between two notebooks on the same server. Right-click the notebook tab → `Restart Kernel` resets the binding.

## 11. Multi-kernel runtime (Python + R + Julia + Scala)

This container ships **five kernels**:

| Kernel ID | Display name | Versions | Source |
|---|---|---|---|
| `python3` | Python 3 (ipykernel) | matches the `JUPYTERHUB_IMAGE` (currently 3.13) | upstream `jupyter/datascience-notebook` |
| `ir` | R | matches the R runtime in `JUPYTERHUB_IMAGE` | upstream `jupyter/datascience-notebook` |
| `julia-1.12` | Julia 1.12 | Julia `1.12.7`, repository-locked packages | installed at image build time from the checksummed official Julia release |
| `scala213` | Scala 2.13 | Scala `2.13.16`, Almond `0.14.5` | installed at image build time via Coursier |
| `scala3` | Scala 3 | Scala `3.4.3`, Almond `0.14.5` | installed at image build time via Coursier |

**To pick a Scala kernel:**

- **In JupyterLab:** open the launcher (`+` button) and click the Scala tile.
- **In VS Code:** kernel-picker → "Scala 2.13" or "Scala 3".

**To verify the kernels are actually installed in the running container:**

```bash
docker exec ${PROJECT_NAME}-jupyterhub jupyter kernelspec list
```

You should see `python3`, `ir`, `julia-1.12`, `scala213`, and `scala3`. If `julia-1.11` appears instead, or either Scala kernel is absent, rebuild with the args at the top of the Dockerfile baked in:

```bash
atlas_compose up -d --build --no-deps jupyterhub
```

`atlas_compose` is the Compose helper from [Troubleshooting](../../docs/quick-start/troubleshooting.md). Define it first and run it from the repository root. It applies the project name, overlays and `ATLAS_ENV_FILE`. `--no-deps` replaces only the jupyterhub container. The rebuild reuses cached layers after the first run.

**Smoke-test a Scala cell** without opening JupyterLab — useful in CI / cold-start verification:

```bash
docker exec ${PROJECT_NAME}-jupyterhub bash -lc \
  "echo 'val x = (1 to 5).map(_ * 2).sum; println(s\"sum=\$x\")' | jupyter run --kernel=scala3 /dev/stdin"
```

The expected last line is `sum=30`. The first run for each Scala kernel resolves Almond's classpath and can take 30-60 s; subsequent runs are sub-second.

Scala/Almond versions are pinned by build args near the top of `services/jupyterhub/build/Dockerfile`. Edit them there and rebuild, or remove the Scala toolchain entirely.

## 12. Architecture

JupyterHub runs inside the Docker Compose network and receives environment variables for the enabled services. It reaches LLMs through the always-on LiteLLM gateway (`LITELLM_BASE_URL` / `LITELLM_API_KEY`). `startup.sh` provides `OPENAI_API_BASE` / `OPENAI_API_KEY` process aliases when unset (§6). When they are available, it connects directly to these services:

- data: Weaviate, Neo4j, PostgreSQL/Supabase, Redis, MinIO, Iceberg REST;
- compute and ML: Spark Connect, the Ray Jobs API, MLflow;
- media and workflow: ComfyUI, n8n, STT/TTS, document processing.

For the stack-wide diagram, see [Platform architecture](../../docs/architecture/index.md).

## 13. Resources

- [Jupyter Lab Documentation](https://jupyterlab.readthedocs.io/)
- [JupyterHub Documentation](https://jupyterhub.readthedocs.io/)
- [Almond — Scala kernel for Jupyter](https://almond.sh/)
- [VS Code Jupyter extension](https://marketplace.visualstudio.com/items?itemName=ms-toolsai.jupyter)
- Sample notebooks: `services/jupyterhub/build/notebooks/`
- [Atlas Docs](../../docs/README.md)

## 14. Support

- **Logs**: `docker logs ${PROJECT_NAME}-jupyterhub`
- **Issues**: [GitHub Issues](https://github.com/thekaveh/atlas/issues)
- **Docs**: [Documentation map](../../docs/README.md)

## 15. Capabilities & limitations

<a id="17-capabilities-limitations"></a>
<a id="17-capabilities--limitations"></a>

Support tier: **experimental** — Capability contract declared; no cited cold-start, workflow, or upgrade qualification run yet (evidence at `v0.1.0`).

| Capability | Status | Verification | Notes |
|---|---|---|---|
| Integrated data and AI notebooks | supported | tested | Atlas ships a synchronized Python and Scala notebook inventory with clients and environment seams for LLM, RAG, lakehouse, ML, and media experimentation. |
| Spark Connect and lakehouse clients | partial | tested | Bundled notebooks configure Spark Connect, MinIO, and Iceberg clients, but service-dependent cells are static contracts until an operator runs the corresponding live smoke. |
| Token-authenticated notebook access | partial | tested | The direct and CORS-only jupyter.localhost paths require one Jupyter token. Browser origins are limited to Jupyter's same-origin check by default (JUPYTER_ALLOW_ORIGIN is empty); do not set it to '*'. |
| Operator-trusted credential environment | partial | documented | The server receives high-privilege database and service credentials and runs arbitrary user code. It is an engineering workspace, not a hostile multi-tenant sandbox. GRANT_SUDO is set but inert, because the container does not start as root. |
| Notebook workspace persistence | supported | tested | User work persists in jupyterhub-data and bundled notebooks mount read-only, but cold volume removal still deletes the writable workspace. |
| Curated MCP notebook endpoint | supported | tested | The bootstrapper injects MCP_SERVERS_URL only when MCP_SERVERS_SOURCE=container and leaves it empty when disabled; the bundled notebook exercises discovery, invocation, and error handling against that endpoint. The direct backend-network URL bypasses Kong authentication and is appropriate only for this operator-trusted notebook environment. |
| Multi-user JupyterHub isolation and HA | not-supported | documented | Despite the service name, Atlas runs one start-notebook JupyterLab process with one token. It has no Hub spawner, per-user servers, replicated state, or HA control plane. |

## 16. Troubleshooting

### 16.1. Cannot Access JupyterHub

**Check if running:**
```bash
docker ps | grep jupyterhub
```

**View logs:**
```bash
docker logs ${PROJECT_NAME}-jupyterhub
```

### 16.2. Token Not Working

**Get current token:**
```bash
docker logs ${PROJECT_NAME}-jupyterhub 2>&1 | grep "token="
```

**Set permanent token:**
```bash
# In .env
JUPYTERHUB_TOKEN=my-secret-token
```

### 16.3. Port Already in Use

Move the whole port block: `./start.sh --base-port 64000` (JupyterHub then uses 64094), or `--base-port auto`. Do not edit `JUPYTERHUB_PORT` in `.env`; each start recomputes it from `BASE_PORT`.

### 16.4. Out of Memory

The jupyterhub container has no memory limit, so it can use all memory Docker has. Atlas has not measured a minimum. Increase Docker's memory in Docker Desktop → Settings → Resources → Memory, and check `docker stats ${PROJECT_NAME}-jupyterhub` while your workload runs.

## 17. Dependencies & Integrations

<a id="15-dependencies-integrations"></a>
<a id="15-dependencies--integrations"></a>

### 17.1. Current — Upstream (this service calls)

<a id="151-current-upstream-this-service-calls"></a>
<a id="151-current--upstream-this-service-calls"></a>

| Service | Category | Status |
|---|---|---|
| ray | infra | current |
| iceberg-rest | data | current |
| minio | data | current |
| neo4j | data | current |
| redis | data | current |
| redpanda | data | current |
| spark | data | current |
| supabase | data | current |
| weaviate | data | current |
| litellm | llm | current |
| comfyui | media | current |
| docling | media | current |
| searxng | media | current |
| stt-provider | media | current |
| tts-provider | media | current |
| hermes | agents | current |
| mcp-servers | agents | optional: MCP_SERVERS_SOURCE=container |
| n8n | agents | current |
| backend | apps | current |
| label-studio | apps | current |
| mlflow | apps | current |

### 17.2. Current — Downstream (services that call this)

<a id="152-current-downstream-services-that-call-this"></a>
<a id="152-current--downstream-services-that-call-this"></a>

| Service | Category |
|---|---|
| kong | infra |

### 17.3. Architecture diagram

<a id="153-architecture-diagram"></a>

![jupyterhub architecture](./architecture.svg)

[Open the full-size diagram](./architecture.html) for a full-screen view.

### 17.4. Future — Missing pair integrations

<a id="154-future-missing-pair-integrations"></a>
<a id="154-future--missing-pair-integrations"></a>

- **jupyterhub ↔ local-deep-researcher** — *Why:* long LangGraph deep-research runs should be launchable from a notebook and streamable into a dataframe. *Mechanism:* `DEEP_RESEARCHER_BASE_URL=http://local-deep-researcher:2024` plus an SSE client snippet against LangGraph's `/runs/stream`. *Effort:* medium. *Confidence:* medium.
- **jupyterhub ↔ openclaw** — *Why:* unattended notebook jobs (training, sweeps, embeddings) should ping Slack/Discord when they finish. *Mechanism:* inject `OPENCLAW_WEBHOOK_URL=http://openclaw-gateway:<port>/webhook/notify` and post JSON from a util helper. *Effort:* small. *Confidence:* medium.

### 17.5. Future — Candidate new services

<a id="155-future-candidate-new-services"></a>
<a id="155-future--candidate-new-services"></a>

_No high-confidence opportunities identified._

### 17.6. Future — Unused features in this service

<a id="156-future-unused-features-in-this-service"></a>
<a id="156-future--unused-features-in-this-service"></a>

- **Real multi-user JupyterHub (DockerSpawner + Authenticator)** — *Why pursue:* the container is single-user `jupyter/datascience-notebook` despite the service name. A Hub with `DockerSpawner` and `NativeAuthenticator`/OAuth would let several people share the stack. *Effort:* large.
- **Jupyter AI extension wired to LiteLLM** — *Why pursue:* `jupyter-ai` accepts any OpenAI-compatible base URL. Pointed at `LITELLM_BASE_URL`, it exposes every gateway model through the `%ai` magic. *Effort:* small.
- **GPU enablement for the notebook container** — *Why pursue:* the image ships PyTorch and PyG, but the manifest has no `container-gpu` source. Heavy training therefore runs on CPU even on a GPU host. *Effort:* medium.
- **jupyter-server-proxy for ComfyUI/n8n** — *Why pursue:* `jupyter-server-proxy` is in `requirements.txt` but unused. Serving ComfyUI and n8n under `/proxy/<service>/` would embed their UIs in the lab. *Effort:* small.
- **Persistent kernel state via ipyparallel** — *Why pursue:* long-running RAG/agent loops lose state on kernel restart; an `ipyparallel` cluster (workers as sidecars) would survive restarts. *Effort:* medium.
