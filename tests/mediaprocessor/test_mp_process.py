"""Tests for MediaProcessor process(), fullprocess(), post() and output-size verification."""

import json
import os
import shutil
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from converter.ffmpeg import MediaInfo
from tests.mediaprocessor.helpers import _make_mp


class TestBitrateProfileIntegration:
  """Test that a matching crf-profile forces transcode and sets vbitrate/maxrate/bufsize."""

  def _make_mp(self, tmp_yaml, vbitrate_profiles, vmaxbitrate=0):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["h264"]
      settings.vmaxbitrate = vmaxbitrate
      settings.vbitrate_profiles = vbitrate_profiles

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"h264": "libx264", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def test_profile_match_sets_vbitrate_maxrate_bufsize(self, tmp_yaml, make_media_info):
    profiles = [{"source_kbps": 0, "target": 3000, "maxrate": 6000}]
    mp = self._make_mp(tmp_yaml, vbitrate_profiles=profiles)
    info = make_media_info(video_codec="h264", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["bitrate"] == 3000
    assert options["video"]["maxrate"] == "6000k"
    assert options["video"]["bufsize"] == "12000k"

  def test_profile_match_forces_transcode(self, tmp_yaml, make_media_info):
    profiles = [{"source_kbps": 0, "target": 3000, "maxrate": 6000}]
    mp = self._make_mp(tmp_yaml, vbitrate_profiles=profiles)
    info = make_media_info(video_codec="h264", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] != "copy"

  def test_no_profiles_leaves_vbv_unset_without_maxbitrate(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vbitrate_profiles=[], vmaxbitrate=0)
    info = make_media_info(video_codec="h264", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["maxrate"] is None
    assert options["video"]["bufsize"] is None

  def test_uhd_does_not_clamp_to_hd_profile(self, tmp_yaml, make_media_info):
    # Regression: a 4K source with no UHD profiles was getting clamped by
    # the HD profile's 2500k cap and crashing hevc_qsv mid-stream.
    hd_profiles = [{"source_kbps": 0, "target": 2000, "maxrate": 2500}]
    mp = self._make_mp(tmp_yaml, vbitrate_profiles=[], vmaxbitrate=0)
    mp.settings.vbitrate_profiles_hd = hd_profiles
    mp.settings.vbitrate_profiles_uhd = []
    info = make_media_info(video_codec="h264", video_bitrate=20000000, video_width=3840, video_height=2160, total_bitrate=20128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    # UHD must not pick up the HD profile's 2500k maxrate.
    assert options["video"]["maxrate"] != "2500k"

  def test_sdr_10bit_source_does_not_produce_main10(self, tmp_yaml, make_media_info):
    # Regression: SDR yuv420p10le sources copied profile=main10 through
    # to the output and got labelled "FHD HDR" with no HDR metadata.
    mp = self._make_mp(tmp_yaml, vbitrate_profiles=[], vmaxbitrate=0)
    info = make_media_info(video_codec="h265", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    info.video.pix_fmt = "yuv420p10le"
    info.video.profile = "main10"
    info.video.framedata = {"color_space": "bt709", "color_primaries": "bt709", "color_transfer": "bt709"}
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    # SDR-coerce must downgrade the chosen pix_fmt and profile.
    assert options["video"]["pix_fmt"] != "yuv420p10le"
    assert options["video"]["profile"] not in ("main10", "main12", "high10", "high12")


# ---------------------------------------------------------------------------
# fullprocess
# ---------------------------------------------------------------------------


class TestFullProcess:
  """Tests for the fullprocess() orchestration method."""

  def _make_mp(self):
    mp = _make_mp()
    mp.settings.tagfile = False
    mp.settings.relocate_moov = False
    mp.settings.naming_enabled = False
    mp.settings.plexmatch_enabled = False
    mp.settings.postprocess = False
    mp.settings.Plex = {"refresh": False}
    mp.settings.taglanguage = None
    mp.settings.output_format = "mp4"
    mp.deletesubs = set()
    return mp

  def test_invalid_source_returns_false(self):
    mp = self._make_mp()
    mp.isValidSource = MagicMock(return_value=None)
    result = mp.fullprocess("/fake/file.mkv", "movie")
    assert result is False

  def test_process_fails_returns_false(self):
    mp = self._make_mp()
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    mp.process = MagicMock(return_value=None)
    result = mp.fullprocess("/fake/file.mkv", "movie", tagdata=MagicMock())
    assert result is False

  def test_successful_path_returns_output_files(self):
    mp = self._make_mp()
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    output = {
      "output": "/fake/file.mp4",
      "external_subs": [],
      "options": {"audio": []},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.process = MagicMock(return_value=output)
    mp.restoreFromOutput = MagicMock(side_effect=lambda i, o, **kw: o)
    mp.replicate = MagicMock(return_value=["/fake/file.mp4"])
    mp.setPermissions = MagicMock()
    mp.post = MagicMock()
    mp.getDefaultAudioLanguage = MagicMock(return_value="eng")
    result = mp.fullprocess("/fake/file.mkv", "movie", tagdata=MagicMock(), post=True)
    assert result == ["/fake/file.mp4"]
    mp.post.assert_called_once()

  @pytest.mark.parametrize("action,original,expected_guess,expected_copy", [("copy", "Orig.2020.WEBRip.mkv", "Orig.2020.WEBRip.mkv", True), ("transcode", None, "file.mkv", False)])
  def test_rename_passes_guessit_and_copy_flag(self, action, original, expected_guess, expected_copy):
    mp = self._make_mp()
    mp.settings.naming_enabled = True
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    output = {"output": "/fake/file.mp4", "external_subs": [], "options": {"video": {"action": action}}, "x": 1, "y": 1, "cues_to_front": False}
    mp.process = MagicMock(return_value=output)
    mp.restoreFromOutput = MagicMock(side_effect=lambda i, o: o)
    mp.replicate = MagicMock(return_value=["/fake/file.mp4"])
    mp.setPermissions = MagicMock()
    mp.getDefaultAudioLanguage = MagicMock(return_value="eng")
    with (
      patch("guessit.guessit", return_value={"source": "Web"}) as g,
      patch("resources.naming.generate_name", return_value=None) as gn,
    ):
      mp.fullprocess("/fake/file.mkv", "movie", tagdata=MagicMock(), original=original, post=False)
    g.assert_called_once_with(expected_guess)
    assert gn.call_args.kwargs["guess_data"] == {"source": "Web"}
    assert gn.call_args.kwargs["video_copied"] is expected_copy

  def test_rename_guessit_failure_falls_back_to_no_guess(self):
    mp = self._make_mp()
    mp.settings.naming_enabled = True
    mp.isValidSource = MagicMock(return_value=MagicMock())
    output = {"output": "/fake/file.mp4", "external_subs": [], "options": {"video": {"action": "copy"}}, "x": 1, "y": 1, "cues_to_front": False}
    mp.process = MagicMock(return_value=output)
    mp.restoreFromOutput = MagicMock(side_effect=lambda i, o: o)
    mp.replicate = MagicMock(return_value=["/fake/file.mp4"])
    mp.setPermissions = MagicMock()
    mp.getDefaultAudioLanguage = MagicMock(return_value="eng")
    with (
      patch("guessit.guessit", side_effect=ValueError("boom")),
      patch("resources.naming.generate_name", return_value=None) as gn,
    ):
      mp.fullprocess("/fake/file.mkv", "movie", tagdata=MagicMock(), original="Orig.2020.h264.mkv", post=False)
    gn.assert_called_once()
    assert gn.call_args.kwargs["guess_data"] is None
    assert gn.call_args.kwargs["original"] == "Orig.2020.h264.mkv"

  def test_post_false_skips_post(self):
    mp = self._make_mp()
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    output = {
      "output": "/fake/file.mp4",
      "external_subs": [],
      "options": {"audio": []},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.process = MagicMock(return_value=output)
    mp.restoreFromOutput = MagicMock(side_effect=lambda i, o, **kw: o)
    mp.replicate = MagicMock(return_value=["/fake/file.mp4"])
    mp.setPermissions = MagicMock()
    mp.post = MagicMock()
    mp.getDefaultAudioLanguage = MagicMock(return_value="eng")
    result = mp.fullprocess("/fake/file.mkv", "movie", tagdata=MagicMock(), post=False)
    assert result == ["/fake/file.mp4"]
    mp.post.assert_not_called()

  def test_tagging_enabled_calls_write_tags(self):
    mp = self._make_mp()
    mp.settings.tagfile = True
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    tagdata = MagicMock()
    tagdata.tmdbid = 12345
    output = {
      "output": "/fake/file.mp4",
      "external_subs": [],
      "options": {"audio": []},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.process = MagicMock(return_value=output)
    mp.restoreFromOutput = MagicMock(side_effect=lambda i, o, **kw: o)
    mp.replicate = MagicMock(return_value=["/fake/file.mp4"])
    mp.setPermissions = MagicMock()
    mp.post = MagicMock()
    mp.getDefaultAudioLanguage = MagicMock(return_value="eng")
    mp.fullprocess("/fake/file.mkv", "movie", tagdata=tagdata, post=False)
    tagdata.writeTags.assert_called_once()

  def test_metadata_fetch_exception_continues(self):
    mp = self._make_mp()
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    output = {
      "output": "/fake/file.mp4",
      "external_subs": [],
      "options": {"audio": []},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.process = MagicMock(return_value=output)
    mp.restoreFromOutput = MagicMock(side_effect=lambda i, o, **kw: o)
    mp.replicate = MagicMock(return_value=["/fake/file.mp4"])
    mp.setPermissions = MagicMock()
    mp.post = MagicMock()
    mp.getDefaultAudioLanguage = MagicMock(return_value="eng")
    # No tagdata provided, so Metadata() will be called; patch it to raise
    with patch("resources.mediaprocessor.Metadata", side_effect=Exception("tmdb error")):
      result = mp.fullprocess("/fake/file.mkv", "movie", post=False)
    # Should still complete successfully (tagdata=None after exception)
    assert result == ["/fake/file.mp4"]

  def test_exception_in_process_returns_false(self):
    mp = self._make_mp()
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    mp.process = MagicMock(side_effect=Exception("unexpected"))
    result = mp.fullprocess("/fake/file.mkv", "movie", tagdata=MagicMock())
    assert result is False

  def test_relocate_moov_called_when_enabled(self):
    mp = self._make_mp()
    mp.settings.relocate_moov = True
    mp.settings.tagfile = True
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    tagdata = MagicMock()
    tagdata.tmdbid = 1
    output = {
      "output": "/fake/file.mp4",
      "external_subs": [],
      "options": {"audio": []},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.process = MagicMock(return_value=output)
    mp.restoreFromOutput = MagicMock(side_effect=lambda i, o, **kw: o)
    mp.replicate = MagicMock(return_value=["/fake/file.mp4"])
    mp.setPermissions = MagicMock()
    mp.post = MagicMock()
    mp.getDefaultAudioLanguage = MagicMock(return_value="eng")
    mp.QTFS = MagicMock()
    # tagging won't raise
    tagdata.writeTags = MagicMock()
    mp.fullprocess("/fake/file.mkv", "movie", tagdata=tagdata, post=False)
    mp.QTFS.assert_called_once()

  def test_external_subs_replicated(self):
    mp = self._make_mp()
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    sub_path = "/fake/file.eng.srt"
    output = {
      "output": "/fake/file.mp4",
      "external_subs": [sub_path],
      "options": {"audio": []},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.process = MagicMock(return_value=output)
    mp.restoreFromOutput = MagicMock(side_effect=lambda i, o, **kw: o)
    mp.replicate = MagicMock(return_value=["/fake/file.mp4"])
    mp.setPermissions = MagicMock()
    mp.post = MagicMock()
    mp.getDefaultAudioLanguage = MagicMock(return_value="eng")
    with patch("os.path.exists", return_value=True):
      mp.fullprocess("/fake/file.mkv", "movie", tagdata=MagicMock(), post=False)
    # replicate called once for main output + once for sub
    assert mp.replicate.call_count == 2


# ---------------------------------------------------------------------------
# post()
# ---------------------------------------------------------------------------


class TestPost:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.postprocess = False
    mp.settings.Plex = {"refresh": False}
    return mp

  def test_no_postprocess_no_plex_noop(self):
    mp = self._make_mp()
    mp.post(["/fake/file.mp4"], "movie")  # should not raise

  def test_postprocess_runs_scripts(self):
    mp = self._make_mp()
    mp.settings.postprocess = True
    mp.settings.waitpostprocess = False
    with patch("resources.mediaprocessor.PostProcessor") as MockPP:
      pp_instance = MagicMock()
      MockPP.return_value = pp_instance
      mp.post(["/fake/file.mp4"], "movie", tmdbid=123)
    MockPP.assert_called_once()
    pp_instance.setEnv.assert_called_once()
    pp_instance.run_scripts.assert_called_once()

  def test_plex_refresh_called(self):
    mp = self._make_mp()
    mp.settings.Plex = {"refresh": True}
    with patch("resources.mediaprocessor.plex.refreshPlex") as mock_refresh:
      mp.post(["/fake/file.mp4"], "movie")
    mock_refresh.assert_called_once()

  def test_plex_refresh_exception_logged(self):
    mp = self._make_mp()
    mp.settings.Plex = {"refresh": True}
    with patch("resources.mediaprocessor.plex.refreshPlex", side_effect=Exception("plex down")):
      mp.post(["/fake/file.mp4"], "movie")  # should not raise
    # Media-server failures log at WARNING (no traceback noise) so they
    # don't look like job failures in operator dashboards.
    mp.log.warning.assert_called()


# ---------------------------------------------------------------------------
# process()
# ---------------------------------------------------------------------------


class TestProcess:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.delete = False
    mp.settings.output_dir = None
    mp.settings.output_extension = "mp4"
    mp.settings.output_format = "mp4"
    mp.settings.relocate_moov = False
    mp.settings.recycle_bin = None
    mp.deletesubs = set()
    return mp

  def test_invalid_source_returns_none(self):
    mp = self._make_mp()
    mp.isValidSource = MagicMock(return_value=None)
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    assert mp.process("/fake/input.mkv") is None

  def test_bypass_convert_sets_outputfile_to_inputfile(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"x" * 100)
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.generateOptions = MagicMock(return_value=({"video": {}, "audio": []}, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=True)
    mp.getDimensions = MagicMock(return_value={"x": 1920, "y": 1080})
    mp._cleanup_input = MagicMock(return_value=False)
    result = mp.process(str(src))
    assert result is not None
    assert result["output"] == str(src)
    assert result["input"] == str(src)

  def test_generate_options_exception_returns_none(self):
    mp = self._make_mp()
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.generateOptions = MagicMock(side_effect=Exception("options error"))
    result = mp.process("/fake/input.mkv", info=info)
    assert result is None

  def test_run_ffmpeg_failure_returns_none(self):
    mp = self._make_mp()
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    options = {"video": {}, "audio": [{"map": 1, "codec": "aac"}]}
    mp.generateOptions = MagicMock(return_value=(options, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=False)
    mp._run_ffmpeg = MagicMock(return_value=(None, "/fake/input.mkv", []))
    result = mp.process("/fake/input.mkv", info=info)
    assert result is None

  def _media(self, make_stream, make_format, duration, videos=1, cover=0, unknown=0):
    info = MediaInfo()
    info.format = make_format(duration=duration)
    index = 0
    for _ in range(videos):
      info.streams.append(make_stream(type="video", codec="h264", index=index))
      index += 1
    info.streams.append(make_stream(type="audio", codec="aac", index=index))
    index += 1
    for _ in range(cover):
      info.streams.append(make_stream(type="video", codec="mjpeg", index=index, attached_pic=True))
      index += 1
    for _ in range(unknown):
      info.streams.append(make_stream(type="data", codec="", index=index))
      index += 1
    return info

  def _convert_mp(self, tmp_path, src_info, out_info):
    mp = self._make_mp()
    mp.settings.delete = True
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"source")
    out = tmp_path / "movie.mp4"
    out.write_bytes(b"output")
    mp.isValidSource = MagicMock(return_value=src_info)
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.generateOptions = MagicMock(return_value=({"video": {}, "audio": [{"map": 1, "codec": "aac"}]}, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=False)
    mp._run_ffmpeg = MagicMock(return_value=(str(out), str(src), []))
    mp.getDimensions = MagicMock(return_value={"x": 1920, "y": 1080})
    mp.removeFile = MagicMock()
    mp.converter.probe = MagicMock(return_value=out_info)
    return mp, src, out

  def _verify_events(self, mp):
    return [json.loads(c.args[0]) for c in mp.log.info.call_args_list if c.args and isinstance(c.args[0], str) and c.args[0].startswith("{") and "output.verify" in c.args[0]]

  def test_truncated_output_fails_keeps_source_and_renames_output(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 7200.0)
    out_info = self._media(make_stream, make_format, 3600.0)
    mp, src, out = self._convert_mp(tmp_path, src_info, out_info)
    assert mp.process(str(src), info=src_info) is None
    failed = tmp_path / "movie.mp4.failed"
    assert src.exists() and not out.exists()
    assert failed.read_bytes() == b"output"
    mp.removeFile.assert_not_called()
    warnings = [c.args[0] for c in mp.log.warning.call_args_list]
    assert any("[output-verify]" in w and "duration" in w and str(failed) in w and "\n" not in w for w in warnings)

  def test_failed_name_is_numbered_never_overwritten(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 7200.0)
    out_info = self._media(make_stream, make_format, 3600.0)
    mp, src, out = self._convert_mp(tmp_path, src_info, out_info)
    (tmp_path / "movie.mp4.failed").write_bytes(b"older")
    (tmp_path / "movie.mp4.failed.2").write_bytes(b"older2")
    assert mp.process(str(src), info=src_info) is None
    assert (tmp_path / "movie.mp4.failed").read_bytes() == b"older"
    assert (tmp_path / "movie.mp4.failed.2").read_bytes() == b"older2"
    assert (tmp_path / "movie.mp4.failed.3").read_bytes() == b"output"
    assert src.exists() and not out.exists()

  def test_verify_failure_emits_structured_event(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 7200.0)
    out_info = self._media(make_stream, make_format, 3600.0)
    mp, src, out = self._convert_mp(tmp_path, src_info, out_info)
    mp.process(str(src), info=src_info)
    events = self._verify_events(mp)
    assert len(events) == 1
    assert events[0]["failure_class"] == "output_verify_failed"
    assert events[0]["reason"] == "duration 3600s vs 7200s"
    assert str(tmp_path) not in events[0]["reason"]

  def test_verify_failure_sends_event_frame(self, tmp_path, make_stream, make_format, monkeypatch, capsys):
    from resources import child_events

    monkeypatch.setattr(child_events, "_enabled", True)
    src_info = self._media(make_stream, make_format, 7200.0)
    out_info = self._media(make_stream, make_format, 3600.0)
    mp, src, out = self._convert_mp(tmp_path, src_info, out_info)
    mp.process(str(src), info=src_info)
    frames = [child_events.parse(ln) for ln in capsys.readouterr().out.splitlines()]
    assert {"failure_class": "output_verify_failed", "reason": "duration 3600s vs 7200s", "type": "output.verify"} in frames

  def test_missing_video_stream_fails(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 100.0)
    out_info = self._media(make_stream, make_format, 100.0, videos=0)
    mp, src, out = self._convert_mp(tmp_path, src_info, out_info)
    assert mp.process(str(src), info=src_info) is None
    assert src.exists() and (tmp_path / "movie.mp4.failed").exists()
    assert self._verify_events(mp)[0]["reason"] == "video streams 0 vs 1"

  def test_unprobeable_output_fails(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 100.0)
    mp, src, out = self._convert_mp(tmp_path, src_info, None)
    assert mp.process(str(src), info=src_info) is None
    assert (tmp_path / "movie.mp4.failed").exists()

  def test_output_without_duration_fails(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 100.0)
    out_info = self._media(make_stream, make_format, None)
    mp, src, out = self._convert_mp(tmp_path, src_info, out_info)
    assert mp.process(str(src), info=src_info) is None
    assert self._verify_events(mp)[0]["reason"].startswith("no output duration")

  @pytest.mark.parametrize(
    ("src_dur", "out_dur", "ok"),
    [
      (1000.0, 980.0, True),  # exactly 2%
      (1000.0, 979.0, False),
      (1000.0, 1020.0, True),
      (1000.0, 1021.0, False),
      (10.0, 9.0, True),  # 2% is 0.2s, the 1 s floor applies
      (10.0, 8.9, False),
      (10.0, 11.0, True),
      (10.0, 11.1, False),
    ],
  )
  def test_duration_boundaries(self, tmp_path, make_stream, make_format, src_dur, out_dur, ok):
    src_info = self._media(make_stream, make_format, src_dur)
    out_info = self._media(make_stream, make_format, out_dur)
    mp, src, out = self._convert_mp(tmp_path, src_info, out_info)
    assert (mp.process(str(src), info=src_info) is not None) is ok

  def test_correct_output_passes_within_tolerance(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 7200.0, cover=1, unknown=1)
    out_info = self._media(make_stream, make_format, 7200.0 * 0.985)
    mp, src, out = self._convert_mp(tmp_path, src_info, out_info)
    result = mp.process(str(src), info=src_info)
    assert result is not None
    assert result["output"] == str(out)
    assert result["delete"] is True

  def test_missing_source_duration_skips_duration_check(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, None)
    out_info = self._media(make_stream, make_format, 50.0)
    mp, src, out = self._convert_mp(tmp_path, src_info, out_info)
    assert mp.process(str(src), info=src_info) is not None

  def _same_name_mp(self, tmp_path, src_info, out_info):
    """Drive process() through the real _run_ffmpeg and convert() for an
    mp4 -> mp4 conversion with no output-directory, so convert() renames the
    source to ``movie.mp4.original``. Only the FFmpeg generator is faked."""
    mp = self._make_mp()
    mp.settings.delete = True
    mp.settings.temp_extension = None
    mp.settings.burn_subtitles = False
    mp.settings.strip_metadata = False
    mp.settings.embedsubs = True
    mp.settings.downloadsubs = False
    mp.settings.permissions = {"chmod": 0o664, "uid": -1, "gid": -1}
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"source")
    mp.isValidSource = MagicMock(return_value=src_info)
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.generateOptions = MagicMock(return_value=({"source": [str(src)], "video": {}, "audio": [{"map": 1, "codec": "aac"}], "subtitle": []}, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=False)
    mp.getDimensions = MagicMock(return_value={"x": 1920, "y": 1080})
    mp.setPermissions = MagicMock()
    mp.subtitles.ripSubs = MagicMock(return_value=[])
    mp.converter.probe = MagicMock(return_value=out_info)

    def fake_convert(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      with open(outputfile, "wb") as f:
        f.write(b"truncated")
      yield None, ["ffmpeg"]
      yield 100, ""

    mp.converter.convert = fake_convert
    mp._attempt_ladder = lambda preopts, options, outputfile, run_convert: run_convert(preopts)
    return mp, src

  def test_same_name_verify_failure_restores_source_name(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 7200.0)
    out_info = self._media(make_stream, make_format, 3600.0)
    mp, src = self._same_name_mp(tmp_path, src_info, out_info)
    assert mp.process(str(src), info=src_info) is None
    assert src.read_bytes() == b"source"
    assert not (tmp_path / "movie.mp4.original").exists()
    assert (tmp_path / "movie.mp4.failed").read_bytes() == b"truncated"

  def test_run_convert_reuses_validated_source_probe(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 7200.0)
    out_info = self._media(make_stream, make_format, 3600.0)
    mp, src = self._same_name_mp(tmp_path, src_info, out_info)
    seen = []
    orig = mp.converter.convert

    def spy(outputfile, opts, **kw):
      seen.append(kw.get("info"))
      return orig(outputfile, opts, **kw)

    mp.converter.convert = spy
    mp.process(str(src), info=src_info)
    # source already probed by isValidSource: no second source probe, convert() gets that MediaInfo
    source_probes = [c for c in mp.converter.probe.call_args_list if str(c.args[0]).endswith(".original")]
    assert source_probes == []
    assert seen and all(i is src_info for i in seen)

  def test_same_name_verify_failure_keeps_original_when_name_taken(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 7200.0)
    out_info = self._media(make_stream, make_format, 3600.0)
    mp, src = self._same_name_mp(tmp_path, src_info, out_info)
    real_quarantine = mp._quarantine_failed_output

    def quarantine_then_occupy(outputfile):
      failed = real_quarantine(outputfile)
      src.write_bytes(b"someone else")
      return failed

    mp._quarantine_failed_output = quarantine_then_occupy
    assert mp.process(str(src), info=src_info) is None
    assert src.read_bytes() == b"someone else"
    assert (tmp_path / "movie.mp4.original").read_bytes() == b"source"
    warnings = [c.args[0] for c in mp.log.warning.call_args_list]
    assert any("Cannot restore source name" in w and "movie.mp4.original" in w and "\n" not in w for w in warnings)

  def test_verify_failure_removes_subs_this_job_ripped(self, tmp_path, make_stream, make_format):
    src_info = self._media(make_stream, make_format, 7200.0)
    out_info = self._media(make_stream, make_format, 3600.0)
    mp, src, out = self._convert_mp(tmp_path, src_info, out_info)
    ripped = tmp_path / "movie.eng.srt"
    ripped.write_text("1")
    existing = tmp_path / "movie.fra.srt"
    existing.write_text("2")
    mp._run_ffmpeg = MagicMock(return_value=(str(out), str(src), [str(ripped)]))
    mp.removeFile = MagicMock(side_effect=lambda p, *a, **k: os.remove(p) or True)
    assert mp.process(str(src), info=src_info) is None
    assert not ripped.exists()
    assert existing.exists() and src.exists()
    mp.removeFile.assert_called_once_with(str(ripped))

  def test_bypass_keeps_uppercase_extension_without_collision(self, tmp_path):
    mp = self._make_mp()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mp.settings.output_dir = str(output_dir)
    mp.settings.permissions = {"chmod": 0o664}
    src = tmp_path / "Movie.MKV"
    src.write_bytes(b"new")
    mp.isValidSource = MagicMock(return_value=MagicMock())
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.generateOptions = MagicMock(return_value=({"video": {}, "audio": []}, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=True)
    mp.getDimensions = MagicMock(return_value={"x": 1920, "y": 1080})
    result = mp.process(str(src))
    assert result["output"] == str(output_dir / "Movie.MKV")
    assert (output_dir / "Movie.MKV").read_bytes() == b"new"
    warnings = [c.args[0] for c in mp.log.warning.call_args_list]
    assert not any("[output-collision]" in w for w in warnings)

  def test_bypass_with_output_dir_copies_file(self, tmp_path):
    mp = self._make_mp()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mp.settings.output_dir = str(output_dir)
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"data")
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.generateOptions = MagicMock(return_value=({"video": {}, "audio": []}, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=True)
    mp.getDimensions = MagicMock(return_value={"x": 1920, "y": 1080})
    mp._cleanup_input = MagicMock(return_value=False)
    result = mp.process(str(src))
    assert result is not None
    # outputfile should be in output_dir
    assert str(output_dir) in result["output"]

  def test_bypass_with_output_dir_never_overwrites_existing(self, tmp_path):
    mp = self._make_mp()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mp.settings.output_dir = str(output_dir)
    mp.settings.permissions = {"chmod": 0o664}
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"new")
    existing = output_dir / "movie.mp4"
    existing.write_bytes(b"precious")
    mp.isValidSource = MagicMock(return_value=MagicMock())
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.generateOptions = MagicMock(return_value=({"video": {}, "audio": []}, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=True)
    mp.getDimensions = MagicMock(return_value={"x": 1920, "y": 1080})
    result = mp.process(str(src))
    assert existing.read_bytes() == b"precious"
    assert result["output"] == str(output_dir / "movie.2.mp4")
    assert (output_dir / "movie.2.mp4").read_bytes() == b"new"

  def _bypass_mp(self, output_dir):
    mp = self._make_mp()
    mp.settings.output_dir = str(output_dir)
    mp.settings.permissions = {"chmod": 0o664}
    mp.isValidSource = MagicMock(return_value=MagicMock())
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.generateOptions = MagicMock(return_value=({"video": {}, "audio": []}, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=True)
    mp.getDimensions = MagicMock(return_value={"x": 1920, "y": 1080})
    mp._cleanup_input = MagicMock(return_value=False)
    return mp

  def test_bypass_input_already_in_output_dir_is_not_duplicated(self, tmp_path):
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mp = self._bypass_mp(output_dir)
    src = output_dir / "movie.mp4"
    src.write_bytes(b"data")
    result = mp.process(str(src))
    assert result["output"] == str(src)
    assert result["delete"] is False
    assert sorted(p.name for p in output_dir.iterdir()) == ["movie.mp4"]

  @pytest.mark.parametrize(
    "ext,taken,expected",
    [
      ("mkv", ["movie.mkv"], "movie.2.mkv"),
      ("mp4", ["movie.mp4", "movie.2.mp4"], "movie.3.mp4"),
      ("mkv", ["movie.mkv", "movie.2.mkv", "movie.3.mkv"], "movie.4.mkv"),
    ],
  )
  def test_bypass_numbering_keeps_extension_and_skips_taken(self, tmp_path, ext, taken, expected):
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mp = self._bypass_mp(output_dir)
    src = tmp_path / ("movie." + ext)
    src.write_bytes(b"new")
    for name in taken:
      (output_dir / name).write_bytes(b"precious")
    result = mp.process(str(src))
    assert result["output"] == str(output_dir / expected)
    assert (output_dir / expected).read_bytes() == b"new"
    for name in taken:
      assert (output_dir / name).read_bytes() == b"precious"

  def test_options_empty_returns_none(self):
    mp = self._make_mp()
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.generateOptions = MagicMock(return_value=(None, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=False)
    result = mp.process("/fake/input.mkv", info=info)
    assert result is None


class TestPostMethod:
  """mp.post() runs Plex refresh independently of the post-process scripts gate.

  Regression: prior to this fix, manual.py wrapped mp.post() in
  `if mp.settings.postprocess`, so disabling post-process scripts (the
  default) silently disabled the Plex refresh as well.
  """

  def _make_mp(self, postprocess=False, plex_refresh=True):
    from resources.mediaprocessor import MediaProcessor

    settings = MagicMock()
    settings.postprocess = postprocess
    settings.waitpostprocess = False
    settings.Plex = {"refresh": plex_refresh, "host": "plex.local", "token": "tok"}

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.log = MagicMock()
    return mp

  @patch("resources.mediaprocessor.plex.refreshPlex")
  @patch("resources.mediaprocessor.PostProcessor")
  def test_plex_refresh_fires_when_postprocess_disabled(self, mock_pp, mock_refresh):
    mp = self._make_mp(postprocess=False, plex_refresh=True)
    mp.post(["/out/file.mkv"], "movie")
    mock_pp.assert_not_called()
    mock_refresh.assert_called_once()

  @patch("resources.mediaprocessor.plex.refreshPlex")
  @patch("resources.mediaprocessor.PostProcessor")
  def test_postprocess_runs_when_plex_disabled(self, mock_pp, mock_refresh):
    mp = self._make_mp(postprocess=True, plex_refresh=False)
    mock_instance = MagicMock()
    mock_pp.return_value = mock_instance
    mp.post(["/out/file.mkv"], "movie")
    mock_pp.assert_called_once()
    mock_instance.run_scripts.assert_called_once()
    mock_refresh.assert_not_called()

  @patch("resources.mediaprocessor.plex.refreshPlex")
  @patch("resources.mediaprocessor.PostProcessor")
  def test_plex_refresh_swallows_exceptions(self, mock_pp, mock_refresh):
    mp = self._make_mp(postprocess=False, plex_refresh=True)
    mock_refresh.side_effect = RuntimeError("plex offline")
    mp.post(["/out/file.mkv"], "movie")
    # Media-server failures log at WARNING (no traceback) so they don't
    # look like job failures in operator dashboards.
    mp.log.warning.assert_called()


class TestProfileTargetAboveEstimate:
  """A crf-profile only forces a re-encode when its target is below the source estimate [SMANG-5]."""

  def test_profile_target_above_estimate_does_not_force_reencode(self, tmp_yaml, make_media_info):
    mp = TestBitrateProfileIntegration()._make_mp(tmp_yaml, vbitrate_profiles=[{"source_kbps": 0, "target": 9000, "maxrate": 12000}])
    mp.settings.vprofile = []
    info = make_media_info(video_codec="h264", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options["video"]["codec"] == "copy"

  def test_profile_forced_reencode_marked_in_debug(self, tmp_yaml, make_media_info):
    # The marker lets the larger-output fallback tell a bitrate-driven re-encode from a required one.
    mp = TestBitrateProfileIntegration()._make_mp(tmp_yaml, vbitrate_profiles=[{"source_kbps": 0, "target": 2000, "maxrate": 3000}])
    mp.settings.vprofile = []
    info = make_media_info(video_codec="h264", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options["video"]["codec"] != "copy"
    assert ".crf-profile" in options["video"]["debug"]


class TestOutputLargerThanInput:
  """Re-encode larger than the source falls back to video copy [output-larger-than-input]."""

  def _mp(self, vcodec=("hevc_qsv", "hevc", "h264"), postopts=()):
    mp = TestProcess()._make_mp()
    mp.generateOptions = MagicMock()
    mp.canBypassConvert = MagicMock(return_value=False)
    mp.getDimensions = MagicMock(return_value={"x": 1920, "y": 1080})
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.settings.vcodec = list(vcodec)
    mp.settings.hdr = {"codec": [], "space": [], "transfer": [], "primaries": []}
    mp.settings.preopts = ["-fflags", "+genpts"]
    mp.settings.postopts = list(postopts)
    mp.settings.removebvs = False
    mp.settings.temp_extension = None
    mp.converter.ffmpeg.pix_fmts = {"yuv420p": 8, "yuv420p10le": 10, "p010le": 10}
    mp.converter.probe = MagicMock(return_value=self._probe())
    return mp

  @staticmethod
  def _probe(videos=1, duration=None):
    """A probe result that passes (videos=1) or fails _verify_output."""
    streams = [SimpleNamespace(type="video", codec="hevc", attached_pic=False) for _ in range(videos)]
    return SimpleNamespace(streams=streams, cover_art=[], format=SimpleNamespace(duration=duration))

  def _info(self, codec="hevc", pix_fmt="yuv420p10le", container="matroska,webm", extradata_size=2429):
    video = SimpleNamespace(codec=codec, pix_fmt=pix_fmt, framedata={}, dv_profile=None, color={}, extradata_size=extradata_size)
    return SimpleNamespace(video=video, format=SimpleNamespace(format=container))

  def _options(self, src, codec="hevc_qsv", debug="video.max-bitrate", bsf=None, pix_fmt=None):
    return {
      "source": [src],
      "format": "mp4",
      "video": {"codec": codec, "map": 0, "bitrate": 5000, "fps": 24, "bsf": bsf, "title": "t", "debug": debug, "pix_fmt": pix_fmt},
      "audio": [{"map": 1, "codec": "aac"}],
      "subtitle": [{"map": 2, "codec": "mov_text"}],
    }

  def _files(self, tmp_path, out_size=120):
    src = tmp_path / "in.mkv"
    src.write_bytes(b"x" * 100)
    out = tmp_path / "in.mp4"
    out.write_bytes(b"y" * out_size)
    return src, out

  def _run(self, mp, src, big, info, options, copy_size=80, copy_name="in.mp4", first_input=None, postopts=("-post",)):
    """Run process(); the first _run_ffmpeg returns the re-encode, the second writes the copy."""
    mp.generateOptions.return_value = (options, ["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], list(postopts), [], [])
    calls = []

    def fake_run(inputfile, opts, preopts, post, *a, **_kw):
      calls.append((inputfile, opts, list(preopts), list(post)))
      if len(calls) == 1:
        return str(big), str(first_input or src), []
      assert not big.exists()  # larger output moved aside, never overwritten
      out = big.parent / copy_name
      out.write_bytes(b"z" * copy_size)
      return str(out), inputfile, []

    mp._run_ffmpeg = fake_run
    return mp.process(str(src), info=info), calls

  def _single_run(self, mp, src, big, info, options):
    mp.generateOptions.return_value = (options, [], [], [], [])
    mp._run_ffmpeg = MagicMock(return_value=(str(big), str(src), []))
    return mp.process(str(src), info=info)

  def _warnings(self, mp):
    return [c.args[0] for c in mp.log.warning.call_args_list if c.args]

  def test_larger_output_reruns_as_video_copy_keeping_audio_and_subs(self, tmp_path):
    mp = self._mp()
    src, big = self._files(tmp_path)
    options = self._options(str(src))
    result, calls = self._run(mp, src, big, self._info(), options)
    assert result["output"] == str(big)
    assert big.read_bytes() == b"z" * 80
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.mkv", "in.mp4"]
    assert len(calls) == 2
    assert calls[1][1]["video"] == {"codec": "copy", "map": 0, "title": "t"}
    assert calls[1][1]["audio"] == options["audio"]
    assert calls[1][1]["subtitle"] == options["subtitle"]
    # hw decode/device preopts belong to the encode; the copy gets settings.preopts only
    assert calls[1][2] == ["-fflags", "+genpts"]
    assert calls[1][3] == ["-post", "-tag:v", "hvc1"]
    warnings = self._warnings(mp)
    assert any("[output-larger-than-input]" in w for w in warnings)
    assert all("\n" not in w for w in warnings)

  def test_copy_fallback_strips_legacy_vsync_from_preopts(self, tmp_path):
    # FFmpeg 9.1 aborts on -vsync before -i; the encode moved it into postopts already.
    mp = self._mp()
    mp.settings.preopts = ["-fflags", "+genpts", "-vsync", "0"]
    src, big = self._files(tmp_path)
    _result, calls = self._run(mp, src, big, self._info(), self._options(str(src)), postopts=("-fps_mode", "passthrough"))
    assert calls[1][2] == ["-fflags", "+genpts"]
    assert calls[1][3][:2] == ["-fps_mode", "passthrough"]

  def test_in_place_mp4_copy_keeps_first_output_name(self, tmp_path):
    # x.mp4 -> x.mp4: convert() renamed the input to x.mp4.original, so a plain
    # copy run would name its output x.mp4.mp4.
    mp = self._mp()
    src = tmp_path / "x.mp4"
    original = tmp_path / "x.mp4.original"
    original.write_bytes(b"x" * 100)
    big = tmp_path / "x.mp4"
    big.write_bytes(b"y" * 120)
    result, calls = self._run(mp, original, big, self._info(), self._options(str(src)), copy_name="x.mp4.mp4")
    assert calls[1][0] == str(original)
    assert result["output"] == str(big)
    assert big.read_bytes() == b"z" * 80
    assert not (tmp_path / "x.mp4.mp4").exists()
    assert result["input"] == str(original)
    assert result["options"]["filename"] == "x.mp4"

  def test_cross_family_copy_rebuilds_bsf_from_source_family(self, tmp_path):
    # hevc source re-encoded to h264: the encode bsf strips H.264 SEI type 6,
    # which in HEVC is RADL_R (real pictures). The copy must strip HEVC SEI 39/40.
    mp = self._mp()
    mp.settings.removebvs = True
    mp.hasBitstreamVideoSubs = MagicMock(return_value=True)
    src, big = self._files(tmp_path)
    options = self._options(str(src), codec="h264_qsv", bsf="filter_units=remove_types=6")
    _, calls = self._run(mp, src, big, self._info(), options)
    assert calls[1][1]["video"]["bsf"] == "filter_units=remove_types=39|40"

  def test_copy_keeps_hdr_sei(self, tmp_path):
    # HDR hevc -> SDR hevc encode strips HDR SEI (39); the copy is still PQ and must keep it.
    mp = self._mp()
    src, big = self._files(tmp_path)
    options = self._options(str(src), bsf="filter_units=remove_types=39")
    _, calls = self._run(mp, src, big, self._info(), options)
    assert "bsf" not in calls[1][1]["video"]

  def test_empty_hvcc_copy_adds_annexb_bsf(self, tmp_path):
    # SMANG-45: the hvcC holds no parameter sets, so the MP4 must rebuild it.
    mp = self._mp()
    src, big = self._files(tmp_path)
    _, calls = self._run(mp, src, big, self._info(extradata_size=23), self._options(str(src)))
    assert calls[1][1]["video"]["bsf"] == "hevc_mp4toannexb"

  def test_dolby_vision_p5_copy_tagged_dvh1(self, tmp_path):
    mp = self._mp()
    src, big = self._files(tmp_path)
    info = self._info()
    info.video.dv_profile = 5
    _, calls = self._run(mp, src, big, info, self._options(str(src)))
    assert calls[1][3][-2:] == ["-tag:v", "dvh1"]

  @pytest.mark.parametrize("operator_tag", [["-tag:v:0", "hev1"], ["-vtag", "hev1"], ["-tag:v", "hev1"]])
  def test_operator_video_tag_not_overridden(self, tmp_path, operator_tag):
    mp = self._mp()
    src, big = self._files(tmp_path)
    _, calls = self._run(mp, src, big, self._info(), self._options(str(src)), postopts=["-post"] + operator_tag)
    assert calls[1][3] == ["-post"] + operator_tag

  def test_copy_larger_than_reencode_keeps_reencode(self, tmp_path):
    mp = self._mp()
    src, big = self._files(tmp_path)
    result, calls = self._run(mp, src, big, self._info(), self._options(str(src)), copy_size=150)
    assert len(calls) == 2
    assert result["output"] == str(big)
    assert big.read_bytes() == b"y" * 120
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.mkv", "in.mp4"]
    assert result["options"]["video"]["codec"] == "hevc_qsv"
    both = [w for w in self._warnings(mp) if "[output-larger-than-input]" in w and "120" in w and "150" in w and "100" in w]
    assert len(both) == 1

  def test_copy_smaller_than_reencode_but_larger_than_input_kept(self, tmp_path):
    mp = self._mp()
    src, big = self._files(tmp_path)
    result, _ = self._run(mp, src, big, self._info(), self._options(str(src)), copy_size=110)
    assert result["output"] == str(big)
    assert big.read_bytes() == b"z" * 110
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.mkv", "in.mp4"]
    both = [w for w in self._warnings(mp) if "[output-larger-than-input]" in w and "110" in w and "120" in w and "100" in w]
    assert len(both) == 1

  @pytest.mark.parametrize(
    "codec,container",
    [("vc1", "matroska,webm"), ("wmv3", "asf"), ("msmpeg4v3", "avi"), ("rv40", "rm"), ("theora", "ogg"), ("flv1", "flv"), ("h264", "avi")],
  )
  def test_source_not_copyable_into_mp4_skips_fallback(self, tmp_path, codec, container):
    mp = self._mp(vcodec=("h264", codec))
    src, big = self._files(tmp_path)
    result = self._single_run(mp, src, big, self._info(codec=codec, container=container), self._options(str(src), codec="h264"))
    assert mp._run_ffmpeg.call_count == 1
    assert result["output"] == str(big)
    assert big.read_bytes() == b"y" * 120
    assert any("[output-larger-than-input]" in w and "mp4" in w for w in self._warnings(mp))

  @pytest.mark.parametrize(
    "debug",
    [
      "video.burn-subtitles",
      "video.max-width",
      "video.hdrInput.hdr-force-filter",
      "video.force-filter",
      "video.max-fps",
      "video.profile",
      "video.max-level",
      "video.pix_fmt",
      "video.force-reencode",
      "video.custom",
      "video.analyzer-filter",
    ],
  )
  def test_required_reencode_skips_fallback(self, tmp_path, debug):
    mp = self._mp()
    src, big = self._files(tmp_path)
    result = self._single_run(mp, src, big, self._info(), self._options(str(src), debug=debug))
    assert mp._run_ffmpeg.call_count == 1
    assert result["output"] == str(big)
    assert any("[output-larger-than-input]" in w and debug.split(".")[-1] in w for w in self._warnings(mp))

  @pytest.mark.parametrize("source_codec", ["mpeg4", "av1", "vp9"])
  def test_source_codec_outside_video_codec_skips_fallback(self, tmp_path, source_codec):
    mp = self._mp(vcodec=("h264",))
    src, big = self._files(tmp_path)
    self._single_run(mp, src, big, self._info(codec=source_codec), self._options(str(src), codec="h264", debug="video"))
    assert mp._run_ffmpeg.call_count == 1
    assert any("[output-larger-than-input]" in w and "video-codec" in w for w in self._warnings(mp))

  def test_bit_depth_change_skips_fallback(self, tmp_path):
    mp = self._mp()
    src, big = self._files(tmp_path)
    self._single_run(mp, src, big, self._info(pix_fmt="yuv420p10le"), self._options(str(src), pix_fmt="yuv420p"))
    assert mp._run_ffmpeg.call_count == 1

  def test_same_depth_pix_fmt_allows_fallback(self, tmp_path):
    mp = self._mp()
    src, big = self._files(tmp_path)
    _, calls = self._run(mp, src, big, self._info(pix_fmt="yuv420p10le"), self._options(str(src), pix_fmt="p010le"))
    assert len(calls) == 2

  @pytest.mark.parametrize("debug", ["video", "video.max-bitrate", "video.crf-profile", "video.hdrInput.max-bitrate.icq", "video.max-bitrate.min-bitrate.analyzer-preset"])
  def test_optional_reencode_falls_back(self, tmp_path, debug):
    mp = self._mp()
    src, big = self._files(tmp_path)
    _, calls = self._run(mp, src, big, self._info(), self._options(str(src), debug=debug))
    assert len(calls) == 2

  def test_smaller_output_not_retried(self, tmp_path):
    mp = self._mp()
    src, out = self._files(tmp_path, out_size=60)
    result = self._single_run(mp, src, out, self._info(), self._options(str(src)))
    assert mp._run_ffmpeg.call_count == 1
    assert result["output"] == str(out)

  def test_video_copy_output_not_retried(self, tmp_path):
    mp = self._mp()
    src, out = self._files(tmp_path)
    self._single_run(mp, src, out, self._info(), self._options(str(src), codec="copy"))
    assert mp._run_ffmpeg.call_count == 1

  def test_failed_copy_fallback_keeps_larger_output(self, tmp_path):
    mp = self._mp()
    src, big = self._files(tmp_path)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])
    mp._run_ffmpeg = MagicMock(side_effect=[(str(big), str(src), []), (None, str(src), [])])
    result = mp.process(str(src), info=self._info())
    assert mp._run_ffmpeg.call_count == 2
    assert result["output"] == str(big)
    assert big.read_bytes() == b"y" * 120
    assert result["options"]["video"]["codec"] == "hevc_qsv"

  def test_failed_copy_fallback_removes_its_stderr_sidecar(self, tmp_path, monkeypatch):
    # The job succeeds with the re-encode, so the worker never ingests the
    # copy run's sidecar; it must not be left behind.
    from converter.ffmpeg import FFMpegConvertError

    stderr_dir = tmp_path / "stderr"
    monkeypatch.setattr("resources.daemon.constants.FFMPEG_STDERR_DIR", str(stderr_dir))
    mp = self._mp()
    src, big = self._files(tmp_path)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])
    emitted = []

    def run(*a, **_kw):
      if not list(tmp_path.glob("*.larger*")):
        mp._emit_attempt_log([], "ok")
        return str(big), str(src), []
      mp._emit_attempt_log([], "failed")
      assert mp._write_ffmpeg_stderr_sidecar(FFMpegConvertError("Exited with code 1", "ffmpeg -i x", "boom"))
      return None, str(src), []

    mp._run_ffmpeg = run
    mp.log.info.side_effect = lambda msg, *a: emitted.append(msg)
    result = mp.process(str(src), info=self._info())
    assert result["output"] == str(big)
    assert list(stderr_dir.iterdir()) == []
    attempts = [json.loads(m) for m in emitted if isinstance(m, str) and m.startswith("{") and "ffmpeg.attempts" in m]
    assert [a.get("copy_fallback", False) for a in attempts] == [False, True]

  def test_unverified_copy_is_quarantined_and_verified_reencode_kept(self, tmp_path):
    mp = self._mp()
    mp.converter.probe = MagicMock(side_effect=[self._probe(), self._probe(videos=0)])
    src, big = self._files(tmp_path)
    result, calls = self._run(mp, src, big, self._info(), self._options(str(src)))
    assert len(calls) == 2
    assert result["output"] == str(big)
    assert big.read_bytes() == b"y" * 120  # the verified re-encode, restored
    assert src.exists()
    assert (tmp_path / "in.mp4.failed").read_bytes() == b"z" * 80  # the copy, kept for inspection
    assert not list(tmp_path.glob("*.larger*"))
    assert result["options"]["video"]["codec"] == "hevc_qsv"

  def test_unverified_reencode_never_reaches_copy_fallback(self, tmp_path):
    mp = self._mp()
    mp.converter.probe = MagicMock(return_value=self._probe(videos=0))
    src, big = self._files(tmp_path)
    result, calls = self._run(mp, src, big, self._info(), self._options(str(src)))
    assert result is None
    assert len(calls) == 1
    assert src.exists()
    assert (tmp_path / "in.mp4.failed").read_bytes() == b"y" * 120

  def test_terminated_copy_removes_partial_and_restores_larger_output(self, tmp_path):
    # SIGTERM reaches the copy run as TerminatedBySignal, a non-KeyboardInterrupt BaseException.
    from converter.ffmpeg import TerminatedBySignal

    mp = self._mp()
    src, big = self._files(tmp_path)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])

    def run(*a, **_kw):
      if not list(tmp_path.glob("*.larger*")):
        return str(big), str(src), []
      big.write_bytes(b"p")  # partial copy
      raise TerminatedBySignal()

    mp._run_ffmpeg = run
    with pytest.raises(TerminatedBySignal):
      mp.process(str(src), info=self._info())
    assert big.read_bytes() == b"y" * 120
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.mkv", "in.mp4"]

  def test_interrupted_copy_restores_larger_output(self, tmp_path):
    mp = self._mp()
    src, big = self._files(tmp_path)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])
    mp._run_ffmpeg = MagicMock(side_effect=[(str(big), str(src), []), KeyboardInterrupt()])
    with pytest.raises(KeyboardInterrupt):
      mp.process(str(src), info=self._info())
    assert big.read_bytes() == b"y" * 120
    assert not list(tmp_path.glob("*.larger*"))

  def test_interrupted_copy_with_partial_output_restores_larger_output(self, tmp_path):
    # No temp-extension: the interrupted copy run leaves its partial at the output path.
    mp = self._mp()
    src, big = self._files(tmp_path)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])

    def run(*a, **_kw):
      if not list(tmp_path.glob("*.larger*")):
        return str(big), str(src), []
      big.write_bytes(b"p")  # partial copy
      raise KeyboardInterrupt()

    mp._run_ffmpeg = run
    with pytest.raises(KeyboardInterrupt):
      mp.process(str(src), info=self._info())
    assert big.read_bytes() == b"y" * 120
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.mkv", "in.mp4"]

  def test_failed_copy_keeps_foreign_file_and_numbers_reencode(self, tmp_path):
    # convert() already removed its own partial on failure, so a file at the
    # output path belongs to someone else (another worker): never delete it.
    mp = self._mp()
    src, big = self._files(tmp_path)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])

    def run(*a, **_kw):
      if not list(tmp_path.glob("*.larger*")):
        return str(big), str(src), []
      big.write_bytes(b"p")  # another worker's output
      return None, str(src), []

    mp._run_ffmpeg = run
    result = mp.process(str(src), info=self._info())
    numbered = tmp_path / "in.2.mp4"
    assert big.read_bytes() == b"p"
    assert result["output"] == str(numbered)
    assert numbered.read_bytes() == b"y" * 120
    assert not list(tmp_path.glob("*.larger*"))

  def test_interrupted_copy_with_temp_extension_keeps_file_at_output(self, tmp_path):
    # With temp-extension the copy's partial is <stem>.<temp>, never the output path.
    mp = self._mp()
    mp.settings.temp_extension = "part"
    src, big = self._files(tmp_path)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])

    def run(*a, **_kw):
      if not list(tmp_path.glob("*.larger*")):
        return str(big), str(src), []
      big.write_bytes(b"p")  # another worker's output
      raise KeyboardInterrupt()

    mp._run_ffmpeg = run
    with pytest.raises(KeyboardInterrupt):
      mp.process(str(src), info=self._info())
    assert big.read_bytes() == b"p"
    assert (tmp_path / "in.2.mp4").read_bytes() == b"y" * 120
    assert not list(tmp_path.glob("*.larger*"))

  def test_interrupted_copy_keeps_file_older_than_copy_run(self, tmp_path):
    mp = self._mp()
    src, big = self._files(tmp_path)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])

    def run(*a, **_kw):
      if not list(tmp_path.glob("*.larger*")):
        return str(big), str(src), []
      big.write_bytes(b"p")
      old = time.time() - 3600
      os.utime(big, (old, old))  # predates the copy run: not ours
      raise KeyboardInterrupt()

    mp._run_ffmpeg = run
    with pytest.raises(KeyboardInterrupt):
      mp.process(str(src), info=self._info())
    assert big.read_bytes() == b"p"
    assert (tmp_path / "in.2.mp4").read_bytes() == b"y" * 120

  def test_interrupted_copy_partial_removed_without_retry_delay(self, tmp_path):
    mp = self._mp()
    src, big = self._files(tmp_path)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])
    real_remove = mp.removeFile
    calls = []

    def remove(path, *a, **k):
      calls.append((path, k))
      return real_remove(path, *a, **k)

    mp.removeFile = remove

    def run(*a, **_kw):
      if not list(tmp_path.glob("*.larger*")):
        return str(big), str(src), []
      big.write_bytes(b"p")  # the interrupted copy's own partial
      raise KeyboardInterrupt()

    mp._run_ffmpeg = run
    with pytest.raises(KeyboardInterrupt):
      mp.process(str(src), info=self._info())
    assert calls == [(str(big), {"retries": 0, "delay": 0})]
    assert big.read_bytes() == b"y" * 120

  def test_interrupted_in_place_copy_removes_own_partial(self, tmp_path):
    # In-place mp4: the copy reads x.mp4.original, so its partial is x.mp4.mp4.
    mp = self._mp()
    src = tmp_path / "x.mp4"
    original = tmp_path / "x.mp4.original"
    original.write_bytes(b"x" * 100)
    big = tmp_path / "x.mp4"
    big.write_bytes(b"y" * 120)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])

    def run(*a, **_kw):
      if not list(tmp_path.glob("*.larger*")):
        return str(big), str(original), []
      (tmp_path / "x.mp4.mp4").write_bytes(b"p")
      raise KeyboardInterrupt()

    mp._run_ffmpeg = run
    with pytest.raises(KeyboardInterrupt):
      mp.process(str(original), info=self._info())
    assert big.read_bytes() == b"y" * 120
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.mp4", "x.mp4.original"]

  def test_interrupted_in_place_copy_keeps_foreign_file_at_output(self, tmp_path):
    # In-place mp4: the copy writes x.mp4.mp4, so a file that appears at
    # x.mp4 during the copy run belongs to someone else and is never deleted.
    mp = self._mp()
    src = tmp_path / "x.mp4"
    original = tmp_path / "x.mp4.original"
    original.write_bytes(b"x" * 100)
    big = tmp_path / "x.mp4"
    big.write_bytes(b"y" * 120)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])

    def run(*a, **_kw):
      if not list(tmp_path.glob("*.larger*")):
        return str(big), str(original), []
      (tmp_path / "x.mp4.mp4").write_bytes(b"p")
      big.write_bytes(b"f")  # foreign file at the re-encode's name
      raise KeyboardInterrupt()

    mp._run_ffmpeg = run
    with pytest.raises(KeyboardInterrupt):
      mp.process(str(original), info=self._info())
    assert big.read_bytes() == b"f"
    assert not (tmp_path / "x.mp4.mp4").exists()
    assert not list(tmp_path.glob("*.larger*"))
    restored = [p for p in tmp_path.iterdir() if p.read_bytes() == b"y" * 120]
    assert len(restored) == 1

  def test_restore_blocked_by_existing_file_numbers_output(self, tmp_path):
    mp = self._mp()
    mp.removeFile = MagicMock(return_value=False)  # the file at the output path cannot be removed
    src, big = self._files(tmp_path)
    mp.generateOptions.return_value = (self._options(str(src)), [], [], [], [])

    def run(*a, **_kw):
      if not list(tmp_path.glob("*.larger*")):
        return str(big), str(src), []
      big.write_bytes(b"q")  # a file now occupies the output path
      return None, str(src), []

    mp._run_ffmpeg = run
    result = mp.process(str(src), info=self._info())
    numbered = tmp_path / "in.2.mp4"
    assert result["output"] == str(numbered)  # the real re-encode, never <out>.larger
    assert result["output_extension"] == "mp4"
    assert big.read_bytes() == b"q"
    assert numbered.read_bytes() == b"y" * 120
    assert not list(tmp_path.glob("*.larger*"))
    warned = [w for w in self._warnings(mp) if "[output-larger-than-input]" in w and "in.2.mp4" in w]
    assert len(warned) == 1 and "\n" not in warned[0]

  def test_copy_remove_failure_keeps_copy(self, tmp_path):
    # The larger copy holds the output name and cannot be removed: keep it, drop the re-encode.
    mp = self._mp()
    src, big = self._files(tmp_path)
    real_remove = os.remove

    def remove(path, *a, **k):
      if path == str(big):
        return False
      real_remove(path)
      return True

    mp.removeFile = remove
    result, _ = self._run(mp, src, big, self._info(), self._options(str(src)), copy_size=150)
    assert result["output"] == str(big)
    assert big.read_bytes() == b"z" * 150
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.mkv", "in.mp4"]
    assert result["options"]["video"]["codec"] == "copy"
    assert any("[output-larger-than-input]" in w and "Unable to remove" in w for w in self._warnings(mp))

  def test_aside_remove_failure_logged(self, tmp_path):
    mp = self._mp()
    mp.removeFile = MagicMock(return_value=False)
    src, big = self._files(tmp_path)
    self._run(mp, src, big, self._info(), self._options(str(src)))
    assert any("[output-larger-than-input]" in w and "in.mp4.larger" in w for w in self._warnings(mp))


class TestOutputLargerThanInputMarkers:
  """Real generateOptions markers decide the larger-output fallback [output-larger-than-input]."""

  def _generate(self, tmp_yaml, make_media_info, marker):
    profiles = [{"source_kbps": 0, "target": 2000, "maxrate": 3000}] if marker == "crf-profile" else []
    mp = TestBitrateProfileIntegration()._make_mp(tmp_yaml, vbitrate_profiles=profiles)
    mp.settings.vprofile = []
    if marker == "max-width":
      mp.settings.vwidth = 1280
    info = make_media_info(video_codec="h264", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    burn = "subtitles=/fake/input.mkv:si=0" if marker == "burn-subtitles" else None
    with (
      patch("resources.mediaprocessor.Converter.encoder", return_value=None),
      patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c),
      patch.object(mp.subtitles, "burnSubtitleFilter", return_value=burn),
    ):
      options, preopts, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    return mp, info, options, preopts, postopts

  @pytest.mark.parametrize("marker,falls_back", [("burn-subtitles", False), ("max-width", False), ("crf-profile", True)])
  def test_generated_marker_decides_fallback(self, tmp_path, tmp_yaml, make_media_info, marker, falls_back):
    mp, info, options, preopts, postopts = self._generate(tmp_yaml, make_media_info, marker)
    assert options["video"]["codec"] != "copy"
    assert "." + marker in options["video"]["debug"]
    src = tmp_path / "in.mkv"
    src.write_bytes(b"x" * 100)
    big = tmp_path / "in.mp4"
    big.write_bytes(b"y" * 120)
    options["source"] = [str(src)]

    def copy_run(inputfile, opts, *a, **_kw):
      big.write_bytes(b"z" * 80)
      return str(big), inputfile, []

    mp._run_ffmpeg = MagicMock(side_effect=copy_run)
    mp.converter.probe = MagicMock(return_value=TestOutputLargerThanInput._probe(duration=info.format.duration))
    out, _, _, _ = mp._fallback_to_copy_if_larger(str(big), str(src), [], info, options, preopts, postopts, [], None, False)
    assert out == str(big)
    assert mp._run_ffmpeg.call_count == (1 if falls_back else 0)
    assert big.read_bytes() == (b"z" * 80 if falls_back else b"y" * 120)


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg and ffprobe")
def test_durationless_raw_stream_passes_verification_with_seeded_probe(tmp_path):
  """A raw .h264 has no container duration: the probe seeded into convert() must not be mutated,
  or output verification would compare the real output duration against a fake 0.01s source."""
  import subprocess

  from converter import Converter

  raw = tmp_path / "raw.h264"
  subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=2", "-c:v", "libx264", "-f", "h264", str(raw)], check=True)
  conv = Converter()
  info = conv.probe(str(raw), posters_as_video=False)
  assert info is not None and not info.format.duration
  out = tmp_path / "out.mp4"
  opts = {"format": "mp4", "source": [str(raw)], "video": {"codec": "copy"}, "audio": [], "subtitle": []}
  for _ in conv.convert(str(out), opts, info=info):
    pass
  assert not info.format.duration
  mp = _make_mp()
  mp.converter = conv
  problem, out_info = mp._verify_output(info, str(out))
  assert problem is None
  assert out_info is not None


def _duration_info(container, *streams):
  """A probe result from (type, duration, recorded DURATION tag) tuples, as Converter.probe returns them."""
  made = [SimpleNamespace(type=t, codec="hevc", attached_pic=False, duration=d, metadata={"duration": tag} if tag else {}) for t, d, tag in streams]
  return SimpleNamespace(streams=made, cover_art=[], format=SimpleNamespace(duration=container))


# Real probes (SMANG-134). Matroska A/V streams report 0.0 and subtitles report the container duration.
_OVERSTATED = (3588.4, ("video", 0.0, "00:58:30.080000000"), ("audio", 0.0, "00:58:30.122000000"), ("subtitle", 3588.4, "00:59:05.920000000"))
_DAMAGED = (3352.474, ("video", 0.0, None), ("audio", 0.0, None), ("subtitle", 3352.474, None))


@pytest.mark.parametrize(
  "source,output,problem",
  [
    pytest.param(_OVERSTATED, (3510.1, ("video", 3510.08, None), ("audio", 3510.1, None)), None, id="container-overstates-streams"),
    pytest.param(_DAMAGED, (3191.5, ("video", 3191.5, None), ("audio", 3190.4, None)), "duration 3192s vs 3352s", id="damaged-source-without-tags"),
    pytest.param(_OVERSTATED, (3000.0, ("video", 3000.0, None), ("audio", 3000.0, None)), "duration 3000s vs 3588s", id="truncated-despite-tags"),
    pytest.param(_OVERSTATED, (3510.1, ("video", 3000.0, None), ("audio", 3510.1, None)), "duration 3510s vs 3588s", id="video-truncated-audio-complete"),
    pytest.param(_OVERSTATED, (3510.1, ("video", None, None), ("audio", 3510.1, None)), "duration 3510s vs 3588s", id="output-video-duration-unknown"),
    pytest.param((3588.4, ("video", 0.0, None), ("audio", 0.0, "00:58:30.122000000")), (3510.1, ("video", 3510.08, None)), "duration 3510s vs 3588s", id="no-video-tag"),
    pytest.param((3588.4, ("video", 0.0, "garbage"), ("audio", 0.0, "1:2")), (3510.1, ("video", 3510.08, None)), "duration 3510s vs 3588s", id="unreadable-tag"),
    pytest.param((3588.4, ("video", 0.0, "00:50:00.0"), ("audio", 0.0, "00:58:30.1")), (3000.0, ("video", 3000.0, None)), "duration 3000s vs 3588s", id="longer-audio-lost"),
    pytest.param((3000.0, ("video", 0.0, "00:58:30.08")), (3510.1, ("video", 3510.08, None)), "duration 3510s vs 3000s", id="longer-output-still-fails"),
  ],
)
def test_verify_output_uses_recorded_stream_durations(source, output, problem):
  mp = _make_mp()
  mp.converter.probe = MagicMock(return_value=_duration_info(*output))
  assert mp._verify_output(_duration_info(*source), "out.mp4")[0] == problem
