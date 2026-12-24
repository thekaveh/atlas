#!/bin/sh
# shellcheck shell=bash
# init-hermes.sh — render /opt/data/config.yaml (and supporting files)
# from environment, then exit. Runs before the hermes service starts
# (see services/hermes/compose.yml depends_on).
#
# Idempotent: re-running overwrites the GENERATED files but leaves
# user-edited files (sessions/, memories/MEMORY.md, etc.) intact.
#
# Four responsibilities:
#   1. Ensure /opt/data exists and is owned by HERMES_UID:HERMES_GID
#      (the hermes container runs as that user).
#   2. Render /opt/data/config.yaml from /templates/config.yaml.tmpl
#      via envsubst, surgically dropping provider blocks whose
#      *_INTERNAL_URL is empty (i.e. the underlying stack service is
#      disabled).
#   3. Install a companion skill at skills/creative/atlas-comfyui-host/SKILL.md
#      naming COMFYUI_INTERNAL_URL, because the bundled comfyui skill
#      defaults to 127.0.0.1:8188.
#   4. Register HERMES_LITELLM_API_KEY with LiteLLM as a virtual key limited
#      to the models Hermes offers (#1377). The agent never receives the
#      master key; only this init container holds it.
#
# Exits non-zero on any unexpected condition so docker compose surfaces
# the failure instead of letting hermes start with a broken config.

# ─── Bootstrap ─────────────────────────────────────────────────────
# Required tools are baked into the service-owned init image. The script
# re-execs under bash because the remainder uses indirect expansion,
# ``[[ ... ]]``, and pipefail.
#
# The HERMES_INIT_BOOTSTRAPPED sentinel prevents an infinite re-exec
# loop if for some reason bash itself triggers a re-read of this script.
set -eu
if [ "${HERMES_INIT_BOOTSTRAPPED:-0}" != "1" ]; then
  HERMES_INIT_BOOTSTRAPPED=1
  export HERMES_INIT_BOOTSTRAPPED
  exec bash -- "$0" "$@"
fi

# ─── Bash body ─────────────────────────────────────────────────────
# Re-executed under bash from here on; pipefail and bash-only features
# (indirect expansion, [[ ]]) become available.
set -euo pipefail

DATA_DIR=/opt/data
CONFIG_OUT="${DATA_DIR}/config.yaml"
SKILLS_DIR="${DATA_DIR}/skills"
TEMPLATE_DIR=/templates

HERMES_UID="${HERMES_UID:-10000}"
HERMES_GID="${HERMES_GID:-10000}"

log() { printf '[hermes-init] %s\n' "$*"; }

log "starting"
log "  DATA_DIR=${DATA_DIR}"
log "  CONFIG_OUT=${CONFIG_OUT}"
log "  HERMES_UID:HERMES_GID=${HERMES_UID}:${HERMES_GID}"

mkdir -p "${DATA_DIR}" "${SKILLS_DIR}"

# ─── render config.yaml ────────────────────────────────────────────
# envsubst replaces ${VAR}; the template references only the env vars
# we explicitly export below so unrelated env vars (LITELLM_MASTER_KEY
# etc.) don't accidentally land in config.yaml in plain text via
# stray ${...} occurrences.

# Defaults so envsubst never emits a literal "/v1" with no host.
export HERMES_DEFAULT_MODEL="${HERMES_DEFAULT_MODEL:-}"
export HERMES_CONTEXT_LENGTH="${HERMES_CONTEXT_LENGTH:-65536}"
export LITELLM_MASTER_KEY="${LITELLM_MASTER_KEY:-}"
export HERMES_LITELLM_API_KEY="${HERMES_LITELLM_API_KEY:-}"

# Both keys are required: the master key registers the scoped key, and the
# scoped key is what config.yaml carries. Refuse to start rather than fall
# back to the master key.
if [[ -z "${HERMES_LITELLM_API_KEY}" || -z "${LITELLM_MASTER_KEY}" ]]; then
  log "✖ HERMES_LITELLM_API_KEY or LITELLM_MASTER_KEY is empty; run ./start.sh to generate the keys"
  exit 1
fi

# ─── auto-pick HERMES_DEFAULT_MODEL when blank ─────────────────────
# Hermes is single-default-model: it cannot dispatch a request unless
# config.yaml's ``model.default`` resolves to a real LiteLLM model.
# Leaving HERMES_DEFAULT_MODEL blank means the rendered config carries
# ``default: null``, every Hermes request 500s, and Open WebUI's
# ``hermes-agent`` proxy route (which goes LiteLLM → Hermes) returns
# errors — looks identical to "Hermes can't see any models".
#
# When the operator hasn't pinned a value, query the LiteLLM gateway's
# /v1/models endpoint and pick the first name from a curated priority
# list. The list is ordered: best local-runtime model first (cheapest,
# privacy-friendly), then big-context cloud fallbacks. Models not
# enabled in the gateway today are silently skipped — there's always
# at least one match because the wizard refuses to start if every
# provider is disabled.
#
# curl and jq are baked into the init image (init/Dockerfile).
#
# We always query /v1/models once here — the result is used for BOTH
# the HERMES_DEFAULT_MODEL auto-pick (when blank) AND the filtered
# provider-picker list rendered below. Querying unconditionally keeps
# the two flows in sync; previously the second flow received an empty
# catalog whenever the operator pinned HERMES_DEFAULT_MODEL.
litellm_url="${LITELLM_BASE_URL:-http://litellm:4000}"
# GET a LiteLLM path with the master key on curl's stdin (--header @-), never on its
# argv, where `ps` / `docker top` would show it (#1381).
litellm_get() {
  printf 'Authorization: Bearer %s\n' "${LITELLM_MASTER_KEY}" \
    | curl -fsS --max-time 15 --header @- "${litellm_url}$1"
}
log "querying LiteLLM /v1/models"
models_json=$(litellm_get "/v1/models" 2>/dev/null || true)
if [[ -n "${models_json}" ]]; then
  available_ids=$(printf '%s' "${models_json}" \
    | jq -r '.data[]?.id' 2>/dev/null || true)
else
  available_ids=""
  log "⚠ LiteLLM /v1/models returned empty — picker list will be empty"
fi

if [[ -z "${HERMES_DEFAULT_MODEL}" ]]; then
  log "HERMES_DEFAULT_MODEL is unset — picking from the LiteLLM catalog"
  if [[ -n "${available_ids}" ]]; then
    # Priority order — pick the first one that's actually published.
    # Ollama qwen3.8 is the curated default (services/ollama/models.yaml)
    # and clears the 64K floor at 256K. Cloud fallbacks listed by
    # decreasing context window.
    #
    # NOTE: this literal is NOT derived from the catalog. If the curated
    # default is renamed and this is not updated, the loop simply falls
    # through to the next candidate — a CLOUD model — silently changing
    # cost and locality with no error. Keep the two in step.
    for candidate in \
        "ollama/qwen3.8:latest" \
        "claude-sonnet-4-6" \
        "claude-opus-4-7" \
        "gpt-5" \
        "gpt-5-codex" \
        "gpt-5-mini"; do
      if printf '%s\n' "${available_ids}" | grep -Fqx "${candidate}"; then
        HERMES_DEFAULT_MODEL="${candidate}"
        log "  auto-selected ${candidate} from LiteLLM model_list"
        break
      fi
    done
    # If nothing on the priority list matched, fall back to the first
    # CHAT model the gateway exposes. Exclude: hermes-agent (Hermes routing
    # to itself = recursive loop), lightrag (also self-loops), and any
    # embedding model — /v1/models lists embeddings (e.g. ollama/nomic-embed-text)
    # ahead of synthesized chat models, so a naive head -n1 could pick an
    # embeddings-only route and 500 every Hermes request. Mirrors the LightRAG
    # resolver's filter (services/lightrag/init/scripts/resolve-models.py).
    if [[ -z "${HERMES_DEFAULT_MODEL}" ]]; then
      # `|| true`: when the filter chain empties (e.g. an Ollama-only stack with
      # just an embedding model pulled), a grep exits 1 and `set -o pipefail`
      # would abort the whole init container instead of falling through to the
      # graceful "set HERMES_DEFAULT_MODEL" warning below.
      # Name patterns miss embedders like bge-m3 and rerank/image routes, so
      # also drop every id whose LiteLLM model_info.mode is not "chat".
      non_chat_ids=$(litellm_get "/model/info" 2>/dev/null \
        | jq -r '.data[]? | select((.model_info.mode // "chat") != "chat") | .model_name' 2>/dev/null || true)
      HERMES_DEFAULT_MODEL=$(printf '%s\n' "${available_ids}" \
        | NON_CHAT_IDS="${non_chat_ids}" awk 'BEGIN { n = split(ENVIRON["NON_CHAT_IDS"], a, "\n"); for (i = 1; i <= n; i++) if (a[i] != "") skip[a[i]] = 1 } !($0 in skip)' \
        | grep -vx "hermes-agent" | grep -vx "lightrag" | grep -ivE 'embed' | head -n1 || true)
      if [[ -n "${HERMES_DEFAULT_MODEL}" ]]; then
        log "  auto-selected ${HERMES_DEFAULT_MODEL} (first non-hermes chat model)"
      fi
    fi
  fi
  if [[ -z "${HERMES_DEFAULT_MODEL}" ]]; then
    # FAIL, per this file's header contract: "Exits non-zero on any unexpected
    # condition so docker compose surfaces the failure instead of letting
    # hermes start with a broken config."
    #
    # Warning-and-continuing produced exactly the state the contract exists to
    # prevent, and the comment above already spells it out: `default: null`
    # means every Hermes request 500s and Open WebUI's `hermes-agent` route
    # returns errors. Worse, hermes's own healthcheck hits `/v1/models` and
    # passes regardless, so the container reports HEALTHY while nothing works —
    # indistinguishable from "Hermes can't see any models".
    #
    # Contained: nothing declares a `depends_on` for `hermes`, so this blocks
    # only hermes itself and the rest of the stack comes up normally.
    log "✖ could not resolve a default model for Hermes."
    log "  Hermes is single-default-model: without one, every request returns 500"
    log "  while the container still reports healthy."
    log "  LiteLLM catalog seen: ${available_ids:-<empty>}"
    log "  Fix: set HERMES_DEFAULT_MODEL in .env to a chat model LiteLLM serves,"
    log "       or make one available (a stack with only an embedding model"
    log "       pulled has no chat model to select)."
    exit 1
  fi
  export HERMES_DEFAULT_MODEL
fi
export TTS_INTERNAL_URL="${TTS_INTERNAL_URL:-}"
export TTS_INTERNAL_MODEL="${TTS_INTERNAL_MODEL:-tts-1-hd}"
export TTS_INTERNAL_VOICE="${TTS_INTERNAL_VOICE:-alloy}"
export STT_INTERNAL_URL="${STT_INTERNAL_URL:-}"
export STT_INTERNAL_API_KEY="${STT_INTERNAL_API_KEY:-not-required}"
export COMFYUI_INTERNAL_URL="${COMFYUI_INTERNAL_URL:-}"
export SEARXNG_INTERNAL_URL="${SEARXNG_INTERNAL_URL:-}"
export LIGHTRAG_INTERNAL_URL="${LIGHTRAG_INTERNAL_URL:-}"
export LIGHTRAG_API_KEY="${LIGHTRAG_API_KEY:-}"

# ─── compose providers.litellm.models list ────────────────────────
# Hermes's provider picker lists every model returned by
# /v1/models. Two cleanups are needed against the raw LiteLLM
# catalog before it hits the picker:
#
#   1. Drop ``hermes-agent``. LiteLLM advertises Hermes itself as
#      a model so OTHER consumers (Open WebUI, n8n, backend,
#      jupyterhub) can chat with Hermes via the gateway. Inside
#      the Hermes UI it's a recursive loop — Hermes → LiteLLM →
#      Hermes — and just confuses the picker.
#
#   2. Dedupe ``ollama/X`` vs bare ``X`` pairs. LiteLLM emits both
#      as a convenience for callers that hard-code one form or the
#      other; in the Hermes picker they look like the same model
#      listed twice. We keep the prefixed form (canonical) and drop
#      the bare alias ONLY when its ``ollama/``-prefixed twin exists —
#      other prefixed lookalikes (``openrouter/openai/gpt-5`` vs the
#      direct-API ``gpt-5``) are different upstreams, not aliases,
#      and both stay.
#
# We then pin this filtered list via ``discover_models: false`` +
# ``models: [...]`` in providers.litellm. Tradeoff: new models pulled
# AFTER the stack is running (via ``ollama pull`` or wizard updates)
# don't appear until the next ./start.sh. Acceptable since the wizard
# and litellm-init always run at boot.
LITELLM_MODELS_LIST="[]"
if [[ -n "${models_json:-}" ]]; then
  filtered=$(printf '%s' "$models_json" | jq -r '
    .data | map(.id) as $all
    | $all
    | map(
        select(. != "hermes-agent")
        | . as $current
        | select(
            (contains("/"))
            or
            # Only the ollama dual-alias counts as a twin of a bare id.
            # The old endswith("/"+id) check also matched OpenRouter
            # forms (openrouter/openai/gpt-5 vs gpt-5) and silently
            # dropped the DIRECT-API entry — a different upstream with
            # different keys/billing, not an alias.
            (($all | any(. == ("ollama/" + $current))) | not)
          )
      )
    | .[]
  ' 2>/dev/null || true)
  if [[ -n "$filtered" ]]; then
    # Flow-style YAML list (also valid JSON) so envsubst on one line works.
    LITELLM_MODELS_LIST="["
    first=1
    while IFS= read -r m; do
      [[ -z "$m" ]] && continue
      if [[ $first -eq 1 ]]; then
        LITELLM_MODELS_LIST+="\"$m\""
        first=0
      else
        LITELLM_MODELS_LIST+=", \"$m\""
      fi
    done <<< "$filtered"
    LITELLM_MODELS_LIST+="]"
    log "  filtered LiteLLM models for picker: ${LITELLM_MODELS_LIST}"
  fi
fi
export LITELLM_MODELS_LIST

# ─── scoped LiteLLM key (#1377) ────────────────────────────────────
# Hermes's agent holds HERMES_LITELLM_API_KEY, a LiteLLM virtual key limited
# to the models of the catalog above, instead of the master key. Registration
# follows the update-then-generate pattern of
# services/weaviate/init/scripts/init-weaviate.sh. The key travels in a
# request body file and the master key on curl's stdin, never in argv
# (#1381). A failure stops the start; it never falls back to the master key.
litellm_post() {
  local path=$1 body=$2 body_file rc=0
  body_file=$(mktemp)
  printf '%s' "$body" > "$body_file"
  printf 'Authorization: Bearer %s\n' "${LITELLM_MASTER_KEY}" \
    | curl -fsS --max-time 30 --header @- --header 'Content-Type: application/json' \
        --data-binary "@${body_file}" -o /dev/null "${litellm_url}${path}" || rc=$?
  rm -f "$body_file"
  return "$rc"
}

register_scoped_key() {
  # Serializer failures return jq's own status. set -e does not apply inside a
  # function called with ||, so each assignment checks its status explicitly.
  local scope=$1 update generate
  update=$(jq -cn --argjson models "$scope" '{key: $ENV.HERMES_LITELLM_API_KEY, models: $models}') || return $?
  if litellm_post /key/update "$update"; then
    log "refreshed Hermes's LiteLLM key (scoped to ${scope})"
    return 0
  fi
  litellm_post /key/delete '{"key_aliases":["atlas-hermes"]}' || true
  generate=$(jq -cn --argjson models "$scope" \
    '{key: $ENV.HERMES_LITELLM_API_KEY, key_alias: "atlas-hermes", models: $models}') || return $?
  if litellm_post /key/generate "$generate"; then
    log "registered Hermes's LiteLLM key (scoped to ${scope})"
    return 0
  fi
  log "✖ could not register Hermes's LiteLLM key with LiteLLM; Hermes needs it to call models"
  return 1
}

# Scope = every catalog model except Hermes itself, plus the default model. Do
# not use the picker's list: it drops the bare twin of `ollama/X`, and the bare
# name is what Hermes sends, because it strips the `ollama/` prefix. A key
# without the bare names made every local chat fail with a 401 (#2190). An
# empty scope would mean "all models" to LiteLLM, so the default model
# guarantees a non-empty list.
scope_models=$(printf '%s\n%s\n%s\n' "${available_ids}" "${HERMES_DEFAULT_MODEL}" "${HERMES_DEFAULT_MODEL#ollama/}" \
  | jq -Rsc 'split("\n") | map(select(length > 0 and . != "hermes-agent")) | unique')
register_scoped_key "$scope_models" || exit $?

# Encode YAML credential scalars without placing keys in command arguments.
HERMES_LITELLM_API_KEY_YAML=$(jq -cn '$ENV.HERMES_LITELLM_API_KEY')
STT_INTERNAL_API_KEY_YAML=$(jq -cn '$ENV.STT_INTERNAL_API_KEY')
export HERMES_LITELLM_API_KEY_YAML STT_INTERNAL_API_KEY_YAML

# Build the variable list explicitly so envsubst only touches the
# ones we know about.
# shellcheck disable=SC2016
VARS='${HERMES_DEFAULT_MODEL} ${HERMES_CONTEXT_LENGTH} ${HERMES_LITELLM_API_KEY_YAML}
${LITELLM_MODELS_LIST}
${TTS_INTERNAL_URL} ${TTS_INTERNAL_MODEL} ${TTS_INTERNAL_VOICE}
${STT_INTERNAL_URL} ${STT_INTERNAL_API_KEY_YAML}'

if [[ ! -f "${TEMPLATE_DIR}/config.yaml.tmpl" ]]; then
  log "❌ template ${TEMPLATE_DIR}/config.yaml.tmpl is missing — check the bind mount"
  exit 1
fi

rendered=$(envsubst "$VARS" < "${TEMPLATE_DIR}/config.yaml.tmpl")

# Strip provider blocks whose URL came out empty. The template uses
# sentinel comment lines `# BEGIN-TTS / # END-TTS` etc. so we can
# safely delete a multi-line block when its URL didn't resolve.
strip_block() {
  local tag="$1" url_var="$2"
  if [[ -z "${!url_var:-}" ]]; then
    rendered=$(printf '%s\n' "$rendered" \
      | awk -v t="$tag" '
          $0 ~ "# BEGIN-"t"$" {skip=1; next}
          $0 ~ "# END-"t"$"   {skip=0; next}
          !skip {print}
        ')
    log "  dropped ${tag} block (no ${url_var})"
  fi
}

strip_block TTS    TTS_INTERNAL_URL
strip_block STT    STT_INTERNAL_URL
strip_block SEARCH SEARXNG_INTERNAL_URL

# Atomic write so a crash mid-write doesn't leave a partial config.
tmp="${CONFIG_OUT}.tmp"
printf '%s\n' "$rendered" > "$tmp"
mv "$tmp" "$CONFIG_OUT"
log "wrote ${CONFIG_OUT}"

# ─── ComfyUI host override ─────────────────────────────────────────
# Install a companion skill naming our internal ComfyUI URL, since the
# bundled comfyui skill hardcodes 127.0.0.1:8188. Hermes indexes only
# <skills>/<category>/<name>/SKILL.md and has no `extends:`, so the old
# loose override file was never loaded; remove it.
rm -f "${SKILLS_DIR}/creative-comfyui-host-override.md"
if [[ -n "${COMFYUI_INTERNAL_URL:-}" && -f "${TEMPLATE_DIR}/comfyui-host-override.md" ]]; then
  mkdir -p "${SKILLS_DIR}/creative/atlas-comfyui-host"
  out="${SKILLS_DIR}/creative/atlas-comfyui-host/SKILL.md"
  # shellcheck disable=SC2016
  COMFYUI_INTERNAL_URL="${COMFYUI_INTERNAL_URL}" \
    envsubst '${COMFYUI_INTERNAL_URL}' < "${TEMPLATE_DIR}/comfyui-host-override.md" > "${out}.tmp"
  mv "${out}.tmp" "${out}"
  log "wrote ${out}"
else
  rm -rf "${SKILLS_DIR}/creative/atlas-comfyui-host"
  log "skipped ComfyUI host override (COMFYUI_INTERNAL_URL empty or template missing)"
fi

# ─── ownership ─────────────────────────────────────────────────────
chown -R "${HERMES_UID}:${HERMES_GID}" "${DATA_DIR}" 2>/dev/null || {
  log "⚠ chown failed (running rootless?) — hermes container may need to fix perms itself"
}

log "done"
