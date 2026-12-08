#!/bin/sh
# docker-entrypoint.sh — seed /app/config on first run, then exec the daemon.
# `docker-entrypoint.sh run CMD...` skips seeding and just execs CMD as ubuntu.
#
# Behaviour
# ─────────
#  • Each sample file in /app/setup/ is copied to CONFIG_DIR only if the
#    destination does not already exist (first-run seeding; user edits are
#    never overwritten).
#  • The current samples are always written to CONFIG_DIR/defaults/ so users
#    can diff their running config against the latest shipped defaults.
#  • All output goes to stderr so it doesn't pollute structured log pipelines.
#
# Environment
# ───────────
#  CONFIG_DIR   Directory to seed (default: /config)
set -e

CONFIG_DIR="${CONFIG_DIR:-/config}"
SETUP_DIR="/app/setup"
DEFAULTS_DIR="${CONFIG_DIR}/defaults"

# ── helpers ────────────────────────────────────────────────────────────────────

log() { printf '[entrypoint] %s\n' "$*" >&2; }

# Hand a file the entrypoint itself created to the runtime user. Files an operator
# put in the config directory are never chowned: it is often a bind mount of host files.
own_file() {
    if [ "$(id -u)" = "0" ]; then
        chown ubuntu:ubuntu "$1" 2>/dev/null || true
    fi
}

# Copy $1 to $2 if $2 does not exist yet.
seed_file() {
    src="$1"
    dst="$2"
    if [ ! -f "$dst" ]; then
        cp "$src" "$dst"
        own_file "$dst"
        log "Seeded $(basename "$dst") (first run)"
    fi
}

# ── shared runtime setup (daemon start and `run` mode) ───────────────────────

# Environment-only setup that `docker exec` does not inherit from PID 1.
# Must be set before detect-gpu.sh calls vainfo so the iHD driver is selected.
# The Intel compose profiles mount /dev/dri so guests with SR-IOV VFs exposed as
# card1/renderD128 still present the full DRI topology inside the container.
set_runtime_env() {
    if [ -z "${LIBVA_DRIVER_NAME:-}" ] && [ -d /sys/module/i915 ]; then
        export LIBVA_DRIVER_NAME=iHD
        log "LIBVA_DRIVER_NAME=iHD (Intel GPU detected)"
    fi
}

# When started as root, drop to the unprivileged `ubuntu` user. We do NOT use
# `setpriv --init-groups`: it rebuilds the supplementary groups from
# /etc/group and would discard the GIDs the container was started with
# (compose `group_add: [video, render, 992]` / `docker run --group-add`).
# Instead pass an explicit list: ubuntu's own groups (including any added by
# the SMA_ENTRYPOINT_FIX_GIDS block below) plus the numeric supplementary
# groups of this process, minus root's GID 0.
drop_privileges() {
    if [ "$(id -u)" = "0" ]; then
        keep_groups="$(printf '%s %s\n' "$(id -G ubuntu)" "$(id -G)" | tr ' ' '\n' | grep -vx '0' | grep -v '^$' | sort -un | paste -sd, -)"
        if [ -n "$keep_groups" ]; then
            exec setpriv --reuid=ubuntu --regid=ubuntu --groups "$keep_groups" -- "$@"
        fi
        exec setpriv --reuid=ubuntu --regid=ubuntu --clear-groups -- "$@"
    fi
    exec "$@"
}

# ── `run` mode: host CLI commands via `docker exec` ──────────────────────────
# `entrypoint.sh run CMD...` gives the command the daemon's identity (ubuntu,
# same supplementary groups, same VAAPI env) without first-run seeding, defaults
# refresh, GID edits or GPU detection: those belong to container start.
if [ "${1:-}" = "run" ]; then
    shift
    [ "$#" -gt 0 ] || { log "run: no command given"; exit 2; }
    set_runtime_env
    drop_privileges "$@"
fi

# ── reconcile /dev/dri device GIDs (opt-in, root only) ───────────────────────
# Default deployment path is now declarative: docker-compose's `group_add:
# [video, render, 992]` joins the container `ubuntu` user to the host's
# render/video groups at container start, so the daemon process runs as
# unprivileged from PID-1 onward (the final setpriv hand-off preserves them).
#
# Operators running bare `docker run` on hosts with non-standard render
# GIDs (where neither `video` nor `render` resolves and 992 doesn't match)
# can opt back in to the legacy behaviour by setting
# SMA_ENTRYPOINT_FIX_GIDS=1. The block below stats the actual device files
# and adds the `ubuntu` user to whatever groups own them.
if [ "${SMA_ENTRYPOINT_FIX_GIDS:-0}" = "1" ] && [ "$(id -u)" = "0" ] && [ -d /dev/dri ]; then
    for dev in /dev/dri/card0 /dev/dri/card1 /dev/dri/renderD128 /dev/dri/renderD129; do
        [ -e "$dev" ] || continue
        gid="$(stat -c '%g' "$dev" 2>/dev/null || true)"
        [ -n "$gid" ] || continue
        gname="$(getent group "$gid" | cut -d: -f1)"
        if [ -z "$gname" ]; then
            gname="dri_${gid}"
            groupadd -g "$gid" "$gname" 2>/dev/null || true
        fi
        if ! id -nG ubuntu 2>/dev/null | tr ' ' '\n' | grep -qx "$gname"; then
            usermod -aG "$gname" ubuntu 2>/dev/null && \
                log "granted ubuntu access to $dev (group=$gname gid=$gid)"
        fi
    done
fi

# ── ensure directories exist ───────────────────────────────────────────────────

[ -d "$CONFIG_DIR" ] || { mkdir -p "$CONFIG_DIR" && own_file "$CONFIG_DIR"; }
[ -d "$DEFAULTS_DIR" ] || { mkdir -p "$DEFAULTS_DIR" && own_file "$DEFAULTS_DIR"; }

# ── seed user config files (skipped if already present) ───────────────────────

_config_is_new=false
[ ! -f "$CONFIG_DIR/sma-ng.yml" ] && _config_is_new=true
seed_file "$SETUP_DIR/sma-ng.yml.sample" "$CONFIG_DIR/sma-ng.yml"
seed_file "$SETUP_DIR/daemon.env.sample"      "$CONFIG_DIR/daemon.env"
seed_file "$SETUP_DIR/custom.py.sample"       "$CONFIG_DIR/custom.py"

# ── always refresh defaults/ with the latest shipped samples ──────────────────
# These are read-only reference copies — users should never edit them.

for _sample in sma-ng.yml.sample daemon.env.sample custom.py.sample; do
    cp "$SETUP_DIR/$_sample" "$DEFAULTS_DIR/$_sample"
    own_file "$DEFAULTS_DIR/$_sample"
done

log "defaults/ refreshed with latest samples"

# ── patch sma-ng.yml with discovered ffmpeg paths ───────────────────────
# Only patch lines that still hold the bare default ("ffmpeg" / "ffprobe").
# User-defined absolute paths are left alone.

FFMPEG="/usr/local/bin/ffmpeg"
FFPROBE="/usr/local/bin/ffprobe"

CONFIG="$CONFIG_DIR/sma-ng.yml"

# Rewrite $CONFIG in place with the sed arguments given in $@, keeping its inode,
# mode and owner (cat > file, not mv): a single-file bind mount cannot be replaced
# by rename. A failed write (read-only mount, root-squash NFS) warns and carries on
# with the unpatched config instead of aborting the container under `set -e`.
# sed -i is not POSIX; the rewrite goes through a temp file.
_rewrite_config() {
    _tmp="$(mktemp)" || { log "WARNING: cannot create temp file; $CONFIG left unpatched"; return 0; }
    if sed "$@" "$CONFIG" > "$_tmp" && cat "$_tmp" > "$CONFIG"; then
        :
    else
        log "WARNING: $CONFIG is not writable; left unpatched"
    fi
    rm -f "$_tmp"
}

# The schema-generated sample puts ffmpeg/ffprobe under base.converter, i.e.
# four spaces of indentation. Only patch lines that still hold the bare
# default — user-defined absolute paths are left alone — and touch the file
# only when such a line is present, so an already-patched config is not rewritten.
_patch_yaml() {
    key="$1"; val="$2"
    if grep -Eq "^    ${key}: (ffmpeg|ffprobe)\$" "$CONFIG"; then
        _rewrite_config -e "s|^    ${key}: ffmpeg\$|    ${key}: ${val}|" \
                        -e "s|^    ${key}: ffprobe\$|    ${key}: ${val}|"
    fi
}

_patch_yaml "ffmpeg"  "$FFMPEG"
_patch_yaml "ffprobe" "$FFPROBE"

log "FFmpeg: $FFMPEG  FFprobe: $FFPROBE"

# ── GPU auto-detection (first-run only; preserves user edits on restart) ──────
if [ "$_config_is_new" = "true" ]; then
    GPU="$(/app/scripts/detect-gpu.sh 2>/dev/null || echo software)"
    _rewrite_config -e "s|^    gpu:.*|    gpu: ${GPU}|"
    log "GPU: ${GPU} (auto-detected)"
fi

log "Config directory ready: $CONFIG_DIR"

# ── hand off to the container CMD ─────────────────────────────────────────────
set_runtime_env
drop_privileges "$@"
