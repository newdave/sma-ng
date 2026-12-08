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
