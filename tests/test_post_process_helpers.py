"""Post-process helper safety: private helpers are never run as hooks,
and the sample submitter scripts target a route the daemon serves."""

import glob
import os
import subprocess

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


def test_sample_submitters_keep_credentials_out_of_curl_argv(tmp_path):
  scripts = glob.glob(os.path.join(PROJECT_ROOT, "setup", "post_process", "*_post_process.sh"))
  assert scripts
  for path in scripts:
    with open(path) as f:
      text = f.read()
    assert "AUTH_ARGS" not in text, path
    assert '-H "X-API-Key' not in text, path

  # Behavioral check: fake curl records argv and stdin; the key must only be on stdin.
  bin_dir = tmp_path / "bin"
  bin_dir.mkdir()
  argv_log = tmp_path / "argv"
  stdin_log = tmp_path / "stdin"
  fake = bin_dir / "curl"
  fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{argv_log}"\ncat > "{stdin_log}"\n')
  fake.chmod(0o755)
  script = os.path.join(PROJECT_ROOT, "setup", "post_process", "sonarr_post_process.sh")
  snippet = f'source <(sed -n "/^_curl_quote()/,/^curl_get()/p" "{script}" | sed "$ d"); sma_curl -sf http://x/y'
  env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "DAEMON_API_KEY": 'sekrit"key'}
  subprocess.run(["bash", "-c", snippet], env=env, check=True)
  assert "sekrit" not in argv_log.read_text()
  assert stdin_log.read_text().strip() == 'header = "X-API-Key: sekrit\\"key"'
