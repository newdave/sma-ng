"""POST /jobs, GET /jobs/{id}/output, GET /paths and kind-aware job responses."""

import json

import pytest

from tests.test_handler import _get_response_body, _get_response_bytes, _make_handler, _make_server


def _post(server, payload, headers=None):
  body = json.dumps(payload).encode() if not isinstance(payload, bytes) else payload
  hdrs = {"Content-Type": "application/json", "Content-Length": str(len(body)), "X-API-Key": "k"}
  hdrs.update(headers or {})
  h = _make_handler("POST", "/jobs", body=body, headers=hdrs, server=server)
  h.do_POST()
  return h


def _get(server, path, headers=None):
  hdrs = {"X-API-Key": "k"}
  hdrs.update(headers or {})
  h = _make_handler("GET", path, headers=hdrs, server=server)
  h.do_GET()
  return h


@pytest.fixture
def server():
  return _make_server(api_key="k")


class TestPostJobs:
  @pytest.mark.parametrize("kind", ["convert", "preview"])
  def test_profile_lookup_error_returns_500_without_queueing(self, server, tmp_path, kind):
    media = tmp_path / "a.mkv"
    media.write_text("x")
    server.path_config_manager.get_profile_for_path.side_effect = RuntimeError("routing broke")
    h = _post(server, {"kind": kind, "path": str(media)})
    assert h._response_code == 500
    assert _get_response_body(h) == {"error": "Internal error"}
    server.job_db.add_job.assert_not_called()
    server.logger.error.assert_called_once_with("Job submit failed: %s", "RuntimeError")
    server.logger.exception.assert_not_called()

  def test_bad_request_keeps_its_status(self, server):
    h = _post(server, b"x" * 10, headers={"Content-Length": str(10 * 1024 * 1024)})
    assert h._response_code == 413
    server.logger.error.assert_not_called()

  def test_repair_queued(self, server, tmp_path):
    server.job_db.add_job.return_value = 12
    h = _post(server, {"kind": "repair", "path": str(tmp_path), "args": ["-n"]})
    assert h._response_code == 202
    body = _get_response_body(h)
    assert body["status"] == "queued" and body["job_id"] == 12 and body["kind"] == "repair"
    args, kwargs = server.job_db.add_job.call_args
    assert args == (str(tmp_path), "/config/sma-ng.yml", ["-n"])
    assert kwargs["kind"] == "repair" and kwargs["priority"] == 0 and kwargs["request_source"] == "cli"
    server.notify_workers.assert_called_once()

  def test_default_args_and_same_extension_skip_not_applied(self, server, tmp_path):
    server.path_config_manager.get_args_for_path.return_value = ["--tv"]
    server.path_config_manager.should_skip_same_extension.return_value = True
    media = tmp_path / "a.mp4"
    media.write_text("x")
    h = _post(server, {"kind": "rename", "path": str(media)})
    assert h._response_code == 202
    assert server.job_db.add_job.call_args.args[2] == []

  def test_preview_priority_and_profile(self, server, tmp_path):
    media = tmp_path / "a.mkv"
    media.write_text("x")
    server.path_config_manager.get_profile_for_path.return_value = "rq"
    h = _post(server, {"kind": "preview", "path": str(media)})
    assert h._response_code == 202
    args, kwargs = server.job_db.add_job.call_args
    assert args[2] == ["--profile", "rq"] and kwargs["priority"] == 100 and kwargs["request_profile"] == "rq"

  def test_explicit_priority_and_profile(self, server, tmp_path):
    h = _post(server, {"kind": "audit", "path": str(tmp_path), "profile": "hq", "priority": 5})
    assert h._response_code == 202
    args, kwargs = server.job_db.add_job.call_args
    assert args[2] == [] and kwargs["priority"] == 5 and kwargs["request_profile"] == "hq"

  @pytest.mark.parametrize("kind", ["convert", "audit"])
  def test_unknown_profile_is_rejected(self, server, tmp_path, kind):
    h = _post(server, {"kind": kind, "path": str(tmp_path), "profile": "x" * 200})
    assert h._response_code == 400
    assert _get_response_body(h)["profiles"] == ["hq", "lq", "rq"]
    server.job_db.add_job.assert_not_called()

  def test_profile_rejected_when_none_configured(self, server, tmp_path):
    # apply_profile would raise "Unknown profile" for this job too.
    server.path_config_manager.known_profiles.return_value = set()
    h = _post(server, {"kind": "audit", "path": str(tmp_path), "profile": "hq"})
    assert h._response_code == 400

  def test_profile_not_checked_before_config_is_loaded(self, server, tmp_path):
    server.path_config_manager.known_profiles.return_value = None
    h = _post(server, {"kind": "audit", "path": str(tmp_path), "profile": "hq"})
    assert h._response_code == 202


class TestKnownProfiles:
  """known_profiles() follows ConfigLoader.apply_profile: exact names under profiles:."""

  def _pcm(self, tmp_path, profiles):
    from ruamel.yaml import YAML

    from resources.daemon.config import PathConfigManager

    cfg = tmp_path / "sma-ng.yml"
    data = {"daemon": {}} if profiles is None else {"daemon": {}, "profiles": profiles}
    with open(cfg, "w") as f:
      YAML().dump(data, f)
    return PathConfigManager(str(cfg))

  def test_names_match_apply_profile(self, tmp_path):
    from resources.config_loader import ConfigError, ConfigLoader

    pcm = self._pcm(tmp_path, {"hq": {"video": {"crf": 20}}, "lq": {}})
    assert pcm.known_profiles() == {"hq", "lq"}
    loader = ConfigLoader()
    for name in pcm.known_profiles():
      loader.apply_profile(pcm._cfg, name)
    with pytest.raises(ConfigError):
      loader.apply_profile(pcm._cfg, "missing")

  def test_no_profiles_section_is_empty(self, tmp_path):
    assert self._pcm(tmp_path, None).known_profiles() == set()

  def test_unloaded_config_returns_none(self, tmp_path):
    pcm = self._pcm(tmp_path, None)
    pcm._cfg = None
    assert pcm.known_profiles() is None

  def test_duplicate(self, server, tmp_path):
    server.job_db.add_job.return_value = None
    server.job_db.find_active_job.return_value = {"id": 4}
    h = _post(server, {"kind": "repair", "path": str(tmp_path)})
    assert h._response_code == 200
    assert _get_response_body(h) == {"status": "duplicate", "job_id": 4, "kind": "repair", "path": str(tmp_path)}
    assert server.job_db.find_active_job.call_args.kwargs == {"kind": "repair"}

  def test_requires_auth(self, server, tmp_path):
    h = _post(server, {"kind": "repair", "path": str(tmp_path)}, headers={"X-API-Key": "wrong"})
    assert h._response_code == 401
    server.job_db.add_job.assert_not_called()

  @pytest.mark.parametrize(
    "payload,match",
    [
      ({"kind": "transcode", "path": "/"}, "Unknown job kind"),
      ({"kind": "repair", "path": "/", "args": ["-c", "/etc/x"]}, "-c is set by the daemon"),
      ({"kind": "repair", "path": "/definitely/missing"}, "Path does not exist"),
      ({"kind": "repair"}, "No path provided"),
      ({"kind": 3, "path": "/"}, "kind must be a string"),
      ({"kind": "repair", "path": "/", "args": [1]}, "args a list of strings"),
      ({"kind": "repair", "path": "/", "profile": 3}, "profile must be a string"),
      ({"kind": "repair", "path": "/", "priority": "high"}, "priority must be an integer"),
      ({"kind": "repair", "path": "/", "priority": True}, "priority must be an integer"),
    ],
  )
  def test_bad_requests(self, server, payload, match):
    h = _post(server, payload)
    assert h._response_code == 400
    assert match in _get_response_body(h)["error"]
    server.job_db.add_job.assert_not_called()

  @pytest.mark.parametrize("arg", ["-c/evil", "-i/evil", "-nc", "--conf", "--conf=/evil", "--inp=/evil", "--job", "--job=9"])
  def test_forbidden_arg_bypass_forms_rejected(self, server, arg):
    h = _post(server, {"kind": "repair", "path": "/", "args": ["-n", arg]})
    assert h._response_code == 400
    assert "set by the daemon" in _get_response_body(h)["error"]
    server.job_db.add_job.assert_not_called()

  @pytest.mark.parametrize(
    "kind,args",
    [("repair", ["-nc/x"]), ("repair", ["-vc/x"]), ("repair", ["-nvc", "x"]), ("rename", ["-vc/x"]), ("rename", ["-vc", "x"])],
  )
  def test_bool_flag_bundle_bypass_rejected(self, server, tmp_path, kind, args):
    """repair.py's -n/-v and rename.py's -v take no value, so "-nc/x" there sets the config."""
    h = _post(server, {"kind": kind, "path": str(tmp_path), "args": args})
    assert h._response_code == 400
    assert "set by the daemon" in _get_response_body(h)["error"]
    server.job_db.add_job.assert_not_called()

  def test_manual_nc_allowed_for_manual_py_kinds(self, server, tmp_path):
    media = tmp_path / "a.mkv"
    media.write_text("x")
    h = _post(server, {"kind": "audit", "path": str(media), "args": ["-nc"]})
    assert h._response_code == 202
    assert server.job_db.add_job.call_args.args[2] == ["-nc"]

  def test_not_json(self, server):
    h = _post(server, b"/just/a/path")
    assert h._response_code == 400
    assert _get_response_body(h)["error"] == "Body must be a JSON object"

  def test_args_string_is_split(self, server, tmp_path):
    h = _post(server, {"kind": "repair", "path": str(tmp_path), "args": "-n --no-plex"})
    assert h._response_code == 202
    assert server.job_db.add_job.call_args.args[2] == ["-n", "--no-plex"]

  def test_recycle_bin_refused(self, server, tmp_path):
    server.path_config_manager.is_recycle_bin_path.return_value = True
    h = _post(server, {"kind": "repair", "path": str(tmp_path)})
    assert h._response_code == 400
    assert "recycle-bin" in _get_response_body(h)["error"]

  def test_preview_of_directory_refused(self, server, tmp_path):
    h = _post(server, {"kind": "preview", "path": str(tmp_path)})
    assert h._response_code == 400
    assert _get_response_body(h)["error"] == "preview needs a file, not a directory"

  def test_convert_uses_existing_dispatch(self, server, tmp_path):
    media = tmp_path / "a.mkv"
    media.write_text("x")
    server.path_config_manager.get_args_for_path.return_value = ["--tv"]
    h = _post(server, {"path": str(media), "profile": "lq"})
    assert h._response_code == 202
    args, kwargs = server.job_db.add_job.call_args
    assert "--tv" in args[2] and ["--profile", "lq"] == args[2][-2:]
    assert "kind" not in kwargs  # convert goes through the original queue path

  def test_request_source_header(self, server, tmp_path):
    _post(server, {"kind": "repair", "path": str(tmp_path)}, headers={"X-SMA-Request-Source": "scan"})
    assert server.job_db.add_job.call_args.kwargs["request_source"] == "scan"

  def test_cluster_gate_409(self, tmp_path):
    server = _make_server(api_key="k", is_distributed=True)
    server.job_db.nodes_missing_capability.return_value = ["sma-slave0"]
    h = _post(server, {"kind": "repair", "path": str(tmp_path)})
    assert h._response_code == 409
    body = _get_response_body(h)
    assert body["node"] == "sma-slave0" and "upgrade all nodes" in body["error"]
    server.job_db.add_job.assert_not_called()

  def test_cluster_gate_passes(self, tmp_path):
    server = _make_server(api_key="k", is_distributed=True)
    server.job_db.nodes_missing_capability.return_value = []
    assert _post(server, {"kind": "repair", "path": str(tmp_path)})._response_code == 202


class TestJobOutput:
  @staticmethod
  def _since(text, start, dropped):
    """Fake get_job_output_since over a stored tail that begins at stream byte *start*."""
    data = text.encode()

    def fake(job_id, offset):
      cut = max(offset - start, 0)
      return data[cut:].decode(), start + cut, dropped

    return fake

  def test_full_and_offsets(self, server):
    data = "é line\nnext\n".encode()
    server.job_db.get_job_output_since.side_effect = self._since("é line\nnext\n", 10, 10)
    h = _get(server, "/jobs/3/output")
    assert h._response_code == 200
    assert h._response_headers["Content-Type"] == "text/plain; charset=utf-8"
    assert _get_response_bytes(h) == data
    assert h._response_headers["X-Next-Offset"] == str(10 + len(data))
    assert h._response_headers["X-Output-Dropped"] == "10"
    h = _get(server, "/jobs/3/output?offset=%d" % (10 + 3))
    assert _get_response_bytes(h) == data[3:]
    assert h._response_headers["X-Next-Offset"] == str(10 + len(data))
    server.job_db.get_job_output_since.assert_called_with(3, 13)
    h = _get(server, "/jobs/3/output?offset=%d" % (10 + len(data)))
    assert _get_response_bytes(h) == b""

  def test_offset_below_dropped_starts_at_oldest(self, server):
    server.job_db.get_job_output_since.side_effect = self._since("abc", 100, 100)
    assert _get_response_bytes(_get(server, "/jobs/3/output?offset=5")) == b"abc"

  @pytest.mark.parametrize("path,code", [("/jobs/x/output", 400), ("/jobs/3/output?offset=-1", 400), ("/jobs/3/output?offset=z", 400), ("/jobs/3/x/output", 404)])
  def test_bad_requests(self, server, path, code):
    server.job_db.get_job_output_since.return_value = ("", 0, 0)
    assert _get(server, path)._response_code == code

  def test_unknown_job(self, server):
    server.job_db.get_job_output_since.return_value = None
    assert _get(server, "/jobs/99/output")._response_code == 404

  def test_requires_auth(self, server):
    assert _get(server, "/jobs/3/output", headers={"X-API-Key": "no"})._response_code == 401


class TestJobResponses:
  def test_get_job_has_kind_and_no_output(self, server):
    server.job_db.get_job.return_value = {"id": 1, "status": "completed", "kind": "repair", "output": "x", "output_dropped": 0}
    body = _get_response_body(_get(server, "/jobs/1"))
    assert body["kind"] == "repair" and "output" not in body and "output_dropped" not in body

  def test_get_job_null_kind_reported_as_convert(self, server):
    server.job_db.get_job.return_value = {"id": 1, "status": "pending", "kind": None}
    assert _get_response_body(_get(server, "/jobs/1"))["kind"] == "convert"

  def test_get_jobs_list(self, server):
    server.job_db.get_jobs.return_value = [{"id": 1, "config": "/c/sma-ng.yml", "output": "big", "output_dropped": 3}]
    jobs = _get_response_body(_get(server, "/jobs"))["jobs"]
    assert jobs[0]["kind"] == "convert" and "output" not in jobs[0]


class TestPaths:
  def test_roots(self, server):
    pcm = server.path_config_manager
    pcm.routing_match_paths.return_value = ["/mnt/media/TV/", "relative"]
    pcm.scan_paths = [{"path": "/mnt/media/Movies"}, {"nope": 1}]
    pcm.audit_paths = [{"path": "/mnt/media/TV"}]
    pcm.path_rewrites = [{"from": "/downloads", "to": "/mnt/dl"}]
    assert _get_response_body(_get(server, "/paths")) == {"roots": ["/downloads", "/mnt/media/Movies", "/mnt/media/TV"]}

  def test_requires_auth(self, server):
    assert _get(server, "/paths", headers={"X-API-Key": "no"})._response_code == 401
