#!/usr/bin/env bash

TRIGGERS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
JSON_TOOL="${TRIGGERS_DIR}/lib/json_tools.py"

sma_init_daemon() {
    DAEMON_HOST_VALUE="${DAEMON_HOST:-127.0.0.1}"
    DAEMON_PORT_VALUE="${DAEMON_PORT:-8585}"
    DAEMON_BASE="http://${DAEMON_HOST_VALUE}:${DAEMON_PORT_VALUE}"

    # Credentials go to curl as a config on stdin (curl -K -), never in argv where
    # `ps` would show them. See sma_curl.
    SMA_CURL_AUTH_CONFIG=""
    if [[ -n "${DAEMON_API_KEY:-}" ]]; then
        SMA_CURL_AUTH_CONFIG="header = \"X-API-Key: $(_sma_curl_quote "${DAEMON_API_KEY}")\""
    elif [[ -n "${DAEMON_USERNAME:-}" && -n "${DAEMON_PASSWORD:-}" ]]; then
        SMA_CURL_AUTH_CONFIG="user = \"$(_sma_curl_quote "${DAEMON_USERNAME}:${DAEMON_PASSWORD}")\""
    fi
}

# Escape backslash and double quote for a quoted curl config value.
_sma_curl_quote() {
    local v="$1"
    v="${v//\\/\\\\}"
    v="${v//\"/\\\"}"
    printf '%s' "$v"
}

# sma_curl ARGS... - curl with the daemon credentials read from stdin (-K -).
# Request bodies must be passed with -d "$body" or --data-binary @file, never from stdin.
sma_curl() {
    if [[ -n "${SMA_CURL_AUTH_CONFIG:-}" ]]; then
        curl -K - "$@" <<< "$SMA_CURL_AUTH_CONFIG"
    else
        curl "$@"
    fi
}

sma_json_get_field() {
    local json_payload="$1"
    local field="$2"
    local default_value="${3:-}"
    printf '%s' "$json_payload" | python3 "$JSON_TOOL" get --field "$field" --default "$default_value"
}

sma_build_generic_payload() {
    local path="$1"
    local config="${2:-}"
    shift 2 || true

    local cmd=(python3 "$JSON_TOOL" build-generic --path "$path")
    if [[ -n "$config" ]]; then
        cmd+=(--config "$config")
    fi

    local arg
    for arg in "$@"; do
        cmd+=("--arg=${arg}")
    done

    "${cmd[@]}"
}

sma_wait_for_job() {
    local label="$1"
    local job_id="$2"
    local poll_interval="$3"
    local timeout="$4"
    local start response status elapsed error_text

    start=$(date +%s)
    echo "[${label}] Waiting for job ${job_id} to complete (polling every ${poll_interval}s)..." >&2

    while true; do
        response=$(sma_curl -sf --connect-timeout 5 --max-time 30 "${DAEMON_BASE}/jobs/${job_id}" 2>/dev/null) || {
            echo "[${label}] ERROR: Lost contact with daemon while polling job ${job_id}." >&2
            return 1
        }

        status=$(sma_json_get_field "$response" "status" "")
        case "$status" in
            completed)
                elapsed=$(( $(date +%s) - start ))
                echo "[${label}] Job ${job_id} completed in ${elapsed}s." >&2
                return 0
                ;;
            failed)
                error_text=$(sma_json_get_field "$response" "error" "unknown")
                echo "[${label}] ERROR: Job ${job_id} failed: ${error_text}" >&2
                return 1
                ;;
            pending|running)
                if [[ "$timeout" -gt 0 ]]; then
                    elapsed=$(( $(date +%s) - start ))
                    if [[ "$elapsed" -gt "$timeout" ]]; then
                        echo "[${label}] ERROR: Timed out waiting for job ${job_id} after ${elapsed}s." >&2
                        return 1
                    fi
                fi
                sleep "$poll_interval"
                ;;
            *)
                echo "[${label}] ERROR: Unknown job status '${status}' for job ${job_id}." >&2
                return 1
                ;;
        esac
    done
}

# Space-separated list of extensions (no dots) treated as media; override with SMA_MEDIA_EXTS.
SMA_MEDIA_EXTS="${SMA_MEDIA_EXTS:-mkv mp4 m4v avi mov wmv ts m2ts mpg mpeg flv webm}"

sma_is_media_file() {
    local name="$1"
    local ext ext_list e
    [[ "$name" == *.* ]] || return 1
    ext="${name##*.}"
    ext="${ext,,}"
    read -ra ext_list <<< "$SMA_MEDIA_EXTS"
    for e in "${ext_list[@]}"; do
        [[ "$ext" == "$e" ]] && return 0
    done
    return 1
}

# sma_submit_file PATH - POST one file to /webhook/generic; non-zero on failure.
sma_submit_file() {
    local filepath="$1"
    local payload
    payload=$(sma_build_generic_payload "$filepath" "") || return 1
    sma_curl -sf --connect-timeout 10 --max-time 60 -X POST \
        -H "Content-Type: application/json" \
        -d "$payload" \
        "${DAEMON_BASE}/webhook/generic" > /dev/null
}

# sma_submit_path TARGET - submit every media file at/under TARGET.
# Prints "<submitted> <failed>" on stdout; failures are logged to stderr.
sma_submit_path() {
    local target="$1"
    local submitted=0 failed=0 filepath
    if [[ -f "$target" ]]; then
        if sma_is_media_file "$target"; then
            if sma_submit_file "$target"; then
                submitted=1
            else
                echo "Failed to submit: ${target}" >&2
                failed=1
            fi
        fi
    elif [[ -d "$target" ]]; then
        while IFS= read -r -d '' filepath; do
            sma_is_media_file "$filepath" || continue
            if sma_submit_file "$filepath"; then
                submitted=$(( submitted + 1 ))
            else
                echo "Failed to submit: ${filepath}" >&2
                failed=$(( failed + 1 ))
            fi
        done < <(find "$target" -type f -print0)
    fi
    echo "${submitted} ${failed}"
}
