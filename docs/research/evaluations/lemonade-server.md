# Lemonade Server: desk evaluation (#464)

Status: desk research only. No AMD machine is named, so every hardware and prototype check is "Not run" and moves to #2319. No service is added. Snapshot: `integrate/queue-2026-12-08` off `develop` `ebed1206`, 2026-12-08.

## 1. Question

Should Atlas add Lemonade Server as an optional, disabled-by-default `llm` service, and which SOURCE variants are worth a hands-on pass? Lemonade is AMD's local inference server for ROCm GPUs, Vulkan GPUs and Ryzen AI NPUs.

## 2. Upstream facts

All pages were read on 2026-12-08 unless a row says otherwise.

| Fact | Value | Source |
|---|---|---|
| Release tag | `v2026.50.3` (the ticket's pin, read 2026-12-04). Latest on 2026-12-08: `v2026.50.7`, published 2026-12-06. | [GitHub releases API](https://api.github.com/repos/lemonade-sdk/lemonade/releases/latest) |
| Licence | Apache-2.0 | [GitHub repository API](https://api.github.com/repos/lemonade-sdk/lemonade) |
| Image | `ghcr.io/lemonade-sdk/lemonade-server`; rolling tags `latest`, `candidate`, `edge`; stable `v<version>` | [Docker guide](https://lemonade-server.ai/docs/guide/install/docker/) |
| Digest, `v2026.50.3` | Index `sha256:cecc8824c71bd2fdcd364d0245e08b5802fd663996efaa8f4f81df7e37ee0fbc`. The only platform is `linux/amd64`; there is no arm64 image. | `docker buildx imagetools inspect`, 2026-12-08 |
| Digest, `v2026.50.7` | Index `sha256:2ef6c66b5bb3f839532d305f4180acef0932407c689ee9cd56f514f4b83668f7` | `docker buildx imagetools inspect`, 2026-12-08 |
| Port | 13305, bound to `0.0.0.0` inside the container | [Docker guide](https://lemonade-server.ai/docs/guide/install/docker/) |
| Health route | `/live`, used only by the `HEALTHCHECK` in the self-build Dockerfile. The published-image section names no health route. | [Docker guide](https://lemonade-server.ai/docs/guide/install/docker/) |
| API key | `LEMONADE_API_KEY`, sent as a Bearer token. Internal routes use `LEMONADE_ADMIN_API_KEY`. Without a key the API is unauthenticated on every interface. | [API overview](https://lemonade-server.ai/docs/api/) |
| Model list | The Docker guide calls `/api/v1/models`; the API overview calls `/v1/models`. Its error table names `/v0/`, `/v1/`, `/api/v0/` and `/api/v1/` prefixes. No page says every route is served under both. | [Docker guide](https://lemonade-server.ai/docs/guide/install/docker/), [API overview](https://lemonade-server.ai/docs/api/) |
| OpenAI-compatible routes | Chat, completions, embeddings, responses, audio transcription and speech, image generation and edits, model listing. Reranking is not in the route table. | [OpenAI API page](https://lemonade-server.ai/docs/api/openai/) |
| Container user | UID 10001; volumes owned by root need `chown` | [Docker guide](https://lemonade-server.ai/docs/guide/install/docker/) |

Backends in containers:

- **CPU**: documented. Set `{"llamacpp": {"backend": "cpu"}}` in `config.json` on the `lemonade-config` volume. No device flags.
- **ROCm**: documented on Linux. Set `"backend": "rocm"` and pass `/dev/kfd` and `/dev/dri` with the `video` and `render` groups. UID 10001 must belong to the host groups owning those devices.
- **Vulkan**: not documented for the published image. The self-build Dockerfile installs `libvulkan1` and says it was tested with Vulkan.
- **CUDA**: not documented in Docker.
- **NPU**: not documented in Docker.

The [backends reference](https://lemonade-server.ai/docs/dev/backends-reference/) lists the NPU backends `flm` (Linux and Windows) and `ryzenai-llm` (Windows only) in native format only. Its only container-format rows are ROCm on `gfx1151`.

Models download from Hugging Face on `POST /api/v1/load` or on first use. Custom models get a `user.<name>` id ([models guide](https://lemonade-server.ai/docs/guide/app/models/)). How the built-in catalogue is curated is not documented.

## 3. Atlas facts

Verified at the snapshot:

- LiteLLM is locked and always on, and fronts every provider (`services/litellm/service.yml:49`, `:117`). A new engine sits behind it.
- Ollama offers CPU container, NVIDIA GPU container, host and `none` (`services/ollama/service.yml:53-61`). There is no AMD path.
- `POST /media/generate` (`services/backend/app/app/main.py:2872`) dispatches only to `fal` and `comfyui` (`:2644-2668`).
- `services/comfyui/models.yaml` holds 16 curated image models. `bootstrapper/tracks.yml` defines seven tracks.
- `git grep -i -E "rocm|xdna|ryzen|lemonade" -- services bootstrapper` returns nothing outside lock files.
- `vllm-metal` is the precedent for a host-accelerated engine: a virtual manifest with `managed-localhost` and `disabled`.

Overlap with existing services:

- **Ollama**: same chat and embedding role on CPU and NVIDIA. Lemonade adds ROCm, Vulkan and NPU.
- **ComfyUI**: Lemonade image generation overlaps the media gateway's `comfyui` provider.
- **TEI Reranker**: Lemonade reranking is not in its documented route table.
- **STT/TTS providers**: Lemonade's transcription and speech routes overlap Speaches, Parakeet and Chatterbox. Using them is a separate decision.

## 4. Variant verdicts

A desk study cannot support GO. NO-GO is used only where upstream documents rule a variant out.

| Variant | Verdict | Reason |
|---|---|---|
| `localhost` | DEFER | Host installs are documented, including the Linux `flm` NPU backend. Needs the named machine (#2319). |
| `container-cpu` | DEFER | Documented and runnable on any amd64 Docker host. It adds no AMD signal over Ollama CPU; arm64 hosts have no image. |
| `container-rocm` | DEFER | Documented with `/dev/kfd` and `/dev/dri`. Needs a ROCm GPU host. |
| `container-vulkan` | DEFER | Not documented for the published image. The self-build image ships Vulkan libraries. |
| `container-cuda` | DEFER | Not documented in Docker. It would duplicate Ollama's NVIDIA container; lowest priority. |
| `container-npu` | NO-GO | The backends reference lists the NPU backends in native format only. Linux NPU use goes through `localhost`. |

## 5. Integration surfaces

| Surface | Verdict | Reason |
|---|---|---|
| LiteLLM chat and completions | DEFER | OpenAI-compatible routes exist. The `/v1` versus `/api/v1` base path needs a live check. |
| LiteLLM embeddings | DEFER | Route documented; output dimensions must match the Weaviate and memory stores before use. |
| Backend media gateway (`POST /media/generate`) | DEFER | Needs a new `lemonade` provider branch and provenance fields comparable to `comfyui`. |
| Reranking | DEFER | Not in the documented route table. |
| STT, TTS and reranker source | DEFER | Out of scope here; a separate decision. |

## 6. Manifest design

The design #2319 prototypes on a scratch branch:

- **Category and folder**: `llm`, `services/lemonade/`, with a compose fragment for the container variants.
- **SOURCE**: `LEMONADE_SOURCE` with `disabled` (default), `localhost`, `container-cpu` and `container-rocm`. `container-vulkan` and `container-cuda` wait for upstream documentation or a measured need. No `container-npu`.
- **Tracks**: offered in `gen-ai-eng` and `all`, default `disabled` in every track.
- **Ports**: container port 13305, host port from the `llm` slot allocator, published on the profile's `host_bind_ip` (loopback). `LEMONADE_LOCALHOST_PORT` for the host source, which skips slot allocation.
- **Secrets**: `LEMONADE_API_KEY` generated at setup and held by LiteLLM. `LEMONADE_ADMIN_API_KEY` generated, never passed to a consumer container.
- **Volumes**: `lemonade-config` (`config.json`) and a model cache volume, both writable by UID 10001.
- **Image**: pinned by digest, recorded in the external-contract ledger. The image is amd64-only.
- **Health check**: `/live` in compose, if #2319 confirms the published image serves it.
- **Endpoint synthesis**: `LEMONADE_BASE_URL` for LiteLLM, from the service name or `host.docker.internal`. Blank when `disabled`.
- **Start order**: LiteLLM gets a `required: false` dependency. No existing service gains a required dependency.
- **`data_flow.calls`**: `litellm` → `lemonade`.
- **Kong**: no route. Clients reach models through LiteLLM.

Isolation rules:

- `disabled` leaves no container, no Kong route and no stale endpoint variable.
- No cloud credential or cloud routing leaves LiteLLM. Lemonade serves local models only.

Model allowlist:

- A curated `services/lemonade/models.yaml` lists Lemonade model ids with backend, size and licence, like `services/comfyui/models.yaml`.
- Only allowlisted models are pulled at start. `user.<name>` custom models stay a manual operator step.
- Update policy: a reviewed refresh with a ledger row, as for other pinned catalogues.

Wizard wording: "Lemonade Server (experimental): local models on an AMD ROCm GPU, or on CPU. For a Ryzen AI NPU, install Lemonade on the host and pick Host."

Follow-up gates for the implementation:

- manifest validation (`tools.validate_fragments`);
- `tests/test_env_assembler.py`;
- port allocation in `services/topology.py`;
- `python scripts/check-track-membership.py`;
- `tests/test_fragment_equivalence.py`;
- `tests/test_source_permutations.py`;
- `PYTHONPATH=bootstrapper python -m bootstrapper.docs.regen --all --check`.

## 7. Acceptance status

Missing machine: no AMD machine is named. The pass needs its model, operating system and accelerator (ROCm GPU, Vulkan GPU or Ryzen AI NPU). Checks 1 to 8 need only an amd64 Docker host.

| Check | Status | Missing prerequisite |
|---|---|---|
| 1. CPU container starts with the key set and a loopback publish; `/live` and the model list answer | Not run | A scratch-branch prototype ([#2319](https://github.com/thekaveh/atlas/issues/2319)) |
| 2. One chat and one embedding call | Not run | The prototype ([#2319](https://github.com/thekaveh/atlas/issues/2319)) |
| 3. One reranking call | Not run | The prototype ([#2319](https://github.com/thekaveh/atlas/issues/2319)) |
| 4. One image-generation call | Not run | The prototype ([#2319](https://github.com/thekaveh/atlas/issues/2319)) |
| 5. The regular key is rejected on `/internal/*`; no consumer holds the admin key | Not run | The prototype ([#2319](https://github.com/thekaveh/atlas/issues/2319)) |
| 6. One model routed through LiteLLM under a non-colliding alias | Not run | The prototype ([#2319](https://github.com/thekaveh/atlas/issues/2319)) |
| 7. `POST /media/generate` with provider `lemonade`, provenance compared with `comfyui` | Not run | A scratch Backend branch ([#2319](https://github.com/thekaveh/atlas/issues/2319)) |
| 8. `disabled` leaves no container, Kong route or stale endpoint | Not run | `tests/test_source_permutations.py` on the scratch branch ([#2319](https://github.com/thekaveh/atlas/issues/2319)) |
| 9. Each hardware variant measured against the CPU baseline | Not run | The named AMD machine ([#2319](https://github.com/thekaveh/atlas/issues/2319)) |

## 8. Recommendation

DEFER every variant except `container-npu`, which is NO-GO. Run #2319's CPU checks first on any amd64 Docker host. Run the hardware checks once the owner names an AMD machine. Prototype `container-rocm` and `localhost` first, because they carry the AMD value Ollama lacks.
