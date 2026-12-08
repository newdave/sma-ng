"""Tests for autoprocess/autoscan.py."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests

from autoprocess.autoscan import _apply_path_mapping, forwardArrWebhook, triggerAutoscan


def _instance(**overrides):
  base = {
    "section": "main",
    "host": "autoscan.local",
    "port": 3030,
    "ssl": False,
    "webroot": "",
    "username": "",
    "password": "",
    "path": "/library/Media",
    "ignore-certs": False,
    "path-mapping": {},
  }
  base.update(overrides)
  return base


def _settings(*instances):
  return SimpleNamespace(autoscan_instances=list(instances))


class TestApplyPathMapping:
  def test_no_mapping_returns_input(self):
    assert _apply_path_mapping("/a/b/c", {}) == "/a/b/c"

  def test_longest_prefix_wins(self):
    mapping = {"/a": "/X", "/a/b": "/Y"}
    assert _apply_path_mapping("/a/b/c", mapping) == "/Y/c"

  def test_no_match_returns_input(self):
    assert _apply_path_mapping("/q/r", {"/a": "/X"}) == "/q/r"


class TestTriggerAutoscan:
  @patch("autoprocess._media_server.requests.post")
  def test_no_instances_no_request(self, mock_post):
    triggerAutoscan(_settings(), "/library/Media/Show/file.mp4", MagicMock())
    mock_post.assert_not_called()

  @patch("autoprocess._media_server.requests.post")
  def test_path_gate_skips_non_matching(self, mock_post):
    triggerAutoscan(
      _settings(_instance(path="/library/Media")),
      "/different/dir/file.mp4",
      MagicMock(),
    )
    mock_post.assert_not_called()

  @patch("autoprocess._media_server.requests.post")
  def test_basic_post_to_triggers_manual(self, mock_post):
    mock_post.return_value = MagicMock(status_code=200, text="ok")
    triggerAutoscan(
      _settings(_instance()),
      "/library/Media/Show/file.mp4",
      MagicMock(),
    )
    args, kwargs = mock_post.call_args
    assert args[0] == "http://autoscan.local:3030/triggers/manual"
    assert kwargs["params"] == {"dir": "/library/Media/Show"}
    assert kwargs["auth"] is None
    assert kwargs["verify"] is True
    assert kwargs["timeout"] == 10

  @patch("autoprocess._media_server.requests.post")
  def test_basic_auth_when_creds_set(self, mock_post):
    mock_post.return_value = MagicMock(status_code=200, text="ok")
    triggerAutoscan(
      _settings(_instance(username="u", password="p")),
      "/library/Media/Show/file.mp4",
      MagicMock(),
    )
    auth = mock_post.call_args[1]["auth"]
    assert auth is not None
    assert (auth.username, auth.password) == ("u", "p")

  @patch("autoprocess._media_server.requests.post")
  def test_no_auth_when_only_username(self, mock_post):
    mock_post.return_value = MagicMock(status_code=200, text="ok")
    triggerAutoscan(
      _settings(_instance(username="u")),
      "/library/Media/Show/file.mp4",
      MagicMock(),
    )
    assert mock_post.call_args[1]["auth"] is None

  @patch("autoprocess._media_server.requests.post")
  def test_ignore_certs_disables_verify(self, mock_post):
    mock_post.return_value = MagicMock(status_code=200, text="ok")
    triggerAutoscan(
      _settings(_instance(ssl=True, **{"ignore-certs": True})),
      "/library/Media/Show/file.mp4",
      MagicMock(),
    )
    assert mock_post.call_args[1]["verify"] is False

  @patch("autoprocess._media_server.requests.post")
  def test_path_mapping_rewrites_dir(self, mock_post):
    mock_post.return_value = MagicMock(status_code=200, text="ok")
    triggerAutoscan(
      _settings(_instance(**{"path-mapping": {"/library/Media": "/data/Media"}})),
      "/library/Media/Show/file.mp4",
      MagicMock(),
    )
    assert mock_post.call_args[1]["params"]["dir"] == "/data/Media/Show"

  @patch("autoprocess._media_server.requests.post")
  def test_one_failure_does_not_block_others(self, mock_post):
    good = MagicMock(status_code=200, text="ok")
    mock_post.side_effect = [Exception("boom"), good]
    triggerAutoscan(
      _settings(
        _instance(host="a.local"),
        _instance(host="b.local", section="other"),
      ),
      "/library/Media/Show/file.mp4",
      MagicMock(),
    )
    assert mock_post.call_count == 2

  @patch("autoprocess._media_server.requests.post")
  def test_https_uses_https_scheme(self, mock_post):
    mock_post.return_value = MagicMock(status_code=200, text="ok")
    triggerAutoscan(
      _settings(_instance(ssl=True, port=443, webroot="/api")),
      "/library/Media/Show/file.mp4",
      MagicMock(),
    )
    assert mock_post.call_args[0][0] == "https://autoscan.local:443/api/triggers/manual"

  @patch("autoprocess._media_server.requests.post")
  def test_non_2xx_logs_warning_does_not_raise(self, mock_post):
    mock_post.return_value = MagicMock(status_code=401, text="unauthorized")
    log = MagicMock()
    triggerAutoscan(_settings(_instance()), "/library/Media/Show/file.mp4", log)
    log.warning.assert_called()


class TestRefreshResilience:
  """SMANG-103: one-line error bodies and a single retry on 5xx / connection errors."""

  @patch("autoprocess._media_server.time.sleep")
  @patch("autoprocess._media_server.requests.post")
  def test_multiline_html_body_logged_on_one_line(self, mock_post, _sleep):
    mock_post.return_value = MagicMock(status_code=401, text="<html>\n<body>\n  nope\n</body>\n</html>")
    log = MagicMock()
    triggerAutoscan(_settings(_instance()), "/library/Media/Show/file.mp4", log)
    msg = log.warning.call_args.args[0]
    assert "\n" not in msg
    assert "<html> <body> nope </body> </html>" in msg

  @patch("autoprocess._media_server.time.sleep")
  @patch("autoprocess._media_server.requests.post")
  def test_503_is_retried_once(self, mock_post, mock_sleep):
    mock_post.side_effect = [MagicMock(status_code=503, text="busy"), MagicMock(status_code=200, text="ok")]
    log = MagicMock()
    triggerAutoscan(_settings(_instance()), "/library/Media/Show/file.mp4", log)
    assert mock_post.call_count == 2
    mock_sleep.assert_called_once()
    log.warning.assert_not_called()

  @patch("autoprocess._media_server.time.sleep")
  @patch("autoprocess._media_server.requests.post")
  def test_persistent_5xx_retried_only_once(self, mock_post, _sleep):
    mock_post.return_value = MagicMock(status_code=502, text="bad\ngateway")
    log = MagicMock()
    triggerAutoscan(_settings(_instance()), "/library/Media/Show/file.mp4", log)
    assert mock_post.call_count == 2
    assert "bad gateway" in log.warning.call_args.args[0]

  @patch("autoprocess._media_server.time.sleep")
  @patch("autoprocess._media_server.requests.post")
  def test_connection_error_retried_once(self, mock_post, _sleep):
    mock_post.side_effect = [requests.ConnectionError("x"), MagicMock(status_code=200, text="")]
    triggerAutoscan(_settings(_instance()), "/library/Media/Show/file.mp4", MagicMock())
    assert mock_post.call_count == 2

  @patch("autoprocess._media_server.time.sleep")
  @patch("autoprocess._media_server.requests.post")
  def test_forward_webhook_retries_503_and_logs_one_line(self, mock_post, _sleep):
    mock_post.side_effect = [MagicMock(status_code=503, text="a\nb"), MagicMock(status_code=500, text="x\ny")]
    log = MagicMock()
    assert forwardArrWebhook("a", {"url": "http://as:3030"}, "sonarr", {"eventType": "Download"}, log) == 500
    assert mock_post.call_count == 2
    assert "\n" not in log.warning.call_args.args[0]


class TestForwardArrWebhook:
  def _instance(self, **overrides):
    base = {"url": "http://autoscan.local:3030/", "username": "", "password": "", "ignore-certs": False}
    base.update(overrides)
    return base

  @patch("autoprocess._media_server.requests.post")
  def test_posts_raw_payload_to_native_trigger(self, mock_post):
    mock_post.return_value = MagicMock(status_code=200)
    payload = {"eventType": "EpisodeFileDelete", "series": {"path": "/tv/Show"}}
    status = forwardArrWebhook("main", self._instance(), "sonarr", payload)
    assert status == 200
    args, kwargs = mock_post.call_args
    assert args[0] == "http://autoscan.local:3030/triggers/sonarr"
    assert kwargs["json"] is payload
    assert kwargs["auth"] is None
    assert kwargs["verify"] is True

  @patch("autoprocess._media_server.requests.post")
  def test_basic_auth_and_ignore_certs(self, mock_post):
    mock_post.return_value = MagicMock(status_code=200)
    forwardArrWebhook("main", self._instance(username="u", password="p", **{"ignore-certs": True}), "radarr", {"eventType": "MovieDelete"})
    _, kwargs = mock_post.call_args
    assert kwargs["auth"] is not None
    assert kwargs["verify"] is False
    assert mock_post.call_args[0][0].endswith("/triggers/radarr")

  @patch("autoprocess._media_server.requests.post")
  def test_non_2xx_returns_status(self, mock_post):
    mock_post.return_value = MagicMock(status_code=401, text="nope")
    assert forwardArrWebhook("main", self._instance(), "sonarr", {"eventType": "Rename"}) == 401

  @patch("autoprocess._media_server.requests.post", side_effect=RuntimeError("down"))
  def test_request_failure_returns_none(self, _mock_post):
    assert forwardArrWebhook("main", self._instance(), "sonarr", {"eventType": "Rename"}) is None

  @patch("autoprocess._media_server.requests.post")
  def test_missing_url_skips_request(self, mock_post):
    assert forwardArrWebhook("main", self._instance(url=""), "sonarr", {}) is None
    mock_post.assert_not_called()

  @patch("autoprocess._media_server.requests.post")
  def test_custom_trigger_name(self, mock_post):
    mock_post.return_value = MagicMock(status_code=200)
    forwardArrWebhook("main", self._instance(**{"sonarr-trigger": "sonarr-1080p"}), "sonarr", {"eventType": "Rename"})
    assert mock_post.call_args[0][0] == "http://autoscan.local:3030/triggers/sonarr-1080p"
