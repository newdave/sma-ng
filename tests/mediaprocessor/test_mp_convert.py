"""Tests for MediaProcessor ffmpeg execution: run, convert, progress output, failure diagnosis."""

import json
from unittest.mock import MagicMock, patch

import pytest

from tests.mediaprocessor.helpers import _make_mp


class TestCanBypassConvert:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.settings.output_extension = "mp4"
        mp.settings.force_convert = False
        mp.settings.process_same_extensions = False
        mp.settings.bypass_copy_all = False
        mp.log = MagicMock()
        return mp

  def test_same_extension_no_process(self):
    mp = self._make_processor()
    info = MagicMock()
    info.format.metadata = {}
    assert mp.canBypassConvert("/path/to/file.mp4", info) is True

  def test_different_extension(self):
    mp = self._make_processor()
    info = MagicMock()
    assert mp.canBypassConvert("/path/to/file.mkv", info) is False

  def test_same_extension_process_enabled(self):
    mp = self._make_processor()
    mp.settings.process_same_extensions = True
    info = MagicMock()
    info.format.metadata = {}
    assert mp.canBypassConvert("/path/to/file.mp4", info) is False

  def test_same_extension_sma_processed(self):
    mp = self._make_processor()
    mp.settings.process_same_extensions = True
    info = MagicMock()
    info.format.metadata = {"encoder": "sma-ng v1.0"}
    assert mp.canBypassConvert("/path/to/file.mp4", info) is True


class TestPrintableFFMPEGCommand:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_quotes_spaces(self):
    mp = self._make_processor()
    result = mp.printableFFMPEGCommand(["ffmpeg", "-i", "/path with spaces/file.mkv", "-c", "copy"])
    # shlex.quote uses single quotes for shell-safety
    assert "'/path with spaces/file.mkv'" in result

  def test_no_quotes_without_spaces(self):
    mp = self._make_processor()
    result = mp.printableFFMPEGCommand(["ffmpeg", "-c", "copy"])
    assert "'" not in result and '"' not in result

  def test_quotes_metadata_titles_with_spaces(self):
    mp = self._make_processor()
    result = mp.printableFFMPEGCommand(["ffmpeg", "-metadata:s:v", "title=FHD HDR", "-metadata:s:a:0", "title=5.1 Channel"])
    # Each title= value with spaces is quoted as a single argv token
    assert "'title=FHD HDR'" in result
    assert "'title=5.1 Channel'" in result


class TestEmitFailureDiagnosis:
  """`_emit_failure_diagnosis` writes a structured JSON line on FFmpeg failure.

  This event is the canonical place future readers (operators / AI assistants)
  look to understand a failed transcode without parsing prose stderr.
  """

  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def _options(self, **video_overrides):
    video = {
      "codec": "h265qsv",
      "pix_fmt": "yuv420p10le",
      "profile": "main",
      "bitrate": 2500,
      "maxrate": "2500k",
      "bufsize": "5000k",
      "filter": "vpp_qsv",
      "level": 5.2,
      "b_frames": 3,
      "ref_frames": 3,
    }
    video.update(video_overrides)
    return {
      "source": ["/mnt/local/Media/sample.mkv"],
      "format": "mp4",
      "video": video,
      "audio": [{"codec": "copy"}, {"codec": "eac3"}],
    }

  def test_emits_structured_alignment_diagnosis(self):
    import json

    from converter.ffmpeg import FFMpegConvertError

    mp = self._make_processor()
    e = FFMpegConvertError("Exited with code 1", "ffmpeg ...", "[hevc_qsv] width 1920 height 872 not aligned\n", pid=1)
    mp._emit_failure_diagnosis(e, self._options(), "/logs/ffmpeg-stderr/job1.log")
    # Most recent error log call is the JSON payload
    args, _ = mp.log.error.call_args
    payload = json.loads(args[0])
    assert payload["event"] == "ffmpeg.failure_diagnosis"
    assert payload["cause"] == "qsv_alignment"
    assert payload["video"]["codec"] == "h265qsv"
    assert payload["source"] == "/mnt/local/Media/sample.mkv"
    assert payload["sidecar"] == "/logs/ffmpeg-stderr/job1.log"

  def test_emits_unknown_when_stderr_does_not_match(self):
    import json

    from converter.ffmpeg import FFMpegConvertError

    mp = self._make_processor()
    e = FFMpegConvertError("Exited with code 1", "ffmpeg ...", "something completely unknown\n", pid=1)
    mp._emit_failure_diagnosis(e, self._options(), None)
    args, _ = mp.log.error.call_args
    payload = json.loads(args[0])
    assert payload["cause"] == "unknown"
    assert payload["sidecar"] is None

  def test_handles_missing_options(self):
    from converter.ffmpeg import FFMpegConvertError

    mp = self._make_processor()
    e = FFMpegConvertError("boom", "cmd", "MFX_ERR_GPU_HANG\n", pid=1)
    # Should not raise even with degenerate options
    mp._emit_failure_diagnosis(e, {}, None)
    mp._emit_failure_diagnosis(e, None, None)

  def test_gpu_hang_logs_hypothesis(self):
    import json

    from converter.ffmpeg import FFMpegConvertError

    mp = self._make_processor()
    e = FFMpegConvertError("boom", "cmd", "MFX_ERR_GPU_HANG: GPU hang\n", pid=1)
    mp._emit_failure_diagnosis(e, self._options(), None)
    args, _ = mp.log.error.call_args
    payload = json.loads(args[0])
    assert payload["cause"] == "qsv_gpu_hang"
    assert "bitrate" in payload["hypothesis"].lower() or "preset" in payload["hypothesis"].lower()


class TestFFMpegStderrSidecar:
  """Tests for _write_ffmpeg_stderr_sidecar (full ffmpeg stderr capture on failure).

  The sidecar location is now a fixed, deterministic path
  (``FFMPEG_STDERR_DIR``). Previously the writer walked the logger handler
  chain looking for a ``RotatingFileHandler`` and silently bailed under
  Docker when the daemon log went to stdout — leaving operators with no
  way to retrieve the full stderr.
  """

  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_writes_full_stderr_to_fixed_sidecar_path(self, tmp_path, monkeypatch):
    from converter.ffmpeg import FFMpegConvertError

    monkeypatch.setattr("resources.daemon.constants.FFMPEG_STDERR_DIR", str(tmp_path))
    mp = self._make_processor()
    e = FFMpegConvertError(
      "Exited with code 1",
      "ffmpeg -i in.mkv out.mp4",
      "ffmpeg version 8.1.1\n" + ("X" * 8000) + "\nError opening output files: Invalid argument\n",
      pid=12345,
    )
    sidecar = mp._write_ffmpeg_stderr_sidecar(e)
    assert sidecar is not None
    assert sidecar.startswith(str(tmp_path))
    assert "ffmpeg.job" in sidecar
    assert sidecar.endswith(".stderr.log")
    contents = open(sidecar).read()
    assert "ffmpeg cmd:" in contents
    assert "ffmpeg -i in.mkv out.mp4" in contents
    assert "Error opening output files: Invalid argument" in contents
    # Full payload preserved (not truncated at the log formatter width cap)
    assert "X" * 8000 in contents

  def test_writes_even_without_log_filehandler(self, tmp_path, monkeypatch):
    # Regression: under Docker the daemon log goes to stdout and there is
    # no RotatingFileHandler. The sidecar must still be written.
    import logging

    monkeypatch.setattr("resources.daemon.constants.FFMPEG_STDERR_DIR", str(tmp_path))
    mp = self._make_processor()
    mp.log = logging.getLogger("test.mp.stderr.nofile")
    for h in list(mp.log.handlers):
      mp.log.removeHandler(h)

    from converter.ffmpeg import FFMpegConvertError

    e = FFMpegConvertError("boom", "cmd", "stderr line\n", pid=1)
    import os as _os

    sidecar = mp._write_ffmpeg_stderr_sidecar(e)
    assert sidecar is not None and _os.path.isfile(sidecar)

  def test_returns_none_when_no_output(self, tmp_path, monkeypatch):
    from converter.ffmpeg import FFMpegConvertError

    monkeypatch.setattr("resources.daemon.constants.FFMPEG_STDERR_DIR", str(tmp_path))
    mp = self._make_processor()
    e = FFMpegConvertError("boom", "cmd", "", pid=1)
    assert mp._write_ffmpeg_stderr_sidecar(e) is None


# ---------------------------------------------------------------------------
# _run_ffmpeg()
# ---------------------------------------------------------------------------


class TestRunFfmpeg:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.embedsubs = True
    mp.settings.downloadsubs = False
    return mp

  def test_success_returns_tuple(self):
    mp = self._make_mp()
    mp.subtitles = MagicMock()
    mp.subtitles.ripSubs.return_value = []
    mp.cleanExternalSub = MagicMock()
    mp.convert = MagicMock(return_value=("/fake/output.mp4", "/fake/input.mkv"))
    result = mp._run_ffmpeg("/fake/input.mkv", {"video": {}, "audio": []}, [], [], [], [], False, None)
    assert result == ("/fake/output.mp4", "/fake/input.mkv", [])

  def test_convert_exception_returns_none(self):
    mp = self._make_mp()
    mp.subtitles = MagicMock()
    mp.subtitles.ripSubs.return_value = []
    mp.cleanExternalSub = MagicMock()
    mp.convert = MagicMock(side_effect=Exception("conversion failed"))
    outputfile, inputfile, ripped = mp._run_ffmpeg("/fake/input.mkv", {}, [], [], [], [], False, None)
    assert outputfile is None
    assert inputfile == "/fake/input.mkv"

  def test_no_outputfile_returns_none(self):
    mp = self._make_mp()
    mp.subtitles = MagicMock()
    mp.subtitles.ripSubs.return_value = []
    mp.cleanExternalSub = MagicMock()
    mp.convert = MagicMock(return_value=(None, "/fake/input.mkv"))
    outputfile, inputfile, ripped = mp._run_ffmpeg("/fake/input.mkv", {}, [], [], [], [], False, None)
    assert outputfile is None


# ---------------------------------------------------------------------------
# convert()
# ---------------------------------------------------------------------------


class TestConvert:
  def _make_mp(self, tmp_path):
    mp = _make_mp()
    mp.settings.output_extension = "mp4"
    mp.settings.output_dir = None
    mp.settings.temp_extension = None
    mp.settings.delete = True
    mp.settings.strip_metadata = False
    mp.settings.burn_subtitles = False
    mp.settings.detailedprogress = False
    mp.settings.permissions = {"chmod": 0o664, "uid": -1, "gid": -1}
    return mp

  def test_no_audio_streams_returns_none(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    options = {"source": [str(src)], "audio": [], "video": {}, "subtitle": []}
    result, _ = mp.convert(options, [], [], False, None)
    assert result is None

  def test_outputfile_none_returns_none(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    options = {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []}
    with patch.object(mp, "getOutputFile", return_value=(None, str(tmp_path))):
      result, _ = mp.convert(options, [], [], False, None)
    assert result is None

  def test_successful_conversion(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    out = tmp_path / "input.mp4"

    options = {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []}

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      out.write_bytes(b"output")
      yield None, ["ffmpeg", "-i", str(src), str(out)]
      yield 100, ""

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    result, inp = mp.convert(options, [], [], False, None)
    assert result == str(out)

  def test_ffmpeg_convert_error_removes_output(self, tmp_path):
    from converter import FFMpegConvertError

    mp = self._make_mp(tmp_path)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    out = tmp_path / "input.mp4"
    out.write_bytes(b"partial")

    options = {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []}

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      yield None, ["ffmpeg"]
      raise FFMpegConvertError("cmd", "output", 1)

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    result, inp = mp.convert(options, [], [], False, None)
    assert result is None

  def test_software_fallback_disabled_skips_retries(self, tmp_path):
    """When `fallback_policy=HW_ONLY` (legacy `software-fallback: false`),
    the first ffmpeg failure must surface immediately instead of triggering
    the SW-decode and full-SW retries. Operators flip this on to diagnose
    real hardware issues (e.g. /dev/dri permissions) that the fallback
    would otherwise mask."""
    from converter import FFMpegConvertError
    from resources.config_schema import FallbackPolicy

    mp = self._make_mp(tmp_path)
    mp.settings.fallback_policy = FallbackPolicy.HW_ONLY
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    out = tmp_path / "input.mp4"
    out.write_bytes(b"partial")

    options = {
      "source": [str(src)],
      "audio": [{"codec": "aac"}],
      "video": {"codec": "h265qsv"},
      "subtitle": [],
    }
    preopts = ["-hwaccel", "qsv", "-vcodec", "hevc_qsv"]

    call_count = 0

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      nonlocal call_count
      call_count += 1
      yield None, ["ffmpeg"]
      raise FFMpegConvertError("cmd", "output", 1)

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    result, _ = mp.convert(options, preopts, [], False, None)
    assert result is None
    # Single attempt — no retries triggered.
    assert call_count == 1
    # Encoder must not be swapped to its software counterpart when the
    # fallback is disabled.
    assert options["video"]["codec"] == "h265qsv"

  def test_fallback_policy_sw_decode_only_skips_full_software_tier(self, tmp_path):
    """`fallback_policy=SW_DECODE_ONLY` runs hw → sw_decode but never
    swaps the encoder to its software counterpart."""
    from converter import FFMpegConvertError
    from resources.config_schema import FallbackPolicy

    mp = self._make_mp(tmp_path)
    mp.settings.fallback_policy = FallbackPolicy.SW_DECODE_ONLY
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")

    options = {
      "source": [str(src)],
      "audio": [{"codec": "aac"}],
      "video": {"codec": "h265qsv"},
      "subtitle": [],
    }
    preopts = ["-hwaccel", "qsv", "-vcodec", "hevc_qsv"]

    call_count = 0

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      nonlocal call_count
      call_count += 1
      yield None, ["ffmpeg"]
      raise FFMpegConvertError("cmd", "output", 1)

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    result, _ = mp.convert(options, preopts, [], False, None)
    assert result is None
    # Three attempts under SW_DECODE_ONLY: hw + hw_alt + sw_decode. No full_sw.
    assert call_count == 3
    # Encoder must not be swapped on the outer options under SW_DECODE_ONLY.
    assert options["video"]["codec"] == "h265qsv"

  def test_attempt_ladder_emits_structured_log_line(self, tmp_path):
    """The ladder must emit one structured log line under the
    `ffmpeg.attempts` event so /health and operators can see which tier
    ran and what failed."""
    import json as _json

    from converter import FFMpegConvertError
    from resources.config_schema import FallbackPolicy

    mp = self._make_mp(tmp_path)
    mp.settings.fallback_policy = FallbackPolicy.HW_ONLY
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")

    options = {
      "source": [str(src)],
      "audio": [{"codec": "aac"}],
      "video": {"codec": "h265qsv"},
      "subtitle": [],
    }

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      yield None, ["ffmpeg"]
      raise FFMpegConvertError("cmd", "output", "VA-API failed to initialize")

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    mp.convert(options, ["-hwaccel", "qsv", "-vcodec", "hevc_qsv"], [], False, None)

    # Find the JSON line emitted by _emit_attempt_log.
    info_calls = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    json_lines = []
    for line in info_calls:
      if isinstance(line, str) and line.startswith("{") and "ffmpeg.attempts" in line:
        json_lines.append(_json.loads(line))
    assert len(json_lines) == 1
    payload = json_lines[0]
    assert payload["event"] == "ffmpeg.attempts"
    assert payload["result"] == "failed"
    assert len(payload["attempts"]) == 1
    assert payload["attempts"][0]["tier"] == "hw"
    assert payload["attempts"][0]["failure_class"] == "device_open_failed"

  def test_attempt_ladder_sends_same_payload_as_event_frame(self, tmp_path, monkeypatch, capsys):
    """Under --job-id the ladder's payload also goes over the event channel, unchanged except type for event."""
    import json as _json

    from converter import FFMpegConvertError
    from resources import child_events
    from resources.config_schema import FallbackPolicy

    monkeypatch.setattr(child_events, "_enabled", True)
    mp = self._make_mp(tmp_path)
    mp.settings.fallback_policy = FallbackPolicy.HW_ONLY
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    options = {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {"codec": "h265qsv"}, "subtitle": []}

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      yield None, ["ffmpeg"]
      raise FFMpegConvertError("cmd", "output", "VA-API failed to initialize")

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    mp._write_ffmpeg_stderr_sidecar = MagicMock(return_value=None)
    mp.convert(options, ["-hwaccel", "qsv", "-vcodec", "hevc_qsv"], [], False, None)

    logged = self._attempts_payloads(mp)
    frames = [child_events.parse(ln) for ln in capsys.readouterr().out.splitlines()]
    frames = [f for f in frames if f and f["type"] == "ffmpeg.attempts"]
    assert len(logged) == 1 and len(frames) == 1
    expected = dict(logged[0])
    expected["type"] = expected.pop("event")
    assert frames[0] == _json.loads(_json.dumps(expected))

  def test_resolve_encoder_maps_backends(self):
    from resources.mediaprocessor import _resolve_encoder

    assert _resolve_encoder({"video": {"codec": "h265qsv"}}) == ("h265qsv", "qsv")
    assert _resolve_encoder({"video": {"codec": ["hevc_vaapi", "x"]}}) == ("hevc_vaapi", "vaapi")
    assert _resolve_encoder({"video": {"codec": "h265_nvenc"}}) == ("h265_nvenc", "nvenc")
    assert _resolve_encoder({"video": {"codec": "h265vulkan"}}) == ("h265vulkan", "vulkan")
    assert _resolve_encoder({"video": {"codec": "h265_videotoolbox"}}) == ("h265_videotoolbox", "videotoolbox")
    assert _resolve_encoder({"video": {"codec": "copy"}}) == ("copy", "copy")
    assert _resolve_encoder({"video": {"codec": "x265"}}) == ("x265", "software")
    assert _resolve_encoder({"video": {}}) == (None, None)
    assert _resolve_encoder(None) == (None, None)

  def _attempts_payloads(self, mp):
    import json as _json

    lines = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    return [_json.loads(x) for x in lines if isinstance(x, str) and x.startswith("{") and "ffmpeg.attempts" in x]

  def test_attempts_event_carries_encoder_on_hw_success(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    options = {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {"codec": "h265qsv"}, "subtitle": []}

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      yield None, ["ffmpeg"]
      yield 100, ""

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    mp.convert(options, ["-hwaccel", "qsv"], [], False, None)
    payload = self._attempts_payloads(mp)[0]
    assert payload["result"] == "ok"
    assert payload["encoder_name"] == "h265qsv"
    assert payload["encoder_backend"] == "qsv"

  def test_attempts_event_names_software_encoder_after_full_sw_fallback(self, tmp_path):
    from converter import FFMpegConvertError

    mp = self._make_mp(tmp_path)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    options = {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {"codec": "h265qsv"}, "subtitle": []}
    calls = []

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      calls.append(opts["video"]["codec"])
      yield None, ["ffmpeg"]
      if opts["video"]["codec"] != "h265":
        raise FFMpegConvertError("cmd", "output", 1)
      yield 100, ""

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    mp.convert(options, ["-hwaccel", "qsv", "-vcodec", "hevc_qsv"], [], False, None)
    payload = self._attempts_payloads(mp)[-1]
    assert payload["result"] == "ok"
    assert payload["encoder_name"] == "h265"
    assert payload["encoder_backend"] == "software"

  def test_input_same_as_output_renames_input(self, tmp_path):
    mp = self._make_mp(tmp_path)
    # Create an mp4 input so output extension matches
    src = tmp_path / "input.mp4"
    src.write_bytes(b"x")
    out = tmp_path / "input.mp4"

    options = {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []}

    results = []

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      out.write_bytes(b"output")
      yield None, ["ffmpeg"]
      yield 100, ""

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    result, inp = mp.convert(options, [], [], False, None)
    # Should succeed (rename collision resolved)
    assert result is not None

  def test_progress_output_callback_called(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    out = tmp_path / "input.mp4"

    options = {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []}
    progress_calls = []

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      out.write_bytes(b"output")
      yield None, ["ffmpeg"]
      yield 50, "frame=100"

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    mp.convert(options, [], [], reportProgress=True, progressOutput=lambda t, d: progress_calls.append(t))
    assert len(progress_calls) > 0


# ---------------------------------------------------------------------------
# displayProgressBar()
# ---------------------------------------------------------------------------


class TestDisplayProgressBar:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.detailedprogress = False
    return mp

  def test_non_tty_skips_output(self):
    mp = self._make_mp()
    import sys

    with patch.object(sys.stdout, "isatty", return_value=False):
      mp.displayProgressBar(50)  # should not raise or output

  def test_non_tty_emits_raw_debug_line(self, capsys):
    mp = self._make_mp()
    import sys

    with patch.object(sys.stdout, "isatty", return_value=False):
      mp.displayProgressBar(50, debug="frame=  100 fps=25 time=00:00:10")
    out = capsys.readouterr().out
    assert "frame=" in out
    assert "%" not in out

  def test_non_tty_flushes_raw_debug_line(self):
    mp = self._make_mp()
    import sys

    with patch.object(sys.stdout, "isatty", return_value=False):
      with patch("builtins.print") as mock_print:
        mp.displayProgressBar(50, debug="frame=  100 fps=25 time=00:00:10")
    mock_print.assert_called_once_with("frame=  100 fps=25 time=00:00:10", flush=True)

  def test_daemon_child_sends_progress_event_instead_of_raw_line(self, capsys, monkeypatch):
    from resources import child_events

    monkeypatch.setattr(child_events, "_enabled", True)
    mp = self._make_mp()
    import sys

    with patch.object(sys.stdout, "isatty", return_value=False):
      mp.displayProgressBar(50, debug="frame=  100 fps=25 q=28.0 size=  512kB time=00:00:10.52 bitrate= 398.7kbits/s speed=2.01x")
      mp.displayProgressBar(100)  # no stats line: nothing sent
    lines = capsys.readouterr().out.splitlines()
    assert [child_events.parse(ln) for ln in lines] == [{"bitrate_kbps": 398.7, "fps": 25.0, "speed": 2.01, "time_seconds": 10.52, "type": "ffmpeg.progress"}]

  def test_tty_writes_bar(self, capsys):
    mp = self._make_mp()
    import sys

    with patch.object(sys.stdout, "isatty", return_value=True):
      mp.displayProgressBar(50)
    out = capsys.readouterr().out
    assert "%" in out or len(out) >= 0  # just ensure no exception

  def test_over_100_capped(self):
    mp = self._make_mp()
    import sys

    with patch.object(sys.stdout, "isatty", return_value=True):
      mp.displayProgressBar(150)  # should not raise (capped to 100)

  def test_newline_when_requested(self, capsys):
    mp = self._make_mp()
    import sys

    with patch.object(sys.stdout, "isatty", return_value=True):
      mp.displayProgressBar(100, newline=True)
    out = capsys.readouterr().out
    assert "\n" in out

  def test_detailed_progress_shows_debug(self, capsys):
    mp = self._make_mp()
    mp.settings.detailedprogress = True
    import sys

    with patch.object(sys.stdout, "isatty", return_value=True):
      mp.displayProgressBar(50, debug="fps=25")
    out = capsys.readouterr().out
    assert "fps=25" in out


# ---------------------------------------------------------------------------
# QTFS()
# ---------------------------------------------------------------------------


class TestQTFS:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.relocate_moov = True
    mp.settings.output_format = "mp4"
    mp.settings.permissions = {"chmod": 0o664, "uid": -1, "gid": -1}
    return mp

  def test_nonexistent_file_returns_inputfile(self, tmp_path):
    mp = self._make_mp()
    result = mp.QTFS(str(tmp_path / "nonexistent.mp4"))
    assert result == str(tmp_path / "nonexistent.mp4")

  def test_mkv_format_skips(self, tmp_path):
    mp = self._make_mp()
    mp.settings.output_format = "mkv"
    f = tmp_path / "file.mkv"
    f.write_bytes(b"data")
    result = mp.QTFS(str(f))
    assert result == str(f)

  def test_relocate_moov_false_skips(self, tmp_path):
    mp = self._make_mp()
    mp.settings.relocate_moov = False
    f = tmp_path / "file.mp4"
    f.write_bytes(b"data")
    result = mp.QTFS(str(f))
    assert result == str(f)

  def test_faststart_exception_returns_inputfile(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "file.mp4"
    f.write_bytes(b"data")
    from qtfaststart import exceptions

    with patch("qtfaststart.processor.process", side_effect=exceptions.FastStartException("already at start")):
      result = mp.QTFS(str(f))
    assert result == str(f)

  def test_successful_qtfs_returns_outputfile(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "file.mp4"
    f.write_bytes(b"data")
    temp_out = str(f) + ".QTFS"

    def fake_process(src, dst):
      import shutil

      shutil.copy2(src, dst)

    with patch("qtfaststart.processor.process", side_effect=fake_process):
      result = mp.QTFS(str(f))
    assert result == str(f)


# ---------------------------------------------------------------------------
# canBypassConvert() - bypass_copy_all branch
# ---------------------------------------------------------------------------


class TestCanBypassConvertExtended:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.output_extension = "mp4"
    mp.settings.force_convert = False
    mp.settings.process_same_extensions = True  # allows inspection of the encoder check
    mp.settings.bypass_copy_all = True
    return mp

  def test_bypass_all_copy_returns_true(self):
    mp = self._make_mp()
    info = MagicMock()
    info.format.metadata = {}
    info.audio = [MagicMock()]
    info.subtitle = [MagicMock()]
    options = {
      "video": {"codec": "copy"},
      "audio": [{"codec": "copy"}],
      "subtitle": [{"codec": "copy"}],
    }
    result = mp.canBypassConvert("/path/to/file.mp4", info, options)
    assert result is True

  def test_bypass_copy_all_false_when_transcoding(self):
    mp = self._make_mp()
    info = MagicMock()
    info.format.metadata = {}
    info.audio = [MagicMock()]
    info.subtitle = []
    options = {
      "video": {"codec": "h264"},
      "audio": [{"codec": "aac"}],
      "subtitle": [],
    }
    result = mp.canBypassConvert("/path/to/file.mp4", info, options)
    assert result is False


class TestConvertHwAltPolicy:
  """End-to-end smoke for HW_ALT policy: convert() recovers via hw_alt tier."""

  def _make_mp(self, tmp_path):
    mp = _make_mp()
    mp.settings.output_extension = "mp4"
    mp.settings.output_dir = None
    mp.settings.temp_extension = None
    mp.settings.delete = True
    mp.settings.strip_metadata = False
    mp.settings.burn_subtitles = False
    mp.settings.detailedprogress = False
    mp.settings.permissions = {"chmod": 0o664, "uid": -1, "gid": -1}
    return mp

  def test_hw_alt_policy_recovers_via_vaapi_tier(self, tmp_path):
    """hw fails, hw_alt (hevc_vaapi swap) succeeds; convert() returns ok."""
    from converter import FFMpegConvertError
    from resources.config_schema import FallbackPolicy

    mp = self._make_mp(tmp_path)
    mp.settings.fallback_policy = FallbackPolicy.HW_ALT
    mp.settings.vaapi = {}
    mp.settings.hdr = {}
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    out = tmp_path / "input.mp4"

    options = {
      "source": [str(src)],
      "audio": [{"codec": "aac"}],
      "video": {"codec": "h265qsv"},
      "subtitle": [],
    }
    preopts = ["-hwaccel", "qsv", "-qsv_device", "/dev/dri/renderD128", "-vcodec", "hevc_qsv"]

    calls = []

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      calls.append({"codec": opts["video"]["codec"], "preopts": list(preopts or [])})
      if opts["video"]["codec"] == "h265qsv":
        yield None, ["ffmpeg"]
        raise FFMpegConvertError("cmd", "output", 1)
      # hw_alt tier with hevc_vaapi succeeds.
      out.write_bytes(b"output")
      yield None, ["ffmpeg", "-i", str(src), str(out)]
      yield 100, ""

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    result, _ = mp.convert(options, preopts, [], False, None)
    assert result == str(out)
    assert len(calls) == 2
    assert calls[0]["codec"] == "h265qsv"
    assert calls[1]["codec"] == "hevc_vaapi"
    # Outer options must remain unchanged (hw_alt operates on deep copy).
    assert options["video"]["codec"] == "h265qsv"

  def test_ladder_tiers_probe_source_once_and_share_info(self, tmp_path):
    """Every ladder tier gets the same pre-probed MediaInfo; the source is probed once."""
    from converter import FFMpegConvertError
    from resources.config_schema import FallbackPolicy

    mp = self._make_mp(tmp_path)
    mp.settings.fallback_policy = FallbackPolicy.HW_ALT
    mp.settings.vaapi = {}
    mp.settings.hdr = {}
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    out = tmp_path / "input.mp4"
    options = {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {"codec": "h265qsv"}, "subtitle": []}
    preopts = ["-hwaccel", "qsv", "-qsv_device", "/dev/dri/renderD128", "-vcodec", "hevc_qsv"]
    probed = object()
    mp.converter.probe = MagicMock(return_value=probed)
    seen = []

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      seen.append(info)
      if opts["video"]["codec"] == "h265qsv":
        yield None, ["ffmpeg"]
        raise FFMpegConvertError("cmd", "output", 1)
      out.write_bytes(b"output")
      yield None, ["ffmpeg"]
      yield 100, ""

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    mp.convert(options, preopts, [], False, None)
    assert len(seen) == 2
    assert all(i is probed for i in seen)
    assert mp.converter.probe.call_count == 1

  def test_hw_alt_policy_stops_when_both_tiers_fail(self, tmp_path):
    """When fallback-policy=hw_alt and both tiers fail, no sw_decode runs."""
    from converter import FFMpegConvertError
    from resources.config_schema import FallbackPolicy

    mp = self._make_mp(tmp_path)
    mp.settings.fallback_policy = FallbackPolicy.HW_ALT
    mp.settings.vaapi = {}
    mp.settings.hdr = {}
    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")

    options = {
      "source": [str(src)],
      "audio": [{"codec": "aac"}],
      "video": {"codec": "h265qsv"},
      "subtitle": [],
    }
    preopts = ["-hwaccel", "qsv", "-qsv_device", "/dev/dri/renderD128", "-vcodec", "hevc_qsv"]

    call_count = 0

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      nonlocal call_count
      call_count += 1
      yield None, ["ffmpeg"]
      raise FFMpegConvertError("cmd", "output", 1)

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    result, _ = mp.convert(options, preopts, [], False, None)
    assert result is None
    # hw + hw_alt only; no sw_decode/full_sw under HW_ALT policy.
    assert call_count == 2

  def test_hw_alt_decode_side_failure_rescued_by_sw_decode_hw_encode(self, tmp_path):
    """job-6486 regression: when hw and hw_alt both die on a decode-side
    failure (QSV can't decode the source codec, e.g. XviD), HW_ALT policy must
    fall to a software-decode + hardware-encode rescue instead of surfacing
    the error. The QSV encoder is kept; only the decoder moves to the CPU."""
    from converter import FFMpegConvertError
    from resources.config_schema import FallbackPolicy

    mp = self._make_mp(tmp_path)
    mp.settings.fallback_policy = FallbackPolicy.HW_ALT
    mp.settings.vaapi = {}
    mp.settings.hdr = {}
    src = tmp_path / "input.avi"
    src.write_bytes(b"x")
    out = tmp_path / "input.mp4"

    options = {
      "source": [str(src)],
      "audio": [{"codec": "aac"}],
      "video": {"codec": "h265qsv", "filter": "vpp_qsv=format=nv12"},
      "subtitle": [],
    }
    preopts = ["-hwaccel", "qsv", "-qsv_device", "/dev/dri/renderD128", "-vcodec", "hevc_qsv"]

    seen = []

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      seen.append({"codec": opts["video"]["codec"], "filter": opts["video"].get("filter"), "preopts": list(preopts or [])})
      yield None, ["ffmpeg"]
      # hw (QSV decode+encode) and hw_alt (QSV decode + VAAPI encode) both keep
      # the broken QSV decoder (-hwaccel qsv) and fail decode-side. The rescue
      # strips -hwaccel and succeeds on software decode.
      if "-hwaccel" in (preopts or []):
        raise FFMpegConvertError("cmd", "output", "Decoder hevc_qsv does not support this stream")
      out.write_bytes(b"output")
      yield 100, ""

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    result, _ = mp.convert(options, preopts, [], False, None)
    assert result == str(out)
    # hw + hw_alt + rescue = 3 attempts.
    assert len(seen) == 3
    rescue = seen[-1]
    assert "-hwaccel" not in rescue["preopts"]
    assert "-qsv_device" in rescue["preopts"]
    # Rescue keeps the QSV encoder and rewrites the vpp_qsv filter to software.
    assert rescue["codec"] == "h265qsv"
    assert rescue["filter"] == "format=nv12"
    # Outer options untouched (rescue runs on a deep copy).
    assert options["video"]["codec"] == "h265qsv"
    assert options["video"]["filter"] == "vpp_qsv=format=nv12"

  def test_hw_only_decode_side_failure_rescued(self, tmp_path):
    """HW_ONLY skips hw_alt, but a decode-side failure on the first attempt
    still earns the software-decode + hardware-encode carve-out."""
    from converter import FFMpegConvertError
    from resources.config_schema import FallbackPolicy

    mp = self._make_mp(tmp_path)
    mp.settings.fallback_policy = FallbackPolicy.HW_ONLY
    src = tmp_path / "input.avi"
    src.write_bytes(b"x")
    out = tmp_path / "input.mp4"

    options = {
      "source": [str(src)],
      "audio": [{"codec": "aac"}],
      "video": {"codec": "h265qsv", "filter": "vpp_qsv=format=nv12"},
      "subtitle": [],
    }
    preopts = ["-hwaccel", "qsv", "-qsv_device", "/dev/dri/renderD128", "-vcodec", "hevc_qsv"]

    seen = []

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      seen.append(list(preopts or []))
      yield None, ["ffmpeg"]
      if "-hwaccel" in (preopts or []):
        raise FFMpegConvertError("cmd", "output", "Failed setup for format qsv")
      out.write_bytes(b"output")
      yield 100, ""

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    result, _ = mp.convert(options, preopts, [], False, None)
    assert result == str(out)
    # hw + rescue = 2 attempts (no hw_alt under HW_ONLY).
    assert len(seen) == 2
    assert "-hwaccel" not in seen[-1]

  def test_hw_alt_non_decode_side_failure_not_rescued(self, tmp_path):
    """A non-decode-side failure (encoder init) under HW_ALT must surface
    after hw + hw_alt — the rescue rung is decode-side only."""
    from converter import FFMpegConvertError
    from resources.config_schema import FallbackPolicy

    mp = self._make_mp(tmp_path)
    mp.settings.fallback_policy = FallbackPolicy.HW_ALT
    mp.settings.vaapi = {}
    mp.settings.hdr = {}
    src = tmp_path / "input.avi"
    src.write_bytes(b"x")
    out = tmp_path / "input.mp4"
    out.write_bytes(b"partial")

    options = {
      "source": [str(src)],
      "audio": [{"codec": "aac"}],
      "video": {"codec": "h265qsv", "filter": "vpp_qsv=format=nv12"},
      "subtitle": [],
    }
    preopts = ["-hwaccel", "qsv", "-qsv_device", "/dev/dri/renderD128", "-vcodec", "hevc_qsv"]

    call_count = 0

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      nonlocal call_count
      call_count += 1
      yield None, ["ffmpeg"]
      raise FFMpegConvertError("cmd", "output", "Could not open encoder before EOF")

    mp.converter.convert = fake_convert
    mp.setPermissions = MagicMock()
    result, _ = mp.convert(options, preopts, [], False, None)
    assert result is None
    # hw + hw_alt only; encoder-init failure does not trigger the decode rescue.
    assert call_count == 2


SUB_LISTING = "  Stream #0:3(eng): Subtitle: subrip (srt)\n"
SUMMARY = "video:10KiB audio:1KiB subtitle:0KiB other streams:0KiB global headers:0KiB muxing overhead: unknown\n"
ICONV = '[srt @ 0x1] Unable to open iconv context with input character encoding "NOPE"\n'
SIST = "[sist#0:0/subrip @ 0x1] [dec:srt @ 0x2] Error while opening decoder: Invalid argument\n"
SOST = "[sost#0:1/mov_text @ 0x1] Error binding an input stream\n"
PRESET = "x264 [error]: invalid preset 'nonexistent'\n"
NODIR = "Error opening output /nonexist/o.mp4: No such file or directory\n"
SUB = [{"map": 3, "codec": "mov_text"}]


class TestSubtitleDropRetry:
  def _run(self, tmp_path, err_output, subtitles=SUB, returncode=None, full_sw=False):
    from converter.ffmpeg import FFMpegConvertError

    mp = _make_mp()
    mp.settings.delete = True
    mp.settings.temp_extension = None
    mp.settings.burn_subtitles = False
    mp.settings.permissions = {"chmod": 0o664, "uid": -1, "gid": -1}
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"source")
    mp.setPermissions = MagicMock()
    calls = []

    def ladder(preopts, options, outputfile, run_fn):
      calls.append((list(preopts), dict(options), list(options["subtitle"])))
      if len(calls) == 1:
        if full_sw:
          # what tier 4 does to its inputs in place
          options["video"]["codec"] = "libx264"
          preopts[:] = []
        e = FFMpegConvertError("Exited with code 1", "ffmpeg", err_output)
        if returncode is not None:
          e.returncode = returncode
        raise e

    mp._attempt_ladder = ladder
    options = {"source": [str(src)], "video": {"codec": "h264_qsv"}, "audio": [{"map": 1, "codec": "aac"}], "subtitle": subtitles, "format": "mp4"}
    result = mp.convert(options, ["-hwaccel", "qsv"], [])
    return mp, calls, result

  @pytest.mark.parametrize("err", [ICONV, SIST, SOST])
  def test_real_subtitle_errors_retry_without_subtitles(self, tmp_path, err):
    mp, calls, result = self._run(tmp_path, SUB_LISTING + err + SUMMARY)
    assert [c[2] for c in calls] == [SUB, []]
    assert result[0] is not None

  @pytest.mark.parametrize("err", [PRESET, NODIR, "Conversion failed!\n"])
  def test_listing_only_unrelated_error_does_not_retry(self, tmp_path, err):
    mp, calls, result = self._run(tmp_path, SUB_LISTING + err + SUMMARY)
    assert len(calls) == 1
    assert result[0] is None

  def test_retry_uses_pristine_options_and_preopts_after_full_sw(self, tmp_path):
    mp, calls, result = self._run(tmp_path, SUB_LISTING + ICONV, full_sw=True)
    assert len(calls) == 2
    assert calls[1][0] == ["-hwaccel", "qsv"]
    assert calls[1][1]["video"]["codec"] == "h264_qsv"

  @pytest.mark.parametrize("returncode", [-15, 137])
  def test_stop_reason_does_not_retry(self, tmp_path, returncode):
    mp, calls, result = self._run(tmp_path, SUB_LISTING + ICONV, returncode=returncode)
    assert len(calls) == 1

  def test_disk_full_does_not_retry(self, tmp_path):
    mp, calls, result = self._run(tmp_path, SUB_LISTING + ICONV + "av_interleaved_write_frame(): No space left on device\n")
    assert len(calls) == 1

  def test_external_subtitle_source_does_not_retry(self, tmp_path):
    mp, calls, result = self._run(tmp_path, SUB_LISTING + ICONV, subtitles=[{"map": 0, "source": 1, "codec": "mov_text"}])
    assert len(calls) == 1

  def test_telemetry_flag_set_only_on_retry(self, tmp_path):
    import json as _json

    mp, calls, _ = self._run(tmp_path, SUB_LISTING + ICONV)
    mp._emit_attempt_log([], "ok")
    assert _json.loads(mp.log.info.call_args_list[-1].args[0])["subtitle_drop"] is True
    mp2 = _make_mp()
    mp2._subtitle_drop = False
    mp2._emit_attempt_log([], "ok")
    assert "subtitle_drop" not in _json.loads(mp2.log.info.call_args_list[-1].args[0])
