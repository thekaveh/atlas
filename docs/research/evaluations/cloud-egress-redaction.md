# Cloud-bound redaction: desk evaluation (#1214)

Status: prototype measured on a synthetic fixture, 2026-12-08. The prototype lives in `examples/redaction-eval/` and is not wired into Atlas. No dependency is added to any image. Desk snapshot: `develop` at `1dc548ea`, 2026-11-30.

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
| 1. Seeded identifiers redacted before a mock cloud endpoint receives the request | Run | `test_seeded_identifiers_never_reach_the_upstream` in `bootstrapper/tests/test_redaction_eval.py` |
| 2. False positives and misses measured on a versioned fixture | Run | `examples/redaction-eval/fixtures/v1.json`; results in section 6 |
| 3. Disabled and local-only workflows unchanged; logs hold no originals or maps | Run | `test_passthrough_mode_forwards_bytes_unchanged` and `test_logs_hold_counts_and_types_only` |

## 5. Answered questions

- **First path: LiteLLM.** It carries every cloud text route in `services/litellm/models.yaml`, and Weaviate's vectorizers route through it.
- **LightRAG default endpoint.** `resolve-role-keys.py:65-69` falls back to `https://api.openai.com/v1` only for a role with the `azure_openai` binding and no `AZURE_OPENAI_ENDPOINT`. Atlas defaults send LightRAG through `http://litellm:4000/v1` (`services/lightrag/service.yml:91-97`).

## 6. Measured results

Fixture `examples/redaction-eval/fixtures/v1.json`, version 1: 15 synthetic items with 16 expected spans (email, phone, API key, person), four of them clean text. A detection counts when it overlaps an expected span of the same type. Run on 2026-12-08.

| Type | Expected | Rules found | Rules false positives | Rules misses | Presidio found | Presidio false positives | Presidio misses |
|---|---:|---:|---:|---:|---:|---:|---:|
| API key | 4 | 4 | 0 | 0 | 0 | 0 | 4 |
| Email | 5 | 5 | 0 | 0 | 5 | 0 | 0 |
| Person | 3 | 0 | 0 | 3 | 3 | 1 | 0 |
| Phone | 4 | 4 | 1 | 0 | 4 | 0 | 0 |
| Other entity types | 0 | 0 | 0 | 0 | 0 | 12 | 0 |

- **Rules** (`python examples/redaction-eval/measure.py --engine rules`). It has no name recognizer, so all three names pass through. Its one false positive reads the release `2026.12.08` as a phone number.
- **Presidio** 2.2.365 with spaCy `en_core_web_lg` 3.8.0, a 400.7 MB model download (`uv run --no-project --with presidio-analyzer --with presidio-anonymizer python examples/redaction-eval/measure.py --engine presidio`). It has no API-key recognizer, so all four keys pass through.
- Presidio's other detections: 7 `URL` (mostly the domains inside email addresses), 2 `DATE_TIME`, 2 `LOCATION` and 1 `UK_NHS`, which is a US phone number. It also tagged the word "Token" as a person.

The engines fail in complementary ways. Rules miss names; Presidio misses keys and over-tags.

## 7. Paths outside coverage

The prototype covers only `messages[].content` on the LiteLLM chat path. These paths are outside it, and the adapter is not universal enforcement:

- direct provider calls that bypass LiteLLM;
- the fal media SDK (`fal_media_client.py`), which sends prompts and images directly;
- tool and function-call traffic, including arguments and tool results;
- images, audio and other non-text content;
- Backend plugins and consumer code that call providers themselves;
- the LightRAG `azure_openai` fallback above, when an operator selects it.

## 8. Recommendation

Do not enable either engine as is. If redaction is wanted on the LiteLLM cloud path, combine them: the rules adapter for keys, emails and phones, and Presidio limited to `PERSON`. On this fixture that misses nothing, and the only false positives are Presidio's one person tag and the rules adapter's one version string. Presidio needs a 400 MB model, so it stays out of default images and behind an opt-in. Wiring a redaction step into LiteLLM is the follow-up proposal on #1214 and needs a maintainer decision.
