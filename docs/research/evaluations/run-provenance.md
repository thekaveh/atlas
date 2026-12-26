# Run provenance: desk evaluation (#1065)

Status: decision recorded, go (2026-12-08). Criteria 1 and 2 are met from source; section 8 holds the prototype (#2294). No Backend schema is written here. Snapshot: `develop` at `1dc548ea`, 2026-11-30; section 5 re-read at `integrate/queue-2026-12-08` `b1b685db`.

## 1. Question

Should Atlas add a shared, versioned run record that links workload runs to their configuration, models and artifacts. The decision must rest on two independent consumers that the existing contracts cannot serve.

## 2. Source references

The ticket's references are checked against the snapshot:

- `rag_ingestion/models.py:69` is the Weaviate payload builder. The run record is `IngestionRecord` at `rag_ingestion/models.py:155`.
- `main.py:1670` is a research response model. The media envelope is `MediaOperationResponse` at `main.py:2067`.
- `observability.py:18` is `_create_tracer_provider`, which matches the ticket.

## 3. Field mapping (criterion 1)

Source of each side: `IngestionRecord` (`rag_ingestion/models.py:155`) and `MediaOperationResponse` (`main.py:2067`). The media store identity fields come from `media_operation_store.py`.

| Concept | RAG ingestion | Media operation | Overlap |
|---|---|---|---|
| Run identifier | `id`, `dispatch_job_id` | `operation_id` | Different names |
| Consumer | `consumer` | `consumer` (store identity only, not in the response model) | Both |
| Project | not on the record | `project` (store identity only) | Media only |
| Configuration | `profile`, `revision`, `profile_snapshot` | none; `provider`, `model`, `modality` are the nearest | Different shapes |
| Input hash | `content_digest`; `idempotency_key` (SHA-256 over consumer, profile, revision, corpus JSON, corpus fingerprint and, when set, the embedding model) | none in the envelope; the request `idempotency_key` is hashed for dedup only (`main.py:4719`) | Ingestion only |
| Model and provider version | embedding model enters the idempotency hash only, not a stored field | `provider` and `model` stored | Media as a field |
| Dataset | `corpus` (dict) | none | Ingestion only |
| Artifacts | none on the record; vectors go to Weaviate with `content`, `source`, `profile`, `chunkIndex` | `artifacts` (provider-defined dicts), `artifact_url` | Different |
| Artifact checksum | none | none | Missing in both |
| License | none | `license` | Media only |
| Free-form provenance | `profile_snapshot` | `provenance` (dict) | Different shapes |
| Cost | none | `cost_usd` | Media only |
| Timestamps | `created_at`, `updated_at` | none in the response model | Ingestion only |
| Trace identifier | not persisted | not persisted | Missing in both |

Trace identifiers exist only in the OpenTelemetry path. The exporter is set up in `observability.py` when `ATLAS_OTEL_ENABLED` and `OTEL_EXPORTER_OTLP_ENDPOINT` are set. Neither subsystem writes a trace id to its record.

## 4. What the mapping shows

- The ingestion idempotency key already hashes inputs and the embedding model. A shared record would duplicate it unless it reuses that value. The ticket's "input and configuration hashes" gap is therefore narrower for ingestion than for media.
- Media artifacts have no checksum field. The ticket's "artifact checksums" requirement is a real gap in that subsystem.
- No record carries a trace identifier. The ticket asks the prototype to reuse the existing trace id. That id is not stored today, so the prototype would have to add a field, not reuse one.

## 5. Acceptance status

| Criterion | Status | Evidence |
|---|---|---|
| 1. Field mapping | Met | Section 3 |
| 2. Two consumers each document a reproduction task the contracts cannot serve | Met | Tasks R and M below. The owner counted RAG ingestion and media operations as the two consumers on 2026-12-04. |

Criteria 3 to 6 (prototype record, identifier reuse, secrets, content capture) move to #2294.

### 5.1. Task R (RAG ingestion)

- **Scenario.** From one finished ingestion, find the embedding model, the per-file corpus digests and the trace of the run.
- **Read.** `GET /api/rag/ingestions/{ingestion_id}` (`main.py:1616` at `b1b685db`) returns `RagIngestionRecordResponse` (`rag_ingestion/models.py:280`), a copy of `IngestionRecord` (`models.py:155`).
- **Response keys.** `id`, `consumer`, `profile`, `revision`, `idempotency_key`, `status`, `phases`, `counts`, `errors`, `content_digest`, `profile_snapshot`, `corpus`, `created_at`, `updated_at`, `cancel_requested`, `dispatch_state`, `dispatch_job_id`.
- **Missing.** No `embedding_model` field: `grep -n embedding_model rag_ingestion/models.py` matches only lines 27 and 40, inside the idempotency-key function, so the model is hashed, not stored. No per-file digest: `content_digest` is the first 16 characters of one corpus fingerprint (`rag_ingestion/service.py:242`). No trace identifier.

### 5.2. Task M (media)

- **Scenario.** From one operation id, prove that the stored artifact is the one the provider returned, and name the provider version.
- **Read.** `GET /media/operations/{operation_id}` (`main.py:3692`) returns `MediaOperationResponse` (`main.py:2087`).
- **Response keys.** `operation_id`, `status`, `provider`, `model`, `modality`, `operation_url`, `artifact_url`, `artifacts`, `cost_usd`, `license`, `provenance`, `raw`. `provenance` holds `provider_request_id`, `modality` and `cost_basis` (`fal_media_client.py:667-674`, `comfyui_media_client.py:905-909`).
- **Missing.** No artifact checksum: `grep -n "sha256\|checksum" main.py` finds the memory-consolidation token (`main.py:4739`) and the `/version` plugin-lock hash, neither a media checksum. No provider or model version beyond the `model` name.

## 6. Recommendation

Go. The rule: a task counts only if it is a concrete scenario a user would run, and the document shows a field missing from a response the existing contract returns. Two counting tasks mean go.

- Task R counts: the ingestion record lacks the embedding model, per-file digests and a trace id.
- Task M counts: the media envelope lacks an artifact checksum and a provider version.

Follow-up: #2294 builds the prototype record and repeats both tasks against it.

## 7. Verification

- Field names and line numbers were read from the snapshot with grep.
- Section 8 was built from a live run (2026-12-26).

## 8. Prototype

Live run on 2026-12-26 at `develop` `ffa8278b`: a fresh stack on macOS arm64 with Weaviate, host Ollama, the CPU ComfyUI container and Tempo. The records below were assembled by hand from the API responses and the sources in section 8.2. Atlas does not write them.

### 8.1. Record rules

- `schema_version` is `1`. `run_id` is the existing `IngestionRecord.id` or `operation_id`.
- `trace_id` is the OpenTelemetry trace id of the submit request. No new identifier is made.
- Each value has a `kind`: `hash`, `reference`, `content` or `missing`.
- `content` is `null` unless a user turns content capture on. Prompts, documents and credentials are content.
- A field that a source does not supply stays in the record as `missing`, with the reason.

### 8.2. Sources beyond the API responses

| Field | Source in this run |
|---|---|
| `trace_id` | The `traceparent` header of the submit request. Tempo returned 16 spans for the ingestion and 5 for the image. |
| Input hashes | SHA-256 of the two corpus files. |
| Embedding model digest and version | Ollama `/api/tags` and `/api/version`. |
| Checkpoint digest | `services/comfyui/models.yaml`. It is the catalog value, not a new hash of the file. |
| ComfyUI version | `/system_stats` and the Git commit in the container. |
| Image checksum | SHA-256 of the bytes from the artifact route. |

### 8.3. Sample: RAG ingestion

```json
{
  "schema_version": 1,
  "run_id": "b71dabc5-5305-4b7f-a4c4-4d3b69bc873e",
  "subsystem": "rag_ingestion",
  "status": "completed",
  "created_at": "2026-12-26T11:21:10.367456+00:00",
  "trace_id": {
    "kind": "reference",
    "value": "1fd1b48ce7a7e8f91342ff4ba97a7f5e"
  },
  "configuration": {
    "profile": {
      "kind": "reference",
      "value": "prov-demo"
    },
    "revision": {
      "kind": "hash",
      "value": "1019fac64931515e"
    }
  },
  "inputs": [
    {
      "name": "a.md",
      "sha256": {
        "kind": "hash",
        "value": "bc3703a743ddfd3d2cfd8ff67ed33d69ef24f99669d9ee93192c1d1b72cd6334"
      }
    },
    {
      "name": "b.md",
      "sha256": {
        "kind": "hash",
        "value": "17af5a4da5242b658da2df2fd98d6a4f2f8ed0bef2f2ac5048e8ed0638a32025"
      }
    }
  ],
  "input_key": {
    "kind": "hash",
    "value": "321f9b062c2b6576080f068ba16cb06372ab71b3ef858ddcd7adb68b274f1513"
  },
  "models": [
    {
      "role": "embedding",
      "name": {
        "kind": "reference",
        "value": "ollama/nomic-embed-text"
      },
      "digest": {
        "kind": "hash",
        "value": "0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f"
      },
      "provider_version": {
        "kind": "reference",
        "value": "ollama 0.40.26"
      }
    }
  ],
  "artifacts": [
    {
      "kind": "weaviate_objects",
      "count": 2,
      "location": {
        "kind": "reference",
        "value": "collection prefix Prov"
      },
      "sha256": {
        "kind": "missing",
        "reason": "vectors are not hashed",
        "expected_from": "Backend"
      }
    }
  ],
  "content": null
}
```

### 8.4. Sample: media operation

```json
{
  "schema_version": 1,
  "run_id": "17e42b9d-2cb2-4b41-803e-3d1606e2b1cd",
  "subsystem": "media",
  "status": "succeeded",
  "created_at": {
    "kind": "missing",
    "reason": "the response has no timestamp",
    "expected_from": "MediaOperationResponse"
  },
  "trace_id": {
    "kind": "reference",
    "value": "63068a3a427038834691b1b1d6658123"
  },
  "configuration": {
    "modality": {
      "kind": "reference",
      "value": "image"
    },
    "request_sha256": {
      "kind": "missing",
      "reason": "the hash is used for deduplication only and is not returned",
      "expected_from": "Backend"
    }
  },
  "inputs": [],
  "input_key": {
    "kind": "missing",
    "reason": "no idempotency key was sent",
    "expected_from": "Backend"
  },
  "models": [
    {
      "role": "image",
      "name": {
        "kind": "reference",
        "value": "v1-5-pruned-emaonly.safetensors"
      },
      "digest": {
        "kind": "hash",
        "value": "6ce0161689b3853acaa03779ec93eafe75a02f4ced659bee03f50797806fa2fa"
      },
      "provider_version": {
        "kind": "reference",
        "value": "ComfyUI v0.2.7, commit 696672905fd1"
      }
    }
  ],
  "artifacts": [
    {
      "kind": "image/png",
      "bytes": 111014,
      "location": {
        "kind": "reference",
        "value": "/media/operations/17e42b9d-2cb2-4b41-803e-3d1606e2b1cd/artifacts/0"
      },
      "sha256": {
        "kind": "hash",
        "value": "47d11f5ba325c6a68c67446d238dffb84f69d37ef09a413e662402efa7b66305"
      }
    }
  ],
  "license": {
    "kind": "reference",
    "value": "local/self-hosted"
  },
  "cost_usd": 0.0,
  "content": null
}
```

### 8.5. Repeat runs

The same profile was submitted again with no change. Atlas returned the first job, so no second record exists. To force a real repeat, one file was changed, ingested, and restored. The next job had the bytes of the first one.

| Ingestion field | First and repeated run | Reason |
|---|---|---|
| `run_id`, `trace_id` | differ | New job and new request. |
| `created_at`, and `started_at`, `ended_at` and `duration_ms` per phase | differ | Clock and load. The embed phase took 858 ms and then 43 ms, because LiteLLM caches embeddings. |
| `revision`, `input_key`, `content_digest`, all counts | same | Same profile and same bytes. |

The image request was sent twice with seed 7, 2 steps and 256 x 256 pixels.

| Media field | First and repeated run | Reason |
|---|---|---|
| `run_id`, `trace_id`, artifact file name | differ | New operation. |
| Artifact `sha256` | same | Same seed, model, software and CPU. Another device can give other bytes. |

Missing provenance after both repeats: the vectors have no checksum, the media response has no timestamp, and it does not return the seed or the steps. Without a seed in the request, a repeat cannot give the same image.

### 8.6. Gaps stay visible

A reader compares `schema_version` first. When it is not known, the reader shows the record as unread and does not guess. A version that changed between two runs appears as follows:

```json
{"provider_version": {"kind": "missing", "reason": "version mismatch: recorded ollama 0.40.26, running 0.41.0", "expected_from": "ollama"}}
```

This last sample is constructed. The `missing` fields in section 8.4 are real.

### 8.7. Retention, ownership and cost

- **Lifetime.** A record lives as long as its run record. Both default to 604800 s (7 days), set by `RAG_INGESTION_TTL_SECONDS` and `MEDIA_OPERATION_TTL_SECONDS`.
- **Deletion.** Expiry deletes the record. Only an operator may delete one earlier. Consumers cannot.
- **Artifacts.** Deleting a record does not delete vectors or images. They follow the rules of Weaviate and ComfyUI. A hash can therefore outlive the file it describes.
- **Migrations.** The Backend maintainers own `schema_version`. A new version adds a reader for the old one, or waits until the old records expire.
- **Cost per run.** The samples take 1188 and 1237 bytes as compact JSON. The current Redis records take 3176 and 1384 bytes.

### 8.8. Result

Go, with one bounded follow-up in the Backend: add `trace_id` to both records, `embedding_model` and per-file SHA-256 to the ingestion record, and `created_at`, artifact `sha256`, seed and steps to the media response. A separate record store is not needed, because every other field is already in one of the two records. The Backend has these fields since #2465.
