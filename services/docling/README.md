# 5.2.14. Docling (Document Processor engine)

Docling is the engine behind the **Document Processor** role, selected with
`DOC_PROCESSOR_SOURCE`. See [Document Processor](../doc-processor/README.md) for
setup, configuration and integration.

## 1. Engine quick reference

- **Image (GPU):** `pytorch/pytorch:2.13.0-cuda12.6-cudnn9-runtime` (digest-pinned; used as
  `BASE_IMAGE` in the GPU provider Dockerfile); the provider requirements keep
  `torch==2.13.0` and its matching `torchvision==0.28.0` patch pair.
- **Docling:** 2.142.0 in both provider locks (`provider/gpu/requirements-locked.txt`, `provider/localhost/uv.lock`). It is past the archive and table-span parser advisories CVE-2026-105747, CVE-2026-105749 and CVE-2026-105750, fixed in 2.131.0 (#1394).
- **License:** MIT (IBM)
- **Activation:** `DOC_PROCESSOR_SOURCE=docling-container-gpu` (or
  `docling-localhost` for host-installed Docling)
- **In-container port:** 8000
- **Host port:** `${DOC_PROCESSOR_PORT}` (computed from `BASE_PORT` by the
  bootstrapper)
- **Readiness:** `GET /health` starts configured converter construction off the
  API event loop and returns `503 starting` until it succeeds. Invalid pipeline
  or device configuration returns `503 unavailable`; health reports the
  converter only and does not claim lazily loaded model artifacts.

**Model cache volume.** The GPU provider downloads its layout and table models
into the `<project>-doc-gpu-cache` volume. The `<project>-doc-models` and
`<project>-doc-output` volumes are mounted but unused. They stay declared so
that cold cleanup still removes them on hosts that ran docling-gpu.

**JSON image references.** Uploaded Docling JSON keeps embedded images. Both
providers ignore filesystem paths, `file:` URIs and unsupported image schemes
before enrichment or export. Only `data:`, `http:` and `https:` references
remain. The log reports their discarded count without exposing paths. Images
from other input formats keep their existing handling.

**Image inputs.** PNG, JPEG and TIFF uploads use the same pipeline options as
PDF: per-request `use_ocr` and `table_mode`, `DOCLING_DEVICE`, and the
`DOCLING_ENABLE_FORMULAS` and `DOCLING_ENABLE_CODE_BLOCKS` toggles.
`services/docling/provider/tests/test_pipeline_real_converter.py` checks every
combination against the pinned Docling release. It needs a provider lock
installed, so the bootstrapper suite does not run it; it skips without Docling.
With `ATLAS_TEST_DOCLING_CONVERT=1` it also converts ordinary TIFFs (raw, LZW,
deflate and PackBits) end to end, which downloads Docling's layout and table
models.

**TIFF decoding.** Both provider locks pin Pillow 13.0.0, which fixes the TIFF
decoder advisories CVE-2026-112897, CVE-2026-112395 and CVE-2026-112404 that
uploaded images reach through `PIL.Image.open` (#1780). The floor is enforced
by `bootstrapper/tests/test_security_dependency_floors_contracts.py`. Whether decoded
pixels from the older decoder could reach Atlas outputs was never
established; with the fixed release that question no longer applies.

**Timeouts and fallback.**

- Backend and Celery extraction set their Docling client timeout to `DOCLING_INFERENCE_TIMEOUT_SECONDS` plus 30 s, capped at 3,600 s.
    `TIKA_TIMEOUT_SECONDS` does not apply.

- Backend `POST /documents/extract` routes long-tail formats straight to Tika.
  These include legacy Office (`.doc`, `.xls`, `.ppt`), `.epub`, mail, RTF,
  OpenDocument and archives. Atlas's Docling providers answer an unsupported
  format with 500, not 415.
- Celery RAG ingestion follows the profile's `parser_order`.
  It can try Tika after Docling fails.
- Kong's upstream read/write timeouts have a 3,630 s floor for Backend `api.localhost`.
    The direct `docling-api` route uses `DOCLING_INFERENCE_TIMEOUT_SECONDS` plus 30 s (930 s by default).
    Backend uses the larger of its floor and that Docling value plus another 30 s.
    Both values are capped at 2,147,483,646 ms.
    See [Kong proxy timeouts](../kong/README.md#42-proxy-timeouts).

- A Celery RAG ingestion has its own limits, `RAG_INGESTION_TASK_SOFT_TIME_LIMIT_SECONDS` and `RAG_INGESTION_TASK_TIME_LIMIT_SECONDS`. By default they are the larger of 3840 / 3900 s and the global Celery limits.

### 1.1. Adapter failure-status retention

The LightRAG adapter frees a failed job's slot once its files are removed, but keeps the `failure` status record until `DOCLING_ADAPTER_RESULT_TTL_SECONDS` (default 900) expires. Each `reserve` and `status` call scans the retained records. Median of 100 calls, measured on 2026-12-08 (Python 3.11, Apple Silicon, under load):

| Retained records | Occupied slots | Median `reserve` (ms) | Median `status` (ms) |
|---:|---:|---:|---:|
| 1,000 | 0 | 0.034 | 0.034 |
| 10,000 | 0 | 0.386 | 0.388 |
| 100,000 | 0 | 4.253 | 4.233 |

Decision: keep the current behavior. At 10,000 retained failures a `reserve` call takes about 0.4 ms, under the 5 ms threshold (#1792).

## 2. Capabilities & limitations

<a id="3-capabilities-limitations"></a>
<a id="3-capabilities--limitations"></a>

Support tier: **experimental** — Capability contract declared; no cited cold-start, workflow, or upgrade qualification run yet (evidence at `v0.1.0`).

| Capability | Status | Verification | Notes |
|---|---|---|---|
| Docling document conversion sources | partial | tested | Atlas provides an NVIDIA GPU container and an existing-host endpoint, but no CPU container or Atlas-managed native Docling lifecycle. |
| Structured extraction and bounded chunking | supported | tested | The provider converts documents once and renders structured markdown or JSON with validated OCR, table, formula, code, chunk-size, overlap, and total-chunk controls. |
| Authenticated bounded provider API | partial | tested | Atlas-managed Docling routes require a generated bearer token and enforce upload, admission, and inference deadlines by default, but AUTH_MODE=disabled is an explicit rollback. |
| Truthful model readiness | partial | tested | Health stays unavailable until converter construction succeeds, but it does not certify every lazily loaded model artifact needed by a later document. |
| LightRAG conversion bundle | supported | tested | An authenticated internal route renders the JSON and Markdown bundle consumed by the isolated asynchronous LightRAG compatibility adapter. |

## 3. Dependencies & Integrations

<a id="2-dependencies-integrations"></a>
<a id="2-dependencies--integrations"></a>

### 3.1. Current — Upstream (this service calls)

<a id="21-current-upstream-this-service-calls"></a>
<a id="21-current--upstream-this-service-calls"></a>

_No upstream calls._

### 3.2. Current — Downstream (services that call this)

<a id="22-current-downstream-services-that-call-this"></a>
<a id="22-current--downstream-services-that-call-this"></a>

| Service | Category | Status |
|---|---|---|
| kong | infra | current |
| docling-lightrag-adapter | media | optional: DOC_PROCESSOR_SOURCE=docling-container-gpu or docling-localhost |
| celery | agents | current |
| n8n | agents | current |
| backend | apps | current |
| jupyterhub | apps | current |

### 3.3. Architecture diagram

<a id="23-architecture-diagram"></a>

![docling architecture](./architecture.svg)

[Open the full-size diagram](./architecture.html) for a full-screen view.

### 3.4. Future — Missing pair integrations

<a id="24-future-missing-pair-integrations"></a>
<a id="24-future--missing-pair-integrations"></a>

_No high-confidence opportunities identified._

### 3.5. Future — Candidate new services

<a id="25-future-candidate-new-services"></a>
<a id="25-future--candidate-new-services"></a>

_No high-confidence opportunities identified._

### 3.6. Future — Unused features in this service

<a id="26-future-unused-features-in-this-service"></a>
<a id="26-future--unused-features-in-this-service"></a>

_No high-confidence opportunities identified._
