#!/usr/bin/env bash
# SMA-NG qBittorrent Post-Processing Script
#
# Submits conversion jobs to the SMA-NG daemon webhook on torrent completion.
#
# Configure in qBittorrent: Tools → Options → Downloads → Run external program on torrent completion:
#   /path/to/qBittorrentPostProcess.sh "%L" "%T" "%R" "%F" "%N" "%I"
#   Where: %L = category/label, %T = tracker, %R = root path, %F = content path,
#          %N = torrent name, %I = info hash
#
# Configure daemon connection via environment variables:
#   DAEMON_HOST     Daemon host (default: 127.0.0.1)
#   DAEMON_PORT     Daemon port (default: 8585)
#   DAEMON_API_KEY  API key if authentication is enabled
#   BYPASS_LABELS   Comma-separated label prefixes to skip (default: bypass)

set -euo pipefail

HELPER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_json_helper.py"

DAEMON_HOST_VALUE="${DAEMON_HOST:-127.0.0.1}"
DAEMON_PORT_VALUE="${DAEMON_PORT:-8585}"
DAEMON_BASE="http://${DAEMON_HOST_VALUE}:${DAEMON_PORT_VALUE}"
BYPASS_LABELS="${BYPASS_LABELS:-bypass}"

# ── helpers ───────────────────────────────────────────────────────────────────

log()  { echo "[qbittorrent_post_process] $*" >&2; }
info() { log "INFO: $*"; }
err()  { log "ERROR: $*"; }

# Credentials go to curl as a config on stdin (curl -K -), never in argv where
# `ps` would show them. Mirrors sma_curl in triggers/lib/common.sh.
_curl_quote() {
    local v="$1"
    v="${v//\\/\\\\}"
    v="${v//\"/\\\"}"
    v="${v//$'\n'/\\n}"
    v="${v//$'\r'/\\r}"
    printf '%s' "$v"
}

SMA_CURL_AUTH_CONFIG=""
if [[ -n "${DAEMON_API_KEY:-}" ]]; then
    SMA_CURL_AUTH_CONFIG="header = \"X-API-Key: $(_curl_quote "${DAEMON_API_KEY}")\""
elif [[ -n "${DAEMON_USERNAME:-}" && -n "${DAEMON_PASSWORD:-}" ]]; then
    SMA_CURL_AUTH_CONFIG="user = \"$(_curl_quote "${DAEMON_USERNAME}:${DAEMON_PASSWORD}")\""
fi

# sma_curl ARGS... - request bodies must use -d "$body", never stdin.
sma_curl() {
    if [[ -n "$SMA_CURL_AUTH_CONFIG" ]]; then
        printf '%s\n' "$SMA_CURL_AUTH_CONFIG" | curl -K - "$@"
    else
        curl "$@"
    fi
}

submit_file() {
    local filepath="$1"
    local payload
    payload=$(python3 "$HELPER" path-payload "$filepath")
    sma_curl -sf -X POST \
        -H "Content-Type: application/json" \
        -d "$payload" \
        "${DAEMON_BASE}/webhook/generic" > /dev/null
}

submit_path() {
    local target="$1"
    local submitted=0
    if [[ -f "$target" ]]; then
        submit_file "$target" && submitted=1
    elif [[ -d "$target" ]]; then
        while IFS= read -r -d '' filepath; do
            submit_file "$filepath" && submitted=$(( submitted + 1 ))
        done < <(find "$target" -type f -print0)
    fi
    echo "$submitted"
}

is_bypassed() {
    local label="$1"
    local label_lower="${label,,}"
    IFS=',' read -ra bypasses <<< "$BYPASS_LABELS"
    for b in "${bypasses[@]}"; do
        b="${b,,}"
        b="${b#"${b%%[![:space:]]*}"}"
        b="${b%"${b##*[![:space:]]}"}"
        if [[ -n "$b" && "$label_lower" == "${b}"* ]]; then
            return 0
        fi
    done
    return 1
}

# ── argument parsing ──────────────────────────────────────────────────────────
# Expected: label tracker root_path content_path torrent_name info_hash

info "qBittorrent post-processing started."

if [[ $# -lt 5 ]]; then
    err "Not enough arguments. Expected: label tracker root_path [content_path] torrent_name info_hash"
    exit 1
fi

LABEL="$1"
# $2 = tracker, $3 = root path (both unused)
if [[ $# -ge 6 ]]; then
    CONTENT_PATH="$4"
    TORRENT_NAME="$5"
    INFO_HASH="$6"
else
    CONTENT_PATH="$3"
    TORRENT_NAME="$4"
    INFO_HASH="$5"
fi

info "Label:        ${LABEL}"
info "Content path: ${CONTENT_PATH}"
info "Torrent:      ${TORRENT_NAME} (${INFO_HASH})"

# ── bypass check ──────────────────────────────────────────────────────────────

if is_bypassed "$LABEL"; then
    info "Bypass label matched, skipping."
    exit 0
fi

# ── submit path ───────────────────────────────────────────────────────────────

COUNT=$(submit_path "$CONTENT_PATH")

if [[ "$COUNT" -eq 0 ]]; then
    err "No files submitted from: ${CONTENT_PATH}"
    exit 1
fi

info "Submitted ${COUNT} job(s) to daemon."
