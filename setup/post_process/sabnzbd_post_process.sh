#!/usr/bin/env bash
# SMA-NG SABnzbd Post-Processing Script
#
# Submits conversion jobs to the SMA-NG daemon via webhook.
#
# SABnzbd calls post-processing scripts with these positional arguments:
#   $1  Final directory of the job
#   $2  Original name of the NZB file
#   $3  Clean version of the job name
#   $4  Newzbin message ID (if any)
#   $5  Category
#   $6  Group
#   $7  Status (0 = success)
#   $8  Failure URL (if any)
#
# Configure daemon connection via environment variables:
#   DAEMON_HOST     Daemon host (default: 127.0.0.1)
#   DAEMON_PORT     Daemon port (default: 8585)
#   DAEMON_API_KEY  API key if authentication is enabled
#   BYPASS_CATS     Comma-separated category prefixes to skip (default: bypass)

set -euo pipefail

HELPER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_json_helper.py"

DAEMON_HOST_VALUE="${DAEMON_HOST:-127.0.0.1}"
DAEMON_PORT_VALUE="${DAEMON_PORT:-8585}"
DAEMON_BASE="http://${DAEMON_HOST_VALUE}:${DAEMON_PORT_VALUE}"
BYPASS_CATS="${BYPASS_CATS:-bypass}"

# ── helpers ───────────────────────────────────────────────────────────────────

log()  { echo "[sabnzbd_post_process] $*" >&2; }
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

is_bypassed() {
    local category="$1"
    local cat_lower="${category,,}"
    IFS=',' read -ra bypasses <<< "$BYPASS_CATS"
    for b in "${bypasses[@]}"; do
        b="${b,,}"
        b="${b#"${b%%[![:space:]]*}"}"  # ltrim
        b="${b%"${b##*[![:space:]]}"}"  # rtrim
        if [[ -n "$b" && "$cat_lower" == "${b}"* ]]; then
            return 0
        fi
    done
    return 1
}

# ── argument validation ───────────────────────────────────────────────────────

info "SABnzbd post-processing started."

if [[ $# -lt 7 ]]; then
    err "Not enough arguments from SABnzbd (got $#, expected at least 7)."
    exit 1
fi

PATH_ARG="$1"
CATEGORY="$5"
STATUS="$7"

info "Path:     ${PATH_ARG}"
info "Category: ${CATEGORY}"
info "Status:   ${STATUS}"

# ── checks ────────────────────────────────────────────────────────────────────

if [[ "$STATUS" != "0" ]]; then
    err "Download failed with status ${STATUS}, skipping."
    exit 1
fi

if is_bypassed "$CATEGORY"; then
    info "Bypass category matched, skipping conversion."
    exit 0
fi

# ── submit path (file or directory) ──────────────────────────────────────────

if [[ -f "$PATH_ARG" ]]; then
    if submit_file "$PATH_ARG"; then
        info "Submitted: ${PATH_ARG}"
    else
        err "Failed to submit job to daemon at ${DAEMON_BASE}."
        exit 1
    fi
elif [[ -d "$PATH_ARG" ]]; then
    SUBMITTED=0
    while IFS= read -r -d '' filepath; do
        if submit_file "$filepath"; then
            SUBMITTED=$(( SUBMITTED + 1 ))
        fi
    done < <(find "$PATH_ARG" -type f -print0)
    info "Submitted ${SUBMITTED} job(s) to daemon."
else
    err "Path does not exist: ${PATH_ARG}"
    exit 1
fi
