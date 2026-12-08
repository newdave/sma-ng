#!/usr/bin/env bash
# SMA-NG Sonarr Post-Processing Script
#
# Submits a conversion job to the SMA-NG daemon webhook and waits for completion.
# Configure via environment variables:
#
#   DAEMON_HOST   Daemon host (default: 127.0.0.1)
#   DAEMON_PORT   Daemon port (default: 8585)
#   DAEMON_API_KEY  API key if authentication is enabled
#   POLL_INTERVAL   Seconds between status checks (default: 5)
#   TIMEOUT         Max seconds to wait for completion (default: 0 = unlimited)
#
# Sonarr environment variables are provided automatically when the script is
# called as a Sonarr Custom Script connection.

set -euo pipefail

HELPER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_json_helper.py"

DAEMON_HOST_VALUE="${DAEMON_HOST:-127.0.0.1}"
DAEMON_PORT_VALUE="${DAEMON_PORT:-8585}"
DAEMON_BASE="http://${DAEMON_HOST_VALUE}:${DAEMON_PORT_VALUE}"
POLL_INTERVAL="${POLL_INTERVAL:-5}"
TIMEOUT="${TIMEOUT:-0}"

# ── helpers ───────────────────────────────────────────────────────────────────

log() { echo "[sonarr_post_process] $*" >&2; }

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

curl_get() {
    local url="$1"
    sma_curl -sf "$url"
}

curl_post_json() {
    local url="$1"
    local body="$2"
    sma_curl -sf -X POST \
        -H "Content-Type: application/json" \
        -d "$body" \
        "$url"
}

wait_for_job() {
    local job_id="$1"
    local start
    start=$(date +%s)

    log "Waiting for job ${job_id} to complete (polling every ${POLL_INTERVAL}s)..."

    while true; do
        local response status elapsed
        response=$(curl_get "${DAEMON_BASE}/jobs/${job_id}" 2>/dev/null) || {
            log "ERROR: Lost contact with daemon while polling job ${job_id}."
            return 1
        }

        status=$(echo "$response" | python3 "$HELPER" get status 2>/dev/null)

        case "$status" in
            completed)
                elapsed=$(( $(date +%s) - start ))
                log "Job ${job_id} completed in ${elapsed}s."
                return 0
                ;;
            failed)
                local err
                err=$(echo "$response" | python3 "$HELPER" get error unknown 2>/dev/null)
                log "ERROR: Job ${job_id} failed: ${err}"
                return 1
                ;;
            pending|running)
                if [[ "$TIMEOUT" -gt 0 ]]; then
                    elapsed=$(( $(date +%s) - start ))
                    if [[ "$elapsed" -gt "$TIMEOUT" ]]; then
                        log "ERROR: Timed out waiting for job ${job_id} after ${elapsed}s."
                        return 1
                    fi
                fi
                sleep "$POLL_INTERVAL"
                ;;
            *)
                log "ERROR: Unknown job status '${status}' for job ${job_id}."
                return 1
                ;;
        esac
    done
}

# ── event handling ─────────────────────────────────────────────────────────────

EVENT="${sonarr_eventtype:-}"

if [[ "$EVENT" == "Test" ]]; then
    log "Successful postSonarr.sh SMA-NG test, exiting."
    exit 0
fi

if [[ "$EVENT" != "Download" ]]; then
    log "ERROR: Invalid event type '${EVENT}'. Script only handles On Download/On Import and On Upgrade."
    exit 1
fi

# ── build webhook payload ──────────────────────────────────────────────────────

INPUTFILE="${sonarr_episodefile_path:-}"
TVDB_ID="${sonarr_series_tvdbid:-}"
IMDB_ID="${sonarr_series_imdbid:-}"
SEASON="${sonarr_episodefile_seasonnumber:-}"
EPISODE_NUMBERS="${sonarr_episodefile_episodenumbers:-}"

if [[ -z "$INPUTFILE" ]]; then
    log "ERROR: sonarr_episodefile_path is not set."
    exit 1
fi

log "Input file: ${INPUTFILE}"
log "TVDB ID: ${TVDB_ID}, S$(printf '%02d' "$SEASON")E$(echo "$EPISODE_NUMBERS" | cut -d, -f1 | xargs printf '%02d')"

# Build args array: -tvdb <id> -s <season> -e <ep1> [-e <ep2> ...]
ARGS=$(python3 "$HELPER" sonarr-args "$TVDB_ID" "$SEASON" "$EPISODE_NUMBERS" "$IMDB_ID")
PAYLOAD=$(python3 "$HELPER" payload "$INPUTFILE" "$ARGS")

# ── submit job ─────────────────────────────────────────────────────────────────

log "Submitting job to ${DAEMON_BASE}/webhook/generic..."

RESPONSE=$(curl_post_json "${DAEMON_BASE}/webhook/generic" "$PAYLOAD") || {
    log "ERROR: Failed to connect to SMA-NG daemon at ${DAEMON_BASE}. Is the daemon running?"
    exit 1
}

JOB_ID=$(echo "$RESPONSE" | python3 "$HELPER" get job_id 2>/dev/null)

if [[ -z "$JOB_ID" ]]; then
    ERR=$(echo "$RESPONSE" | python3 "$HELPER" get error unknown 2>/dev/null)
    log "ERROR: Daemon rejected job: ${ERR}"
    exit 1
fi

log "Job ${JOB_ID} queued."

# ── wait for completion ────────────────────────────────────────────────────────

wait_for_job "$JOB_ID" || exit 1

log "Sonarr post-processing complete."
