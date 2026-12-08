"""Tests for daemon.py - job database, path config, and markdown rendering."""

import json
import os
import threading
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

from ruamel.yaml import YAML as _YAML


def _dump_daemon_yaml(path: str, daemon_data: dict, profiles: dict | None = None, services: dict | None = None) -> None:
  """Write a sma-ng.yml test fixture with the given daemon section content.

  Routing rules in ``daemon_data`` cross-reference profiles and services;
  the schema validator rejects unknown names. The helper auto-derives
  empty ``profiles`` / ``services`` entries for every name referenced from
  routing so tests don't have to declare them explicitly.
  """
  derived_profiles: dict = dict(profiles or {})
  derived_services: dict = {"sonarr": {}, "radarr": {}, "plex": {}}
  if services:
    for k, v in services.items():
      derived_services.setdefault(k, {}).update(v)
  for rule in daemon_data.get("routing", []):
    p = rule.get("profile")
    if p and p not in derived_profiles:
      derived_profiles[p] = {}
    for ref in rule.get("services", []) or []:
      if "." in ref:
        stype, sname = ref.split(".", 1)
        derived_services.setdefault(stype, {}).setdefault(sname, {"url": "http://localhost"})

  payload: dict = {"daemon": daemon_data, "services": derived_services}
  if derived_profiles:
    payload["profiles"] = derived_profiles
  y = _YAML()
  with open(path, "w") as f:
    y.dump(payload, f)


import pytest

from daemon import (
  STATUS_COMPLETED,
  STATUS_FAILED,
  STATUS_PENDING,
  ConfigLockManager,
  ConfigLogManager,
  DaemonServer,
  PathConfigManager,
  PostgreSQLJobDatabase,
  WebhookHandler,
  _inline,
  _load_dashboard_html,
  _render_markdown_to_html,
)
from resources.daemon.constants import STATUS_RUNNING, resolve_node_id
from resources.daemon.docs_ui import _load_admin_html, _load_docs_template
from resources.daemon.server import _is_public_ip_address, _resolve_advertised_host

DASHBOARD_HTML = _load_dashboard_html()
ADMIN_HTML = _load_admin_html()


class TestPathConfigManager:
  """Path-to-profile resolution via daemon.routing.

  The pre-cutover ``path_configs`` model (per-rule external config files)
  was replaced by ``daemon.routing`` rules pointing at named ``profiles``.
  ``get_config_for_path`` now always returns the single loaded sma-ng.yml;
  routing-derived profile selection lives in ``get_profile_for_path``.
  """

  def _yaml(self, tmp_path, body: dict) -> str:
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, body)
    return cfg

  def test_exact_match(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {"routing": [{"match": "/mnt/unionfs/Media/TV", "profile": "rq"}]},
    )
    pcm = PathConfigManager(cfg)
    assert pcm.get_config_for_path("/mnt/unionfs/Media/TV/show/ep.mkv") == cfg
    assert pcm.get_profile_for_path("/mnt/unionfs/Media/TV/show/ep.mkv") == "rq"

  def test_longest_prefix_wins(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {
        "routing": [
          {"match": "/mnt/unionfs/Media/Movies", "profile": "movies"},
          {"match": "/mnt/unionfs/Media/Movies/4K", "profile": "movies4k"},
        ],
      },
    )
    pcm = PathConfigManager(cfg)
    assert pcm.get_profile_for_path("/mnt/unionfs/Media/Movies/4K/film.mkv") == "movies4k"
    assert pcm.get_profile_for_path("/mnt/unionfs/Media/Movies/regular.mkv") == "movies"

  def test_rewrite_match_uses_rewritten_path(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {
        "path_rewrites": [{"from": "/mnt/local/Media", "to": "/mnt/unionfs/Media"}],
        "routing": [{"match": "/mnt/unionfs/Media/TV/1080P", "profile": "tv1080"}],
      },
    )
    pcm = PathConfigManager(cfg)
    assert pcm.get_profile_for_path("/mnt/local/Media/TV/1080P/TV Show/Season 01/episode.mkv") == "tv1080"

  def test_longest_rewrite_prefix_wins(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {
        "path_rewrites": [
          {"from": "/mnt/local", "to": "/mnt/general"},
          {"from": "/mnt/local/Media", "to": "/mnt/unionfs/Media"},
        ],
        "routing": [
          {"match": "/mnt/general/TV/1080P", "profile": "general"},
          {"match": "/mnt/unionfs/Media/TV/1080P", "profile": "specific"},
        ],
      },
    )
    pcm = PathConfigManager(cfg)
    assert pcm.get_profile_for_path("/mnt/local/Media/TV/1080P/show.mkv") == "specific"


class TestJobDedupeWindowProjection:
  def test_default_when_unset(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, {})
    assert PathConfigManager(cfg).job_dedupe_window_seconds == 21600

  def test_projects_from_yaml(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, {"job-dedupe-window-seconds": 120})
    assert PathConfigManager(cfg).job_dedupe_window_seconds == 120

  def test_zero_disables(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, {"job-dedupe-window-seconds": 0})
    assert PathConfigManager(cfg).job_dedupe_window_seconds == 0


class TestJobRetentionProjection:
  def test_default_when_unset(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, {})
    assert PathConfigManager(cfg).job_retention_days == 0

  def test_projects_from_yaml(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, {"job-retention-days": 7})
    assert PathConfigManager(cfg).job_retention_days == 7

  def test_init_default_without_config_file(self):
    assert PathConfigManager().job_retention_days == 0


class TestShouldSkipSameExtension:
  """``PathConfigManager.should_skip_same_extension`` filters directory
  submissions so files already at the configured output extension don't
  pollute the queue when ``process-same-extensions: false``."""

  @staticmethod
  def _write(tmp_path, body):
    cfg = str(tmp_path / "sma-ng.yml")
    y = _YAML()
    with open(cfg, "w") as f:
      y.dump(body, f)
    return cfg

  def test_skips_when_ext_matches_default_output(self, tmp_path):
    cfg = self._write(tmp_path, {})
    pcm = PathConfigManager(cfg)
    assert pcm.should_skip_same_extension("/mnt/unionfs/Media/Movies/x.mp4") is True
    assert pcm.should_skip_same_extension("/mnt/unionfs/Media/Movies/x.mkv") is False

  def test_does_not_skip_when_force_convert(self, tmp_path):
    cfg = self._write(tmp_path, {"base": {"converter": {"force-convert": True}}})
    pcm = PathConfigManager(cfg)
    assert pcm.should_skip_same_extension("/mnt/unionfs/Media/Movies/x.mp4") is False

  def test_does_not_skip_when_process_same_extensions_true(self, tmp_path):
    cfg = self._write(tmp_path, {"base": {"converter": {"process-same-extensions": True}}})
    pcm = PathConfigManager(cfg)
    assert pcm.should_skip_same_extension("/mnt/unionfs/Media/Movies/x.mp4") is False

  def test_skips_with_alternative_output_extension(self, tmp_path):
    cfg = self._write(tmp_path, {"base": {"converter": {"output-extension": "mkv"}}})
    pcm = PathConfigManager(cfg)
    assert pcm.should_skip_same_extension("/mnt/unionfs/Media/Movies/x.mkv") is True
    assert pcm.should_skip_same_extension("/mnt/unionfs/Media/Movies/x.mp4") is False

  def test_profile_overlay_re_enables_processing(self, tmp_path):
    """Profile that flips process-same-extensions back on must un-skip."""
    cfg = self._write(
      tmp_path,
      {
        "daemon": {
          "routing": [
            {"match": "/mnt/unionfs/Media/Reprocess", "profile": "redo"},
          ],
        },
        "base": {"converter": {"process-same-extensions": False}},
        "profiles": {"redo": {"converter": {"process-same-extensions": True}}},
        "services": {},
      },
    )
    pcm = PathConfigManager(cfg)
    # Outside the routing rule → base settings → mp4 skipped.
    assert pcm.should_skip_same_extension("/mnt/unionfs/Media/Movies/x.mp4") is True
    # Inside the routing rule → profile overlay → mp4 NOT skipped.
    assert pcm.should_skip_same_extension("/mnt/unionfs/Media/Reprocess/x.mp4") is False

  def test_case_insensitive_extension(self, tmp_path):
    cfg = self._write(tmp_path, {})
    pcm = PathConfigManager(cfg)
    assert pcm.should_skip_same_extension("/mnt/unionfs/Media/Movies/x.MP4") is True

  def test_no_extension_returns_false(self, tmp_path):
    cfg = self._write(tmp_path, {})
    pcm = PathConfigManager(cfg)
    assert pcm.should_skip_same_extension("/mnt/unionfs/Media/Movies/no_ext_file") is False


class TestNodeIdResolution:
  def test_resolve_node_id_ignores_sma_node_name_env(self, monkeypatch):
    import resources.daemon.constants as _constants

    monkeypatch.setattr(_constants, "_node_id_cache", None)
    monkeypatch.setenv("SMA_NODE_NAME", "sma-slave0")
    monkeypatch.setattr("socket.gethostname", lambda: "docker-hostname")
    assert resolve_node_id() == "docker-hostname"

  def test_resolve_node_id_falls_back_to_hostname(self, monkeypatch):
    import resources.daemon.constants as _constants

    monkeypatch.setattr(_constants, "_node_id_cache", None)
    monkeypatch.delenv("SMA_NODE_NAME", raising=False)
    monkeypatch.setattr("socket.gethostname", lambda: "docker-hostname")
    assert resolve_node_id() == "docker-hostname"

  def test_ensure_node_id_ignores_env_and_uses_yaml_uuid(self, tmp_path, monkeypatch):
    import resources.daemon.constants as _constants

    monkeypatch.setattr(_constants, "_node_id_cache", None)
    monkeypatch.setenv("SMA_NODE_NAME", "sma-node1")

    config_file = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(config_file, {"node_id": "76534590-2fae-4512-9b2d-dad77b5d015e"})
    pcm = PathConfigManager(config_file)
    assert pcm.node_id == "76534590-2fae-4512-9b2d-dad77b5d015e"
    assert resolve_node_id() == "76534590-2fae-4512-9b2d-dad77b5d015e"

  def test_ensure_node_id_uses_yaml_uuid_when_no_env(self, tmp_path, monkeypatch):
    import resources.daemon.constants as _constants

    monkeypatch.setattr(_constants, "_node_id_cache", None)
    monkeypatch.delenv("SMA_NODE_NAME", raising=False)

    config_file = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(config_file, {"node_id": "76534590-2fae-4512-9b2d-dad77b5d015e"})
    PathConfigManager(config_file)
    assert resolve_node_id() == "76534590-2fae-4512-9b2d-dad77b5d015e"

  def test_ensure_node_id_generates_uuid_when_no_env_and_no_yaml(self, tmp_path, monkeypatch):
    import resources.daemon.constants as _constants

    monkeypatch.setattr(_constants, "_node_id_cache", None)
    monkeypatch.delenv("SMA_NODE_NAME", raising=False)

    config_file = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(config_file, {})
    PathConfigManager(config_file)
    resolved = resolve_node_id()
    # Fallback path: a UUID was generated and cached (not the hostname).
    assert "-" in resolved and len(resolved) == 36

  def test_no_match_returns_loaded_config(self, tmp_path):
    config_file = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(config_file, {"routing": [{"match": "/mnt/unionfs/Media/TV", "profile": "rq"}]})
    pcm = PathConfigManager(config_file)
    # Single-config model: get_config_for_path always returns the loaded yml.
    assert pcm.get_config_for_path("/completely/different/path.mkv") == config_file
    # No matching routing rule → no profile.
    assert pcm.get_profile_for_path("/completely/different/path.mkv") is None

  def test_get_all_configs(self, tmp_path):
    config_file = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(config_file, {"routing": [{"match": "/tv", "profile": "rq"}]})
    pcm = PathConfigManager(config_file)
    # Multi-config support was removed; the single loaded yml is the only entry.
    assert pcm.get_all_configs() == [config_file]

  def test_quoted_default_args_are_preserved(self, tmp_path):
    config_file = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(config_file, {"default_args": '--label "Director Cut"'})
    pcm = PathConfigManager(config_file)
    assert pcm.default_args == ["--label", "Director Cut"]


class TestConfigLockManager:
  """Test per-config locking."""

  def test_acquire_and_release(self):
    clm = ConfigLockManager()
    clm.acquire("/config.ini", 1, "/path.mkv")
    status = clm.get_status()
    assert "/config.ini" in status["active"]
    clm.release("/config.ini", 1)
    status = clm.get_status()
    assert "/config.ini" not in status["active"]

  def test_is_locked(self):
    clm = ConfigLockManager()
    assert clm.is_locked("/config.ini") is False
    clm.acquire("/config.ini", 1, "/path.mkv")
    assert clm.is_locked("/config.ini") is True
    clm.release("/config.ini", 1)
    assert clm.is_locked("/config.ini") is False

  def test_get_active_job(self):
    clm = ConfigLockManager()
    clm.acquire("/config.ini", 42, "/movie.mkv")
    active = clm.get_active_jobs("/config.ini")
    assert len(active) == 1
    assert active[0]["job_id"] == 42
    assert active[0]["path"] == "/movie.mkv"
    clm.release("/config.ini", 42)


class TestMarkdownRendering:
  """Test the minimal Markdown to HTML renderer."""

  def test_heading_h1(self):
    html = _render_markdown_to_html("# Hello")
    assert "<h1" in html
    assert "Hello" in html

  def test_heading_h3(self):
    html = _render_markdown_to_html("### Section")
    assert "<h3" in html

  def test_code_block(self):
    md = '```python\nprint("hello")\n```'
    html = _render_markdown_to_html(md)
    assert "<pre" in html
    assert "<code" in html
    assert "print" in html

  def test_code_block_escapes_html(self):
    md = '```\n<script>alert("xss")</script>\n```'
    html = _render_markdown_to_html(md)
    assert "<script>" not in html
    assert "&lt;script&gt;" in html

  def test_table(self):
    md = "| A | B |\n|---|---|\n| 1 | 2 |"
    html = _render_markdown_to_html(md)
    assert "<table" in html
    assert "<th" in html
    assert "<td" in html

  def test_unordered_list(self):
    md = "- item 1\n- item 2"
    html = _render_markdown_to_html(md)
    assert "<ul" in html
    assert "<li>" in html

  def test_ordered_list(self):
    md = "1. first\n2. second"
    html = _render_markdown_to_html(md)
    assert "<ol" in html
    assert "<li>" in html

  def test_paragraph(self):
    html = _render_markdown_to_html("Just a paragraph.")
    assert "<p" in html

  def test_horizontal_rule(self):
    html = _render_markdown_to_html("---")
    assert "<hr" in html


class TestInlineFormatting:
  """Test inline Markdown formatting."""

  def test_bold(self):
    html = _inline("**bold text**")
    assert "<strong" in html
    assert "bold text" in html

  def test_italic(self):
    html = _inline("*italic text*")
    assert "<em>" in html

  def test_inline_code(self):
    html = _inline("use `pip install`")
    assert "<code" in html
    assert "pip install" in html

  def test_link(self):
    html = _inline("[text](http://example.com)")
    assert 'href="http://example.com"' in html
    assert ">text<" in html

  def test_html_escaping(self):
    html = _inline('<script>alert("xss")</script>')
    assert "<script>" not in html
    assert "&lt;script&gt;" in html

  def test_mixed_formatting(self):
    html = _inline("**bold** and `code` and *italic*")
    assert "<strong" in html
    assert "<code" in html
    assert "<em>" in html


class TestDashboardHTML:
  """Test DASHBOARD_HTML template structure and content."""

  def test_valid_html_structure(self):
    assert "<!DOCTYPE html>" in DASHBOARD_HTML
    assert "<html" in DASHBOARD_HTML
    assert "<head>" in DASHBOARD_HTML
    assert "<body" in DASHBOARD_HTML
    assert "</html>" in DASHBOARD_HTML

  def test_title(self):
    assert "<title>SMA-NG Daemon</title>" in DASHBOARD_HTML

  def test_alpine_js_loaded(self):
    assert "alpinejs" in DASHBOARD_HTML

  def test_alpine_component_attributes(self):
    assert 'x-data="dashboard()"' in DASHBOARD_HTML
    assert 'x-init="init()"' in DASHBOARD_HTML
    assert "x-cloak" in DASHBOARD_HTML

  def test_dashboard_function_defined(self):
    assert "function dashboard()" in DASHBOARD_HTML

  def test_api_endpoints_referenced(self):
    assert "fetch('/health'" in DASHBOARD_HTML
    assert "fetch('/stats'" in DASHBOARD_HTML
    assert "fetch('/configs'" in DASHBOARD_HTML
    assert "fetch('/jobs" in DASHBOARD_HTML
    assert "fetch('/webhook/generic'" in DASHBOARD_HTML

  def test_submit_result_handles_directory_responses(self):
    assert "formatSubmitResult(d)" in DASHBOARD_HTML
    assert "queuedN === 1" in DASHBOARD_HTML
    assert "queued from" in DASHBOARD_HTML
    assert "No media files found in directory" in DASHBOARD_HTML
    # Same-extension gate (b4385de) — UI surfaces skipped count.
    assert "skipped_count" in DASHBOARD_HTML
    assert "same_as_output_extension" in DASHBOARD_HTML
    # Multi-select toolbar — bulk action endpoint + verbs.
    assert "/jobs/bulk" in DASHBOARD_HTML
    assert "selectedJobIds" in DASHBOARD_HTML
    assert "bulkAction" in DASHBOARD_HTML

  def test_stat_keys_present(self):
    for key in ("total", "pending", "running", "completed", "failed"):
      assert key in DASHBOARD_HTML

  def test_uptime_display(self):
    assert "fmtUptime" in DASHBOARD_HTML
    assert "uptime_seconds" in DASHBOARD_HTML

  def test_node_display(self):
    assert "health.node" in DASHBOARD_HTML

  def test_fmt_uptime_handles_ranges(self):
    """fmtUptime JS logic is present for all time ranges."""
    assert "86400" in DASHBOARD_HTML  # days threshold
    assert "3600" in DASHBOARD_HTML  # hours threshold


class TestAdminHTML:
  """Test ADMIN_HTML template structure and content."""

  def test_valid_html_structure(self):
    assert "<!DOCTYPE html>" in ADMIN_HTML
    assert "<html" in ADMIN_HTML
    assert "<head>" in ADMIN_HTML
    assert "<body" in ADMIN_HTML
    assert "</html>" in ADMIN_HTML

  def test_admin_endpoints_referenced(self):
    assert "endpoint: '/admin/delete-failed'" in ADMIN_HTML
    assert "endpoint: '/admin/delete-offline-nodes'" in ADMIN_HTML
    assert "endpoint: '/admin/delete-all-jobs'" in ADMIN_HTML
    assert "/admin/nodes/" in ADMIN_HTML
    assert "nodeAction(node, 'approve')" in ADMIN_HTML
    assert "nodeAction(node, 'reject')" in ADMIN_HTML

  def test_node_table_renders_version_column(self):
    """Operators need to confirm at-a-glance which sma-ng image each
    cluster node is running. The cluster_nodes row already carries the
    daemon's version (populated from importlib.metadata at startup), so
    surface it as a column in the admin nodes table."""
    assert ">Version<" in ADMIN_HTML
    assert "x-text=\"node.version || '—'\"" in ADMIN_HTML


class TestDocsTemplate:
  """Test docs navigation template generation."""

  def test_marks_index_as_active(self):
    html = _load_docs_template("index")
    assert 'href="/docs" class="bg-gray-700 text-white"' in html

  def test_marks_selected_slug_as_active(self):
    html = _load_docs_template("daemon")
    assert 'href="/docs/daemon" class="bg-gray-700 text-white"' in html
    assert 'href="/docs" class="text-gray-300 hover:text-white"' in html


class TestWantsHtml:
  """Test wants_html() Accept header detection."""

  def _make_handler(self, accept):
    handler = WebhookHandler.__new__(WebhookHandler)
    handler.headers = {"Accept": accept}  # type: ignore[assignment]
    return handler

  def test_browser_request(self):
    h = self._make_handler("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")
    assert h.wants_html() is True

  def test_json_api_request(self):
    h = self._make_handler("application/json")
    assert h.wants_html() is False

  def test_no_accept_header(self):
    h = self._make_handler("")
    assert h.wants_html() is False

  def test_html_plus_json_prefers_json(self):
    # JSON in Accept means API client, not browser
    h = self._make_handler("text/html, application/json")
    assert h.wants_html() is False


@pytest.fixture
def live_server():
  """Spin up a DaemonServer on a random port, yield it, then shut it down."""
  import os

  db_url = os.environ.get("TEST_DB_URL")
  if not db_url:
    pytest.skip("TEST_DB_URL not set")
  from resources.log import getLogger

  job_db = PostgreSQLJobDatabase(db_url)
  server = DaemonServer(
    ("127.0.0.1", 0),
    WebhookHandler,
    job_db,
    PathConfigManager(),
    ConfigLogManager("/tmp"),
    ConfigLockManager(),
    getLogger("TEST"),
    worker_count=1,
  )
  t = threading.Thread(target=server.serve_forever, daemon=True)
  t.start()
  yield server
  server.shutdown()
  server.server_close()
  job_db.close()


class TestHealthEndpoint:
  """Test /health endpoint response fields."""

  def _get(self, server, path):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    with urllib.request.urlopen(url) as resp:
      return json.loads(resp.read())

  def test_health_ok(self, live_server):
    data = self._get(live_server, "/health")
    assert data["status"] == "ok"

  def test_health_includes_started_at(self, live_server):
    data = self._get(live_server, "/health")
    assert "started_at" in data
    # Should be an ISO 8601 string
    assert "T" in data["started_at"]

  def test_health_includes_uptime_seconds(self, live_server):
    data = self._get(live_server, "/health")
    assert "uptime_seconds" in data
    assert isinstance(data["uptime_seconds"], int)
    assert data["uptime_seconds"] >= 0

  def test_health_includes_node(self, live_server):
    data = self._get(live_server, "/health")
    assert "node" in data
    assert data["node"]  # non-empty

  def test_health_includes_workers(self, live_server):
    data = self._get(live_server, "/health")
    assert data["workers"] == 1

  def test_dashboard_served_to_browser(self, live_server):
    host, port = live_server.server_address
    url = "http://%s:%d/dashboard" % (host, port)
    req = urllib.request.Request(url, headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
    with urllib.request.urlopen(req) as resp:
      body = resp.read().decode("utf-8")
      assert resp.headers.get("Content-Type", "").startswith("text/html")
      assert "<!DOCTYPE html>" in body
      assert "SMA-NG" in body

  def test_root_redirects_to_dashboard(self, live_server):
    host, port = live_server.server_address
    url = "http://%s:%d/" % (host, port)
    req = urllib.request.Request(url)
    # Do not follow redirects so we can assert the 301
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.UnknownHandler())
    opener.add_handler(urllib.request.HTTPHandler())
    with urllib.request.urlopen(req) as resp:
      assert resp.url.endswith("/dashboard")

  def test_json_served_to_api_client(self, live_server):
    host, port = live_server.server_address
    url = "http://%s:%d/health" % (host, port)
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req) as resp:
      assert resp.headers.get("Content-Type", "").startswith("application/json")


class TestNodeHostResolution:
  """Tests for advertised host selection in cluster status."""

  def test_is_public_ip_address_rejects_loopback_and_unspecified(self):
    assert _is_public_ip_address("127.0.0.1") is False
    assert _is_public_ip_address("0.0.0.0") is False

  def test_is_public_ip_address_rejects_invalid_values(self):
    assert _is_public_ip_address("not-an-ip") is False

  def test_is_public_ip_address_accepts_non_loopback_address(self):
    assert _is_public_ip_address("10.0.0.20") is True

  def test_resolve_advertised_host_keeps_specific_bind_address(self):
    assert _resolve_advertised_host("10.0.0.20", "sma-node") == "10.0.0.20"

  def test_resolve_advertised_host_prefers_hostname_resolution_for_bind_all(self):
    with patch("resources.daemon.server.socket.gethostbyname", return_value="10.30.0.41"):
      assert _resolve_advertised_host("0.0.0.0", "sma-ng-intel") == "10.30.0.41"

  def test_resolve_advertised_host_falls_back_to_hostname_when_no_ip_found(self):
    with patch("resources.daemon.server.socket.gethostbyname", side_effect=OSError("no host")):
      with patch("resources.daemon.server.socket.socket", side_effect=OSError("no route")):
        assert _resolve_advertised_host("0.0.0.0", "sma-ng-intel") == "sma-ng-intel"

  def test_resolve_advertised_host_uses_outbound_interface_when_hostname_is_loopback(self):
    with patch("resources.daemon.server.socket.socket") as mock_sock:
      socket_ctx = mock_sock.return_value.__enter__.return_value
      socket_ctx.getsockname.return_value = ("192.168.50.20", 40000)
      with patch("resources.daemon.server.socket.gethostbyname", return_value="127.0.0.1"):
        assert _resolve_advertised_host("0.0.0.0", "sma-ng-intel") == "192.168.50.20"

  def test_resolve_advertised_host_prefers_node_id_when_requested(self):
    assert _resolve_advertised_host("0.0.0.0", "sma-node-name", prefer_node_id=True) == "sma-node-name"


class TestLogEndpoints:
  """Test /logs and /logs/<name> endpoints."""

  def _get(self, server, path):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    with urllib.request.urlopen(url) as resp:
      return json.loads(resp.read()), resp.status

  def _get_404(self, server, path):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    try:
      urllib.request.urlopen(url)
      return None  # no error raised
    except urllib.error.HTTPError as e:
      return e.code

  def test_logs_list_returns_array(self, live_server):
    data, status = self._get(live_server, "/logs")
    assert status == 200
    assert isinstance(data, list)

  def test_logs_list_entries_have_required_fields(self, live_server):
    # Register a config logger so the list is non-empty
    live_server.config_log_manager.get_logger("/tmp/sma-ng.test.yml")
    data, _ = self._get(live_server, "/logs")
    for entry in data:
      assert "name" in entry
      assert "file" in entry
      assert "size" in entry

  def test_logs_unknown_name_returns_404(self, live_server):
    code = self._get_404(live_server, "/logs/nonexistent-log-abc123")
    assert code == 404

  def test_logs_path_traversal_returns_404(self, live_server):
    code = self._get_404(live_server, "/logs/../../etc/passwd")
    assert code == 404

  def test_logs_content_returns_entries_and_file_size(self, live_server, tmp_path):
    import os

    # Write a test log file in the manager's logs_dir
    log_name = "sma-ng.testlog"
    log_path = os.path.join(live_server.config_log_manager.logs_dir, log_name + ".log")
    with open(log_path, "w") as f:
      f.write('{"timestamp":"2026-01-01 00:00:00","level":"INFO","job_id":"1","message":"hello"}\n')
      f.write('{"timestamp":"2026-01-01 00:00:01","level":"ERROR","job_id":"2","message":"oops"}\n')
    # Register the logger so it appears in get_all_log_files
    live_server.config_log_manager.get_logger("/tmp/" + log_name + ".ini")

    data, status = self._get(live_server, "/logs/" + log_name + "?lines=100")
    assert status == 200
    assert "entries" in data
    assert "file_size" in data
    assert len(data["entries"]) == 2
    assert data["file_size"] > 0

  def test_logs_content_job_id_filter(self, live_server, tmp_path):
    import os

    log_name = "sma-ng.filterjob"
    log_path = os.path.join(live_server.config_log_manager.logs_dir, log_name + ".log")
    with open(log_path, "w") as f:
      f.write('{"timestamp":"2026-01-01 00:00:00","level":"INFO","job_id":"10","message":"job10"}\n')
      f.write('{"timestamp":"2026-01-01 00:00:01","level":"INFO","job_id":"20","message":"job20"}\n')
    live_server.config_log_manager.get_logger("/tmp/" + log_name + ".ini")

    data, _ = self._get(live_server, "/logs/" + log_name + "?job_id=10")
    assert all(e["job_id"] == "10" for e in data["entries"])
    assert len(data["entries"]) == 1

  def test_logs_tail_requires_offset(self, live_server):
    # Register a logger first
    log_name = "sma-ng.tailtest"
    live_server.config_log_manager.get_logger("/tmp/" + log_name + ".ini")
    host, port = live_server.server_address
    url = "http://%s:%d/logs/%s/tail" % (host, port, log_name)
    try:
      urllib.request.urlopen(url)
      assert False, "Expected 400"
    except urllib.error.HTTPError as e:
      assert e.code == 400

  def test_logs_tail_returns_new_content(self, live_server):
    import os

    log_name = "sma-ng.tailpoll"
    log_path = os.path.join(live_server.config_log_manager.logs_dir, log_name + ".log")
    with open(log_path, "w") as f:
      f.write('{"timestamp":"2026-01-01 00:00:00","level":"INFO","job_id":"5","message":"first"}\n')
    live_server.config_log_manager.get_logger("/tmp/" + log_name + ".ini")

    # First fetch to get file_size
    data, _ = self._get(live_server, "/logs/" + log_name + "?lines=100")
    offset = data["file_size"]

    # Append a new line
    with open(log_path, "a") as f:
      f.write('{"timestamp":"2026-01-01 00:00:01","level":"INFO","job_id":"5","message":"second"}\n')

    tail, status = self._get(live_server, "/logs/%s/tail?offset=%d" % (log_name, offset))
    assert status == 200
    assert len(tail["entries"]) == 1
    assert tail["entries"][0]["message"] == "second"


# ---------------------------------------------------------------------------
# ConfigLockManager extended tests
# ---------------------------------------------------------------------------


class TestConfigLockManagerExtended:
  """Additional tests for ConfigLockManager per-config serialization."""

  def test_is_locked_initially_false(self):
    mgr = ConfigLockManager()
    assert mgr.is_locked("/cfg/sma-ng.yml") is False

  def test_is_locked_after_acquire(self):
    mgr = ConfigLockManager()
    mgr.acquire("/cfg/sma-ng.yml", job_id=1, job_path="/a.mkv")
    assert mgr.is_locked("/cfg/sma-ng.yml") is True

  def test_is_locked_false_after_release(self):
    mgr = ConfigLockManager()
    mgr.acquire("/cfg/sma-ng.yml", job_id=1, job_path="/a.mkv")
    mgr.release("/cfg/sma-ng.yml", job_id=1)
    assert mgr.is_locked("/cfg/sma-ng.yml") is False

  def test_release_unheld_lock_does_not_raise(self):
    mgr = ConfigLockManager()
    mgr.release("/cfg/sma-ng.yml", job_id=99)  # Should not raise

  def test_get_status_empty(self):
    mgr = ConfigLockManager()
    status = mgr.get_status()
    assert status["active"] == {}
    assert status["waiting"] == {}

  def test_get_status_shows_active(self):
    mgr = ConfigLockManager()
    mgr.acquire("/cfg/sma-ng.yml", job_id=42, job_path="/movie.mkv")
    status = mgr.get_status()
    assert "/cfg/sma-ng.yml" in status["active"]
    # get_status returns a list of active job dicts
    active_jobs = status["active"]["/cfg/sma-ng.yml"]
    assert any(j["job_id"] == 42 and j["path"] == "/movie.mkv" for j in active_jobs)

  def test_get_active_job_returns_empty_when_idle(self):
    mgr = ConfigLockManager()
    assert mgr.get_active_jobs("/cfg/sma-ng.yml") == []

  def test_get_active_job_returns_info_when_locked(self):
    mgr = ConfigLockManager()
    mgr.acquire("/cfg/sma-ng.yml", job_id=7, job_path="/show.mkv")
    jobs = mgr.get_active_jobs("/cfg/sma-ng.yml")
    assert len(jobs) == 1
    assert jobs[0]["job_id"] == 7
    assert jobs[0]["path"] == "/show.mkv"

  def test_separate_configs_independent(self):
    mgr = ConfigLockManager()
    mgr.acquire("/cfg/tv.ini", job_id=1, job_path="/tv.mkv")
    assert mgr.is_locked("/cfg/tv.ini") is True
    assert mgr.is_locked("/cfg/movies.ini") is False


# ---------------------------------------------------------------------------
# ConfigLogManager tests
# ---------------------------------------------------------------------------


class TestConfigLogManager:
  """Test ConfigLogManager log file path derivation."""

  def test_get_log_file_basename(self, tmp_path):
    mgr = ConfigLogManager(str(tmp_path))
    log_file = mgr.get_log_file("/config/sma-ng.yml")
    assert log_file == str(tmp_path / "sma-ng.log")

  def test_get_log_file_different_configs(self, tmp_path):
    mgr = ConfigLogManager(str(tmp_path))
    assert mgr.get_log_file("/cfg/sma-ng.tv.yml").endswith("sma-ng.tv.log")
    assert mgr.get_log_file("/cfg/sma-ng.movies.yml").endswith("sma-ng.movies.log")

  def test_get_logger_creates_logger(self, tmp_path):
    mgr = ConfigLogManager(str(tmp_path))
    logger = mgr.get_logger("/cfg/sma-ng.yml")
    assert logger is not None

  def test_get_logger_returns_same_instance(self, tmp_path):
    mgr = ConfigLogManager(str(tmp_path))
    l1 = mgr.get_logger("/cfg/sma-ng.yml")
    l2 = mgr.get_logger("/cfg/sma-ng.yml")
    assert l1 is l2

  def test_get_all_log_files_empty(self, tmp_path):
    mgr = ConfigLogManager(str(tmp_path))
    assert mgr.get_all_log_files() == []

  def test_get_all_log_files_after_get_logger(self, tmp_path):
    mgr = ConfigLogManager(str(tmp_path))
    mgr.get_logger("/cfg/sma-ng.yml")
    mgr.get_logger("/cfg/sma-ng.tv.yml")
    result = mgr.get_all_log_files()
    names = {e["name"] for e in result}
    assert names == {"sma-ng", "sma-ng.tv"}
    for e in result:
      assert e["path"].endswith(e["name"] + ".log")

  def test_get_all_log_files_deduplicates(self, tmp_path):
    mgr = ConfigLogManager(str(tmp_path))
    mgr.get_logger("/cfg/sma-ng.yml")
    mgr.get_logger("/cfg/sma-ng.yml")  # same config twice
    assert len(mgr.get_all_log_files()) == 1

  def test_get_all_log_files_discovers_existing_disk_logs(self, tmp_path):
    mgr = ConfigLogManager(str(tmp_path))
    (tmp_path / "daemon.log").write_text("")
    (tmp_path / "sma-ng.movies.log").write_text("")
    (tmp_path / "sma-ng.log.1").write_text("")
    result = mgr.get_all_log_files()
    names = {e["name"] for e in result}
    assert names == {"daemon", "sma-ng.movies"}


# ---------------------------------------------------------------------------
# PathConfigManager extended tests (db_url, ffmpeg_dir from JSON)
# ---------------------------------------------------------------------------


class TestPathConfigManagerExtended:
  """Test PathConfigManager reads db_url and ffmpeg_dir from sma-ng.yml."""

  def test_db_url_from_yaml(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, {"default_config": "config/sma-ng.yml", "db_url": "postgresql://sma:pw@db/sma"})
    mgr = PathConfigManager(cfg)
    assert mgr.db_url == "postgresql://sma:pw@db/sma"

  def test_ffmpeg_dir_from_yaml(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, {"default_config": "config/sma-ng.yml", "ffmpeg_dir": "/usr/local/bin"})
    mgr = PathConfigManager(cfg)
    assert mgr.ffmpeg_dir == "/usr/local/bin"

  def test_api_key_from_yaml(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, {"default_config": "config/sma-ng.yml", "api_key": "supersecret"})
    mgr = PathConfigManager(cfg)
    assert mgr.api_key == "supersecret"

  def test_null_values_remain_none(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, {"default_config": "config/sma-ng.yml", "db_url": None, "ffmpeg_dir": None, "api_key": None})
    mgr = PathConfigManager(cfg)
    assert mgr.db_url is None
    assert mgr.ffmpeg_dir is None
    assert mgr.api_key is None

  def test_no_config_file_defaults(self):
    from unittest.mock import patch

    with patch("daemon.DEFAULT_DAEMON_CONFIG", "/nonexistent/default.yml"):
      mgr = PathConfigManager("/nonexistent/sma-ng.yml")
    assert mgr.db_url is None
    assert mgr.ffmpeg_dir is None
    assert mgr.api_key is None


# ---------------------------------------------------------------------------
# PostgreSQL import guard test
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# PostgreSQLJobDatabase unit tests (mocked psycopg2 — no real DB required)
# ---------------------------------------------------------------------------


def _make_fake_psycopg2():
  """Return a MagicMock tree that mimics psycopg2's pool / extras interface."""
  from unittest.mock import MagicMock

  pool_mod = MagicMock()
  extras_mod = MagicMock()
  psycopg2_mod = MagicMock()

  # cursor_factory sentinel so RealDictCursor can be referenced
  extras_mod.RealDictCursor = object()
  psycopg2_mod.extras = extras_mod
  psycopg2_mod.pool = pool_mod

  return psycopg2_mod, pool_mod, extras_mod


def _make_db_with_mock_pool(mock_conn=None, mock_cursor=None):
  """
  Construct a PostgreSQLJobDatabase whose pool and _init_db/_reset_running_jobs
  are fully mocked so the constructor completes without touching Postgres.
  Returns (db, pool_mock, conn_mock, cursor_mock).
  """
  from unittest.mock import MagicMock, patch

  psycopg2_mock = MagicMock()
  pool_mock = MagicMock()
  psycopg2_mock.pool.ThreadedConnectionPool.return_value = pool_mock
  psycopg2_mock.extras.RealDictCursor = object()

  if mock_cursor is None:
    mock_cursor = MagicMock()
    # Default: fetchone returns None
    mock_cursor.fetchone.return_value = None
    mock_cursor.fetchall.return_value = []
    mock_cursor.rowcount = 0
  if mock_conn is None:
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__ = lambda s: mock_cursor
    mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)

  pool_mock.getconn.return_value = mock_conn

  with patch.dict("sys.modules", {"psycopg2": psycopg2_mock, "psycopg2.pool": psycopg2_mock.pool, "psycopg2.extras": psycopg2_mock.extras}):
    with patch.object(PostgreSQLJobDatabase, "_init_db"):
      with patch.object(PostgreSQLJobDatabase, "_reset_running_jobs"):
        db = PostgreSQLJobDatabase.__new__(PostgreSQLJobDatabase)
        db.db_url = "postgresql://mock/test"
        db._node_id = "testnode"
        db._pool = pool_mock
        db._pool_size = 10
        db._pool_timeout = 1.0
        db._pool_slots = threading.BoundedSemaphore(10)
        from resources.log import getLogger

        db.log = getLogger("TEST")

  return db, pool_mock, mock_conn, mock_cursor


class TestPostgreSQLMetricsExpansionAggregates:
  """get_metrics emits the new savings / encoders / failures shape."""

  def test_get_metrics_returns_new_kpi_keys_and_breakdowns(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    # The metrics query runs 4 sub-queries in order: snapshot, kpis, encoders, failures, timeseries, nodes.
    # Provide fetchone for snap + kpi + timeseries-not-used; fetchall for encoders + failures + timeseries + nodes.
    cur.fetchone.side_effect = [
      # snapshot (pending/running/total)
      {"pending": 3, "running": 1, "total": 100},
      # KPI row including the three new sums
      {
        "completed": 90,
        "failed": 8,
        "cancelled": 2,
        "failure_rate_pct": 8.16,
        "avg_duration_seconds": 120.5,
        "p95_duration_seconds": 300.0,
        "avg_compression_pct": 35.0,
        "bytes_saved_total": 123_456_789,
        "bytes_grown_total": 45_000,
        "minutes_transcoded_total": 1234.5,
      },
    ]
    cur.fetchall.side_effect = [
      # encoders breakdown
      [
        {"encoder_backend": "qsv", "count": 70, "bytes_saved": 100_000_000, "minutes": 900.0},
        {"encoder_backend": "vaapi", "count": 15, "bytes_saved": 20_000_000, "minutes": 250.0},
        {"encoder_backend": "unknown", "count": 5, "bytes_saved": 3_456_789, "minutes": 84.5},
      ],
      # failures breakdown
      [
        {"failure_category": "hardware", "count": 5},
        {"failure_category": "config", "count": 2},
        {"failure_category": "unknown", "count": 1},
      ],
      # timeseries (24h window)
      [],
      # nodes breakdown
      [],
    ]

    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_metrics(window="24h")

    assert result["kpis"]["bytes_saved_total"] == 123_456_789
    assert result["kpis"]["bytes_grown_total"] == 45_000
    assert result["kpis"]["minutes_transcoded_total"] == 1234.5
    assert result["encoders"]["qsv"]["count"] == 70
    assert result["encoders"]["qsv"]["bytes_saved"] == 100_000_000
    assert result["encoders"]["vaapi"]["minutes"] == 250.0
    assert result["failures"]["hardware"]["count"] == 5
    assert result["failures"]["config"]["count"] == 2

  def test_get_metrics_handles_null_aggregates(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.side_effect = [
      {"pending": 0, "running": 0, "total": 0},
      {
        "completed": 0,
        "failed": 0,
        "cancelled": 0,
        "failure_rate_pct": None,
        "avg_duration_seconds": None,
        "p95_duration_seconds": None,
        "avg_compression_pct": None,
        "bytes_saved_total": None,
        "bytes_grown_total": None,
        "minutes_transcoded_total": None,
      },
    ]
    cur.fetchall.side_effect = [[], [], [], []]

    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_metrics(window="24h")

    assert result["kpis"]["bytes_saved_total"] == 0
    assert result["kpis"]["bytes_grown_total"] == 0
    assert result["kpis"]["minutes_transcoded_total"] == 0.0
    assert result["encoders"] == {}
    assert result["failures"] == {}


class TestPostgreSQLMetricsExpansionMigration:
  """The metrics-expansion columns are ALTERed into the jobs table idempotently."""

  def test_init_db_alters_every_metrics_expansion_column(self):
    from unittest.mock import MagicMock, patch

    from resources.daemon.db import _METRICS_EXPANSION_COLUMNS

    psycopg2_mock = MagicMock()
    pool_mock = MagicMock()
    psycopg2_mock.pool.ThreadedConnectionPool.return_value = pool_mock
    psycopg2_mock.extras.RealDictCursor = object()

    cur = MagicMock()
    cur.fetchone.return_value = None
    cur.fetchall.return_value = []
    cur.rowcount = 0
    conn = MagicMock()
    conn.cursor.return_value.__enter__ = lambda _s: cur
    conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    pool_mock.getconn.return_value = conn

    with patch.dict(
      "sys.modules",
      {"psycopg2": psycopg2_mock, "psycopg2.pool": psycopg2_mock.pool, "psycopg2.extras": psycopg2_mock.extras},
    ):
      with patch.object(PostgreSQLJobDatabase, "_reset_running_jobs"):
        PostgreSQLJobDatabase("postgresql://mock/test")

    statements = [call.args[0] for call in cur.execute.call_args_list if call.args]
    for col_name, _sqlite_type, pg_type in _METRICS_EXPANSION_COLUMNS:
      needle = "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS %s %s" % (col_name, pg_type)
      assert any(needle in stmt for stmt in statements), "Expected migration not emitted for column %r (%s)" % (col_name, pg_type)
    # Existing databases gain the path lookup index on startup.
    assert "CREATE INDEX IF NOT EXISTS idx_jobs_path_status ON jobs(path, status)" in statements


class TestPostgreSQLJobDatabase:
  """Unit tests for PostgreSQLJobDatabase with mocked psycopg2."""

  # ------------------------------------------------------------------
  # Constructor / import guard
  # ------------------------------------------------------------------

  def test_constructor_raises_when_psycopg2_missing(self):
    import sys

    blocked = {"psycopg2": None, "psycopg2.pool": None, "psycopg2.extras": None}
    with pytest.raises(ImportError, match="psycopg2 is required"):
      with pytest.MonkeyPatch().context() as mp:
        for mod, val in blocked.items():
          mp.setitem(sys.modules, mod, val)
        PostgreSQLJobDatabase("postgresql://localhost/test")

  def test_constructor_creates_pool_and_inits_db(self):
    from unittest.mock import MagicMock, patch

    psycopg2_mock = MagicMock()
    psycopg2_mock.extras.RealDictCursor = object()
    pool_mock = MagicMock()
    psycopg2_mock.pool.ThreadedConnectionPool.return_value = pool_mock

    with patch.dict("sys.modules", {"psycopg2": psycopg2_mock, "psycopg2.pool": psycopg2_mock.pool, "psycopg2.extras": psycopg2_mock.extras}):
      with patch.object(PostgreSQLJobDatabase, "_init_db") as init_db:
        with patch.object(PostgreSQLJobDatabase, "_reset_running_jobs"):
          db = PostgreSQLJobDatabase("postgresql://mock/test", max_connections=5)
          assert db._pool is pool_mock
          assert db.db_url == "postgresql://mock/test"
          # _init_db is called by __init__; _reset_running_jobs is called inside _init_db
          init_db.assert_called_once()

  # ------------------------------------------------------------------
  # close()
  # ------------------------------------------------------------------

  def test_close_calls_closeall(self):
    db, pool_mock, _, _ = _make_db_with_mock_pool()
    db.close()
    pool_mock.closeall.assert_called_once()

  # ------------------------------------------------------------------
  # _conn context manager
  # ------------------------------------------------------------------

  def test_conn_commits_on_success(self):
    db, pool_mock, conn_mock, _ = _make_db_with_mock_pool()
    with db._conn():
      pass
    conn_mock.commit.assert_called_once()
    pool_mock.putconn.assert_called_once_with(conn_mock)

  def test_conn_rolls_back_and_reraises_on_exception(self):
    db, pool_mock, conn_mock, _ = _make_db_with_mock_pool()
    with pytest.raises(ValueError):
      with db._conn():
        raise ValueError("boom")
    conn_mock.rollback.assert_called_once()
    pool_mock.putconn.assert_called_once_with(conn_mock)

  # ------------------------------------------------------------------
  # _requeue_running_jobs_for_node
  # ------------------------------------------------------------------

  def test_requeue_running_jobs_returns_rowcount(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.rowcount = 3
    cur.fetchone.return_value = None
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db._requeue_running_jobs_for_node("node1")
    assert result == 3

  def test_reset_running_jobs_logs_when_interrupted(self):
    from unittest.mock import patch

    db, _, _, _ = _make_db_with_mock_pool()
    with patch.object(db, "_requeue_running_jobs_for_node", return_value=2) as mock_req:
      with patch.object(db.log, "info") as mock_log:
        db._reset_running_jobs()
        mock_req.assert_called_once_with(db._node_id)
        mock_log.assert_called_once()

  def test_reset_running_jobs_no_log_when_zero(self):
    from unittest.mock import patch

    db, _, _, _ = _make_db_with_mock_pool()
    with patch.object(db, "_requeue_running_jobs_for_node", return_value=0):
      with patch.object(db.log, "info") as mock_log:
        db._reset_running_jobs()
        mock_log.assert_not_called()

  # ------------------------------------------------------------------
  # add_job
  # ------------------------------------------------------------------

  def test_add_job_returns_id_when_no_duplicate(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    # First fetchone: no existing job; second fetchone: new id
    cur.fetchone.side_effect = [None, {"id": 42}]
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.add_job("/path/movie.mkv", "/cfg/sma-ng.yml")
    assert result == 42

  def test_add_job_returns_none_on_duplicate(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"id": 10}
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.add_job("/path/movie.mkv", "/cfg/sma-ng.yml")
    assert result is None

  def test_add_job_acquires_advisory_lock_for_path(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.side_effect = [None, {"id": 42}]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.add_job("/path/movie.mkv", "/cfg/sma-ng.yml")

    first_sql, first_params = cur.execute.call_args_list[0][0]
    assert "pg_advisory_xact_lock" in first_sql
    assert first_params == ("/path/movie.mkv",)

  def test_add_job_passes_args_as_json(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.side_effect = [None, {"id": 99}]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.add_job("/path/ep.mkv", "/cfg/tv.ini", args=["-tmdb", "123"], max_retries=2)
    # Third execute call should include JSON-encoded args
    calls = cur.execute.call_args_list
    insert_call = calls[2]
    assert '"-tmdb"' in insert_call[0][1][2]

  # ------------------------------------------------------------------
  # find_active_job
  # ------------------------------------------------------------------

  def test_find_active_job_returns_dict_when_found(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"id": 5, "path": "/a.mkv", "status": "pending"}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.find_active_job("/a.mkv")
    assert result == {"id": 5, "path": "/a.mkv", "status": "pending"}

  def test_find_active_job_returns_none_when_not_found(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = None
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.find_active_job("/missing.mkv")
    assert result is None

  # ------------------------------------------------------------------
  # claim_next_job
  # ------------------------------------------------------------------

  def test_claim_next_job_returns_none_when_no_pending(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = None
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.claim_next_job(worker_id=1, node_id="node1")
    assert result is None

  def test_claim_next_job_returns_job_when_available(self):
    from unittest.mock import MagicMock, patch

    pending_row = {"id": 7, "path": "/m.mkv", "config": "/c.ini", "args": "[]"}
    full_row = {"id": 7, "path": "/m.mkv", "config": "/c.ini", "args": "[]", "status": "running"}
    cur = MagicMock()
    cur.fetchone.return_value = pending_row
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    with patch.object(db, "get_job", return_value=full_row) as mock_get:
      result = db.claim_next_job(worker_id=1, node_id="node1")
      mock_get.assert_called_once_with(7)
      assert result == full_row

  def test_claim_next_job_uses_exclude_configs(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = None
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.claim_next_job(worker_id=1, node_id="node1", exclude_configs={"/cfg/tv.ini"})
    # The SQL should include the exclude clause
    sql_called = cur.execute.call_args[0][0]
    assert "ALL" in sql_called or "!=" in sql_called

  def test_claim_next_job_takes_advisory_lock_when_costs_set(self):
    """profile_costs (the weighted-budget gate) must also acquire the
    pg_advisory_xact_lock so the cost-sum can't race two concurrent
    claims on the same available slot."""
    from unittest.mock import MagicMock

    cur = MagicMock()
    # balance probe → fetchall (running count) → fetchall (cost-sum count)
    # → fetchone for the SELECT → not needed (returns None below).
    cur.fetchone.side_effect = [{"my_running": 0, "idle_peer": False}, None]
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.claim_next_job(
      worker_id=1,
      node_id="node1",
      profile_costs={"hq": 6, "rq": 2},
      concurrency_budget=6,
    )
    executed = " | ".join(str(c.args[0]) for c in cur.execute.call_args_list)
    assert "pg_advisory_xact_lock" in executed

  def test_claim_next_job_takes_advisory_lock_when_weights_set(self):
    """profile_weights (the priority-ordering bias) must also acquire
    the pg_advisory_xact_lock so the ORDER BY's view of running state
    can't race a concurrent claim."""
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.side_effect = [{"my_running": 0, "idle_peer": False}, None]
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.claim_next_job(
      worker_id=1,
      node_id="node1",
      profile_weights={"hq": -10, "lq": 5},
    )
    executed = " | ".join(str(c.args[0]) for c in cur.execute.call_args_list)
    assert "pg_advisory_xact_lock" in executed

  def test_claim_next_job_order_by_contains_case_when_weights_nonzero(self):
    """The CASE expression must appear in the SELECT's ORDER BY when at
    least one weight is non-zero. Zero-weight identity preserves the
    bare `priority DESC` clause."""
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.side_effect = [{"my_running": 0, "idle_peer": False}, None]
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.claim_next_job(
      worker_id=1,
      node_id="node1",
      profile_weights={"hq": -10},
    )
    select_sql = next(c.args[0] for c in cur.execute.call_args_list if isinstance(c.args[0], str) and "FOR UPDATE SKIP LOCKED" in c.args[0])
    assert "CASE request_profile" in select_sql
    assert "priority +" in select_sql

  def test_claim_next_job_zero_weights_emit_bare_priority_order_by(self):
    """All-zero weight dict short-circuits to the historical
    ORDER BY priority DESC clause — no CASE expression emitted."""
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.side_effect = [{"my_running": 0, "idle_peer": False}, None]
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.claim_next_job(
      worker_id=1,
      node_id="node1",
      profile_weights={"hq": 0, "rq": 0, "lq": 0},
    )
    select_sql = next(c.args[0] for c in cur.execute.call_args_list if isinstance(c.args[0], str) and "FOR UPDATE SKIP LOCKED" in c.args[0])
    assert "CASE" not in select_sql
    assert "ORDER BY priority DESC" in select_sql

  # ------------------------------------------------------------------
  # get_job
  # ------------------------------------------------------------------

  def test_get_job_returns_dict_when_found(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"id": 3, "path": "/x.mkv"}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_job(3)
    assert result == {"id": 3, "path": "/x.mkv"}

  def test_get_job_returns_none_when_not_found(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = None
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_job(9999)
    assert result is None

  # ------------------------------------------------------------------
  # get_jobs / get_pending_jobs / get_next_pending_job / get_running_jobs
  # ------------------------------------------------------------------

  def test_get_jobs_returns_list(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"id": 1, "status": "pending"}, {"id": 2, "status": "pending"}]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_jobs()
    assert len(result) == 2

  def test_get_jobs_with_status_filter(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"id": 1, "status": "running"}]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_jobs(status="running")
    assert result[0]["status"] == "running"
    sql = cur.execute.call_args[0][0]
    assert "status" in sql

  def test_get_jobs_with_config_filter(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.get_jobs(config="/cfg/tv.ini")
    sql = cur.execute.call_args[0][0]
    assert "config" in sql

  def test_get_pending_jobs_returns_list(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"id": 1, "status": "pending"}]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_pending_jobs()
    assert len(result) == 1

  def test_get_next_pending_job_returns_dict_when_found(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"id": 4, "status": "pending"}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_next_pending_job()
    assert result == {"id": 4, "status": "pending"}

  def test_get_next_pending_job_returns_none_when_empty(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = None
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_next_pending_job()
    assert result is None

  def test_get_running_jobs_returns_list(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"id": 2, "status": "running"}]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_running_jobs()
    assert len(result) == 1
    assert result[0]["status"] == "running"

  # ------------------------------------------------------------------
  # start_job / complete_job
  # ------------------------------------------------------------------

  def test_start_job_executes_update(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.start_job(job_id=5, worker_id=2)
    cur.execute.assert_called_once()
    sql, params = cur.execute.call_args[0]
    assert "UPDATE" in sql.upper()
    assert 5 in params

  def test_complete_job_sets_completed_status(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.complete_job(job_id=8)
    cur.execute.assert_called_once()
    _sql, params = cur.execute.call_args[0]
    assert STATUS_COMPLETED in params
    assert 8 in params

  # ------------------------------------------------------------------
  # fail_job
  # ------------------------------------------------------------------

  def test_fail_job_marks_failed_when_no_retries(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"retry_count": 0, "max_retries": 0}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.fail_job(job_id=11, error="oops")
    # Second execute should mark as failed
    last_call = cur.execute.call_args_list[-1]
    _sql, params = last_call[0]
    assert STATUS_FAILED in params
    assert "oops" in params

  def test_fail_job_requeues_with_backoff_when_retries_remain(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"retry_count": 0, "max_retries": 3}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.fail_job(job_id=12, error="transient")
    # The requeue path may issue follow-up backfill SQL; find the UPDATE
    # that actually pushed the row back to pending and assert on it.
    requeue_call = next(c for c in cur.execute.call_args_list if isinstance(c.args[0], str) and "UPDATE jobs" in c.args[0] and "retry_count" in c.args[0])
    _sql, params = requeue_call.args
    assert STATUS_PENDING in params
    assert 1 in params  # retry_count

  def test_fail_job_no_running_row_is_discarded(self):
    """If the row is no longer running (cancelled/requeued), nothing is written."""
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = None
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    assert db.fail_job(job_id=99, error="not found") is False
    # Only the guarded SELECT ... FOR UPDATE ran; no UPDATE followed.
    assert cur.execute.call_count == 1
    sql, params = cur.execute.call_args[0]
    assert "status = %s" in sql and "FOR UPDATE" in sql
    assert params == (99, STATUS_RUNNING)

  def test_fail_job_guards_on_node_id(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"retry_count": 0, "max_retries": 0}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    assert db.fail_job(job_id=5, error="x", node_id="node-a") is True
    select_sql, select_params = cur.execute.call_args_list[0][0]
    assert "node_id = %s" in select_sql
    assert select_params == (5, STATUS_RUNNING, "node-a")

  def test_complete_job_guards_on_running_and_node(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.rowcount = 0
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    assert db.complete_job(job_id=8, node_id="node-a") is False
    sql, params = cur.execute.call_args[0]
    assert "status = %s" in sql and "node_id = %s" in sql
    assert params[-2:] == (STATUS_RUNNING, "node-a")

  def test_recover_stale_nodes_single_locked_transaction(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"node_id": "dead-1"}]
    cur.rowcount = 3
    db, pool, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    pool.getconn.reset_mock()
    db._requeue_running_jobs_for_node = MagicMock(side_effect=AssertionError("must not use a second connection"))
    with patch("resources.daemon.db._backfill_request_profile") as backfill:
      result = db.recover_stale_nodes(stale_seconds=60)
    assert result == [("dead-1", 3)]
    assert pool.getconn.call_count == 1
    select_sql = cur.execute.call_args_list[0][0][0]
    assert "FOR UPDATE SKIP LOCKED" in select_sql
    requeue_sql, requeue_params = cur.execute.call_args_list[1][0]
    assert "UPDATE jobs" in requeue_sql
    assert requeue_params == (STATUS_PENDING, STATUS_RUNNING, "dead-1")
    assert "offline" in cur.execute.call_args_list[2][0][0]
    backfill.assert_called_once()

  def test_recover_stale_nodes_log_omits_node_id(self, caplog):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"node_id": "secret-node-xyz"}]
    cur.rowcount = 1
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.log = MagicMock()
    with patch("resources.daemon.db._backfill_request_profile"):
      db.recover_stale_nodes(stale_seconds=60)
    logged = " ".join(str(c) for c in db.log.method_calls)
    assert "secret-node-xyz" not in logged

  # ------------------------------------------------------------------
  # get_stats
  # ------------------------------------------------------------------

  def test_get_stats_returns_dict_with_total(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"status": "pending", "count": 3}, {"status": "completed", "count": 10}]
    cur.fetchone.return_value = {"total": 13}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    stats = db.get_stats()
    assert stats["pending"] == 3
    assert stats["completed"] == 10
    assert stats["total"] == 13

  def test_get_stats_empty_db(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = []
    cur.fetchone.return_value = {"total": 0}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    stats = db.get_stats()
    assert stats["total"] == 0

  # ------------------------------------------------------------------
  # cleanup_old_jobs
  # ------------------------------------------------------------------

  def test_cleanup_old_jobs_returns_deleted_count(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.rowcount = 5
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.cleanup_old_jobs(days=7)
    assert result == 5

  def test_cleanup_old_jobs_zero_deleted_no_log(self):
    from unittest.mock import MagicMock, patch

    cur = MagicMock()
    cur.rowcount = 0
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    with patch.object(db.log, "info") as mock_log:
      result = db.cleanup_old_jobs(days=30)
      assert result == 0
      mock_log.assert_not_called()

  # ------------------------------------------------------------------
  # pending_count / pending_count_for_config
  # ------------------------------------------------------------------

  def test_pending_count_returns_integer(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"count": 7}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    assert db.pending_count() == 7

  def test_pending_count_for_config_returns_integer(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"count": 2}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    assert db.pending_count_for_config("/cfg/tv.ini") == 2

  # ------------------------------------------------------------------
  # heartbeat
  # ------------------------------------------------------------------

  def test_heartbeat_returns_none_when_no_command(self):
    from datetime import UTC, datetime
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"pending_command": None}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.heartbeat("node1", "host1", 4, datetime.now(UTC))
    assert result is None

  def test_heartbeat_returns_none(self):
    """heartbeat() always returns None; commands are dispatched via node_commands table."""
    from datetime import UTC, datetime
    from unittest.mock import MagicMock

    cur = MagicMock()
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.heartbeat("node1", "host1", 4, datetime.now(UTC))
    assert result is None

  def test_heartbeat_accepts_version_and_hwaccel(self):
    """heartbeat() accepts version and hwaccel keyword arguments without error."""
    from datetime import UTC, datetime
    from unittest.mock import MagicMock

    cur = MagicMock()
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.heartbeat("node1", "host1", 4, datetime.now(UTC), version="1.6.33", hwaccel="qsv")
    assert result is None

  # ------------------------------------------------------------------
  # get_cluster_nodes
  # ------------------------------------------------------------------

  def test_get_cluster_nodes_returns_empty_list_when_no_nodes(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_cluster_nodes()
    assert result == []

  def test_get_cluster_nodes_attaches_active_jobs(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    nodes = [{"node_id": "n1", "host": "h1", "workers": 2, "uptime_seconds": 100}]
    jobs = [{"node_id": "n1", "job_id": 5, "path": "/m.mkv", "config": "/c.ini"}]
    cur.fetchall.side_effect = [nodes, jobs]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_cluster_nodes()
    assert len(result) == 1
    assert len(result[0]["active_jobs"]) == 1
    assert result[0]["active_jobs"][0]["job_id"] == 5

  def test_get_cluster_nodes_empty_active_jobs_when_no_running(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    nodes = [{"node_id": "n1", "host": "h1", "workers": 2, "uptime_seconds": 50}]
    cur.fetchall.side_effect = [nodes, []]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.get_cluster_nodes()
    assert result[0]["active_jobs"] == []

  # ------------------------------------------------------------------
  # recover_stale_nodes
  # ------------------------------------------------------------------

  def test_recover_stale_nodes_returns_empty_when_no_stale(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.recover_stale_nodes()
    assert result == []

  def test_recover_stale_nodes_requeues_and_marks_offline(self):
    from unittest.mock import MagicMock, patch

    cur = MagicMock()
    cur.fetchall.return_value = [{"node_id": "dead_node"}]
    cur.rowcount = 2
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    with patch("resources.daemon.db._backfill_request_profile"):
      with patch.object(db.log, "warning") as mock_warn:
        result = db.recover_stale_nodes(stale_seconds=60)
        mock_warn.assert_called_once()
        assert result == [("dead_node", 2)]

  # ------------------------------------------------------------------
  # mark_node_offline
  # ------------------------------------------------------------------

  def test_mark_node_offline_requeues_and_updates_status(self):
    from unittest.mock import MagicMock, patch

    cur = MagicMock()
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    with patch.object(db, "_requeue_running_jobs_for_node", return_value=1) as mock_req:
      with patch.object(db.log, "info") as mock_log:
        db.mark_node_offline("node1")
        mock_req.assert_called_once_with("node1")
        mock_log.assert_called_once()

  def test_mark_node_offline_no_log_when_none_requeued(self):
    from unittest.mock import MagicMock, patch

    cur = MagicMock()
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    with patch.object(db, "_requeue_running_jobs_for_node", return_value=0):
      with patch.object(db.log, "info") as mock_log:
        db.mark_node_offline("node1")
        mock_log.assert_not_called()

  def test_mark_node_offline_remove_deletes_node_row(self):
    from unittest.mock import MagicMock, patch

    cur = MagicMock()
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    with patch.object(db, "_requeue_running_jobs_for_node", return_value=0):
      db.mark_node_offline("node1", remove=True)

    sql_calls = [call_args[0][0] for call_args in cur.execute.call_args_list]
    assert any("DELETE FROM cluster_nodes" in sql for sql in sql_calls)

  # ------------------------------------------------------------------
  # send_node_command
  # ------------------------------------------------------------------

  def test_send_node_command_targets_specific_node(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"node_id": "n1"}]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.send_node_command("n1", "shutdown")
    assert result == ["n1"]
    sql = cur.execute.call_args[0][0]
    assert "node_id" in sql

  def test_send_node_command_records_requested_by(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"node_id": "n1"}]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.send_node_command("n1", "shutdown", requested_by="ops-user")
    sql, params = cur.execute.call_args[0]
    assert "issued_by" in sql
    assert "ops-user" in params

  def test_send_node_command_broadcasts_when_node_id_is_none(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"node_id": "n1"}, {"node_id": "n2"}]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.send_node_command(None, "restart")
    assert len(result) == 2
    sql = cur.execute.call_args[0][0]
    assert "online" in sql

  def test_is_node_approved_true_for_approved_node(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"approval_status": "approved"}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    assert db.is_node_approved("n1") is True

  def test_set_node_approval_returns_updated_row(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"node_id": "n1", "approval_status": "approved"}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    updated = db.set_node_approval("n1", approved=True, actor="admin", note="ok")
    assert updated is not None
    assert updated["approval_status"] == "approved"

  def test_delete_node_returns_true_when_deleted(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.rowcount = 1
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    assert db.delete_node("n1") is True

  # ------------------------------------------------------------------
  # requeue_job / requeue_failed_jobs
  # ------------------------------------------------------------------

  def test_requeue_job_returns_true_when_requeued(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"id": 4}
    cur.rowcount = 1
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.requeue_job(4)
    assert result is True

  def test_requeue_job_returns_false_when_not_failed(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = None
    cur.rowcount = 0
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.requeue_job(99)
    assert result is False

  def test_requeue_failed_jobs_returns_count(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.rowcount = 3
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.requeue_failed_jobs()
    assert result == 3

  def test_requeue_failed_jobs_with_config_filter(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.rowcount = 1
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.requeue_failed_jobs(config="/cfg/tv.ini")
    assert result == 1
    # The requeue path may issue follow-up SQL (the request_profile
    # backfill); assert the config-filtered UPDATE appears somewhere
    # rather than asserting it was the final call.
    executed = " | ".join(str(c.args[0]) for c in cur.execute.call_args_list)
    assert "config" in executed

  # ------------------------------------------------------------------
  # cancel_job
  # ------------------------------------------------------------------

  def test_cancel_job_returns_true_when_cancelled(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"id": 6}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.cancel_job(6)
    assert result is True

  def test_cancel_job_returns_false_when_not_cancellable(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = None
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.cancel_job(99)
    assert result is False

  # ------------------------------------------------------------------
  # set_job_priority
  # ------------------------------------------------------------------

  def test_set_job_priority_returns_true_when_updated(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"id": 3}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.set_job_priority(3, 10)
    assert result is True

  def test_set_job_priority_returns_false_when_not_pending(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = None
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.set_job_priority(3, 10)
    assert result is False

  # ------------------------------------------------------------------
  # delete_failed_jobs / delete_offline_nodes / delete_all_jobs
  # ------------------------------------------------------------------

  def test_delete_failed_jobs_returns_count(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.rowcount = 4
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.delete_failed_jobs()
    assert result == 4

  def test_delete_failed_jobs_zero_no_log(self):
    from unittest.mock import MagicMock, patch

    cur = MagicMock()
    cur.rowcount = 0
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    with patch.object(db.log, "info") as mock_log:
      result = db.delete_failed_jobs()
      assert result == 0
      mock_log.assert_not_called()

  def test_delete_offline_nodes_returns_count(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.rowcount = 2
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.delete_offline_nodes()
    assert result == 2

  def test_delete_all_jobs_returns_count(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.rowcount = 15
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.delete_all_jobs()
    assert result == 15

  # ------------------------------------------------------------------
  # filter_unscanned / record_scanned
  # ------------------------------------------------------------------

  def test_filter_unscanned_returns_empty_for_empty_input(self):
    db, _, _, _ = _make_db_with_mock_pool()
    result = db.filter_unscanned([])
    assert result == []

  def test_filter_unscanned_returns_new_paths(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchall.return_value = [{"path": "/a.mkv"}]
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    result = db.filter_unscanned(["/a.mkv", "/b.mkv"])
    assert "/b.mkv" in result
    assert "/a.mkv" not in result

  def test_record_scanned_noop_for_empty_input(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.record_scanned([])
    cur.executemany.assert_not_called()

  def test_record_scanned_inserts_paths(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.record_scanned(["/x.mkv", "/y.mkv"])
    cur.executemany.assert_called_once()
    args = cur.executemany.call_args[0]
    assert len(args[1]) == 2

  # ------------------------------------------------------------------
  # is_distributed flag
  # ------------------------------------------------------------------

  def test_is_distributed_true(self):
    assert PostgreSQLJobDatabase.is_distributed is True


class TestPostgresImportGuard:
  """Test PostgreSQLJobDatabase raises ImportError when psycopg2 unavailable."""

  def test_import_error_without_psycopg2(self):
    import sys

    from daemon import PostgreSQLJobDatabase

    blocked = {"psycopg2": None, "psycopg2.pool": None, "psycopg2.extras": None}
    with pytest.raises(ImportError, match="psycopg2 is required"):
      with pytest.MonkeyPatch().context() as mp:
        for mod, val in blocked.items():
          mp.setitem(sys.modules, mod, val)
        PostgreSQLJobDatabase("postgresql://localhost/test")


class TestDaemonServerShutdownLifecycle:
  def _make_server_for_shutdown(self):
    server = DaemonServer.__new__(DaemonServer)
    server.logger = MagicMock()
    server.node_id = "node-1"

    server.worker_pool = MagicMock()
    worker = MagicMock()
    worker.is_alive.return_value = False
    worker.current_job_id = None
    server.worker_pool._workers = [worker]

    server.heartbeat_thread = MagicMock()
    server.scanner_thread = MagicMock()
    server.recycle_cleaner_thread = MagicMock()
    server.storage_janitor_thread = MagicMock()
    server.config_watcher_thread = MagicMock()
    server.library_audit_thread = MagicMock()
    server.library_audit_worker_thread = MagicMock()
    server.job_db = MagicMock()
    server.job_db.is_distributed = True
    return server

  def test_shutdown_marks_node_offline_without_removing(self):
    server = self._make_server_for_shutdown()

    with patch("resources.daemon.server.ThreadingHTTPServer.shutdown", autospec=True) as super_shutdown:
      DaemonServer.shutdown(server)

    # Preserve approval_status across redeploys — see server.py shutdown().
    server.job_db.mark_node_offline.assert_called_once_with("node-1")
    super_shutdown.assert_called_once_with(server)

  def test_graceful_restart_marks_node_offline_without_removing(self):
    server = self._make_server_for_shutdown()

    with patch("resources.daemon.server.ThreadingHTTPServer.shutdown", autospec=True) as super_shutdown:
      with patch("resources.daemon.server.os.execv") as execv:
        with patch("resources.daemon.server.sys.executable", "python3"):
          with patch("resources.daemon.server.sys.argv", ["daemon.py"]):
            DaemonServer.graceful_restart(server)

    server.job_db.mark_node_offline.assert_called_once_with("node-1")
    super_shutdown.assert_called_once_with(server)
    # The re-exec happens on the main thread via exec_restart().
    execv.assert_not_called()
    assert server.restart_requested is True


# ---------------------------------------------------------------------------
# HTTP endpoint tests via live server
# ---------------------------------------------------------------------------


class TestHTTPEndpoints:
  """Test daemon HTTP endpoints using a live in-process server."""

  def _get(self, server, path):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    try:
      with urllib.request.urlopen(url) as resp:
        return json.loads(resp.read()), resp.status
    except urllib.error.HTTPError as e:
      return json.loads(e.read()), e.code

  def _post(self, server, path, data=None, content_type="application/json"):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    body = json.dumps(data).encode() if data is not None else b""
    req = urllib.request.Request(url, data=body, method="POST")
    if body:
      req.add_header("Content-Type", content_type)
      req.add_header("Content-Length", str(len(body)))
    try:
      with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read()), resp.status
    except urllib.error.HTTPError as e:
      return json.loads(e.read()), e.code

  def test_status_endpoint(self, live_server):
    data, status = self._get(live_server, "/status")
    assert status == 200
    assert "cluster" in data
    assert "jobs" in data

  def test_jobs_endpoint_empty(self, live_server):
    data, status = self._get(live_server, "/jobs")
    assert status == 200
    assert data["jobs"] == []
    assert data["count"] == 0

  def test_jobs_endpoint_with_jobs(self, live_server):
    live_server.job_db.add_job("/a.mkv", "/cfg.ini")
    live_server.job_db.add_job("/b.mkv", "/cfg.ini")
    data, status = self._get(live_server, "/jobs")
    assert status == 200
    assert data["count"] == 2

  def test_jobs_filter_by_status(self, live_server):
    jid = live_server.job_db.add_job("/a.mkv", "/cfg.ini")
    live_server.job_db.start_job(jid, worker_id=1)
    live_server.job_db.complete_job(jid)
    live_server.job_db.add_job("/b.mkv", "/cfg.ini")

    data, _ = self._get(live_server, "/jobs?status=pending")
    assert data["count"] == 1
    assert data["jobs"][0]["path"] == "/b.mkv"

  def test_jobs_pagination(self, live_server):
    for i in range(5):
      live_server.job_db.add_job("/file%d.mkv" % i, "/cfg.ini")
    data, _ = self._get(live_server, "/jobs?limit=3&offset=0")
    assert len(data["jobs"]) == 3
    assert data["limit"] == 3
    assert data["offset"] == 0

  def test_job_by_id_found(self, live_server):
    jid = live_server.job_db.add_job("/movie.mkv", "/cfg.ini")
    data, status = self._get(live_server, "/jobs/%d" % jid)
    assert status == 200
    assert data["id"] == jid
    assert data["path"] == "/movie.mkv"

  def test_job_by_id_not_found(self, live_server):
    _data, status = self._get(live_server, "/jobs/9999")
    assert status == 404

  def test_job_by_id_invalid(self, live_server):
    _data, status = self._get(live_server, "/jobs/notanumber")
    assert status == 400

  def test_stats_endpoint(self, live_server):
    live_server.job_db.add_job("/a.mkv", "/cfg.ini")
    data, status = self._get(live_server, "/stats")
    assert status == 200
    assert data["total"] == 1

  def test_configs_endpoint(self, live_server):
    data, status = self._get(live_server, "/configs")
    assert status == 200
    assert "default_config" in data
    assert "path_configs" in data

  def test_not_found_returns_404(self, live_server):
    _data, status = self._get(live_server, "/nonexistent")
    assert status == 404

  def test_webhook_empty_body(self, live_server):
    _data, status = self._post(live_server, "/webhook/generic", data=None)
    assert status == 400

  def test_webhook_nonexistent_path(self, live_server):
    data, status = self._post(live_server, "/webhook/generic", data={"path": "/nonexistent/file.mkv"})
    assert status == 400
    assert "does not exist" in data["error"]

  def test_webhook_valid_path_json(self, live_server, tmp_path):
    f = tmp_path / "movie.mkv"
    f.touch()
    data, status = self._post(live_server, "/webhook/generic", data={"path": str(f)})
    assert status == 202
    assert "job_id" in data
    assert data["job_id"] is not None

  def test_webhook_plain_text_body(self, live_server, tmp_path):
    f = tmp_path / "movie.mkv"
    f.touch()
    host, port = live_server.server_address
    url = "http://%s:%d/webhook/generic" % (host, port)
    body = str(f).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Length", str(len(body)))
    with urllib.request.urlopen(req) as resp:
      data = json.loads(resp.read())
    assert "job_id" in data

  def test_webhook_duplicate_submission(self, live_server, tmp_path):
    f = tmp_path / "movie.mkv"
    f.touch()
    _data1, _ = self._post(live_server, "/webhook/generic", data={"path": str(f)})
    data2, status2 = self._post(live_server, "/webhook/generic", data={"path": str(f)})
    assert status2 == 200
    assert data2["status"] == "duplicate"

  def test_webhook_json_string_arg(self, live_server, tmp_path):
    """JSON body where args is a string gets split into a list."""
    f = tmp_path / "movie.mkv"
    f.touch()
    _data, status = self._post(live_server, "/webhook/generic", data={"path": str(f), "args": "-tmdb 603"})
    assert status == 202

  def test_webhook_directory_returns_queued_entries(self, live_server, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    movie = media / "movie.mkv"
    movie.touch()

    data, status = self._post(live_server, "/webhook/generic", data={"path": str(media)})

    assert status == 202
    assert data["status"] == "queued"
    assert data["directory"] == str(media)
    assert data["queued_count"] == 1
    assert len(data["queued"]) == 1
    assert data["queued"][0]["job_id"] is not None
    assert data["queued"][0]["path"] == str(movie)

  def test_cleanup_endpoint(self, live_server):
    jid = live_server.job_db.add_job("/old.mkv", "/cfg.ini")
    live_server.job_db.start_job(jid, worker_id=1)
    live_server.job_db.complete_job(jid)
    with live_server.job_db._cursor() as cur:
      cur.execute("UPDATE jobs SET completed_at = datetime('now', '-2 days') WHERE id = ?", (jid,))
    data, status = self._post(live_server, "/cleanup?days=1")
    assert status == 200
    assert data["deleted"] == 1

  def test_requeue_all_failed(self, live_server):
    for path in ("/a.mkv", "/b.mkv"):
      jid = live_server.job_db.add_job(path, "/cfg.ini")
      live_server.job_db.start_job(jid, worker_id=1)
      live_server.job_db.fail_job(jid, "err")
    data, status = self._post(live_server, "/jobs/requeue")
    assert status == 200
    assert data["requeued"] == 2

  def test_requeue_single_failed_job(self, live_server):
    jid = live_server.job_db.add_job("/a.mkv", "/cfg.ini")
    live_server.job_db.start_job(jid, worker_id=1)
    live_server.job_db.fail_job(jid, "err")
    data, status = self._post(live_server, "/jobs/%d/requeue" % jid)
    assert status == 200
    assert data["requeued"] is True

  def test_requeue_single_non_failed_job(self, live_server):
    jid = live_server.job_db.add_job("/a.mkv", "/cfg.ini")
    _data, status = self._post(live_server, "/jobs/%d/requeue" % jid)
    assert status == 409

  def test_requeue_nonexistent_job(self, live_server):
    _data, status = self._post(live_server, "/jobs/9999/requeue")
    assert status == 404

  def test_post_not_found(self, live_server):
    _data, status = self._post(live_server, "/nonexistent")
    assert status == 404

  def test_webhook_rejects_recycle_bin_path(self, live_server, tmp_path):
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    ini = tmp_path / "sma-ng.yml"
    ini.write_text("[Converter]\nrecycle-bin = %s\n" % recycle)
    live_server.path_config_manager.default_config = str(ini)

    f = recycle / "movie.mkv"
    f.touch()
    data, status = self._post(live_server, "/webhook/generic", data={"path": str(f)})
    assert status == 400
    assert "recycle-bin" in data["error"]

  def test_webhook_rejects_recycle_bin_subdirectory(self, live_server, tmp_path):
    recycle = tmp_path / "recycle"
    subdir = recycle / "Movies"
    subdir.mkdir(parents=True)
    ini = tmp_path / "sma-ng.yml"
    ini.write_text("[Converter]\nrecycle-bin = %s\n" % recycle)
    live_server.path_config_manager.default_config = str(ini)

    f = subdir / "movie.mkv"
    f.touch()
    data, status = self._post(live_server, "/webhook/generic", data={"path": str(f)})
    assert status == 400
    assert "recycle-bin" in data["error"]

  def test_webhook_allows_path_outside_recycle_bin(self, live_server, tmp_path):
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    media = tmp_path / "media"
    media.mkdir()
    ini = tmp_path / "sma-ng.yml"
    ini.write_text("[Converter]\nrecycle-bin = %s\n" % recycle)
    live_server.path_config_manager.default_config = str(ini)

    f = media / "movie.mkv"
    f.touch()
    _data, status = self._post(live_server, "/webhook/generic", data={"path": str(f)})
    assert status == 202


class TestRecycleBinDetection:
  """Unit tests for PathConfigManager.is_recycle_bin_path.

  The recycle-bin path now lives under ``base.converter.recycle-bin`` in
  the four-bucket sma-ng.yml; INI fallback was removed in WP-2.
  """

  def _make_mgr(self, tmp_path, recycle_bin=None):
    yml = tmp_path / "sma-ng.yml"
    base_converter: dict = {}
    if recycle_bin:
      base_converter["recycle-bin"] = recycle_bin
    payload = {"base": {"converter": base_converter}, "services": {"sonarr": {}, "radarr": {}, "plex": {}}}
    y = _YAML()
    with open(yml, "w") as f:
      y.dump(payload, f)
    return PathConfigManager(str(yml))

  def test_path_inside_recycle_bin(self, tmp_path):
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    mgr = self._make_mgr(tmp_path, recycle_bin=str(recycle))
    assert mgr.is_recycle_bin_path(str(recycle / "movie.mkv")) is True

  def test_recycle_bin_root_itself(self, tmp_path):
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    mgr = self._make_mgr(tmp_path, recycle_bin=str(recycle))
    assert mgr.is_recycle_bin_path(str(recycle)) is True

  def test_path_outside_recycle_bin(self, tmp_path):
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    mgr = self._make_mgr(tmp_path, recycle_bin=str(recycle))
    assert mgr.is_recycle_bin_path(str(tmp_path / "media" / "movie.mkv")) is False

  def test_no_recycle_bin_configured(self, tmp_path):
    mgr = self._make_mgr(tmp_path, recycle_bin=None)
    assert mgr.is_recycle_bin_path(str(tmp_path / "anything.mkv")) is False

  def test_prefix_match_does_not_false_positive(self, tmp_path):
    # /tmp/recycle should not match /tmp/recycle-extra/movie.mkv
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    other = tmp_path / "recycle-extra"
    other.mkdir()
    mgr = self._make_mgr(tmp_path, recycle_bin=str(recycle))
    assert mgr.is_recycle_bin_path(str(other / "movie.mkv")) is False


# ---------------------------------------------------------------------------
# Job cancel and priority (db-level)
# ---------------------------------------------------------------------------


class TestJobCancelAndPriority:
  """Tests for cancel_job and set_job_priority."""

  def test_cancel_pending_job(self, job_db):
    jid = job_db.add_job("/a.mkv", "/cfg.ini")
    result = job_db.cancel_job(jid)
    assert result is True
    job = job_db.get_job(jid)
    assert job["status"] == "cancelled"
    assert job["error"] == "Cancelled by user"

  def test_cancel_running_job(self, job_db):
    jid = job_db.add_job("/a.mkv", "/cfg.ini")
    job_db.start_job(jid, worker_id=1)
    result = job_db.cancel_job(jid)
    assert result is True
    assert job_db.get_job(jid)["status"] == "cancelled"

  def test_cancel_completed_job_returns_false(self, job_db):
    jid = job_db.add_job("/a.mkv", "/cfg.ini")
    job_db.start_job(jid, worker_id=1)
    job_db.complete_job(jid)
    result = job_db.cancel_job(jid)
    assert result is False
    assert job_db.get_job(jid)["status"] == STATUS_COMPLETED

  def test_cancel_nonexistent_job_returns_false(self, job_db):
    assert job_db.cancel_job(9999) is False

  def test_set_priority_pending_job(self, job_db):
    jid = job_db.add_job("/a.mkv", "/cfg.ini")
    result = job_db.set_job_priority(jid, 10)
    assert result is True
    job = job_db.get_job(jid)
    assert job["priority"] == 10

  def test_set_priority_running_job_returns_false(self, job_db):
    jid = job_db.add_job("/a.mkv", "/cfg.ini")
    job_db.start_job(jid, worker_id=1)
    result = job_db.set_job_priority(jid, 5)
    assert result is False

  def test_set_priority_nonexistent_job_returns_false(self, job_db):
    assert job_db.set_job_priority(9999, 1) is False

  def test_priority_affects_claim_order(self, job_db):
    """Higher priority jobs should be claimed before lower priority ones."""
    _jid_low = job_db.add_job("/low.mkv", "/cfg.ini")
    jid_high = job_db.add_job("/high.mkv", "/cfg.ini")
    job_db.set_job_priority(jid_high, 10)
    claimed = job_db.claim_next_job(worker_id=1, node_id="node1")
    assert claimed is not None
    assert claimed["id"] == jid_high


# ---------------------------------------------------------------------------
# Scan operations (db-level)
# ---------------------------------------------------------------------------


class TestScanOperations:
  """Tests for filter_unscanned and record_scanned."""

  def test_filter_unscanned_empty_input(self, job_db):
    assert job_db.filter_unscanned([]) == []

  def test_filter_unscanned_all_new(self, job_db):
    paths = ["/a.mkv", "/b.mkv"]
    result = job_db.filter_unscanned(paths)
    assert set(result) == set(paths)

  def test_record_and_filter_scanned(self, job_db):
    paths = ["/a.mkv", "/b.mkv", "/c.mkv"]
    job_db.record_scanned(["/a.mkv", "/b.mkv"])
    unscanned = job_db.filter_unscanned(paths)
    assert unscanned == ["/c.mkv"]

  def test_record_scanned_idempotent(self, job_db):
    job_db.record_scanned(["/a.mkv"])
    job_db.record_scanned(["/a.mkv"])  # Should not raise
    assert job_db.filter_unscanned(["/a.mkv"]) == []

  def test_record_scanned_empty_is_noop(self, job_db):
    job_db.record_scanned([])  # Should not raise


# ---------------------------------------------------------------------------
# PathConfigManager path utilities
# ---------------------------------------------------------------------------


class TestPathConfigManagerUtils:
  """Tests for get_args_for_path, rewrite_path.

  Per-routing-rule ``default_args`` was dropped in the four-bucket
  cutover; only the global ``daemon.default_args`` survives, so
  ``get_args_for_path`` returns the same list for every path.
  """

  def _make_mgr(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(
      cfg,
      {
        "default_args": ["-nt"],
        "path_rewrites": [{"from": "/mnt/local", "to": "/mnt/union"}],
        "routing": [
          {"match": str(tmp_path / "TV"), "profile": "tv"},
          {"match": str(tmp_path / "Movies"), "profile": "movies"},
        ],
      },
    )
    return PathConfigManager(cfg)

  def test_get_args_returns_global_default_for_matched_path(self, tmp_path):
    mgr = self._make_mgr(tmp_path)
    assert mgr.get_args_for_path(str(tmp_path / "TV" / "show.mkv")) == ["-nt"]

  def test_get_args_for_unmatched_path_returns_default(self, tmp_path):
    mgr = self._make_mgr(tmp_path)
    assert mgr.get_args_for_path("/unrelated/movie.mkv") == ["-nt"]

  def test_get_args_returns_global_default_regardless_of_rule(self, tmp_path):
    mgr = self._make_mgr(tmp_path)
    # No per-rule default_args exists anymore — every path gets the global list.
    assert mgr.get_args_for_path(str(tmp_path / "Movies" / "film.mkv")) == ["-nt"]

  def test_rewrite_path_matching_prefix(self, tmp_path):
    mgr = self._make_mgr(tmp_path)
    result = mgr.rewrite_path("/mnt/local/Media/show.mkv")
    assert result == "/mnt/union/Media/show.mkv"

  def test_rewrite_path_exact_prefix(self, tmp_path):
    mgr = self._make_mgr(tmp_path)
    result = mgr.rewrite_path("/mnt/local")
    assert result == "/mnt/union"

  def test_rewrite_path_no_match(self, tmp_path):
    mgr = self._make_mgr(tmp_path)
    result = mgr.rewrite_path("/other/path/file.mkv")
    assert result == "/other/path/file.mkv"

  def test_rewrite_path_no_false_partial_prefix_match(self, tmp_path):
    mgr = self._make_mgr(tmp_path)
    # /mnt/local2 should NOT match /mnt/local rewrite
    result = mgr.rewrite_path("/mnt/local2/file.mkv")
    assert result == "/mnt/local2/file.mkv"

  def test_get_args_returns_global_default_after_rewrite(self, tmp_path):
    """Per-rule default_args was dropped; the rewrite still applies to
    routing but the returned args are the global ``daemon.default_args``."""
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(
      cfg,
      {
        "default_args": ["-nt"],
        "path_rewrites": [{"from": "/mnt/local/Media", "to": "/mnt/unionfs/Media"}],
        "routing": [{"match": "/mnt/unionfs/Media/TV/1080P", "profile": "rq"}],
      },
    )
    mgr = PathConfigManager(cfg)
    assert mgr.get_args_for_path("/mnt/local/Media/TV/1080P/Show/episode.mkv") == ["-nt"]
    # Routing/rewrite still resolves to the matched profile.
    assert mgr.get_profile_for_path("/mnt/local/Media/TV/1080P/Show/episode.mkv") == "rq"


# ---------------------------------------------------------------------------
# Authentication tests
# ---------------------------------------------------------------------------


class TestAuthentication:
  """Tests for check_auth and API key enforcement."""

  def _get(self, server, path, api_key=None):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    req = urllib.request.Request(url)
    if api_key:
      req.add_header("X-API-Key", api_key)
    try:
      with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read()), resp.status
    except urllib.error.HTTPError as e:
      return json.loads(e.read()), e.code

  def _post(self, server, path, data=None, api_key=None, bearer=None):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    body = json.dumps(data).encode() if data is not None else b""
    req = urllib.request.Request(url, data=body, method="POST")
    if body:
      req.add_header("Content-Type", "application/json")
      req.add_header("Content-Length", str(len(body)))
    if api_key:
      req.add_header("X-API-Key", api_key)
    if bearer:
      req.add_header("Authorization", "Bearer %s" % bearer)
    try:
      with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read()), resp.status
    except urllib.error.HTTPError as e:
      return json.loads(e.read()), e.code

  def _make_server(self, db_url, api_key=None):
    from resources.log import getLogger

    job_db = PostgreSQLJobDatabase(db_url)
    server = DaemonServer(
      ("127.0.0.1", 0),
      WebhookHandler,
      job_db,
      PathConfigManager(),
      ConfigLogManager("/tmp"),
      ConfigLockManager(),
      getLogger("TEST"),
      worker_count=1,
      api_key=api_key,
    )
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, job_db

  def _get_db_url(self):
    import os

    db_url = os.environ.get("TEST_DB_URL")
    if not db_url:
      pytest.skip("TEST_DB_URL not set")
    return db_url

  def test_no_api_key_allows_all(self):
    server, job_db = self._make_server(self._get_db_url(), api_key=None)
    try:
      _data, status = self._get(server, "/health")
      assert status == 200
      _data, status = self._get(server, "/jobs")
      assert status == 200
    finally:
      server.shutdown()
      server.server_close()
      job_db.close()

  def test_api_key_required_when_set(self):
    server, job_db = self._make_server(self._get_db_url(), api_key="secret123")
    try:
      data, status = self._get(server, "/jobs")  # no key
      assert status == 401
      assert "Unauthorized" in data["error"]
    finally:
      server.shutdown()
      server.server_close()
      job_db.close()

  def test_x_api_key_header_accepted(self):
    server, job_db = self._make_server(self._get_db_url(), api_key="secret123")
    try:
      _data, status = self._get(server, "/jobs", api_key="secret123")
      assert status == 200
    finally:
      server.shutdown()
      server.server_close()
      job_db.close()

  def test_bearer_token_accepted(self):
    server, job_db = self._make_server(self._get_db_url(), api_key="secret123")
    try:
      _data, status = self._get(server, "/jobs")  # no key -> 401
      assert status == 401
      # Now with bearer
      host, port = server.server_address[0], server.server_address[1]
      url = "http://%s:%d/jobs" % (host, port)
      req = urllib.request.Request(url, headers={"Authorization": "Bearer secret123"})
      with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
    finally:
      server.shutdown()
      server.server_close()
      job_db.close()

  def test_wrong_key_returns_401(self):
    server, job_db = self._make_server(self._get_db_url(), api_key="secret123")
    try:
      _data, status = self._get(server, "/jobs", api_key="wrongkey")
      assert status == 401
    finally:
      server.shutdown()
      server.server_close()
      job_db.close()

  def test_public_endpoints_accessible_without_key(self):
    server, job_db = self._make_server(self._get_db_url(), api_key="secret123")
    try:
      # /health is public
      _data, status = self._get(server, "/health")
      assert status == 200
    finally:
      server.shutdown()
      server.server_close()
      job_db.close()

  def test_post_requires_auth(self):
    server, job_db = self._make_server(self._get_db_url(), api_key="secret123")
    try:
      _data, status = self._post(server, "/cleanup")
      assert status == 401
    finally:
      server.shutdown()
      server.server_close()
      job_db.close()


# ---------------------------------------------------------------------------
# Job cancel and priority HTTP endpoints
# ---------------------------------------------------------------------------


class TestJobCancelPriorityHTTP:
  """Test /jobs/<id>/cancel and /jobs/<id>/priority endpoints."""

  def _post(self, server, path, data=None):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    body = json.dumps(data).encode() if data is not None else b""
    req = urllib.request.Request(url, data=body, method="POST")
    if body:
      req.add_header("Content-Type", "application/json")
      req.add_header("Content-Length", str(len(body)))
    try:
      with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read()), resp.status
    except urllib.error.HTTPError as e:
      return json.loads(e.read()), e.code

  def test_cancel_pending_job(self, live_server):
    jid = live_server.job_db.add_job("/movie.mkv", "/cfg.ini")
    data, status = self._post(live_server, "/jobs/%d/cancel" % jid)
    assert status == 200
    assert data["cancelled"] is True
    assert data["job_id"] == jid

  def test_cancel_completed_job_returns_409(self, live_server):
    jid = live_server.job_db.add_job("/movie.mkv", "/cfg.ini")
    live_server.job_db.start_job(jid, worker_id=1)
    live_server.job_db.complete_job(jid)
    _data, status = self._post(live_server, "/jobs/%d/cancel" % jid)
    assert status == 409

  def test_cancel_nonexistent_job_returns_404(self, live_server):
    _data, status = self._post(live_server, "/jobs/9999/cancel")
    assert status == 404

  def test_cancel_invalid_job_id_returns_400(self, live_server):
    _data, status = self._post(live_server, "/jobs/notanumber/cancel")
    assert status == 400

  def test_set_priority_pending_job(self, live_server):
    jid = live_server.job_db.add_job("/movie.mkv", "/cfg.ini")
    data, status = self._post(live_server, "/jobs/%d/priority" % jid, data={"priority": 5})
    assert status == 200
    assert data["job_id"] == jid
    assert data["priority"] == 5

  def test_set_priority_running_job_returns_409(self, live_server):
    jid = live_server.job_db.add_job("/movie.mkv", "/cfg.ini")
    live_server.job_db.start_job(jid, worker_id=1)
    _data, status = self._post(live_server, "/jobs/%d/priority" % jid, data={"priority": 5})
    assert status == 409

  def test_set_priority_nonexistent_job_returns_404(self, live_server):
    _data, status = self._post(live_server, "/jobs/9999/priority", data={"priority": 5})
    assert status == 404

  def test_set_priority_missing_field_returns_400(self, live_server):
    jid = live_server.job_db.add_job("/movie.mkv", "/cfg.ini")
    data, status = self._post(live_server, "/jobs/%d/priority" % jid, data={})
    assert status == 400
    assert "priority" in data["error"]

  def test_set_priority_invalid_value_returns_400(self, live_server):
    jid = live_server.job_db.add_job("/movie.mkv", "/cfg.ini")
    _data, status = self._post(live_server, "/jobs/%d/priority" % jid, data={"priority": "high"})
    assert status == 400


# ---------------------------------------------------------------------------
# Scan filter/record HTTP endpoints
# ---------------------------------------------------------------------------


class TestScanHTTPEndpoints:
  """Test GET /scan, POST /scan/filter, POST /scan/record."""

  def _get(self, server, path):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    try:
      with urllib.request.urlopen(url) as resp:
        return json.loads(resp.read()), resp.status
    except urllib.error.HTTPError as e:
      return json.loads(e.read()), e.code

  def _post(self, server, path, data=None):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    body = json.dumps(data).encode() if data is not None else b"{}"
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Content-Length", str(len(body)))
    try:
      with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read()), resp.status
    except urllib.error.HTTPError as e:
      return json.loads(e.read()), e.code

  def test_get_scan_empty(self, live_server):
    data, status = self._get(live_server, "/scan")
    assert status == 200
    assert data["unscanned"] == []
    assert data["total"] == 0

  def test_get_scan_with_paths(self, live_server):
    data, status = self._get(live_server, "/scan?path=/a.mkv&path=/b.mkv")
    assert status == 200
    assert set(data["unscanned"]) == {"/a.mkv", "/b.mkv"}
    assert data["total"] == 2

  def test_post_scan_filter(self, live_server):
    live_server.job_db.record_scanned(["/a.mkv"])
    data, status = self._post(live_server, "/scan/filter", data={"paths": ["/a.mkv", "/b.mkv"]})
    assert status == 200
    assert data["unscanned"] == ["/b.mkv"]
    assert data["total"] == 2
    assert data["already_scanned"] == 1

  def test_post_scan_record(self, live_server):
    data, status = self._post(live_server, "/scan/record", data={"paths": ["/a.mkv", "/b.mkv"]})
    assert status == 200
    assert data["recorded"] == 2
    # Verify they are now marked scanned
    assert live_server.job_db.filter_unscanned(["/a.mkv", "/b.mkv"]) == []

  def test_post_scan_filter_empty(self, live_server):
    data, status = self._post(live_server, "/scan/filter", data={"paths": []})
    assert status == 200
    assert data["unscanned"] == []

  def test_post_scan_record_empty(self, live_server):
    data, status = self._post(live_server, "/scan/record", data={"paths": []})
    assert status == 200
    assert data["recorded"] == 0


# ---------------------------------------------------------------------------
# Reload endpoint
# ---------------------------------------------------------------------------


class TestReloadEndpoint:
  """Test POST /reload."""

  def _post(self, server, path):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    req = urllib.request.Request(url, data=b"", method="POST")
    try:
      with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read()), resp.status
    except urllib.error.HTTPError as e:
      return json.loads(e.read()), e.code

  def test_reload_returns_200(self, live_server):
    data, status = self._post(live_server, "/reload")
    assert status == 200
    assert data["status"] == "reloading"


# ---------------------------------------------------------------------------
# Docs endpoint
# ---------------------------------------------------------------------------


class TestDocsEndpoint:
  """Test GET /docs and /docs/<slug>."""

  def _get_html(self, server, path):
    host, port = server.server_address
    url = "http://%s:%d%s" % (host, port, path)
    req = urllib.request.Request(url, headers={"Accept": "text/html"})
    try:
      with urllib.request.urlopen(req) as resp:
        return resp.read().decode(), resp.status
    except urllib.error.HTTPError as e:
      return e.read().decode(), e.code

  def test_docs_index_returns_200(self, live_server):
    html, status = self._get_html(live_server, "/docs")
    assert status == 200
    assert "<html" in html.lower()

  def test_docs_subpage_returns_200(self, live_server):
    html, status = self._get_html(live_server, "/docs/getting-started")
    assert status == 200
    assert "Getting Started" in html

  def test_docs_nonexistent_page_returns_404(self, live_server):
    _html, status = self._get_html(live_server, "/docs/nonexistent-page")
    assert status == 404

  def test_docs_index_contains_nav(self, live_server):
    html, status = self._get_html(live_server, "/docs")
    assert status == 200
    assert "Getting Started" in html  # Nav item from DOC_PAGES

  def test_docs_is_public_endpoint(self, live_server):
    """Docs endpoints should be accessible without auth even when API key is set."""
    live_server.api_key = "secret"
    try:
      _html, status = self._get_html(live_server, "/docs")
      assert status == 200
    finally:
      live_server.api_key = None


# ---------------------------------------------------------------------------
# do_HEAD endpoint
# ---------------------------------------------------------------------------


class TestHeadEndpoint:
  """Test do_HEAD handler."""

  def test_head_request_returns_200(self, live_server):
    host, port = live_server.server_address
    url = "http://%s:%d/health" % (host, port)
    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req) as resp:
      assert resp.status == 200
      assert resp.headers.get("Content-Type", "").startswith("application/json")


# ---------------------------------------------------------------------------
# Native Sonarr / Radarr webhook parser (unit tests — no live server needed)
# ---------------------------------------------------------------------------


class _FakeResponse:
  """Collects send_json_response calls for assertion."""

  def __init__(self):
    self.status = None
    self.data = None

  def capture(self, status_code, data):
    self.status = status_code
    self.data = data


def _make_media_handler(payload: dict) -> "tuple[WebhookHandler, _FakeResponse]":
  """Build a bare WebhookHandler with rfile set to *payload* JSON bytes."""
  import io

  body = json.dumps(payload).encode()
  handler = WebhookHandler.__new__(WebhookHandler)
  handler.headers = {"Content-Length": str(len(body)), "Content-Type": "application/json"}  # type: ignore[assignment]
  handler.rfile = io.BytesIO(body)
  resp = _FakeResponse()
  handler.send_json_response = resp.capture  # type: ignore[method-assign]
  return handler, resp


class TestParseSonarrBody:
  """Unit tests for WebhookHandler._parse_sonarr_body."""

  def test_download_event_returns_path_and_args(self):
    payload = {
      "eventType": "Download",
      "episodeFile": {"path": "/mnt/TV/Show/S01E01.mkv"},
      "series": {"tvdbId": 73871},
      "episodes": [{"seasonNumber": 1, "episodeNumber": 1}],
    }
    handler, _ = _make_media_handler(payload)
    path, args, _profile, _tags = handler._parse_sonarr_body()
    assert path == "/mnt/TV/Show/S01E01.mkv"
    assert "--tv" in args
    assert "-tvdb" in args
    assert "73871" in args
    assert "-s" in args
    assert "1" in args
    assert "-e" in args

  def test_multi_episode_appends_all_episode_numbers(self):
    payload = {
      "eventType": "Download",
      "episodeFile": {"path": "/mnt/TV/Show/S02E01E02.mkv"},
      "series": {"tvdbId": 1234},
      "episodes": [
        {"seasonNumber": 2, "episodeNumber": 1},
        {"seasonNumber": 2, "episodeNumber": 2},
      ],
    }
    handler, _ = _make_media_handler(payload)
    path, args, _profile, _tags = handler._parse_sonarr_body()
    assert path == "/mnt/TV/Show/S02E01E02.mkv"
    assert args.count("-e") == 2

  def test_imdb_fallback_when_no_tvdb(self):
    payload = {
      "eventType": "Download",
      "episodeFile": {"path": "/mnt/TV/Show/ep.mkv"},
      "series": {"imdbId": "tt0306414"},
      "episodes": [],
    }
    handler, _ = _make_media_handler(payload)
    path, args, _profile, _tags = handler._parse_sonarr_body()
    assert path == "/mnt/TV/Show/ep.mkv"
    assert "-imdb" in args
    assert "tt0306414" in args

  def test_test_event_returns_none_and_200(self):
    payload = {"eventType": "Test"}
    handler, resp = _make_media_handler(payload)
    path, args, _profile, _tags = handler._parse_sonarr_body()
    assert path is None
    assert args == []
    assert resp.status == 200

  def test_non_download_event_is_forwarded(self):
    payload = {"eventType": "Grab"}
    handler, _resp = _make_media_handler(payload)
    handler._forward_arr_event = MagicMock()  # type: ignore[method-assign]
    path, _args, _profile, _tags = handler._parse_sonarr_body()
    assert path is None
    handler._forward_arr_event.assert_called_once_with("sonarr", payload)

  def test_missing_path_returns_none_and_400(self):
    payload = {
      "eventType": "Download",
      "episodeFile": {},
      "series": {"tvdbId": 1},
      "episodes": [],
    }
    handler, resp = _make_media_handler(payload)
    path, _args, _profile, _tags = handler._parse_sonarr_body()
    assert path is None
    assert resp.status == 400

  def test_empty_body_returns_none_and_400(self):
    import io

    handler = WebhookHandler.__new__(WebhookHandler)
    handler.headers = {"Content-Length": "0"}  # type: ignore[assignment]
    handler.rfile = io.BytesIO(b"")
    resp = _FakeResponse()
    handler.send_json_response = resp.capture  # type: ignore[method-assign]
    path, _args, _profile, _tags = handler._parse_sonarr_body()
    assert path is None
    assert resp.status == 400


class TestParseRadarrBody:
  """Unit tests for WebhookHandler._parse_radarr_body."""

  def test_download_event_returns_path_and_tmdb(self):
    payload = {
      "eventType": "Download",
      "movieFile": {"path": "/mnt/Movies/The Matrix (1999).mkv"},
      "movie": {"tmdbId": 603},
    }
    handler, _ = _make_media_handler(payload)
    path, args, _profile, _tags = handler._parse_radarr_body()
    assert path == "/mnt/Movies/The Matrix (1999).mkv"
    assert "--movie" in args
    assert "-tmdb" in args
    assert "603" in args

  def test_imdb_fallback_when_no_tmdb(self):
    payload = {
      "eventType": "Download",
      "movieFile": {"path": "/mnt/Movies/film.mkv"},
      "movie": {"imdbId": "tt0133093"},
    }
    handler, _ = _make_media_handler(payload)
    path, args, _profile, _tags = handler._parse_radarr_body()
    assert path == "/mnt/Movies/film.mkv"
    assert "-imdb" in args
    assert "tt0133093" in args
    assert "-tmdb" not in args

  def test_no_id_still_queues_with_movie_flag(self):
    payload = {
      "eventType": "Download",
      "movieFile": {"path": "/mnt/Movies/film.mkv"},
      "movie": {},
    }
    handler, _ = _make_media_handler(payload)
    path, args, _profile, _tags = handler._parse_radarr_body()
    assert path == "/mnt/Movies/film.mkv"
    assert "--movie" in args
    assert "-tmdb" not in args
    assert "-imdb" not in args

  def test_test_event_returns_none_and_200(self):
    payload = {"eventType": "Test"}
    handler, resp = _make_media_handler(payload)
    path, args, _profile, _tags = handler._parse_radarr_body()
    assert path is None
    assert args == []
    assert resp.status == 200

  def test_non_download_event_is_forwarded(self):
    payload = {"eventType": "Grab"}
    handler, _resp = _make_media_handler(payload)
    handler._forward_arr_event = MagicMock()  # type: ignore[method-assign]
    path, _args, _profile, _tags = handler._parse_radarr_body()
    assert path is None
    handler._forward_arr_event.assert_called_once_with("radarr", payload)

  def test_missing_path_returns_none_and_400(self):
    payload = {
      "eventType": "Download",
      "movieFile": {},
      "movie": {"tmdbId": 1},
    }
    handler, resp = _make_media_handler(payload)
    path, _args, _profile, _tags = handler._parse_radarr_body()
    assert path is None
    assert resp.status == 400

  def test_empty_body_returns_none_and_400(self):
    import io

    handler = WebhookHandler.__new__(WebhookHandler)
    handler.headers = {"Content-Length": "0"}  # type: ignore[assignment]
    handler.rfile = io.BytesIO(b"")
    resp = _FakeResponse()
    handler.send_json_response = resp.capture  # type: ignore[method-assign]
    path, _args, _profile, _tags = handler._parse_radarr_body()
    assert path is None
    assert resp.status == 400


# ---------------------------------------------------------------------------
# PathConfigManager — extended coverage for routing helpers + recycle-bin
# ---------------------------------------------------------------------------


class TestPathConfigManagerExtendedYaml:
  def _yaml(self, tmp_path, body: dict) -> str:
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, body)
    return cfg

  def test_routing_match_paths_strips_globs(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {
        "routing": [
          {"match": "/mnt/unionfs/Media/TV/**", "profile": "tv"},
          {"match": "/mnt/unionfs/Media/Movies/*", "profile": "mov"},
          {"match": "/mnt/exact", "profile": "exact"},
        ],
      },
    )
    pcm = PathConfigManager(cfg)
    out = pcm.routing_match_paths()
    assert "/mnt/unionfs/Media/TV" in out
    assert "/mnt/unionfs/Media/Movies" in out
    assert "/mnt/exact" in out

  def test_routing_match_paths_skips_empty_matches(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {"routing": [{"match": "**", "profile": "all"}]},
    )
    pcm = PathConfigManager(cfg)
    # Bare /** stripped fully → empty → skipped
    assert pcm.routing_match_paths() == []

  def test_routing_match_paths_empty_when_no_config(self):
    pcm = PathConfigManager.__new__(PathConfigManager)
    pcm._cfg = None
    assert pcm.routing_match_paths() == []

  def test_routing_rules_admin_returns_dicts(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {
        "routing": [
          {"match": "/a", "profile": "p1", "services": ["sonarr.main"]},
        ],
      },
    )
    pcm = PathConfigManager(cfg)
    rules = pcm.routing_rules_admin()
    assert len(rules) == 1
    assert rules[0]["match"] == "/a"
    assert rules[0]["profile"] == "p1"
    assert rules[0]["services"] == ["sonarr.main"]

  def test_routing_rules_admin_empty_when_no_config(self):
    pcm = PathConfigManager.__new__(PathConfigManager)
    pcm._cfg = None
    assert pcm.routing_rules_admin() == []

  def test_get_service_instance_names(self):
    from types import SimpleNamespace

    pcm = PathConfigManager.__new__(PathConfigManager)
    pcm._cfg = None
    assert pcm.get_service_instance_names("autoscan") == []
    pcm._cfg = SimpleNamespace(services=SimpleNamespace(autoscan={"main": object(), "alt": object()}))
    assert pcm.get_service_instance_names("autoscan") == ["main", "alt"]
    assert pcm.get_service_instance_names("missing") == []

  def test_get_services_for_path_empty_when_no_config(self):
    pcm = PathConfigManager.__new__(PathConfigManager)
    pcm._cfg = None
    assert pcm.get_services_for_path("/x") == []

  def test_get_services_for_path_returns_routing_services(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {
        "routing": [
          {"match": "/mnt/tv", "profile": "tv", "services": ["sonarr.main"]},
        ],
      },
    )
    pcm = PathConfigManager(cfg)
    svcs = pcm.get_services_for_path("/mnt/tv/show.mkv")
    assert ("sonarr", "main") in svcs

  def test_get_profile_for_path_returns_none_when_no_config(self):
    pcm = PathConfigManager.__new__(PathConfigManager)
    pcm._cfg = None
    assert pcm.get_profile_for_path("/anything") is None

  def test_rewrite_path_no_match_returns_unchanged(self, tmp_path):
    cfg = self._yaml(tmp_path, {})
    pcm = PathConfigManager(cfg)
    assert pcm.rewrite_path("/no/rewrite/here.mkv") == "/no/rewrite/here.mkv"

  def test_rewrite_path_exact_match(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {"path_rewrites": [{"from": "/mnt/local", "to": "/mnt/unionfs"}]},
    )
    pcm = PathConfigManager(cfg)
    assert pcm.rewrite_path("/mnt/local") == "/mnt/unionfs"

  def test_get_recycle_bin_reads_from_yaml(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    y = _YAML()
    bin_dir = tmp_path / "trash"
    with open(cfg, "w") as f:
      y.dump({"base": {"converter": {"recycle-bin": str(bin_dir)}}}, f)
    pcm = PathConfigManager(cfg)
    assert pcm.get_recycle_bin(cfg) == os.path.abspath(str(bin_dir))

  def test_get_recycle_bin_returns_none_for_non_yaml(self, tmp_path):
    cfg = self._yaml(tmp_path, {})
    pcm = PathConfigManager(cfg)
    assert pcm.get_recycle_bin("/some/file.ini") is None

  def test_get_recycle_bin_returns_none_for_empty_value(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    y = _YAML()
    with open(cfg, "w") as f:
      y.dump({"base": {"converter": {"recycle-bin": ""}}}, f)
    pcm = PathConfigManager(cfg)
    assert pcm.get_recycle_bin(cfg) is None

  def test_get_recycle_bin_swallows_errors(self, tmp_path):
    cfg = self._yaml(tmp_path, {})
    pcm = PathConfigManager(cfg)
    # Pointing at a non-existent file should return None, not raise.
    assert pcm.get_recycle_bin(str(tmp_path / "missing.yml")) is None

  def test_is_recycle_bin_path_when_no_bin(self, tmp_path):
    cfg = self._yaml(tmp_path, {})
    pcm = PathConfigManager(cfg)
    assert pcm.is_recycle_bin_path("/some/path") is False

  def test_is_recycle_bin_path_inside_bin(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    y = _YAML()
    bin_dir = tmp_path / "trash"
    bin_dir.mkdir()
    with open(cfg, "w") as f:
      y.dump({"base": {"converter": {"recycle-bin": str(bin_dir)}}}, f)
    pcm = PathConfigManager(cfg)
    assert pcm.is_recycle_bin_path(str(bin_dir / "old.mkv")) is True
    assert pcm.is_recycle_bin_path(str(tmp_path / "elsewhere.mkv")) is False

  def test_is_recycle_bin_path_reads_no_yaml_and_refreshes_on_reload(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    y = _YAML()
    old_bin = tmp_path / "trash"
    new_bin = tmp_path / "bin2"
    with open(cfg, "w") as f:
      y.dump({"base": {"converter": {"recycle-bin": str(old_bin)}}}, f)
    pcm = PathConfigManager(cfg)
    with patch("resources.yamlconfig.load", side_effect=AssertionError("YAML read per call")):
      for _ in range(100):
        assert pcm.is_recycle_bin_path(str(old_bin / "a.mkv")) is True
      assert pcm.get_recycle_bin(pcm.default_config) == os.path.abspath(str(old_bin))
    with open(cfg, "w") as f:
      y.dump({"base": {"converter": {"recycle-bin": str(new_bin)}}}, f)
    pcm.load_config(cfg)
    assert pcm.is_recycle_bin_path(str(old_bin / "a.mkv")) is False
    assert pcm.is_recycle_bin_path(str(new_bin / "a.mkv")) is True

  def test_get_args_for_path_returns_default(self, tmp_path):
    cfg = self._yaml(tmp_path, {"default_args": ["--audit", "--debug"]})
    pcm = PathConfigManager(cfg)
    assert pcm.get_args_for_path("/x") == ["--audit", "--debug"]

  def test_get_all_configs_returns_single_entry(self, tmp_path):
    cfg = self._yaml(tmp_path, {})
    pcm = PathConfigManager(cfg)
    assert pcm.get_all_configs() == [pcm.default_config]

  def test_node_expiry_days_property(self, tmp_path):
    cfg = self._yaml(tmp_path, {"node_expiry_days": 14})
    pcm = PathConfigManager(cfg)
    assert pcm.node_expiry_days == 14

  def test_log_archive_properties(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {
        "log_archive_dir": "/var/log/archive",
        "log_archive_after_days": 30,
        "log_delete_after_days": 90,
      },
    )
    pcm = PathConfigManager(cfg)
    assert pcm.log_archive_dir == "/var/log/archive"
    assert pcm.log_archive_after_days == 30
    assert pcm.log_delete_after_days == 90

  def test_storage_janitor_defaults_when_unset(self, tmp_path):
    cfg = self._yaml(tmp_path, {})
    pcm = PathConfigManager(cfg)
    # Schema defaults: 900s cadence, 21600s (6h) max-age.
    assert pcm.storage_janitor_interval_seconds == 900
    assert pcm.storage_janitor_max_age_seconds == 21600

  def test_storage_janitor_null_disables(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {
        "storage_janitor_interval_seconds": None,
        "storage_janitor_max_age_seconds": None,
      },
    )
    pcm = PathConfigManager(cfg)
    assert pcm.storage_janitor_interval_seconds == 0
    assert pcm.storage_janitor_max_age_seconds == 0

  def test_storage_janitor_overrides_parse(self, tmp_path):
    cfg = self._yaml(
      tmp_path,
      {
        "storage_janitor_interval_seconds": 60,
        "storage_janitor_max_age_seconds": 120,
      },
    )
    pcm = PathConfigManager(cfg)
    assert pcm.storage_janitor_interval_seconds == 60
    assert pcm.storage_janitor_max_age_seconds == 120

  def test_recycle_bin_interval_default_and_override(self, tmp_path):
    assert PathConfigManager(self._yaml(tmp_path, {})).recycle_bin_interval_seconds == 300
    pcm = PathConfigManager(self._yaml(tmp_path, {"recycle_bin_interval_seconds": 120}))
    assert pcm.recycle_bin_interval_seconds == 120

  def test_trusted_networks_default_empty_and_parsed(self, tmp_path):
    import ipaddress

    assert PathConfigManager(self._yaml(tmp_path, {})).trusted_networks == []
    pcm = PathConfigManager(self._yaml(tmp_path, {"trusted_networks": ["10.30.0.0/16", "127.0.0.1", "fd00::/8"]}))
    assert pcm.trusted_networks == [
      ipaddress.ip_network("10.30.0.0/16"),
      ipaddress.ip_network("127.0.0.1/32"),
      ipaddress.ip_network("fd00::/8"),
    ]

  def test_allowed_hosts_default_empty_and_parsed(self, tmp_path):
    assert PathConfigManager(self._yaml(tmp_path, {})).allowed_hosts == []
    pcm = PathConfigManager(self._yaml(tmp_path, {"allowed_hosts": ["SMA.example.lan", "sma-ng"]}))
    assert pcm.allowed_hosts == ["sma.example.lan", "sma-ng"]


class TestRawLocalDaemonSection:
  def test_returns_dict_when_section_present(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    y = _YAML()
    with open(cfg, "w") as f:
      y.dump({"daemon": {"api_key": "x"}, "services": {}}, f)
    out = PathConfigManager._raw_local_daemon_section(cfg)
    assert out == {"api_key": "x"}

  def test_returns_empty_dict_when_section_missing(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    y = _YAML()
    with open(cfg, "w") as f:
      y.dump({"services": {}}, f)
    out = PathConfigManager._raw_local_daemon_section(cfg)
    assert out == {}

  def test_returns_empty_dict_when_section_not_a_dict(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    with open(cfg, "w") as f:
      f.write("daemon: just-a-string\nservices: {}\n")
    out = PathConfigManager._raw_local_daemon_section(cfg)
    assert out == {}

  def test_returns_empty_dict_on_load_error(self, tmp_path):
    out = PathConfigManager._raw_local_daemon_section(str(tmp_path / "missing.yml"))
    assert out == {}


class TestParseArgsList:
  def test_string_input_split_with_shlex(self):
    out = PathConfigManager._parse_args_list('--profile hq --debug "with space"')
    assert out == ["--profile", "hq", "--debug", "with space"]

  def test_list_input_passthrough(self):
    assert PathConfigManager._parse_args_list(["--a", "--b"]) == ["--a", "--b"]

  def test_none_input_returns_empty_list(self):
    assert PathConfigManager._parse_args_list(None) == []

  def test_empty_string_returns_empty_list(self):
    assert PathConfigManager._parse_args_list("") == []


# ---------------------------------------------------------------------------
# PostgreSQLJobDatabase — extended mocked-cursor coverage of methods that were
# previously only exercised against a live DB.
# ---------------------------------------------------------------------------


class TestPGExtendedMocked:
  """Drive each DB method through the mock-pool helper to cover SQL
  templating without requiring TEST_DB_URL."""

  # ------------------------------------------------------------------
  # cluster_nodes lifecycle
  # ------------------------------------------------------------------

  def test_heartbeat_executes_upsert(self):
    db, _, _, cur = _make_db_with_mock_pool()
    db.heartbeat("n1", "127.0.0.1", 4, "2026-01-01T00:00:00Z", version="1.0", hwaccel="qsv", node_name="master")
    cur.execute.assert_called_once()
    # SQL must reference cluster_nodes
    sql = cur.execute.call_args[0][0]
    assert "cluster_nodes" in sql
    assert "ON CONFLICT" in sql

  def test_is_node_approved_true(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"approval_status": "approved"}
    assert db.is_node_approved("n1") is True

  def test_is_node_approved_false_on_other_status(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"approval_status": "pending"}
    assert db.is_node_approved("n1") is False

  def test_is_node_approved_false_when_no_row(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = None
    assert db.is_node_approved("n1") is False

  def test_set_node_approval_returns_row(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"node_id": "n1", "approval_status": "approved"}
    out = db.set_node_approval("n1", approved=True, actor="ui", note="ok")
    assert out is not None
    assert out["node_id"] == "n1"

  def test_set_node_approval_returns_none_when_node_missing(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = None
    assert db.set_node_approval("missing") is None

  def test_set_node_approval_rejected(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"node_id": "n1", "approval_status": "rejected"}
    out = db.set_node_approval("n1", approved=False)
    assert out is not None
    assert out["approval_status"] == "rejected"
    args = cur.execute.call_args[0][1]
    assert "rejected" in args

  def test_delete_node_returns_true_when_deleted(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 1
    assert db.delete_node("n1") is True

  def test_delete_node_returns_false_when_missing(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 0
    assert db.delete_node("missing") is False

  def test_set_node_status(self):
    db, _, _, cur = _make_db_with_mock_pool()
    db.set_node_status("n1", "draining")
    cur.execute.assert_called()
    args = cur.execute.call_args[0][1]
    assert "draining" in args

  # ------------------------------------------------------------------
  # node_commands
  # ------------------------------------------------------------------

  def test_send_node_command_broadcast(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"node_id": "n1"}, {"node_id": "n2"}]
    out = db.send_node_command(None, "drain", requested_by="api")
    assert out == ["n1", "n2"]

  def test_send_node_command_specific_node(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"node_id": "n1"}]
    out = db.send_node_command("n1", "restart")
    assert out == ["n1"]

  def test_poll_node_command_returns_pending(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"id": 7, "command": "drain"}
    out = db.poll_node_command("n1")
    assert out == {"id": 7, "command": "drain"}
    # Should issue UPDATE to mark executing
    assert cur.execute.call_count == 2

  def test_poll_node_command_returns_none_when_no_pending(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = None
    assert db.poll_node_command("n1") is None

  def test_ack_node_command(self):
    db, _, _, cur = _make_db_with_mock_pool()
    db.ack_node_command(5, "done")
    args = cur.execute.call_args[0][1]
    assert args == ("done", 5)

  # ------------------------------------------------------------------
  # logs table
  # ------------------------------------------------------------------

  def test_insert_logs_executes_bulk_insert(self):
    db, _, _, cur = _make_db_with_mock_pool()
    db.insert_logs(
      [
        {"node_id": "n1", "level": "INFO", "logger": "app", "message": "hi"},
        {"node_id": "n1", "level": "ERROR", "logger": "app", "message": "bad"},
      ]
    )
    cur.executemany.assert_called_once()

  def test_insert_logs_noop_when_empty(self):
    db, _, _, cur = _make_db_with_mock_pool()
    db.insert_logs([])
    cur.executemany.assert_not_called()

  def test_cleanup_old_logs_returns_rowcount(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 42
    assert db.cleanup_old_logs(7) == 42

  def test_get_logs_no_filters(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"id": 1, "message": "x"}]
    out = db.get_logs()
    assert len(out) == 1
    sql = cur.execute.call_args[0][0]
    assert "LIMIT %s OFFSET %s" in sql

  def test_get_logs_with_filters(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = []
    db.get_logs(node_id="n1", level="ERROR", limit=10, offset=5)
    sql = cur.execute.call_args[0][0]
    assert "node_id = %s" in sql
    assert "level = %s" in sql
    params = cur.execute.call_args[0][1]
    assert params == ["n1", "ERROR", 10, 5]

  def test_archive_logs_locks_rows_and_deletes_only_written_ids(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"id": 1, "node_id": "n1"}, {"id": 2, "node_id": "n1"}, {"id": 3, "node_id": "n2"}]
    cur.rowcount = 2
    seen = []

    def write_batch(rows):
      seen.extend(r["id"] for r in rows)
      return [3, 1]  # row 2's group failed to write

    assert db.archive_logs(30, write_batch) == 2
    assert seen == [1, 2, 3]
    select_sql, select_params = cur.execute.call_args_list[0][0]
    assert "FOR UPDATE SKIP LOCKED" in select_sql
    assert select_params == (30,)
    delete_sql, delete_params = cur.execute.call_args_list[1][0]
    # Deletes by id, never by a recomputed timestamp cutoff.
    assert delete_sql == "DELETE FROM logs WHERE id = ANY(%s)"
    assert delete_params == ([1, 3],)

  def test_archive_logs_skips_delete_when_nothing_written(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"id": 1, "node_id": "n1"}]
    assert db.archive_logs(30, lambda rows: []) == 0
    assert cur.execute.call_count == 1

  def test_archive_logs_no_rows_never_calls_writer(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = []
    writer = MagicMock()
    assert db.archive_logs(30, writer) == 0
    writer.assert_not_called()

  # ------------------------------------------------------------------
  # cluster_config
  # ------------------------------------------------------------------

  def test_get_cluster_config_returns_parsed(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"config": "daemon:\n  api_key: x\n"}
    out = db.get_cluster_config()
    assert out == {"daemon": {"api_key": "x"}}

  def test_get_cluster_config_returns_none_when_no_row(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = None
    assert db.get_cluster_config() is None

  def test_set_cluster_config_strips_secrets(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cfg = {"daemon": {"api_key": "leak", "node_id": "ok"}, "base": {}}
    db.set_cluster_config(cfg, updated_by="ui")
    written_yaml = cur.execute.call_args[0][1][0]
    # api_key should be stripped from the serialized output
    assert "api_key" not in written_yaml

  def test_set_cluster_config_strips_kebab_case_secrets(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cfg = {
      "daemon": {
        "api-key": "leak-key",
        "db-url": "postgresql://u:pw@h/db",
        "node-id": "node-leak",
        "username": "admin",
        "password": "pw",
        "workers": 4,
      },
      "base": {},
    }
    db.set_cluster_config(cfg, updated_by="ui")
    written_yaml = cur.execute.call_args[0][1][0]
    for leaked in ("api-key", "leak-key", "db-url", "pw@h", "node-id", "node-leak", "username", "password"):
      assert leaked not in written_yaml
    assert "workers: 4" in written_yaml
    # The caller's dict is not mutated.
    assert "api-key" in cfg["daemon"]

  # ------------------------------------------------------------------
  # node lifecycle
  # ------------------------------------------------------------------

  def test_expire_offline_nodes_returns_empty_when_none_expired(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = []
    assert db.expire_offline_nodes(30) == []

  def test_expire_offline_nodes_returns_deleted_ids(self):
    db, pool, _, cur = _make_db_with_mock_pool()
    cur.fetchall.side_effect = [[{"node_id": "dead1"}, {"node_id": "dead2"}]]
    out = db.expire_offline_nodes(30)
    assert out == ["dead1", "dead2"]
    # One statement, one transaction: no window for a reconnecting node to be
    # deleted between a SELECT and a later DELETE.
    assert pool.getconn.call_count == 1
    assert cur.execute.call_count == 1
    sql, params = cur.execute.call_args[0]
    delete_nodes = sql.split("DELETE FROM cluster_nodes", 1)[1].split("RETURNING", 1)[0]
    assert "status = 'offline'" in delete_nodes
    assert "last_seen < NOW() - make_interval(days => %s)" in delete_nodes
    assert "DELETE FROM node_commands WHERE node_id IN (SELECT node_id FROM expired)" in sql
    assert params == (30,)

  def test_cleanup_orphaned_commands_noop_for_empty(self):
    db, _, _, _cur = _make_db_with_mock_pool()
    assert db.cleanup_orphaned_commands([]) == 0

  def test_cleanup_orphaned_commands_returns_rowcount(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 3
    assert db.cleanup_orphaned_commands(["dead1", "dead2"]) == 3

  # ------------------------------------------------------------------
  # job lifecycle (the bulk paths)
  # ------------------------------------------------------------------

  def test_requeue_job_returns_true_when_updated(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 1
    assert db.requeue_job(42) is True

  def test_requeue_job_returns_false_when_not_failed(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 0
    assert db.requeue_job(42) is False

  def test_requeue_failed_jobs_no_filter(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 5
    assert db.requeue_failed_jobs() == 5

  def test_requeue_failed_jobs_with_config_filter(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 3
    out = db.requeue_failed_jobs(config="/c.yml")
    assert out == 3
    # The requeue path issues follow-up backfill SQL; the config-filtered
    # UPDATE just needs to appear somewhere in the cursor's history.
    executed = " | ".join(str(c.args[0]) for c in cur.execute.call_args_list)
    assert "config = %s" in executed

  def test_cancel_job_returns_true_when_cancelled(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"id": 5}
    assert db.cancel_job(5) is True

  def test_cancel_job_returns_false_when_not_cancellable(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = None
    assert db.cancel_job(5) is False

  def test_set_job_priority_returns_true_when_pending(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"id": 1}
    assert db.set_job_priority(1, 5) is True

  def test_set_job_priority_returns_false_otherwise(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = None
    assert db.set_job_priority(1, 5) is False

  def test_delete_failed_jobs(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 7
    assert db.delete_failed_jobs() == 7

  def test_delete_jobs_returns_deleted_ids(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"id": 1}, {"id": 2}]
    assert db.delete_jobs([1, 2, 99]) == [1, 2]

  def test_delete_jobs_empty_returns_empty(self):
    db, _, _, cur = _make_db_with_mock_pool()
    assert db.delete_jobs([]) == []
    cur.execute.assert_not_called()

  def test_delete_jobs_none_returns_empty(self):
    db, _, _, _cur = _make_db_with_mock_pool()
    assert db.delete_jobs(None) == []

  def test_delete_offline_nodes(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 2
    assert db.delete_offline_nodes() == 2

  def test_delete_all_jobs_logs(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 100
    assert db.delete_all_jobs() == 100

  def test_pending_count(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"count": 5}
    assert db.pending_count() == 5

  def test_pending_count_for_config(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"count": 2}
    assert db.pending_count_for_config("/c.yml") == 2

  # ------------------------------------------------------------------
  # scanned_files
  # ------------------------------------------------------------------

  def test_filter_unscanned_empty_returns_empty(self):
    db, _, _, cur = _make_db_with_mock_pool()
    assert db.filter_unscanned([]) == []
    cur.execute.assert_not_called()

  def test_filter_unscanned_returns_subset(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"path": "/a"}]
    out = db.filter_unscanned(["/a", "/b", "/c"])
    assert set(out) == {"/b", "/c"}

  def test_record_scanned_noop_when_empty(self):
    db, _, _, cur = _make_db_with_mock_pool()
    db.record_scanned([])
    cur.executemany.assert_not_called()

  def test_record_scanned_inserts(self):
    db, _, _, cur = _make_db_with_mock_pool()
    db.record_scanned(["/a", "/b"])
    cur.executemany.assert_called_once()

  # ------------------------------------------------------------------
  # library_audit
  # ------------------------------------------------------------------

  def test_create_audit_run_returns_id(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"id": 99}
    assert db.create_audit_run(["/x"], "scheduled") == 99

  def test_set_audit_run_status(self):
    db, _, _, cur = _make_db_with_mock_pool()
    db.set_audit_run_status(99, "completed")
    cur.execute.assert_called()

  def test_enqueue_audit_units_zero_when_empty(self):
    db, _, _, cur = _make_db_with_mock_pool()
    assert db.enqueue_audit_units(99, []) == 0
    cur.executemany.assert_not_called()

  def test_enqueue_audit_units_returns_count(self):
    db, _, _, cur = _make_db_with_mock_pool()
    n = db.enqueue_audit_units(99, [("/a", "media"), ("/b", "media")])
    assert n == 2
    cur.executemany.assert_called_once()

  def test_claim_audit_units_returns_dicts(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [
      {"id": 1, "audit_id": 99, "path": "/a", "kind_hint": "media"},
    ]
    out = db.claim_audit_units("n1", 99, batch=10)
    assert len(out) == 1
    assert out[0]["path"] == "/a"

  def test_mark_audit_unit_done_success(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"audit_id": 99}
    db.mark_audit_unit_done(5)
    # 2 SQL calls: UPDATE queue, UPDATE runs.done_units
    assert cur.execute.call_count == 2

  def test_mark_audit_unit_done_with_error(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"audit_id": 99}
    db.mark_audit_unit_done(5, error="probe failed")
    args = cur.execute.call_args_list[0][0][1]
    assert "probe failed" in args


class TestPGLibraryAuditMocked:
  """Cover the library-audit DB methods (lines 1311-1549)."""

  def test_release_stale_audit_claims_returns_rowcount(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 4
    assert db.release_stale_audit_claims(600) == 4

  def test_requeue_audit_claims_for_node_returns_rowcount(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 7
    assert db.requeue_audit_claims_for_node("n1") == 7

  def test_list_active_audit_runs_returns_dicts(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"id": 1, "scope_paths": [], "total_units": 10, "done_units": 5}]
    out = db.list_active_audit_runs()
    assert len(out) == 1
    assert out[0]["id"] == 1

  def test_complete_finished_audit_runs_returns_ids(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"id": 5}, {"id": 6}]
    out = db.complete_finished_audit_runs()
    assert out == [5, 6]

  def test_get_audit_run_returns_with_per_node_progress(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"id": 5, "status": "completed"}
    cur.fetchall.return_value = [{"claimed_by": "n1", "units": 10}]
    out = db.get_audit_run(5)
    assert out is not None
    assert out["id"] == 5
    assert out["per_node_progress"] == [{"claimed_by": "n1", "units": 10}]

  def test_get_audit_run_returns_none_when_missing(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = None
    assert db.get_audit_run(5) is None

  def test_list_audit_runs(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"id": 2}, {"id": 1}]
    out = db.list_audit_runs(limit=10, offset=0)
    assert [r["id"] for r in out] == [2, 1]

  def test_try_acquire_audit_enumerate_lock_success(self):
    db, pool, conn, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"ok": True}
    out = db.try_acquire_audit_enumerate_lock()
    assert out is conn
    pool.putconn.assert_not_called()

  def test_try_acquire_audit_enumerate_lock_returns_none(self):
    db, pool, conn, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"ok": False}
    assert db.try_acquire_audit_enumerate_lock() is None
    pool.putconn.assert_called_once_with(conn)

  def test_try_acquire_audit_enumerate_lock_returns_conn_to_pool_on_error(self):
    db, pool, conn, cur = _make_db_with_mock_pool()
    cur.execute.side_effect = RuntimeError("db down")
    with pytest.raises(RuntimeError):
      db.try_acquire_audit_enumerate_lock()
    pool.putconn.assert_called_once_with(conn)

  def test_release_audit_enumerate_lock_no_op_for_none(self):
    db, _, _, _ = _make_db_with_mock_pool()
    db.release_audit_enumerate_lock(None)  # should NOT raise

  def test_release_audit_enumerate_lock_returns_to_pool(self):
    db, pool, _, _ = _make_db_with_mock_pool()
    fake_conn = MagicMock()
    db._pool_slots.acquire()  # the slot try_acquire_audit_enumerate_lock took
    db.release_audit_enumerate_lock(fake_conn)
    pool.putconn.assert_called_once_with(fake_conn)

  def test_release_audit_enumerate_lock_swallows_exception(self):
    db, pool, _, _ = _make_db_with_mock_pool()
    fake_conn = MagicMock()
    fake_conn.cursor.return_value.__enter__.side_effect = RuntimeError("boom")
    db._pool_slots.acquire()  # the slot try_acquire_audit_enumerate_lock took
    # Should NOT raise; the still-locked connection is closed, not pooled.
    db.release_audit_enumerate_lock(fake_conn)
    pool.putconn.assert_called_once_with(fake_conn, close=True)

  def test_upsert_finding_returns_id(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"id": 11}
    out = db.upsert_finding("ffprobe_failed", "/x.mp4", {"reason": "empty"}, audit_id=99)
    assert out == 11

  def test_get_findings_no_filters(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [{"id": 1, "path": "/a"}]
    out = db.get_findings()
    assert len(out) == 1
    sql = cur.execute.call_args[0][0]
    assert "WHERE" not in sql.split("ORDER BY")[0]  # no filter clause

  def test_get_findings_with_filters(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = []
    db.get_findings(status="open", kind="ffprobe_failed", path="/x", limit=10, offset=5)
    sql = cur.execute.call_args[0][0]
    assert "status = %s" in sql
    assert "kind = %s" in sql
    assert "path = %s" in sql

  def test_get_finding_returns_dict(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = {"id": 1, "kind": "ffprobe_failed"}
    finding = db.get_finding(1)
    assert finding is not None
    assert finding["id"] == 1

  def test_get_finding_returns_none_when_missing(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchone.return_value = None
    assert db.get_finding(1) is None

  def test_set_finding_status_open(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 1
    assert db.set_finding_status(5, "open") == 1
    sql = cur.execute.call_args[0][0]
    assert "acked_at" not in sql

  def test_set_finding_status_acked_includes_timestamp(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 1
    db.set_finding_status(5, "acked")
    sql = cur.execute.call_args[0][0]
    assert "acked_at" in sql

  def test_set_finding_status_resolved_includes_timestamp(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 1
    db.set_finding_status(5, "resolved")
    sql = cur.execute.call_args[0][0]
    assert "resolved_at" in sql

  def test_record_media_id_executes_upsert(self):
    db, _, _, cur = _make_db_with_mock_pool()
    db.record_media_id(99, "/x.mp4", "movie:tmdb:603")
    sql = cur.execute.call_args[0][0]
    assert "ON CONFLICT" in sql

  def test_find_duplicate_media_ids_returns_dict(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.fetchall.return_value = [
      {"media_id": "movie:tmdb:603", "paths": ["/a", "/b"]},
    ]
    out = db.find_duplicate_media_ids(99)
    assert out == {"movie:tmdb:603": ["/a", "/b"]}

  def test_purge_audit_media_ids_returns_rowcount(self):
    db, _, _, cur = _make_db_with_mock_pool()
    cur.rowcount = 5
    assert db.purge_audit_media_ids(99) == 5


class TestPGGetMetricsMocked:
  """Cover the get_metrics analytics method (lines 535-674)."""

  def _setup_metric_cursor(self, cur, wdef=True):
    """Sequence fetchone/fetchall to mimic the multi-query metrics call."""
    import datetime as _dt

    snap = {"pending": 5, "running": 2, "total": 100}
    kpi = {
      "completed": 80,
      "failed": 5,
      "cancelled": 1,
      "failure_rate_pct": 5.88,
      "avg_duration_seconds": 120.5,
      "p95_duration_seconds": 600.0,
      "avg_compression_pct": 35.5,
      "bytes_saved_total": 50_000_000,
      "bytes_grown_total": 1_000_000,
      "minutes_transcoded_total": 500.0,
    }
    cur.fetchone.side_effect = [snap, kpi]
    encoders_rows = [
      {"encoder_backend": "qsv", "count": 70, "bytes_saved": 45_000_000, "minutes": 480.0},
    ]
    failures_rows = [
      {"failure_category": "hardware", "count": 3},
    ]
    if wdef:
      ts_rows = [
        {
          "bucket": _dt.datetime(2026, 5, 5, 10, 0, 0, tzinfo=_dt.UTC),
          "completed": 10,
          "failed": 1,
        },
      ]
      node_rows = [
        {
          "node_id": "n1",
          "node_name": "master",
          "completed": 60,
          "failed": 3,
          "avg_duration_seconds": 100.0,
        },
      ]
      cur.fetchall.side_effect = [encoders_rows, failures_rows, ts_rows, node_rows]
    else:
      node_rows = [
        {
          "node_id": "n1",
          "node_name": "master",
          "completed": 60,
          "failed": 3,
          "avg_duration_seconds": None,
        }
      ]
      cur.fetchall.side_effect = [encoders_rows, failures_rows, node_rows]

  def test_get_metrics_24h_window(self):
    db, _, _, cur = _make_db_with_mock_pool()
    self._setup_metric_cursor(cur)
    out = db.get_metrics(window="24h")
    assert out["available"] is True
    assert out["window"] == "24h"
    assert out["kpis"]["completed"] == 80
    assert out["kpis"]["failed"] == 5
    assert out["kpis"]["throughput_per_hour"] is not None
    assert len(out["timeseries"]) == 1
    assert out["nodes"][0]["node_id"] == "n1"

  def test_get_metrics_7d_window(self):
    db, _, _, cur = _make_db_with_mock_pool()
    self._setup_metric_cursor(cur)
    out = db.get_metrics(window="7d")
    assert out["window"] == "7d"
    assert out["kpis"]["throughput_per_hour"] is not None

  def test_get_metrics_all_window_no_timeseries(self):
    db, _, _, cur = _make_db_with_mock_pool()
    self._setup_metric_cursor(cur, wdef=False)
    out = db.get_metrics(window="all")
    assert out["timeseries"] == []
    # throughput_per_hour is None for all-time (no fixed window length)
    assert out["kpis"]["throughput_per_hour"] is None

  def test_get_metrics_handles_null_kpi_fields(self):
    db, _, _, cur = _make_db_with_mock_pool()
    snap = {"pending": 0, "running": 0, "total": 0}
    kpi = {
      "completed": 0,
      "failed": 0,
      "cancelled": 0,
      "failure_rate_pct": None,
      "avg_duration_seconds": None,
      "p95_duration_seconds": None,
      "avg_compression_pct": None,
      "bytes_saved_total": None,
      "bytes_grown_total": None,
      "minutes_transcoded_total": None,
    }
    cur.fetchone.side_effect = [snap, kpi]
    cur.fetchall.side_effect = [[], [], [], []]
    out = db.get_metrics(window="24h")
    # All null fields stay null in the output, not coerced to 0.0
    assert out["kpis"]["failure_rate_pct"] is None
    assert out["kpis"]["avg_duration_seconds"] is None

  def test_get_metrics_handles_null_node_avg_duration(self):
    db, _, _, cur = _make_db_with_mock_pool()
    snap = {"pending": 0, "running": 0, "total": 0}
    kpi = {
      "completed": 0,
      "failed": 0,
      "cancelled": 0,
      "failure_rate_pct": None,
      "avg_duration_seconds": None,
      "p95_duration_seconds": None,
      "avg_compression_pct": None,
      "bytes_saved_total": None,
      "bytes_grown_total": None,
      "minutes_transcoded_total": None,
    }
    cur.fetchone.side_effect = [snap, kpi]
    cur.fetchall.side_effect = [
      [],  # encoders breakdown
      [],  # failures breakdown
      [],  # timeseries
      [
        {
          "node_id": "n1",
          "node_name": "master",
          "completed": 0,
          "failed": 0,
          "avg_duration_seconds": None,
        }
      ],
    ]
    out = db.get_metrics(window="24h")
    assert out["nodes"][0]["avg_duration_seconds"] is None


class TestConfigLockManagerMore:
  def test_get_active_jobs_returns_empty_for_unknown_config(self):
    from daemon import ConfigLockManager

    log = MagicMock()
    m = ConfigLockManager(max_per_config=2, logger=log)
    assert m.get_active_jobs("/never-locked.yml") == []

  def test_get_active_jobs_returns_dicts(self):
    from daemon import ConfigLockManager

    log = MagicMock()
    m = ConfigLockManager(max_per_config=2, logger=log)
    m.acquire("/c.yml", 1, "/path/to/file.mkv")
    out = m.get_active_jobs("/c.yml")
    assert out == [{"job_id": 1, "path": "/path/to/file.mkv"}]
    m.release("/c.yml", 1)


class TestConfigLogManagerMore:
  def test_get_all_log_files_returns_empty_when_dir_missing(self, tmp_path):
    from daemon import ConfigLogManager

    _log = MagicMock()
    m = ConfigLogManager(logs_dir=str(tmp_path / "missing"))
    assert m.get_all_log_files() == []

  def test_get_all_log_files_filters_non_logs(self, tmp_path):
    from daemon import ConfigLogManager

    _log = MagicMock()
    (tmp_path / "alpha.log").write_text("")
    (tmp_path / "notes.txt").write_text("")
    (tmp_path / "subdir").mkdir()
    m = ConfigLogManager(logs_dir=str(tmp_path))
    out = m.get_all_log_files()
    names = {e["name"] for e in out}
    assert "alpha" in names
    assert "notes" not in names


class TestPathConfigManagerLoadErrors:
  def test_load_config_propagates_other_exceptions(self, tmp_path):
    cfg = tmp_path / "broken.yml"
    cfg.write_text("not: valid: yaml:")
    pcm = PathConfigManager.__new__(PathConfigManager)
    pcm.log = MagicMock()
    pcm.path_rewrites = []
    pcm.default_config = str(cfg)
    pcm._config_file = str(cfg)
    pcm._loader = MagicMock()
    pcm._loader.load.side_effect = RuntimeError("unexpected")
    with pytest.raises(RuntimeError):
      pcm.load_config(str(cfg))
    pcm.log.exception.assert_called()

  def test_load_config_propagates_config_error(self, tmp_path):
    from resources.config_loader import ConfigError

    cfg = tmp_path / "bad.yml"
    cfg.write_text("daemon: invalid")
    pcm = PathConfigManager.__new__(PathConfigManager)
    pcm.log = MagicMock()
    pcm.path_rewrites = []
    pcm.default_config = str(cfg)
    pcm._config_file = str(cfg)
    pcm._loader = MagicMock()
    pcm._loader.load.side_effect = ConfigError("bad schema")
    with pytest.raises(ConfigError):
      pcm.load_config(str(cfg))
    pcm.log.error.assert_called()


class TestPostgreSQLTelemetryWrites:
  """Fake-cursor checks that the Postgres path mirrors SQLite telemetry writes."""

  def test_complete_job_writes_telemetry_columns(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.rowcount = 1
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    tel = {"source_video_codec": "hevc", "dest_video_width": 1920, "dest_hdr": "sdr", "not_a_column": "x"}
    assert db.complete_job(8, 10, 5, 90.0, "qsv", "h265qsv", telemetry=tel) is True
    sql, params = cur.execute.call_args[0]
    assert "source_video_codec = %s" in sql
    assert "dest_video_width = %s" in sql
    assert "dest_hdr = %s" in sql
    assert "not_a_column" not in sql
    assert sql.count("%s") == len(params)
    assert params.index("hevc") < params.index(8)
    assert 1920 in params and "sdr" in params

  def test_fail_job_writes_telemetry_columns(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"retry_count": 3, "max_retries": 3}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    assert db.fail_job(8, "boom", telemetry={"source_video_codec": "hevc"}, source_duration_seconds=90.0) is True
    sql, params = cur.execute.call_args[0]
    assert sql.startswith("UPDATE jobs SET source_video_codec = %s, source_duration_seconds = %s WHERE id = %s")
    assert params == ("hevc", 90.0, 8)

  def test_fail_job_without_telemetry_adds_no_extra_update(self):
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"retry_count": 3, "max_retries": 3}
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.fail_job(8, "boom")
    assert cur.execute.call_count == 2  # SELECT ... FOR UPDATE + terminal UPDATE
