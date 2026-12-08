"""Post-process helper safety: private helpers are never run as hooks,
and the sample submitter scripts target a route the daemon serves."""

import glob
import os
import subprocess

import pytest

from resources import postprocess as postprocess_module
from resources.postprocess import PostProcessor

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_gather_scripts_skips_underscore_helpers(tmp_path, monkeypatch):
  (tmp_path / "resources").mkdir()
  pp_dir = tmp_path / "post_process"
  pp_dir.mkdir()
  for name in ("hook.py", "_json_helper.py", "notes.md"):
    (pp_dir / name).write_text("#!/bin/sh\n")
  monkeypatch.setattr(postprocess_module, "__file__", str(tmp_path / "resources" / "postprocess.py"))
  scripts = PostProcessor(["/file.mp4"]).scripts
  assert [os.path.basename(s) for s in scripts] == ["hook.py"]


def test_sample_submitters_post_to_served_webhook_route():
  scripts = glob.glob(os.path.join(PROJECT_ROOT, "setup", "post_process", "*_post_process.sh"))
  assert scripts
  for path in scripts:
    with open(path) as f:
      text = f.read()
    assert '"${DAEMON_BASE}/webhook"' not in text, path
    assert "${DAEMON_BASE}/webhook/generic" in text, path


SCRIPTS = sorted(glob.glob(os.path.join(PROJECT_ROOT, "setup", "post_process", "*_post_process.sh")))


def test_all_seven_submitters_present():
  assert len(SCRIPTS) == 7


@pytest.mark.parametrize("path", SCRIPTS, ids=os.path.basename)
def test_submitters_have_no_argv_credentials(path):
  with open(path) as f:
    text = f.read()
  assert "AUTH_ARGS" not in text
  assert '-H "X-API-Key' not in text
  assert "<<<" not in text.split("sma_curl()", 1)[1].split("}", 1)[0]


def _run_sma_curl(script, tmp_path, env_extra):
  bin_dir = tmp_path / "bin"
  bin_dir.mkdir(exist_ok=True)
  argv_log = tmp_path / "argv"
  stdin_log = tmp_path / "stdin"
  fake = bin_dir / "curl"
  fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{argv_log}"\ncat > "{stdin_log}"\n')
  fake.chmod(0o755)
  # Extract the credential helper block: from _curl_quote through the end of sma_curl.
  with open(script) as f:
    text = f.read()
  start = text.index("_curl_quote() {")
  end = text.index("\n}\n", text.index("sma_curl() {")) + 3
  helper = tmp_path / "helper.sh"
  helper.write_text(text[start:end])
  snippet = f'source "{helper}"; sma_curl -sf http://x/y'
  env = {k: v for k, v in os.environ.items() if not k.startswith("DAEMON_")}
  env.update({"PATH": f"{bin_dir}:{os.environ['PATH']}", **env_extra})
  subprocess.run(["bash", "-c", snippet], env=env, check=True)
  return argv_log.read_text(), stdin_log.read_text()


@pytest.mark.parametrize("path", SCRIPTS, ids=os.path.basename)
@pytest.mark.parametrize(
  "key,expected",
  [
    ('sekrit"key', 'header = "X-API-Key: sekrit\\"key"\n'),
    ("sek\\rit", 'header = "X-API-Key: sek\\\\rit"\n'),
    ('sek\nuser = "evil"', 'header = "X-API-Key: sek\\nuser = \\"evil\\""\n'),
    ("sek\rit", 'header = "X-API-Key: sek\\rit"\n'),
  ],
  ids=["quote", "backslash", "newline", "cr"],
)
def test_api_key_only_on_stdin(path, key, expected, tmp_path):
  argv, stdin = _run_sma_curl(path, tmp_path, {"DAEMON_API_KEY": key})
  assert "sek" not in argv
  assert stdin == expected
  assert stdin.count("\n") == 1


@pytest.mark.parametrize("path", SCRIPTS, ids=os.path.basename)
def test_basic_auth_only_on_stdin(path, tmp_path):
  argv, stdin = _run_sma_curl(path, tmp_path, {"DAEMON_USERNAME": "alice", "DAEMON_PASSWORD": 'p"w'})
  assert "alice" not in argv and 'p"w' not in argv
  assert stdin == 'user = "alice:p\\"w"\n'


@pytest.mark.parametrize("path", SCRIPTS, ids=os.path.basename)
def test_no_credentials_no_stdin_config(path, tmp_path):
  argv, stdin = _run_sma_curl(path, tmp_path, {})
  assert "-K" not in argv
  assert stdin == ""
