"""Tests for shared trigger shell helpers (media filtering, submit counting)."""

import os
import shutil
import stat
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMMON = os.path.join(ROOT, "triggers", "lib", "common.sh")

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")


def _fake_curl(bindir, exit_code):
  path = os.path.join(bindir, "curl")
  with open(path, "w") as f:
    f.write("#!/bin/sh\nexit %d\n" % exit_code)
  os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)


def _run(snippet, bindir, extra_env=None):
  env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"])
  env.update(extra_env or {})
  return subprocess.run(
    ["bash", "-c", 'set -euo pipefail; . "$1"; sma_init_daemon; ' + snippet, "bash", COMMON],
    capture_output=True,
    text=True,
    env=env,
    check=False,
  )


def test_only_media_files_submitted(tmp_path):
  bindir = str(tmp_path / "bin")
  os.makedirs(bindir)
  _fake_curl(bindir, 0)
  media = tmp_path / "dl"
  media.mkdir()
  (media / "a.mkv").write_text("x")
  (media / "b.MP4").write_text("x")
  (media / "c.nfo").write_text("x")
  (media / "d.txt").write_text("x")
  r = _run('sma_submit_path "$2"'.replace("$2", str(media)), bindir)
  assert r.stdout.strip() == "2 0"


def test_failed_submissions_counted(tmp_path):
  bindir = str(tmp_path / "bin")
  os.makedirs(bindir)
  _fake_curl(bindir, 22)
  media = tmp_path / "dl"
  media.mkdir()
  (media / "a.mkv").write_text("x")
  r = _run('sma_submit_path "%s"' % media, bindir)
  assert r.stdout.strip() == "0 1"
  assert "Failed to submit" in r.stderr


def test_no_media_reports_zero(tmp_path):
  bindir = str(tmp_path / "bin")
  os.makedirs(bindir)
  _fake_curl(bindir, 0)
  media = tmp_path / "dl"
  media.mkdir()
  (media / "readme.nfo").write_text("x")
  r = _run('sma_submit_path "%s"' % media, bindir)
  assert r.stdout.strip() == "0 0"


def _recording_curl(bindir, log):
  """Fake curl that logs argv and, when called with `-K -`, the config read from stdin."""
  path = os.path.join(bindir, "curl")
  with open(path, "w") as f:
    f.write('#!/bin/sh\n{ echo "ARGV: $*"; if [ "$1" = "-K" ] && [ "$2" = "-" ]; then echo "STDIN: $(cat)"; fi; } >> "%s"\nexit 0\n' % log)
  os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)


def _submit_one(tmp_path, env):
  bindir = str(tmp_path / "bin")
  os.makedirs(bindir)
  log = str(tmp_path / "curl.log")
  _recording_curl(bindir, log)
  media = tmp_path / "dl"
  media.mkdir()
  (media / "a.mkv").write_text("x")
  r = _run('sma_submit_path "%s"' % media, bindir, env)
  return r, open(log).read()


def test_basic_credentials_via_stdin_not_argv(tmp_path):
  r, text = _submit_one(tmp_path, {"DAEMON_USERNAME": "alice", "DAEMON_PASSWORD": 's3"cret'})
  assert r.stdout.strip() == "1 0"
  assert 'STDIN: user = "alice:s3\\"cret"' in text
  argv = text.split("STDIN:")[0]
  assert "alice" not in argv and "cret" not in argv


def test_api_key_via_stdin_not_argv(tmp_path):
  _, text = _submit_one(tmp_path, {"DAEMON_API_KEY": "topsecretkey"})
  assert 'STDIN: header = "X-API-Key: topsecretkey"' in text
  assert "topsecretkey" not in text.split("STDIN:")[0]


def test_no_credentials_means_plain_curl(tmp_path):
  _, text = _submit_one(tmp_path, {"DAEMON_API_KEY": "", "DAEMON_USERNAME": "", "DAEMON_PASSWORD": ""})
  assert "-K" not in text and "STDIN" not in text


def test_scan_sends_basic_auth_and_timeouts(tmp_path):
  bindir = str(tmp_path / "bin")
  os.makedirs(bindir)
  log = str(tmp_path / "curl.log")
  path = os.path.join(bindir, "curl")
  with open(path, "w") as f:
    f.write(
      "#!/bin/sh\n"
      '{ echo "ARGV: $*"; [ "$1" = "-K" ] && echo "STDIN: $(cat)"; } >> "%s"\n'
      'o=""; p=""; for a in "$@"; do [ "$p" = "-o" ] && o="$a"; p="$a"; done\n'
      '[ -n "$o" ] && echo \'{"job_id": "j1"}\' > "$o"\n'
      "printf 200\n" % log
    )
  os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
  env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"], DAEMON_USERNAME="bob", DAEMON_PASSWORD="pw")
  env.pop("DAEMON_API_KEY", None)
  env["INSTALL_DIR"] = str(tmp_path / "none")
  scan = os.path.join(ROOT, "triggers", "cli", "scan.sh")
  r = subprocess.run(["bash", scan, "/media/x.mkv"], capture_output=True, text=True, env=env, check=False)
  assert r.returncode == 0, r.stderr
  text = open(log).read()
  assert 'STDIN: user = "bob:pw"' in text
  assert "--connect-timeout" in text and "--max-time" in text
  assert "bob" not in text.split("STDIN:")[0]
