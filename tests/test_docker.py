"""Tests for Docker configuration files: Dockerfile, docker-compose.yml,
.dockerignore, and .github/workflows/docker.yml.

All tests are static — no Docker daemon required.
"""

import json
import os
import re
import shutil
import subprocess

import pytest
import yaml

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(name):
  with open(os.path.join(PROJECT_ROOT, name)) as f:
    return f.read()


def _load_yaml(name):
  with open(os.path.join(PROJECT_ROOT, name)) as f:
    return yaml.safe_load(f)


# ──────────────────────────────────────────────────────────────────────────────
# Dockerfile — structural parsing helpers
# ──────────────────────────────────────────────────────────────────────────────


def _parse_dockerfile(text):
  """Return a list of (instruction, rest) tuples, stripping comments and
  joining continuation lines (backslash at end of line)."""
  # Join continuation lines
  joined = re.sub(r"\\\n", " ", text)
  instructions = []
  for line in joined.splitlines():
    line = line.strip()
    if not line or line.startswith("#"):
      continue
    parts = line.split(None, 1)
    if parts:
      instructions.append((parts[0].upper(), parts[1] if len(parts) > 1 else ""))
  return instructions


def _stages(instructions):
  """Return list of stage names from FROM … AS … lines."""
  stages = []
  for instr, rest in instructions:
    if instr == "FROM":
      m = re.search(r"\bAS\s+(\S+)", rest, re.IGNORECASE)
      if m:
        stages.append(m.group(1))
  return stages


def _instructions_of(instr_type, instructions):
  return [rest for i, rest in instructions if i == instr_type]


# ──────────────────────────────────────────────────────────────────────────────
# Dockerfile tests
# ──────────────────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def dockerfile():
  return _parse_dockerfile(_read("docker/Dockerfile"))


@pytest.fixture(scope="module")
def dockerfile_raw():
  return _read("docker/Dockerfile")


@pytest.fixture(scope="module")
def entrypoint_raw():
  return _read("docker/docker-entrypoint.sh")


class TestDockerfileStages:
  def test_three_named_stages(self, dockerfile):
    assert _stages(dockerfile) == ["ffmpeg-builder", "python-builder", "runtime"]

  def test_ffmpeg_builder_from_ubuntu(self, dockerfile_raw):
    assert re.search(r"^FROM ubuntu:26\.04@sha256:[0-9a-f]{64} AS ffmpeg-builder$", dockerfile_raw, re.M)

  def test_base_image_pinned_by_digest(self, dockerfile_raw):
    # Literal digest in every FROM (Renovate cannot update ARG-substituted bases),
    # and the same digest in all three stages.
    digests = re.findall(r"^FROM ubuntu:26\.04@(sha256:[0-9a-f]{64}) AS ", dockerfile_raw, re.M)
    assert len(digests) == 3 and len(set(digests)) == 1
    assert "${UBUNTU_IMAGE}" not in dockerfile_raw

  def test_python_builder_from_ubuntu(self, dockerfile_raw):
    assert re.search(r"^FROM ubuntu:26\.04@sha256:[0-9a-f]{64} AS python-builder$", dockerfile_raw, re.M)

  def test_runtime_from_ubuntu(self, dockerfile_raw):
    assert re.search(r"^FROM ubuntu:26\.04@sha256:[0-9a-f]{64} AS runtime$", dockerfile_raw, re.M)

  def test_runtime_copies_ffmpeg_from_builder(self, dockerfile_raw):
    assert "--from=ffmpeg-builder" in dockerfile_raw
    assert "/usr/local/bin/ffmpeg" in dockerfile_raw
    assert "/usr/local/bin/ffprobe" in dockerfile_raw

  def test_runtime_copies_python_packages_from_builder(self, dockerfile_raw):
    assert "--from=python-builder" in dockerfile_raw


class TestDockerfileFFmpegBuild:
  def test_ffmpeg_version_arg_defined(self, dockerfile_raw):
    assert "ARG FFMPEG_VERSION=9.1" in dockerfile_raw.splitlines()

  def test_enable_vaapi(self, dockerfile_raw):
    assert "--enable-vaapi" in dockerfile_raw

  def test_enable_nvenc(self, dockerfile_raw):
    # NVENC/NVDEC enabled via ffnvcodec headers (--enable-ffnvcodec covers both)
    assert "--enable-ffnvcodec" in dockerfile_raw

  def test_enable_ffnvcodec(self, dockerfile_raw):
    assert "--enable-ffnvcodec" in dockerfile_raw

  def test_cuda_scaler_built_with_clang(self, dockerfile_raw):
    # scale_cuda needs CUDA kernels compiled by clang (--enable-cuda-llvm); FFmpeg 9 removed scale_npp.
    assert "--enable-cuda-llvm" in dockerfile_raw
    assert re.search(r"^\s+clang \\$", dockerfile_raw, re.MULTILINE)

  def test_nv_codec_headers_pinned_to_sdk_13_0(self, dockerfile_raw):
    # SDK 13.0 keeps the NVENC driver floor at 570; 13.1 headers would raise it to 610.
    assert "ARG NV_CODEC_HEADERS_VERSION=n13.0.19.1" in dockerfile_raw.splitlines()

  def test_enable_libvpl_for_qsv(self, dockerfile_raw):
    assert "--enable-libvpl" in dockerfile_raw

  def test_enable_vulkan(self, dockerfile_raw):
    assert "--enable-vulkan" in dockerfile_raw
    for pkg in ("libvulkan-dev", "glslang-tools", "spirv-headers", "libvulkan1", "mesa-vulkan-drivers"):
      assert pkg in dockerfile_raw

  def test_lavapipe_icd_removed(self, dockerfile_raw):
    # FFmpeg picks Vulkan device 0 by default; the CPU driver has no video queues.
    assert "rm -f /usr/share/vulkan/icd.d/lvp_icd*.json" in dockerfile_raw

  def test_enable_libdrm(self, dockerfile_raw):
    assert "--enable-libdrm" in dockerfile_raw

  def test_static_enabled_shared_disabled(self, dockerfile_raw):
    assert "--enable-static" in dockerfile_raw
    assert "--disable-shared" in dockerfile_raw

  def test_gpl_and_version3_enabled(self, dockerfile_raw):
    assert "--enable-gpl" in dockerfile_raw
    # version3 enables additional LGPL-v3 codecs; nonfree intentionally omitted
    # (fdk-aac is non-free and not in Debian main)
    assert "--enable-version3" in dockerfile_raw

  def test_core_codecs_enabled(self, dockerfile_raw):
    for flag in ("--enable-libx264", "--enable-libx265", "--enable-libopus", "--enable-libvorbis", "--enable-libvpx"):
      assert flag in dockerfile_raw, f"Missing codec flag: {flag}"

  def test_av1_codecs_enabled(self, dockerfile_raw):
    for flag in ("--enable-libaom", "--enable-libdav1d", "--enable-libsvtav1"):
      assert flag in dockerfile_raw, f"Missing AV1 flag: {flag}"

  def test_subtitle_support(self, dockerfile_raw):
    assert "--enable-libass" in dockerfile_raw

  def test_openssl_for_https(self, dockerfile_raw):
    assert "--enable-openssl" in dockerfile_raw

  def test_binaries_stripped(self, dockerfile_raw):
    assert "strip /usr/local/bin/ffmpeg /usr/local/bin/ffprobe" in dockerfile_raw

  def test_nv_codec_headers_installed(self, dockerfile_raw):
    assert "nv-codec-headers" in dockerfile_raw

  def test_build_deps_include_vaapi_headers(self, dockerfile_raw):
    assert "libva-dev" in dockerfile_raw

  def test_build_deps_include_vpl_headers(self, dockerfile_raw):
    assert "libvpl-dev" in dockerfile_raw

  def test_intel_graphics_ppa_added_before_vpl_headers(self, dockerfile_raw):
    ppa_idx = dockerfile_raw.index("add-apt-repository ppa:kobuk-team/intel-graphics")
    vpl_idx = dockerfile_raw.index("libvpl-dev")
    assert ppa_idx < vpl_idx

  def test_apt_state_lives_in_cache_mounts(self, dockerfile_raw):
    # Every RUN that calls apt-get mounts the package lists and .deb cache, so
    # neither lands in a layer and rebuilds reuse the downloads.
    runs = [r for r in re.split(r"\n(?=RUN )", dockerfile_raw) if r.startswith("RUN ") and "apt-get update" in r]
    assert len(runs) == 3
    for run in runs:
      assert "--mount=type=cache,id=apt-cache-${TARGETARCH},target=/var/cache/apt,sharing=locked" in run
      assert "target=/var/lib/apt/lists,sharing=locked" in run
    # The shipped image keeps Ubuntu's docker-clean apt config.
    runtime = dockerfile_raw[dockerfile_raw.index("AS runtime") :]
    assert "rm -f /etc/apt/apt.conf.d/docker-clean" not in runtime
    assert "mv /tmp/docker-clean /etc/apt/apt.conf.d/docker-clean" in runtime
    assert "pip install --no-cache-dir --no-deps" in runtime


class TestDockerfileRuntime:
  def test_gpu_runtime_libs_present(self, dockerfile_raw):
    for lib in ("libva2", "libva-drm2", "libdrm2", "libvpl2"):
      assert lib in dockerfile_raw, f"Missing GPU runtime lib: {lib}"

  def test_intel_qsv_runtime_mfx_packages_present(self, dockerfile_raw):
    assert "libmfx-gen1" in dockerfile_raw

  def test_python_comes_from_mise_toml(self, dockerfile_raw):
    # One interpreter version for dev, CI and the image: mise.toml.
    assert "COPY mise.toml ./" in dockerfile_raw
    assert "mise install python" in dockerfile_raw
    assert "COPY --from=python-builder /opt/mise /opt/mise" in dockerfile_raw
    assert "python3-venv" not in dockerfile_raw

  def test_mise_python_chain_to_venv(self, dockerfile_raw, dockerignore):
    # mise data dir -> stable symlink -> venv built from it; runtime has no system python3.
    assert "MISE_DATA_DIR=/opt/mise" in dockerfile_raw
    assert 'ln -s "$(mise where python)" /opt/mise/python' in dockerfile_raw
    assert "/opt/mise/python/bin/python3 -m venv /venv" in dockerfile_raw
    assert "COPY --from=python-builder /venv /venv" in dockerfile_raw
    ignored = [line.strip() for line in dockerignore.splitlines()]
    assert not any(line.lstrip("!/") == "mise.toml" and not line.startswith("!") for line in ignored)
    assert not any(line in ("*.toml", "mise.*") for line in ignored)

  def test_intel_gpu_tools_installed(self, dockerfile_raw):
    assert "intel-gpu-tools" in dockerfile_raw

  def test_intel_opencl_runtime_installed(self, dockerfile_raw):
    assert "intel-opencl-icd" in dockerfile_raw

  def test_intel_non_free_va_driver_installed(self, dockerfile_raw):
    assert "intel-media-va-driver-non-free" in dockerfile_raw

  def test_i965_shader_package_installed(self, dockerfile_raw):
    assert "i965-va-driver-shaders" in dockerfile_raw

  def test_runtime_ppa_added_before_intel_runtime_packages(self, dockerfile_raw):
    runtime_ppa_idx = dockerfile_raw.rindex("add-apt-repository ppa:kobuk-team/intel-graphics")
    non_free_idx = dockerfile_raw.rindex("intel-media-va-driver-non-free")
    assert runtime_ppa_idx < non_free_idx

  def test_tini_installed(self, dockerfile_raw):
    assert "tini" in dockerfile_raw

  def test_runtime_drops_to_ubuntu_via_setpriv(self, dockerfile_raw, entrypoint_raw):
    # The entrypoint starts as root so it can reconcile /dev/dri device GIDs
    # at startup, then drops privileges to the built-in `ubuntu` user
    # (UID/GID 1000) via setpriv, preserving the supplementary GIDs from `group_add`.
    assert "USER ubuntu" not in dockerfile_raw
    assert "util-linux" in dockerfile_raw
    assert "setpriv --reuid=ubuntu --regid=ubuntu --groups" in entrypoint_raw
    # --init-groups would rebuild groups from /etc/group and drop group_add GIDs.
    assert "exec setpriv --reuid=ubuntu --regid=ubuntu --init-groups" not in entrypoint_raw

  def test_render_group_created_with_fixed_gid(self, dockerfile_raw):
    assert "getent group render" in dockerfile_raw
    assert "groupadd -g 992 render" in dockerfile_raw

  def test_entrypoint_gid_fixup_is_opt_in(self, entrypoint_raw):
    """The /dev/dri GID reconciliation block must be gated behind
    SMA_ENTRYPOINT_FIX_GIDS=1 (T6). The default path is declarative
    `group_add` in docker-compose.yml; the entrypoint block is the
    bare-`docker run` fallback only."""
    assert "SMA_ENTRYPOINT_FIX_GIDS" in entrypoint_raw
    # Make sure the guard is wrapped around the /dev/dri loop, not the
    # chown of /config/logs.
    assert "SMA_ENTRYPOINT_FIX_GIDS:-0" in entrypoint_raw

  def test_ubuntu_user_added_to_render_group(self, dockerfile_raw):
    assert "usermod -aG render ubuntu" in dockerfile_raw

  def test_no_user_directive(self, dockerfile):
    # The container starts as root so the entrypoint can reconcile /dev/dri
    # device GIDs and add the runtime user to the matching host groups before
    # dropping privileges via setpriv. A USER directive would prevent that.
    assert _instructions_of("USER", dockerfile) == []

  def test_port_8585_exposed(self, dockerfile):
    exposed = _instructions_of("EXPOSE", dockerfile)
    assert any("8585" in p for p in exposed)

  def test_volumes_declared(self, dockerfile):
    volumes = _instructions_of("VOLUME", dockerfile)
    assert any("/config" in v for v in volumes)
    assert any("/logs" in v for v in volumes)
    assert any("/data" in v for v in volumes)

  def test_healthcheck_present(self, dockerfile):
    assert any(i == "HEALTHCHECK" for i, _ in dockerfile)

  def test_healthcheck_uses_helper_script(self, dockerfile, dockerfile_raw):
    # No inline `python3 -c` in the Dockerfile: the probe lives in a shipped helper.
    health = next(rest for i, rest in dockerfile if i == "HEALTHCHECK")
    assert "scripts/docker_healthcheck.py" in health
    assert "python3 -c" not in dockerfile_raw
    assert "/health" in _read("scripts/docker_healthcheck.py")

  def test_healthcheck_helper_exit_codes(self):
    import importlib.util
    from unittest import mock

    spec = importlib.util.spec_from_file_location("docker_healthcheck", os.path.join(PROJECT_ROOT, "scripts", "docker_healthcheck.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ok = mock.MagicMock()
    ok.__enter__.return_value.status = 200
    with mock.patch.object(mod.urllib.request, "urlopen", return_value=ok) as urlopen:
      assert mod.main(["x", "9999"]) == 0
      assert urlopen.call_args[0][0] == "http://localhost:9999/health"
    with mock.patch.object(mod.urllib.request, "urlopen", side_effect=OSError("down")):
      assert mod.main(["x"]) == 1

  def test_inline_python_hook_fails_closed_and_covers_all_shell(self):
    cfg = _load_yaml(".pre-commit-config.yaml")
    hook = next(h for repo in cfg["repos"] for h in repo["hooks"] if h["id"] == "no-inline-python-in-shell")
    assert "rg " not in hook["entry"]
    assert "grep -nE" in hook["entry"]
    pattern = re.compile(hook["files"])
    for path in ("triggers/sonarr/x.sh", "setup/sma-host.sh", "docker/Dockerfile", ".mise/tasks/dev/lint"):
      assert pattern.search(path), path

  def test_entrypoint_uses_tini(self, dockerfile):
    entrypoints = _instructions_of("ENTRYPOINT", dockerfile)
    assert any("tini" in e for e in entrypoints)

  def test_cmd_runs_daemon(self, dockerfile):
    cmds = _instructions_of("CMD", dockerfile)
    assert any("daemon.py" in c for c in cmds)

  def test_cmd_binds_all_interfaces(self, dockerfile_raw):
    assert "--host 0.0.0.0" in dockerfile_raw
    assert "SMA_DAEMON_HOST" not in dockerfile_raw

  def test_cmd_includes_config_and_logs_paths(self, dockerfile_raw):
    assert "--daemon-config /config/sma-ng.yml" in dockerfile_raw
    assert "--logs-dir /logs" in dockerfile_raw

  def test_no_sma_config_env_in_image(self, dockerfile_raw):
    assert "SMA_CONFIG=" not in dockerfile_raw

  def test_no_uid_gid_args(self, dockerfile):
    # ubuntu:26.04 built-in 'ubuntu' user is used directly; ARG UID/GID
    # are not needed and should not be present.
    args = _instructions_of("ARG", dockerfile)
    assert not any("UID" in a for a in args)
    assert not any("GID" in a for a in args)

  def test_python_unbuffered(self, dockerfile_raw):
    assert "PYTHONUNBUFFERED=1" in dockerfile_raw

  def test_workdir_is_app(self, dockerfile):
    workdirs = _instructions_of("WORKDIR", dockerfile)
    assert "/app" in workdirs

  def test_repo_entry_scripts_rewrite_shebangs_for_container_venv(self, dockerfile_raw):
    assert "#!/opt/sma/venv/bin/python3" in dockerfile_raw
    assert "#!/venv/bin/python3" in dockerfile_raw
    assert "daemon.py" in dockerfile_raw
    assert "manual.py" in dockerfile_raw
    assert "rename.py" in dockerfile_raw


# ──────────────────────────────────────────────────────────────────────────────
# docker-compose.yml tests
# ──────────────────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def compose():
  return _load_yaml("docker/docker-compose.yml")


class TestComposeBaseService:
  def test_software_service_exists(self, compose):
    assert "sma-software" in compose["services"]

  def test_image_from_ghcr(self, compose):
    # Services pull from GHCR; no local build context in docker-compose.yml.
    image = compose["services"]["sma-software"]["image"]
    assert "ghcr.io" in image

  def test_port_8585_mapped(self, compose):
    ports = compose["services"]["sma-software"]["ports"]
    assert any("8585" in str(p) for p in ports)

  def test_config_volume_mounted(self, compose):
    volumes = compose["services"]["sma-software"]["volumes"]
    assert any("/config" in str(v) for v in volumes)

  def test_logs_volume_mounted(self, compose):
    volumes = compose["services"]["sma-software"]["volumes"]
    assert any("/logs" in str(v) for v in volumes)

  def test_data_volume_mounted_for_sqlite(self, compose):
    volumes = compose["services"]["sma-software"]["volumes"]
    # Tolerate an optional propagation flag (e.g. `:rslave`) appended
    # to the mount spec; the host:container pair is what matters.
    assert any(str(v).split(":")[:2] == ["/opt/sma/data", "/data"] for v in volumes)

  def test_media_volume_mounted(self, compose):
    volumes = compose["services"]["sma-software"]["volumes"]
    assert any("/mnt" in str(v) for v in volumes)

  def test_sma_config_env_not_set(self, compose):
    env = compose["services"]["sma-software"].get("environment", {}) or {}
    assert "SMA_CONFIG" not in str(env)

  def test_restart_policy(self, compose):
    assert compose["services"]["sma-software"]["restart"] == "unless-stopped"

  def test_env_file_configured(self, compose):
    env_file = compose["services"]["sma-software"]["env_file"]
    assert any("daemon.env" in str(e) for e in env_file)


class TestDockerfileLockedDependencies:
  def test_image_installs_from_hashed_locks(self, dockerfile_raw):
    assert "COPY setup/requirements.lock setup/requirements-build.lock ./" in dockerfile_raw
    assert "pip install --require-hashes --no-deps -r requirements-build.lock" in dockerfile_raw
    assert "pip install --require-hashes --no-warn-script-location -r requirements.lock" in dockerfile_raw

  def test_pip_tooling_not_upgraded_unpinned(self, dockerfile_raw):
    assert "--upgrade pip" not in dockerfile_raw
    assert "-r requirements.txt" not in dockerfile_raw

  def test_lock_changes_trigger_image_build_and_cache_key(self, docker_workflow):
    assert "setup/requirements*.lock" in str(docker_workflow)
    script = _read("scripts/ci-image-changed.sh")
    assert "requirements(-build)?\\.lock" in script

  def test_lock_task_exists(self):
    task = os.path.join(PROJECT_ROOT, ".mise", "tasks", "deps", "lock")
    assert os.access(task, os.X_OK)
    text = _read(".mise/tasks/deps/lock")
    assert "#MISE description=" in text and "--generate-hashes" in text


class TestDockerfileAppOwnership:
  def test_app_not_rechowned(self, dockerfile):
    # COPY --chown already owns /app; a recursive chown would store the tree twice in the layers.
    for instr, rest in dockerfile:
      if instr == "RUN" and "chown -R" in rest:
        assert "/app" not in rest.split("chown -R", 1)[1]

  def test_app_config_and_logs_writable_by_ubuntu(self, dockerfile):
    # resources.log creates /app/config and /app/logs at import; /app itself stays root-owned.
    run = next(rest for i, rest in dockerfile if i == "RUN" and "mkdir -p" in rest and "/app/config" in rest)
    assert "/app/logs" in run
    assert "chown ubuntu:ubuntu /app/config /app/logs" in run

  def test_smoke_task_imports_daemon_as_runtime_user(self):
    smoke = _read(".mise/tasks/build/smoke")
    assert "--user ubuntu" in smoke
    assert "import resources.daemon" in smoke

  def test_pip_install_build_artifacts_removed(self, dockerfile):
    run = next(rest for i, rest in dockerfile if i == "RUN" and "pip install" in rest and "/app" in rest and "--no-deps" in rest)
    assert "rm -rf /app/build /app/*.egg-info" in run

  def test_rewritten_entry_scripts_stay_owned_by_ubuntu(self, dockerfile):
    run = next(rest for i, rest in dockerfile if i == "RUN" and "#!/venv/bin/python3" in rest)
    assert "chown ubuntu:ubuntu" in run


class TestComposeSharedAnchor:
  def test_every_service_merges_the_shared_block(self, compose):
    shared = compose["x-sma-common"]
    raw = _read("docker/docker-compose.yml")
    assert raw.count("    <<: *sma\n") == len(compose["services"]) == 6
    for name, service in compose["services"].items():
      for key in ("image", "restart", "stop_grace_period", "ports", "volumes", "env_file", "networks"):
        assert service[key] == shared[key], (name, key)
      assert service["profiles"]


class TestComposeAppArmor:
  def test_no_profile_disables_apparmor(self, compose):
    # apparmor=unconfined is a nested-LXC workaround; it is opt-in via the override example.
    for name, service in compose["services"].items():
      assert "apparmor=unconfined" not in (service.get("security_opt") or []), name

  def test_override_example_documents_opt_in(self):
    example = _read("docker/docker-compose.override.yml.example")
    for name in _load_yaml("docker/docker-compose.yml")["services"]:
      assert f"{name}:" in example
    assert "apparmor=unconfined" in example
    assert "LXC" in example
    assert "services: {}" in example  # copying it unchanged must stay a valid no-op

  def test_deployment_docs_explain_opt_in(self):
    doc = _read("docs/deployment.md")
    assert "AppArmor on nested LXC hosts" in doc
    assert "docker-compose.override.yml" in doc


class TestComposeGpuProfiles:
  def test_nvidia_profile_exists(self, compose):
    assert "sma-nvidia" in compose["services"]
    assert "nvidia" in compose["services"]["sma-nvidia"]["profiles"]
    assert "sma-nvidia-pg" in compose["services"]
    assert "nvidia-pg" in compose["services"]["sma-nvidia-pg"]["profiles"]

  def test_nvidia_gpu_reservation(self, compose):
    devices = compose["services"]["sma-nvidia"]["deploy"]["resources"]["reservations"]["devices"]
    assert any(d.get("driver") == "nvidia" for d in devices)
    devices_pg = compose["services"]["sma-nvidia-pg"]["deploy"]["resources"]["reservations"]["devices"]
    assert any(d.get("driver") == "nvidia" for d in devices_pg)

  def test_nvidia_capabilities_include_video(self, compose):
    devices = compose["services"]["sma-nvidia"]["deploy"]["resources"]["reservations"]["devices"]
    caps = devices[0]["capabilities"]
    assert "video" in caps

  def test_nvidia_env_vars_set(self, compose):
    env = compose["services"]["sma-nvidia"]["environment"]
    env_str = str(env)
    assert "NVIDIA_VISIBLE_DEVICES" in env_str
    assert "NVIDIA_DRIVER_CAPABILITIES" in env_str
    env_pg = compose["services"]["sma-nvidia-pg"]["environment"]
    assert "NVIDIA_VISIBLE_DEVICES" in str(env_pg)

  def test_intel_profile_exists(self, compose):
    assert "sma-intel" in compose["services"]
    assert "intel" in compose["services"]["sma-intel"]["profiles"]
    assert "sma-intel-pg" in compose["services"]
    assert "intel-pg" in compose["services"]["sma-intel-pg"]["profiles"]

  def test_daemon_services_pin_stable_hostname(self, compose):
    # Each profile must declare an explicit hostname so socket.gethostname()
    # remains stable across container recreates.
    for service_name in (
      "sma-software",
      "sma-software-pg",
      "sma-nvidia",
      "sma-nvidia-pg",
      "sma-intel",
      "sma-intel-pg",
    ):
      hostname = compose["services"][service_name].get("hostname")
      assert hostname, f"{service_name} is missing a hostname pin"
      assert "SMA_NODE_NAME" not in hostname

  def test_intel_maps_whole_dri_tree(self, compose):
    # SR-IOV guests may expose the VF as card1/renderD129; fixed card0/renderD128
    # mappings miss it, so both Intel profiles map the whole /dev/dri tree.
    for service in ("sma-intel", "sma-intel-pg"):
      assert compose["services"][service]["devices"] == ["/dev/dri:/dev/dri"], service

  @pytest.mark.parametrize("base", ["software", "intel", "nvidia"])
  def test_pg_profile_is_same_container_as_base(self, compose, base):
    # daemon.db_url picks the database; -pg profiles differ only by profile name.
    plain = {k: v for k, v in compose["services"]["sma-" + base].items() if k != "profiles"}
    pg = {k: v for k, v in compose["services"]["sma-%s-pg" % base].items() if k != "profiles"}
    assert plain == pg

  def test_intel_declarative_group_add(self, compose):
    """Intel profiles ship declarative group_add for /dev/dri access.

    The container's ubuntu user joins the host's `video` and `render`
    groups (and the image's baked-in numeric 992 fallback for hosts
    where neither group name exists). This replaces the prior
    root-mode entrypoint GID reconciliation, which is now opt-in via
    SMA_ENTRYPOINT_FIX_GIDS=1.
    """
    for svc in ("sma-intel", "sma-intel-pg"):
      groups = compose["services"][svc].get("group_add") or []
      assert "video" in groups, "%s missing 'video' group_add" % svc
      assert "render" in groups, "%s missing 'render' group_add" % svc
      assert "992" in groups, "%s missing numeric '992' render-GID fallback" % svc

  def test_software_profiles_exist(self, compose):
    assert "software" in compose["services"]["sma-software"]["profiles"]
    assert "software-pg" in compose["services"]["sma-software-pg"]["profiles"]


class TestComposePostgres:
  def test_no_bundled_postgres_service(self, compose):
    assert "sma-pgsql" not in compose["services"]

  def test_sma_daemon_services_share_canonical_container_name(self, compose):
    # All SMA daemon variants resolve to a single container named
    # `sma-ng` regardless of profile, so switching a host's profile
    # in setup/local.yml just replaces the same container in place
    # rather than leaving stale per-profile containers around.
    sma_services = (
      "sma-software",
      "sma-software-pg",
      "sma-intel",
      "sma-intel-pg",
      "sma-nvidia",
      "sma-nvidia-pg",
    )
    for svc in sma_services:
      assert compose["services"][svc].get("container_name") == "sma-ng", f"{svc} should have container_name=sma-ng for cross-profile reuse"

  def test_no_profiles_depend_on_bundled_postgres(self, compose):
    for svc in ("sma-software-pg", "sma-intel-pg", "sma-nvidia-pg"):
      assert "depends_on" not in compose["services"][svc]
    for svc in ("sma-software", "sma-intel", "sma-nvidia"):
      assert "depends_on" not in compose["services"][svc]

  def test_non_pg_profiles_do_not_set_db_url_env(self, compose):
    for svc in ("sma-software", "sma-intel", "sma-nvidia"):
      svc_def = compose["services"][svc]
      env = svc_def.get("environment", {}) or {}
      assert "SMA_DAEMON_DB_URL" not in env
      assert "SMA_DB_URL" not in env
      env_files = svc_def.get("env_file", [])
      assert any(
        (isinstance(ef, dict) and ef.get("path") in ("/opt/sma/config/daemon.env", "../config/daemon.env")) or ef in ("/opt/sma/config/daemon.env", "../config/daemon.env") for ef in env_files
      )
      assert any(str(v).split(":")[:2] == ["/opt/sma/data", "/data"] for v in svc_def["volumes"])

  def test_pg_profiles_do_not_set_db_url_env(self, compose):
    for svc in ("sma-software-pg", "sma-intel-pg", "sma-nvidia-pg"):
      env = compose["services"][svc].get("environment", {}) or {}
      assert "SMA_DAEMON_DB_URL" not in env


# ──────────────────────────────────────────────────────────────────────────────
# .dockerignore tests
# ──────────────────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def dockerignore():
  return _read(".dockerignore")


def _allowed_entries(dockerignore):
  lines = [line.strip() for line in dockerignore.splitlines()]
  lines = [line for line in lines if line and not line.startswith("#")]
  return {line[1:].rstrip("/") for line in lines if line.startswith("!")}, lines


class TestDockerignore:
  def test_default_deny_allow_list(self, dockerignore):
    # `*` first, then explicit re-includes: dev dirs, agent dirs and staged secrets stay out of the context.
    _, lines = _allowed_entries(dockerignore)
    assert lines[0] == "*"

  def test_dockerfile_copy_sources_are_allowed(self, dockerfile, dockerignore):
    allowed, _ = _allowed_entries(dockerignore)
    sources = []
    for instr, rest in dockerfile:
      if instr != "COPY" or "--from=" in rest:
        continue
      args = [a for a in rest.split() if not a.startswith("--")]
      sources.extend(args[:-1])
    assert sources
    for src in sources:
      if src == ".":
        continue  # the context root itself; the allow-list decides its content
      assert src.rstrip("/") in allowed or src.split("/")[0] in allowed, src

  @pytest.mark.parametrize(
    "path",
    ["daemon.py", "manual.py", "rename.py", "repair.py", "converter", "resources", "autoprocess", "triggers", "setup", "scripts"]
    + ["docs", "CHANGELOG.md", "pyproject.toml", "mise.toml", "README.md", "license.md", "sma-webhook.sh", "logo.png"],
  )
  def test_runtime_paths_allowed(self, dockerignore, path):
    allowed, _ = _allowed_entries(dockerignore)
    assert path in allowed

  @pytest.mark.parametrize(
    "path",
    [".git", ".worktrees", ".plane", ".codegraph", ".deploy-staging", ".gstack", ".omnigent", ".polly", ".agents", ".grok", ".mise"]
    + [".mcp.json", "cov.json", "config", "tests", "venv", ".claude", ".codex", ".github"],
  )
  def test_dev_and_secret_paths_not_allowed(self, dockerignore, path):
    allowed, _ = _allowed_entries(dockerignore)
    assert path not in allowed

  def test_excludes_pycache_and_bytecode(self, dockerignore):
    assert "**/__pycache__" in dockerignore
    assert "**/*.py[cod]" in dockerignore

  def test_excludes_operator_local_overrides(self, dockerignore):
    assert "setup/local.yml" in dockerignore

  def test_ships_operator_docs_and_changelog(self, dockerignore):
    # The daemon renders docs/*.md and CHANGELOG.md at /docs — excluding
    # them from the image breaks the docs webui in production.
    allowed, _ = _allowed_entries(dockerignore)
    assert {"docs", "CHANGELOG.md"} <= allowed

  def test_excludes_planning_docs(self, dockerignore):
    lines = [line.strip() for line in dockerignore.splitlines()]
    assert "docs/prps/" in lines
    assert "docs/tasks/" in lines


# ──────────────────────────────────────────────────────────────────────────────
# .github/workflows/docker.yml tests
# ──────────────────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def docker_workflow():
  return _load_yaml(".github/workflows/docker.yml")


class TestDockerWorkflow:
  def test_main_image_waits_for_passing_ci(self, docker_workflow):
    # PyYAML parses bare 'on' key as boolean True. The main image is built only
    # by ci.yml calling this workflow on a push, after test and lint passed and
    # only when image-affecting files changed.
    triggers = docker_workflow[True]
    assert set(triggers) == {"workflow_call", "workflow_dispatch"}
    ci = _load_yaml(".github/workflows/ci.yml")
    image = ci["jobs"]["image"]
    assert image["uses"] == "./.github/workflows/docker.yml"
    assert image["needs"] == ["changes", "test", "lint"]
    # test and lint may be skipped (tree already tested on its PR), never failed.
    for part in (
      "!cancelled()",
      "github.event_name == 'push'",
      "needs.changes.outputs.image == 'true'",
      "needs.test.result == 'success' || needs.test.result == 'skipped'",
      "needs.lint.result == 'success' || needs.lint.result == 'skipped'",
    ):
      assert part in image["if"]
    assert ci[True]["push"]["branches"] == ["main"]
    script = next(s for s in docker_workflow["jobs"]["plan"]["steps"] if s.get("id") == "plan")["run"]
    assert '"$EVENT" = "push" ]; then\n  push=true; channel=main' in script
    assert docker_workflow["jobs"]["build"]["needs"] == "plan"

  def test_release_images_built_via_workflow_call(self, docker_workflow):
    # Tags created by release-please (sma-ng-vX.Y.Z, via GITHUB_TOKEN) start no
    # workflow, so release.yml calls this workflow with the tag and version.
    call = docker_workflow[True]["workflow_call"]["inputs"]
    assert set(call) == {"ref", "version"}
    release = _load_yaml(".github/workflows/release.yml")
    assert release["jobs"]["docker"]["uses"] == "./.github/workflows/docker.yml"
    assert set(release["jobs"]["docker"]["with"]) == {"ref", "version"}

  def test_ci_python_comes_from_python_version_file(self):
    # A literal python-version in a workflow is a Renovate target: a bump to
    # 3.15 broke pre-commit (hooks pinned python3.12 then). Every job goes through
    # the shared action, which reads .python-version.
    workflows = os.path.join(PROJECT_ROOT, ".github", "workflows")
    for name in os.listdir(workflows):
      text = _read(os.path.join(".github", "workflows", name))
      assert "actions/setup-python@" not in text, name
      assert "python-version:" not in text, name
    action = _load_yaml(".github/actions/setup-python/action.yml")
    setup = action["runs"]["steps"][0]
    assert setup["uses"].startswith("actions/setup-python@")
    assert setup["with"]["python-version-file"] == ".python-version"

  def test_pr_image_built_only_when_image_files_change(self):
    # PR images build in parallel with the checks (needs only the change
    # detection), never wait for test/lint, and are gated on the same script.
    ci = _load_yaml(".github/workflows/ci.yml")
    pr = ci["jobs"]["image-pr"]
    assert pr["uses"] == "./.github/workflows/docker.yml"
    assert pr["needs"] == "changes"
    cond = " ".join(pr["if"].split())
    assert "github.event_name == 'pull_request'" in cond
    assert "needs.changes.outputs.image == 'true'" in cond
    # Drafts skip the build unless labelled build-image.
    assert "!github.event.pull_request.draft" in cond
    assert "contains(github.event.pull_request.labels.*.name, 'build-image')" in cond
    diff = next(s for s in ci["jobs"]["changes"]["steps"] if s.get("id") == "diff")["run"]
    assert "scripts/ci-image-changed.sh" in diff
    assert "image=true" in diff  # unknown base: build


def test_ci_pr_triggers_include_ready_for_review_and_labeled():
  ci = _load_yaml(".github/workflows/ci.yml")
  triggers = ci.get("on", ci.get(True))
  types = triggers["pull_request"]["types"]
  for t in ("opened", "synchronize", "reopened", "ready_for_review"):
    assert t in types
  assert "labeled" not in types


def test_codeql_pr_paths_and_schedule():
  cq = _load_yaml(".github/workflows/codeql.yml")
  triggers = cq.get("on", cq.get(True))
  assert set(triggers["pull_request"]["paths"]) == {
    "**/*.py",
    ".github/workflows/**",
    ".github/actions/**",
    "pyproject.toml",
  }
  assert triggers["schedule"]  # weekly full scan is not path filtered
  assert "paths" not in triggers.get("push", {})


IMAGE_FILES = [
  "resources/mediaprocessor.py",
  "converter/ffmpeg.py",
  "daemon.py",
  "resources/daemon/static/app.js",
  "triggers/usenet/sabnzbd.sh",
  "setup/requirements.txt",
  "setup/sma-ng.yml.sample",
  "docker/Dockerfile",
  "docker/docker-entrypoint.sh",
  "scripts/detect-gpu.sh",
  "scripts/probe-hw.py",
  "scripts/local-config.py",
  "setup/sma-host.sh",
  "setup/custom.py.sample",
  "sma-webhook.sh",
  "pyproject.toml",
  "mise.toml",
  ".dockerignore",
  ".github/workflows/docker.yml",
]
NON_IMAGE_FILES = [
  "tests/test_docker.py",
  "docs/deployment.md",
  "docs/prps/plan.md",
  "README.md",
  "CHANGELOG.md",
  ".github/workflows/ci.yml",
  ".github/actions/setup-python/action.yml",
  ".claude/hooks/x.py",
  ".mise/tasks/test/cov",
  "renovate.json",
  "scripts/plane.py",
  "scripts/wiki_sync.py",
  "scripts/sync_agent_mirrors.py",
  "scripts/_lib.py",
  "scripts/ci-image-changed.sh",
  "scripts/validate-config.py",
  "setup/local.yml.sample",
  "setup/requirements-dev.txt",
]


class TestImageChangeDetection:
  def _changed(self, *files):
    script = os.path.join(PROJECT_ROOT, "scripts", "ci-image-changed.sh")
    result = subprocess.run([script], input="\n".join(files) + "\n", text=True, check=False)  # noqa: S603
    return result.returncode == 0

  @pytest.mark.parametrize("path", IMAGE_FILES)
  def test_image_files_trigger_a_build(self, path):
    assert self._changed(path)
    assert self._changed("docs/daemon.md", path, "tests/test_x.py")

  @pytest.mark.parametrize("path", NON_IMAGE_FILES)
  def test_other_files_do_not(self, path):
    assert not self._changed(path)

  def test_empty_diff_does_not_build(self):
    assert not self._changed()

  def _commits(self, tmp_path, pyproject, extra=None):
    """Commit a base, apply the change, commit again; return the script's exit code for BASE HEAD."""

    def git(*args):
      subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)  # noqa: S603, S607

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "sma-ng"\nversion = "1.0.0"\ndependencies = []\n')
    git("add", "-A")
    git("commit", "-qm", "base")
    (tmp_path / "pyproject.toml").write_text(pyproject)
    for name, text in (extra or {}).items():
      (tmp_path / name).write_text(text)
    git("add", "-A")
    git("commit", "-qm", "change")
    script = os.path.join(PROJECT_ROOT, "scripts", "ci-image-changed.sh")
    return subprocess.run([script, "HEAD~1", "HEAD"], cwd=tmp_path, check=False).returncode  # noqa: S603

  def test_release_version_bump_alone_does_not_build(self, tmp_path):
    bump = '[project]\nname = "sma-ng"\nversion = "1.0.1"\ndependencies = []\n'
    assert self._commits(tmp_path, bump, {"CHANGELOG.md": "x\n", ".release-please-manifest.json": "{}\n"}) == 1

  def test_pyproject_dependency_change_builds(self, tmp_path):
    deps = '[project]\nname = "sma-ng"\nversion = "1.0.1"\ndependencies = ["requests"]\n'
    assert self._commits(tmp_path, deps) == 0

  def test_version_bump_with_image_file_builds(self, tmp_path):
    bump = '[project]\nname = "sma-ng"\nversion = "1.0.1"\ndependencies = []\n'
    assert self._commits(tmp_path, bump, {"daemon.py": "x = 1\n"}) == 0

  def test_no_workflow_uses_a_self_hosted_runner(self):
    # The repository is public: a self-hosted runner would run code from any pull request.
    workflows = os.path.join(PROJECT_ROOT, ".github", "workflows")
    for filename in sorted(os.listdir(workflows)):
      with open(os.path.join(workflows, filename)) as handle:
        jobs = yaml.safe_load(handle)["jobs"]
      for name, job in jobs.items():
        runner = job.get("runs-on")
        assert runner is None or runner == "${{ matrix.runner }}" or runner.startswith("ubuntu-"), "%s:%s" % (filename, name)

  def test_every_platform_builds_on_a_native_runner(self, docker_workflow):
    # arm64 under QEMU exceeded the 90-minute job timeout; no emulation allowed.
    assert "setup-qemu-action" not in str(docker_workflow)
    build = docker_workflow["jobs"]["build"]
    assert build["runs-on"] == "${{ matrix.runner }}"
    assert build["strategy"]["matrix"] == "${{ fromJSON(needs.plan.outputs.matrix) }}"
    script = next(s for s in docker_workflow["jobs"]["plan"]["steps"] if s.get("id") == "plan")["run"]
    assert '"platform":"linux/amd64","runner":"ubuntu-latest"' in script
    assert '"platform":"linux/arm64","runner":"ubuntu-24.04-arm"' in script

  def test_uses_buildx(self, docker_workflow):
    for job in ("build", "merge"):
      step_uses = [s.get("uses", "") for s in docker_workflow["jobs"][job]["steps"]]
      assert any("setup-buildx-action" in u for u in step_uses), job

  def test_uses_ghcr_registry(self, docker_workflow):
    assert "ghcr.io" in str(docker_workflow)

  def test_targets_runtime_stage(self, docker_workflow):
    steps = docker_workflow["jobs"]["build"]["steps"]
    builds = [s for s in steps if "build-push-action" in s.get("uses", "")]
    assert len(builds) == 3  # PR smoke build, PR push, main/release push
    for step in builds:
      assert step["with"]["target"] == "runtime"
      assert step["with"]["platforms"] == "${{ matrix.platform }}"

  def test_ffmpeg_version_comes_only_from_dockerfile(self, docker_workflow):
    # Single source of truth: ARG FFMPEG_VERSION in docker/Dockerfile.
    assert "FFMPEG_VERSION" not in str(docker_workflow)

  def test_layer_cache_configured(self, docker_workflow):
    steps = docker_workflow["jobs"]["build"]["steps"]
    for step in (s for s in steps if "build-push-action" in s.get("uses", "")):
      assert "matrix.cache" in step["with"]["cache-from"]
    by_id = {s.get("id"): s for s in steps}
    test_build = next(s for s in steps if s.get("name") == "Build image for testing")
    # The test build writes the GHA cache; the push only refreshes the registry
    # cache instead of exporting the same GHA scope twice. PR pushes only read.
    assert "matrix.cache" in test_build["with"]["cache-to"]
    assert by_id["push"]["with"]["cache-to"].startswith("type=registry,")
    assert "matrix.regcache" in by_id["push"]["with"]["cache-to"]
    assert "cache-to" not in by_id["push-pr"]["with"]

  def test_image_is_smoke_tested_before_any_push(self, docker_workflow):
    steps = docker_workflow["jobs"]["build"]["steps"]
    names = [s.get("name", "") for s in steps]
    smoke = names.index("Smoke-test image")
    push = names.index("Push image")
    assert smoke < push
    assert "if" not in steps[smoke]  # every event and platform runs the smoke test
    assert steps[push]["if"] == "needs.plan.outputs.push == 'true' && github.event_name != 'pull_request'"
    test_build = steps[names.index("Build image for testing")]
    assert test_build["with"]["load"] is True and "push" not in test_build["with"]

  def test_image_python_version_matches_mise_toml(self, docker_workflow):
    steps = docker_workflow["jobs"]["build"]["steps"]
    names = [s.get("name", "") for s in steps]
    check = steps[names.index("Check image Python matches mise.toml")]
    assert names.index("Smoke-test image") < names.index("Check image Python matches mise.toml")
    assert names.index("Check image Python matches mise.toml") < names.index("Push image")
    assert "if" not in check
    assert "/venv/bin/python3" in check["run"] and "mise.toml" in check["run"]

  def test_platform_images_pushed_by_digest_and_tagged_once(self, docker_workflow):
    steps = docker_workflow["jobs"]["build"]["steps"]
    push = next(s for s in steps if s.get("name") == "Push image")
    assert "push-by-digest=true" in push["with"]["outputs"]
    assert "tags" not in push["with"]
    merge = docker_workflow["jobs"]["merge"]
    assert merge["needs"] == ["plan", "build"]
    assert "needs.plan.outputs.push == 'true'" in merge["if"]
    create = next(s for s in merge["steps"] if s.get("name") == "Create multi-arch manifest")
    assert create["run"] == "scripts/ci-tree-image.sh publish"
    assert "imagetools create" in _read("scripts/ci-tree-image.sh")
    assert create["env"]["TAGS"] == "${{ needs.plan.outputs.tags }}"

  def test_pull_requests_never_push(self, docker_workflow):
    plan = next(s for s in docker_workflow["jobs"]["plan"]["steps"] if s.get("id") == "plan")
    script = plan["run"]
    # Only same-repository, non-Dependabot PRs push, and only :tree-<hash>.
    assert "push=false" in script
    assert '"$PR_REPO" = "$GITHUB_REPOSITORY"' in script

  def test_packages_write_permission(self, docker_workflow):
    for job in ("build", "merge"):
      assert docker_workflow["jobs"][job]["permissions"].get("packages") == "write", job

  def test_semver_tags_configured(self, docker_workflow):
    steps = docker_workflow["jobs"]["plan"]["steps"]
    meta_step = next((s for s in steps if "metadata-action" in s.get("uses", "")), None)
    assert meta_step is not None
    assert "semver" in meta_step["with"]["tags"]


# ──────────────────────────────────────────────────────────────────────────────
# Entrypoint `run` mode and one-path-per-file compose mounts
# ──────────────────────────────────────────────────────────────────────────────

CONTAINER_ONLY_MOUNTS = ("/config", "/logs", "/data")


class TestEntrypointRunMode:
  def test_run_branch_precedes_seeding_and_gid_fixup(self, entrypoint_raw):
    run_idx = entrypoint_raw.index('if [ "${1:-}" = "run" ]')
    assert run_idx < entrypoint_raw.index("SMA_ENTRYPOINT_FIX_GIDS:-0")
    assert run_idx < entrypoint_raw.index('seed_file "$SETUP_DIR')
    assert run_idx < entrypoint_raw.index("/app/scripts/detect-gpu.sh")

  def test_run_branch_uses_shared_functions(self, entrypoint_raw):
    branch = entrypoint_raw[entrypoint_raw.index('if [ "${1:-}" = "run" ]') :]
    branch = branch[: branch.index("\nfi\n")]
    assert "set_runtime_env" in branch
    assert 'drop_privileges "$@"' in branch
    assert "setpriv" not in branch
    assert "cd " not in branch

  def test_setpriv_defined_once_in_drop_privileges(self, entrypoint_raw):
    assert entrypoint_raw.count("exec setpriv --reuid=ubuntu --regid=ubuntu --groups") == 1
    assert "--init-groups" not in re.sub(r"#.*", "", entrypoint_raw)
    body = entrypoint_raw[entrypoint_raw.index("drop_privileges() {") :]
    assert "setpriv" in body[: body.index("\n}\n")]

  def test_libva_export_only_in_set_runtime_env(self, entrypoint_raw):
    assert entrypoint_raw.count("export LIBVA_DRIVER_NAME=iHD") == 1
    body = entrypoint_raw[entrypoint_raw.index("set_runtime_env() {") :]
    assert "LIBVA_DRIVER_NAME=iHD" in body[: body.index("\n}\n")]

  def test_daemon_path_still_calls_shared_functions(self, entrypoint_raw):
    tail = entrypoint_raw[entrypoint_raw.index("# ── hand off to the container CMD") :]
    assert "set_runtime_env" in tail
    assert 'drop_privileges "$@"' in tail


class TestHostCommandInImage:
  def test_sma_host_copied_and_executable(self, dockerfile_raw):
    assert "COPY setup/sma-host.sh /usr/local/bin/sma-host" in dockerfile_raw
    assert "chmod 755 /usr/local/bin/sma-host" in dockerfile_raw

  def test_sma_host_script_ships_in_repo(self):
    assert os.access(os.path.join(PROJECT_ROOT, "setup", "sma-host.sh"), os.X_OK)


class TestComposeOnePathPerFile:
  def _mounts(self, compose):
    for name, svc in compose["services"].items():
      for vol in svc.get("volumes", []) or []:
        if isinstance(vol, str):
          parts = vol.split(":")
          yield name, parts[0], parts[1]

  def test_no_downloads_mount_in_any_service(self, compose):
    for name, _src, dst in self._mounts(compose):
      assert dst != "/downloads", name
    assert "/downloads" not in _read("docker/docker-compose.yml")

  def test_media_mounts_are_identity_mounts(self, compose):
    seen = 0
    for name, src, dst in self._mounts(compose):
      if dst in CONTAINER_ONLY_MOUNTS:
        continue
      if src.startswith("/"):
        assert src == dst, (name, src, dst)
        seen += 1
    assert seen > 0


class TestFFmpegBuildCaching:
  def test_sources_use_cache_mount(self, dockerfile_raw):
    assert "--mount=type=cache,id=ffmpeg-src-${TARGETARCH},target=/var/cache/ffmpeg-src" in dockerfile_raw
    assert "xz -t" in dockerfile_raw  # cached tarball is validated before reuse

  def test_ccache_wired_into_configure(self, dockerfile_raw):
    assert "    ccache \\" in dockerfile_raw
    assert "--mount=type=cache,id=ffmpeg-ccache-${TARGETARCH},target=/var/cache/ccache" in dockerfile_raw
    assert '--cc="ccache gcc"' in dockerfile_raw
    assert '--cxx="ccache g++"' in dockerfile_raw
    assert "ccache -s" in dockerfile_raw

  def test_workflow_persists_cache_mounts(self, docker_workflow):
    steps = docker_workflow["jobs"]["build"]["steps"]
    uses = [s.get("uses", "") for s in steps]
    assert any(u.startswith("reproducible-containers/buildkit-cache-dance@") for u in uses)
    saves = [s for s in steps if s.get("uses", "").startswith("actions/cache@")]
    restores = [s for s in steps if s.get("uses", "").startswith("actions/cache/restore@")]
    assert len(saves) == 1 and len(restores) == 1
    assert saves[0]["if"] == "github.event_name != 'pull_request'"  # PRs never save
    assert restores[0]["if"] == "github.event_name == 'pull_request'"
    mounts = ["ffmpeg-src", "ffmpeg-ccache", "apt-cache", "apt-lists-ffmpeg", "apt-lists-python", "apt-lists-runtime", "pip"]
    for step in (saves[0], restores[0]):
      assert step["with"]["path"].split() == mounts
      key = step["with"]["key"]
      assert key.startswith("buildkit-mounts-${{ matrix.arch }}-")
      for f in ("docker/Dockerfile", "setup/requirements*.txt", "pyproject.toml"):
        assert f in key
      assert "buildkit-mounts-${{ matrix.arch }}-" in step["with"]["restore-keys"]

  def test_cache_dance_map_matches_dockerfile_mounts(self, docker_workflow, dockerfile_raw):
    steps = docker_workflow["jobs"]["build"]["steps"]
    dance = next(s for s in steps if s.get("uses", "").startswith("reproducible-containers/buildkit-cache-dance@"))
    cache_map = json.loads(dance["with"]["cache-map"].replace("${{ matrix.arch }}", "${TARGETARCH}"))
    assert len(cache_map) == 7
    for entry in cache_map.values():
      mount = f"id={entry['id']},target={entry['target']}"
      assert mount in dockerfile_raw, mount
    saves = [s for s in steps if s.get("uses", "").startswith("actions/cache@")]
    assert saves[0]["id"] in dance["with"]["skip-extraction"]


class TestDockerfileInputIntegrity:
  """Downloaded build inputs are pinned by SHA-256 and verified (SMANG-48)."""

  def test_mise_downloaded_as_pinned_release_with_checksum(self, dockerfile_raw):
    assert "mise.run" not in dockerfile_raw
    assert re.search(r"^ARG MISE_SHA256_AMD64=[0-9a-f]{64}$", dockerfile_raw, re.M)
    assert re.search(r"^ARG MISE_SHA256_ARM64=[0-9a-f]{64}$", dockerfile_raw, re.M)
    assert "/releases/download/${MISE_VERSION}/" in dockerfile_raw
    assert '"${mise_sha}  /tmp/${mise_tar}" | sha256sum -c -' in dockerfile_raw

  def test_ffmpeg_tarball_verified_before_extract(self, dockerfile_raw):
    assert re.search(r"^ARG FFMPEG_SHA256=[0-9a-f]{64}$", dockerfile_raw, re.M)
    assert "bump FFMPEG_SHA256 with FFMPEG_VERSION" in dockerfile_raw
    block = dockerfile_raw[dockerfile_raw.index('tarball="/var/cache/ffmpeg-src/ffmpeg-') :]
    block = block[: block.index("mv /tmp/ffmpeg-")]
    # cache probe, fresh download and final check all verify before extract
    assert block.count("sha256sum -c") >= 3
    assert block.rindex("sha256sum -c") < block.index("tar -xf")


def _plan_step(workflow, step_id):
  return next(s for s in workflow["jobs"]["plan"]["steps"] if s.get("id") == step_id)


class TestTreeImageReuse:
  """SMANG-50: build an image once per git tree, retag it afterwards."""

  def test_tree_tag_comes_from_the_built_commit_tree(self, docker_workflow):
    commit = _plan_step(docker_workflow, "commit")["run"]
    assert "git rev-parse 'HEAD^{tree}'" in commit
    meta = _plan_step(docker_workflow, "meta")["with"]["tags"]
    assert "type=raw,value=tree-${{ steps.commit.outputs.tree }}" in meta
    # PR builds must not get sha/main/latest tags.
    assert "sha-${{ steps.commit.outputs.short }},enable=${{ steps.plan.outputs.channel != 'none' }}" in meta

  def test_same_repo_pr_builds_push_the_tree_tag(self, docker_workflow):
    script = _plan_step(docker_workflow, "plan")["run"]
    assert '"$PR_REPO" = "$GITHUB_REPOSITORY"' in script
    assert "dependabot[bot]" in script
    steps = docker_workflow["jobs"]["build"]["steps"]
    push_pr = next(s for s in steps if s.get("id") == "push-pr")
    assert "github.event_name == 'pull_request'" in push_pr["if"]
    assert "needs.plan.outputs.push == 'true'" in push_pr["if"]
    assert "push-by-digest=true" in push_pr["with"]["outputs"]
    main_push = next(s for s in steps if s.get("id") == "push")
    assert "github.event_name != 'pull_request'" in main_push["if"]
    # The digest is tagged tree-<hash> by the merge job.
    export = next(s for s in steps if s.get("name") == "Export digest")
    assert "steps.push-pr.outputs.digest" in export["env"]["DIGEST"]

  def test_only_release_builds_arm64(self, docker_workflow):
    script = _plan_step(docker_workflow, "plan")["run"]
    both = 'matrix="{\\"include\\":[$amd64,$arm64]}"'
    assert f"channel=release\n  {both}" in script
    assert script.count(both) == 1
    assert 'matrix="{\\"include\\":[$amd64]}"' in script

  def test_plan_reuses_the_tree_image_before_building(self, docker_workflow):
    reuse = _plan_step(docker_workflow, "reuse")
    assert reuse["run"] == "scripts/ci-tree-image.sh plan"
    assert reuse["env"]["TREE"] == "${{ steps.commit.outputs.tree }}"
    plan = docker_workflow["jobs"]["plan"]
    assert plan["outputs"]["matrix"] == "${{ steps.reuse.outputs.matrix }}"
    assert plan["outputs"]["reuse"] == "${{ steps.reuse.outputs.reuse }}"
    assert docker_workflow["jobs"]["build"]["if"] == "needs.plan.outputs.build == 'true'"

  def test_merge_runs_when_build_is_skipped(self, docker_workflow):
    merge = docker_workflow["jobs"]["merge"]
    assert "!cancelled()" in merge["if"]
    assert "needs.build.result == 'skipped'" in merge["if"]
    steps = {s.get("name"): s for s in merge["steps"]}
    assert steps["Download digests"]["if"] == "needs.plan.outputs.build == 'true'"
    create = steps["Create multi-arch manifest"]
    assert create["run"] == "scripts/ci-tree-image.sh publish"
    assert create["env"]["REUSE_REF"] == "${{ needs.plan.outputs.reuse_ref }}"
    # A PR whose tree tag already exists has nothing to publish.
    assert "needs.plan.outputs.reuse_ref != ''" in merge["if"]

  def test_pr_builds_bake_the_head_commit_not_the_merge_ref(self, docker_workflow):
    plan = _plan_step(docker_workflow, "plan")
    assert plan["env"]["PR_HEAD"] == "${{ github.event.pull_request.head.sha }}"
    assert 'ref="${CALL_REF:-${PR_HEAD:-$GITHUB_SHA}}"' in plan["run"]

  def test_reused_main_image_is_trivy_scanned_in_the_merge_job(self, docker_workflow):
    merge = docker_workflow["jobs"]["merge"]
    assert merge["permissions"]["security-events"] == "write"
    steps = {s.get("name"): s for s in merge["steps"]}
    scan = steps["Scan published image (Trivy)"]
    build_scan = next(s for s in docker_workflow["jobs"]["build"]["steps"] if "trivy-action" in s.get("uses", ""))
    assert scan["uses"] == build_scan["uses"]
    assert "published.outputs.ref" in scan["with"]["image-ref"]
    assert steps["Resolve published main digest"]["if"].startswith("needs.plan.outputs.channel == 'main'")
    assert steps["Upload scan results"]["with"]["category"] == "trivy-image"

  def test_releases_are_built_in_full(self, docker_workflow):
    release = _load_yaml(".github/workflows/release.yml")
    assert release["jobs"]["docker"]["uses"] == "./.github/workflows/docker.yml"
    # reuse is only considered for main and PR channels
    assert '[ "$CHANNEL" = main ] || [ "$CHANNEL" = none ]' in _read("scripts/ci-tree-image.sh")

  def test_tree_image_script_is_posix_and_falls_back_to_building(self):
    text = _read("scripts/ci-tree-image.sh")
    assert text.startswith("#!/bin/sh\n")
    assert "docker buildx imagetools inspect" in text
    assert "docker buildx imagetools create" in text
    assert "|| true" in text  # an unreadable registry means nothing to reuse
    assert "newer" in text and ":latest" in text  # latest never moves back
    # The main commit is recorded on the index, and latest's age is read from it first.
    assert "index:org.opencontainers.image.revision=$SHA" in text
    assert "imagetools inspect --raw" in text
    assert '.annotations["org.opencontainers.image.revision"]' in text
    assert "release" not in text.lower().replace("releases", "")

  def _run_plan(self, tmp_path, have, wanted, channel="main", revision="head1", heads="head1"):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    image = {p: {"os": "linux", "architecture": p.split("/")[1], "config": {"Labels": {"org.opencontainers.image.revision": revision}}} for p in (have or [])}
    (tmp_path / "image.json").write_text(json.dumps(image))
    (tmp_path / "manifest.json").write_text(json.dumps({"digest": "sha256:feed"} if have else {}))
    (tmp_path / "heads").write_text(heads + "\n")
    docker = bindir / "docker"
    docker.write_text('#!/bin/sh\ncase "$*" in\n*"json .Manifest"*) cat "$FAKE_DIR/manifest.json" ;;\n*) cat "$FAKE_DIR/image.json" ;;\nesac\n')
    docker.chmod(0o755)
    gh = bindir / "gh"
    gh.write_text('#!/bin/sh\ncat "$FAKE_DIR/heads"\n')
    gh.chmod(0o755)
    out = tmp_path / "out"
    env = {
      **os.environ,
      "PATH": f"{bindir}:{os.environ['PATH']}",
      "FAKE_DIR": str(tmp_path),
      "IMAGE": "ghcr.io/o/r",
      "TREE": "abc",
      "SHA": "mainsha",
      "GITHUB_REPOSITORY": "o/r",
      "PUSH": "true",
      "CHANNEL": channel,
      "WANTED": json.dumps({"include": [{"platform": p} for p in wanted]}),
      "GITHUB_OUTPUT": str(out),
    }
    script = os.path.join(PROJECT_ROOT, "scripts", "ci-tree-image.sh")
    subprocess.run([script, "plan"], env=env, check=True, capture_output=True)  # noqa: S603
    return dict(line.split("=", 1) for line in out.read_text().splitlines())

  both = ["linux/amd64", "linux/arm64"]
  needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")

  @needs_jq
  def test_main_reuses_amd64_pinned_by_digest(self, tmp_path):
    got = self._run_plan(tmp_path, ["linux/amd64"], self.both)
    assert got["reuse"] == "linux/amd64"
    assert got["reuse_ref"] == "ghcr.io/o/r@sha256:feed"
    assert got["build"] == "true"
    assert json.loads(got["matrix"]) == {"include": [{"platform": "linux/arm64"}]}

  @needs_jq
  def test_main_rejects_tree_image_not_built_from_the_merged_pr_head(self, tmp_path):
    got = self._run_plan(tmp_path, ["linux/amd64"], self.both, revision="stranger", heads="head1")
    assert got["reuse"] == ""
    assert got["reuse_ref"] == ""
    assert len(json.loads(got["matrix"])["include"]) == 2

  @needs_jq
  def test_main_falls_back_to_full_build_without_tree_image(self, tmp_path):
    got = self._run_plan(tmp_path, None, self.both)
    assert got["reuse"] == "" and got["reuse_ref"] == ""
    assert got["build"] == "true"

  @needs_jq
  def test_releases_never_reuse(self, tmp_path):
    got = self._run_plan(tmp_path, self.both, self.both, channel="release")
    assert got["reuse"] == "" and got["reuse_ref"] == ""
    assert got["build"] == "true"

  @needs_jq
  def test_pr_skips_a_tree_tag_that_already_exists(self, tmp_path):
    got = self._run_plan(tmp_path, ["linux/amd64"], ["linux/amd64"], channel="none")
    assert got["build"] == "false"
    assert got["reuse_ref"] == ""

  @needs_jq
  def test_pr_builds_when_tree_tag_is_missing(self, tmp_path):
    got = self._run_plan(tmp_path, None, ["linux/amd64"], channel="none")
    assert got["build"] == "true"


class TestSkipTestedTree:
  """SMANG-50: a main push whose tree already passed on its PR skips test and lint."""

  def test_ci_skips_test_and_lint_only_for_an_explicitly_tested_tree(self):
    ci = _load_yaml(".github/workflows/ci.yml")
    for job in ("test", "lint"):
      assert ci["jobs"][job]["needs"] == "changes"
      cond = ci["jobs"][job]["if"]
      assert "needs.changes.outputs.tested != 'true'" in cond
      assert "!cancelled()" in cond
      assert "release-please--" in cond
    changes = ci["jobs"]["changes"]
    assert changes["outputs"]["tested"] == "${{ steps.tested.outputs.tested }}"
    step = next(s for s in changes["steps"] if s.get("id") == "tested")
    assert step["if"] == "github.event_name == 'push'"
    assert step["run"] == "scripts/ci-tree-tested.sh"
    assert changes["permissions"]["checks"] == "read"
    assert changes["permissions"]["pull-requests"] == "read"

  def test_script_requires_same_tree_and_green_named_checks(self):
    text = _read("scripts/ci-tree-tested.sh")
    assert text.startswith("#!/bin/sh\n")
    assert "commits/$GITHUB_SHA/pulls" in text
    assert "merged_at != null" in text
    assert "^{tree}" in text
    assert "'Test (Python 3.14)'" in text and "'Lint'" in text
    assert "check-runs" in text
    assert "emit false" in text  # every uncertain branch fails safe
    assert '.app.slug == \\"github-actions\\"' in text
    assert "merge-base --is-ancestor 'HEAD^'" in text

  def test_script_reports_false_off_main(self, tmp_path):
    out = tmp_path / "out"
    env = {**os.environ, "EVENT": "pull_request", "GITHUB_OUTPUT": str(out)}
    script = os.path.join(PROJECT_ROOT, "scripts", "ci-tree-tested.sh")
    subprocess.run([script], env=env, check=True, capture_output=True)  # noqa: S603
    assert out.read_text().strip() == "tested=false"


class TestPruneTreeImages:
  """SMANG-50: stale tree-* image versions are deleted weekly."""

  def test_weekly_workflow_has_minimal_permissions(self):
    wf = _load_yaml(".github/workflows/prune-tree-images.yml")
    assert "schedule" in wf[True] if True in wf else "schedule" in wf["on"]
    assert wf["permissions"] == {"contents": "read"}
    job = wf["jobs"]["prune"]
    assert job["permissions"] == {"contents": "read", "packages": "write"}
    for step in job["steps"]:
      if "uses" in step:
        assert re.search(r"@[0-9a-f]{40}", step["uses"])
    assert job["steps"][-1]["run"] == "scripts/ci-prune-tree-tags.sh"

  def test_script_only_deletes_old_tree_only_versions(self):
    text = _read("scripts/ci-prune-tree-tags.sh")
    assert text.startswith("#!/bin/sh\n")
    assert 'all(startswith(\\"tree-\\"))' in text
    assert "MAX_AGE_DAYS:-14" in text
    assert "-X DELETE" in text
