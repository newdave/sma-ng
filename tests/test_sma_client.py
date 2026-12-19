"""The client-only `sma`: one file that talks to a daemon, with no image or container engine."""

import http.server
import json
import os
import subprocess
import sys
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
  out = tmp_path_factory.mktemp("client") / "sma"
  subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_client.py"), "--out", str(out), "--commit", "abc1234"], check=True)
  return str(out)


@pytest.fixture
def daemon():
  posts = []

  class Handler(http.server.BaseHTTPRequestHandler):
    def _send(self, body):
      data = json.dumps(body).encode()
      self.send_response(200)
      self.send_header("Content-Type", "application/json")
      self.send_header("Content-Length", str(len(data)))
      self.end_headers()
      self.wfile.write(data)

    def do_GET(self):
      if self.path.startswith("/health"):
        self._send({"status": "ok", "version": "9.9.9", "node": "n1", "workers": 1, "jobs": {}})
      else:
        self._send({"paths": [], "jobs": []})

    def do_POST(self):
      posts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
      self._send({"status": "queued", "job_id": 41})

    def log_message(self, *args):
      pass

  server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
  threading.Thread(target=server.serve_forever, daemon=True).start()
  yield "127.0.0.1:%d" % server.server_port, posts
  server.shutdown()
  server.server_close()


def _run(client, tmp_path, *args, **extra):
  # -I -S: nothing from this checkout or its site-packages may be needed.
  env = {"PATH": "/nonexistent", "HOME": str(tmp_path), "SMA_NO_UPDATE_CHECK": "1", **extra}
  return subprocess.run([sys.executable, "-I", "-S", client, *args], capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


def test_convert_queues_on_the_daemon(client, tmp_path, daemon):
  address, posts = daemon
  (tmp_path / "a b.mkv").write_text("")
  r = _run(client, tmp_path, "convert", "a b.mkv", SMA_DAEMON=address)
  assert (r.returncode, r.stdout) == (0, "41\n"), r.stderr
  assert os.path.join(os.path.realpath(tmp_path), "a b.mkv") in json.dumps(posts)


def test_saved_target_is_used(client, tmp_path, daemon):
  address, posts = daemon
  assert _run(client, tmp_path, "target", "add", "nas", "http://" + address).returncode == 0
  assert _run(client, tmp_path, "target", "use", "nas").returncode == 0
  assert (tmp_path / ".config/sma/config.yml").is_file()
  r = _run(client, tmp_path, "repair", "/mnt/x.mkv")
  assert r.stdout == "41\n" and len(posts) == 1, r.stderr


def test_unreachable_daemon_never_runs_locally(client, tmp_path):
  r = _run(client, tmp_path, "convert", "/mnt/x.mkv", SMA_DAEMON="127.0.0.1:1")
  assert r.returncode == 3 and "not reachable" in r.stderr


@pytest.mark.parametrize("args", [["shell"], ["codecs"], ["--local", "convert", "/x"], ["daemon", "up"], ["logs"]])
def test_container_commands_are_refused(client, tmp_path, args):
  r = _run(client, tmp_path, *args)
  assert r.returncode == 2 and "client-only" in r.stderr


def test_upgrade_names_the_installer(client, tmp_path):
  r = _run(client, tmp_path, "upgrade")
  assert r.returncode == 2 and "--client-only" in r.stderr


def test_status_and_version_report_the_chosen_daemon(client, tmp_path, daemon):
  address, _ = daemon
  r = _run(client, tmp_path, "status", SMA_DAEMON=address)
  assert r.returncode == 0 and "answering at http://%s" % address in r.stdout and "container:" not in r.stdout
  r = _run(client, tmp_path, "version", SMA_DAEMON=address)
  assert r.returncode == 0, r.stderr
  assert r.stdout.startswith("sma client: ") and "unknown" not in r.stdout.splitlines()[0] and "abc1234" in r.stdout
  assert "9.9.9" in r.stdout
