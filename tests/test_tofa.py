"""Tests for autoprocess/tofa.py (Tofa scan hook)."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests

from autoprocess.tofa import triggerTofa

FILE = "/library/Media/Show/Season 01/Show - S01E01.mp4"


def _instance(**overrides):
  base = {
    "section": "main",
    "host": "tofa.local",
    "port": 33333,
    "ssl": False,
    "webroot": "",
    "webhook-secret": "shh",
    "path": "/library/Media",
    "ignore-certs": False,
    "path-mapping": {},
  }
  base.update(overrides)
  return base


def _settings(*instances):
  return SimpleNamespace(tofa_instances=list(instances))


def _response(status=202, body=None):
  r = MagicMock(status_code=status, text="")
  r.json.return_value = body if body is not None else {"queued": [FILE], "not_in_library": [], "ignored": []}
  return r


@patch("autoprocess._media_server.requests.post")
class TestTriggerTofa:
  def test_posts_file_path_with_secret_header(self, post):
    post.return_value = _response()
    log = MagicMock()
    triggerTofa(_settings(_instance()), FILE, log)
    assert post.call_args.args[0] == "http://tofa.local:33333/api/v1/hooks/scan"
    assert post.call_args.kwargs["json"] == {"path": FILE}
    assert post.call_args.kwargs["headers"] == {"X-Tofa-Webhook-Secret": "shh"}
    assert post.call_args.kwargs["verify"] is True
    log.warning.assert_not_called()

  def test_path_mapping_rewrites_file_path(self, post):
    post.return_value = _response()
    triggerTofa(_settings(_instance(**{"path-mapping": {"/library/Media": "/media"}})), FILE, MagicMock())
    assert post.call_args.kwargs["json"] == {"path": "/media/Show/Season 01/Show - S01E01.mp4"}

  def test_unmatched_prefix_is_skipped(self, post):
    triggerTofa(_settings(_instance(path="/other"), _instance(path="")), FILE, MagicMock())
    post.assert_not_called()

  def test_no_instances(self, post):
    triggerTofa(_settings(), FILE, MagicMock())
    post.assert_not_called()

  def test_one_post_per_server_when_routes_nest(self, post):
    post.return_value = _response()
    triggerTofa(_settings(_instance(path="/library/Media/Show"), _instance()), FILE, MagicMock())
    assert post.call_count == 1

  def test_not_in_library_warns(self, post):
    post.return_value = _response(body={"queued": [], "not_in_library": [FILE], "ignored": []})
    log = MagicMock()
    triggerTofa(_settings(_instance()), FILE, log)
    assert "not_in_library" in log.warning.call_args.args[0]

  def test_rejection_warns(self, post):
    post.return_value = _response(status=401, body={})
    log = MagicMock()
    triggerTofa(_settings(_instance()), FILE, log)
    assert "401" in log.warning.call_args.args[0]

  def test_connection_error_never_raises(self, post):
    post.side_effect = requests.ConnectionError("down")
    log = MagicMock()
    with patch("autoprocess._media_server.time.sleep"):
      triggerTofa(_settings(_instance()), FILE, log)
    log.exception.assert_called_once()
