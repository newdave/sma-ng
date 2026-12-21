"""Tests for _validate_hwaccel, DaemonServer.cancel_job, and WorkerPool."""

import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler
from unittest.mock import MagicMock, Mock, patch

import pytest
from ruamel.yaml import YAML as _YAML


def _dump_daemon_yaml(path: str, daemon_data: dict) -> None:
  y = _YAML()
  with open(path, "w") as f:
    y.dump({"daemon": daemon_data}, f)


from resources.daemon.config import PathConfigManager
from resources.daemon.hardware import NodeHardware
from resources.daemon.server import DaemonServer, _validate_hwaccel
from resources.daemon.worker import WorkerPool

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_pcm(configs):
  """Return a mock PathConfigManager whose get_all_configs() returns configs."""
  pcm = MagicMock()
  pcm.get_all_configs.return_value = list(configs)
  return pcm


def _make_server():
  """Construct a bare DaemonServer without calling __init__ (avoids threads)."""
  server = object.__new__(DaemonServer)
  server._job_processes = {}
  server.job_db = MagicMock()
  return server


def _run_thread_inline(target=None, args=(), kwargs=None, **_ignored):
  """threading.Thread stand-in that runs *target* synchronously on start()."""
  thread = MagicMock()
  thread.start.side_effect = lambda: target(*args, **(kwargs or {}))
  return thread


# ---------------------------------------------------------------------------
# Hardware capability probe + fallback counters (T5)
# ---------------------------------------------------------------------------


class TestHwCapabilityProbe:
  """Bare-init coverage for `_probe_hw_capabilities` and fallback counters."""

  def _bare(self, tmp_path):
    server = object.__new__(DaemonServer)
    server.logger = MagicMock()
    server.path_config_manager = MagicMock()
    server.path_config_manager._config_file = str(tmp_path / "sma-ng.yml")
    server.path_config_manager.default_config = server.path_config_manager._config_file
    return server

  def test_probe_failure_yields_unknown(self, tmp_path):
    server = self._bare(tmp_path)
    with patch("subprocess.run", side_effect=OSError("no python")):
      with patch("pathlib.Path.exists", return_value=True):
        snap = server._probe_hw_capabilities()
    assert snap["gpu_status"] == "unknown"
    assert "errors" in snap
    assert snap["selected_backend"] == "software"

  def test_probe_script_missing_yields_unknown(self, tmp_path):
    server = self._bare(tmp_path)
    # Force the existence check to fail.
    with patch("pathlib.Path.exists", return_value=False):
      snap = server._probe_hw_capabilities()
    assert snap["gpu_status"] == "unknown"
    assert "probe_script_missing" in snap["errors"]

  def test_probe_success_returns_cached_json(self, tmp_path):
    server = self._bare(tmp_path)
    cache = tmp_path / "cache" / "hw_capabilities.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text('{"gpu_status": "ok", "selected_backend": "qsv", "capabilities": {"hwaccels": ["qsv"]}}')

    def _fake_run(*_a, **_kw):
      proc = MagicMock()
      proc.returncode = 0
      proc.stderr = ""
      return proc

    with patch("subprocess.run", side_effect=_fake_run):
      with patch("pathlib.Path.exists", return_value=True):
        with patch("pathlib.Path.read_text", return_value=cache.read_text()):
          snap = server._probe_hw_capabilities()
    assert snap["gpu_status"] == "ok"
    assert snap["selected_backend"] == "qsv"


class TestFallbackCounters:
  """`increment_fallback_counter` is thread-safe and feeds `fallback_summary`."""

  def _bare(self):
    server = object.__new__(DaemonServer)
    import threading

    server._fallback_counters_lock = threading.Lock()
    server.fallback_counters = {}
    return server

  def test_increment_starts_at_one(self):
    s = self._bare()
    s.increment_fallback_counter("hw", "sw_decode", "device_open_failed")
    assert s.fallback_summary() == [
      {"from": "hw", "to": "sw_decode", "reason": "device_open_failed", "count": 1},
    ]

  def test_increment_accumulates(self):
    s = self._bare()
    for _ in range(3):
      s.increment_fallback_counter("hw", "sw_decode", "device_open_failed")
    s.increment_fallback_counter("sw_decode", "full_sw", "encoder_init_failed")
    summary = {(e["from"], e["to"], e["reason"]): e["count"] for e in s.fallback_summary()}
    assert summary[("hw", "sw_decode", "device_open_failed")] == 3
    assert summary[("sw_decode", "full_sw", "encoder_init_failed")] == 1

  def test_summary_is_sorted_deterministic(self):
    s = self._bare()
    s.increment_fallback_counter("sw_decode", "full_sw", "encoder_init_failed")
    s.increment_fallback_counter("hw", "sw_decode", "device_open_failed")
    # Sorted by tuple key.
    keys = [(e["from"], e["to"], e["reason"]) for e in s.fallback_summary()]
    assert keys == sorted(keys)


def _make_pool(worker_count=3):
  """Create a WorkerPool with ConversionWorker patched so no real threads start."""
  mock_workers = [MagicMock() for _ in range(worker_count)]
  for w in mock_workers:
    w.is_alive.return_value = False
    w.job_event = MagicMock()
    w.running = True

  with patch("resources.daemon.worker.ConversionWorker") as MockWorker:
    MockWorker.side_effect = list(mock_workers)
    pool = WorkerPool(
      worker_count=worker_count,
      job_db=MagicMock(),
      path_config_manager=MagicMock(),
      config_log_manager=MagicMock(),
      config_lock_manager=MagicMock(),
      logger=MagicMock(),
    )
  # pool._workers was populated inside _start_workers; replace with our mocks
  # so that any attribute access is predictable.
  pool._workers = mock_workers
  return pool, mock_workers


# ---------------------------------------------------------------------------
# TestValidateHwaccel
# ---------------------------------------------------------------------------


def _yaml_pcm(tmp_path, text):
  """A real PathConfigManager over a real sma-ng.yml, so the real loader parses it."""
  cfg = tmp_path / "sma-ng.yml"
  cfg.write_text(text)
  return PathConfigManager(str(cfg), persist_node_id=False)


_OK = Mock(returncode=0, stdout="", stderr="")
_BAD = Mock(returncode=1, stdout="", stderr="no device")


class TestValidateHwaccel:
  """Tests for _validate_hwaccel()."""

  def test_does_nothing_when_there_is_no_config_file(self, tmp_path):
    pcm = PathConfigManager(str(tmp_path / "missing.yml"), persist_node_id=False)
    logger = MagicMock()
    hardware = NodeHardware()
    with patch("subprocess.run") as mock_run:
      assert _validate_hwaccel(pcm, None, logger, hardware=hardware) == ""
    mock_run.assert_not_called()
    logger.warning.assert_not_called()
    assert hardware.backends() == []

  def test_does_nothing_for_a_software_only_config(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    codec: [h265]\n")
    with patch("subprocess.run") as mock_run:
      assert _validate_hwaccel(pcm, None, MagicMock()) == ""
    mock_run.assert_not_called()

  def test_skips_copy_codec(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    codec: [copy]\n")
    with patch("subprocess.run") as mock_run:
      _validate_hwaccel(pcm, None, MagicMock())
    mock_run.assert_not_called()

  def test_a_yaml_config_with_gpu_qsv_and_a_working_encoder_advertises_qsv(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: qsv\n")
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_OK):
      shown = _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
    assert shown == "qsv"
    assert hardware.backends() == ["qsv"]

  def test_a_failed_encoder_check_logs_one_warning_and_is_not_advertised(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: qsv\n")
    logger = MagicMock()
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_BAD):
      shown = _validate_hwaccel(pcm, None, logger, hardware=hardware)
    logger.warning.assert_called_once()
    assert "h264_qsv" in logger.warning.call_args[0][0]
    assert shown == "" and hardware.backends() == []

  def test_a_hardware_codec_name_is_probed(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    codec: [h265_nvenc]\n")
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_OK) as mock_run:
      _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
    mock_run.assert_called_once()
    assert hardware.backends() == ["nvenc"]

  def test_profile_gpu_codec_and_requirement_are_all_probed_once_each(self, tmp_path):
    pcm = _yaml_pcm(
      tmp_path,
      "base:\n  video:\n    gpu: qsv\nprofiles:\n  a:\n    video:\n      gpu: vaapi\n  b:\n    video:\n      codec: [h265qsv]\n  c:\n    requires-gpu: nvenc\n",
    )
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_OK) as mock_run:
      _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
    encoders = [c[0][0][c[0][0].index("-c:v") + 1] for c in mock_run.call_args_list]
    assert sorted(encoders) == ["h264_nvenc", "h264_qsv", "h264_vaapi"]  # one probe per backend
    assert sorted(hardware.backends()) == ["nvenc", "qsv", "vaapi"]

  def test_a_required_backend_the_node_lacks_is_tested_and_not_advertised(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "profiles:\n  hq:\n    requires-gpu: qsv\n")
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_BAD) as mock_run:
      _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
    mock_run.assert_called()
    assert hardware.backends() == [] and hardware.probed() == {"qsv": False}

  def test_handles_file_not_found_gracefully(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: nvenc\n")
    logger = MagicMock()
    with patch("subprocess.run", side_effect=FileNotFoundError):
      _validate_hwaccel(pcm, None, logger)
    logger.warning.assert_called_once()
    assert "not found" in logger.warning.call_args[0][0]

  def test_handles_timeout_expired_gracefully(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: nvenc\n")
    logger = MagicMock()
    hardware = NodeHardware()
    with patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="ffmpeg", timeout=15)) as mock_run:
      _validate_hwaccel(pcm, None, logger, hardware=hardware)
    assert mock_run.call_args.kwargs["timeout"] == 15
    logger.warning.assert_called_once()
    assert "timed out" in logger.warning.call_args[0][0]
    assert hardware.backends() == []

  def test_a_config_that_cannot_be_loaded_logs_one_warning_and_the_node_advertises_nothing(self, tmp_path):
    bad = tmp_path / "sma-ng.yml"
    bad.write_text("base: [not, a, mapping\nsecret-token: hunter2\n")
    pcm = MagicMock(spec=["get_all_configs"])
    pcm.get_all_configs.return_value = [str(bad)]
    logger = MagicMock()
    hardware = NodeHardware()
    with patch("subprocess.run") as mock_run:
      assert _validate_hwaccel(pcm, None, logger, hardware=hardware) == ""
    mock_run.assert_not_called()
    logger.warning.assert_called_once()
    message = logger.warning.call_args.args[0]
    assert "\n" not in message and "hunter2" not in message and str(bad) not in message
    assert hardware.backends() == []


# ---------------------------------------------------------------------------
# The probe commands: the same ffmpeg binary, device and frame upload that conversions use (SMANG-140)
# ---------------------------------------------------------------------------

_UPLOAD = ["-vf", "format=nv12,hwupload"]


def _probe_argv(ffmpeg, device_opts, vf, encoder):
  return [ffmpeg, "-hide_banner", "-loglevel", "error", *device_opts, "-f", "lavfi", "-i", "nullsrc", "-t", "0.1", *vf, "-c:v", encoder, "-f", "null", "-"]


class TestProbeCommands:
  def _run(self, tmp_path, backend, hwdevices="", ffmpeg=None, ffmpeg_dir=None):
    conv = ""
    if hwdevices or ffmpeg:
      conv = "  converter:\n"
      conv += "    ffmpeg: %s\n" % ffmpeg if ffmpeg else ""
      conv += "    hwdevices: {%s}\n" % hwdevices if hwdevices else ""
    pcm = _yaml_pcm(tmp_path, "base:\n%s  video:\n    gpu: %s\n" % (conv, backend))
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_OK) as mock_run, patch("converter.avcodecs._default_vaapi_render_node", return_value="/dev/dri/renderD129"):
      _validate_hwaccel(pcm, ffmpeg_dir, MagicMock(), hardware=hardware)
    return [c[0][0] for c in mock_run.call_args_list], hardware

  @pytest.mark.parametrize(
    "backend,hwdevices,expected",
    [
      ("nvenc", "", _probe_argv("ffmpeg", [], [], "h264_nvenc")),
      ("nvenc", "nvenc: '1'", _probe_argv("ffmpeg", ["-init_hw_device", "nvenc=sma:1", "-filter_hw_device", "sma"], [], "h264_nvenc")),
      ("videotoolbox", "", _probe_argv("ffmpeg", [], [], "h264_videotoolbox")),
      ("qsv", "", _probe_argv("ffmpeg", ["-qsv_device", "/dev/dri/renderD128"], [], "h264_qsv")),
      ("qsv", "qsv: /dev/dri/renderD130", _probe_argv("ffmpeg", ["-qsv_device", "/dev/dri/renderD130"], [], "h264_qsv")),
      ("vaapi", "", _probe_argv("ffmpeg", ["-init_hw_device", "vaapi=sma:/dev/dri/renderD129", "-filter_hw_device", "sma"], _UPLOAD, "h264_vaapi")),
      ("vaapi", "vaapi: /dev/dri/renderD130", _probe_argv("ffmpeg", ["-init_hw_device", "vaapi=sma:/dev/dri/renderD130", "-filter_hw_device", "sma"], _UPLOAD, "h264_vaapi")),
      ("vulkan", "", _probe_argv("ffmpeg", ["-init_hw_device", "vulkan=sma:0", "-filter_hw_device", "sma"], _UPLOAD, "h264_vulkan")),
      ("vulkan", "vulkan: '1'", _probe_argv("ffmpeg", ["-init_hw_device", "vulkan=sma:1", "-filter_hw_device", "sma"], _UPLOAD, "h264_vulkan")),
    ],
  )
  def test_each_backend_runs_one_probe_with_the_full_expected_arguments(self, tmp_path, backend, hwdevices, expected):
    commands, hardware = self._run(tmp_path, backend, hwdevices)
    assert commands == [expected]
    assert hardware.backends() == [backend]

  @pytest.mark.parametrize("backend", ["nvenc", "qsv", "vaapi", "vulkan", "videotoolbox"])
  def test_the_configured_ffmpeg_binary_is_the_one_that_runs(self, tmp_path, backend):
    commands, _ = self._run(tmp_path, backend, ffmpeg="/opt/ff/bin/ffmpeg")
    assert [c[0] for c in commands] == ["/opt/ff/bin/ffmpeg"]

  def test_the_ffmpeg_directory_is_still_put_first_on_the_path(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: nvenc\n")
    with patch("subprocess.run", return_value=_OK) as mock_run:
      _validate_hwaccel(pcm, "/custom/ffmpeg/bin", MagicMock())
    assert mock_run.call_args.kwargs["env"]["PATH"].startswith("/custom/ffmpeg/bin")


class TestProbeWarnings:
  def test_the_warning_carries_the_first_non_empty_stderr_line_on_one_line_and_limited(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: vaapi\n")
    logger = MagicMock()
    stderr = "\n  \nCannot open display\x00\x1b[31m with  tabs\t" + "x" * 500 + "\nlater generic line\n\n"
    with patch("subprocess.run", return_value=Mock(returncode=1, stderr=stderr, stdout="")):
      _validate_hwaccel(pcm, None, logger)
    logger.warning.assert_called_once()
    message = logger.warning.call_args[0][0]
    assert "\n" not in message and "\x1b" not in message and "\x00" not in message and "later generic line" not in message
    assert "Cannot open display [31m with tabs" in message and len(message) < 500

  def test_a_failure_without_stderr_still_warns_once(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: nvenc\n")
    logger = MagicMock()
    with patch("subprocess.run", return_value=Mock(returncode=1, stderr="", stdout="")):
      _validate_hwaccel(pcm, None, logger)
    logger.warning.assert_called_once()


class TestProbeEachProfileThatUsesTheBackend:
  """Conversions apply a profile's own converter.ffmpeg and hwdevices; so must the probe."""

  def _run(self, tmp_path, yaml_text, fail_on=None):
    pcm = _yaml_pcm(tmp_path, yaml_text)
    hardware = NodeHardware()
    logger = MagicMock()

    def run(argv, **kwargs):
      return _BAD if fail_on and fail_on in argv else _OK

    with patch("subprocess.run", side_effect=run) as mock_run:
      _validate_hwaccel(pcm, None, logger, hardware=hardware)
    return [c[0][0] for c in mock_run.call_args_list], hardware, logger

  def test_a_profile_that_requires_a_backend_is_probed_with_its_own_binary_and_device(self, tmp_path):
    yaml_text = "base:\n  converter:\n    ffmpeg: /base/ffmpeg\nprofiles:\n  hq:\n    requires-gpu: qsv\n    converter:\n      ffmpeg: /hq/ffmpeg\n      hwdevices: {qsv: /dev/dri/renderD130}\n"
    commands, hardware, _ = self._run(tmp_path, yaml_text)
    assert commands == [_probe_argv("/hq/ffmpeg", ["-qsv_device", "/dev/dri/renderD130"], [], "h264_qsv")]
    assert hardware.backends() == ["qsv"]

  def test_a_profile_that_inherits_the_gpu_from_base_uses_its_own_override_of_the_device(self, tmp_path):
    yaml_text = "base:\n  video:\n    gpu: qsv\nprofiles:\n  alt:\n    converter:\n      hwdevices: {qsv: /dev/dri/renderD131}\n"
    commands, _, _ = self._run(tmp_path, yaml_text)
    devices = sorted(c[c.index("-qsv_device") + 1] for c in commands)
    assert devices == ["/dev/dri/renderD128", "/dev/dri/renderD131"]

  def test_two_profiles_with_different_devices_and_one_failing_means_the_backend_is_not_advertised(self, tmp_path):
    yaml_text = (
      "profiles:\n"
      "  good:\n    requires-gpu: qsv\n    converter:\n      hwdevices: {qsv: /dev/dri/renderD128}\n"
      "  bad:\n    requires-gpu: qsv\n    converter:\n      hwdevices: {qsv: /dev/dri/renderD131}\n"
    )
    commands, hardware, logger = self._run(tmp_path, yaml_text, fail_on="/dev/dri/renderD131")
    assert len(commands) == 2
    assert hardware.backends() == []
    logger.warning.assert_called_once()
    message = logger.warning.call_args[0][0]
    assert "qsv" in message and "bad" in message and "good" not in message and "\n" not in message

  def test_a_profile_with_the_same_binary_and_device_as_base_causes_no_second_probe(self, tmp_path):
    yaml_text = "base:\n  video:\n    gpu: qsv\nprofiles:\n  a:\n    requires-gpu: qsv\n  b:\n    video:\n      gpu: qsv\n"
    commands, hardware, _ = self._run(tmp_path, yaml_text)
    assert len(commands) == 1
    assert hardware.backends() == ["qsv"]

  def test_the_warning_names_every_profile_that_uses_the_failing_pair(self, tmp_path):
    yaml_text = "base:\n  video:\n    gpu: nvenc\nprofiles:\n  a:\n    requires-gpu: nvenc\n"
    _, _, logger = self._run(tmp_path, yaml_text, fail_on="h264_nvenc")
    logger.warning.assert_called_once()
    message = logger.warning.call_args[0][0]
    assert "profile(s) base, a, so this node will not advertise nvenc" in message

  def test_a_changed_device_on_one_profile_probes_again_and_the_new_result_stands(self, tmp_path):
    first = "profiles:\n  a:\n    requires-gpu: qsv\n  b:\n    requires-gpu: qsv\n    converter:\n      hwdevices: {qsv: /dev/dri/renderD130}\n"
    pcm = _yaml_pcm(tmp_path, first)
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_OK) as mock_run:
      _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
      assert mock_run.call_count == 2
      _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
      assert mock_run.call_count == 2, "nothing changed: no new probe"
    second = _yaml_pcm(tmp_path, first.replace("renderD130", "renderD131"))
    with patch("subprocess.run", return_value=_BAD) as mock_run:
      _validate_hwaccel(second, None, MagicMock(), hardware=hardware)
    assert mock_run.called
    assert hardware.backends() == []


class TestProbeRetry:
  CFG = "base:\n  video:\n    gpu: nvenc\n"

  def test_a_failed_backend_is_tried_again_on_the_next_check(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, self.CFG)
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_BAD):
      _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
    assert hardware.backends() == []
    with patch("subprocess.run", return_value=_OK) as mock_run:
      _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
    mock_run.assert_called_once()
    assert hardware.backends() == ["nvenc"]

  def test_a_passed_backend_is_not_probed_again_while_its_binary_and_device_are_unchanged(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, self.CFG)
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_OK):
      _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
    with patch("subprocess.run", return_value=_OK) as mock_run:
      _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
    mock_run.assert_not_called()

  @pytest.mark.parametrize("changed", ["ffmpeg: /opt/ff/bin/ffmpeg", "hwdevices: {nvenc: '1'}"])
  def test_a_passed_backend_is_probed_again_when_its_binary_or_device_changed(self, tmp_path, changed):
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_OK):
      _validate_hwaccel(_yaml_pcm(tmp_path, self.CFG), None, MagicMock(), hardware=hardware)
    new = "base:\n  converter:\n    %s\n  video:\n    gpu: nvenc\n" % changed
    with patch("subprocess.run", return_value=_BAD) as mock_run:
      _validate_hwaccel(_yaml_pcm(tmp_path, new), None, MagicMock(), hardware=hardware)
    mock_run.assert_called_once()
    assert hardware.backends() == []

  def test_a_changed_ffmpeg_directory_counts_as_a_changed_binary(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, self.CFG)
    hardware = NodeHardware()
    with patch("subprocess.run", return_value=_OK):
      _validate_hwaccel(pcm, None, MagicMock(), hardware=hardware)
    with patch("subprocess.run", return_value=_OK) as mock_run:
      _validate_hwaccel(pcm, "/other/bin", MagicMock(), hardware=hardware)
    mock_run.assert_called_once()


# ---------------------------------------------------------------------------
# TestDaemonServerCancelJob
# ---------------------------------------------------------------------------


class TestDaemonServerCancelJob:
  """Tests for DaemonServer.cancel_job."""

  def test_terminates_process_and_returns_true(self):
    server = _make_server()
    proc = MagicMock()
    server._job_processes[42] = proc
    server.job_db.cancel_job.return_value = True

    with patch("resources.daemon.server.threading.Thread", side_effect=_run_thread_inline):
      result = server.cancel_job(42)

    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()
    server.job_db.cancel_job.assert_called_once_with(42)
    assert result is True

  def test_hands_running_job_to_worker_watchdog(self):
    server = _make_server()
    proc = MagicMock()
    server._job_processes[42] = proc
    server.worker_pool = MagicMock()
    server.worker_pool.abort_job.return_value = True
    server.job_db.cancel_job.return_value = True

    with patch("resources.daemon.server.threading.Thread") as thread_cls:
      assert server.cancel_job(42) is True

    server.worker_pool.abort_job.assert_called_once_with(42, "cancelled")
    thread_cls.assert_not_called()
    proc.terminate.assert_not_called()

  def test_db_marked_cancelled_before_kill(self):
    server = _make_server()
    order = []
    proc = MagicMock()
    proc.terminate.side_effect = lambda: order.append("kill")
    server._job_processes[3] = proc
    server.job_db.cancel_job.side_effect = lambda jid: order.append("db") or True

    with patch("resources.daemon.server.threading.Thread", side_effect=_run_thread_inline):
      server.cancel_job(3)

    assert order[:2] == ["db", "kill"]

  def test_returns_db_result_when_no_active_process_false(self):
    server = _make_server()
    server.job_db.cancel_job.return_value = False

    result = server.cancel_job(99)

    server.job_db.cancel_job.assert_called_once_with(99)
    assert result is False

  def test_returns_db_result_when_no_active_process_true(self):
    server = _make_server()
    server.job_db.cancel_job.return_value = True

    result = server.cancel_job(99)

    assert result is True

  def test_handles_terminate_exception_without_crashing(self):
    server = _make_server()
    proc = MagicMock()
    proc.terminate.side_effect = OSError("Permission denied")
    server._job_processes[7] = proc
    server.job_db.cancel_job.return_value = True

    with patch("resources.daemon.server.threading.Thread", side_effect=_run_thread_inline):
      result = server.cancel_job(7)  # must not raise
    assert result is True

  def test_calls_db_cancel_after_terminate_exception(self):
    server = _make_server()
    proc = MagicMock()
    proc.terminate.side_effect = RuntimeError("boom")
    server._job_processes[5] = proc
    server.job_db.cancel_job.return_value = True

    with patch("resources.daemon.server.threading.Thread", side_effect=_run_thread_inline):
      server.cancel_job(5)

    server.job_db.cancel_job.assert_called_once_with(5)


# ---------------------------------------------------------------------------
# TestWorkerPool
# ---------------------------------------------------------------------------


class TestWorkerPool:
  """Tests for WorkerPool."""

  def test_creates_correct_number_of_workers(self):
    pool, workers = _make_pool(worker_count=3)
    assert len(pool._workers) == 3

  def test_creates_four_workers_when_requested(self):
    pool, workers = _make_pool(worker_count=4)
    assert len(pool._workers) == 4

  def test_notify_rotates_across_workers(self):
    """notify() now wakes one worker per call in round-robin rotation
    rather than waking every worker at once. Three calls should hit each
    of three workers exactly once."""
    pool, workers = _make_pool(worker_count=3)
    for w in workers:
      w.current_job_id = None
    for _ in range(3):
      pool.notify()
    for w in workers:
      w.job_event.set.assert_called_once()

  def test_stop_calls_stop_on_each_worker(self):
    pool, workers = _make_pool(worker_count=3)
    pool.stop()
    for w in workers:
      w.stop.assert_called_once()

  def test_drain_joins_each_worker_thread(self):
    pool, workers = _make_pool(worker_count=3)
    pool.drain()
    for w in workers:
      w.join.assert_called_once()

  def test_drain_passes_timeout_to_join(self):
    pool, workers = _make_pool(worker_count=2)
    pool.drain(timeout=10)
    for w in workers:
      w.join.assert_called_once_with(timeout=10)


# ---------------------------------------------------------------------------
# TestDaemonServerInit
# ---------------------------------------------------------------------------


def _make_full_server(worker_count=1, pending_count=0, api_key=None, **server_kwargs):
  """Build a DaemonServer with all threads and WorkerPool patched."""
  job_db = MagicMock()
  job_db.pending_count.return_value = pending_count
  job_db.is_distributed = False
  pcm = MagicMock()
  pcm.scan_paths = []
  pcm.recycle_bin_max_age_days = 0
  pcm.recycle_bin_min_free_gb = 0
  logger = MagicMock()

  with (
    patch("resources.daemon.server.WorkerPool") as MockPool,
    patch("resources.daemon.server.HeartbeatThread") as MockHB,
    patch("resources.daemon.server.ScannerThread") as MockScan,
    patch("resources.daemon.server.RecycleBinCleanerThread") as MockRBC,
    patch("http.server.HTTPServer.__init__", return_value=None),
    patch.object(DaemonServer, "_probe_hw_capabilities", return_value={"gpu_status": "unknown", "capabilities": {}, "errors": []}),
  ):
    mock_pool = MagicMock()
    MockPool.return_value = mock_pool
    mock_hb = MagicMock()
    MockHB.return_value = mock_hb
    mock_scan = MagicMock()
    MockScan.return_value = mock_scan
    mock_rbc = MagicMock()
    MockRBC.return_value = mock_rbc

    server = DaemonServer(
      server_address=("127.0.0.1", 8585),
      handler_class=MagicMock(),
      job_db=job_db,
      path_config_manager=pcm,
      config_log_manager=MagicMock(),
      config_lock_manager=MagicMock(),
      logger=logger,
      worker_count=worker_count,
      api_key=api_key,
      **server_kwargs,
    )

  return server, mock_pool, mock_hb, mock_scan, mock_rbc, job_db, logger


class TestMediaRootAndStaleWiring:
  """The handover needs the monitor and the stale limit to reach the workers and the heartbeat."""

  def test_the_server_gives_the_pool_the_monitor_and_the_configured_stale_limit(self):
    with patch("resources.daemon.server.WorkerPool") as MockPool:
      MockPool.return_value = MagicMock()
      with (
        patch("resources.daemon.server.HeartbeatThread") as MockHB,
        patch("resources.daemon.server.ScannerThread"),
        patch("resources.daemon.server.RecycleBinCleanerThread"),
        patch("http.server.HTTPServer.__init__", return_value=None),
        patch.object(DaemonServer, "_probe_hw_capabilities", return_value={"gpu_status": "unknown", "capabilities": {}, "errors": []}),
      ):
        job_db = MagicMock()
        job_db.pending_count.return_value = 0
        pcm = MagicMock()
        pcm.scan_paths = []
        server = DaemonServer(
          server_address=("127.0.0.1", 8585),
          handler_class=MagicMock(),
          job_db=job_db,
          path_config_manager=pcm,
          config_log_manager=MagicMock(),
          config_lock_manager=MagicMock(),
          logger=MagicMock(),
          worker_count=1,
          stale_seconds=77,
        )
    server.media_root_monitor.stop()
    assert MockPool.call_args.kwargs["media_roots"] is server.media_root_monitor
    assert MockPool.call_args.kwargs["stale_seconds"] == 77
    assert MockHB.call_args.kwargs["media_roots"] is server.media_root_monitor
    # The startup hardware check reaches the workers and the heartbeat through one live holder.
    assert MockPool.call_args.kwargs["hardware"] is server.hardware
    assert MockHB.call_args.kwargs["hardware"] is server.hardware

  def test_extra_server_keywords_reach_the_server(self):
    server, *_ = _make_full_server(stale_seconds=45)
    server.media_root_monitor.stop()
    assert server.stale_seconds == 45

  def test_the_pool_gives_each_worker_the_monitor_and_the_stale_limit(self):
    from resources.daemon.worker import WorkerPool

    monitor = MagicMock()
    pool = WorkerPool(
      worker_count=2,
      job_db=MagicMock(),
      path_config_manager=MagicMock(),
      config_log_manager=MagicMock(),
      config_lock_manager=MagicMock(),
      logger=MagicMock(),
      media_roots=monitor,
      stale_seconds=77,
    )
    try:
      assert all(w.media_roots is monitor and w.stale_seconds == 77 for w in pool._workers)
    finally:
      pool.stop()


class TestDaemonServerInit:
  def test_worker_pool_created(self):
    server, pool, *_ = _make_full_server(worker_count=2)
    assert server.worker_pool is pool

  def test_heartbeat_thread_started(self):
    server, _, hb, *_ = _make_full_server()
    hb.start.assert_called_once()

  def test_scanner_thread_started(self):
    server, _, _, scan, *_ = _make_full_server()
    scan.start.assert_called_once()

  def test_recycle_cleaner_thread_started(self):
    server, _, _, _, rbc, *_ = _make_full_server()
    rbc.start.assert_called_once()

  def test_api_key_stored(self):
    server, *_ = _make_full_server(api_key="secret")
    assert server.api_key == "secret"

  def test_notifies_workers_when_pending_jobs_exist(self):
    server, pool, *_ = _make_full_server(pending_count=5)
    pool.notify.assert_called_once()

  def test_no_notify_when_no_pending_jobs(self):
    server, pool, *_ = _make_full_server(pending_count=0)
    pool.notify.assert_not_called()


# ---------------------------------------------------------------------------
# TestDaemonServerNotifyWorkers
# ---------------------------------------------------------------------------


class TestDaemonServerNotifyWorkers:
  def test_notify_workers_delegates_to_pool(self):
    server = _make_server()
    server.worker_pool = MagicMock()
    server.notify_workers()
    server.worker_pool.notify.assert_called_once()


class _BlockingHealthHandler(BaseHTTPRequestHandler):
  """Handler used to verify one slow request does not block health checks."""

  block_started = threading.Event()
  release_block = threading.Event()

  def log_message(self, format, *args):
    return

  def _send_text(self, body):
    payload = body.encode("utf-8")
    self.send_response(200)
    self.send_header("Content-Type", "text/plain; charset=utf-8")
    self.send_header("Content-Length", str(len(payload)))
    self.end_headers()
    self.wfile.write(payload)

  def do_GET(self):
    if self.path == "/block":
      self.__class__.block_started.set()
      released = self.__class__.release_block.wait(timeout=5)
      self._send_text("released" if released else "timed-out")
      return

    if self.path == "/health":
      self._send_text("ok")
      return

    self.send_error(404)


# ---------------------------------------------------------------------------
# TestDaemonServerReloadConfig
# ---------------------------------------------------------------------------


class TestDaemonServerReloadConfig:
  def _make_reloadable_server(self, tmp_path):
    cfg = str(tmp_path / "sma-ng.yml")
    _dump_daemon_yaml(cfg, {"default_config": "config/sma-ng.yml"})

    job_db = MagicMock()
    job_db.pending_count.return_value = 0
    job_db.is_distributed = False
    pcm = MagicMock()
    pcm.scan_paths = []
    pcm.recycle_bin_max_age_days = 0
    pcm.recycle_bin_min_free_gb = 0
    pcm._config_file = str(cfg)
    pcm.api_key = None
    pcm.basic_auth = None
    pcm.ffmpeg_dir = None
    pcm.job_timeout_seconds = 0
    pcm.progress_log_interval = 60
    logger = MagicMock()

    with (
      patch("resources.daemon.server.WorkerPool") as MockPool,
      patch("resources.daemon.server.HeartbeatThread") as MockHB,
      patch("resources.daemon.server.ScannerThread") as MockScan,
      patch("resources.daemon.server.RecycleBinCleanerThread") as MockRBC,
      patch("http.server.HTTPServer.__init__", return_value=None),
    ):
      MockPool.return_value = MagicMock()
      mock_hb = MagicMock()
      MockHB.return_value = mock_hb
      mock_scan = MagicMock()
      MockScan.return_value = mock_scan
      mock_rbc = MagicMock()
      MockRBC.return_value = mock_rbc

      server = DaemonServer(
        server_address=("127.0.0.1", 8585),
        handler_class=MagicMock(),
        job_db=job_db,
        path_config_manager=pcm,
        config_log_manager=MagicMock(),
        config_lock_manager=MagicMock(),
        logger=logger,
      )
      # capture mocks created during init for verification
      server._init_scan = mock_scan
      server._init_rbc = mock_rbc

    return server, pcm, logger

  def test_reload_logs_warning_when_no_config_file(self, tmp_path):
    server, pcm, logger = self._make_reloadable_server(tmp_path)
    pcm._config_file = None
    server.reload_config()
    logger.warning.assert_called()

  def test_reload_calls_load_config(self, tmp_path):
    server, pcm, _ = self._make_reloadable_server(tmp_path)
    with patch("resources.daemon.server.ScannerThread"), patch("resources.daemon.server.RecycleBinCleanerThread"):
      server.reload_config()
    pcm.load_config.assert_called_once()

  def test_reload_restarts_scanner_thread(self, tmp_path):
    server, pcm, _ = self._make_reloadable_server(tmp_path)
    old_scanner = server.scanner_thread
    with patch("resources.daemon.server.ScannerThread") as MockScan, patch("resources.daemon.server.RecycleBinCleanerThread"):
      new_scanner = MagicMock()
      MockScan.return_value = new_scanner
      server.reload_config()
    old_scanner.stop.assert_called_once()
    new_scanner.start.assert_called_once()
    assert server.scanner_thread is new_scanner

  def test_reload_restarts_recycle_cleaner_thread(self, tmp_path):
    server, pcm, _ = self._make_reloadable_server(tmp_path)
    old_cleaner = server.recycle_cleaner_thread
    with patch("resources.daemon.server.ScannerThread"), patch("resources.daemon.server.RecycleBinCleanerThread") as MockRBC:
      new_cleaner = MagicMock()
      MockRBC.return_value = new_cleaner
      server.reload_config()
    old_cleaner.stop.assert_called_once()
    new_cleaner.start.assert_called_once()

  def test_reload_applies_cli_api_key_over_config(self, tmp_path):
    server, pcm, _ = self._make_reloadable_server(tmp_path)
    server._cli_api_key = "cli-key"
    pcm.api_key = "config-key"
    with patch("resources.daemon.server.ScannerThread"), patch("resources.daemon.server.RecycleBinCleanerThread"), patch.dict("os.environ", {}, clear=True):
      server.reload_config()
    assert server.api_key == "cli-key"

  def test_reload_applies_trusted_networks(self, tmp_path):
    import ipaddress

    server, pcm, _ = self._make_reloadable_server(tmp_path)
    pcm.trusted_networks = [ipaddress.ip_network("10.30.0.0/16")]
    with patch("resources.daemon.server.ScannerThread"), patch("resources.daemon.server.RecycleBinCleanerThread"):
      server.reload_config()
    assert server.trusted_networks == [ipaddress.ip_network("10.30.0.0/16")]

  def test_reload_applies_allowed_hosts(self, tmp_path):
    server, pcm, _ = self._make_reloadable_server(tmp_path)
    pcm.allowed_hosts = ["sma.example.lan"]
    with patch("resources.daemon.server.ScannerThread"), patch("resources.daemon.server.RecycleBinCleanerThread"):
      server.reload_config()
    assert server.allowed_hosts == ["sma.example.lan"]

  def test_reload_swaps_auth_snapshot_as_one_object(self, tmp_path):
    from resources.daemon.handler import AuthSettings

    server, pcm, _ = self._make_reloadable_server(tmp_path)
    before = server.auth
    pcm.api_key = "new-key"
    pcm.trusted_networks = []
    pcm.allowed_hosts = ["sma-ng"]
    with patch("resources.daemon.server.ScannerThread"), patch("resources.daemon.server.RecycleBinCleanerThread"), patch.dict("os.environ", {}, clear=True):
      server.reload_config()
    assert isinstance(server.auth, AuthSettings) and server.auth is not before
    assert server.auth == AuthSettings("new-key", None, [], ["sma-ng"])

  def test_reload_ignores_env_api_key_when_no_cli_key(self, tmp_path):
    server, pcm, _ = self._make_reloadable_server(tmp_path)
    server._cli_api_key = None
    pcm.api_key = "config-key"
    with patch("resources.daemon.server.ScannerThread"), patch("resources.daemon.server.RecycleBinCleanerThread"), patch.dict("os.environ", {"SMA_DAEMON_API_KEY": "env-key"}):
      server.reload_config()
    assert server.api_key == "config-key"

  def test_reload_updates_worker_runtime_settings(self, tmp_path):
    server, pcm, _ = self._make_reloadable_server(tmp_path)
    worker = MagicMock()
    server.worker_pool._workers = [worker]
    pcm.ffmpeg_dir = "/cfg/ffmpeg"
    pcm.job_timeout_seconds = 123
    pcm.progress_log_interval = 7
    with patch("resources.daemon.server.ScannerThread"), patch("resources.daemon.server.RecycleBinCleanerThread"), patch.dict("os.environ", {}, clear=True):
      server.reload_config()
    assert worker.ffmpeg_dir == "/cfg/ffmpeg"
    assert worker.job_timeout_seconds == 123
    assert worker.progress_log_interval == 7

  def test_reload_keeps_previous_runtime_state_on_load_failure(self, tmp_path):
    server, pcm, logger = self._make_reloadable_server(tmp_path)
    old_scanner = server.scanner_thread
    old_cleaner = server.recycle_cleaner_thread
    pcm.path_configs = [{"path": "/old", "config": "/old.ini", "default_args": []}]
    pcm.load_config.side_effect = RuntimeError("bad config")
    with patch("resources.daemon.server.ScannerThread") as MockScan, patch("resources.daemon.server.RecycleBinCleanerThread") as MockRBC:
      result = server.reload_config()
    assert result is False
    old_scanner.stop.assert_not_called()
    old_cleaner.stop.assert_not_called()
    MockScan.assert_not_called()
    MockRBC.assert_not_called()
    assert pcm.path_configs == [{"path": "/old", "config": "/old.ini", "default_args": []}]
    logger.error.assert_called_once()


class TestDaemonServerConcurrency:
  def _make_live_server(self, handler_class=_BlockingHealthHandler):
    job_db = MagicMock()
    job_db.pending_count.return_value = 0
    job_db.is_distributed = False
    pcm = MagicMock()
    pcm.scan_paths = []
    pcm.recycle_bin_max_age_days = 0
    pcm.recycle_bin_min_free_gb = 0
    logger = MagicMock()

    with (
      patch("resources.daemon.server.WorkerPool") as MockPool,
      patch("resources.daemon.server.HeartbeatThread") as MockHB,
      patch("resources.daemon.server.ScannerThread") as MockScan,
      patch("resources.daemon.server.RecycleBinCleanerThread") as MockRBC,
    ):
      MockPool.return_value = MagicMock()
      MockHB.return_value = MagicMock()
      MockScan.return_value = MagicMock()
      MockRBC.return_value = MagicMock()

      server = DaemonServer(
        server_address=("127.0.0.1", 0),
        handler_class=handler_class,
        job_db=job_db,
        path_config_manager=pcm,
        config_log_manager=MagicMock(),
        config_lock_manager=MagicMock(),
        logger=logger,
      )

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread

  def test_blocked_request_does_not_starve_health_checks(self):
    _BlockingHealthHandler.block_started = threading.Event()
    _BlockingHealthHandler.release_block = threading.Event()
    try:
      server, thread = self._make_live_server()
    except PermissionError as exc:
      pytest.skip("socket bind not permitted in this environment: %s" % exc)
    host, port = server.server_address[:2]

    def request_block():
      with urllib.request.urlopen("http://%s:%d/block" % (host, port), timeout=3) as resp:
        assert resp.read().decode("utf-8") == "released"

    blocker = threading.Thread(target=request_block, daemon=True)
    blocker.start()

    try:
      assert _BlockingHealthHandler.block_started.wait(timeout=1), "blocked request never started"

      started = time.monotonic()
      with urllib.request.urlopen("http://%s:%d/health" % (host, port), timeout=1) as resp:
        assert resp.read().decode("utf-8") == "ok"
      assert time.monotonic() - started < 0.5
    finally:
      _BlockingHealthHandler.release_block.set()
      blocker.join(timeout=2)
      server.shutdown()
      server.server_close()
      thread.join(timeout=2)


class TestHttpTimeoutsAndConnectionCap:
  """SMANG-90: stalled clients are dropped, slow-but-progressing ones are not, and connections are capped."""

  @pytest.fixture
  def live(self, monkeypatch):
    from resources.daemon.handler import WebhookHandler

    monkeypatch.setattr(WebhookHandler, "timeout", 0.5)
    try:
      server, thread = TestDaemonServerConcurrency()._make_live_server(WebhookHandler)
    except PermissionError as exc:
      pytest.skip("socket bind not permitted in this environment: %s" % exc)
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)

  @staticmethod
  def _connect(server):
    import socket

    sock = socket.create_connection(server.server_address[:2], timeout=5)
    return sock

  @staticmethod
  def _read_all(sock):
    chunks = []
    while True:
      data = sock.recv(65536)
      if not data:
        return b"".join(chunks)
      chunks.append(data)

  def test_stalled_body_is_dropped_after_timeout(self, live):
    sock = self._connect(live)
    try:
      sock.sendall(b"POST /webhook/generic HTTP/1.0\r\nContent-Type: text/plain\r\nContent-Length: 1048576\r\n\r\npartial")
      started = time.monotonic()
      data = self._read_all(sock)
      elapsed = time.monotonic() - started
    finally:
      sock.close()
    assert data == b""  # closed without a response
    assert elapsed < 3
    live.logger.exception.assert_not_called()

  def test_stalled_headers_are_dropped_after_timeout(self, live):
    sock = self._connect(live)
    try:
      sock.sendall(b"GET /health HTTP/1.0\r\nHost: x")
      started = time.monotonic()
      self._read_all(sock)
      assert time.monotonic() - started < 3
    finally:
      sock.close()

  def test_slow_but_progressing_client_is_not_cut_off(self, live):
    body = b'{"kind": "convert"}'
    sock = self._connect(live)
    try:
      sock.sendall(b"POST /jobs HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body))
      # Total send time (about 1.2 s) exceeds the 0.5 s timeout; each gap stays below it.
      for i in range(0, len(body), 3):
        time.sleep(0.2)
        sock.sendall(body[i : i + 3])
      data = self._read_all(sock)
    finally:
      sock.close()
    assert data.startswith(b"HTTP/1.0 400")
    assert b"No path provided" in data

  @staticmethod
  def _set_cap(server, cap):
    server.max_connections = cap
    server._connection_slots = threading.BoundedSemaphore(cap)

  def test_connections_beyond_cap_get_503_and_slots_recover(self, live, monkeypatch):
    from resources.daemon.handler import WebhookHandler

    monkeypatch.setattr(WebhookHandler, "timeout", 5)
    self._set_cap(live, 2)
    holders = [self._connect(live) for _ in range(2)]  # occupy both slots until closed
    try:
      time.sleep(0.1)
      refused = []
      for _ in range(3):
        extra = self._connect(live)
        try:
          refused.append(self._read_all(extra))  # answered at accept time, before any request bytes
        except ConnectionResetError:
          refused.append(b"reset")
        finally:
          extra.close()
    finally:
      for sock in holders:
        sock.close()
    assert all(r.startswith(b"HTTP/1.0 503 Service Unavailable") or r == b"reset" for r in refused)
    assert any(r.startswith(b"HTTP/1.0 503") for r in refused)
    live.logger.warning.assert_called_with("HTTP connection limit (2) reached; refusing new connections with 503")
    limit_logs = [c for c in live.logger.warning.call_args_list if "connection limit" in c.args[0]]
    assert len(limit_logs) == 1, live.logger.warning.call_args_list  # rate-limited to once a minute

    # Closing the holders frees their slots: requests are served again.
    deadline = time.monotonic() + 3
    while True:
      sock = self._connect(live)
      try:
        sock.sendall(b"POST /jobs HTTP/1.0\r\nContent-Length: 0\r\n\r\n")
        data = self._read_all(sock)
      except ConnectionResetError:
        data = b""
      finally:
        sock.close()
      if data.startswith(b"HTTP/1.0 400") or time.monotonic() > deadline:
        break
      time.sleep(0.05)
    assert data.startswith(b"HTTP/1.0 400")
    # The handler thread frees its slot just after the client sees the response end.
    assert live._connection_slots.acquire(timeout=5) and live._connection_slots.acquire(timeout=5)

  def test_slot_is_released_after_request(self, live):
    live._connection_slots = threading.BoundedSemaphore(1)
    for _ in range(3):
      sock = self._connect(live)
      try:
        sock.sendall(b"POST /jobs HTTP/1.0\r\nContent-Length: 0\r\n\r\n")
        assert self._read_all(sock).startswith(b"HTTP/1.0 400")
      finally:
        sock.close()


class TestProcessRequestCap:
  def test_over_cap_request_is_refused_without_a_thread(self):
    import socket

    server = _make_server()
    server.logger = MagicMock()
    server._connection_slots = threading.BoundedSemaphore(1)
    server._last_connection_limit_log = 0.0
    server.max_connections = 1
    server._connection_slots.acquire()
    a, b = socket.socketpair()
    try:
      with patch("threading.Thread") as MockThread:
        server.process_request(a, ("10.0.0.1", 1))
      MockThread.assert_not_called()
      assert b.recv(1024).startswith(b"HTTP/1.0 503 Service Unavailable")
    finally:
      b.close()

  def test_slot_released_when_thread_start_fails(self):
    server = _make_server()
    server._connection_slots = threading.BoundedSemaphore(1)
    with patch("socketserver.ThreadingMixIn.process_request", side_effect=RuntimeError("can't start new thread")):
      with pytest.raises(RuntimeError):
        server.process_request(MagicMock(), ("10.0.0.1", 1))
    assert server._connection_slots.acquire(blocking=False) is True


# ---------------------------------------------------------------------------
# TestDaemonServerShutdown
# ---------------------------------------------------------------------------


class TestDaemonServerShutdown:
  def _make_shutdown_server(self):
    server = _make_server()
    mock_pool = MagicMock()
    mock_pool._workers = []
    server.worker_pool = mock_pool
    server.heartbeat_thread = MagicMock()
    server.scanner_thread = MagicMock()
    server.recycle_cleaner_thread = MagicMock()
    server.storage_janitor_thread = MagicMock()
    server.config_watcher_thread = MagicMock()
    server.library_audit_thread = MagicMock()
    server.library_audit_worker_thread = MagicMock()
    server.media_root_monitor = MagicMock()
    server.logger = MagicMock()
    server.hardware = NodeHardware()
    return server

  def test_shutdown_stops_worker_pool(self):
    server = self._make_shutdown_server()
    with patch("http.server.HTTPServer.shutdown"):
      server.shutdown()
    server.worker_pool.stop.assert_called_once()

  def test_shutdown_stops_heartbeat_thread(self):
    server = self._make_shutdown_server()
    with patch("http.server.HTTPServer.shutdown"):
      server.shutdown()
    server.heartbeat_thread.stop.assert_called_once()

  def test_shutdown_stops_scanner_thread(self):
    server = self._make_shutdown_server()
    with patch("http.server.HTTPServer.shutdown"):
      server.shutdown()
    server.scanner_thread.stop.assert_called_once()

  def test_shutdown_joins_heartbeat_and_scanner(self):
    server = self._make_shutdown_server()
    with patch("http.server.HTTPServer.shutdown"):
      server.shutdown()
    server.heartbeat_thread.join.assert_called()
    server.scanner_thread.join.assert_called()

  def test_shutdown_marks_node_offline_when_distributed(self):
    server = self._make_shutdown_server()
    server.job_db.is_distributed = True
    server.node_id = "mynode"
    with patch("http.server.HTTPServer.shutdown"):
      server.shutdown()
    server.job_db.mark_node_offline.assert_called_once_with("mynode")

  def test_shutdown_skips_mark_offline_when_not_distributed(self):
    server = self._make_shutdown_server()
    server.job_db.is_distributed = False
    with patch("http.server.HTTPServer.shutdown"):
      server.shutdown()
    server.job_db.mark_node_offline.assert_not_called()

  def test_shutdown_handles_mark_offline_exception(self):
    server = self._make_shutdown_server()
    server.job_db.is_distributed = True
    server.node_id = "node"
    server.job_db.mark_node_offline.side_effect = RuntimeError("db gone")
    with patch("http.server.HTTPServer.shutdown"):
      server.shutdown()  # must not raise

  def test_shutdown_logs_warning_when_mark_offline_fails(self):
    server = self._make_shutdown_server()
    server.job_db.is_distributed = True
    server.node_id = "node-id-xyz"
    server.job_db.mark_node_offline.side_effect = RuntimeError("connection to dbuser@db.internal failed")
    with patch("http.server.HTTPServer.shutdown"):
      server.shutdown()
    warnings = [c.args[0] for c in server.logger.warning.call_args_list]
    assert any("Could not mark this node offline" in w and w.endswith(": RuntimeError") for w in warnings)
    assert all("dbuser" not in w and "db.internal" not in w for w in warnings)
    assert all("node-id-xyz" not in w for w in warnings)

  def test_drain_deadline_kills_in_flight_jobs(self):
    server = self._make_shutdown_server()
    stuck = MagicMock()
    stuck.is_alive.return_value = True
    stuck.current_job_id = 9
    stuck.worker_id = 1
    server.worker_pool._workers = [stuck]
    with patch("resources.daemon.server.SHUTDOWN_KILL_WAIT_SECONDS", 0):
      remaining = server._drain_workers(0)
    server.worker_pool.abort_all.assert_called_once_with("shutdown")
    assert remaining == [stuck]
    warnings = " ".join(c.args[0] for c in server.logger.warning.call_args_list)
    assert "Drain deadline" in warnings
    assert "did not exit" in warnings

  def test_drain_returns_empty_when_workers_finish(self):
    server = self._make_shutdown_server()
    done = MagicMock()
    done.is_alive.return_value = False
    server.worker_pool._workers = [done]
    assert server._drain_workers(5) == []
    server.worker_pool.abort_all.assert_not_called()

  def test_drain_deadline_uses_job_timeout_plus_grace(self):
    from resources.daemon.server import SHUTDOWN_DRAIN_GRACE_SECONDS, SHUTDOWN_MAX_DRAIN_SECONDS

    server = self._make_shutdown_server()
    w1, w2 = MagicMock(), MagicMock()
    w1.job_timeout_seconds = 100
    w2.job_timeout_seconds = 300
    server.worker_pool._workers = [w1, w2]
    assert server._drain_deadline_seconds() == 300 + SHUTDOWN_DRAIN_GRACE_SECONDS
    w1.job_timeout_seconds = 0
    w2.job_timeout_seconds = 0
    assert server._drain_deadline_seconds() == SHUTDOWN_MAX_DRAIN_SECONDS

  def test_shutdown_waits_for_active_workers(self):
    server = self._make_shutdown_server()
    alive_worker = MagicMock()
    alive_worker.is_alive.side_effect = [True, False]
    alive_worker.current_job_id = 42
    server.worker_pool._workers = [alive_worker]
    with patch("http.server.HTTPServer.shutdown"):
      server.shutdown()
    alive_worker.join.assert_called()


# ---------------------------------------------------------------------------
# TestDaemonServerGracefulRestart
# ---------------------------------------------------------------------------


class TestDaemonServerServiceActions:
  def test_checks_worker_liveness_at_most_every_interval(self):
    server = _make_server()
    server.worker_pool = MagicMock()
    server.logger = MagicMock()
    server.service_actions()
    server.service_actions()
    server.worker_pool.ensure_workers_alive.assert_called_once()

  def test_liveness_errors_are_logged_not_raised(self):
    server = _make_server()
    server.worker_pool = MagicMock()
    server.worker_pool.ensure_workers_alive.side_effect = RuntimeError("boom")
    server.logger = MagicMock()
    server.service_actions()
    server.logger.exception.assert_called_once()


class TestDaemonServerGracefulRestart:
  def _make_restart_server(self):
    server = _make_server()
    mock_pool = MagicMock()
    mock_pool._workers = []
    server.worker_pool = mock_pool
    server.hardware = MagicMock()
    server.heartbeat_thread = MagicMock()
    server.scanner_thread = MagicMock()
    server.recycle_cleaner_thread = MagicMock()
    server.storage_janitor_thread = MagicMock()
    server.config_watcher_thread = MagicMock()
    server.library_audit_thread = MagicMock()
    server.library_audit_worker_thread = MagicMock()
    server.media_root_monitor = MagicMock()
    server.logger = MagicMock()
    server.node_id = "node"
    return server

  def test_graceful_restart_stops_all_components(self):
    server = self._make_restart_server()
    with patch("http.server.HTTPServer.shutdown"), patch("os.execv"):
      server.graceful_restart()
    server.worker_pool.stop.assert_called_once()
    server.heartbeat_thread.stop.assert_called_once()
    server.scanner_thread.stop.assert_called_once()

  def test_graceful_restart_sets_flag_without_execv(self):
    # execv must run on the main thread after serve_forever() returns, not
    # on the helper thread that interpreter shutdown may kill first.
    server = self._make_restart_server()
    with patch("http.server.HTTPServer.shutdown") as mock_shutdown, patch("os.execv") as mock_execv:
      server.graceful_restart()
    assert server.restart_requested is True
    mock_shutdown.assert_called_once()
    mock_execv.assert_not_called()

  def test_exec_restart_flushes_logging_then_execs(self):
    server = self._make_restart_server()
    server.server_close = MagicMock()
    calls = []
    with (
      patch("resources.daemon.server.logging.shutdown", side_effect=lambda: calls.append("logging")),
      patch("os.execv", side_effect=lambda *a: calls.append("execv")) as mock_execv,
      patch("sys.executable", "/usr/bin/python3"),
      patch("sys.argv", ["daemon.py", "--port", "8585"]),
    ):
      server.exec_restart()
    assert calls == ["logging", "execv"]
    server.server_close.assert_called_once()
    mock_execv.assert_called_once_with("/usr/bin/python3", ["/usr/bin/python3", "daemon.py", "--port", "8585"])

  def test_graceful_restart_marks_node_offline_when_distributed(self):
    server = self._make_restart_server()
    server.job_db.is_distributed = True
    with patch("http.server.HTTPServer.shutdown"), patch("os.execv"):
      server.graceful_restart()
    server.job_db.mark_node_offline.assert_called_once_with("node")

  def test_graceful_restart_handles_mark_offline_exception(self):
    server = self._make_restart_server()
    server.job_db.is_distributed = True
    server.job_db.mark_node_offline.side_effect = RuntimeError("db gone")
    with patch("http.server.HTTPServer.shutdown"), patch("os.execv"):
      server.graceful_restart()  # must not raise


# ---------------------------------------------------------------------------
# TestValidateHwaccel — per-backend details
# ---------------------------------------------------------------------------


class TestValidateHwaccelExtra:
  def test_handles_generic_exception_gracefully(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: nvenc\n")
    logger = MagicMock()
    with patch("subprocess.run", side_effect=ValueError("unexpected")):
      _validate_hwaccel(pcm, None, logger)  # must not raise
    messages = [call.args[0] for call in logger.warning.call_args_list]
    assert len(messages) == 1 and "failed" in messages[0]

  def test_skips_a_config_file_that_does_not_exist(self):
    pcm = MagicMock(spec=["get_all_configs"])
    pcm.get_all_configs.return_value = ["/nonexistent/config.yml"]
    logger = MagicMock()
    with patch("subprocess.run") as mock_run:
      _validate_hwaccel(pcm, None, logger)
    mock_run.assert_not_called()
    logger.warning.assert_not_called()

  def test_the_loader_warns_once_about_an_unknown_key_it_does_not_repeat(self, tmp_path):
    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: nvenc\n    not-a-key: 1\n")
    logger = MagicMock()
    with patch("subprocess.run", return_value=_OK):
      _validate_hwaccel(pcm, None, logger)
    logger.warning.assert_not_called()


# ---------------------------------------------------------------------------
# DaemonServer hardware capability probe + fallback counters (Phase 1 T5)
# ---------------------------------------------------------------------------


def _bare_server_with_probe(tmp_path):
  server = object.__new__(DaemonServer)
  server.logger = MagicMock()
  pcm = MagicMock()
  pcm._config_file = str(tmp_path / "sma-ng.yml")
  pcm.default_config = pcm._config_file
  server.path_config_manager = pcm
  return server


class TestProbeHwCapabilities:
  def test_returns_snapshot_when_probe_writes_cache(self, tmp_path):
    server = _bare_server_with_probe(tmp_path)
    cache = tmp_path / "cache" / "hw_capabilities.json"

    def fake_run(argv, **kwargs):
      cache.parent.mkdir(parents=True, exist_ok=True)
      cache.write_text('{"gpu_status": "ok", "selected_backend": "qsv", "capabilities": {"hwaccels": ["qsv"]}}')
      return subprocess.CompletedProcess(argv, 0, "", "")

    with patch("resources.daemon.server.subprocess.run", side_effect=fake_run):
      snap = server._probe_hw_capabilities()
    assert snap["gpu_status"] == "ok"
    assert snap["selected_backend"] == "qsv"
    assert "qsv" in snap["capabilities"]["hwaccels"]

  def test_fail_open_when_probe_launch_errors(self, tmp_path):
    server = _bare_server_with_probe(tmp_path)
    with patch(
      "resources.daemon.server.subprocess.run",
      side_effect=subprocess.TimeoutExpired(cmd="probe", timeout=15),
    ):
      snap = server._probe_hw_capabilities()
    assert snap["gpu_status"] == "unknown"
    assert any("probe_launch_failed" in e for e in snap["errors"])

  def test_fail_open_when_snapshot_unreadable(self, tmp_path):
    server = _bare_server_with_probe(tmp_path)
    cache = tmp_path / "cache" / "hw_capabilities.json"

    def fake_run(argv, **kwargs):
      cache.parent.mkdir(parents=True, exist_ok=True)
      cache.write_text("not json {{{")
      return subprocess.CompletedProcess(argv, 0, "", "")

    with patch("resources.daemon.server.subprocess.run", side_effect=fake_run):
      snap = server._probe_hw_capabilities()
    assert snap["gpu_status"] == "unknown"
    assert any("snapshot_unreadable" in e for e in snap["errors"])


class TestFallbackCountersDup:
  def test_increment_and_summary(self, tmp_path):
    server = _bare_server_with_probe(tmp_path)
    server._fallback_counters_lock = threading.Lock()
    server.fallback_counters = {}
    server.increment_fallback_counter("hw", "sw_decode", "device_open_failed")
    server.increment_fallback_counter("hw", "sw_decode", "device_open_failed")
    server.increment_fallback_counter("sw_decode", "full_sw", "encoder_init_failed")
    summary = server.fallback_summary()
    assert {"from": "hw", "to": "sw_decode", "reason": "device_open_failed", "count": 2} in summary
    assert {
      "from": "sw_decode",
      "to": "full_sw",
      "reason": "encoder_init_failed",
      "count": 1,
    } in summary
