"""GPU detection from the YAML config and matching jobs to capable nodes (SMANG-140): config, wiring and /status."""

import logging
import threading
from unittest import mock

import pytest

from resources.config_loader import ConfigError, ConfigLoader
from resources.config_schema import HWACCEL_ENCODERS
from resources.daemon.config import PathConfigManager
from resources.daemon.hardware import NodeHardware, profile_requirements
from resources.daemon.threads import HeartbeatThread

from .test_handler import _get_response_body, _make_handler


def _cfg(tmp_path, text):
  path = tmp_path / "sma-ng.yml"
  path.write_text(text)
  return ConfigLoader().load(str(path))


class TestRequirementInConfig:
  def test_the_requirement_is_read_per_profile_and_unset_means_any_node(self, tmp_path):
    cfg = _cfg(tmp_path, "profiles:\n  hq:\n    requires-gpu: QSV\n  lq:\n    max-concurrent: 2\n")
    assert profile_requirements(cfg) == {"hq": "qsv"}
    assert cfg.profiles["lq"].requires_gpu is None

  def test_an_unknown_backend_is_rejected_at_validation(self, tmp_path):
    with pytest.raises(ConfigError, match="requires-gpu"):
      _cfg(tmp_path, "profiles:\n  hq:\n    requires-gpu: cuda\n")

  def test_every_existing_backend_name_is_accepted(self, tmp_path):
    for name in HWACCEL_ENCODERS:
      assert profile_requirements(_cfg(tmp_path, "profiles:\n  p:\n    requires-gpu: %s\n" % name)) == {"p": name}

  def test_the_requirement_is_never_inferred_from_gpu(self, tmp_path):
    cfg = _cfg(tmp_path, "base:\n  video:\n    gpu: qsv\nprofiles:\n  hq:\n    video:\n      gpu: nvenc\n")
    assert profile_requirements(cfg) == {}

  def test_the_manager_exposes_the_requirements(self, tmp_path):
    (tmp_path / "sma-ng.yml").write_text("profiles:\n  hq:\n    requires-gpu: vaapi\n")
    pcm = PathConfigManager(str(tmp_path / "sma-ng.yml"), persist_node_id=False)
    assert pcm.profile_hardware_requirements() == {"hq": "vaapi"}

  def test_the_manager_has_no_requirements_without_a_config(self, tmp_path):
    assert PathConfigManager(str(tmp_path / "none.yml"), persist_node_id=False).profile_hardware_requirements() == {}

  def test_the_sample_shows_the_key_only_as_a_comment(self):
    from pathlib import Path

    sample = (Path(__file__).resolve().parent.parent / "setup" / "sma-ng.yml.sample").read_text()
    assert "# requires-gpu: qsv" in sample
    assert "\n    requires-gpu:" not in sample

  def test_what_to_probe_covers_base_profiles_codecs_and_requirements(self, tmp_path):
    cfg = _cfg(tmp_path, "base:\n  video:\n    gpu: qsv\nprofiles:\n  a:\n    video:\n      codec: [h265_nvenc]\n  b:\n    requires-gpu: vaapi\n")
    from resources.daemon.hardware import probe_targets

    assert list(probe_targets(cfg)) == ["qsv", "nvenc", "vaapi"]

  def test_a_profile_that_cannot_be_merged_fails_only_the_backend_it_requires(self, tmp_path):
    from resources.daemon.server import _validate_hwaccel

    path = tmp_path / "sma-ng.yml"
    path.write_text("base:\n  video:\n    gpu: qsv\nprofiles:\n  plain: {}\n  broken:\n    requires-gpu: vaapi\n  good:\n    requires-gpu: nvenc\n  also:\n    requires-gpu: vaapi\n")
    pcm = PathConfigManager(str(path), persist_node_id=False)
    real = ConfigLoader.apply_profile

    def apply(self, cfg, name):
      if name in ("plain", "broken"):
        raise ValueError("secret detail")
      return real(self, cfg, name)

    hw, logger = NodeHardware(), mock.MagicMock()
    with mock.patch.object(ConfigLoader, "apply_profile", apply), mock.patch("resources.daemon.server.subprocess.run", return_value=mock.MagicMock(returncode=0)):
      _validate_hwaccel(pcm, None, logger, hardware=hw)
    assert hw.probed() == {"qsv": True, "nvenc": True, "vaapi": False}
    assert hw.backends() == ["qsv", "nvenc"]
    warnings = [c.args[0] for c in logger.warning.call_args_list]
    assert len(warnings) == 2 and "'plain'" in warnings[0] and "'broken'" in warnings[1]
    assert not any("secret detail" in w or "\n" in w for w in warnings)


class TestNodeHardware:
  def test_the_backends_are_unknown_until_the_check_finishes(self):
    hw = NodeHardware()
    assert hw.backends() is None and hw.display() == ""
    hw.record("qsv", True)
    assert hw.backends() is None
    hw.complete()
    assert hw.backends() == ["qsv"] and hw.display() == "qsv"

  def test_only_backends_that_passed_are_advertised(self):
    hw = NodeHardware()
    hw.record("qsv", False)
    hw.record("vaapi", True)
    hw.complete()
    assert hw.backends() == ["vaapi"] and hw.probed() == {"qsv": False, "vaapi": True}


class TestHeartbeatAdvertisesTheResult:
  def _thread(self, db, hardware):
    return HeartbeatThread(
      job_db=db,
      node_id="n",
      host="h",
      worker_count=1,
      server=mock.MagicMock(),
      interval=5,
      stale_seconds=60,
      logger=logging.getLogger("t"),
      started_at=None,
      hardware=hardware,
    )

  def _beat(self, thread):
    thread.job_db.poll_node_command.return_value = None
    thread.job_db.recover_stale_nodes.return_value = []
    thread._stop_event.wait = lambda timeout=None: setattr(thread, "running", False)
    thread.run()
    return thread.job_db.heartbeat.call_args.kwargs

  def test_it_reports_what_the_check_found_even_when_it_finishes_after_the_thread_started(self):
    db = mock.MagicMock()
    hw = NodeHardware()
    thread = self._thread(db, hw)
    assert self._beat(thread)["hwaccel_backends"] is None
    thread.running = True
    hw.record("qsv", True)
    hw.complete()
    kwargs = self._beat(thread)
    assert kwargs["hwaccel_backends"] == ["qsv"] and kwargs["hwaccel"] == "qsv"

  def test_the_job_kinds_capability_is_still_reported(self):
    from resources.daemon import job_kinds

    kwargs = self._beat(self._thread(mock.MagicMock(), NodeHardware()))
    assert kwargs["capabilities"] == job_kinds.CAPABILITY


class TestWorkerPassesTheHardwareToTheDatabase:
  def _worker(self, requirements, hardware):
    from .test_worker import _make_worker

    db = mock.MagicMock()
    worker = _make_worker(job_db=db)
    worker.path_config_manager.profile_hardware_requirements.return_value = requirements
    worker.hardware = hardware
    return worker, db

  def test_the_claim_carries_the_requirements_and_the_nodes_backends(self):
    hw = NodeHardware()
    hw.record("qsv", True)
    hw.complete()
    worker, db = self._worker({"hq": "qsv"}, hw)
    db.claim_next_job.side_effect = lambda *a, **k: setattr(worker, "running", False)
    worker.job_event.set()
    worker.run()
    kwargs = db.claim_next_job.call_args.kwargs
    assert kwargs["profile_hardware"] == {"hq": "qsv"} and kwargs["hardware_backends"] == ["qsv"]

  def test_unfinished_detection_passes_unknown_backends(self):
    worker, db = self._worker({"hq": "qsv"}, NodeHardware())
    db.claim_next_job.side_effect = lambda *a, **k: setattr(worker, "running", False)
    worker.job_event.set()
    worker.run()
    assert db.claim_next_job.call_args.kwargs["hardware_backends"] is None

  def test_no_requirements_pass_nothing(self):
    worker, db = self._worker({}, NodeHardware())
    db.claim_next_job.side_effect = lambda *a, **k: setattr(worker, "running", False)
    worker.job_event.set()
    worker.run()
    assert db.claim_next_job.call_args.kwargs["profile_hardware"] is None

  def test_the_handover_carries_the_requirements(self, tmp_path):
    worker, db = self._worker({"hq": "qsv"}, NodeHardware())
    worker.process_job({"id": 1, "path": str(tmp_path / "gone.mkv"), "config": "/c.yml", "args": None})
    assert db.hand_over_job.call_args.kwargs["profile_hardware"] == {"hq": "qsv"}


class TestStatusCountsUnrunnableJobs:
  def _status(self, **setup):
    h = _make_handler()
    h.server.path_config_manager.profile_hardware_requirements.return_value = {"hq": "qsv"}
    h.server.hardware.backends.return_value = ["qsv"]
    for name, value in setup.items():
      getattr(h.server.job_db, name).return_value = value
    h._get_status()
    return h, _get_response_body(h)

  def test_the_authenticated_status_reports_the_count(self):
    h, body = self._status(count_pending_unrunnable=4)
    assert body["pending_unrunnable"] == 4
    args = h.server.job_db.count_pending_unrunnable.call_args
    assert args.args[0] == {"hq": "qsv"} and args.kwargs["hardware_backends"] == ["qsv"]

  def test_a_database_error_leaves_the_field_out_and_status_still_answers(self):
    h = _make_handler()
    h.server.job_db.count_pending_unrunnable.side_effect = RuntimeError("db down")
    h._get_status()
    assert h._response_code == 200 and "pending_unrunnable" not in _get_response_body(h)

  def test_the_unauthenticated_view_never_shows_it(self):
    h = _make_handler(api_key="secret")
    h.client_address = ("192.0.2.9", 1)
    h._get_status()
    assert "pending_unrunnable" not in _get_response_body(h)


class TestServerWiring:
  def _reload_server(self):
    from resources.daemon.server import DaemonServer

    server = object.__new__(DaemonServer)
    server.hardware = NodeHardware()
    server.path_config_manager = mock.MagicMock()
    server.path_config_manager.ffmpeg_dir = "/pcm/bin"
    server.logger = mock.MagicMock()
    server._cli_ffmpeg_dir = None
    server.worker_pool = mock.MagicMock()
    return server

  def test_a_reload_probes_off_the_calling_thread_and_resolves_the_ffmpeg_directory_when_it_runs(self):
    server = self._reload_server()
    seen = {}
    ran = threading.Event()

    def fake_validate(pcm, ffmpeg_dir, logger, hardware=None):
      seen["thread"] = threading.current_thread()
      seen["hardware"] = hardware
      seen["ffmpeg_dir"] = ffmpeg_dir() if callable(ffmpeg_dir) else ffmpeg_dir
      ran.set()

    with mock.patch("resources.daemon.server._validate_hwaccel", fake_validate):
      server._reprobe_hardware()
      assert ran.wait(timeout=5)
      server._hardware_thread.join(timeout=5)
    assert seen["hardware"] is server.hardware
    assert seen["thread"] is not threading.main_thread()
    assert seen["ffmpeg_dir"] == "/pcm/bin"
    server.worker_pool.notify.assert_called_once()

  def test_a_crashing_reload_check_is_caught_logged_once_and_still_wakes_the_workers(self):
    server = self._reload_server()
    with mock.patch("resources.daemon.server._validate_hwaccel", side_effect=RuntimeError("boom")):
      server._reprobe_hardware()
      server._hardware_thread.join(timeout=5)
    server.logger.warning.assert_called_once()
    assert "boom" not in server.logger.warning.call_args[0][0]
    server.worker_pool.notify.assert_called_once()

  def test_the_pool_gives_each_worker_the_hardware_holder(self):
    from resources.daemon.worker import WorkerPool

    hw = NodeHardware()
    pool = WorkerPool(
      worker_count=2,
      job_db=mock.MagicMock(),
      path_config_manager=mock.MagicMock(),
      config_log_manager=mock.MagicMock(),
      config_lock_manager=mock.MagicMock(),
      logger=mock.MagicMock(),
      hardware=hw,
    )
    try:
      assert all(w.hardware is hw for w in pool._workers)
    finally:
      pool.stop()


class TestStartupCheckRunsInTheBackground:
  def test_serving_starts_and_the_signal_handlers_are_installed_before_the_check_finishes(self):
    import signal

    import daemon as daemon_entry

    from .test_daemon_entry import _make_pcm

    order = []
    release = threading.Event()
    started = threading.Event()
    server = mock.MagicMock()
    server.restart_requested = False
    server.hardware = NodeHardware()

    def slow_check(*args, **kwargs):
      started.set()
      order.append("check")
      assert release.wait(timeout=10)
      return "qsv"

    def serve():
      assert started.wait(timeout=5)
      order.append("serve")
      assert server.hardware.backends() is None, "unknown until the check ends: nothing that needs hardware is claimed"

    server.serve_forever.side_effect = serve
    with (
      mock.patch("sys.argv", ["daemon.py"]),
      mock.patch("daemon.PathConfigManager", return_value=_make_pcm(db_url="postgresql://localhost/sma")),
      mock.patch("daemon.ConfigLogManager", return_value=mock.MagicMock()),
      mock.patch("daemon.ConfigLockManager", return_value=mock.MagicMock()),
      mock.patch("daemon.PostgreSQLJobDatabase", return_value=mock.MagicMock()),
      mock.patch("daemon.DaemonServer", return_value=server),
      mock.patch("daemon._validate_hwaccel", side_effect=slow_check),
      mock.patch("daemon.signal.signal", side_effect=lambda sig, h: order.append(sig)),
    ):
      daemon_entry.main()
    assert order.index(signal.SIGTERM) < order.index("serve")
    assert order.index(signal.SIGHUP) < order.index("check") or order.index(signal.SIGHUP) < order.index("serve")
    release.set()

  def test_when_the_check_ends_the_workers_are_woken(self):
    import daemon as daemon_entry

    server = mock.MagicMock()
    server.hardware = NodeHardware()
    with mock.patch("daemon._validate_hwaccel") as check:
      daemon_entry._start_hardware_check(server, mock.MagicMock(), None, mock.MagicMock()).join(timeout=5)
    check.assert_called_once()
    assert check.call_args.kwargs["hardware"] is server.hardware
    server.notify_workers.assert_called_once()

  def test_a_crashing_check_still_ends_with_a_known_empty_result_and_wakes_the_workers(self):
    import daemon as daemon_entry

    server = mock.MagicMock()
    server.hardware = NodeHardware()
    log = mock.MagicMock()
    with mock.patch("daemon._validate_hwaccel", side_effect=RuntimeError("boom")):
      daemon_entry._start_hardware_check(server, mock.MagicMock(), None, log).join(timeout=5)
    assert server.hardware.backends() == []
    server.notify_workers.assert_called_once()
    log.warning.assert_called_once()


class TestShutdownDuringTheCheck:
  def test_a_cancelled_check_stops_before_the_next_probe_and_leaves_the_result_unknown(self, tmp_path):
    from resources.daemon.server import _validate_hwaccel

    from .test_server import _OK, _yaml_pcm

    pcm = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: qsv\nprofiles:\n  a:\n    requires-gpu: nvenc\n")
    hw = NodeHardware()

    def first_probe(*args, **kwargs):
      hw.cancel()
      return _OK

    with mock.patch("subprocess.run", side_effect=first_probe) as run:
      _validate_hwaccel(pcm, None, mock.MagicMock(), hardware=hw)
    run.assert_called_once()
    assert hw.backends() is None

  @pytest.mark.parametrize("stop", ["shutdown", "graceful_restart"])
  def test_stopping_or_restarting_the_server_cancels_the_check_before_the_drain(self, stop):
    from resources.daemon.server import DaemonServer

    server = object.__new__(DaemonServer)
    server.hardware = NodeHardware()
    server.logger = mock.MagicMock()
    cancelled_at_drain = []
    server._stop_and_drain = lambda action: cancelled_at_drain.append(server.hardware.cancelled())
    with mock.patch("http.server.HTTPServer.shutdown"):
      getattr(server, stop)()
    assert cancelled_at_drain == [True]


class TestAnOlderCheckCannotOverwriteANewerResult:
  def _race(self, tmp_path, dynamic_dir=False):
    from resources.daemon.server import _validate_hwaccel

    from .test_server import _OK, _yaml_pcm

    old = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: qsv\n")._cfg
    new = _yaml_pcm(tmp_path, "base:\n  video:\n    gpu: nvenc\n")._cfg
    read = threading.Event()

    class Manager:
      current = old

      @property
      def _cfg(self):
        read.set()
        return self.current

    manager = Manager()
    hw = NodeHardware()
    seen = []
    state = {"dir": "/old/bin"}
    ffmpeg_dir = (lambda: state["dir"]) if dynamic_dir else ""

    def run(argv, **kwargs):
      seen.append((argv, kwargs["env"]["PATH"]))
      return _OK

    with mock.patch("subprocess.run", side_effect=run):
      with hw.probe_lock:  # a newer check is still running when the older one starts
        worker = threading.Thread(target=_validate_hwaccel, args=(manager, ffmpeg_dir, mock.MagicMock()), kwargs={"hardware": hw})
        worker.start()
        read.wait(timeout=0.3)  # an unfixed check reads the old config here, before it waits for the lock
        manager.current = new  # the reload that makes the old config stale
        state["dir"] = "/new/bin"
      worker.join(timeout=10)
    return hw, seen

  def test_a_check_that_gets_the_lock_last_reads_the_current_config(self, tmp_path):
    hw, seen = self._race(tmp_path)
    assert hw.probed() == {"nvenc": True}
    assert len(seen) == 1 and "h264_nvenc" in seen[0][0]

  def test_a_check_that_gets_the_lock_last_resolves_the_ffmpeg_directory_then(self, tmp_path):
    _, seen = self._race(tmp_path, dynamic_dir=True)
    assert len(seen) == 1 and seen[0][1].startswith("/new/bin")
