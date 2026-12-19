#!/bin/sh
# Restore a Supabase Storage archive into an empty target. The signed manifest
# and the archive are checked before anything is written. This script does not
# cut over a live Storage volume and does not check database consistency.
set -eu

if [ "${BACKUP_RESTORE_MAINTENANCE_MODE:-}" != confirmed ]; then
  echo "storage restore: set BACKUP_RESTORE_MAINTENANCE_MODE=confirmed after quiescing Supabase Storage writers" >&2
  exit 64
fi
: "${BACKUP_TIMESTAMP:?storage restore requires an exact BACKUP_TIMESTAMP}"
: "${BACKUP_MANIFEST_HMAC_KEY:?required}"
: "${BACKUP_DEPLOYMENT_ID:?required}"
case "${BACKUP_MANIFEST_HMAC_KEY}" in
  ''|*[!0123456789abcdef]*) echo "storage restore: invalid manifest key" >&2; exit 64 ;;
esac
[ "${#BACKUP_MANIFEST_HMAC_KEY}" -eq 64 ] || { echo "storage restore: invalid manifest key" >&2; exit 64; }

TIMEOUT_SECONDS="${BACKUP_COMMAND_TIMEOUT_SECONDS:-900}"
run_bounded() { timeout -s TERM -k 10 "${TIMEOUT_SECONDS}" "$@"; }
fail() { echo "storage restore: $1" >&2; exit "${2:-65}"; }

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT HUP INT TERM

# Fetch the three inputs from a local directory (tests and offline restores)
# or from the backup bucket.
fetch() {
  name=$1 maximum=$2 relpath=$3
  if [ -n "${BACKUP_STORAGE_RESTORE_LOCAL_DIR:-}" ]; then
    [ -f "${BACKUP_STORAGE_RESTORE_LOCAL_DIR}/${name}" ] || fail "missing ${name}"
    cp "${BACKUP_STORAGE_RESTORE_LOCAL_DIR}/${name}" "${work}/${name}"
  else
    run_bounded mc cat "s3/${BUCKET:-atlas-backups}/${BACKUP_TIMESTAMP}/${relpath}" >"${work}/${name}" \
      || fail "could not download ${name}"
  fi
  actual="$(wc -c <"${work}/${name}" | tr -d '[:space:]')"
  [ "${actual}" -le "${maximum}" ] || fail "${name} exceeds its size limit"
}

metadata_value() {
  file=$1 key=$2
  count="$(grep -c "^${key}=" "${file}" || true)"
  [ "${count}" -eq 1 ] || fail "invalid ${key}"
  sed -n "s/^${key}=//p" "${file}"
}
exact_keys() {
  file=$1; shift
  expected="$(printf '%s\n' "$@" | sort)"
  actual="$(sed -n 's/=.*//p' "${file}" | sort)"
  [ "${actual}" = "${expected}" ] || fail "unexpected signed metadata fields"
}
verify_signed_metadata() {
  file=$1 payload="${file}.payload"
  [ "$(tail -n 1 "${file}" | cut -d= -f1)" = hmac_sha256 ] || fail "signature must be the final field"
  expected="$(metadata_value "${file}" hmac_sha256)"
  sed '$d' "${file}" >"${payload}"
  output="$(run_bounded openssl dgst -sha256 -mac HMAC -macopt "hexkey:${BACKUP_MANIFEST_HMAC_KEY}" "${payload}")"
  actual=${output##* }
  [ "${actual}" = "${expected}" ] || fail "metadata authentication failed"
  rm -f "${payload}"
}
safe_archive() {
  archive=$1 listing=$2
  run_bounded tar tzf "${archive}" >"${listing}"
  [ -s "${listing}" ] || fail "empty archive"
  if grep -Eq '(^/|(^|/)\.\.(/|$))' "${listing}"; then
    fail "unsafe archive path"
  fi
  run_bounded tar tvzf "${archive}" >"${listing}.verbose"
  if awk 'substr($0,1,1) != "-" && substr($0,1,1) != "d" { bad=1 } END { exit bad ? 0 : 1 }' "${listing}.verbose"; then
    fail "unsafe archive link type or target"
  fi
}

if [ -z "${BACKUP_STORAGE_RESTORE_LOCAL_DIR:-}" ]; then
  # shellcheck disable=SC1091 # runtime container path is deliberate.
  . "${SCRIPT_DIR}/s3-client.sh"
  configure_backup_s3 "${work}/mc"
fi

# 1. Completion record: authenticated, and it names this backup.
fetch postgres.complete 2048 postgres.complete
exact_keys "${work}/postgres.complete" completion_format backup_timestamp backup_id manifest_sha256 manifest_bytes dump_bytes tables_bytes objects_bytes hmac_sha256
verify_signed_metadata "${work}/postgres.complete"
[ "$(metadata_value "${work}/postgres.complete" completion_format)" = 1 ] || fail "completion format mismatch"
[ "$(metadata_value "${work}/postgres.complete" backup_timestamp)" = "${BACKUP_TIMESTAMP}" ] || fail "postgres.complete belongs to another backup"
backup_id="$(metadata_value "${work}/postgres.complete" backup_id)"
case "${backup_id}" in ''|*[!0123456789abcdef]*) fail "invalid backup id" ;; esac
[ "${#backup_id}" -eq 32 ] || fail "invalid backup id"

# 2. Storage manifest: authenticated, format 1, bound to this deployment.
fetch supabase-storage.manifest 4096 "${backup_id}/supabase-storage.manifest"
exact_keys "${work}/supabase-storage.manifest" format_version backup_timestamp backup_id deployment_id_hex archive_sha256 archive_bytes hmac_sha256
verify_signed_metadata "${work}/supabase-storage.manifest"
[ "$(metadata_value "${work}/supabase-storage.manifest" format_version)" = 1 ] || fail "unknown manifest format"
[ "$(metadata_value "${work}/supabase-storage.manifest" backup_timestamp)" = "${BACKUP_TIMESTAMP}" ] || fail "manifest timestamp mismatch"
[ "$(metadata_value "${work}/supabase-storage.manifest" backup_id)" = "${backup_id}" ] || fail "manifest belongs to another backup"
expected_deployment="$(printf '%s' "${BACKUP_DEPLOYMENT_ID}" | od -An -v -tx1 | tr -d '[:space:]')"
[ "$(metadata_value "${work}/supabase-storage.manifest" deployment_id_hex)" = "${expected_deployment}" ] || fail "deployment mismatch"
archive_sha="$(metadata_value "${work}/supabase-storage.manifest" archive_sha256)"
archive_bytes="$(metadata_value "${work}/supabase-storage.manifest" archive_bytes)"
case "${archive_sha}" in *[!0123456789abcdef]*|'') fail "invalid archive digest" ;; esac
[ "${#archive_sha}" -eq 64 ] || fail "invalid archive digest"
case "${archive_bytes}" in ''|*[!0-9]*|0) fail "invalid archive size" ;; esac

# 3. Archive: exact size and digest, a valid gzip stream, and safe members.
fetch supabase-storage.tar.gz "${archive_bytes}" "${backup_id}/supabase-storage.tar.gz"
actual_bytes="$(wc -c <"${work}/supabase-storage.tar.gz" | tr -d '[:space:]')"
[ "${actual_bytes}" = "${archive_bytes}" ] || fail "archive size does not match the signed size"
actual_sha="$(run_bounded sha256sum "${work}/supabase-storage.tar.gz" | cut -d' ' -f1)"
[ "${actual_sha}" = "${archive_sha}" ] || fail "archive digest does not match the signed digest"
run_bounded gzip -t "${work}/supabase-storage.tar.gz" || fail "archive is not a valid gzip stream"
safe_archive "${work}/supabase-storage.tar.gz" "${work}/listing"

# 4. Target: an empty directory, or one left by an interrupted run of this
#    script (it holds the marker), which is cleared and restored again.
target="${BACKUP_STORAGE_RESTORE_TARGET:-/restore-target}"
marker="${target}/.atlas-restore-in-progress"
[ -d "${target}" ] || fail "target directory is missing" 73
if [ -f "${marker}" ]; then
  find "${target}" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
elif [ -n "$(find "${target}" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
  fail "target directory is not empty" 73
fi

# 5. Write: marker first, extract, compare entry counts, then remove the marker.
: >"${marker}"
run_bounded tar xzf "${work}/supabase-storage.tar.gz" -C "${target}"
expected_entries="$(grep -cvx './' "${work}/listing" || true)"
actual_entries="$(find "${target}" -mindepth 1 -print | grep -cv "^${marker}\$" || true)"
[ "${actual_entries}" = "${expected_entries}" ] || fail "extracted entry count does not match the archive" 65
rm -f "${marker}"
echo "storage restore: restored ${expected_entries} entries into ${target}"
