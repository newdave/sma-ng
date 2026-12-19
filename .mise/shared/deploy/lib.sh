#!/usr/bin/env bash

LOCAL="setup/local.yml"
# Prefer the project venv (which has PyYAML, ruamel.yaml and pydantic) over the
# bare python3 on PATH, which may be a mise or system interpreter without them.
if [ -x "venv/bin/python3" ]; then
  LOCAL_PY="venv/bin/python3"
else
  LOCAL_PY="python3"
fi
CFG="$LOCAL_PY scripts/local-config.py"
# lc() is a shorthand for querying local.yml without needing to handle $CFG quoting.
lc() { "$LOCAL_PY" scripts/local-config.py "$LOCAL" "$@"; }

mk_ssh_opts() {
  local port="$1" key="$2"
  SSH_OPTS=(-p "$port" -o BatchMode=yes -o StrictHostKeyChecking=accept-new)
  [ -n "$key" ] && SSH_OPTS+=(-i "$(eval echo "$key")")
}

init_host_context() {
  local host="$1"

  cfg="$CFG $LOCAL $host"
  dir=$($cfg deploy_dir ~/sma)
  port=$($cfg ssh_port 22)
  key=$($cfg ssh_key "")
  # shellcheck disable=SC2034  # ffmpeg_dir is consumed by task scripts that source this library
  ffmpeg_dir=$($cfg ffmpeg_dir "")
  remote_user=$($cfg user "")
  remote_user="${remote_user:-$(whoami)}"
  remote_address=$($cfg address "$host")
  ssh_target="${remote_user}@${remote_address}"

  ssh_opts="-p $port -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
  if [ -n "$key" ]; then
    ssh_opts="$ssh_opts -i $(eval echo "$key")"
  fi

  command_env=""

  return 0
}

# Idempotently create the remote deploy_dir (e.g. /opt/sma) when it does not
# already exist. Uses sudo when deploy.use_sudo is true, then chowns the
# directory to the SSH user so subsequent rsync/mkdir calls (which run as
# the SSH user) can write inside it without further escalation. A no-op when
# the directory already exists. Requires init_host_context to have run first
# so cfg/ssh_opts/ssh_target/dir are populated.
ensure_remote_deploy_dir() {
  local host="$1"
  # shellcheck disable=SC2154  # cfg/dir populated by init_host_context above
  local host_use_sudo
  host_use_sudo=$($cfg use_sudo "false")
  # shellcheck disable=SC2086,SC2029,SC2154  # ssh_opts must word-split for ssh; remote command intentionally expands client-side
  if ssh $ssh_opts "$ssh_target" "test -d $dir"; then
    return 0
  fi
  echo "==> [$host] creating deploy_dir $dir"
  if [ "$host_use_sudo" = "true" ]; then
    # shellcheck disable=SC2086,SC2029,SC2154  # ssh_opts must word-split; dir/remote_user expand client-side intentionally
    ssh $ssh_opts "$ssh_target" "sudo mkdir -p $dir && sudo chown ${remote_user}: $dir"
  else
    # shellcheck disable=SC2086,SC2029  # ssh_opts must word-split; dir expands client-side intentionally
    ssh $ssh_opts "$ssh_target" "mkdir -p $dir"
  fi
}

# Recursively reassign ownership of a path on the remote host to the SSH
# user. Only fires when deploy.use_sudo is true (the only mode where files
# can end up root-owned after sudo-managed steps); otherwise the SSH user
# already owns everything they touched and the call is a silent no-op.
# Requires init_host_context (or equivalent) to have populated ssh_opts,
# ssh_target, and remote_user for the host.
chown_remote_path_to_ssh_user() {
  local host="$1" target_path="$2"
  local host_use_sudo
  # use_sudo may not be set by every caller — re-query the local config to
  # avoid surprises when this helper is invoked outside init_docker_host_context.
  host_use_sudo=$(lc deploy use_sudo "false")
  if [ "$host_use_sudo" != "true" ]; then
    return 0
  fi
  # shellcheck disable=SC2086,SC2029,SC2154  # ssh_opts/ssh_target/remote_user populated by the caller
  ssh $ssh_opts "$ssh_target" "sudo chown -R ${remote_user}: ${target_path}" \
    || echo "  WARNING: [$host] chown -R ${remote_user}: ${target_path} failed (continuing)" >&2
}

# Idempotently create the persistent ${sma_install_dir}/{config,logs,data}
# directories on the remote host, owned by the SSH user. These are the
# bind-mount targets for the SMA Docker container; if Docker creates them
# implicitly via compose volumes they end up root-owned and the daemon
# can't write to them. Sudo is used when deploy.use_sudo is true. A no-op
# when all directories already exist.
# Requires init_host_context to have populated cfg/ssh_opts/ssh_target/
# remote_user for the host.
ensure_remote_install_dirs() {
  local host="$1"
  local install_dir
  # shellcheck disable=SC2154  # cfg populated by init_host_context above
  install_dir=$($cfg sma_install_dir "/opt/sma")
  local host_use_sudo
  host_use_sudo=$($cfg use_sudo "false")
  # shellcheck disable=SC2086,SC2029,SC2154  # ssh_opts must word-split for ssh
  if ssh $ssh_opts "$ssh_target" "test -d ${install_dir}/config && test -d ${install_dir}/logs && test -d ${install_dir}/data"; then
    return 0
  fi
  echo "  creating ${install_dir}/{config,logs,data} (owner: ${remote_user})"
  if [ "$host_use_sudo" = "true" ]; then
    # shellcheck disable=SC2086,SC2029,SC2154  # ssh_opts must word-split; remote command intentionally expands client-side
    ssh $ssh_opts "$ssh_target" "sudo mkdir -p ${install_dir}/config ${install_dir}/logs ${install_dir}/data && sudo chown ${remote_user}: ${install_dir} ${install_dir}/config ${install_dir}/logs ${install_dir}/data"
  else
    # shellcheck disable=SC2086,SC2029  # ssh_opts must word-split; remote command intentionally expands client-side
    ssh $ssh_opts "$ssh_target" "mkdir -p ${install_dir}/config ${install_dir}/logs ${install_dir}/data"
  fi
}

init_docker_host_context() {
  local host="$1"

  init_host_context "$host"

  use_sudo=$($cfg use_sudo "false")
  # shellcheck disable=SC2034  # profile is consumed by task scripts that source this library
  profile=$($cfg docker_profile "")
  compose_dir=$($cfg docker_compose_dir "$dir/docker")

  sma_image="${IMAGE:-$($cfg image "")}"
  sma_image_tag="${IMAGE_TAG:-$($cfg image_tag "")}"

  pg_env_str=""
  _append_env() {
    if [ -n "$2" ]; then
      pg_env_str="${pg_env_str}$1=$(printf '%q' "$2") "
    fi
  }
  _append_env IMAGE              "$sma_image"
  _append_env IMAGE_TAG          "$sma_image_tag"

  if [ "$use_sudo" = "true" ] && [ -n "$pg_env_str" ]; then
    compose_cmd="sudo env ${pg_env_str}docker compose"
  elif [ "$use_sudo" = "true" ]; then
    compose_cmd="sudo docker compose"
  else
    compose_cmd="${pg_env_str}docker compose"
  fi

  sudo_prefix=""
  if [ "$use_sudo" = "true" ]; then
    sudo_prefix="sudo "
  fi

  return 0
}

docker_profile_is_pg() {
  [[ "$1" == *-pg ]]
}

# Stop and remove any legacy SMA daemon containers whose container_name
# pre-dates the standardization on a single canonical `sma-ng` name.
# Earlier compose configs gave each profile its own container_name
# (sma-ng-{software,intel,nvidia}{,-pg}), so switching a host between
# profiles left the previous container running and `compose up -d
# sma-<new-profile>` failed with a port-bind conflict on 8585.
#
# With every variant now sharing container_name: sma-ng, compose's
# --force-recreate handles the in-profile case automatically. This
# helper only exists to clean up the legacy names on hosts that still
# carry them. Bounded to the historical SMA-owned names — never
# touches arbitrary user containers; sma-pgsql is preserved.
#
# Same SSH context requirements as ensure_remote_docker; respects
# deploy.use_sudo via the caller-populated sudo_prefix.
remove_stale_sma_containers() {
  local host="$1"
  local stale=(sma-ng-software sma-ng-software-pg sma-ng-intel sma-ng-intel-pg sma-ng-nvidia sma-ng-nvidia-pg)
  # shellcheck disable=SC2086,SC2029,SC2154  # ssh_opts must word-split for ssh; remote command intentionally expands client-side
  ssh $ssh_opts "$ssh_target" "bash -s" "${sudo_prefix:-}" "${stale[@]}" <<'REMOTE'
    set -euo pipefail
    sudo_prefix="$1"
    shift
    _run() {
      if [ -n "$sudo_prefix" ]; then
        sudo "$@"
      else
        "$@"
      fi
    }
    for name in "$@"; do
      if _run docker inspect "$name" >/dev/null 2>&1; then
        echo "  removing stale container: $name"
        _run docker rm -f "$name" >/dev/null
      fi
    done
REMOTE
}

run_remote_compose() {
  local host="$1" compose_args="$2"
  # shellcheck disable=SC2029,SC2086
  ssh $ssh_opts "$ssh_target" "cd $compose_dir && ${compose_cmd} ${compose_args}"
}

print_remote_container_summary() {
  local host="$1" name_filter="$2"
  # shellcheck disable=SC2029,SC2086
  ssh $ssh_opts "$ssh_target" \
    "${sudo_prefix}docker ps --filter name=${name_filter} --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'"
}

# resolve_image_ref [explicit-image-ref]
# Echoes the canonical "repo:tag" reference for the configured deploy
# image. Resolution order:
#   1. $1 (explicit override passed by a caller that already resolved a ref)
#   2. $IMAGE env var
#   3. deploy.image[+image_tag] from local.yml
#   4. ghcr.io/<deploy.gh_user>/sma-ng:<deploy.image_tag|latest>
#   5. ghcr.io/<gh api user>/sma-ng:<deploy.image_tag|latest>
# Returns non-zero with a stderr error when nothing resolvable.
resolve_image_ref() {
  local explicit="${1:-}" configured_image configured_tag gh_user tag
  if [ -n "$explicit" ]; then
    printf '%s\n' "$explicit"
    return
  fi
  if [ -n "${IMAGE:-}" ]; then
    printf '%s\n' "$IMAGE"
    return
  fi
  configured_image=$(lc deploy image "")
  configured_tag=$(lc deploy image_tag "")
  if [ -n "$configured_image" ]; then
    if [[ "$configured_image" == *:* ]] && [[ "${configured_image##*:}" != */* ]]; then
      printf '%s\n' "$configured_image"
      return
    fi
    tag="${configured_tag:-latest}"
    printf '%s:%s\n' "$configured_image" "$tag"
    return
  fi
  gh_user=$(lc deploy gh_user "")
  if [ -z "$gh_user" ] && command -v gh >/dev/null 2>&1; then
    gh_user=$(gh api user --jq '.login' 2>/dev/null || true)
  fi
  if [ -z "$gh_user" ]; then
    echo "ERROR: resolve_image_ref: set IMAGE=ghcr.io/<owner>/sma-ng:<tag> or deploy.gh_user in $LOCAL" >&2
    return 1
  fi
  tag="${configured_tag:-latest}"
  printf 'ghcr.io/%s/sma-ng:%s\n' "$gh_user" "$tag"
}

# registry_manifest_digest <image-ref>
# Echoes the OCI manifest digest (sha256:...) of <image-ref> as currently
# published in the registry. Uses `docker buildx imagetools inspect` which
# does not download layers — works against any reachable registry,
# including public GHCR (no auth) and authenticated GHCR (uses the
# operator's `docker login ghcr.io` credentials when private).
# Returns empty string + non-zero if the lookup fails.
registry_manifest_digest() {
  local image_ref="$1"
  if ! command -v docker >/dev/null 2>&1; then
    return 1
  fi
  docker buildx imagetools inspect "$image_ref" --format '{{.Manifest.Digest}}' 2>/dev/null
}

# running_container_image_digest <host> <container-name> <image-repo>
# SSH-queries <host> for <container-name>'s underlying image and returns
# the matching RepoDigest restricted to <image-repo>. Echoes just the
# sha256:... portion (matches registry_manifest_digest output). Empty
# string + non-zero on lookup failure.
running_container_image_digest() {
  local host="$1" container_name="$2" image_repo="$3"
  local cmd="${sudo_prefix}docker inspect --format='{{.Image}}' ${container_name} 2>/dev/null"
  local image_id
  image_id=$(run_remote_command "$host" "$cmd" 2>/dev/null | tr -d '\r' | head -n1) || return 1
  if [ -z "$image_id" ]; then
    return 1
  fi
  # Get every RepoDigest for the image, then filter to the requested repo.
  local digest_cmd="${sudo_prefix}docker image inspect --format='{{range .RepoDigests}}{{println .}}{{end}}' ${image_id} 2>/dev/null"
  run_remote_command "$host" "$digest_cmd" 2>/dev/null \
    | tr -d '\r' \
    | awk -v repo="${image_repo}@" -F@ '$0 ~ "^"repo"sha256:" {print $2; exit}'
}

# verify_remote_image_current <host> <container-name> <image-ref>
# Compares the registry's current manifest digest for <image-ref> with the
# digest of the image actually backing <container-name> on <host>. Logs a
# pass / fail line and returns 0 if they match (or if a lookup failed and
# we can't tell — never block the deploy on a verification hiccup).
verify_remote_image_current() {
  local host="$1" container_name="$2" image_ref="$3"
  local image_repo="${image_ref%:*}"
  local registry_digest running_digest
  registry_digest=$(registry_manifest_digest "$image_ref" || true)
  running_digest=$(running_container_image_digest "$host" "$container_name" "$image_repo" || true)
  if [ -z "$registry_digest" ] || [ -z "$running_digest" ]; then
    echo "  WARNING: [$host] could not verify image freshness (registry='${registry_digest:-unknown}' running='${running_digest:-unknown}')" >&2
    return 0
  fi
  if [ "$registry_digest" = "$running_digest" ]; then
    echo "==> [$host] image up to date: ${image_ref} @ ${registry_digest}"
    return 0
  fi
  echo "  WARNING: [$host] running image differs from registry :latest" >&2
  echo "           registry: $registry_digest" >&2
  echo "           running:  $running_digest" >&2
  return 1
}

run_remote_command() {
  local host="$1" command="$2"
  # shellcheck disable=SC2029,SC2086  # dir/command_env/command expand locally so the remote shell receives the composed command.
  ssh $ssh_opts "$ssh_target" "cd $dir && PATH=/usr/bin:/usr/local/bin:\$PATH $command_env $command"
}

# Idempotently install Docker (Engine + Compose plugin + buildx) on a remote
# host via the official Docker apt repo when `docker` is not on PATH. Returns
# 0 if Docker is already installed or installs successfully; 1 on failure.
# Requires `init_host_context` (or equivalent) to have run first so ssh_opts
# and ssh_target are populated for this host. Each command inside the install
# heredoc carries an explicit `sudo` so the helper works regardless of how
# the calling task invokes the remote shell.
ensure_remote_docker() {
  local host="$1"
  # shellcheck disable=SC2086,SC2029,SC2154  # ssh_opts/ssh_target populated by the caller
  if ssh $ssh_opts "$ssh_target" "command -v docker >/dev/null 2>&1"; then
    return 0
  fi
  echo "==> [$host] docker not found — installing via the official Docker apt repo"
  # shellcheck disable=SC2086,SC2029  # ssh_opts must word-split for ssh
  ssh $ssh_opts "$ssh_target" "bash -s" <<'REMOTE'
    set -euo pipefail
    if ! command -v apt-get >/dev/null 2>&1; then
      echo '  ERROR: apt-get not found — cannot install Docker on this host' >&2
      exit 1
    fi
    sudo apt-get install -y ca-certificates curl
    sudo install -m 0755 -d /etc/apt/keyrings
    . /etc/os-release
    sudo curl -fsSL "https://download.docker.com/linux/${ID}/gpg" -o /etc/apt/keyrings/docker.asc
    sudo chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${ID} ${VERSION_CODENAME:-${UBUNTU_CODENAME}} stable" \
      | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
    sudo apt-get update
    sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
REMOTE
}

# capture_daemon_status host outfile
# Writes the daemon's authenticated /status JSON (version, commit) for the host
# to outfile. Returns non-zero, leaving no file, when the daemon does not
# answer. The API key travels on ssh stdin (curl -K -), never in argv. Needs
# init_docker_host_context to have run for the host.
capture_daemon_status() {
  local host="$1" out="$2" port key body
  port=$($cfg daemon_port 8585)
  key=$($cfg daemon_api_key "")
  if [ -n "$key" ]; then
    body=$(printf 'header = "X-API-Key: %s"\n' "$key" |
      run_remote_command "$host" "curl -sf -m 10 -K - http://127.0.0.1:${port}/status") || return 1
  else
    body=$(run_remote_command "$host" "curl -sf -m 10 http://127.0.0.1:${port}/status") || return 1
  fi
  [ -n "$body" ] || return 1
  printf '%s\n' "$body" >"$out"
}

# remote_quadlet_unit <host>
#
# Prints the Quadlet file that makes systemd run sma-ng through Podman on the
# host, or nothing when there is none. Such a host needs no Docker: a compose
# deploy would start a second daemon on the same port and data. Fails when the
# host cannot be asked, so callers never take that for "no Quadlet".
# Requires ssh_opts/ssh_target to be set.
remote_quadlet_unit() {
  # shellcheck disable=SC2086  # ssh_opts must word-split for ssh
  ssh $ssh_opts "$ssh_target" 'if command -v systemctl >/dev/null 2>&1; then systemctl show -p SourcePath --value sma-ng.service; fi' \
    | tr -d '\r' | { grep -E '/containers/systemd/' || true; }
}
