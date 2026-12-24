#!/bin/sh
# Register OPENCLAW_LITELLM_API_KEY as a scoped LiteLLM virtual key (#1377), then
# take the master key out of OpenClaw's config volume.
# Master key on curl stdin and bodies in a temp file: nothing secret in argv (#1381).
set -eu
log() { printf '[openclaw-init] %s\n' "$*"; }
litellm_url="${LITELLM_BASE_URL:-http://litellm:4000}"
config_dir="${OPENCLAW_CONFIG_DIR:-/home/node/.openclaw}"
: "${LITELLM_MASTER_KEY:?LITELLM_MASTER_KEY is empty; run ./start.sh to generate the keys}"
: "${OPENCLAW_LITELLM_API_KEY:?OPENCLAW_LITELLM_API_KEY is empty; run ./start.sh to generate the keys}"

litellm_get() {
  printf 'Authorization: Bearer %s\n' "${LITELLM_MASTER_KEY}" \
    | curl -fsS --max-time 15 --header @- "${litellm_url}$1"
}
litellm_post() {
  body_file=$(mktemp); rc=0
  printf '%s' "$2" > "$body_file"
  printf 'Authorization: Bearer %s\n' "${LITELLM_MASTER_KEY}" \
    | curl -fsS --max-time 30 --header @- --header 'Content-Type: application/json' \
        --data-binary "@${body_file}" -o /dev/null "${litellm_url}$1" || rc=$?
  rm -f "$body_file"
  return "$rc"
}

# An empty models list would mean "all models" to LiteLLM, so refuse one.
register_key() {
  models_json=$(litellm_get /v1/models) || { log "cannot read LiteLLM /v1/models"; return 1; }
  scope=$(printf '%s' "$models_json" | jq -c '[.data[]?.id] | unique') || return 1
  [ "$scope" != "[]" ] || { log "LiteLLM lists no models; refusing an unscoped key"; return 1; }
  update=$(jq -cn --argjson models "$scope" '{key: $ENV.OPENCLAW_LITELLM_API_KEY, models: $models}') || return 1
  if litellm_post /key/update "$update"; then log "refreshed OpenClaw's LiteLLM key"; return 0; fi
  litellm_post /key/delete '{"key_aliases":["atlas-openclaw"]}' || true
  generate=$(jq -cn --argjson models "$scope" \
    '{key: $ENV.OPENCLAW_LITELLM_API_KEY, key_alias: "atlas-openclaw", models: $models}') || return 1
  litellm_post /key/generate "$generate" || { log "could not register OpenClaw's LiteLLM key"; return 1; }
  log "registered OpenClaw's LiteLLM key"
}

# The gateway held the master key before #1377, and the README told operators to
# save it in openclaw.json. Swap it there. OpenClaw's credential store and config
# backups are its own files, so only name them.
retire_master_key() {
  config="$config_dir/openclaw.json"
  if [ -s "$config" ] && grep -qF -f "$pattern_file" "$config" && jq empty "$config" >/dev/null 2>&1; then
    jq 'walk(if . == $ENV.LITELLM_MASTER_KEY then $ENV.OPENCLAW_LITELLM_API_KEY else . end)' \
      "$config" > "$config.tmp" || return 1
    mv "$config.tmp" "$config"
    log "replaced the LiteLLM master key in openclaw.json with OpenClaw's own key"
  fi
  # The agent's workspace and installed packages can be large and are not searched.
  { find "$config_dir" \( -path "$config_dir/workspace" -o -name node_modules \) -prune \
      -o -type f -exec grep -lF -f "$pattern_file" {} + || true; } | while IFS= read -r file; do
    log "WARNING: $file still holds the LiteLLM master key; replace it with OPENCLAW_LITELLM_API_KEY"
  done
}

register_key || exit 1
pattern_file=$(mktemp)
trap 'rm -f "$pattern_file"' EXIT
printf '%s\n' "${LITELLM_MASTER_KEY}" > "$pattern_file"
retire_master_key
