# Cloud-bound redaction: desk evaluation (#1214)

Status: desk research only. Criteria 1 to 3 (a prototype and measurement on a versioned fixture) are not run. No dependency is added. Snapshot: `develop` at `1dc548ea`, 2026-11-30.

## 1. Question

Whether to add opt-in, inspectable redaction on the path that sends text to a cloud model, using Presidio or a smaller rules-based adapter, measured on synthetic text. The ticket asks for one named mediated text-egress path, not blanket coverage.

## 2. Egress inventory (verified at the snapshot)

| Path | Where | Carries text | Through LiteLLM | Disposition |
|---|---|---|---|---|
| LiteLLM cloud routes (`openrouter/*`, `openai/*`, `anthropic/*`) | `services/litellm/models.yaml` (9 cloud route entries) | Yes | Yes, it is the gateway | Candidate for the one mediated path |
| Weaviate `text2vec-openai` and `generative-openai` | `services/weaviate/compose.yml` lines 53 to 73, which state that they route through LiteLLM | Yes, for embedding and generation | Yes | Covered by the same path |
| fal media SDK | `services/backend/app/app/fal_media_client.py:279` (`import fal_client`), keyed by `FAL_API_KEY` | Prompts and images | No | Direct egress, outside the path |
| LightRAG role-key resolver | `services/lightrag/init/scripts/resolve-role-keys.py:68` defaults to `https://api.openai.com/v1` when `AZURE_OPENAI_ENDPOINT` is unset | Unknown | Not established | Verify before scoping |
| Cloud provider keys | `services/cloud-providers/service.yml` (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`) | Keys only | Not applicable | Not a text path |

The local-service clients (n8n, ComfyUI) also use `httpx`. They are not cloud egress, so they are not listed.

## 3. Options

- **Presidio.** The supported-entities page lists the predefined recognizers and documents custom recognizers (`microsoft.github.io/presidio/supported_entities`). The analyzer and the anonymizer are separate components. The anonymizer applies removal, redaction, hashing or encryption (Presidio FAQ). A Microsoft Q&A thread reports an entity that appears in the supported list but does not detect in one user's setup, so detection has to be measured rather than assumed. It needs a language model, so it stays out of default images.
- **Rules-based adapter.** Regex recognizers for emails, phone numbers and key formats. Smaller and dependency-free. Recall on names and free text is unknown and is not measured here.
- **Choice.** Measure both on the same synthetic fixture before choosing. Neither is recommended on the desk evidence alone.

## 4. Acceptance status

| Criterion | Status | What is needed |
|---|---|---|
| 1. Seeded identifiers redacted before a mock cloud endpoint receives the request | Not run | A prototype on the chosen path, with a mock endpoint |
| 2. False positives and misses measured on a versioned fixture | Not run | A synthetic fixture under version control |
| 3. Disabled and local-only workflows unchanged; logs hold no originals or maps | Not run | A prototype and a log check |

## 5. What is needed

- **Owner confirmation** that LiteLLM is the first named path. The issue says to begin with one path, and this document reads that as LiteLLM, because it carries every cloud text route found in the manifests and code at the snapshot. The LightRAG default endpoint (below) is the one exception still to be verified.
- **Verification** of the LightRAG default endpoint: whether it is called at runtime.
- **A measurement run** on a synthetic fixture. It needs no live stack and can run against a mock endpoint.

## 6. Recommendation

No decision. Confirm the path and resolve the LightRAG default first. Then build the fixture and measure both options.
