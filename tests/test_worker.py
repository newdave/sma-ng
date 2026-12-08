"""Tests for resources/daemon/worker.py - HMS helpers and ConversionWorker logic."""

import json
import logging
import os
import threading
import time
import unittest.mock as mock

import pytest

from resources.daemon.db import NO_CLAIM_TOKEN
from resources.daemon.worker import (
  ConversionWorker,
  WorkerPool,
  _hms_to_seconds,
  _seconds_to_hms,
)

# ---------------------------------------------------------------------------
# Pure-function tests
# ---------------------------------------------------------------------------


class TestHmsToSeconds:
  """Tests for _hms_to_seconds(h, m, s)."""

  def test_one_hour(self):
    assert _hms_to_seconds(1, 0, 0) == 3600.0

  def test_one_minute(self):
    assert _hms_to_seconds(0, 1, 0) == 60.0

  def test_thirty_seconds(self):
    assert _hms_to_seconds(0, 0, 30) == 30.0

  def test_fractional_seconds(self):
    assert _hms_to_seconds(0, 0, "30.5") == pytest.approx(30.5)

  def test_combined(self):
    # 1h 2m 3s = 3723 seconds
    assert _hms_to_seconds(1, 2, 3) == pytest.approx(3723.0)

  def test_string_inputs(self):
    assert _hms_to_seconds("01", "02", "03") == pytest.approx(3723.0)

  def test_zero(self):
    assert _hms_to_seconds(0, 0, 0) == 0.0

  def test_large_hours(self):
    # 99 hours
    assert _hms_to_seconds(99, 0, 0) == 99 * 3600.0

  def test_ffmpeg_style_duration(self):
    # Duration line from FFmpeg: "01:23:45"
    h, m, s = "01", "23", "45"
    assert _hms_to_seconds(h, m, s) == pytest.approx(5025.0)


class TestSecondsToHms:
  """Tests for _seconds_to_hms(secs)."""

  def test_one_hour(self):
    assert _seconds_to_hms(3600) == "01:00:00"

  def test_one_minute(self):
    assert _seconds_to_hms(60) == "00:01:00"

  def test_one_second(self):
    assert _seconds_to_hms(1) == "00:00:01"

  def test_zero(self):
    assert _seconds_to_hms(0) == "00:00:00"

  def test_negative_clamps_to_zero(self):
    assert _seconds_to_hms(-99) == "00:00:00"

  def test_mixed(self):
    # 1h 30m 5s = 5405 seconds
    assert _seconds_to_hms(5405) == "01:30:05"

  def test_more_than_24_hours(self):
    # 25 hours = 90000 seconds
    assert _seconds_to_hms(90000) == "25:00:00"

  def test_fractional_truncates(self):
    assert _seconds_to_hms(3661.9) == "01:01:01"

  def test_padding(self):
    # single-digit h/m/s must be zero-padded
    assert _seconds_to_hms(3661) == "01:01:01"


class TestHmsRoundtrip:
  """Round-trip: _seconds_to_hms(_hms_to_seconds(h, m, s)) == original."""

  @pytest.mark.parametrize(
    "hms",
    ["00:00:00", "00:01:30", "01:23:45", "10:00:00", "99:59:59"],
  )
  def test_roundtrip(self, hms):
    h, m, s = hms.split(":")
    assert _seconds_to_hms(_hms_to_seconds(h, m, s)) == hms


# ---------------------------------------------------------------------------
# ConversionWorker helpers
# ---------------------------------------------------------------------------


def _make_worker(job_db=None, lock_mgr=None):
  """Build a ConversionWorker with all dependencies mocked out."""
  if job_db is None:
    job_db = mock.MagicMock()
  if lock_mgr is None:
    lock_mgr = mock.MagicMock()
  path_cfg = mock.MagicMock()
  log_mgr = mock.MagicMock()
  # get_logger must return something with .info/.error/.exception/.debug
  log_mgr.get_logger.return_value = logging.getLogger("test.worker")
  log_mgr.get_log_file.return_value = "/tmp/test.log"
  logger = logging.getLogger("test.worker")
  return ConversionWorker(
    worker_id=1,
    job_db=job_db,
    path_config_manager=path_cfg,
    config_log_manager=log_mgr,
    config_lock_manager=lock_mgr,
    logger=logger,
  )


class TestConversionWorkerProcessJob:
  """Unit tests for ConversionWorker.process_job() — no real subprocess."""

  def test_fails_when_path_missing(self, tmp_path):
    db = mock.MagicMock()
    worker = _make_worker(job_db=db)
    job = {"id": 1, "path": str(tmp_path / "missing.mkv"), "config": "/cfg.ini", "args": None}
    worker.process_job(job)
    db.fail_job.assert_called_once_with(1, "Path does not exist", failure_category="source_media", failure_cause="path_missing", node_id=worker.node_id, claim_token=NO_CLAIM_TOKEN)

  def test_skips_cancelled_job_before_start(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "cancelled"}
    lock_mgr = mock.MagicMock()
    worker = _make_worker(job_db=db, lock_mgr=lock_mgr)
    job = {"id": 2, "path": str(media), "config": "/cfg.ini", "args": None}
    worker.process_job(job)
    db.fail_job.assert_not_called()
    db.complete_job.assert_not_called()
    # Lock must never be acquired if the job was already cancelled
    lock_mgr.acquire.assert_not_called()

  def test_skips_cancelled_job_after_lock_acquired(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    # First get_job (before lock): running; second (after lock): cancelled
    db.get_job_status.side_effect = [{"status": "running"}, {"status": "cancelled"}]
    lock_mgr = mock.MagicMock()
    worker = _make_worker(job_db=db, lock_mgr=lock_mgr)
    job = {"id": 3, "path": str(media), "config": "/cfg.ini", "args": None}
    worker.process_job(job)
    db.fail_job.assert_not_called()
    db.complete_job.assert_not_called()
    lock_mgr.release.assert_called_once()

  def test_completes_job_on_successful_conversion(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    worker._run_conversion = mock.MagicMock(return_value=(True, None, None))
    job = {"id": 4, "path": str(media), "config": "/cfg.ini", "args": None}
    worker.process_job(job)
    db.complete_job.assert_called_once()
    assert db.complete_job.call_args[0][0] == 4
    db.fail_job.assert_not_called()

  def test_fails_job_on_failed_conversion(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    worker._run_conversion = mock.MagicMock(return_value=(False, None, None))
    media.write_bytes(b"x" * 1234)
    job = {"id": 5, "path": str(media), "config": "/cfg.ini", "args": None}
    worker.process_job(job)
    # The source size is kept on failure so the job still shows what it started from.
    db.fail_job.assert_called_once_with(
      5,
      "Conversion process failed",
      failure_category="system",
      failure_cause="process_failed",
      node_id=worker.node_id,
      claim_token=NO_CLAIM_TOKEN,
      telemetry={},
      source_duration_seconds=None,
      input_size=1234,
    )
    db.complete_job.assert_not_called()

  def test_does_not_overwrite_cancelled_status_after_failed_conversion(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    # pre-lock and post-lock get_job_status: running; post-conversion: cancelled
    db.get_job_status.side_effect = [
      {"status": "running"},
      {"status": "running"},
      {"status": "cancelled"},
    ]
    worker = _make_worker(job_db=db)
    worker._run_conversion = mock.MagicMock(return_value=(False, None, None))
    job = {"id": 6, "path": str(media), "config": "/cfg.ini", "args": None}
    worker.process_job(job)
    db.fail_job.assert_not_called()
    db.complete_job.assert_not_called()

  def test_lock_always_released_on_exception(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    lock_mgr = mock.MagicMock()
    worker = _make_worker(job_db=db, lock_mgr=lock_mgr)
    worker._run_conversion = mock.MagicMock(side_effect=RuntimeError("boom"))
    job = {"id": 7, "path": str(media), "config": "/cfg.ini", "args": None}
    worker.process_job(job)
    lock_mgr.release.assert_called_once()
    db.fail_job.assert_called_once()

  def test_parses_json_args(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    captured = {}

    def fake_run(job_id, path, config, args):
      captured["args"] = args
      return (True, None, None)

    worker._run_conversion = fake_run
    job = {"id": 8, "path": str(media), "config": "/cfg.ini", "args": '["-tmdb", "603"]'}
    worker.process_job(job)
    assert captured["args"] == ["-tmdb", "603"]

  def test_invalid_json_args_fail_job_without_running_conversion(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    worker = _make_worker(job_db=db)
    worker._run_conversion = mock.MagicMock()
    job = {"id": 8, "path": str(media), "config": "/cfg.ini", "args": '["-tmdb", '}
    worker.process_job(job)
    db.fail_job.assert_called_once_with(8, "Invalid job args", failure_category="config", failure_cause="invalid_args", node_id=worker.node_id, claim_token=NO_CLAIM_TOKEN)
    worker._run_conversion.assert_not_called()
    assert worker.current_job_id is None

  def test_null_args_becomes_empty_list(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    captured = {}

    def fake_run(job_id, path, config, args):
      captured["args"] = args
      return (True, None, None)

    worker._run_conversion = fake_run
    job = {"id": 9, "path": str(media), "config": "/cfg.ini", "args": None}
    worker.process_job(job)
    assert captured["args"] == []

  def test_current_job_id_cleared_after_completion(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    worker._run_conversion = mock.MagicMock(return_value=(True, None, None))
    job = {"id": 10, "path": str(media), "config": "/cfg.ini", "args": None}
    worker.process_job(job)
    assert worker.current_job_id is None

  def test_current_job_id_cleared_after_failure(self, tmp_path):
    db = mock.MagicMock()
    worker = _make_worker(job_db=db)
    job = {"id": 11, "path": "/nonexistent/file.mkv", "config": "/cfg.ini", "args": None}
    worker.process_job(job)
    assert worker.current_job_id is None


# ---------------------------------------------------------------------------
# ConversionWorker.stop
# ---------------------------------------------------------------------------


class TestConversionWorkerStop:
  def test_stop_sets_running_false(self):
    worker = _make_worker()
    worker.stop()
    assert worker.running is False

  def test_stop_sets_job_event(self):
    worker = _make_worker()
    worker.stop()
    assert worker.job_event.is_set()


class TestIngestFfmpegStderrSidecars:
  """Worker ingests ffmpeg stderr sidecars into the DB on job failure."""

  def test_concatenates_sidecars_oldest_first_and_deletes(self, tmp_path, monkeypatch):
    import os

    monkeypatch.setattr("resources.daemon.worker.FFMPEG_STDERR_DIR", str(tmp_path))
    # Create two sidecars for job 42 with distinct mtimes
    older = tmp_path / "ffmpeg.job42.20240101-000000.stderr.log"
    older.write_text("OLDER OUTPUT")
    os.utime(older, (1000, 1000))
    newer = tmp_path / "ffmpeg.job42.20240101-000005.stderr.log"
    newer.write_text("NEWER OUTPUT")
    os.utime(newer, (2000, 2000))
    # Unrelated job, must not be touched
    other = tmp_path / "ffmpeg.job99.20240101-000000.stderr.log"
    other.write_text("OTHER JOB")

    db = mock.MagicMock()
    worker = _make_worker(job_db=db)
    worker._ingest_ffmpeg_stderr_sidecars(42)

    db.update_job_ffmpeg_stderr.assert_called_once()
    args, _ = db.update_job_ffmpeg_stderr.call_args
    assert args[0] == 42
    assert args[1].startswith("OLDER OUTPUT")
    assert "NEWER OUTPUT" in args[1]
    assert args[1].index("OLDER OUTPUT") < args[1].index("NEWER OUTPUT")
    assert not older.exists()
    assert not newer.exists()
    assert other.exists()

  def test_no_sidecars_is_noop(self, tmp_path, monkeypatch):
    monkeypatch.setattr("resources.daemon.worker.FFMPEG_STDERR_DIR", str(tmp_path))
    db = mock.MagicMock()
    worker = _make_worker(job_db=db)
    worker._ingest_ffmpeg_stderr_sidecars(7)
    db.update_job_ffmpeg_stderr.assert_not_called()

  def test_db_without_method_skips_silently(self, tmp_path, monkeypatch):
    monkeypatch.setattr("resources.daemon.worker.FFMPEG_STDERR_DIR", str(tmp_path))
    sidecar = tmp_path / "ffmpeg.job5.20240101-000000.stderr.log"
    sidecar.write_text("payload")
    db = mock.MagicMock(spec=[])  # no update_job_ffmpeg_stderr attribute
    worker = _make_worker(job_db=db)
    worker._ingest_ffmpeg_stderr_sidecars(5)
    # Sidecar not deleted because DB cannot accept the ingest
    assert sidecar.exists()

  def test_failed_job_triggers_ingestion(self, tmp_path, monkeypatch):
    monkeypatch.setattr("resources.daemon.worker.FFMPEG_STDERR_DIR", str(tmp_path))
    sidecar = tmp_path / "ffmpeg.job8.20240101-000000.stderr.log"
    sidecar.write_text("ffmpeg failure stderr")

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    worker._run_conversion = mock.MagicMock(return_value=(False, None, None))
    worker.process_job({"id": 8, "path": str(media), "config": "/cfg.ini", "args": None})

    db.fail_job.assert_called_once_with(
      8,
      "Conversion process failed",
      failure_category="system",
      failure_cause="process_failed",
      node_id=worker.node_id,
      claim_token=NO_CLAIM_TOKEN,
      telemetry={},
      source_duration_seconds=None,
      input_size=0,
    )
    db.update_job_ffmpeg_stderr.assert_called_once()
    args, _ = db.update_job_ffmpeg_stderr.call_args
    assert args[0] == 8
    assert "ffmpeg failure stderr" in args[1]
    assert not sidecar.exists()


# ---------------------------------------------------------------------------
# ConversionWorker._run_conversion_inner
# ---------------------------------------------------------------------------


def _make_fake_process(stdout_lines, returncode=0):
  proc = mock.MagicMock()
  proc.stdout = iter(line + "\n" for line in stdout_lines)
  proc.returncode = returncode
  proc.wait.return_value = None
  return proc


class TestRunConversionInner:
  def test_build_progress_payload_returns_structured_data(self):
    worker = _make_worker()
    payload = worker._build_progress_payload(
      "frame=  100 fps= 25 speed=1.50x time=00:01:00 size=  5000kB",
      mock.Mock(group=mock.Mock(return_value="00:01:00")),
      600.0,
      0.0,
      10.0,
    )
    assert payload == {
      "elapsed": "00:00:10",
      "timecode": "00:01:00",
      "fps": 25.0,
      "speed": "1.50x",
      "percent": 10.0,
      "remaining": "00:06:00",
    }

  def test_returns_true_on_zero_exit(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    worker.job_timeout_seconds = 0
    proc = _make_fake_process([], returncode=0)
    with mock.patch("subprocess.Popen", return_value=proc):
      result = worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert result[0] is True

  def test_returns_false_on_nonzero_exit(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    proc = _make_fake_process([], returncode=1)
    with mock.patch("subprocess.Popen", return_value=proc):
      result = worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert result[0] is False

  def test_returns_false_on_popen_exception(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    with mock.patch("subprocess.Popen", side_effect=OSError("no such file")):
      result = worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert result[0] is False

  def test_prepends_ffmpeg_dir_to_path(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    worker.ffmpeg_dir = "/custom/ffmpeg"
    proc = _make_fake_process([], returncode=0)
    captured_env = {}

    def fake_popen(cmd, **kwargs):
      captured_env.update(kwargs.get("env", {}))
      return proc

    with mock.patch("subprocess.Popen", side_effect=fake_popen):
      worker._run_conversion_inner(1, str(media), "/cfg.ini", [])

    assert captured_env["PATH"].startswith("/custom/ffmpeg")

  def test_parses_ffmpeg_duration_line(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    worker.progress_log_interval = 0
    duration_line = "  Duration: 01:30:00, start: 0.000000, bitrate: 5000 kb/s"
    progress_line = "frame=  100 fps= 25 speed=1.00x time=00:01:00 size=  5000kB"
    proc = _make_fake_process([duration_line, progress_line], returncode=0)
    with mock.patch("subprocess.Popen", return_value=proc):
      result = worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert result[0] is True

  def test_completion_log_uses_final_output_marker(self, tmp_path):
    """When manual.py emits SMA_FINAL_OUTPUT, the worker's completion
    log line should reference the final output path, not the original
    input path."""
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    config_logger = mock.MagicMock()
    worker.config_log_manager.get_logger.return_value = config_logger
    final = "/library/Movies/Movie (2024) [WEB-DL][x265].mp4"
    proc = _make_fake_process([f"SMA_FINAL_OUTPUT: {final}"], returncode=0)
    with mock.patch("subprocess.Popen", return_value=proc):
      result = worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert result[0] is True
    completion_calls = [c for c in config_logger.info.call_args_list if "completed successfully" in str(c)]
    assert completion_calls, "expected a 'completed successfully' log line"
    assert final in str(completion_calls[-1])
    assert str(media) not in str(completion_calls[-1])

  def test_completion_log_falls_back_to_input_path_without_marker(self, tmp_path):
    """No SMA_FINAL_OUTPUT marker (e.g. older manual.py) → log the input
    path the way it always has."""
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    config_logger = mock.MagicMock()
    worker.config_log_manager.get_logger.return_value = config_logger
    proc = _make_fake_process(["some unrelated log line"], returncode=0)
    with mock.patch("subprocess.Popen", return_value=proc):
      worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    completion_calls = [c for c in config_logger.info.call_args_list if "completed successfully" in str(c)]
    assert completion_calls
    assert str(media) in str(completion_calls[-1])

  def test_logs_periodic_progress_updates(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    worker.progress_log_interval = 5
    config_logger = mock.MagicMock()
    worker.config_log_manager.get_logger.return_value = config_logger
    duration_line = "  Duration: 00:10:00, start: 0.000000, bitrate: 5000 kb/s"
    progress_line = "frame=  100 fps= 25 speed=1.50x time=00:01:00 size=  5000kB"
    proc = _make_fake_process([duration_line, progress_line], returncode=0)

    # time.monotonic is process-global, so watchdog or other background threads
    # (including ones leaked by earlier tests) read it too. Script the values
    # for this thread only and defer every other caller to the real clock.
    real_monotonic = time.monotonic
    test_thread = threading.get_ident()
    scripted = iter([0.0, 10.0])

    def fake_monotonic():
      if threading.get_ident() != test_thread:
        return real_monotonic()
      return next(scripted, 10.0)

    with mock.patch("subprocess.Popen", return_value=proc), mock.patch("resources.daemon.worker._JobWatchdog"):
      with mock.patch("resources.daemon.worker.time.monotonic", side_effect=fake_monotonic):
        result = worker._run_conversion_inner(1, str(media), "/cfg.ini", [])

    assert result[0] is True

    progress_logs = [call.args[0] for call in config_logger.info.call_args_list if call.args and isinstance(call.args[0], str) and call.args[0].startswith("Progress: ")]
    assert progress_logs

    payload = json.loads(progress_logs[0].split("Progress: ", 1)[1])
    assert payload["elapsed"] == "00:00:10"
    assert payload["timecode"] == "00:01:00"
    assert payload["fps"] == 25.0
    assert payload["speed"] == "1.50x"
    assert payload["percent"] == 10.0
    assert payload["remaining"] == "00:06:00"

  def test_empty_lines_are_skipped(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    proc = _make_fake_process(["", "   ", ""], returncode=0)
    with mock.patch("subprocess.Popen", return_value=proc):
      result = worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert result[0] is True

  def test_cleans_up_job_processes_on_completion(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    job_procs = {}
    worker = _make_worker()
    worker._job_processes = job_procs
    proc = _make_fake_process([], returncode=0)
    with mock.patch("subprocess.Popen", return_value=proc):
      worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert 1 not in job_procs

  def test_cleans_up_job_progress_on_completion(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    job_progress = {}
    worker = _make_worker()
    worker._job_progress = job_progress
    progress_line = "frame=   1 fps=25 time=00:00:01"
    proc = _make_fake_process([progress_line], returncode=0)
    with mock.patch("subprocess.Popen", return_value=proc):
      worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert 1 not in job_progress

  def test_extra_args_appended_to_command(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    captured_cmd = []

    proc = _make_fake_process([], returncode=0)

    def fake_popen(cmd, **kwargs):
      captured_cmd.extend(cmd)
      return proc

    with mock.patch("subprocess.Popen", side_effect=fake_popen):
      worker._run_conversion_inner(1, str(media), "/cfg.ini", ["-tmdb", "603"])

    assert "-tmdb" in captured_cmd
    assert "603" in captured_cmd

  def test_job_id_passed_to_subprocess(self, tmp_path):
    # The MediaProcessor subprocess names its ffmpeg-stderr sidecar after
    # this id; without the flag the sidecar is "ffmpeg.job-.*" and
    # _ingest_ffmpeg_stderr_sidecars never finds it.
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    captured_cmd = []

    proc = _make_fake_process([], returncode=0)

    def fake_popen(cmd, **kwargs):
      captured_cmd.extend(cmd)
      return proc

    with mock.patch("subprocess.Popen", side_effect=fake_popen):
      worker._run_conversion_inner(42, str(media), "/cfg.ini", [])

    idx = captured_cmd.index("--job-id")
    assert captured_cmd[idx + 1] == "42"


# ---------------------------------------------------------------------------
# ConversionWorker.run (loop)
# ---------------------------------------------------------------------------


class TestConversionWorkerRun:
  def test_run_exits_when_stopped_before_first_job(self):
    db = mock.MagicMock()
    db.claim_next_job.return_value = None
    worker = _make_worker(job_db=db)
    worker.running = False
    worker.job_event.set()  # pre-signal so wait returns immediately
    worker.run()  # must return, not block

  def test_run_processes_available_job(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    lock_mgr = mock.MagicMock()
    lock_mgr.get_locked_configs.return_value = []
    job = {"id": 99, "path": str(media), "config": "/cfg.ini", "args": None}
    # Return job once, then None to stop inner loop, then set running=False
    call_count = [0]

    def claim_side_effect(*args, **kwargs):
      call_count[0] += 1
      if call_count[0] == 1:
        return job
      worker.running = False
      return None

    db.claim_next_job.side_effect = claim_side_effect
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db, lock_mgr=lock_mgr)
    worker._run_conversion = mock.MagicMock(return_value=(True, None, None))
    worker.job_event.set()
    worker.run()
    db.complete_job.assert_called_once()
    assert db.complete_job.call_args[0][0] == 99
    # One config per daemon: the claim no longer excludes "locked" configs.
    assert "exclude_configs" not in db.claim_next_job.call_args.kwargs
    lock_mgr.get_locked_configs.assert_not_called()

  def test_run_skips_claim_when_node_not_approved(self):
    db = mock.MagicMock()
    db.is_distributed = True
    lock_mgr = mock.MagicMock()
    lock_mgr.get_locked_configs.return_value = []
    worker = _make_worker(job_db=db, lock_mgr=lock_mgr)
    worker.job_event.set()

    def _approval_side_effect(*args, **kwargs):
      worker.running = False
      return False

    db.is_node_approved.side_effect = _approval_side_effect
    worker.run()

    db.is_node_approved.assert_called_once_with(worker.node_id)
    db.claim_next_job.assert_not_called()


# ---------------------------------------------------------------------------
# WorkerPool.restart
# ---------------------------------------------------------------------------


def _make_pool_worker(worker_count=2):
  mock_workers = [mock.MagicMock() for _ in range(worker_count)]
  for w in mock_workers:
    w.is_alive.return_value = False
    w.job_event = mock.MagicMock()
    w.running = True

  with mock.patch("resources.daemon.worker.ConversionWorker") as MockWorker:
    MockWorker.side_effect = list(mock_workers)
    pool = WorkerPool(
      worker_count=worker_count,
      job_db=mock.MagicMock(),
      path_config_manager=mock.MagicMock(),
      config_log_manager=mock.MagicMock(),
      config_lock_manager=mock.MagicMock(),
      logger=mock.MagicMock(),
    )
  pool._workers = mock_workers
  return pool, mock_workers


class TestWorkerPoolRestart:
  def test_restart_replaces_workers(self):
    pool, _ = _make_pool_worker(worker_count=2)
    old_workers = list(pool._workers)
    with mock.patch("resources.daemon.worker.ConversionWorker") as MockWorker:
      new_mock = mock.MagicMock()
      MockWorker.return_value = new_mock
      pool.restart()
    for w in old_workers:
      w.stop.assert_called_once()

  def test_restart_updates_ffmpeg_dir(self):
    pool, _ = _make_pool_worker(worker_count=1)
    with mock.patch("resources.daemon.worker.ConversionWorker") as MockWorker:
      MockWorker.return_value = mock.MagicMock()
      pool.restart(ffmpeg_dir="/new/ffmpeg")
    assert pool._ffmpeg_dir == "/new/ffmpeg"

  def test_restart_updates_job_timeout(self):
    pool, _ = _make_pool_worker(worker_count=1)
    with mock.patch("resources.daemon.worker.ConversionWorker") as MockWorker:
      MockWorker.return_value = mock.MagicMock()
      pool.restart(job_timeout_seconds=3600)
    assert pool._job_timeout_seconds == 3600

  def test_restart_does_not_change_ffmpeg_dir_when_not_provided(self):
    pool, _ = _make_pool_worker(worker_count=1)
    pool._ffmpeg_dir = "/existing/ffmpeg"
    with mock.patch("resources.daemon.worker.ConversionWorker") as MockWorker:
      MockWorker.return_value = mock.MagicMock()
      pool.restart()
    assert pool._ffmpeg_dir == "/existing/ffmpeg"


class TestWorkerPoolNotify:
  """Round-robin notify ensures every worker gets an equal share of
  wake-ups, replacing the old wake-everyone approach that let worker 1
  win every race for the next claim."""

  def _idle_pool(self, n=4):
    pool, workers = _make_pool_worker(worker_count=n)
    for w in workers:
      w.current_job_id = None
    return pool, workers

  def test_notify_one_walks_workers_in_rotation(self):
    pool, workers = self._idle_pool(4)
    for _ in range(4):
      pool.notify()
    for w in workers:
      w.job_event.set.assert_called_once()

  def test_notify_one_wraps_around(self):
    pool, workers = self._idle_pool(3)
    for _ in range(7):  # 2 full rotations + 1
      pool.notify()
    counts = [w.job_event.set.call_count for w in workers]
    # Counts should differ by at most 1 across workers — round-robin.
    assert max(counts) - min(counts) <= 1
    assert sum(counts) == 7

  def test_notify_one_skips_busy_workers(self):
    pool, workers = self._idle_pool(3)
    workers[0].current_job_id = 99  # busy
    pool.notify()
    workers[0].job_event.set.assert_not_called()
    workers[1].job_event.set.assert_called_once()

  def test_notify_one_when_all_busy_still_advances_cursor(self):
    pool, workers = self._idle_pool(3)
    for w in workers:
      w.current_job_id = 99
    pool.notify()
    # Exactly one worker got pinged so a freed worker sees the wake-up.
    pinged = [w for w in workers if w.job_event.set.call_count]
    assert len(pinged) == 1

  def test_notify_one_no_workers_is_safe(self):
    pool, _ = self._idle_pool(0)
    pool.notify()  # must not raise


class TestConversionWorkerChainWake:
  """When a worker claims a job it should wake the next idle worker so
  bursts of arrivals fan out across the pool instead of serializing
  through whichever worker won the first race."""

  def _pool(self):
    pool = mock.MagicMock()
    pool._pause_mode.is_set.return_value = False
    pool._drain_mode.is_set.return_value = False
    return pool

  def test_chain_wake_fires_after_successful_claim(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    worker.pool = self._pool()
    worker.config_lock_manager.get_locked_configs.return_value = []
    worker.job_db.is_distributed = False  # bypass approval check
    worker.job_db.claim_next_job.side_effect = [
      {"id": 1, "path": str(media), "config": "/cfg.ini", "args": "[]"},
      None,  # second drain iteration: no more jobs
    ]
    worker.running = True

    def stop_after_one_pass(*_a, **_kw):
      worker.running = False

    worker.process_job = mock.MagicMock(side_effect=stop_after_one_pass)
    worker.job_event.wait = mock.MagicMock(return_value=(True, None, None))
    worker.run()
    worker.pool.notify_one.assert_called()

  def test_no_chain_wake_when_no_job_claimed(self, tmp_path):
    worker = _make_worker()
    worker.pool = self._pool()
    worker.config_lock_manager.get_locked_configs.return_value = []
    worker.job_db.is_distributed = False
    worker.job_db.claim_next_job.return_value = None
    worker.running = True

    call_count = {"n": 0}

    def fake_wait(*_a, **_kw):
      call_count["n"] += 1
      if call_count["n"] >= 2:
        worker.running = False
      return True

    worker.job_event.wait = fake_wait
    worker.run()
    worker.pool.notify_one.assert_not_called()


class TestFallbackEventParsing:
  """ConversionWorker._record_fallback_event increments daemon counters from
  the structured ffmpeg.attempts log line emitted by MediaProcessor in the
  worker subprocess."""

  def _worker_with_cb(self):
    calls = []
    worker = _make_worker()
    worker._fallback_counter_callback = lambda *a: calls.append(a)
    return worker, calls

  def test_records_increment_for_each_failed_tier(self):
    worker, calls = self._worker_with_cb()
    line = (
      '{"attempts": [{"tier": "hw", "failure_class": "device_open_failed", "duration_ms": 12},'
      ' {"tier": "sw_decode", "failure_class": null, "duration_ms": 100}],'
      ' "event": "ffmpeg.attempts", "result": "ok"}'
    )
    worker._record_fallback_event(line)
    assert calls == [("hw", "sw_decode", "device_open_failed")]

  def test_final_failure_uses_to_failed(self):
    worker, calls = self._worker_with_cb()
    line = '{"attempts": [{"tier": "hw", "failure_class": "encoder_init_failed", "duration_ms": 5}], "event": "ffmpeg.attempts", "result": "failed"}'
    worker._record_fallback_event(line)
    assert calls == [("hw", "failed", "encoder_init_failed")]

  def test_ignores_non_attempt_events(self):
    worker, calls = self._worker_with_cb()
    worker._record_fallback_event('prefix {"event": "other", "x": 1}')
    assert calls == []

  def test_tolerates_log_prefix_around_json(self):
    worker, calls = self._worker_with_cb()
    line = 'INFO foo: {"attempts": [{"tier": "hw", "failure_class": "runtime_error", "duration_ms": 9}], "event": "ffmpeg.attempts", "result": "failed"}'
    worker._record_fallback_event(line)
    assert calls == [("hw", "failed", "runtime_error")]

  def test_copy_fallback_failure_not_attributed_to_job(self):
    # A failed output-larger-than-input copy run keeps the re-encode and the
    # job succeeds; its failure class must not label a later job failure.
    worker, calls = self._worker_with_cb()
    worker._record_fallback_event('{"attempts": [{"tier": "sw", "failure_class": null, "duration_ms": 9}], "event": "ffmpeg.attempts", "result": "ok"}')
    line = '{"attempts": [{"tier": "copy", "failure_class": "muxer_error", "duration_ms": 9}], "copy_fallback": true, "event": "ffmpeg.attempts", "result": "failed"}'
    worker._record_fallback_event(line)
    assert worker._last_attempt_failure_class is None

  def test_no_callback_is_safe(self):
    worker = _make_worker()
    worker._fallback_counter_callback = None
    worker._record_fallback_event('{"event": "ffmpeg.attempts", "attempts": [], "result": "ok"}')  # must not raise

  @staticmethod
  def _formatted_attempts_line():
    import logging

    from resources.log import SingleLineFormatter

    payload = {
      "event": "ffmpeg.attempts",
      "attempts": [{"tier": "hw", "failure_class": "device_open_failed", "duration_ms": 12}],
      "result": "failed",
    }
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, json.dumps(payload, indent=2), None, None)
    line = SingleLineFormatter("%(message)s").format(rec)
    assert '"event": "ffmpeg.attempts"' not in line  # compacted: no space after colon
    assert '"event":"ffmpeg.attempts"' in line
    return line

  def test_records_line_from_real_single_line_formatter(self):
    worker, calls = self._worker_with_cb()
    worker._record_fallback_event(self._formatted_attempts_line())
    assert calls == [("hw", "failed", "device_open_failed")]

  def test_read_loop_parses_compact_line_without_callback(self, tmp_path):
    """The read loop must parse compact JSON and stash the failure class even
    when no metrics callback is registered."""
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    worker.job_timeout_seconds = 0
    worker._fallback_counter_callback = None
    proc = _make_fake_process([self._formatted_attempts_line()], returncode=1)
    with mock.patch("subprocess.Popen", return_value=proc):
      worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert worker._last_attempt_failure_class == "device_open_failed"

  def test_read_loop_feeds_callback_with_compact_line(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker, calls = self._worker_with_cb()
    worker.job_timeout_seconds = 0
    proc = _make_fake_process([self._formatted_attempts_line()], returncode=1)
    with mock.patch("subprocess.Popen", return_value=proc):
      worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert calls == [("hw", "failed", "device_open_failed")]


class TestOutputVerifyEvent:
  def test_event_sets_failure_class_and_reason(self):
    worker = _make_worker()
    worker._record_output_verify_event('INFO x: {"event": "output.verify", "failure_class": "output_verify_failed", "reason": "duration 3600s vs 7200s"}')
    assert worker._last_attempt_failure_class == "output_verify_failed"
    assert worker._last_verify_reason == "duration 3600s vs 7200s"

  def test_job_failure_carries_category_cause_and_reason(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    worker.job_timeout_seconds = 0
    line = '{"event": "output.verify", "failure_class": "output_verify_failed", "reason": "video streams 0 vs 1"}'
    proc = _make_fake_process([line], returncode=1)
    with mock.patch("subprocess.Popen", return_value=proc):
      worker.process_job({"id": 9, "path": str(media), "config": "/cfg.ini", "args": None})
    db.fail_job.assert_called_once_with(
      9,
      "Conversion process failed: output verification failed (video streams 0 vs 1) (exit code 1)",
      failure_category="system",
      failure_cause="output_verify_failed",
      node_id=worker.node_id,
      claim_token="",
      telemetry={},
      source_duration_seconds=None,
      input_size=0,
    )


def _manual_formatted_line(payload):
  """Render *payload* the way manual.py's MANUAL logger does: json.dumps
  through the real SingleLineFormatter, which compacts the JSON (no spaces
  after ``:``)."""
  from resources.log import SingleLineFormatter

  record = logging.LogRecord("MANUAL", logging.INFO, __file__, 0, json.dumps(payload, sort_keys=True), None, None)
  return SingleLineFormatter("%(asctime)s - %(levelname)s - %(message)s").format(record)


class TestRealFormatterEventLines:
  """The worker must recognise structured events in the compact JSON that the
  real SingleLineFormatter emits, not only in json.dumps' spaced form."""

  def test_output_verify_line_from_real_formatter_fails_job_with_cause(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    worker.job_timeout_seconds = 0
    line = _manual_formatted_line({"event": "output.verify", "failure_class": "output_verify_failed", "reason": "video streams 0 vs 1"})
    assert '"event":"output.verify"' in line
    proc = _make_fake_process([line], returncode=1)
    with mock.patch("subprocess.Popen", return_value=proc):
      worker.process_job({"id": 9, "path": str(media), "config": "/cfg.ini", "args": None})
    db.fail_job.assert_called_once_with(
      9,
      "Conversion process failed: output verification failed (video streams 0 vs 1) (exit code 1)",
      failure_category="system",
      failure_cause="output_verify_failed",
      node_id=worker.node_id,
      claim_token="",
      telemetry={},
      source_duration_seconds=None,
      input_size=0,
    )

  def test_ffmpeg_attempts_line_from_real_formatter_bumps_counters(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    calls = []
    worker = _make_worker()
    worker.job_timeout_seconds = 0
    worker._fallback_counter_callback = lambda *a: calls.append(a)
    line = _manual_formatted_line(
      {
        "event": "ffmpeg.attempts",
        "attempts": [{"tier": "hw", "failure_class": "device_open_failed", "duration_ms": 12}, {"tier": "sw_decode", "failure_class": None, "duration_ms": 100}],
        "result": "ok",
      }
    )
    proc = _make_fake_process([line], returncode=0)
    with mock.patch("subprocess.Popen", return_value=proc):
      worker._run_conversion(1, str(media), "/cfg.ini", [])
    assert calls == [("hw", "sw_decode", "device_open_failed")]


# ---------------------------------------------------------------------------
# preflight_output_capacity helper + ConversionWorker._preflight_disk_pressure
# ---------------------------------------------------------------------------


class TestPreflightOutputCapacity:
  """Unit tests for the pure helper preflight_output_capacity()."""

  def test_no_output_dir_passes(self):
    from resources.daemon.worker import preflight_output_capacity

    ok, needed, free = preflight_output_capacity(None, 2.0, "/some/input")
    assert ok is True
    assert needed is None
    assert free is None

  def test_unstatable_input_fails_open(self, tmp_path):
    from resources.daemon.worker import preflight_output_capacity

    ok, _, _ = preflight_output_capacity(str(tmp_path), 1.0, "/no/such/input")
    assert ok is True

  def test_unreachable_output_dir_fails_open(self, tmp_path):
    from resources.daemon.worker import preflight_output_capacity

    f = tmp_path / "in.mkv"
    f.write_bytes(b"x" * 100)
    ok, _, _ = preflight_output_capacity("/does/not/exist", 1.0, str(f))
    assert ok is True

  def test_ratio_zero_clamped_to_one_in_daemon(self, tmp_path, monkeypatch):
    """Falsy ratio defaults to 1.0 inside the daemon-side helper."""
    from resources.daemon import worker as worker_mod

    f = tmp_path / "in.mkv"
    f.write_bytes(b"x" * 200)
    monkeypatch.setattr(
      worker_mod.shutil,
      "disk_usage",
      lambda _p: type("U", (), {"free": 100, "total": 1000, "used": 900})(),
    )
    ok, needed, free = worker_mod.preflight_output_capacity(str(tmp_path), 0, str(f))
    assert ok is False
    assert needed == 200
    assert free == 100

  def test_happy_when_free_exceeds_needed(self, tmp_path, monkeypatch):
    from resources.daemon import worker as worker_mod

    f = tmp_path / "in.mkv"
    f.write_bytes(b"x" * 100)
    monkeypatch.setattr(
      worker_mod.shutil,
      "disk_usage",
      lambda _p: type("U", (), {"free": 10_000, "total": 100_000, "used": 90_000})(),
    )
    ok, needed, free = worker_mod.preflight_output_capacity(str(tmp_path), 2.0, str(f))
    assert ok is True
    assert needed == 200
    assert free == 10_000


class TestPreflightDiskPressureIntegration:
  """ConversionWorker._preflight_disk_pressure end-to-end with mocked deps."""

  def _patch_settings(self, monkeypatch, output_dir, output_dir_ratio):
    from resources.daemon import worker as worker_mod

    stub = type("S", (), {"output_dir": output_dir, "output_dir_ratio": output_dir_ratio})()
    monkeypatch.setattr(worker_mod, "_load_settings_for_preflight", lambda *_a, **_kw: stub)

  def test_happy_path_runs_conversion(self, tmp_path, monkeypatch):
    from resources.daemon import worker as worker_mod

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"x" * 100)
    out = tmp_path / "out"
    out.mkdir()
    self._patch_settings(monkeypatch, str(out), 2.0)
    monkeypatch.setattr(
      worker_mod.shutil,
      "disk_usage",
      lambda _p: type("U", (), {"free": 10_000, "total": 100_000, "used": 90_000})(),
    )
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    worker._run_conversion = mock.MagicMock(return_value=(True, None, None))
    worker.process_job({"id": 100, "path": str(media), "config": "/cfg.ini", "args": None})
    worker._run_conversion.assert_called_once()
    db.complete_job.assert_called_once()
    db.defer_job.assert_not_called()

  def test_tight_disk_defers_job(self, tmp_path, monkeypatch, caplog):
    from resources.daemon import worker as worker_mod

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"x" * 1000)
    out = tmp_path / "out"
    out.mkdir()
    self._patch_settings(monkeypatch, str(out), 2.0)
    monkeypatch.setattr(
      worker_mod.shutil,
      "disk_usage",
      lambda _p: type("U", (), {"free": 100, "total": 100_000, "used": 99_900})(),
    )
    metric_calls = []
    import resources.daemon.metrics_prom as _mp

    monkeypatch.setattr(_mp, "record_failure", lambda c, x: metric_calls.append((c, x)))

    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    worker._run_conversion = mock.MagicMock(return_value=(True, None, None))
    with caplog.at_level(logging.INFO, logger="test.worker"):
      worker.process_job({"id": 101, "path": str(media), "config": "/cfg.ini", "args": None})
    worker._run_conversion.assert_not_called()
    db.complete_job.assert_not_called()
    db.defer_job.assert_called_once()
    assert db.defer_job.call_args[0][0] == 101
    assert db.defer_job.call_args[1]["reason"] == "disk_pressure"
    assert metric_calls and metric_calls[0][1] == "disk_pressure"
    assert any('"event": "worker.preflight"' in r.getMessage() for r in caplog.records)

  def test_unreachable_output_dir_fails_open(self, tmp_path, monkeypatch):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"x" * 100)
    self._patch_settings(monkeypatch, "/this/path/does/not/exist", 2.0)
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    worker._run_conversion = mock.MagicMock(return_value=(True, None, None))
    worker.process_job({"id": 102, "path": str(media), "config": "/cfg.ini", "args": None})
    worker._run_conversion.assert_called_once()
    db.defer_job.assert_not_called()

  def test_ratio_zero_defaults_to_one_and_can_defer(self, tmp_path, monkeypatch):
    from resources.daemon import worker as worker_mod

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"x" * 1000)
    out = tmp_path / "out"
    out.mkdir()
    self._patch_settings(monkeypatch, str(out), 0)
    monkeypatch.setattr(
      worker_mod.shutil,
      "disk_usage",
      lambda _p: type("U", (), {"free": 500, "total": 100_000, "used": 99_500})(),
    )
    import resources.daemon.metrics_prom as _mp

    monkeypatch.setattr(_mp, "record_failure", lambda *a, **kw: None)
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)
    worker._run_conversion = mock.MagicMock(return_value=(True, None, None))
    worker.process_job({"id": 103, "path": str(media), "config": "/cfg.ini", "args": None})
    db.defer_job.assert_called_once()
    worker._run_conversion.assert_not_called()


class _Capture(logging.Handler):
  def __init__(self):
    super().__init__(logging.DEBUG)
    self.records = []

  def emit(self, record):
    self.records.append(record)


class TestChildLogLevels:
  """Child records carry SMA_LEVEL=<LEVEL>; the worker re-logs at that level (SMANG-13)."""

  def _run(self, tmp_path, lines):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    logger = logging.getLogger("test.childlevels")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    cap = _Capture()
    logger.addHandler(cap)
    worker.config_log_manager.get_logger.return_value = logger
    proc = _make_fake_process(lines, returncode=0)
    try:
      with mock.patch("subprocess.Popen", return_value=proc):
        worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    finally:
      logger.removeHandler(cap)
    return worker, cap.records

  def test_levels_preserved_and_token_stripped(self, tmp_path):
    _, recs = self._run(
      tmp_path,
      [
        "SMA_LEVEL=WARNING [t job:1] careful",
        "SMA_LEVEL=ERROR [t job:1] boom",
        "SMA_LEVEL=ERROR [t job:1] Traceback",
        "| ValueError: x",
        "raw ffmpeg line",
      ],
    )
    got = [(r.levelno, r.getMessage()) for r in recs]
    assert (logging.WARNING, "[t job:1] careful") in got
    assert (logging.ERROR, "[t job:1] boom") in got
    assert (logging.ERROR, "| ValueError: x") in got
    assert (logging.INFO, "raw ffmpeg line") in got
    assert not any("SMA_LEVEL" in m for _, m in got)

  def test_no_empty_separator_record(self, tmp_path):
    _, recs = self._run(tmp_path, ["hello"])
    assert not [r for r in recs if r.getMessage() == ""]

  def test_attempts_line_with_level_token_still_parsed(self, tmp_path):
    line = 'SMA_LEVEL=INFO {"attempts":[{"tier":"hw","failure_class":"encoder_init_failed","duration_ms":5}],"event":"ffmpeg.attempts","result":"failed"}'
    worker, recs = self._run(tmp_path, [line])
    assert worker._last_attempt_failure_class == "encoder_init_failed"
    assert any(r.getMessage().startswith('{"attempts"') for r in recs)

  def test_warning_reaches_logs_level_filter(self, tmp_path):
    from resources.daemon.config import ConfigLogManager
    from tests.test_handler import _get_response_body, _make_handler

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    mgr = ConfigLogManager(logs_dir=str(tmp_path / "logs"))
    worker = _make_worker()
    worker.config_log_manager = mgr
    proc = _make_fake_process(["SMA_LEVEL=INFO [t job:1] fine", "SMA_LEVEL=WARNING [t job:1] careful"], returncode=0)
    logger = mgr.get_logger("/cfg/test-lvl.yml")
    try:
      with mock.patch("subprocess.Popen", return_value=proc):
        worker._run_conversion_inner(1, str(media), "/cfg/test-lvl.yml", [])
      for h in logger.handlers:
        h.flush()
      handler = _make_handler()
      handler.server.config_log_manager.get_all_log_files.return_value = [{"name": "test-lvl", "path": mgr.get_log_file("/cfg/test-lvl.yml")}]
      handler.server.config_log_manager.logs_dir = os.path.dirname(mgr.get_log_file("/cfg/test-lvl.yml"))
      handler._get_log_content("/logs/test-lvl", {"level": ["WARNING"]})
      msgs = [e["message"] for e in _get_response_body(handler)["entries"]]
    finally:
      for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    assert any("careful" in m for m in msgs)
    assert not any("fine" in m for m in msgs)


_SUMMARY_SOURCE = '{"duration_seconds":5400.5,"event":"sma.job.summary","source":{"audio_channels":6,"audio_codec":"eac3","hdr":"hdr10","video_codec":"hevc","video_height":2160,"video_width":3840}}'
_SUMMARY_DEST = '{"dest":{"audio_channels":2,"audio_codec":"aac","hdr":"sdr","video_codec":"h264","video_height":1080,"video_width":1920},"event":"sma.job.summary"}'


class TestJobSummaryTelemetry:
  """The worker parses manual.py's sma.job.summary event into job telemetry."""

  def test_summary_events_merge_into_telemetry(self):
    worker = _make_worker()
    worker._record_job_summary(_SUMMARY_SOURCE)
    worker._record_job_summary("INFO [t job:1] " + _SUMMARY_DEST)
    t = worker._job_telemetry
    assert t["source_video_codec"] == "hevc"
    assert t["source_video_width"] == 3840
    assert t["source_video_height"] == 2160
    assert t["source_audio_codec"] == "eac3"
    assert t["source_audio_channels"] == 6
    assert t["source_hdr"] == "hdr10"
    assert t["dest_video_codec"] == "h264"
    assert t["dest_video_width"] == 1920
    assert t["dest_audio_channels"] == 2
    assert t["dest_hdr"] == "sdr"
    assert t["source_duration_seconds"] == 5400.5

  def test_malformed_and_foreign_records_ignored(self):
    worker = _make_worker()
    worker._record_job_summary("no json here sma.job.summary")
    worker._record_job_summary("{not json} sma.job.summary")
    worker._record_job_summary('{"event":"other","source":{"video_codec":"x"}}')
    worker._record_job_summary('{"event":"sma.job.summary","source":{"bogus_key":1,"video_codec":null},"dest":"x","duration_seconds":"n"}')
    assert worker._job_telemetry == {}

  def test_run_conversion_feeds_progress_and_duration_from_summary(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    worker.progress_log_interval = 0
    proc = _make_fake_process(
      ["SMA_LEVEL=INFO [t job:1] " + _SUMMARY_SOURCE, "frame=  100 fps= 25 speed=1.00x time=00:09:00 size=  5000kB"],
      returncode=0,
    )
    with mock.patch("subprocess.Popen", return_value=proc):
      ok, _final, duration = worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert ok is True
    assert duration == 5400.5
    assert worker._job_telemetry["source_video_codec"] == "hevc"

  def test_progress_percent_uses_summary_duration(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    worker = _make_worker()
    worker.progress_log_interval = 0
    seen = []
    original = worker._build_progress_payload

    def spy(*args, **kwargs):
      payload = original(*args, **kwargs)
      seen.append(payload)
      return payload

    worker._build_progress_payload = spy
    proc = _make_fake_process([_SUMMARY_SOURCE, "frame=  100 fps= 25 speed=1.00x time=00:09:00 size=  5000kB"], returncode=0)
    with mock.patch("subprocess.Popen", return_value=proc):
      worker._run_conversion_inner(1, str(media), "/cfg.ini", [])
    assert seen and seen[0]["percent"] == 10.0

  def test_process_job_persists_telemetry_on_success_and_failure(self, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"")
    db = mock.MagicMock()
    db.get_job_status.return_value = {"status": "running"}
    worker = _make_worker(job_db=db)

    def fake_run(*_a, **_k):
      worker._job_telemetry = {"source_video_codec": "hevc", "dest_video_codec": "h264"}
      return (True, None, 90.0)

    worker._run_conversion = mock.MagicMock(side_effect=fake_run)
    worker.process_job({"id": 4, "path": str(media), "config": "/cfg.ini", "args": None})
    kwargs = db.complete_job.call_args.kwargs
    assert kwargs["telemetry"] == {"source_video_codec": "hevc", "dest_video_codec": "h264"}
    assert kwargs["source_duration_seconds"] == 90.0

    def fake_fail(*_a, **_k):
      worker._job_telemetry = {"source_video_codec": "hevc"}
      return (False, None, 90.0)

    worker._run_conversion = mock.MagicMock(side_effect=fake_fail)
    worker.process_job({"id": 5, "path": str(media), "config": "/cfg.ini", "args": None})
    kwargs = db.fail_job.call_args.kwargs
    assert kwargs["telemetry"] == {"source_video_codec": "hevc"}
    assert kwargs["source_duration_seconds"] == 90.0
