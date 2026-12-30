"""Static checks for mise deploy task scripts.

These tests keep lightweight guardrails around the shell task wrappers without
requiring SSH, Docker, or remote hosts.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from base64 import b64encode

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON = os.path.join(PROJECT_ROOT, "venv", "bin", "python")


def _read(rel_path):
  with open(os.path.join(PROJECT_ROOT, rel_path)) as f:
    return f.read()


def _completion_words(stdout):
  """Extract completion candidates from `usage complete-word --shell zsh` output.

  usage >= 6.x emits tab-separated ``name<TAB>description<TAB>value`` lines;
  older releases emit zsh ``name:description`` lines with literal colons
  escaped as ``\\:``. Support both so the test tracks whichever usage CLI
  mise installs.
  """
  words = []
  for line in stdout.splitlines():
    if "\t" in line:
      words.append(line.split("\t", 1)[0])
    else:
      words.append(re.split(r"(?<!\\):", line, maxsplit=1)[0].replace("\\:", ":"))
  return words


class TestDeployDockerUpgradeTask:
  def test_sources_shared_library(self):
    text = _read(".mise/tasks/deploy/docker")
    assert 'source "$(dirname "$0")/../../shared/deploy/lib.sh"' in text

  def test_uses_shared_remote_runner_for_healthcheck(self):
    text = _read(".mise/tasks/deploy/docker")
    assert 'while ! run_remote_command "$host" "$health_cmd"' in text

  def test_does_not_reference_legacy_ssh_opts_array(self):
    text = _read(".mise/tasks/deploy/docker")
    assert "SSH_OPTS" not in text

  def test_init_helpers_return_success_for_normal_host_context(self, tmp_path):
    local_yml = tmp_path / "local.yml"
    local_yml.write_text(
      textwrap.dedent(
        """
        deploy:
          hosts:
            - sma-node1
          deploy_dir: /opt/sma
          ssh_port: 22
          docker_profile: intel

        hosts:
          sma-node1:
            address: 192.168.1.10
            user: deploy
            docker_compose_dir: /opt/sma/docker
        """
      ).strip()
      + "\n"
    )

    bash_script = textwrap.dedent(
      f"""
            set -euo pipefail
            cd {PROJECT_ROOT!r}
            source venv/bin/activate
            source .mise/shared/deploy/lib.sh
            LOCAL={str(local_yml)!r}
            init_host_context sma-node1
            init_docker_host_context sma-node1
            printf 'dir=%s\ncompose_dir=%s\ncompose_cmd=%s\n' "$dir" "$compose_dir" "$compose_cmd"
            """
    )

    result = subprocess.run(
      ["bash", "-lc", bash_script],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    assert "dir=/opt/sma" in result.stdout
    assert "compose_dir=/opt/sma/docker" in result.stdout
    assert "compose_cmd=docker compose" in result.stdout


class TestClusterTasks:
  def test_cluster_tasks_source_shared_library(self):
    text = _read(".mise/tasks/cluster/_default")
    assert 'source "$(dirname "$0")/../../shared/deploy/lib.sh"' in text

  def test_cluster_task_rejects_missing_and_unknown_verbs(self):
    for args in ([], ["bogus"], ["cluster:status"]):
      result = subprocess.run(
        [os.path.join(PROJECT_ROOT, ".mise/tasks/cluster/_default"), *args],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
      )
      assert result.returncode == 2, args
      assert "usage: mise run cluster -- <start|stop|restart|status|reload|drain|pause|resume|upgrade>" in result.stderr


class TestMiseTaskLayout:
  def test_mise_toml_does_not_define_inline_tasks(self):
    text = _read("mise.toml")
    assert "[tasks." not in text

  def test_task_root_contains_only_group_directories(self):
    task_root = os.path.join(PROJECT_ROOT, ".mise/tasks")
    entries = os.listdir(task_root)
    files = [entry for entry in entries if os.path.isfile(os.path.join(task_root, entry))]
    assert files == []

  def test_task_names_use_colons_not_underscores_or_dashes(self):
    result = subprocess.run(
      ["mise", "tasks"],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    task_names = [line.split()[0] for line in result.stdout.splitlines() if line.strip()]
    assert all("_" not in task and "-" not in task for task in task_names), task_names

  def test_preferred_task_names_and_aliases_are_registered(self):
    result = subprocess.run(
      ["mise", "tasks", "--json"],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    tasks = {task["name"]: set(task["aliases"]) for task in json.loads(result.stdout)}

    # Only the widely used aliases remain; legacy dev:*/media:daemon:* aliases were removed.
    assert "test" in tasks
    for removed in ("test:run", "test:daemon", "test:deploy"):
      assert removed not in tasks, removed
    assert tasks["setup:deps:base"] == {"setup:deps"}
    aliases = set().union(*tasks.values())
    for legacy in ("dev:test:run", "media:daemon:start", "dev:openapi", "dev:lint:check", "dev:lint:fix", "deploy:docker:upgrade"):
      assert legacy not in tasks and legacy not in aliases, legacy

    # Docker-era cleanup: hosts run the image, so code/venv/.mise sync tasks are
    # gone, restart/reload live under cluster:, and image pushes happen in CI.
    for removed in ("deploy:redeploy", "deploy:prod", "deploy:sync", "deploy:mise", "deploy:restart", "deploy:reload", "build:push", "docker:run"):
      assert removed not in tasks, removed
    for present in ("cluster", "build:run", "deploy:remote", "deploy:setup"):
      assert present in tasks, present
    assert "deploy:login" not in tasks

    for verb in ("stop", "start", "restart", "status", "drain", "pause", "resume", "upgrade", "reload"):
      assert "cluster:%s" % verb not in tasks, verb

    # pg:restart / pg:recreate were removed when the *-pg compose profiles
    # were switched to external PostgreSQL; nothing local to manage now.
    assert "pg:restart" not in tasks
    assert "pg:recreate" not in tasks

    assert "setup:deps" in tasks["setup:deps:base"]

    # systemd-related tasks have been removed in favour of Docker-only deployments.
    assert "systemd:restart" not in tasks
    assert "systemd:install" not in tasks
    assert "systemd:uninstall" not in tasks

  def test_nested_task_names_are_exposed_to_completion(self, tmp_path):
    if not shutil.which("usage"):
      pytest.skip("usage CLI is not installed in this test environment")

    spec_file = tmp_path / "mise-usage.spec"
    with spec_file.open("w") as f:
      subprocess.run(
        ["mise", "usage"],
        cwd=PROJECT_ROOT,
        stdout=f,
        text=True,
        check=True,
      )

    result = subprocess.run(
      [
        "usage",
        "complete-word",
        "--shell",
        "zsh",
        "-f",
        str(spec_file),
        "--",
        "mise",
        "run",
        "config:",
      ],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    completions = _completion_words(result.stdout)
    assert "config:sample" in completions
    assert "config:generate" in completions

  def test_alias_task_names_are_exposed_to_completion(self, tmp_path):
    if not shutil.which("usage"):
      pytest.skip("usage CLI is not installed in this test environment")

    spec_file = tmp_path / "mise-usage.spec"
    with spec_file.open("w") as f:
      subprocess.run(
        ["mise", "usage"],
        cwd=PROJECT_ROOT,
        stdout=f,
        text=True,
        check=True,
      )

    result = subprocess.run(
      [
        "usage",
        "complete-word",
        "--shell",
        "zsh",
        "-f",
        str(spec_file),
        "--",
        "mise",
        "run",
        "setup:",
      ],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    completions = _completion_words(result.stdout)
    assert "setup:deps" in completions
    assert "setup:deps:base" in completions

  def test_shared_deploy_library_is_not_a_task(self):
    assert not os.path.exists(os.path.join(PROJECT_ROOT, ".mise/tasks/deploy/lib.sh"))
    assert os.path.exists(os.path.join(PROJECT_ROOT, ".mise/shared/deploy/lib.sh"))
    assert not os.path.exists(os.path.join(PROJECT_ROOT, ".mise/tasks/deploy/lib"))
    assert os.path.exists(os.path.join(PROJECT_ROOT, ".mise/shared/deploy/lib"))

  def test_deploy_remote_orchestrator_tasks_exist(self):
    result = subprocess.run(
      ["mise", "tasks", "--json"],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    tasks = {task["name"]: set(task["aliases"]) for task in json.loads(result.stdout)}

    assert "deploy:config" in tasks
    assert "deploy:docker" in tasks
    assert "deploy:remote" in tasks
    # Legacy task removed in favour of deploy:config (local generation).
    assert "config:roll" not in tasks
    assert "deploy:config:roll" not in tasks

  def test_mise_tasks_do_not_call_make(self):
    task_root = os.path.join(PROJECT_ROOT, ".mise/tasks")
    shared_root = os.path.join(PROJECT_ROOT, ".mise/shared")
    make_call = re.compile(r"\bmake(?:\s|$)")

    offenders = []
    for root in (task_root, shared_root):
      for dirpath, _, filenames in os.walk(root):
        if "__pycache__" in dirpath.split(os.sep):
          continue
        for filename in filenames:
          path = os.path.join(dirpath, filename)
          if filename.endswith((".pyc", ".py")):
            continue
          rel_path = os.path.relpath(path, PROJECT_ROOT)
          for line_no, line in enumerate(_read(rel_path).splitlines(), start=1):
            if make_call.search(line):
              offenders.append(f"{rel_path}:{line_no}: {line}")

    assert offenders == []


class TestRemoteInstallDirs:
  def test_remote_install_dirs_include_sqlite_data_dir(self):
    lib = _read(".mise/shared/deploy/lib.sh")
    setup = _read(".mise/tasks/deploy/setup")
    assert "${install_dir}/data" in lib
    assert "${install_dir}/data" in setup


class TestDeployConfigTask:
  def test_no_inline_python_heredocs_in_deploy_config(self):
    """deploy/config must not contain <<PY or <<PYREMOTE heredocs."""
    import re

    text = _read(".mise/tasks/deploy/config")
    heredoc_pattern = re.compile(r"<<'?PYREMOTE|<<'?PY\b", re.IGNORECASE)
    matches = heredoc_pattern.findall(text)
    assert matches == [], f"Found {len(matches)} inline Python heredoc(s) in deploy/config: {matches}"

  def test_deploy_config_uses_lib_helpers_for_python(self):
    """deploy/config must delegate Python work via lib/ helper files."""
    text = _read(".mise/tasks/deploy/config")
    assert "lib/stamp_daemon.py" in text
    assert "lib/stamp_ffmpeg.py" in text

  def test_deploy_config_depends_on_deploy_check(self):
    """deploy:config must depend on deploy:check so local.yml and DEPLOY_HOSTS are validated first."""
    text = _read(".mise/tasks/deploy/config")
    assert '#MISE depends=["deploy:check"]' in text

  def test_deploy_remote_chains_config_then_docker(self):
    text = _read(".mise/tasks/deploy/remote")
    cfg_pos = text.find("mise run deploy:config")
    dkr_pos = text.find("mise run deploy:docker")
    assert cfg_pos != -1, "deploy:remote must run deploy:config"
    assert dkr_pos != -1, "deploy:remote must run deploy:docker"
    assert cfg_pos < dkr_pos, "deploy:config must run before deploy:docker"

  def test_deploy_remote_closes_plane_tasks_after_deploy_and_never_fails(self):
    text = _read(".mise/tasks/deploy/remote")
    assert text.find("mise run deploy:docker") < text.find("scripts/plane_close_deployed.py")
    assert 'plane_close_deployed.py "${plane_args[@]}" || true' in text
    assert "SKIP_PLANE_CLOSE" in text and "PLANE_CLOSE_DRY_RUN" in text

  def test_deploy_docker_runs_down_then_up_force_recreate(self):
    text = _read(".mise/tasks/deploy/docker")
    down_pos = text.find('"--profile $profile down')
    up_pos = text.find('"--profile $profile up -d --force-recreate')
    assert down_pos != -1, "deploy:docker must run `compose down` before `up`"
    assert up_pos != -1, "deploy:docker must run `compose up -d --force-recreate`"
    assert down_pos < up_pos, "compose down must precede compose up"

  def test_deploy_docker_pushes_only_compose_yml(self):
    """deploy:docker should not rsync the whole codebase any more."""
    text = _read(".mise/tasks/deploy/docker")
    assert "docker/docker-compose.yml" in text
    assert "sync_codebase_to_host" not in text


class TestDeployLibHelpers:
  def _run_stamp_daemon(
    self,
    deploy_dir,
    services,
    *,
    api_key="",
    db_url="",
    ffmpeg_dir="",
    node_name="",
    workers="",
    daemon_overrides=None,
    profiles_overrides=None,
  ):
    services_b64 = b64encode(json.dumps(services).encode()).decode()
    daemon_overrides_b64 = b64encode(json.dumps(daemon_overrides).encode()).decode() if daemon_overrides else ""
    profiles_b64 = b64encode(json.dumps(profiles_overrides).encode()).decode() if profiles_overrides else ""
    args = [
      PYTHON,
      ".mise/shared/deploy/lib/stamp_daemon.py",
      str(deploy_dir),
      b64encode(api_key.encode()).decode() if api_key else "",
      b64encode(db_url.encode()).decode() if db_url else "",
      b64encode(ffmpeg_dir.encode()).decode() if ffmpeg_dir else "",
      b64encode(node_name.encode()).decode() if node_name else "",
      "",
      "",
      "",
      services_b64,
      "",  # base_overrides_b64
      profiles_b64,
      b64encode(str(workers).encode()).decode() if workers != "" else "",
      daemon_overrides_b64,
    ]
    return subprocess.run(args, cwd=PROJECT_ROOT, capture_output=True, text=True, check=False)

  def test_stamp_daemon_writes_kebab_case_credentials(self, tmp_path):
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\n")
    (config_dir / "daemon.env").write_text("# existing\n")

    result = self._run_stamp_daemon(deploy_dir, {}, api_key="abc123", db_url="postgresql://x", ffmpeg_dir="/usr/local/bin")
    assert result.returncode == 0, result.stderr or result.stdout
    content = (config_dir / "sma-ng.yml").read_text()
    assert "api-key: abc123" in content
    assert "db-url: postgresql://x" in content
    assert "ffmpeg-dir: /usr/local/bin" in content

  def test_stamp_daemon_writes_workers_when_provided(self, tmp_path):
    """`hosts.<label>.workers` (or `deploy.workers`) lands in
    `daemon.workers` so the daemon picks it up without CLI/env nudging."""
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\n")
    (config_dir / "daemon.env").write_text("# existing\n")

    result = self._run_stamp_daemon(deploy_dir, {}, workers="6")
    assert result.returncode == 0, result.stderr or result.stdout
    content = (config_dir / "sma-ng.yml").read_text()
    assert "workers: 6" in content

  def test_stamp_daemon_skips_workers_when_unset(self, tmp_path):
    """An empty workers arg must NOT touch `daemon.workers` so the daemon's
    own default (or a manually-edited value) survives the roll."""
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon:\n  workers: 12\n")
    (config_dir / "daemon.env").write_text("# existing\n")

    result = self._run_stamp_daemon(deploy_dir, {}, api_key="abc")
    assert result.returncode == 0, result.stderr or result.stdout
    content = (config_dir / "sma-ng.yml").read_text()
    assert "workers: 12" in content  # untouched

  def test_stamp_daemon_ignores_invalid_workers(self, tmp_path):
    """Non-positive / non-integer values are dropped silently (treated as
    'leave existing alone'). Prevents a stray `workers: 0` from breaking
    the daemon."""
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon:\n  workers: 4\n")
    (config_dir / "daemon.env").write_text("# existing\n")

    for bad in ("0", "-2", "abc", "  "):
      result = self._run_stamp_daemon(deploy_dir, {}, workers=bad)
      assert result.returncode == 0, result.stderr or result.stdout
    content = (config_dir / "sma-ng.yml").read_text()
    assert "workers: 4" in content

  def test_stamp_daemon_writes_nested_service_credentials(self, tmp_path):
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\nservices: {}\n")
    (config_dir / "daemon.env").write_text("# existing\n")

    services = {
      "sonarr": {
        "main": {"url": "http://sonarr.example.com", "apikey": "tv-key", "path": "/media/tv", "profile": "rq"},
        "kids": {"url": "http://sonarr-kids.example.com", "apikey": "kids-key", "path": "/media/tv/Kids", "profile": "lq"},
      },
      "plex": {
        "main": {"url": "http://plex.example.com:32400", "token": "plex-token"},
      },
    }
    result = self._run_stamp_daemon(deploy_dir, services)
    assert result.returncode == 0, result.stderr or result.stdout
    content = (config_dir / "sma-ng.yml").read_text()

    # Service blocks must end up under services.<type>.<instance>, not at the root.
    assert "services:" in content
    assert "sonarr:" in content
    assert "main:" in content
    assert "url: http://sonarr.example.com" in content
    assert "apikey: tv-key" in content
    assert "kids:" in content
    assert "apikey: kids-key" in content
    assert "token: plex-token" in content
    # Routing-only metadata must NOT leak into the service block.
    assert "path: /media/tv\n" not in content.split("services:")[1]
    # ...but it MUST appear in the routing rules below.
    assert "match: /media/tv" in content
    assert "match: /media/tv/Kids" in content

  def test_stamp_daemon_builds_routing_longest_match_first(self, tmp_path):
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\nservices: {}\n")
    (config_dir / "daemon.env").write_text("# existing\n")

    services = {
      "sonarr": {
        "main": {"url": "http://x", "path": "/media/tv", "profile": "rq"},
        "kids": {"url": "http://y", "path": "/media/tv/Kids", "profile": "lq"},
      },
    }
    result = self._run_stamp_daemon(deploy_dir, services)
    assert result.returncode == 0, result.stderr or result.stdout

    content = (config_dir / "sma-ng.yml").read_text()
    # The longer prefix must appear in the routing list before the shorter one.
    kids_idx = content.find("/media/tv/Kids")
    tv_idx = content.find("match: /media/tv\n")
    assert kids_idx != -1 and tv_idx != -1
    assert kids_idx < tv_idx, "longest-match routing rule must be listed first"
    # The routing entry must reference services as <type>.<instance>.
    assert "- sonarr.main" in content
    assert "- sonarr.kids" in content

  def test_stamp_daemon_appends_autoscan_fanout_to_every_routing_rule(self, tmp_path):
    """An autoscan instance with no path/profile is treated as a fan-out
    target — its ref is appended to every generated routing rule's
    services list, so every transcode under any sonarr/radarr-managed
    path also fires Autoscan."""
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\nservices: {}\n")
    (config_dir / "daemon.env").write_text("# existing\n")

    services = {
      "sonarr": {
        "main": {"url": "http://x", "path": "/media/tv", "profile": "rq"},
      },
      "radarr": {
        "main": {"url": "http://y", "path": "/media/movies", "profile": "rq"},
      },
      "autoscan": {
        "main": {"url": "http://autoscan", "username": "u", "password": "p"},
      },
    }
    result = self._run_stamp_daemon(deploy_dir, services)
    assert result.returncode == 0, result.stderr or result.stdout
    content = (config_dir / "sma-ng.yml").read_text()

    import yaml as _y

    parsed = _y.safe_load(content)
    routing = parsed["daemon"]["routing"]
    assert len(routing) == 2
    for rule in routing:
      assert "autoscan.main" in rule["services"], f"fan-out missing from {rule}"
    # The autoscan instance itself must still be stamped under services.
    assert parsed["services"]["autoscan"]["main"]["url"] == "http://autoscan"
    assert parsed["services"]["autoscan"]["main"]["username"] == "u"

  def test_stamp_daemon_fans_tofa_out_to_every_routing_rule(self, tmp_path):
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\nservices: {}\n")
    (config_dir / "daemon.env").write_text("# existing\n")

    services = {
      "radarr": {"main": {"url": "http://y", "path": "/media/movies", "profile": "rq"}},
      "tofa": {"main": {"url": "http://tofa:33333", "webhook-secret": "shh", "enabled": "true"}},
    }
    result = self._run_stamp_daemon(deploy_dir, services)
    assert result.returncode == 0, result.stderr or result.stdout

    import yaml as _y

    parsed = _y.safe_load((config_dir / "sma-ng.yml").read_text())
    assert "tofa.main" in parsed["daemon"]["routing"][0]["services"]
    assert parsed["services"]["tofa"]["main"]["webhook-secret"] == "shh"
    assert parsed["services"]["tofa"]["main"]["enabled"] is True

  def test_stamp_daemon_expands_routes_list_into_routing_rules(self, tmp_path):
    """One instance carrying a `routes` list of {path, profile} pairs
    generates one routing rule per pair, all referencing that instance —
    no duplicate instances needed to route multiple library paths."""
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\nservices: {}\n")
    (config_dir / "daemon.env").write_text("# existing\n")

    services = {
      "sonarr": {
        "main": {
          "url": "http://sonarr",
          "apikey": "tv-key",
          "routes": [
            {"path": "/media/tv/1080P", "profile": "rq"},
            {"path": "/media/tv/4K", "profile": "hq"},
            {"path": "/media/tv/Kids", "profile": "lq"},
          ],
        },
      },
      "autoscan": {
        "main": {"url": "http://autoscan"},
      },
    }
    result = self._run_stamp_daemon(deploy_dir, services)
    assert result.returncode == 0, result.stderr or result.stdout
    content = (config_dir / "sma-ng.yml").read_text()

    import yaml as _y

    parsed = _y.safe_load(content)
    routing = parsed["daemon"]["routing"]
    by_match = {r["match"]: r for r in routing}
    assert set(by_match) == {"/media/tv/1080P", "/media/tv/4K", "/media/tv/Kids"}
    assert by_match["/media/tv/1080P"]["profile"] == "rq"
    assert by_match["/media/tv/4K"]["profile"] == "hq"
    assert by_match["/media/tv/Kids"]["profile"] == "lq"
    for rule in routing:
      assert "sonarr.main" in rule["services"]
      assert "autoscan.main" in rule["services"], f"fan-out missing from {rule}"
    # `routes` is routing-only metadata — it must not be stamped into
    # the service block.
    assert "routes" not in parsed["services"]["sonarr"]["main"]

  def test_recycle_bin_survives_local_yml_to_routing(self, tmp_path):
    """recycle-bin on a service instance covers all its routes, a route's own
    value wins, and plain daemon.routing rules keep theirs."""
    import yaml as _y

    local = tmp_path / "local.yml"
    local.write_text(
      "services:\n  radarr:\n    main:\n      url: http://radarr\n      recycle-bin: /bins/movies\n      routes:\n"
      "        - {path: /media/movies, profile: rq}\n        - {path: /media/movies/4K, profile: hq, recycle-bin: /bins/4k}\n"
      "  sonarr:\n    main: {url: http://sonarr, path: /media/tv, profile: rq}\n"
    )
    emitted = subprocess.run([sys.executable, "scripts/services-json.py", str(local)], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True)
    config_dir = tmp_path / "deploy" / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\nservices: {}\n")
    (config_dir / "daemon.env").write_text("# existing\n")
    overrides = {"routing": [{"match": "/downloads", "profile": "preserve", "recycle-bin": "/bins/other"}]}
    result = self._run_stamp_daemon(tmp_path / "deploy", json.loads(emitted.stdout), daemon_overrides=overrides)
    assert result.returncode == 0, result.stderr or result.stdout
    parsed = _y.safe_load((config_dir / "sma-ng.yml").read_text())
    bins = {r["match"]: r.get("recycle-bin") for r in parsed["daemon"]["routing"]}
    assert bins == {"/media/movies": "/bins/movies", "/media/movies/4K": "/bins/4k", "/media/tv": None, "/downloads": "/bins/other"}
    assert "recycle-bin" not in parsed["services"]["radarr"]["main"]

  def test_stamp_daemon_merges_legacy_path_and_routes(self, tmp_path):
    """The singular path/profile pair and a `routes` list compose:
    every pair becomes a rule."""
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\nservices: {}\n")
    (config_dir / "daemon.env").write_text("# existing\n")

    services = {
      "radarr": {
        "main": {
          "url": "http://radarr",
          "path": "/media/movies/1080P",
          "profile": "rq",
          "routes": [{"path": "/media/movies/4K", "profile": "hq"}],
        },
      },
    }
    result = self._run_stamp_daemon(deploy_dir, services)
    assert result.returncode == 0, result.stderr or result.stdout

    import yaml as _y

    parsed = _y.safe_load((config_dir / "sma-ng.yml").read_text())
    by_match = {r["match"]: r for r in parsed["daemon"]["routing"]}
    assert set(by_match) == {"/media/movies/1080P", "/media/movies/4K"}
    assert by_match["/media/movies/4K"]["profile"] == "hq"

  def test_services_json_preserves_routes_structure(self, tmp_path):
    """scripts/services-json.py must keep `routes` as structured JSON
    (list of path/profile dicts), not stringify it, and drop malformed
    entries."""
    local_yml = tmp_path / "local.yml"
    local_yml.write_text(
      "services:\n"
      "  sonarr:\n"
      "    main:\n"
      "      url: http://sonarr\n"
      "      apikey: abc\n"
      "      routes:\n"
      "        - path: /media/tv/1080P\n"
      "          profile: rq\n"
      "        - path: /media/tv/4K\n"
      "          profile: hq\n"
      "        - path: /media/tv/broken\n"  # no profile -> dropped
      "        - just-a-string\n"  # not a dict -> dropped
      "  plex:\n"
      "    main:\n"
      "      url: http://plex\n"
      "      token: t\n"
    )
    result = subprocess.run(
      [PYTHON, "scripts/services-json.py", str(local_yml)],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    out = json.loads(result.stdout)
    assert out["sonarr"]["main"]["routes"] == [
      {"path": "/media/tv/1080P", "profile": "rq"},
      {"path": "/media/tv/4K", "profile": "hq"},
    ]
    # Scalar fields still stringified as before.
    assert out["plex"]["main"]["url"] == "http://plex"

  def test_stamp_daemon_does_not_write_sma_node_name_to_daemon_env(self, tmp_path):
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "daemon.env").write_text("# existing\n")
    result = self._run_stamp_daemon(deploy_dir, {}, node_name="sma-slave0")
    assert result.returncode == 0, result.stderr or result.stdout
    content = (config_dir / "daemon.env").read_text()
    assert "SMA_NODE_NAME" not in content

  def test_stamp_daemon_propagates_daemon_overrides(self, tmp_path):
    """Generic daemon-section keys from setup/local.yml (path-rewrites,
    strict-routing, etc.) must deep-merge into the generated daemon block."""
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\n")
    overrides = {
      "strict-routing": True,
      "path-rewrites": [{"from": "/mnt/local/", "to": "/mnt/unionfs/"}],
    }
    result = self._run_stamp_daemon(deploy_dir, {}, daemon_overrides=overrides)
    assert result.returncode == 0, result.stderr or result.stdout
    content = (config_dir / "sma-ng.yml").read_text()
    assert "strict-routing: true" in content
    assert "from: /mnt/local/" in content
    assert "to: /mnt/unionfs/" in content

  def test_stamp_daemon_merges_plain_folder_routing_from_local_yml(self, tmp_path):
    """local.yml daemon.routing rules for paths no service covers (e.g. a
    downloader drop folder) are kept verbatim — no fan-out services — while
    a rule whose match a service already generates is dropped in favour of
    the services-derived one."""
    import yaml as _y

    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "sma-ng.yml").write_text("daemon: {}\nservices: {}\n")
    services = {
      "sonarr": {"main": {"url": "http://x", "path": "/media/tv", "profile": "rq"}},
      "autoscan": {"main": {"url": "http://autoscan"}},
    }
    overrides = {
      "routing": [
        {"match": "/downloads/metube", "profile": "preserve"},
        {"match": "/media/tv", "profile": "lq", "services": ["sonarr.main"]},
      ],
    }
    result = self._run_stamp_daemon(deploy_dir, services, daemon_overrides=overrides)
    assert result.returncode == 0, result.stderr or result.stdout
    routing = _y.safe_load((config_dir / "sma-ng.yml").read_text())["daemon"]["routing"]
    by_match = {r["match"]: r for r in routing}
    assert set(by_match) == {"/downloads/metube", "/media/tv"}
    assert by_match["/downloads/metube"] == {"match": "/downloads/metube", "profile": "preserve", "services": []}
    assert by_match["/media/tv"]["profile"] == "rq"
    assert by_match["/media/tv"]["services"] == ["sonarr.main", "autoscan.main"]
    # longest match first
    assert routing[0]["match"] == "/downloads/metube"

  def test_stamp_daemon_profiles_are_authoritative(self, tmp_path):
    """Profiles present in the stamped sample but absent from local.yml are
    reaped; profiles present in both are replaced wholesale (rather than
    deep-merged) so sample placeholder fields don't leak through when the
    operator's local.yml profile relies on inheriting from base.
    """
    deploy_dir = tmp_path / "deploy"
    config_dir = deploy_dir / "config"
    config_dir.mkdir(parents=True)
    # Pre-existing stamped file carries a stale `lq` profile + a stale
    # field on `rq.video.max-bitrate` that local.yml's rq doesn't override.
    (config_dir / "sma-ng.yml").write_text(
      "daemon: {}\n"
      "profiles:\n"
      "  rq:\n"
      "    video:\n"
      "      max-bitrate: 8000\n"  # stale, must be reaped
      "      preset: medium\n"
      "  lq:\n"  # entirely absent from local.yml, must be reaped
      "    video:\n"
      "      max-bitrate: 1200\n"
    )
    # local.yml.profiles.rq carries only audio + hdr overrides; no video.
    profiles_overrides = {
      "rq": {
        "audio": {"codec": ["eac3"]},
      },
    }
    result = self._run_stamp_daemon(deploy_dir, {}, profiles_overrides=profiles_overrides)
    assert result.returncode == 0, result.stderr or result.stdout
    content = (config_dir / "sma-ng.yml").read_text()
    # Stale lq profile is gone.
    assert " lq:" not in content
    # Stale rq.video fields are gone (wholesale-replace dropped them).
    assert "max-bitrate: 8000" not in content
    assert "preset: medium" not in content
    # Operator-specified rq.audio survives.
    assert "eac3" in content


class TestDeployMiseTask:
  def test_cluster_task_dispatches_verbs_to_shared_helpers(self):
    text = _read(".mise/tasks/cluster/_default")
    assert "cluster_compose.sh" in text
    for call in (
      'cluster_compose start "started"',
      'cluster_compose stop "stopped"',
      'cluster_compose restart "restarted"',
      'cluster_compose ps "status checked"',
      "cluster_reload",
      "cluster_upgrade",
      'cluster_action "$verb"',
    ):
      assert call in text, call
    for rel in (".mise/tasks/cluster/_default", ".mise/shared/deploy/cluster_reload.sh", ".mise/shared/deploy/cluster_upgrade.sh"):
      assert "deploy:mise" not in _read(rel), rel

  def test_cluster_reload_scopes_hosts(self):
    text = _read(".mise/shared/deploy/cluster_reload.sh")
    assert "select_cluster_hosts" in text
    assert "/reload" in text

  def test_cluster_upgrade_keeps_drain_timeout_and_scopes_hosts(self):
    text = _read(".mise/shared/deploy/cluster_upgrade.sh")
    assert "select_cluster_hosts" in text
    assert "DRAIN_TIMEOUT:-1800" in text
    assert "deploy:remote" in text

  def test_compose_gives_daemon_time_to_drain(self):
    compose = _read("docker/docker-compose.yml")
    assert compose.count("stop_grace_period: ${STOP_GRACE_PERIOD:-2m}") == compose.count("restart: unless-stopped")

  def test_lib_has_no_remote_mise_or_venv_helpers(self):
    lib = _read(".mise/shared/deploy/lib.sh")
    for gone in ("run_remote_mise_task", "ensure_remote_mise", "sync_codebase_to_host", "ensure_venv_ready", "install_remote_base_deps", "venv_dir"):
      assert gone not in lib, gone

  def test_deploy_setup_seeds_docker_host_without_code_sync(self):
    setup = _read(".mise/tasks/deploy/setup")
    assert "ensure_remote_docker" in setup
    assert "daemon.env" in setup
    assert "rsync" not in setup
    assert "ensure_remote_mise" not in setup

  def test_deploy_docker_can_override_compose_image_and_tag(self):
    lib = _read(".mise/shared/deploy/lib.sh")
    compose = _read("docker/docker-compose.yml")
    assert 'sma_image="${IMAGE:-$($cfg image "")}"' in lib
    assert 'sma_image_tag="${IMAGE_TAG:-$($cfg image_tag "")}"' in lib
    assert '_append_env IMAGE              "$sma_image"' in lib
    assert '_append_env IMAGE_TAG          "$sma_image_tag"' in lib
    assert "_append_env SMA_DB_URL" not in lib
    assert "_append_env SMA_DAEMON_DB_URL" not in lib
    assert "image: ${IMAGE:-ghcr.io/newdave/sma-ng}:${IMAGE_TAG:-latest}" in compose

  def test_no_task_uses_quoted_cfg_variable(self):
    task_root = os.path.join(PROJECT_ROOT, ".mise/tasks")
    offenders = []
    for dirpath, _, filenames in os.walk(task_root):
      for filename in filenames:
        path = os.path.join(dirpath, filename)
        rel_path = os.path.relpath(path, PROJECT_ROOT)
        text = _read(rel_path)
        if '"$CFG"' in text:
          offenders.append(rel_path)
    assert offenders == [], f"Tasks still use quoted $CFG: {offenders}"


# ── Shared test fixture ───────────────────────────────────────────────────────

FIXTURE_LOCAL_YML = (
  textwrap.dedent(
    """
  deploy:
    hosts:
      - sma-node1
      - sma-node2
    deploy_dir: /opt/sma
    ssh_port: 22
    docker_profile: intel
    ffmpeg_dir: /usr/bin

  hosts:
    sma-node1:
      address: 192.168.1.10
      user: deploy
      docker_profile: intel-pg
      ffmpeg_dir: /usr/local/bin
    sma-node2:
      address: 192.168.1.11
      user: deploy

  daemon:
    api_key: test-api-key

  services:
    sonarr:
      main:
        url: http://sonarr.example.com
        apikey: test-sonarr-key
        path: /media/tv
        profile: rq
      kids:
        url: http://sonarr-kids.example.com
        apikey: test-kids-key
        path: /media/tv/Kids
        profile: lq
    plex:
      main:
        url: http://plex.example.com:32400
        token: test-plex-token
  """
  ).strip()
  + "\n"
)


@pytest.fixture()
def fixture_local_yml(tmp_path):
  p = tmp_path / "local.yml"
  p.write_text(FIXTURE_LOCAL_YML)
  return p


# ── TestLocalConfig ───────────────────────────────────────────────────────────


class TestLocalConfig:
  """Tests for scripts/local-config.py resolution logic."""

  def _run(self, fixture_local_yml, *args):
    result = subprocess.run(
      [sys.executable, "scripts/local-config.py", str(fixture_local_yml), *args],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout

  def test_deploy_hosts_returns_space_separated_list(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "deploy", "hosts", "")
    assert out == "sma-node1 sma-node2"

  def test_deploy_deploy_dir_returns_global_default(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "deploy", "deploy_dir", "")
    assert out == "/opt/sma"

  def test_host_inherits_deploy_ffmpeg_dir(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "sma-node2", "ffmpeg_dir", "")
    assert out == "/usr/bin"

  def test_host_overrides_deploy_ffmpeg_dir(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "sma-node1", "ffmpeg_dir", "")
    assert out == "/usr/local/bin"

  def test_host_override_docker_profile(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "sma-node1", "docker_profile", "")
    assert out == "intel-pg"

  def test_host_inherits_docker_profile_from_deploy(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "sma-node2", "docker_profile", "")
    assert out == "intel"

  def test_daemon_api_key_resolves(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "daemon", "api_key", "")
    assert out == "test-api-key"

  def test_service_section_resolves_main_instance_by_default(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "sonarr", "apikey", "")
    assert out == "test-sonarr-key"

  def test_service_section_resolves_named_instance_via_dot(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "sonarr.kids", "apikey", "")
    assert out == "test-kids-key"

  def test_service_section_resolves_plex_token(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "plex", "token", "")
    assert out == "test-plex-token"

  def test_missing_key_returns_default(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "sma-node1", "ssh_key", "fallback")
    assert out == "fallback"

  def test_host_address_resolves(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "sma-node1", "address", "")
    assert out == "192.168.1.10"

  def test_host_user_resolves(self, fixture_local_yml):
    out = self._run(fixture_local_yml, "sma-node1", "user", "")
    assert out == "deploy"


# ── TestInitHostContext ───────────────────────────────────────────────────────


class TestInitHostContext:
  """Tests for init_host_context and init_docker_host_context in lib.sh."""

  def _run_bash(self, fixture_local_yml, script_body):
    bash_script = textwrap.dedent(
      f"""
      set -euo pipefail
      cd {PROJECT_ROOT!r}
      source venv/bin/activate
      source .mise/shared/deploy/lib.sh
      LOCAL={str(fixture_local_yml)!r}
      {script_body}
      """
    )
    return subprocess.run(
      ["bash", "-lc", bash_script],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
    )

  def test_ssh_target_resolves_to_user_at_address(self, fixture_local_yml):
    result = self._run_bash(
      fixture_local_yml,
      "init_host_context sma-node1\nprintf '%s' \"$ssh_target\"",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "deploy@192.168.1.10"

  def test_deploy_dir_resolves_from_deploy_section(self, fixture_local_yml):
    result = self._run_bash(
      fixture_local_yml,
      "init_host_context sma-node1\nprintf '%s' \"$dir\"",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "/opt/sma"

  def test_ffmpeg_dir_host_override_takes_precedence(self, fixture_local_yml):
    result = self._run_bash(
      fixture_local_yml,
      "init_host_context sma-node1\nprintf '%s' \"$ffmpeg_dir\"",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "/usr/local/bin"

  def test_ffmpeg_dir_falls_back_to_deploy_default(self, fixture_local_yml):
    result = self._run_bash(
      fixture_local_yml,
      "init_host_context sma-node2\nprintf '%s' \"$ffmpeg_dir\"",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "/usr/bin"

  def test_docker_profile_host_override(self, fixture_local_yml):
    result = self._run_bash(
      fixture_local_yml,
      "init_docker_host_context sma-node1\nprintf '%s' \"$profile\"",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "intel-pg"

  def test_docker_profile_inherits_deploy_default(self, fixture_local_yml):
    result = self._run_bash(
      fixture_local_yml,
      "init_docker_host_context sma-node2\nprintf '%s' \"$profile\"",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "intel"

  def test_second_host_ssh_target_resolves(self, fixture_local_yml):
    result = self._run_bash(
      fixture_local_yml,
      "init_host_context sma-node2\nprintf '%s' \"$ssh_target\"",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "deploy@192.168.1.11"


# ── TestLcHelper ─────────────────────────────────────────────────────────────


class TestLcHelper:
  """Tests for the lc() shorthand in lib.sh."""

  def _run_bash(self, fixture_local_yml, script_body):
    bash_script = textwrap.dedent(
      f"""
      set -euo pipefail
      cd {PROJECT_ROOT!r}
      source venv/bin/activate
      source .mise/shared/deploy/lib.sh
      LOCAL={str(fixture_local_yml)!r}
      {script_body}
      """
    )
    return subprocess.run(
      ["bash", "-lc", bash_script],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
    )

  def test_lc_resolves_deploy_hosts(self, fixture_local_yml):
    result = self._run_bash(fixture_local_yml, 'printf "%s" "$(lc deploy hosts "")"')
    assert result.returncode == 0, result.stderr
    assert result.stdout == "sma-node1 sma-node2"

  def test_lc_resolves_daemon_api_key(self, fixture_local_yml):
    result = self._run_bash(fixture_local_yml, 'printf "%s" "$(lc daemon api_key "")"')
    assert result.returncode == 0, result.stderr
    assert result.stdout == "test-api-key"

  def test_lc_returns_default_for_missing_key(self, fixture_local_yml):
    result = self._run_bash(fixture_local_yml, 'printf "%s" "$(lc deploy nonexistent_key fallback)"')
    assert result.returncode == 0, result.stderr
    assert result.stdout == "fallback"


# ── TestDeployCheck ───────────────────────────────────────────────────────────


class TestDeployCheck:
  """Tests for .mise/tasks/deploy/check."""

  def test_check_fails_when_local_yml_missing(self):
    text = _read(".mise/tasks/deploy/check")
    assert '! -f "$LOCAL"' in text
    assert "exit 1" in text

  def test_check_fails_when_hosts_empty(self):
    text = _read(".mise/tasks/deploy/check")
    assert '-z "$DEPLOY_HOSTS"' in text
    assert "exit 1" in text

  def test_check_prints_deployment_targets(self):
    text = _read(".mise/tasks/deploy/check")
    assert "Deployment targets:" in text

  def test_deploy_check_uses_hosts_key_not_deploy_hosts(self):
    text = _read(".mise/tasks/deploy/check")
    assert "deploy hosts" in text
    assert "deploy DEPLOY_HOSTS" not in text

  def test_deploy_check_does_not_use_quoted_cfg(self):
    text = _read(".mise/tasks/deploy/check")
    assert '"$CFG"' not in text


class TestLifecycleTaskFixes:
  @pytest.mark.parametrize("gpu,expected", [("qsv", "gpu: qsv"), ("nvenc", "gpu: nvenc"), ("software", "gpu: ''"), ("", "gpu: ''")])
  def test_generate_configs_sets_base_video_gpu(self, tmp_path, gpu, expected):
    result = subprocess.run(
      ["./scripts/generate-configs.sh"],
      cwd=PROJECT_ROOT,
      capture_output=True,
      text=True,
      check=False,
      env={**os.environ, "GPU": gpu, "CONFIG_DIR": str(tmp_path)},
    )
    assert result.returncode == 0, result.stderr
    text = (tmp_path / "sma-ng.yml").read_text()
    assert "  video:\n    %s\n" % expected in text

  def test_daemon_start_defers_bind_settings_to_config(self):
    commands = [line for line in _read(".mise/tasks/daemon/start").splitlines() if not line.startswith("#")]
    assert '"$PY" daemon.py "$@"' in commands
    assert not any("--host" in line or "--port" in line for line in commands)


class TestDeployDockerSystemdHost:
  """deploy:docker on a host where systemd runs sma-ng through Podman (Quadlet)."""

  def _run(self, tmp_path, ssh_body):
    root = tmp_path / "repo"
    for rel in (".mise", "scripts", "docker"):
      shutil.copytree(os.path.join(PROJECT_ROOT, rel), root / rel)
    (root / "resources").symlink_to(os.path.join(PROJECT_ROOT, "resources"))
    (root / "setup").mkdir()
    (root / "setup/local.yml").write_text("deploy:\n  hosts: [node1]\n  deploy_dir: /opt/sma\n  docker_profile: intel\nhosts:\n  node1:\n    address: 192.0.2.1\n    user: root\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls"
    stubs = {
      "python3": f'exec {sys.executable} "$@"',
      "ssh": f'cmd="${{@: -1}}"; echo "ssh $cmd" >> {log}\n{ssh_body}',
      "rsync": f"echo rsync >> {log}",
      "docker": "exit 1",
    }
    for name, body in stubs.items():
      (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
      (bin_dir / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "HEALTH_TIMEOUT": "0"}
    for name in ("HOST", "HOSTS", "IMAGE", "IMAGE_TAG"):
      env.pop(name, None)
    result = subprocess.run(["bash", ".mise/tasks/deploy/docker"], cwd=root, env=env, capture_output=True, text=True, check=False)
    return result, log.read_text()

  def test_restarts_the_unit_and_never_touches_docker(self, tmp_path):
    result, calls = self._run(tmp_path, 'case "$cmd" in *SourcePath*) echo /etc/containers/systemd/sma-ng.container ;; esac')
    assert result.returncode == 0, result.stderr
    assert "systemctl restart sma-ng.service" in calls
    assert "/health" in calls
    assert "docker" not in calls
    assert "rsync" not in calls

  def test_failed_restart_fails_the_deploy(self, tmp_path):
    result, _ = self._run(tmp_path, 'case "$cmd" in *SourcePath*) echo /etc/containers/systemd/sma-ng.container ;; *restart*) exit 1 ;; esac')
    assert result.returncode == 1
    assert "could not restart sma-ng.service" in result.stderr

  def test_unreadable_unit_state_does_not_fall_back_to_docker(self, tmp_path):
    result, calls = self._run(tmp_path, 'case "$cmd" in *SourcePath*) exit 255 ;; esac')
    assert result.returncode == 1
    assert "docker" not in calls

  def test_other_hosts_still_use_compose(self, tmp_path):
    result, calls = self._run(tmp_path, "exit 0")
    assert result.returncode == 0, result.stderr
    assert "docker compose --profile intel pull" in calls
    assert "systemctl restart" not in calls

  def test_setup_skips_docker_install_on_systemd_hosts(self):
    setup = _read(".mise/tasks/deploy/setup")
    assert setup.index('remote_quadlet_unit "$host"') < setup.index('ensure_remote_docker "$host"')
