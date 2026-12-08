"""SMANG-74: ffprobe calls time out and report a failing exit."""

import os
import stat
import time

import pytest

from converter.ffmpeg import FFMpeg, FFMpegError


def _script(path, body):
  path.write_text("#!/bin/sh\n" + body + "\n")
  path.chmod(path.stat().st_mode | stat.S_IEXEC)
  return str(path)


def _ffmpeg(tmp_path, probe_body):
  return FFMpeg(ffmpeg_path=_script(tmp_path / "ffmpeg", "exit 0"), ffprobe_path=_script(tmp_path / "ffprobe", probe_body))


def test_hanging_ffprobe_is_killed_and_raises(tmp_path):
  ff = _ffmpeg(tmp_path, 'echo $$ > "%s"; exec sleep 30' % (tmp_path / "pid"))
  ff.PROBE_TIMEOUT = 1
  media = tmp_path / "a.mkv"
  media.write_bytes(b"x")
  start = time.monotonic()
  with pytest.raises(FFMpegError, match="timed out after 1s"):
    ff.probe(str(media))
  assert time.monotonic() - start < 10
  pid = int((tmp_path / "pid").read_text())
  time.sleep(0.2)
  with pytest.raises(ProcessLookupError):
    os.kill(pid, 0)


def test_get_stdout_raises_on_nonzero_exit_without_output(tmp_path):
  ff = _ffmpeg(tmp_path, "exit 3")
  with pytest.raises(FFMpegError, match="exited with code 3"):
    ff._get_stdout([ff.ffprobe_path])


def test_capability_queries_degrade_to_empty_and_retry(tmp_path, caplog):
  ff = _ffmpeg(tmp_path, "exit 3")
  _script(tmp_path / "ffmpeg", "exit 3")
  with caplog.at_level("WARNING"):
    assert ff.codecs == {}
    assert ff.hwaccels == []
    assert ff.encoders == []
    assert ff.decoders == []
    assert ff.pix_fmts == {}
    assert ff.bsfs == set()
    assert ff.decoder_formats("h264") == []
    assert ff.encoder_formats("libx264") == []
  assert "treating as empty" in caplog.text
  # Failure is not cached: once the binary recovers the real answer appears.
  _script(tmp_path / "ffmpeg", 'echo "Hardware acceleration methods:"; echo videotoolbox')
  assert ff.hwaccels == ["videotoolbox"]


def test_capability_timeout_degrades(tmp_path):
  ff = _ffmpeg(tmp_path, "exec sleep 30")
  ff.PROBE_TIMEOUT = 1
  _script(tmp_path / "ffmpeg", "exec sleep 30")
  assert ff.hwaccels == []


def test_probe_of_damaged_file_still_returns_none(tmp_path):
  ff = _ffmpeg(tmp_path, "exit 1")
  media = tmp_path / "a.mkv"
  media.write_bytes(b"x")
  assert ff.probe(str(media)) is None


def test_capability_probes_spawn_once_per_instance(tmp_path):
  counter = tmp_path / "count"
  ff = _ffmpeg(tmp_path, 'echo x >> "%s"; echo " DEV.LS h264 H.264"' % counter)
  ffmpeg_script = tmp_path / "ffmpeg"
  ffmpeg_script.write_text('#!/bin/sh\necho x >> "%s"\necho out\n' % counter)
  for _ in range(3):
    ff.codecs, ff.hwaccels, ff.encoders, ff.decoders, ff.pix_fmts  # noqa: B018
  # one spawn per property (codecs, hwaccels, encoders, decoders, pix_fmts), not per access
  assert len(counter.read_text().split()) == 5
