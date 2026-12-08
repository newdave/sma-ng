"""Tests for resources/child_events.py, the child-to-daemon event channel (SMANG-30)."""

import io
import json

import pytest

from resources import child_events


@pytest.fixture
def channel_on(monkeypatch):
  monkeypatch.setattr(child_events, "_enabled", True)


class TestEmit:
  def test_disabled_by_default_writes_nothing(self, capsys):
    assert child_events.enabled() is False
    child_events.emit(child_events.FINAL_OUTPUT, {"path": "/x.mp4"})
    assert capsys.readouterr().out == ""

  def test_enable_toggles(self, monkeypatch):
    monkeypatch.setattr(child_events, "_enabled", False)
    child_events.enable()
    assert child_events.enabled() is True
    child_events.enable(False)
    assert child_events.enabled() is False

  def test_frame_is_one_compact_line_with_type(self, channel_on, capsys):
    child_events.emit(child_events.JOB_SUMMARY, {"event": "sma.job.summary", "duration_seconds": 60.0, "source": {"video_codec": "hevc"}})
    out = capsys.readouterr().out
    assert out == 'SMA_EVENT {"duration_seconds":60.0,"source":{"video_codec":"hevc"},"type":"sma.job.summary"}\n'

  def test_frame_has_no_event_key_so_old_daemons_ignore_it(self, channel_on, capsys):
    # A daemon from before the channel scans log lines for {"event": "ffmpeg.attempts"};
    # the frame must not match, or its fallback counters would count twice.
    child_events.emit(child_events.FFMPEG_ATTEMPTS, {"event": "ffmpeg.attempts", "attempts": [], "result": "ok"})
    body = json.loads(capsys.readouterr().out[len(child_events.EVENT_PREFIX) :])
    assert "event" not in body
    assert body["type"] == "ffmpeg.attempts"

  def test_long_payload_is_not_truncated(self, channel_on, capsys):
    reason = "r" * 5000
    child_events.emit(child_events.OUTPUT_VERIFY, {"reason": reason})
    event = child_events.parse(capsys.readouterr().out.rstrip("\n"))
    assert event["reason"] == reason

  def test_non_ascii_and_surrogate_paths_stay_ascii_on_the_wire(self, channel_on, capsys):
    path = "/library/Amélie \udce9.mp4"
    child_events.emit(child_events.FINAL_OUTPUT, {"path": path})
    out = capsys.readouterr().out
    assert out.isascii()
    assert child_events.parse(out.rstrip("\n"))["path"] == path

  def test_newlines_in_values_never_split_the_frame(self, channel_on, capsys):
    child_events.emit(child_events.OUTPUT_VERIFY, {"reason": "a\nb"})
    assert len(capsys.readouterr().out.splitlines()) == 1

  def test_write_errors_are_swallowed(self, channel_on, monkeypatch):
    class Broken(io.StringIO):
      def write(self, _s):
        raise BrokenPipeError

    monkeypatch.setattr("sys.stdout", Broken())
    child_events.emit(child_events.FINAL_OUTPUT, {"path": "/x"})  # must not raise

  def test_unserialisable_values_fall_back_to_str(self, channel_on, capsys):
    child_events.emit(child_events.FINAL_OUTPUT, {"path": object()})
    assert child_events.parse(capsys.readouterr().out.rstrip("\n"))["path"].startswith("<object")


class TestParse:
  @pytest.mark.parametrize(
    "line",
    [
      "",
      "plain log line",
      'SMA_LEVEL=INFO {"event":"ffmpeg.attempts"}',
      "SMA_EVENT",
      "SMA_EVENT {broken",
      "SMA_EVENT [1, 2]",
      'SMA_EVENT {"event":"ffmpeg.attempts"}',
      'SMA_EVENT {"type": 5}',
      ' SMA_EVENT {"type":"x"}',
    ],
  )
  def test_non_frames_return_none(self, line):
    assert child_events.parse(line) is None

  def test_frame_round_trip(self, channel_on, capsys):
    child_events.emit(child_events.PROGRESS, {"time_seconds": 1.5})
    assert child_events.parse(capsys.readouterr().out.rstrip("\n")) == {"time_seconds": 1.5, "type": "ffmpeg.progress"}


class TestProgressPayload:
  def test_full_stats_line(self):
    line = "frame= 2400 fps= 47.96 q=28.0 size=   10240kB time=01:02:03.45 bitrate= 837.9kbits/s speed=1.92x"
    assert child_events.progress_payload(line) == {"time_seconds": 3723.45, "fps": 47.96, "speed": 1.92, "bitrate_kbps": 837.9}

  def test_missing_and_na_fields_are_none(self):
    line = "frame=    0 fps=0.0 q=0.0 size=       0kB time=N/A bitrate=N/A speed=N/A"
    assert child_events.progress_payload(line) == {"time_seconds": None, "fps": 0.0, "speed": None, "bitrate_kbps": None}

  def test_malformed_number_is_none(self):
    assert child_events.progress_payload("frame=1 fps=1.2.3")["fps"] is None

  @pytest.mark.parametrize(
    ("line", "speed"),
    [
      ("frame=    1 fps=0.0 q=-1.0 size=       0KiB time=00:00:00.04 bitrate=   9.6kbits/s speed=5.39e+03x", 5390.0),
      ("frame=    1 fps=0.0 q=-1.0 size=       0KiB time=00:00:00.00 bitrate=N/A speed=1e-05x", 1e-05),
    ],
  )
  def test_exponent_speed(self, line, speed):
    assert child_events.progress_payload(line)["speed"] == pytest.approx(speed)

  def test_non_finite_number_is_none(self):
    assert child_events.progress_payload("frame=1 fps=1.0 speed=1e999x")["speed"] is None
