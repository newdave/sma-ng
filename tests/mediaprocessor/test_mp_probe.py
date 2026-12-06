"""Tests for MediaProcessor probing and source validation: parse, normalize, source dict, validity."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests.mediaprocessor.helpers import _make_mp


class TestIsValidSource:
  """Test source file validation."""

  @pytest.fixture(autouse=True)
  def _yaml_cfg(self, tmp_yaml):
    self._cfg = tmp_yaml()

  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor
        from resources.readsettings import ReadSettings

        settings = ReadSettings(self._cfg)
        return MediaProcessor(settings)

  def test_nonexistent_file_returns_none(self):
    mp = self._make_processor()
    assert mp.isValidSource("/nonexistent/file.mkv") is None

  def test_ignored_extension_returns_none(self, tmp_path):
    mp = self._make_processor()
    nfo = tmp_path / "movie.nfo"
    nfo.write_text("test")
    assert mp.isValidSource(str(nfo)) is None

  def test_undersized_file_returns_none(self, tmp_path):
    mp = self._make_processor()
    mp.settings.minimum_size = 100  # 100MB
    small = tmp_path / "tiny.mkv"
    small.write_bytes(b"\x00" * 1024)
    assert mp.isValidSource(str(small)) is None


class TestRawEscape:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_escapes_backslash(self):
    mp = self._make_processor()
    # raw() escapes both backslash and colon
    result = mp.raw("a\\b")
    assert "\\\\" in result

  def test_escapes_colon(self):
    mp = self._make_processor()
    assert mp.raw("file:name") == "file\\:name"

  def test_no_escaping_needed(self):
    mp = self._make_processor()
    assert mp.raw("simple") == "simple"


class TestParseAndNormalize:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_same_denominator(self):
    mp = self._make_processor()
    assert mp.parseAndNormalize("50000/50000", 50000) == 50000

  def test_different_denominator(self):
    mp = self._make_processor()
    result = mp.parseAndNormalize("1000/100", 50000)
    assert result == 500000


class TestHasValidFrameData:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_valid_hdr_framedata(self):
    mp = self._make_processor()
    framedata = {"side_data_list": [{"side_data_type": "Mastering display metadata"}, {"side_data_type": "Content light level metadata"}]}
    assert mp.hasValidFrameData(framedata) is True

  def test_missing_one_type(self):
    mp = self._make_processor()
    framedata = {"side_data_list": [{"side_data_type": "Mastering display metadata"}]}
    assert mp.hasValidFrameData(framedata) is False

  def test_no_side_data(self):
    mp = self._make_processor()
    assert mp.hasValidFrameData({}) is False

  def test_invalid_framedata(self):
    mp = self._make_processor()
    assert mp.hasValidFrameData(None) is False


class TestFfprobeSafeCodecsLegacy:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_adds_ffprobe_codec(self):
    mp = self._make_processor()
    codecs = ["h264"]
    result = mp.ffprobeSafeCodecs(codecs)
    # h264 ffprobe name is 'h264' already, so check it doesn't duplicate
    assert "h264" in result

  def test_empty_list(self):
    mp = self._make_processor()
    assert mp.ffprobeSafeCodecs([]) == []

  def test_none(self):
    mp = self._make_processor()
    assert mp.ffprobeSafeCodecs(None) is None


class TestFfprobeSafeCodecs:
  def test_adds_ffprobe_variant_when_missing(self):
    mp = _make_mp()
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", return_value="h264"):
      result = mp.ffprobeSafeCodecs(["hevc"])
      assert "h264" in result

  def test_does_not_duplicate_when_already_present(self):
    mp = _make_mp()
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", return_value="aac"):
      result = mp.ffprobeSafeCodecs(["aac", "ac3"])
      assert result.count("aac") == 1

  def test_returns_none_for_empty_list(self):
    mp = _make_mp()
    result = mp.ffprobeSafeCodecs([])
    assert result == []

  def test_none_ffprobe_value_ignored(self):
    mp = _make_mp()
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", return_value=None):
      result = mp.ffprobeSafeCodecs(["custom_codec"])
      assert result == ["custom_codec"]


class TestProbeExcludesCoverArt:
  """MediaProcessor probes with posters_as_video=False so attached_pic
  cover-art streams can never be selected as the main video stream."""

  def test_isValidSource_probes_without_posters(self, tmp_path):
    mp = _make_mp()
    mp.settings.ignored_extensions = []
    mp.settings.minimum_size = 0
    mp.converter = MagicMock()
    mp.converter.probe.return_value = None  # type: ignore[attr-defined]
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"\x00" * 1024)
    mp.isValidSource(str(src))
    assert mp.converter.probe.call_args.kwargs.get("posters_as_video") is False  # type: ignore[attr-defined]

  def test_isValidSubtitleSource_probes_without_posters(self):
    mp = _make_mp()
    mp.settings.ignored_extensions = []
    mp.converter = MagicMock()
    mp.converter.probe.return_value = None  # type: ignore[attr-defined]
    mp.isValidSubtitleSource("/path/to/file.srt")
    assert mp.converter.probe.call_args.kwargs.get("posters_as_video") is False  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# generateSourceDict() - invalid source path
# ---------------------------------------------------------------------------


class TestGenerateSourceDict:
  def _make_mp(self):
    mp = _make_mp()
    mp.titleDispositionCheck = MagicMock()
    return mp

  def test_invalid_source_returns_error_dict(self):
    mp = self._make_mp()
    mp.isValidSource = MagicMock(return_value=None)
    result, probe = mp.generateSourceDict("/fake/file.mkv")
    assert probe is None
    assert result["error"] == "Invalid input, unable to read"

  def test_valid_source_returns_json_data(self):
    mp = self._make_mp()
    info = MagicMock()
    info.json = {"streams": [], "format": {}}
    mp.isValidSource = MagicMock(return_value=info)
    result, probe = mp.generateSourceDict("/fake/file.mkv")
    assert probe is info
    assert "streams" in result


# ---------------------------------------------------------------------------
# normalizeFramedata()
# ---------------------------------------------------------------------------


class TestNormalizeFramedata:
  def _make_mp(self):
    return _make_mp()

  def test_hdr_sets_flags(self):
    mp = self._make_mp()
    fd = {}
    result = mp.normalizeFramedata(fd, hdr=True)
    assert result["hdr"] is True
    assert result["repeat-headers"] is True

  def test_mastering_display_normalized(self):
    mp = self._make_mp()
    fd = {
      "hdr": True,
      "side_data_list": [
        {
          "side_data_type": "Mastering display metadata",
          "red_x": "34000/50000",
          "red_y": "16000/50000",
          "green_x": "13250/50000",
          "green_y": "34500/50000",
          "blue_x": "7500/50000",
          "blue_y": "3000/50000",
          "white_point_x": "15635/50000",
          "white_point_y": "16450/50000",
          "min_luminance": "500/10000",
          "max_luminance": "50000000/10000",
        }
      ],
    }
    result = mp.normalizeFramedata(fd, hdr=True)
    mastering = next(x for x in result["side_data_list"] if x["side_data_type"] == "Mastering display metadata")
    assert mastering["red_x"] == 34000
    assert mastering["min_luminance"] == 500

  def test_exception_returns_original(self):
    mp = self._make_mp()
    fd = None
    result = mp.normalizeFramedata(fd, hdr=False)
    assert result is None


# ---------------------------------------------------------------------------
# isValidSource() - validation hook and no audio/video
# ---------------------------------------------------------------------------


class TestIsValidSourceExtended:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.ignored_extensions = ["nfo"]
    mp.settings.minimum_size = 0
    return mp

  def test_no_video_stream_returns_none(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "audio.mp3"
    f.write_bytes(b"x" * 1024)
    info = MagicMock()
    info.video = None
    info.audio = [MagicMock()]
    mp.converter.probe.return_value = info
    result = mp.isValidSource(str(f))
    assert result is None

  def test_unknown_streams_logged_as_dropped(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "video.mkv"
    f.write_bytes(b"x" * 1024)
    info = MagicMock()
    info.video = MagicMock()
    info.audio = [MagicMock()]
    info.unknown = [SimpleNamespace(type="data", index=3, codec=None), SimpleNamespace(type="subtitle", index=4, codec="unknown")]
    mp.converter.probe.return_value = info
    with patch("resources.mediaprocessor.validation", MagicMock(return_value=True)):
      assert mp.isValidSource(str(f)) is info
    messages = [c.args[0] for c in mp.log.info.call_args_list]
    assert any("Dropping unknown data stream 3 (codec none)" in m and "[unknown-stream]" in m for m in messages)
    assert any("Dropping unknown subtitle stream 4 (codec unknown)" in m for m in messages)
    mp.log.warning.assert_not_called()

  def test_only_unknown_audio_returns_none_with_warning(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "video.mkv"
    f.write_bytes(b"x" * 1024)
    info = MagicMock()
    info.video = MagicMock()
    info.audio = []
    info.unknown = [SimpleNamespace(type="audio", index=1, codec="none")]
    mp.converter.probe.return_value = info
    assert mp.isValidSource(str(f)) is None
    warning = mp.log.warning.call_args.args[0]
    assert "only audio streams are unknown" in warning
    assert "[unknown-stream]" in warning

  def test_no_audio_with_unknown_non_audio_does_not_warn(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "video.mkv"
    f.write_bytes(b"x" * 1024)
    info = MagicMock()
    info.video = MagicMock()
    info.audio = []
    info.unknown = [SimpleNamespace(type="data", index=2, codec=None)]
    mp.converter.probe.return_value = info
    assert mp.isValidSource(str(f)) is None
    mp.log.warning.assert_not_called()

  def test_no_audio_stream_returns_none(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "video.mkv"
    f.write_bytes(b"x" * 1024)
    info = MagicMock()
    info.video = MagicMock()
    info.audio = []
    mp.converter.probe.return_value = info
    result = mp.isValidSource(str(f))
    assert result is None

  def test_validation_hook_returns_false(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "video.mkv"
    f.write_bytes(b"x" * 1024)
    info = MagicMock()
    info.video = MagicMock()
    info.audio = [MagicMock()]
    mp.converter.probe.return_value = info
    with patch("resources.mediaprocessor.validation", MagicMock(return_value=False)):
      result = mp.isValidSource(str(f))
    assert result is None

  def test_probe_returns_none_returns_none(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "video.mkv"
    f.write_bytes(b"x" * 1024)
    mp.converter.probe.return_value = None
    result = mp.isValidSource(str(f))
    assert result is None
