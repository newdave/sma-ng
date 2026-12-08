from unittest.mock import MagicMock, patch

import pytest

from resources.daemon import handler as handler_mod


@pytest.fixture(autouse=True)
def _clear_arr_cache():
  handler_mod._arr_tag_cache.clear()
  yield
  handler_mod._arr_tag_cache.clear()


def _resp(payload):
  r = MagicMock()
  r.raise_for_status.return_value = None
  r.json.return_value = payload
  return r


def test_arr_tag_labels_cached_within_ttl():
  with patch.object(handler_mod.requests, "get", return_value=_resp([{"id": 1, "label": "sma-profile-lq"}])) as get:
    assert handler_mod._arr_tag_labels("http://s", "k") == {1: "sma-profile-lq"}
    assert handler_mod._arr_tag_labels("http://s", "k") == {1: "sma-profile-lq"}
  assert get.call_count == 1


def test_arr_tag_labels_refetched_after_ttl():
  with patch.object(handler_mod.requests, "get", return_value=_resp([])) as get, patch.object(handler_mod.time, "monotonic") as mono:
    mono.return_value = 100.0
    handler_mod._arr_tag_labels("http://s", "k")
    mono.return_value = 100.0 + handler_mod._ARR_TAG_TTL_SECONDS + 1
    handler_mod._arr_tag_labels("http://s", "k")
  assert get.call_count == 2


def test_arr_tag_labels_failure_cached_briefly():
  with patch.object(handler_mod.requests, "get", side_effect=OSError("down")) as get:
    assert handler_mod._arr_tag_labels("http://s", "k") is None
    assert handler_mod._arr_tag_labels("http://s", "k") is None
  assert get.call_count == 1


def test_server_cancel_jobs_is_one_db_call_and_stops_running_processes():
  from resources.daemon.server import DaemonServer

  server = DaemonServer.__new__(DaemonServer)
  server.job_db = MagicMock()
  server.job_db.cancel_jobs.return_value = [1, 2]
  server._job_processes = {2: object(), 3: object()}
  stopped = []
  server._stop_job_process = lambda jid: stopped.append(jid) or jid in server._job_processes
  assert server.cancel_jobs([1, 2, 3, 4]) == [1, 2, 3]
  server.job_db.cancel_jobs.assert_called_once_with([1, 2, 3, 4])
  server.job_db.cancel_job.assert_not_called()
  assert stopped == [1, 2, 3, 4]


def test_read_capped_refuses_paths_outside_root(tmp_path):
  from resources.daemon.handler import WebhookHandler

  root = tmp_path / "logs"
  root.mkdir()
  (root / "a.log").write_text("x\n")
  outside = tmp_path / "secret.log"
  outside.write_text("s\n")
  (root / "link.log").symlink_to(outside)
  read = WebhookHandler._read_capped
  assert read(str(root / "a.log"), 0, 100, str(root)) == (["x"], 2)
  assert read(str(root / ".." / "secret.log"), 0, 100, str(root)) == ([], 0)
  assert read(str(outside), 0, 100, str(root)) == ([], 0)
  assert read(str(root / "link.log"), 0, 100, str(root)) == ([], 0)
