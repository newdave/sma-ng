#!/usr/bin/env bash
##############################################################################
### NZBGET POST-PROCESSING SCRIPT                                          ###
### SMA-NG webhook integration for NZBGet                                  ###
##############################################################################
#
# Submits conversion jobs to the SMA-NG daemon via webhook.
#
# NOTE: This script requires NZBGet v11.0+.
#
# NOTE: Configure the daemon connection via environment variables:
#   DAEMON_HOST, DAEMON_PORT, DAEMON_API_KEY
#
##############################################################################
### OPTIONS                                                                ###
#
# Convert file before passing to destination (true, false).
# SHOULDCONVERT=true
#
# Sonarr category name.
# SONARR_CAT=sonarr
#
# Radarr category name.
# RADARR_CAT=radarr
#
# Bypass category name.
# BYPASS_CAT=bypass
#
### NZBGET POST-PROCESSING SCRIPT                                          ###
##############################################################################

set -euo pipefail

HELPER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_json_helper.py"

# NZBGet exit codes
POSTPROCESS_SUCCESS=93
POSTPROCESS_ERROR=94
POSTPROCESS_NONE=95

DAEMON_HOST_VALUE="${DAEMON_HOST:-127.0.0.1}"
DAEMON_PORT_VALUE="${DAEMON_PORT:-8585}"
DAEMON_BASE="http://${DAEMON_HOST_VALUE}:${DAEMON_PORT_VALUE}"

# ── helpers ───────────────────────────────────────────────────────────────────

log()  { echo "[nzbget_post_process] $*" >&2; }
info() { log "INFO: $*"; }
warn() { log "WARNING: $*"; }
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

# ── validate NZBGet environment ───────────────────────────────────────────────

if [[ -z "${NZBOP_VERSION:-}" ]]; then
    err "This script requires NZBGet v11.0+."
    exit $POSTPROCESS_ERROR
fi

# ── read NZBGet script options ────────────────────────────────────────────────

SHOULD_CONVERT="${NZBPO_SHOULDCONVERT:-true}"
BYPASS_CAT="${NZBPO_BYPASS_CAT:-bypass}"

TOTAL_STATUS="${NZBPP_TOTALSTATUS:-}"
DIRECTORY="${NZBPP_DIRECTORY:-}"
CATEGORY="${NZBPP_CATEGORY:-}"
CATEGORY_LOWER="${CATEGORY,,}"
BYPASS_LOWER="${BYPASS_CAT,,}"

# ── checks ────────────────────────────────────────────────────────────────────

if [[ "$TOTAL_STATUS" != "SUCCESS" ]]; then
    warn "Download not successful (status: ${TOTAL_STATUS}), skipping."
    exit $POSTPROCESS_NONE
fi

info "Directory: ${DIRECTORY}"
info "Category:  ${CATEGORY}"

if [[ -z "$DIRECTORY" || ! -d "$DIRECTORY" ]]; then
    err "Invalid directory: ${DIRECTORY}"
    exit $POSTPROCESS_ERROR
fi

if [[ "${CATEGORY_LOWER}" == "${BYPASS_LOWER}"* ]]; then
    info "Bypass category matched, skipping."
    exit $POSTPROCESS_NONE
fi

if [[ "${SHOULD_CONVERT,,}" != "true" ]]; then
    info "Conversion disabled, skipping."
    exit $POSTPROCESS_NONE
fi

# ── submit files ──────────────────────────────────────────────────────────────

SUBMITTED=0
FAILED=0

while IFS= read -r -d '' filepath; do
    if submit_file "$filepath"; then
        SUBMITTED=$(( SUBMITTED + 1 ))
    else
        warn "Failed to submit: ${filepath}"
        FAILED=$(( FAILED + 1 ))
    fi
done < <(find "$DIRECTORY" -type f -print0)

if [[ $SUBMITTED -gt 0 ]]; then
    info "Submitted ${SUBMITTED} job(s) to daemon."
    exit $POSTPROCESS_SUCCESS
else
    warn "No jobs submitted."
    exit $POSTPROCESS_NONE
fi
