"""Tests for resources/mediamanager.py - Sonarr/Radarr API helpers."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from resources.mediamanager import (
  REQUEST_TIMEOUT,
  _build_session,
  api_command,
  arr_request,
  build_api,
  downloaded_scan_via_arr,
  find_arr_instance,
  matching_arr_instances,
  rename_via_arr,
  rescan_via_arr,
  resolve_arr_media_id,
  wait_for_command,
)


class TestBuildApi:
  def test_http_url(self):
    settings = {"ssl": False, "host": "localhost", "port": 8989, "webroot": "", "apikey": "abc123"}
    url, headers = build_api(settings, "SMA-NG")
    assert url == "http://localhost:8989"
    assert headers["X-Api-Key"] == "abc123"
    assert headers["User-Agent"] == "SMA-NG"

  def test_https_url(self):
    settings = {"ssl": True, "host": "sonarr.local", "port": 443, "webroot": "/sonarr", "apikey": "key"}
    url, _ = build_api(settings, "SMA")
    assert url == "https://sonarr.local:443/sonarr"

  def test_webroot_included(self):
    settings = {"ssl": False, "host": "localhost", "port": 8989, "webroot": "/api-root", "apikey": "x"}
    url, _ = build_api(settings, "UA")
    assert url.endswith("/api-root")


class TestApiCommand:
  @patch("resources.mediamanager._SESSION.post")
  def test_posts_to_command_endpoint(self, mock_post):
    mock_post.return_value.json.return_value = {"id": 42, "status": "queued"}
    log = MagicMock()
    result = api_command("http://localhost:8989", {"X-Api-Key": "k"}, {"name": "RescanSeries"}, log)
    mock_post.assert_called_once_with("http://localhost:8989/api/v3/command", json={"name": "RescanSeries"}, headers={"X-Api-Key": "k"}, timeout=REQUEST_TIMEOUT)
    assert result["id"] == 42

  @patch("resources.mediamanager._SESSION.post")
  def test_unwraps_array_response(self, mock_post):
    mock_post.return_value.json.return_value = [{"id": 1, "status": "started"}]
    log = MagicMock()
    result = api_command("http://localhost:8989", {}, {}, log)
    assert result["id"] == 1

  @patch("resources.mediamanager._SESSION.post")
  def test_handles_non_indexable_response(self, mock_post):
    mock_post.return_value.json.return_value = {"id": 5, "status": "queued"}
    log = MagicMock()
    result = api_command("http://localhost:8989", {}, {}, log)
    assert result["id"] == 5


class TestWaitForCommand:
  @patch("resources.mediamanager.time.sleep")
  @patch("resources.mediamanager._SESSION.get")
  def test_returns_true_when_completed(self, mock_get, mock_sleep):
    mock_get.return_value.json.return_value = {"status": "completed"}
    log = MagicMock()
    assert wait_for_command("http://localhost:8989", {}, 42, log) is True
    mock_sleep.assert_not_called()

  @patch("resources.mediamanager.time.sleep")
  @patch("resources.mediamanager._SESSION.get")
  def test_returns_true_on_complete(self, mock_get, mock_sleep):
    mock_get.return_value.json.return_value = {"status": "complete"}
    log = MagicMock()
    assert wait_for_command("http://localhost:8989", {}, 42, log) is True

  @patch("resources.mediamanager.time.sleep")
  @patch("resources.mediamanager._SESSION.get")
  def test_polls_until_completed(self, mock_get, mock_sleep):
    mock_get.return_value.json.side_effect = [
      {"status": "started"},
      {"status": "started"},
      {"status": "completed"},
    ]
    log = MagicMock()
    assert wait_for_command("http://localhost:8989", {}, 42, log, delay=1) is True
    assert mock_sleep.call_count == 2

  @patch("resources.mediamanager.time.sleep")
  @patch("resources.mediamanager._SESSION.get")
  def test_backoff_doubles_up_to_max(self, mock_get, mock_sleep):
    mock_get.return_value.json.side_effect = [{"status": "started"}] * 5 + [{"status": "completed"}]
    wait_for_command("http://localhost:8989", {}, 42, MagicMock(), timeout=1000, delay=2, max_delay=10)
    assert [c.args[0] for c in mock_sleep.call_args_list] == [2, 4, 8, 10, 10]

  def _fake_clock(self):
    now = [0.0]
    return now, (lambda: now[0]), (lambda s: now.__setitem__(0, now[0] + s))

  @patch("resources.mediamanager._SESSION.get")
  def test_returns_false_on_timeout_and_logs_last_status(self, mock_get):
    now, clock, sleep = self._fake_clock()
    mock_get.return_value.json.return_value = {"status": "started"}
    log = MagicMock()
    with patch("resources.mediamanager.time.monotonic", clock), patch("resources.mediamanager.time.sleep", sleep):
      assert wait_for_command("http://localhost:8989", {}, 42, log, timeout=300) is False
    assert now[0] == 300
    assert "started" in log.warning.call_args.args[0]
    assert "300" in log.warning.call_args.args[0]

  @patch("resources.mediamanager._SESSION.get")
  def test_slow_command_completing_within_budget(self, mock_get):
    now, clock, sleep = self._fake_clock()
    mock_get.return_value.json.side_effect = lambda: {"status": "completed" if now[0] >= 120 else "started"}
    with patch("resources.mediamanager.time.monotonic", clock), patch("resources.mediamanager.time.sleep", sleep):
      assert wait_for_command("http://localhost:8989", {}, 42, MagicMock()) is True

  @pytest.mark.parametrize("state", ["failed", "aborted", "cancelled", "orphaned", "Failed"])
  @patch("resources.mediamanager.time.sleep")
  @patch("resources.mediamanager._SESSION.get")
  def test_terminal_state_stops_early_and_logs_status(self, mock_get, mock_sleep, state):
    mock_get.return_value.json.return_value = {"status": state}
    log = MagicMock()
    assert wait_for_command("http://localhost:8989", {}, 42, log) is False
    mock_sleep.assert_not_called()
    assert state.lower() in log.warning.call_args.args[0]

  @patch("resources.mediamanager.time.sleep")
  @patch("resources.mediamanager._SESSION.get")
  def test_http_error_on_poll_is_retried(self, mock_get, mock_sleep):
    ok = MagicMock()
    ok.json.return_value = {"status": "completed"}
    mock_get.side_effect = [requests.ConnectionError("boom"), ValueError("bad json"), ok]
    log = MagicMock()
    assert wait_for_command("http://localhost:8989", {}, 42, log) is True
    assert log.warning.call_count == 2

  @patch("resources.mediamanager._SESSION.get")
  def test_persistent_http_error_times_out_false(self, mock_get):
    now, clock, sleep = self._fake_clock()
    mock_get.side_effect = requests.ConnectionError("down")
    log = MagicMock()
    with patch("resources.mediamanager.time.monotonic", clock), patch("resources.mediamanager.time.sleep", sleep):
      assert wait_for_command("http://localhost:8989", {}, 42, log, timeout=60) is False
    assert "unknown" in log.warning.call_args.args[0]


def _make_response(data, status=200):
  mock = MagicMock()
  mock.json.return_value = data
  mock.status_code = status
  mock.ok = status < 400
  return mock


class TestArrRequest:
  """Failures are logged on one line and return None; nothing raises (SMANG-101)."""

  @pytest.mark.parametrize("status", [401, 404, 500])
  @patch("resources.mediamanager._SESSION.get")
  def test_http_error_status_logged_once_returns_none(self, mock_get, status):
    mock_get.return_value = _make_response({"message": "Unauthorized"}, status)
    log = MagicMock()
    assert arr_request("get", "http://h/api/v3/series", log, headers={}) is None
    msg = log.warning.call_args.args[0]
    assert "HTTP %d" % status in msg
    assert "\n" not in msg
    assert log.warning.call_count == 1

  @patch("resources.mediamanager._SESSION.get")
  def test_html_error_page_logged_without_exception(self, mock_get):
    resp = _make_response(None)
    resp.json.side_effect = ValueError("Expecting value")
    resp.text = "<html>\n<body>Bad gateway</body>\n</html>"
    mock_get.return_value = resp
    log = MagicMock()
    assert arr_request("get", "http://h/api/v3/series", log) is None
    msg = log.warning.call_args.args[0]
    assert "non-JSON" in msg and "\n" not in msg
    log.exception.assert_not_called()

  @patch("resources.mediamanager._SESSION.get")
  def test_connection_error_logs_class_name(self, mock_get):
    mock_get.side_effect = requests.ConnectionError("secret-host refused")
    log = MagicMock()
    assert arr_request("get", "http://h/api/v3/series", log) is None
    assert "ConnectionError" in log.warning.call_args.args[0]
    assert "secret-host" not in log.warning.call_args.args[0]

  @patch("resources.mediamanager._SESSION.get")
  def test_success_returns_json(self, mock_get):
    mock_get.return_value = _make_response([{"id": 1}])
    assert arr_request("get", "http://h/x", MagicMock()) == [{"id": 1}]
    assert mock_get.call_args.kwargs["timeout"] == REQUEST_TIMEOUT


class TestSessionRetryPolicy:
  def test_retries_gateway_errors_on_idempotent_methods_only(self):
    retry = _build_session().get_adapter("http://h").max_retries
    assert set(retry.status_forcelist) == {502, 503, 504}
    assert retry.allowed_methods is not None and "POST" not in retry.allowed_methods
    assert "GET" in retry.allowed_methods
    assert _build_session().get_adapter("https://h").max_retries.total == 2


class TestArrFailureNeverRaises:
  @pytest.mark.parametrize("status", [401, 404])
  @patch("resources.mediamanager._SESSION.post")
  def test_api_command_http_error_returns_none(self, mock_post, status):
    mock_post.return_value = _make_response({"message": "nope"}, status)
    assert api_command("http://h", {}, {"name": "X"}, MagicMock()) is None

  @pytest.mark.parametrize("status", [401, 404])
  @patch("resources.mediamanager._SESSION.get")
  @patch("resources.mediamanager._SESSION.post")
  def test_rescan_via_arr_http_error_returns_none(self, mock_post, mock_get, status):
    mock_get.return_value = _make_response([{"id": 3, "path": "/tv/Show"}])
    mock_post.return_value = _make_response({"message": "nope"}, status)
    log = MagicMock()
    assert rescan_via_arr("http://h", {}, "sonarr", "/tv/Show/e.mkv", log) is None
    log.exception.assert_not_called()

  @patch("resources.mediamanager._SESSION.post")
  def test_downloaded_scan_html_page_returns_none(self, mock_post):
    resp = _make_response(None)
    resp.json.side_effect = ValueError("html")
    mock_post.return_value = resp
    log = MagicMock()
    assert downloaded_scan_via_arr("http://h", {}, "radarr", "/m/f.mp4", log) is None
    log.exception.assert_not_called()

  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_rename_command_rejected_returns_none_without_keyerror(self, mock_get, mock_post):
    mock_get.side_effect = [
      _make_response({"series": {"id": 10}}),
      _make_response([{"id": 5, "path": "/m/a.mp4"}]),
    ]
    mock_post.return_value = _make_response({"message": "Unauthorized"}, 401)
    log = MagicMock()
    assert rename_via_arr("http://h", {}, "sonarr", "/m/a.mp4", log) is None
    log.exception.assert_not_called()

  @patch("resources.mediamanager._SESSION.get")
  def test_rename_file_list_404_returns_none(self, mock_get):
    mock_get.side_effect = [_make_response({"series": {"id": 10}}), _make_response({"message": "x"}, 404)]
    log = MagicMock()
    assert rename_via_arr("http://h", {}, "sonarr", "/m/a.mp4", log) is None
    log.exception.assert_not_called()

  @patch("resources.mediamanager.time.sleep")
  @patch("resources.mediamanager._SESSION.get")
  def test_wait_for_command_poll_http_error_is_retried(self, mock_get, mock_sleep):
    mock_get.side_effect = [_make_response({"message": "x"}, 503), _make_response({"status": "completed"})]
    assert wait_for_command("http://h", {}, 1, MagicMock()) is True


class TestRenameViaArr:
  @patch("resources.mediamanager.wait_for_command")
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_success(self, mock_get, mock_post, mock_wait):
    mock_get.side_effect = [
      _make_response({"series": {"id": 10, "title": "Show"}, "episodes": [{"episodeNumber": 1}]}),
      _make_response([{"id": 55, "path": "/tv/Show/S01E01.mp4"}]),
      _make_response({"id": 55, "path": "/tv/Show/Show - S01E01.mp4"}),
    ]
    mock_post.return_value = _make_response({"id": 99, "status": "queued"})
    mock_wait.return_value = True
    log = MagicMock()
    result = rename_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mp4", log)
    assert result == "/tv/Show/Show - S01E01.mp4"

  @patch("resources.mediamanager.wait_for_command")
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_no_series_found(self, mock_get, mock_post, mock_wait):
    mock_get.side_effect = [
      _make_response({"series": None}),
      _make_response([]),
    ]
    log = MagicMock()
    result = rename_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mp4", log)
    assert result is None

  @patch("resources.mediamanager.wait_for_command")
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_no_matching_file(self, mock_get, mock_post, mock_wait):
    mock_get.side_effect = [
      _make_response({"series": {"id": 10, "title": "Show"}, "episodes": [{"episodeNumber": 1}]}),
      _make_response([{"id": 55, "path": "/tv/Show/OtherEpisode.mp4"}]),
    ]
    log = MagicMock()
    result = rename_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mp4", log)
    assert result is None

  @patch("resources.mediamanager.wait_for_command")
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_command_fails(self, mock_get, mock_post, mock_wait):
    mock_get.side_effect = [
      _make_response({"series": {"id": 10, "title": "Show"}, "episodes": [{"episodeNumber": 1}]}),
      _make_response([{"id": 55, "path": "/tv/Show/S01E01.mp4"}]),
    ]
    mock_post.return_value = _make_response({"id": 99, "status": "queued"})
    mock_wait.return_value = False
    log = MagicMock()
    result = rename_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mp4", log)
    assert result is None

  @patch("resources.mediamanager.wait_for_command")
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_radarr_success(self, mock_get, mock_post, mock_wait):
    mock_get.side_effect = [
      _make_response({"movie": {"id": 20, "title": "Film"}}),
      _make_response([{"id": 77, "path": "/movies/Film.mp4"}]),
      _make_response({"id": 77, "path": "/movies/Film (2020).mp4"}),
    ]
    mock_post.return_value = _make_response({"id": 88, "status": "queued"})
    mock_wait.return_value = True
    log = MagicMock()
    result = rename_via_arr("http://localhost:8989", {}, "radarr", "/movies/Film.mp4", log)
    assert result == "/movies/Film (2020).mp4"

  @patch("resources.mediamanager.wait_for_command")
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_radarr_moviefile_as_dict(self, mock_get, mock_post, mock_wait):
    mock_get.side_effect = [
      _make_response({"movie": {"id": 20, "title": "Film"}}),
      _make_response({"id": 77, "path": "/movies/Film.mp4"}),
      _make_response({"id": 77, "path": "/movies/Film (2020).mp4"}),
    ]
    mock_post.return_value = _make_response({"id": 88, "status": "queued"})
    mock_wait.return_value = True
    log = MagicMock()
    result = rename_via_arr("http://localhost:8989", {}, "radarr", "/movies/Film.mp4", log)
    assert result == "/movies/Film (2020).mp4"

  @patch("resources.mediamanager._SESSION.get")
  def test_exception_returns_none(self, mock_get):
    mock_get.side_effect = Exception("network error")
    log = MagicMock()
    result = rename_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mp4", log)
    assert result is None

  @pytest.mark.parametrize(
    ("arr_type", "parse_body", "files_endpoint", "id_field", "media_id"),
    [
      ("sonarr", {"series": {"id": 10}}, "episodefile", "seriesId", 10),
      ("radarr", {"movie": {"id": 20}}, "moviefile", "movieId", 20),
    ],
  )
  @patch("resources.mediamanager.wait_for_command", return_value=True)
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_requests_per_arr_type(self, mock_get, mock_post, mock_wait, arr_type, parse_body, files_endpoint, id_field, media_id):
    mock_get.side_effect = [
      _make_response(parse_body),
      _make_response([{"id": 5, "path": "/m/a.mp4"}]),
      _make_response({"id": 5, "path": "/m/b.mp4"}),
    ]
    mock_post.return_value = _make_response({"id": 9})
    assert rename_via_arr("http://h", {"X": "1"}, arr_type, "/m/a.mp4", MagicMock()) == "/m/b.mp4"
    urls = [c.args[0] for c in mock_get.call_args_list]
    assert urls == ["http://h/api/v3/parse", "http://h/api/v3/" + files_endpoint, "http://h/api/v3/%s/5" % files_endpoint]
    assert mock_get.call_args_list[0].kwargs["params"] == {"title": "a.mp4"}
    assert mock_get.call_args_list[1].kwargs["params"] == {id_field: media_id}
    assert mock_post.call_args.kwargs["json"] == {"name": "RenameFiles", id_field: media_id, "files": [5]}

  @patch("resources.mediamanager.wait_for_command", return_value=True)
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_episodefile_as_dict(self, mock_get, mock_post, mock_wait):
    """Behaviour change (SMANG-32): a single-record dict is accepted for Sonarr too, as it was for Radarr."""
    mock_get.side_effect = [
      _make_response({"series": {"id": 10}}),
      _make_response({"id": 55, "path": "/tv/Show/S01E01.mp4"}),
      _make_response({"id": 55, "path": "/tv/Show/Show - S01E01.mp4"}),
    ]
    mock_post.return_value = _make_response({"id": 99})
    log = MagicMock()
    assert rename_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mp4", log) == "/tv/Show/Show - S01E01.mp4"
    log.exception.assert_not_called()


class TestRenameViaArrNumericTitle:
  """rename_via_arr must use the full id fallback chain, not the title parser alone (SMANG-98)."""

  @patch("resources.mediamanager.wait_for_command", return_value=True)
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_numeric_title_resolved_by_library_path(self, mock_get, mock_post, mock_wait):
    ep = "/tv/Blade Runner 2099 (2026)/Season 01/Blade Runner 2099 (2026) - S01E01.mp4"
    new = "/tv/Blade Runner 2099 (2026)/Season 01/Blade Runner 2099 - S01E01 - Hades.mp4"
    routes = {
      "/api/v3/parse": {"series": None, "episodes": []},
      "/api/v3/series": [{"id": 1, "path": "/tv/Blade Runner"}, {"id": 2116, "path": "/tv/Blade Runner 2099 (2026)"}],
      "/api/v3/episodefile/55": {"id": 55, "path": new},
      "/api/v3/episodefile": [{"id": 55, "path": ep}],
    }

    def _get(url, headers=None, params=None, timeout=None):
      for key, data in routes.items():
        if url.endswith(key):
          return _make_response(data)
      raise AssertionError(url)

    mock_get.side_effect = _get
    mock_post.return_value = _make_response({"id": 9})
    assert rename_via_arr("http://h", {}, "sonarr", ep, MagicMock()) == new
    assert mock_post.call_args.kwargs["json"] == {"name": "RenameFiles", "seriesId": 2116, "files": [55]}

  @patch("resources.mediamanager.wait_for_command", return_value=True)
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_external_id_passed_through(self, mock_get, mock_post, mock_wait):
    mock_get.side_effect = [
      _make_response([{"id": 2116}]),
      _make_response([{"id": 55, "path": "/tv/S/e.mp4"}]),
      _make_response({"id": 55, "path": "/tv/S/new.mp4"}),
    ]
    mock_post.return_value = _make_response({"id": 9})
    assert rename_via_arr("http://h", {}, "sonarr", "/tv/S/e.mp4", MagicMock(), tvdbid="424855") == "/tv/S/new.mp4"
    assert mock_get.call_args_list[0].kwargs["params"] == {"tvdbId": "424855"}


class TestRescanViaArr:
  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_issues_rescan_series(self, mock_get, mock_post):
    mock_get.return_value = _make_response({"series": {"id": 10, "title": "Show"}})
    mock_post.return_value = _make_response({"id": 99, "status": "queued"})
    log = MagicMock()
    cmd_id = rescan_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mkv", log)
    assert cmd_id == 99
    body = mock_post.call_args[1]["json"]
    assert body["name"] == "RescanSeries"
    assert body["seriesId"] == 10

  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_radarr_issues_rescan_movie(self, mock_get, mock_post):
    mock_get.return_value = _make_response({"movie": {"id": 42, "title": "Film"}})
    mock_post.return_value = _make_response({"id": 17, "status": "queued"})
    log = MagicMock()
    cmd_id = rescan_via_arr("http://localhost:7878", {}, "radarr", "/movies/Film/Film.mkv", log)
    assert cmd_id == 17
    body = mock_post.call_args[1]["json"]
    assert body["name"] == "RescanMovie"
    assert body["movieIds"] == [42]

  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_unmatched_series_returns_none(self, mock_get, mock_post):
    mock_get.return_value = _make_response({"series": None})
    log = MagicMock()
    assert rescan_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Unknown.mkv", log) is None
    mock_post.assert_not_called()

  @patch("resources.mediamanager._SESSION.get")
  def test_exception_returns_none(self, mock_get):
    mock_get.side_effect = Exception("network error")
    log = MagicMock()
    assert rescan_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mkv", log) is None


class TestDownloadedScanViaArr:
  @patch("resources.mediamanager._SESSION.post")
  def test_sonarr_issues_downloaded_episodes_scan(self, mock_post):
    mock_post.return_value = _make_response({"id": 123, "status": "queued"})
    log = MagicMock()
    cmd_id = downloaded_scan_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mp4", log)
    assert cmd_id == 123
    body = mock_post.call_args[1]["json"]
    assert body["name"] == "DownloadedEpisodesScan"
    assert body["path"] == "/tv/Show/S01E01.mp4"
    assert body["importMode"] == "Move"

  @patch("resources.mediamanager._SESSION.post")
  def test_radarr_issues_downloaded_movies_scan(self, mock_post):
    mock_post.return_value = _make_response({"id": 456, "status": "queued"})
    log = MagicMock()
    cmd_id = downloaded_scan_via_arr("http://localhost:7878", {}, "radarr", "/movies/Film/Film.mp4", log)
    assert cmd_id == 456
    body = mock_post.call_args[1]["json"]
    assert body["name"] == "DownloadedMoviesScan"
    assert body["path"] == "/movies/Film/Film.mp4"
    assert body["importMode"] == "Move"

  @patch("resources.mediamanager._SESSION.post")
  def test_exception_returns_none(self, mock_post):
    mock_post.side_effect = Exception("network error")
    log = MagicMock()
    assert downloaded_scan_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mp4", log) is None


class TestFindArrInstance:
  """One lookup for every Sonarr/Radarr path match (manual, rename, naming)."""

  @staticmethod
  def _settings(sonarr=None, radarr=None):
    s = MagicMock()
    s.sonarr_instances = sonarr or []
    s.radarr_instances = radarr or []
    return s

  def test_no_instances(self):
    assert find_arr_instance("/media/TV/Show/e.mkv", self._settings()) == (None, None)

  def test_sonarr_and_radarr_prefix_match(self):
    tv = {"path": "/media/TV", "apikey": "a"}
    mv = {"path": "/media/Movies", "apikey": "b"}
    s = self._settings(sonarr=[tv], radarr=[mv])
    assert find_arr_instance("/media/TV/Show/e.mkv", s) == (tv, "sonarr")
    assert find_arr_instance("/media/Movies/F/f.mkv", s) == (mv, "radarr")

  def test_separator_aware(self):
    s = self._settings(sonarr=[{"path": "/media/TV", "apikey": "a"}])
    assert find_arr_instance("/media/TV-Anime/S/e.mkv", s) == (None, None)

  def test_longest_prefix_wins_across_kinds(self):
    broad = {"path": "/media", "apikey": "a"}
    narrow = {"path": "/media/Movies", "apikey": "b"}
    s = self._settings(sonarr=[broad], radarr=[narrow])
    assert find_arr_instance("/media/Movies/F/f.mkv", s) == (narrow, "radarr")

  def test_longest_prefix_wins_within_kind_regardless_of_order(self):
    broad = {"path": "/media/TV", "apikey": "a"}
    narrow = {"path": "/media/TV/Kids", "apikey": "b"}
    s = self._settings(sonarr=[broad, narrow])
    assert find_arr_instance("/media/TV/Kids/S/e.mkv", s) == (narrow, "sonarr")

  def test_equal_length_tie_prefers_sonarr(self):
    tv = {"path": "/media", "apikey": "a"}
    mv = {"path": "/media", "apikey": "b"}
    s = self._settings(sonarr=[tv], radarr=[mv])
    assert find_arr_instance("/media/x/e.mkv", s) == (tv, "sonarr")

  def test_paths_are_normalised(self):
    tv = {"path": "/media/TV/", "apikey": "a"}
    s = self._settings(sonarr=[tv])
    assert find_arr_instance("/media//TV/./Show/e.mkv", s) == (tv, "sonarr")

  def test_instances_without_path_or_apikey_are_skipped(self):
    s = self._settings(sonarr=[{"path": "", "apikey": "a"}, {"path": "/media/TV"}])
    assert find_arr_instance("/media/TV/S/e.mkv", s) == (None, None)

  def test_kinds_filter(self):
    s = self._settings(sonarr=[{"path": "/media", "apikey": "a"}])
    assert find_arr_instance("/media/F/f.mkv", s, kinds=("radarr",)) == (None, None)

  def test_matching_arr_instances_lists_all_matches_longest_first(self):
    broad = {"path": "/media", "apikey": "a"}
    narrow = {"path": "/media/TV", "apikey": "b"}
    other = {"path": "/other", "apikey": "c"}
    s = self._settings(sonarr=[broad, other, narrow])
    assert matching_arr_instances("/media/TV/S/e.mkv", s) == [(narrow, "sonarr"), (broad, "sonarr")]

  def test_settings_without_instance_lists(self):
    assert find_arr_instance("/media/TV/e.mkv", object()) == (None, None)


class TestRescanViaArrLookup:
  """Series/movie resolution must not depend on Sonarr/Radarr parsing the basename.

  Sonarr parses "Blade Runner 2099 (2026) - S01E01" with year 2099 and no series,
  so the id passed by the trigger (TVDB/TMDB) or the library path must win.
  """

  @staticmethod
  def _get_by_url(routes):
    def _get(url, headers=None, params=None, timeout=None):
      for key, data in routes.items():
        if url.endswith(key):
          return _make_response(data)
      raise AssertionError("unexpected GET %s %s" % (url, params))

    return _get

  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_resolves_series_by_tvdbid_before_parse(self, mock_get, mock_post):
    mock_get.side_effect = self._get_by_url({"/api/v3/series": [{"id": 2116, "tvdbId": 424855, "path": "/tv/Blade Runner 2099 (2026)"}]})
    mock_post.return_value = _make_response({"id": 5, "status": "queued"})
    log = MagicMock()
    cmd_id = rescan_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Blade Runner 2099 (2026)/Season 01/Blade Runner 2099 (2026) - S01E01 - Hades.mp4", log, tvdbid="424855")
    assert cmd_id == 5
    assert mock_post.call_args[1]["json"] == {"name": "RescanSeries", "seriesId": 2116}
    series_call = mock_get.call_args_list[0]
    assert series_call.args[0].endswith("/api/v3/series")
    assert series_call.kwargs["params"] == {"tvdbId": "424855"}
    assert not any(c.args[0].endswith("/api/v3/parse") for c in mock_get.call_args_list)

  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_falls_back_to_series_path_when_parse_fails(self, mock_get, mock_post):
    mock_get.side_effect = self._get_by_url(
      {
        "/api/v3/parse": {"series": None, "episodes": []},
        "/api/v3/series": [
          {"id": 1, "path": "/tv/Blade Runner"},
          {"id": 2116, "path": "/tv/Blade Runner 2099 (2026)"},
        ],
      }
    )
    mock_post.return_value = _make_response({"id": 6, "status": "queued"})
    log = MagicMock()
    cmd_id = rescan_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Blade Runner 2099 (2026)/Season 01/ep.mp4", log)
    assert cmd_id == 6
    assert mock_post.call_args[1]["json"] == {"name": "RescanSeries", "seriesId": 2116}

  @patch("resources.mediamanager._SESSION.get")
  def test_path_fallback_applies_path_mapping(self, mock_get):
    """SMANG-127: container path differs from the arr path; mapped path resolves the series."""
    mock_get.side_effect = self._get_by_url({"/api/v3/parse": {"series": None}, "/api/v3/series": [{"id": 2116, "path": "/data/tv/Show X"}]})
    ep = "/media/tv/Show X/Season 01/ep.mp4"
    assert resolve_arr_media_id("http://h", {}, "sonarr", ep, MagicMock()) is None
    assert resolve_arr_media_id("http://h", {}, "sonarr", ep, MagicMock(), path_mapping={"/media/tv": "/data/tv"}) == 2116

  @patch("resources.mediamanager._SESSION.get")
  def test_path_fallback_unmapped_path_still_works_with_mapping(self, mock_get):
    mock_get.side_effect = self._get_by_url({"/api/v3/parse": {"series": None}, "/api/v3/series": [{"id": 7, "path": "/tv/Show"}]})
    assert resolve_arr_media_id("http://h", {}, "sonarr", "/tv/Show/S01/ep.mp4", MagicMock(), path_mapping={"/media/tv": "/data/tv"}) == 7

  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_unknown_tvdbid_falls_back_to_parse(self, mock_get, mock_post):
    mock_get.side_effect = self._get_by_url({"/api/v3/series": [], "/api/v3/parse": {"series": {"id": 10}}})
    mock_post.return_value = _make_response({"id": 7, "status": "queued"})
    log = MagicMock()
    assert rescan_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mp4", log, tvdbid="1") == 7
    assert mock_post.call_args[1]["json"]["seriesId"] == 10

  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_sonarr_no_match_anywhere_returns_none(self, mock_get, mock_post):
    mock_get.side_effect = self._get_by_url({"/api/v3/parse": {"series": None}, "/api/v3/series": [{"id": 1, "path": "/tv/Other"}]})
    log = MagicMock()
    assert rescan_via_arr("http://localhost:8989", {}, "sonarr", "/tv/Show/S01E01.mp4", log) is None
    mock_post.assert_not_called()
    assert "could not resolve series" in log.warning.call_args[0][0]

  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_radarr_resolves_movie_by_tmdbid_before_parse(self, mock_get, mock_post):
    mock_get.side_effect = self._get_by_url({"/api/v3/movie": [{"id": 42, "tmdbId": 335984, "path": "/movies/Film (2017)"}]})
    mock_post.return_value = _make_response({"id": 8, "status": "queued"})
    log = MagicMock()
    cmd_id = rescan_via_arr("http://localhost:7878", {}, "radarr", "/movies/Film (2017)/Film.mp4", log, tmdbid=335984)
    assert cmd_id == 8
    assert mock_post.call_args[1]["json"] == {"name": "RescanMovie", "movieId": 42, "movieIds": [42]}
    assert mock_get.call_args_list[0].kwargs["params"] == {"tmdbId": 335984}
    assert not any(c.args[0].endswith("/api/v3/parse") for c in mock_get.call_args_list)

  @patch("resources.mediamanager._SESSION.post")
  @patch("resources.mediamanager._SESSION.get")
  def test_radarr_falls_back_to_movie_path_when_parse_fails(self, mock_get, mock_post):
    mock_get.side_effect = self._get_by_url({"/api/v3/parse": {"movie": None}, "/api/v3/movie": [{"id": 42, "path": "/movies/Film (2017)"}]})
    mock_post.return_value = _make_response({"id": 9, "status": "queued"})
    log = MagicMock()
    assert rescan_via_arr("http://localhost:7878", {}, "radarr", "/movies/Film (2017)/Film.mp4", log) == 9
    assert mock_post.call_args[1]["json"]["movieIds"] == [42]
