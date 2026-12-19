"""Tests for install-smang.sh (one-line CLI installer) against fake docker/podman/curl."""

import os
import shutil
import stat
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALLER = os.path.join(ROOT, "install-smang.sh")

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="sh required")

FAKE_ENGINE = r"""#!/bin/sh
me="${0##*/}"
printf '%s %s\n' "$me" "$*" >> "$FAKE_LOG"
case "$1" in
  info) if [ "$me" = podman ]; then exit "${FAKE_PODMAN_INFO_RC:-1}"; fi; exit "${FAKE_INFO_RC:-0}" ;;
  pull) exit "${FAKE_PULL_RC:-0}" ;;
  create) echo cid42 ;;
  cp) [ "${FAKE_CP_RC:-0}" = 0 ] || exit "$FAKE_CP_RC"; printf '#!/bin/sh\n# '"${FAKE_LAUNCHER_NOTE-podman}"'\nprintf "sma %%s\\n" "$*" >> "$FAKE_LOG"\n' > "$3" ;;
  run) printf 'base:\n  converter: {}\n' ;;
esac
exit 0
"""

FAKE_CURL = r"""#!/bin/sh
printf 'curl %s\n' "$*" >> "$FAKE_LOG"
printf '{\n  "tag_name": "sma-ng-v3.2.23",\n  "name": "x"\n}\n'
"""


def _exe(path, text):
  path.write_text(text)
  path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def env(tmp_path):
  bindir = tmp_path / "bin"
  bindir.mkdir()
  _exe(bindir / "docker", FAKE_ENGINE)
  _exe(bindir / "podman", FAKE_ENGINE)  # unusable unless FAKE_PODMAN_INFO_RC=0
  _exe(bindir / "curl", FAKE_CURL)
  _exe(bindir / "uname", '#!/bin/sh\nif [ "$1" = "-s" ]; then echo "${FAKE_OS:-Linux}"; else echo "${FAKE_ARCH:-x86_64}"; fi\n')
  (tmp_path / "home").mkdir()
  (tmp_path / "calls.log").write_text("")
  e = {k: v for k, v in os.environ.items() if not k.startswith(("SMA_", "SUDO_"))}
  e.update(
    PATH=str(bindir) + os.pathsep + os.environ["PATH"],
    HOME=str(tmp_path / "home"),
    FAKE_LOG=str(tmp_path / "calls.log"),
    DESTDIR=str(tmp_path / "root"),
    SMA_API_URL="https://api.test/repos/newdave/sma-ng",
    SUDO="",
  )
  return e


def _run(env, *args, piped=False, **extra):
  e = dict(env, **extra)
  if piped:  # curl ... | sh -s -- ARGS
    with open(INSTALLER) as f:
      return subprocess.run(["sh", "-s", "--", *args], stdin=f, capture_output=True, text=True, env=e, check=False)
  return subprocess.run(["sh", INSTALLER, *args], capture_output=True, text=True, env=e, check=False)


def _calls(env):
  with open(env["FAKE_LOG"]) as f:
    return [line.rstrip("\n") for line in f if line.strip()]


def _dest(env, *parts):
  return os.path.join(env["DESTDIR"], *[p.lstrip("/") for p in parts])


def test_fresh_install_when_piped(env):
  r = _run(env, piped=True)
  assert r.returncode == 0, r.stderr
  calls = _calls(env)
  assert "docker pull ghcr.io/newdave/sma-ng:latest" in calls
  assert "docker create ghcr.io/newdave/sma-ng:latest" in calls
  assert any(c.startswith("docker cp cid42:/usr/local/bin/sma-host ") for c in calls)
  assert "docker rm cid42" in calls
  sma = _dest(env, "/usr/local/bin/sma")
  assert os.access(sma, os.X_OK)
  with open(_dest(env, env["HOME"], ".config/sma/image")) as f:
    assert f.read() == "ghcr.io/newdave/sma-ng:latest\n"
  for d in ("config", "logs", "data"):
    assert os.path.isdir(_dest(env, "/opt/sma", d)), d
  with open(_dest(env, "/opt/sma/config/sma-ng.yml")) as f:
    assert f.read().startswith("base:")
  assert "docker run --rm --entrypoint cat ghcr.io/newdave/sma-ng:latest /app/setup/sma-ng.yml.sample" in calls
  assert "sma is installed" in r.stdout
  assert not any(c.startswith("docker compose") for c in calls)


def test_rerun_keeps_existing_config(env):
  assert _run(env).returncode == 0
  cfg = _dest(env, "/opt/sma/config/sma-ng.yml")
  with open(cfg, "w") as f:
    f.write("mine\n")
  open(env["FAKE_LOG"], "w").close()
  r = _run(env)
  assert r.returncode == 0, r.stderr
  with open(cfg) as f:
    assert f.read() == "mine\n"
  assert not any(c.startswith("docker run") for c in _calls(env))
  assert "Keeping existing" in r.stdout


def test_arm64_uses_latest_release(env):
  r = _run(env, FAKE_ARCH="aarch64")
  assert r.returncode == 0, r.stderr
  assert "curl -fsSL https://api.test/repos/newdave/sma-ng/releases/latest" in _calls(env)
  assert "docker pull ghcr.io/newdave/sma-ng:3.2.23" in _calls(env)


@pytest.mark.parametrize("how", ["flag", "env"])
def test_tag_override(env, how):
  r = _run(env, "--tag", "3.2.21", FAKE_ARCH="aarch64") if how == "flag" else _run(env, FAKE_ARCH="aarch64", SMA_IMAGE_TAG="3.2.21")
  assert r.returncode == 0, r.stderr
  assert "docker pull ghcr.io/newdave/sma-ng:3.2.21" in _calls(env)
  assert not any(c.startswith("curl") for c in _calls(env))


def test_bin_dir_option_and_path_warning(env, tmp_path):
  r = _run(env, "--bin-dir", "/opt/tools")
  assert r.returncode == 0, r.stderr
  assert os.access(_dest(env, "/opt/tools/sma"), os.X_OK)
  assert "/opt/tools is not on your PATH" in r.stderr


def test_without_root_falls_back_to_local_bin(env):
  r = _run(env, SUDO="none")
  assert r.returncode == 0, r.stderr
  assert os.access(_dest(env, env["HOME"], ".local/bin/sma"), os.X_OK)


def test_docker_missing_or_unreachable(env, tmp_path):
  r = _run(env, FAKE_INFO_RC="1")
  assert r.returncode == 1
  assert r.stderr.strip().startswith("error: cannot talk to Docker or Podman")
  os.remove(tmp_path / "bin" / "docker")
  os.remove(tmp_path / "bin" / "podman")
  r = _run(env, PATH=str(tmp_path / "bin") + os.pathsep + "/usr/bin:/bin")
  if not any(shutil.which(e, path="/usr/bin:/bin") for e in ("docker", "podman")):
    assert r.returncode == 1
    assert "Docker or Podman is required" in r.stderr


def test_image_without_sma_command(env):
  r = _run(env, FAKE_CP_RC="1")
  assert r.returncode == 1
  assert "pick a newer --tag" in r.stderr
  assert "docker rm cid42" in _calls(env)


def test_pull_failure_stops(env):
  r = _run(env, FAKE_PULL_RC="1")
  assert r.returncode != 0
  assert not os.path.exists(_dest(env, "/usr/local/bin/sma"))


def test_daemon_runs_sma_daemon_up(env):
  r = _run(env, "--daemon", "--media", "/mnt/media", "--media", "/srv/tv")
  assert r.returncode == 0, r.stderr
  assert "sma daemon up --media /mnt/media --media /srv/tv" in _calls(env)


def test_daemon_needs_media_before_installing(env):
  r = _run(env, "--daemon")
  assert r.returncode == 1
  assert "--daemon needs at least one --media PATH" in r.stderr
  assert _calls(env) == []


def test_media_with_spaces_refused(env):
  r = _run(env, "--daemon", "--media", "/mnt/My Media")
  assert r.returncode == 1
  assert "cannot contain spaces" in r.stderr


def test_unknown_option(env):
  r = _run(env, "--bogus")
  assert r.returncode == 1
  assert "unknown option" in r.stderr


def test_macos_uses_home_not_opt(env):
  e = {k: v for k, v in env.items() if k != "XDG_DATA_HOME"}
  r = _run(e, FAKE_OS="Darwin")
  assert r.returncode == 0, r.stderr
  assert os.path.isfile(_dest(env, env["HOME"], ".local/share/sma/config/sma-ng.yml"))
  assert not os.path.exists(_dest(env, "/opt/sma"))
  assert "Settings: %s/.local/share/sma/config/sma-ng.yml" % env["HOME"] in r.stdout


def test_sma_home_override(env):
  r = _run(env, SMA_HOME="/srv/sma")
  assert r.returncode == 0, r.stderr
  assert os.path.isdir(_dest(env, "/srv/sma/logs"))


def test_installer_is_posix_and_executable():
  assert os.access(INSTALLER, os.X_OK)
  with open(INSTALLER) as f:
    assert f.readline().strip() == "#!/bin/sh"


def _engine(env):
  with open(_dest(env, env["HOME"], ".config/sma/engine")) as f:
    return f.read()


def test_docker_preferred_and_recorded(env):
  r = _run(env, FAKE_PODMAN_INFO_RC="0")
  assert r.returncode == 0, r.stderr
  assert _engine(env) == "docker\n"
  assert not any(c.startswith("podman pull") for c in _calls(env))


def test_podman_used_when_docker_is_not_usable(env):
  r = _run(env, FAKE_INFO_RC="1", FAKE_PODMAN_INFO_RC="0")
  assert r.returncode == 0, r.stderr
  calls = _calls(env)
  assert "podman pull ghcr.io/newdave/sma-ng:latest" in calls
  assert "podman rm cid42" in calls
  assert "podman run --rm --entrypoint cat ghcr.io/newdave/sma-ng:latest /app/setup/sma-ng.yml.sample" in calls
  assert not any(c.startswith("docker ") and not c.startswith("docker info") for c in calls)
  assert _engine(env) == "podman\n"


@pytest.mark.parametrize("how", ["flag", "env"])
def test_engine_override(env, how):
  if how == "flag":
    r = _run(env, "--engine", "podman", FAKE_PODMAN_INFO_RC="0")
  else:
    r = _run(env, FAKE_PODMAN_INFO_RC="0", SMA_ENGINE="podman")
  assert r.returncode == 0, r.stderr
  assert _engine(env) == "podman\n"


def test_engine_override_does_not_fall_back(env):
  r = _run(env, "--engine", "podman")
  assert r.returncode == 1
  assert "cannot talk to podman" in r.stderr


def test_unknown_engine_refused(env):
  r = _run(env, "--engine", "lxc")
  assert r.returncode == 1
  assert "--engine must be docker or podman" in r.stderr
  assert _calls(env) == []


def test_podman_refuses_image_with_docker_only_launcher(env):
  r = _run(env, "--engine", "podman", FAKE_PODMAN_INFO_RC="0", FAKE_LAUNCHER_NOTE="old")
  assert r.returncode == 1
  assert "does not support Podman" in r.stderr
  assert not os.path.exists(_dest(env, "/usr/local/bin/sma"))


FAKE_DOWNLOAD = r"""#!/bin/sh
printf '%s %s\n' "${0##*/}" "$*" >> "$FAKE_LOG"
while [ "$#" -gt 1 ]; do
  case "$1" in -o | -qO) printf '%s\n' "${FAKE_BODY-#!/usr/bin/env python3}" > "$2" ;; esac
  shift
done
"""


@pytest.mark.parametrize(
  "args,url",
  [
    ([], "https://github.com/newdave/sma-ng/releases/latest/download/sma-client"),
    (["--tag", "3.5.0"], "https://github.com/newdave/sma-ng/releases/download/sma-ng-v3.5.0/sma-client"),
  ],
)
def test_client_only_needs_no_engine_or_image(env, tmp_path, args, url):
  _exe(tmp_path / "bin" / "curl", FAKE_DOWNLOAD)
  _exe(tmp_path / "bin" / "python3", "#!/bin/sh\nexit 0\n")
  r = _run(env, "--client-only", *args)
  assert r.returncode == 0, r.stderr
  calls = _calls(env)
  assert len(calls) == 1 and calls[0].startswith("curl ") and calls[0].endswith(url)
  assert os.access(_dest(env, "/usr/local/bin/sma"), os.X_OK)
  assert not os.path.exists(_dest(env, "/opt/sma")) and not os.path.exists(_dest(env, env["HOME"], ".config"))
  assert "SMA_DAEMON" in r.stdout


def test_client_only_rejects_a_bad_download_and_old_python(env, tmp_path):
  _exe(tmp_path / "bin" / "curl", FAKE_DOWNLOAD)
  _exe(tmp_path / "bin" / "python3", "#!/bin/sh\nexit 0\n")
  r = _run(env, "--client-only", FAKE_BODY="Not Found")
  assert r.returncode == 1 and "not the sma client" in r.stderr
  _exe(tmp_path / "bin" / "python3", "#!/bin/sh\nexit 1\n")
  r = _run(env, "--client-only")
  assert r.returncode == 1 and "Python 3.11" in r.stderr
  assert not os.path.exists(_dest(env, "/usr/local/bin/sma"))


def test_client_only_conflicts_with_container_options(env):
  for extra in (["--engine", "podman"], ["--daemon", "--media", "/m"]):
    r = _run(env, "--client-only", *extra)
    assert r.returncode == 1 and "--client-only" in r.stderr
