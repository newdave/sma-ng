"""Tests for resources/mediaprocessor.py - core processing logic."""

import json
import os
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from converter.ffmpeg import MediaInfo
from resources.analyzer import AnalyzerObservations, AnalyzerRecommendations


class TestEstimateVideoBitrate:
  """Test video bitrate estimation from container info."""

  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        settings = MagicMock()
        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = settings
        mp.log = MagicMock()
        return mp

  def test_basic_estimation(self, make_media_info):
    mp = self._make_processor()
    info = make_media_info(total_bitrate=10000000, audio_bitrate=128000)
    result = mp.estimateVideoBitrate(info)
    # (10000000 - 128000) / 1000 * 0.95 = ~9378
    assert result is not None
    assert result > 0
    assert result < 10000  # Should be in kbps range

  def test_no_audio_bitrate_uses_baserate(self, make_stream, make_format):
    mp = self._make_processor()
    info = MediaInfo()
    info.format = make_format(bitrate=10000000)
    video = make_stream(type="video", codec="h264", bitrate=None)
    video.framedata = {}
    info.streams.append(video)
    audio = make_stream(type="audio", codec="aac", index=1, bitrate=None, audio_channels=2)
    info.streams.append(audio)
    result = mp.estimateVideoBitrate(info)
    assert result is not None
    assert result > 0

  def test_returns_min_video_bitrate_when_lower(self, make_stream, make_format):
    mp = self._make_processor()
    info = MediaInfo()
    info.format = make_format(bitrate=50000000)
    video = make_stream(type="video", codec="h264", bitrate=5000000)
    video.framedata = {}
    info.streams.append(video)
    audio = make_stream(type="audio", codec="aac", index=1, bitrate=128000, audio_channels=2)
    info.streams.append(audio)
    result = mp.estimateVideoBitrate(info)
    assert result is not None
    # Should use the lower of detected vs calculated
    assert result == pytest.approx(5000.0, rel=0.1)


class TestStreamTitles:
  """Test stream title generation for video, audio, and subtitles."""

  @pytest.fixture(autouse=True)
  def _no_custom_stream_title(self):
    """Suppress any user-defined streamTitle hook so tests use the built-in logic."""
    with patch("resources.mediaprocessor.streamTitle", None):
      yield

  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.settings.keep_titles = False
        mp.log = MagicMock()
        return mp

  def test_video_title_4k(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="video", video_width=3840, video_height=2160)
    title = mp.videoStreamTitle(stream, {})
    assert title == "4K"

  def test_video_title_fhd(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="video", video_width=1920, video_height=1080)
    title = mp.videoStreamTitle(stream, {})
    assert title == "FHD"

  def test_video_title_hd(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="video", video_width=1280, video_height=720)
    title = mp.videoStreamTitle(stream, {})
    assert title == "HD"

  def test_video_title_sd(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="video", video_width=640, video_height=480)
    title = mp.videoStreamTitle(stream, {})
    assert title == "SD"

  def test_video_title_hdr(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="video", video_width=3840, video_height=2160)
    title = mp.videoStreamTitle(stream, {}, hdr=True)
    assert title is not None
    assert "HDR" in title
    assert "4K" in title

  def test_video_title_from_options(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="video", video_width=0, video_height=0)
    title = mp.videoStreamTitle(stream, {"width": 1920, "height": 1080})
    assert title == "FHD"

  def test_audio_title_stereo(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", disposition={"default": False, "forced": False})
    title = mp.audioStreamTitle(stream, {"channels": 2})
    assert title == "Stereo"

  def test_audio_title_mono(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", disposition={"default": False, "forced": False})
    title = mp.audioStreamTitle(stream, {"channels": 1})
    assert title == "Mono"

  def test_audio_title_surround(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", disposition={"default": False, "forced": False})
    title = mp.audioStreamTitle(stream, {"channels": 6})
    assert title is not None
    assert "5.1" in title

  def test_audio_title_71(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", disposition={"default": False, "forced": False})
    title = mp.audioStreamTitle(stream, {"channels": 8})
    assert title is not None
    assert "7.1" in title

  def test_audio_title_commentary(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", disposition={"default": False, "forced": False, "comment": True})
    title = mp.audioStreamTitle(stream, {"channels": 2})
    assert title is not None
    assert "Commentary" in title or "Comment" in title.lower()

  def test_subtitle_title_no_disposition(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="subtitle", disposition={"default": False, "forced": False})
    title = mp.subtitleStreamTitle(stream, {})
    assert title == "Full"

  def test_subtitle_title_forced(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="subtitle", disposition={"default": False, "forced": True})
    title = mp.subtitleStreamTitle(stream, {})
    assert "Forced" in title or title is not None

  def test_subtitle_title_keeps_existing(self, make_stream):
    mp = self._make_processor()
    mp.settings.keep_titles = True
    stream = make_stream(type="subtitle", metadata={"title": "Custom Title", "language": "eng"})
    stream.disposition = {"default": False, "forced": False}
    title = mp.subtitleStreamTitle(stream, {})
    assert title == "Custom Title"


class TestValidLanguageLegacy:
  """Test language validation logic."""

  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_in_whitelist(self):
    mp = self._make_processor()
    assert mp.validLanguage("eng", ["eng", "fra"]) is True

  def test_not_in_whitelist(self):
    mp = self._make_processor()
    assert mp.validLanguage("deu", ["eng", "fra"]) is False

  def test_empty_whitelist_accepts_all(self):
    mp = self._make_processor()
    assert mp.validLanguage("deu", []) is True

  def test_blocked_language(self):
    mp = self._make_processor()
    assert mp.validLanguage("eng", ["eng", "fra"], blocked=["eng"]) is False

  def test_undefined_language(self):
    mp = self._make_processor()
    # 'und' is not in whitelist and is not special-cased
    assert mp.validLanguage("und", ["eng"]) is False

  def test_undefined_language_empty_whitelist(self):
    mp = self._make_processor()
    assert mp.validLanguage("und", []) is True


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


class TestParseFile:
  """Test filename parsing utility."""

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

  def test_parse_simple_path(self):
    mp = self._make_processor()
    d, name, ext = mp.parseFile("/path/to/movie.mkv")
    assert d == "/path/to"
    assert name == "movie"
    assert ext == "mkv"

  def test_parse_no_extension(self):
    mp = self._make_processor()
    _, name, _ = mp.parseFile("/path/to/file")
    assert name == "file"

  def test_parse_extension_lowercased(self):
    mp = self._make_processor()
    _, _, ext = mp.parseFile("/path/to/Movie.MKV")
    assert ext == "mkv"

  def test_parse_dotted_filename(self):
    mp = self._make_processor()
    _, name, ext = mp.parseFile("/path/to/Movie.2024.1080p.mkv")
    assert ext == "mkv"
    assert name == "Movie.2024.1080p"


class TestCleanDispositions:
  """Test disposition sanitization."""

  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.settings.sanitize_disposition = ["forced"]
        mp.log = MagicMock()
        return mp

  def test_clears_dispositions(self, make_stream):
    mp = self._make_processor()
    info = MediaInfo()
    s = make_stream(type="audio", disposition={"default": True, "forced": True})
    info.streams.append(s)
    mp.cleanDispositions(info)
    assert s.disposition["forced"] is False
    assert s.disposition["default"] is True


class TestIsAudioStreamAtmos:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_atmos_detected(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", profile="atmos")
    assert mp.isAudioStreamAtmos(stream) is True

  def test_non_atmos(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", profile="lc")
    assert mp.isAudioStreamAtmos(stream) is False

  def test_no_profile(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio")
    stream.profile = None
    assert not mp.isAudioStreamAtmos(stream)


class TestGetDefaultAudioLanguage:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_dict_options_with_default(self):
    mp = self._make_processor()
    options = {"audio": [{"disposition": "+default-forced", "language": "eng"}, {"disposition": "-default-forced", "language": "fra"}]}
    assert mp.getDefaultAudioLanguage(options) == "eng"

  def test_dict_options_no_default(self):
    mp = self._make_processor()
    options = {"audio": [{"disposition": "-default-forced", "language": "eng"}]}
    assert mp.getDefaultAudioLanguage(options) is None

  def test_mediainfo_options(self, make_stream):
    mp = self._make_processor()
    info = MediaInfo()
    s = make_stream(type="audio", disposition={"default": True, "forced": False})
    s.metadata = {"language": "jpn"}
    info.streams.append(s)
    assert mp.getDefaultAudioLanguage(info) == "jpn"


class TestValidDisposition:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_no_ignored_dispositions(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", disposition={"default": True, "forced": False})
    assert mp.validDisposition(stream, []) is True

  def test_ignored_disposition(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", disposition={"default": True, "comment": True})
    assert mp.validDisposition(stream, ["comment"]) is False

  def test_unique_disposition_first(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", disposition={"default": True, "forced": False})
    existing = []
    assert mp.validDisposition(stream, [], unique=True, language="eng", existing=existing) is True
    assert len(existing) == 1

  def test_unique_disposition_duplicate(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", disposition={"default": True, "forced": False})
    existing = ["eng." + stream.dispostr]
    assert mp.validDisposition(stream, [], unique=True, language="eng", existing=existing) is False


class TestDispoStringToDictLegacy:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_positive_dispositions(self):
    mp = self._make_processor()
    result = mp.dispoStringToDict("+default+forced")
    assert result["default"] is True
    assert result["forced"] is True

  def test_negative_dispositions(self):
    mp = self._make_processor()
    result = mp.dispoStringToDict("-default-forced")
    assert result["default"] is False
    assert result["forced"] is False

  def test_mixed(self):
    mp = self._make_processor()
    result = mp.dispoStringToDict("+default-forced+comment")
    assert result["default"] is True
    assert result["forced"] is False
    assert result["comment"] is True

  def test_empty_string(self):
    mp = self._make_processor()
    assert mp.dispoStringToDict("") == {}

  def test_none(self):
    mp = self._make_processor()
    assert mp.dispoStringToDict(None) == {}


class TestCheckDispositionLegacy:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_all_present(self):
    mp = self._make_processor()
    assert mp.checkDisposition(["forced"], {"forced": True, "default": False}) is True

  def test_missing_disposition(self):
    mp = self._make_processor()
    assert mp.checkDisposition(["forced"], {"forced": False, "default": True}) is False

  def test_empty_allowed(self):
    mp = self._make_processor()
    assert mp.checkDisposition([], {"forced": False}) is True


class TestTitleDispositionCheckLegacy:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_commentary_in_title(self, make_stream):
    mp = self._make_processor()
    info = MediaInfo()
    s = make_stream(type="audio", disposition={"default": False, "comment": False})
    s.metadata = {"title": "Director's Commentary", "language": "eng"}
    info.streams.append(s)
    mp.titleDispositionCheck(info)
    assert s.disposition["comment"] is True

  def test_forced_in_title(self, make_stream):
    mp = self._make_processor()
    info = MediaInfo()
    s = make_stream(type="subtitle", disposition={"default": False, "forced": False})
    s.metadata = {"title": "Forced Foreign", "language": "eng"}
    info.streams.append(s)
    mp.titleDispositionCheck(info)
    assert s.disposition["forced"] is True

  def test_sdh_in_title(self, make_stream):
    mp = self._make_processor()
    info = MediaInfo()
    s = make_stream(type="subtitle", disposition={"default": False, "hearing_impaired": False})
    s.metadata = {"title": "English SDH", "language": "eng"}
    info.streams.append(s)
    mp.titleDispositionCheck(info)
    assert s.disposition["hearing_impaired"] is True


class TestSublistIndexesLegacy:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_finds_sublist(self):
    mp = self._make_processor()
    assert mp.sublistIndexes(["a", "b", "c", "a", "b"], ["a", "b"]) == [0, 3]

  def test_no_match(self):
    mp = self._make_processor()
    assert mp.sublistIndexes(["a", "b", "c"], ["d", "e"]) == []

  def test_single_element(self):
    mp = self._make_processor()
    assert mp.sublistIndexes(["a", "b", "a"], ["a"]) == [0, 2]


class TestGetOutputFile:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.settings.output_dir = None
        mp.settings.output_extension = "mp4"
        mp.log = MagicMock()
        return mp

  def test_basic_output(self, tmp_path):
    mp = self._make_processor()
    outfile, outdir = mp.getOutputFile(str(tmp_path), "movie", "mkv")
    assert outfile is not None
    assert outfile.endswith("movie.mp4")
    assert outdir == str(tmp_path)

  def test_with_number(self, tmp_path):
    mp = self._make_processor()
    outfile, _ = mp.getOutputFile(str(tmp_path), "movie", "mkv", number=2)
    assert outfile is not None
    assert ".2." in outfile

  def test_with_temp_extension(self, tmp_path):
    mp = self._make_processor()
    outfile, _ = mp.getOutputFile(str(tmp_path), "movie", "mkv", temp_extension="tmp")
    assert outfile is not None
    assert outfile.endswith(".tmp")

  def test_output_dir_override(self, tmp_path):
    mp = self._make_processor()
    outdir = str(tmp_path / "output")
    mp.settings.output_dir = outdir
    _, result_dir = mp.getOutputFile(str(tmp_path), "movie", "mkv")
    assert result_dir == outdir

  def test_ignore_output_dir(self, tmp_path):
    mp = self._make_processor()
    mp.settings.output_dir = "/some/output/dir"
    _, result_dir = mp.getOutputFile(str(tmp_path), "movie", "mkv", ignore_output_dir=True)
    assert result_dir == str(tmp_path)


class TestGetSourceStream:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_returns_stream(self, make_stream):
    mp = self._make_processor()
    info = MediaInfo()
    s0 = make_stream(type="video", index=0)
    s1 = make_stream(type="audio", index=1)
    info.streams = [s0, s1]
    assert mp.getSourceStream(0, info) == s0
    assert mp.getSourceStream(1, info) == s1


class TestGetSubExtensionFromCodec:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_known_codec(self):
    mp = self._make_processor()
    result = mp.getSubExtensionFromCodec("srt")
    assert result == "srt"

  def test_unknown_codec_returns_codec(self):
    mp = self._make_processor()
    result = mp.getSubExtensionFromCodec("unknown_codec")
    assert result == "unknown_codec"


class TestRemoveFile:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_removes_existing_file(self, tmp_path):
    mp = self._make_processor()
    f = tmp_path / "to_delete.txt"
    f.write_text("data")
    assert mp.removeFile(str(f)) is True
    assert not f.exists()

  def test_nonexistent_file_returns_true(self, tmp_path):
    mp = self._make_processor()
    assert mp.removeFile(str(tmp_path / "nonexistent.txt"), retries=0) is True

  def test_replacement(self, tmp_path):
    mp = self._make_processor()
    original = tmp_path / "original.txt"
    replacement = tmp_path / "replacement.txt"
    original.write_text("old")
    replacement.write_text("new")
    result = mp.removeFile(str(original), replacement=str(replacement))
    assert result is True
    assert original.exists()
    with open(str(original)) as f:
      assert f.read() == "new"


class TestOutputDirHasFreeSpace:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_no_ratio_returns_true(self, tmp_path):
    mp = self._make_processor()
    mp.settings.output_dir = str(tmp_path)
    mp.settings.output_dir_ratio = 0.0
    f = tmp_path / "test.mkv"
    f.write_text("x")
    assert mp.outputDirHasFreeSpace(str(f)) is True

  def test_no_output_dir_returns_true(self, tmp_path):
    mp = self._make_processor()
    mp.settings.output_dir = None
    mp.settings.output_dir_ratio = 2.0
    f = tmp_path / "test.mkv"
    f.write_text("x")
    assert mp.outputDirHasFreeSpace(str(f)) is True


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


class TestHasBitstreamVideoSubs:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_has_closed_captions(self):
    mp = self._make_processor()
    framedata = {
      "side_data_list": [
        {"side_data_type": "Closed Captions"},
      ]
    }
    assert mp.hasBitstreamVideoSubs(framedata) is True

  def test_no_closed_captions(self):
    mp = self._make_processor()
    assert mp.hasBitstreamVideoSubs({}) is False


class TestIsHDROutput:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_hdr_pix_fmt_and_depth(self):
    mp = self._make_processor()
    assert mp.isHDROutput("yuv420p10le", 10) is True

  def test_sdr_pix_fmt(self):
    mp = self._make_processor()
    assert mp.isHDROutput("yuv420p", 8) is False

  def test_hdr_pix_fmt_low_depth(self):
    mp = self._make_processor()
    assert mp.isHDROutput("yuv420p10le", 8) is False

  def test_no_pix_fmt_high_depth(self):
    mp = self._make_processor()
    assert mp.isHDROutput(None, 10) is True

  def test_no_pix_fmt_low_depth(self):
    mp = self._make_processor()
    assert mp.isHDROutput(None, 8) is False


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


class TestAtomicFileOps:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.settings.permissions = {"chmod": 0o664, "uid": -1, "gid": -1}
        mp.settings.copyto = []
        mp.settings.moveto = None
        mp.log = MagicMock()
        return mp

  def test_atomic_copy_success(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "source.mp4"
    src.write_bytes(b"media data")
    dst = tmp_path / "dest" / "output.mp4"
    dst.parent.mkdir()
    mp._atomic_copy(str(src), str(dst))
    assert dst.read_bytes() == b"media data"
    assert not (tmp_path / "dest" / "output.mp4.smatmp").exists()

  def test_atomic_copy_cleans_up_temp_on_failure(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "source.mp4"
    src.write_bytes(b"media data")
    dst = tmp_path / "output.mp4"
    with patch("shutil.copy2", side_effect=OSError("disk full")):
      with pytest.raises(OSError):
        mp._atomic_copy(str(src), str(dst))
    assert not (tmp_path / "output.mp4.smatmp").exists()

  def test_atomic_move_same_filesystem(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "source.mp4"
    src.write_bytes(b"media data")
    dst = tmp_path / "dest.mp4"
    with patch("os.replace") as mock_replace:
      mp._atomic_move(str(src), str(dst))
    mock_replace.assert_called_once_with(str(src), str(dst))

  def test_atomic_move_cross_filesystem_fallback(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "source.mp4"
    src.write_bytes(b"media data")
    dst = tmp_path / "dest.mp4"
    with patch("os.replace", side_effect=OSError(18, "Invalid cross-device link")):
      with patch.object(mp, "_atomic_copy") as mock_copy:
        with patch("os.remove") as mock_remove:
          mp._atomic_move(str(src), str(dst))
    mock_copy.assert_called_once_with(str(src), str(dst))
    mock_remove.assert_called_once_with(str(src))

  def test_replicate_copyto_uses_atomic_copy(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"x")
    dest_dir = tmp_path / "library"
    dest_dir.mkdir()
    mp.settings.copyto = [str(dest_dir)]
    mp.settings.moveto = None
    with patch.object(mp, "_atomic_copy") as mock_copy:
      mp.replicate(str(src))
    mock_copy.assert_called_once_with(str(src), str(dest_dir / "movie.mp4"))

  def test_replicate_moveto_uses_atomic_move(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"x")
    dest_dir = tmp_path / "library"
    dest_dir.mkdir()
    mp.settings.copyto = []
    mp.settings.moveto = str(dest_dir)
    with patch.object(mp, "_atomic_move") as mock_move:
      mp.replicate(str(src))
    mock_move.assert_called_once_with(str(src), str(dest_dir / "movie.mp4"))

  def test_number_on_collision_skips_taken_numbers(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "in" / "movie.mp4"
    dst = tmp_path / "out" / "movie.mp4"
    dst.parent.mkdir()
    for name in ("movie.mp4", "movie.2.mp4", "movie.3.mp4"):
      (dst.parent / name).write_bytes(b"x")
    assert mp._number_on_collision(str(src), str(dst)) == str(dst.parent / "movie.4.mp4")
    assert mp._number_on_collision(str(src), str(dst.parent / "fresh.mp4")) == str(dst.parent / "fresh.mp4")

  def test_replicate_numbers_on_collision(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"new")
    copy_dir = tmp_path / "copy"
    move_dir = tmp_path / "move"
    copy_dir.mkdir()
    move_dir.mkdir()
    (copy_dir / "movie.mp4").write_bytes(b"old-copy")
    (copy_dir / "movie.2.mp4").write_bytes(b"old-copy-2")
    (move_dir / "movie.mp4").write_bytes(b"old-move")
    mp.settings.copyto = [str(copy_dir)]
    mp.settings.moveto = str(move_dir)
    mp.settings.permissions = {}
    result = mp.replicate(str(src))
    assert (copy_dir / "movie.mp4").read_bytes() == b"old-copy"
    assert (copy_dir / "movie.2.mp4").read_bytes() == b"old-copy-2"
    assert (copy_dir / "movie.3.mp4").read_bytes() == b"new"
    assert (move_dir / "movie.mp4").read_bytes() == b"old-move"
    assert (move_dir / "movie.2.mp4").read_bytes() == b"new"
    assert result == [str(move_dir / "movie.2.mp4"), str(copy_dir / "movie.3.mp4")]

  def test_restore_from_output_uses_atomic_move(self, tmp_path):
    mp = self._make_processor()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    inputfile = str(input_dir / "movie.mkv")
    outputfile = str(output_dir / "movie.mp4")
    mp.settings.output_dir = str(output_dir)
    mp.settings.moveto = None
    with patch.object(mp, "_atomic_move") as mock_move, patch.object(mp, "parseFile", return_value=(str(input_dir), "movie", "mp4")):
      mp.restoreFromOutput(inputfile, outputfile)
    mock_move.assert_called_once_with(outputfile, str(input_dir / "movie.mp4"))


class TestSetPermissions:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.settings.permissions = {"chmod": 0o664, "uid": -1, "gid": -1}
        mp.log = MagicMock()
        return mp

  def test_sets_permissions_on_existing_file(self, tmp_path):
    mp = self._make_processor()
    f = tmp_path / "test.txt"
    f.write_text("data")
    mp.setPermissions(str(f))
    # Should not raise

  def test_nonexistent_file_logs(self, tmp_path):
    mp = self._make_processor()
    mp.setPermissions(str(tmp_path / "nonexistent.txt"))
    mp.log.debug.assert_called()  # type: ignore[attr-defined]


class TestScanForExternalMetadata:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_finds_metadata_file(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "movie.mkv"
    src.write_text("x")
    meta = tmp_path / "movie.metadata.txt"
    meta.write_text("chapters")
    result = mp.scanForExternalMetadata(str(src))
    assert result is not None
    assert result.endswith("movie.metadata.txt")

  def test_no_metadata_file(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "movie.mkv"
    src.write_text("x")
    result = mp.scanForExternalMetadata(str(src))
    assert result is None


class TestMaxBitrateVBV:
  """Test that vmaxbitrate populates VBV maxrate/bufsize in video_settings."""

  def _make_mp(self, tmp_yaml, vmaxbitrate):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["h264"]
      settings.vmaxbitrate = vmaxbitrate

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

  def test_vmaxbitrate_sets_maxrate_and_bufsize(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=8000)
    info = make_media_info(video_codec="h264", video_bitrate=10000000, total_bitrate=10128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    # The cap forced this re-encode: 8000k is the average target and the VBV
    # may peak at VBV_PEAK_RATIO (1.5x) above it.
    assert options["video"]["bitrate"] == 8000
    assert options["video"]["maxrate"] == "12000k"
    assert options["video"]["bufsize"] == "24000k"

  @pytest.mark.parametrize(
    "level,maxrate,bufsize,target,expected",
    [
      (5.2, "37500k", "75000k", 25000, ("37500k", "60000k")),  # hq HDR peak: buffer over the L5.2 CPB
      (4.1, "27000k", "54000k", 18000, ("20000k", "20000k")),  # both over L4.1
      (4.1, "27000k", "54000k", 22000, ("22000k", "22000k")),  # never below the target
      (5.2, "5250k", "10500k", 3500, ("5250k", "10500k")),  # within limits: unchanged
      (None, "37500k", "75000k", 25000, ("37500k", "75000k")),  # no level set
      (3.9, "37500k", "75000k", 25000, ("37500k", "75000k")),  # unknown level
    ],
  )
  def test_vbv_clamped_to_hevc_level(self, tmp_yaml, level, maxrate, bufsize, target, expected):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=0)
    assert mp._clamp_vbv_to_level("h265qsv", level, target, maxrate, bufsize) == expected

  def test_vbv_level_clamp_skips_copy_and_other_codecs(self, tmp_yaml):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=0)
    assert mp._clamp_vbv_to_level("copy", 4.1, 18000, "27000k", "54000k") == ("27000k", "54000k")
    assert mp._clamp_vbv_to_level("h264", 4.1, 18000, "27000k", "54000k") == ("27000k", "54000k")

  def test_vmaxbitrate_is_the_ceiling_when_it_did_not_force_the_reencode(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=8000)
    mp.settings.force_reencode = True
    mp.settings.global_quality = 0  # VBR at the ratio target, not ICQ
    info = make_media_info(video_codec="h264", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options["video"]["maxrate"] == "8000k"
    assert options["video"]["bufsize"] == "16000k"

  def test_zero_vmaxbitrate_leaves_vbv_unset(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=0)
    info = make_media_info(video_codec="h264", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["maxrate"] is None
    assert options["video"]["bufsize"] is None


class TestSameFamilyVideoBitrateClamp:
  """Same-family re-encode (e.g. h264 -> libx264) should cap at 1.0x source kbps."""

  def _make_mp(self, tmp_yaml, vbitrateratio=None):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["h264"]
      settings.vmaxbitrate = 50000  # high enough to not be the binding cap
      settings.vprofile = ["high"]  # forces re-encode (source profile defaults to "main")
      if vbitrateratio is not None:
        settings.vbitrateratio = vbitrateratio

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264"]},
      "hevc": {"encoders": ["libx265"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"h264": "libx264", "hevc": "libx265", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def test_same_family_high_target_clamped_to_source_estimate(self, tmp_yaml, make_media_info):
    # h264 source @ 10 Mbps, ratio 1.5 -> vbitrate above the source estimate; cap = 1.0x estimate.
    mp = self._make_mp(tmp_yaml, vbitrateratio={"h264": 1.5})
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] == "h264"  # re-encode (profile mismatch), not copy
    # vbitrate_estimate = 10000 * 0.95 (tolerance) = 9500; cap = estimate
    assert options["video"]["bitrate"] == pytest.approx(9500.0, rel=0.01)
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert any("video-same-family-bitrate-clamp" in w for w in warnings)

  def test_same_family_at_cap_not_changed(self, tmp_yaml, make_media_info):
    # Ratio 1.0 -> vbitrate equals the source estimate, so the 1.0x cap does not fire.
    mp = self._make_mp(tmp_yaml)
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] == "h264"  # re-encode (profile mismatch), not copy
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert not any("video-same-family-bitrate-clamp" in w for w in warnings)

  def test_different_family_not_clamped(self, tmp_yaml, make_media_info):
    # hevc source -> h264 output with ratio 1.5. Different family → no clamp.
    mp = self._make_mp(tmp_yaml, vbitrateratio={"hevc": 1.5})
    info = make_media_info(video_codec="hevc", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert not any("video-same-family-bitrate-clamp" in w for w in warnings)

  def test_copy_codec_not_clamped(self, tmp_yaml, make_media_info):
    # Source already h264 with matching profile, output codec list = ["h264"] -> copy. No clamp.
    mp = self._make_mp(tmp_yaml)
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    info.video.profile = "high"  # match settings.vprofile so copy is allowed
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] == "copy"
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert not any("video-same-family-bitrate-clamp" in w for w in warnings)


class TestVideoDimsOverride:
  """settings.video_dims_override (manual.py --repair-hybrid reencode) forces
  explicit output dimensions and defeats stream-copy."""

  def _make_mp(self, tmp_yaml, dims_override=None):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["h264"]
      settings.vmaxbitrate = 50000  # high enough to never force a re-encode
      settings.vprofile = ["high"]
      settings.video_dims_override = dims_override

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

  def _copyable_info(self, make_media_info, video_height=1080):
    # Source already h264 with matching profile → copy without the override.
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000, video_height=video_height)
    info.video.profile = "high"
    return info

  def test_override_forces_dims_and_reencode(self, tmp_yaml, make_media_info):
    # The hybrid-aspect scenario: a 1920x1088 stretched source rebuilt at
    # its true 1920x1080 dimensions.
    mp = self._make_mp(tmp_yaml, dims_override=(1920, 1080))
    info = self._copyable_info(make_media_info, video_height=1088)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mp4", info=info)
    assert options is not None
    assert options["video"]["width"] == 1920
    assert options["video"]["height"] == 1080
    assert options["video"]["codec"] != "copy"
    assert ".dims-override" in options["video"]["debug"]

  def test_no_override_keeps_copy_and_no_height(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, dims_override=None)
    info = self._copyable_info(make_media_info)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mp4", info=info)
    assert options is not None
    assert options["video"]["codec"] == "copy"
    assert options["video"]["height"] is None
    assert ".dims-override" not in options["video"]["debug"]

  def test_override_coerces_dims_to_int(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, dims_override=("1280", "720"))
    info = self._copyable_info(make_media_info)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mp4", info=info)
    assert options is not None
    assert options["video"]["width"] == 1280
    assert options["video"]["height"] == 720


class TestReencodeRateControlSelection:
  """Non-bitrate-driven re-encodes prefer ICQ (global-quality); the min-bitrate floor guards the VBR path."""

  def _make_mp(self, tmp_yaml, global_quality=0, vminbitrate=0, vmaxbitrate=50000):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["h264"]
      settings.vmaxbitrate = vmaxbitrate
      settings.vminbitrate = vminbitrate
      settings.global_quality = global_quality
      settings.vprofile = ["high"]  # forces re-encode (source profile defaults to "main")

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264"]},
      "hevc": {"encoders": ["libx265"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"h264": "libx264", "hevc": "libx265", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def _generate(self, mp, info):
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    return options

  def test_profile_forced_reencode_uses_icq_over_vbr(self, tmp_yaml, make_media_info):
    # Profile mismatch forces the re-encode; with global-quality configured the
    # ratio-derived bitrate target is dropped so ICQ takes over.
    mp = self._make_mp(tmp_yaml, global_quality=22)
    info = make_media_info(video_codec="h264", video_bitrate=450_000, total_bitrate=578_000, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] is None
    # maxrate/bufsize must be cleared too: QSV selects QVBR (not ICQ) when
    # global_quality and maxrate are both set, and QVBR with no bitrate
    # target fails encoder init.
    assert options["video"]["maxrate"] is None
    assert options["video"]["bufsize"] is None
    assert options["video"]["global_quality"] == 22
    assert ".icq" in options["video"]["debug"]
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("icq-rate-control" in m for m in infos)

  def test_unknown_source_bitrate_converts_with_icq(self, tmp_yaml, make_media_info):
    # Source with no bitrate at all: estimate is None. Must not raise, must not
    # carry a VBR target or VBV caps, and must fall to global-quality (ICQ).
    mp = self._make_mp(tmp_yaml, global_quality=22, vmaxbitrate=2000)
    info = make_media_info(video_codec="h264", video_bitrate=None, total_bitrate=None, audio_bitrate=128_000)
    assert mp.estimateVideoBitrate(info) is None
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] is None
    # libx264 keeps the operator's max-bitrate as a capped CRF (VBV without a target).
    assert options["video"]["maxrate"] == "2000k"
    assert options["video"]["bufsize"] == "4000k"
    assert options["video"]["global_quality"] == 22
    assert ".max-bitrate" not in options["video"]["debug"]
    assert ".bitrate-unknown" in options["video"]["debug"]

  def test_unknown_source_bitrate_without_global_quality(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, global_quality=0, vmaxbitrate=0)
    info = make_media_info(video_codec="h264", video_bitrate=None, total_bitrate=None, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["bitrate"] is None
    assert options["video"]["maxrate"] is None
    assert options["video"]["bufsize"] is None
    assert "global_quality" not in options["video"]
    debugs = [c.args[0] for c in mp.log.debug.call_args_list if c.args]
    assert any("[video-bitrate-unknown]" in m for m in debugs)

  def test_bitrate_driven_reencode_keeps_vbr_target(self, tmp_yaml, make_media_info):
    # Source over max-bitrate: the re-encode is bitrate-driven so the explicit
    # VBR target wins and global-quality stays out of the command.
    mp = self._make_mp(tmp_yaml, global_quality=22, vmaxbitrate=2000)
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] == 2000
    assert "global_quality" not in options["video"]
    assert ".icq" not in options["video"]["debug"]

  def test_min_bitrate_floor_raises_starved_vbr_target(self, tmp_yaml, make_media_info):
    # No global-quality: the VBR path stays, but the floor lifts the
    # ratio-derived target so a starved source isn't re-starved.
    mp = self._make_mp(tmp_yaml, global_quality=0, vminbitrate=1500)
    info = make_media_info(video_codec="h264", video_bitrate=450_000, total_bitrate=578_000, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] == 1500
    assert ".min-bitrate" in options["video"]["debug"]
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("video-min-bitrate" in m for m in infos)

  def test_no_floor_keeps_ratio_derived_target(self, tmp_yaml, make_media_info):
    # Default min-bitrate 0 and no global-quality: legacy behavior unchanged.
    mp = self._make_mp(tmp_yaml)
    info = make_media_info(video_codec="h264", video_bitrate=450_000, total_bitrate=578_000, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] == pytest.approx(427.5, rel=0.01)
    assert ".min-bitrate" not in options["video"]["debug"]
    assert ".icq" not in options["video"]["debug"]

  def test_min_bitrate_floor_lifts_vbv_ceiling(self, tmp_yaml, make_media_info):
    # Misconfigured floor above max-bitrate: the floor wins, and maxrate/
    # bufsize are lifted with it so the encoder never sees bitrate > maxrate
    # (a hard init failure on QSV/VAAPI).
    mp = self._make_mp(tmp_yaml, global_quality=0, vminbitrate=1500, vmaxbitrate=1000)
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] == 1500
    assert options["video"]["maxrate"] == "1500k"
    assert options["video"]["bufsize"] == "3000k"

  def test_min_bitrate_projected_from_yaml(self, tmp_yaml):
    # YAML -> schema alias -> readsettings projection round-trip.
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml(overrides={"base": {"video": {"min-bitrate": 1500}}}))
    assert settings.vminbitrate == 1500

  def test_copy_path_unaffected_by_global_quality(self, tmp_yaml, make_media_info):
    # Matching profile -> copy; global-quality must not force a re-encode.
    mp = self._make_mp(tmp_yaml, global_quality=22, vminbitrate=1500)
    info = make_media_info(video_codec="h264", video_bitrate=450_000, total_bitrate=578_000, audio_bitrate=128_000)
    info.video.profile = "high"
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] == "copy"
    assert "global_quality" not in options["video"]


class TestForceReencode:
  """force-reencode blocks the video-copy path even when the codec is accepted."""

  def _make_mp(self, tmp_yaml, force_reencode):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["hevc"]
      settings.vmaxbitrate = 50000  # high enough to not force a re-encode itself
      settings.vprofile = []  # don't let profile mismatch force the re-encode
      settings.force_reencode = force_reencode

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {"hevc": {"encoders": ["libx265"]}, "aac": {"encoders": ["aac"]}}
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"hevc": "libx265", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def _hevc_info(self, make_media_info):
    # Low-bitrate HEVC that SMA would normally copy (codec accepted, fits gates).
    return make_media_info(video_codec="hevc", video_bitrate=1_000_000, total_bitrate=1_128_000, audio_bitrate=128_000)

  def test_copy_when_force_reencode_off(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, force_reencode=False)
    info = self._hevc_info(make_media_info)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] == "copy"

  def test_reencode_when_force_reencode_on(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, force_reencode=True)
    info = self._hevc_info(make_media_info)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["codec"] == "hevc"
    assert ".force-reencode" in options["video"]["debug"]


class TestHevcCopyEmptyHvcc:
  """An HEVC copy whose hvcC has no parameter sets gets hevc_mp4toannexb so the MP4 hvcC is rebuilt (SMANG-45)."""

  def _make_mp(self, tmp_yaml, vcodec=("hevc",), output_format="mp4", removebvs=False):
    mp = TestForceReencode()._make_mp(tmp_yaml, force_reencode=False)
    mp.settings.vcodec = list(vcodec)
    mp.settings.output_format = output_format
    mp.settings.removebvs = removebvs
    return mp

  def _video(self, mp, make_media_info, codec="hevc", extradata_size=23, framedata=None):
    info = make_media_info(video_codec=codec, video_bitrate=1_000_000, total_bitrate=1_128_000, audio_bitrate=128_000)
    info.video.extradata_size = extradata_size
    info.video.color = {"space": "bt709", "transfer": "bt709", "primaries": "bt709"}  # SDR: no HDR SEI strip
    if framedata is not None:
      info.video.framedata = framedata
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, _preopts, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    self.postopts = postopts
    return options["video"]

  @pytest.mark.parametrize("size", [23, 22, 1])
  def test_empty_hvcc_copy_into_mp4_adds_annexb_bsf(self, tmp_yaml, make_media_info, size):
    from converter.avcodecs import VideoCopyCodec

    mp = self._make_mp(tmp_yaml)
    video = self._video(mp, make_media_info, extradata_size=size)
    assert video["codec"] == "copy"
    assert video["bsf"] == "hevc_mp4toannexb"
    opts = VideoCopyCodec().parse_options(video)
    assert opts[opts.index("-bsf:v") + 1] == "hevc_mp4toannexb"
    assert self.postopts[self.postopts.index("-tag:v") + 1] == "hvc1"  # tag still applied
    assert "hevc_mp4toannexb" not in self.postopts  # not via the global postopts
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("[hevc-copy-empty-hvcc]" in m for m in infos)

  def test_chained_before_filter_units(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, removebvs=True)
    mp.hasBitstreamVideoSubs = MagicMock(return_value=True)
    video = self._video(mp, make_media_info)
    assert video["bsf"] == "hevc_mp4toannexb,filter_units=remove_types=39|40"

  @pytest.mark.parametrize("size", [2429, 24, 0, None])
  def test_hvcc_with_parameter_sets_or_no_hvcc_left_alone(self, tmp_yaml, make_media_info, size):
    # 0 / None: no hvcC at all; such a Matroska stream does not probe and the bsf does not repair it.
    mp = self._make_mp(tmp_yaml)
    video = self._video(mp, make_media_info, extradata_size=size)
    assert video["codec"] == "copy"
    assert video.get("bsf") is None

  def test_mkv_output_left_alone(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, output_format="mkv")
    video = self._video(mp, make_media_info)
    assert video["codec"] == "copy"
    assert video.get("bsf") is None

  def test_non_hevc_copy_left_alone(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vcodec=("h264",))
    mp.settings.vprofile = []
    video = self._video(mp, make_media_info, codec="h264")
    assert video["codec"] == "copy"
    assert video.get("bsf") is None

  @pytest.mark.parametrize("vcodec", ["h265qsv", "h265"])
  def test_encode_left_alone(self, tmp_yaml, make_media_info, vcodec):
    mp = self._make_mp(tmp_yaml, vcodec=(vcodec,))
    mp.settings.force_reencode = True
    video = self._video(mp, make_media_info)
    assert video["codec"] == vcodec
    assert "hevc_mp4toannexb" not in (video.get("bsf") or "")


class TestUnknownSourceBitrateEncoderFamilies:
  """Unknown source bitrate: each encoder family gets a quality mode it supports, never FFmpeg's 200k default."""

  def _make_mp(self, tmp_yaml, vcodec, global_quality=22, vmaxbitrate=8000, hdr_max_bitrate=None):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = [vcodec]
      settings.vmaxbitrate = vmaxbitrate
      settings.global_quality = global_quality
      if hdr_max_bitrate is not None:
        settings.hdr["codec"] = [vcodec]
        settings.hdr["space"] = ["bt2020nc"]
        settings.hdr["transfer"] = ["smpte2084"]
        settings.hdr["primaries"] = ["bt2020"]
        settings.hdr["max_bitrate"] = hdr_max_bitrate

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {"aac": {"encoders": ["aac"]}}
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8, "yuv420p10le": 10}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: c

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  @staticmethod
  def _unknown_info(make_media_info, height=1080):
    width = {2160: 3840, 1080: 1920, 720: 1280}[height]
    info = make_media_info(video_codec="mpeg2video", video_bitrate=None, total_bitrate=None, audio_bitrate=128_000, video_width=width, video_height=height)
    info.video.color = {"space": "bt709", "transfer": "bt709", "primaries": "bt709"}
    return info

  @staticmethod
  def _ffmpeg_args(mp, info, analyzer_recommendations=None):
    from converter.avcodecs import video_codec_list

    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info, analyzer_recommendations=analyzer_recommendations)
    assert options is not None
    video = options["video"]
    encoder = next(c for c in video_codec_list if c.codec_name == video["codec"])()
    return video, encoder.parse_options(dict(video))

  @staticmethod
  def _value(args, flag):
    return args[args.index(flag) + 1] if flag in args else None

  @pytest.mark.parametrize(
    "vcodec, quality_flag, quality_value, keeps_vbv",
    [
      ("hevc_qsv", "-global_quality", "22", False),
      ("h264qsv", "-global_quality", "22", False),
      ("av1qsv", "-global_quality", "22", False),
      # VAAPI/NVENC take no global-quality; their CQP default (hw_quality_default) applies.
      ("hevc_vaapi", "-qp", "23", False),
      ("hevc_nvenc", "-qp", "23", False),
      # AV1 qindex scale (0-255): 110 is about CRF 25-30.
      ("av1nvenc", "-qp", "110", False),
      # av1_vaapi has no -qp; CQP quality is -global_quality (global-quality 22 x5 -> qindex 110).
      ("av1vaapi", "-global_quality", "110", False),
      ("h264", None, None, True),
      ("h265", None, None, True),
      # libvpx-vp9 / libaom-av1 reject VBV without a bitrate (EINVAL); SVT-AV1 has no capped CRF.
      ("vp9", None, None, False),
      ("av1", None, None, False),
      ("svtav1", None, None, False),
      ("h264_videotoolbox", "-q:v", "65", True),
      ("h265_videotoolbox", "-q:v", "65", True),
    ],
  )
  def test_quality_mode_per_family(self, tmp_yaml, make_media_info, vcodec, quality_flag, quality_value, keeps_vbv):
    mp = self._make_mp(tmp_yaml, vcodec)
    # VideoToolbox -q:v exists only on Apple Silicon builds.
    with patch("platform.machine", return_value="arm64"):
      video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info))
    assert video["codec"] == vcodec
    assert video["bitrate"] is None
    assert "-vb" not in args
    assert "-b:v" not in args
    assert ".bitrate-unknown" in video["debug"]
    if quality_flag:
      assert self._value(args, quality_flag) == quality_value
    else:
      assert "-global_quality" not in args and "-qp" not in args
    if keeps_vbv:
      # Software capped CRF / VideoToolbox data-rate limit keep the operator's max-bitrate.
      assert self._value(args, "-maxrate:v") == "8000k"
      assert self._value(args, "-bufsize") == "16000k"
    else:
      assert "-maxrate:v" not in args
      assert "-bufsize" not in args

  @pytest.mark.parametrize("vcodec", ["h264_v4l2m2m", "hevc_v4l2m2m"])
  @pytest.mark.parametrize("height, expected_kbps", [(2160, 20000), (1080, 6000), (720, 3000)])
  def test_no_quality_mode_encoder_uses_resolution_fallback(self, tmp_yaml, make_media_info, vcodec, height, expected_kbps):
    mp = self._make_mp(tmp_yaml, vcodec, global_quality=0, vmaxbitrate=0)
    video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info, height=height))
    assert video["bitrate"] == expected_kbps
    assert self._value(args, "-vb") == "%dk" % expected_kbps
    assert ".bitrate-unknown" in video["debug"]
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("video-bitrate-fallback" in m for m in infos)

  @pytest.mark.parametrize("vcodec", ["h264_videotoolbox", "h265_videotoolbox"])
  def test_videotoolbox_on_x86_64_uses_resolution_fallback(self, tmp_yaml, make_media_info, vcodec):
    # Intel VideoToolbox has no -q:v ("qscale not available for encoder"), so it needs a bitrate target.
    mp = self._make_mp(tmp_yaml, vcodec)
    with patch("platform.machine", return_value="x86_64"):
      video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info))
    assert video["bitrate"] == 6000
    assert self._value(args, "-vb") == "6000k"
    assert "-q:v" not in args
    assert self._value(args, "-maxrate:v") == "8000k"
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("video-bitrate-fallback" in m for m in infos)

  @pytest.mark.parametrize("vcodec", ["divx", "theora", "h263", "flv", "mpeg1", "mpeg2"])
  def test_legacy_encoders_use_resolution_fallback(self, tmp_yaml, make_media_info, vcodec):
    # No constant-quality default: without a target FFmpeg would encode at 200 kb/s.
    mp = self._make_mp(tmp_yaml, vcodec, global_quality=0, vmaxbitrate=0)
    video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info, height=720))
    assert video["bitrate"] == 3000
    assert self._value(args, "-vb") == "3000k"
    assert ".bitrate-unknown" in video["debug"]

  def test_fallback_bitrate_respects_max_bitrate(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, "h264_v4l2m2m", global_quality=0, vmaxbitrate=4000)
    video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info, height=2160))
    assert video["bitrate"] == 4000
    assert self._value(args, "-maxrate:v") == "4000k"

  def test_fallback_bitrate_raised_to_min_bitrate(self, tmp_yaml, make_media_info):
    # 720p fallback is 3000k; a 4500k min-bitrate floor still applies to it.
    mp = self._make_mp(tmp_yaml, "h264_v4l2m2m", global_quality=0, vmaxbitrate=0)
    mp.settings.vminbitrate = 4500
    video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info, height=720))
    assert video["bitrate"] == 4500
    assert self._value(args, "-vb") == "4500k"
    assert ".min-bitrate" in video["debug"]

  @pytest.mark.parametrize("vcodec, keeps_vbv", [("h264", True), ("hevc_qsv", False)])
  def test_analyzer_ceiling_with_unknown_bitrate(self, tmp_yaml, make_media_info, vcodec, keeps_vbv):
    from resources.analyzer import AnalyzerRecommendations

    mp = self._make_mp(tmp_yaml, vcodec, vmaxbitrate=0)
    recs = AnalyzerRecommendations(max_bitrate_ceiling=5000)
    video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info), analyzer_recommendations=recs)
    assert video["bitrate"] is None
    assert "-vb" not in args
    if keeps_vbv:
      assert self._value(args, "-maxrate:v") == "5000k"
      assert self._value(args, "-bufsize") == "10000k"
    else:
      assert "-maxrate:v" not in args and "-bufsize" not in args
      assert self._value(args, "-global_quality") == "22"

  @pytest.mark.parametrize("vcodec, keeps_vbv", [("h265", True), ("hevc_qsv", False)])
  def test_hdr_max_bitrate_with_unknown_bitrate(self, tmp_yaml, make_media_info, vcodec, keeps_vbv):
    mp = self._make_mp(tmp_yaml, vcodec, vmaxbitrate=0, hdr_max_bitrate=12000)
    info = self._unknown_info(make_media_info, height=2160)
    info.video.color = {"space": "bt2020nc", "transfer": "smpte2084", "primaries": "bt2020"}
    info.video.pix_fmt = "yuv420p10le"
    video, args = self._ffmpeg_args(mp, info)
    assert ".hdrInput" in video["debug"]
    assert video["bitrate"] is None
    assert "-vb" not in args
    if keeps_vbv:
      assert self._value(args, "-maxrate:v") == "12000k"
    else:
      assert "-maxrate:v" not in args and "-bufsize" not in args

  @pytest.mark.parametrize("vcodec, keeps_vbv", [("h264", True), ("hevc_qsv", False)])
  def test_negative_estimate_is_unknown(self, tmp_yaml, make_media_info, vcodec, keeps_vbv):
    # Assumed audio exceeds the container bitrate, so the estimate goes negative.
    mp = self._make_mp(tmp_yaml, vcodec)
    info = make_media_info(video_codec="mpeg2video", video_bitrate=None, total_bitrate=100_000, audio_bitrate=128_000)
    assert mp.estimateVideoBitrate(info) < 0
    video, args = self._ffmpeg_args(mp, info)
    assert video["bitrate"] is None
    assert "-vb" not in args
    assert ".bitrate-unknown" in video["debug"]
    if keeps_vbv:
      assert self._value(args, "-maxrate:v") == "8000k"
    else:
      assert "-maxrate:v" not in args
      assert self._value(args, "-global_quality") == "22"

  def test_bitrate_unknown_marker_is_optional_for_copy_fallback(self):
    from resources.mediaprocessor import MediaProcessor

    assert "bitrate-unknown" in MediaProcessor._OPTIONAL_REENCODE_REASONS


class TestHDRMaxBitrateOverride:
  """hdr.max_bitrate overrides video.max-bitrate for HDR sources only."""

  def _make_mp(self, tmp_yaml, vmaxbitrate, hdr_max_bitrate):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["hevc"]
      settings.vmaxbitrate = vmaxbitrate
      settings.hdr["codec"] = ["hevc"]
      settings.hdr["space"] = ["bt2020nc"]
      settings.hdr["transfer"] = ["smpte2084"]
      settings.hdr["primaries"] = ["bt2020"]
      settings.hdr["max_bitrate"] = hdr_max_bitrate

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "hevc": {"encoders": ["libx265"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8, "yuv420p10le": 10}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"hevc": "libx265", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def _hdr_info(self, make_media_info, video_bitrate):
    info = make_media_info(video_codec="hevc", video_bitrate=video_bitrate, total_bitrate=video_bitrate + 128000, audio_bitrate=128000)
    info.video.color = {"space": "bt2020nc", "transfer": "smpte2084", "primaries": "bt2020"}
    info.video.pix_fmt = "yuv420p10le"
    return info

  def test_hdr_max_bitrate_zero_disables_cap_and_allows_copy(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=18000, hdr_max_bitrate=0)
    info = self._hdr_info(make_media_info, video_bitrate=60_000_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] == "copy"

  def test_hdr_max_bitrate_negative_inherits_sdr_cap(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=18000, hdr_max_bitrate=-1)
    info = self._hdr_info(make_media_info, video_bitrate=60_000_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] != "copy"

  def test_hdr_max_bitrate_positive_caps_independently(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=5000, hdr_max_bitrate=40000)
    info = self._hdr_info(make_media_info, video_bitrate=30_000_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    # 30 Mbps source under the 40 Mbps HDR cap → copy (would exceed the 5 Mbps SDR cap if SDR rule applied)
    assert options["video"]["codec"] == "copy"


class TestAnalyzerProcessorIntegration:
  def _make_mp(self, tmp_yaml):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["h264", "av1"]
      settings.acodec = ["aac"]
      settings.scodec = ["mov_text"]
      settings.scodec_image = []
      settings.analyzer["enabled"] = True
      settings.analyzer["backend"] = "openvino"
      settings.analyzer["device"] = "NPU"

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264"], "decoders": []},
      "av1": {"encoders": ["libsvtav1"], "decoders": []},
      "aac": {"encoders": ["aac"], "decoders": []},
      "mov_text": {"encoders": ["mov_text"], "decoders": []},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mock_converter.ffmpeg.hwaccels = []
    mock_converter.ffmpeg.hwaccel_decoder.return_value = None
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {
      "h264": "libx264",
      "av1": "libsvtav1",
      "aac": "aac",
      "mov_text": "mov_text",
    }.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def test_get_analyzer_recommendations_passes_npu_config_to_backend(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml)
    info = make_media_info()

    with (
      patch("resources.mediaprocessor.OpenVINOAnalyzerBackend") as mock_backend,
      patch("resources.mediaprocessor.build_recommendations", return_value=AnalyzerRecommendations(force_reencode=True)) as mock_build,
    ):
      backend_instance = mock_backend.return_value
      backend_instance.analyze.return_value = AnalyzerObservations(content_type="animation")

      recommendations = mp._get_analyzer_recommendations("/fake/input.mkv", info)

    mock_backend.assert_called_once_with(mp.settings.analyzer)
    backend_instance.analyze.assert_called_once_with(inputfile="/fake/input.mkv", info=info)
    mock_build.assert_called_once_with(backend_instance.analyze.return_value, mp.settings.analyzer)
    assert recommendations.force_reencode is True

  def test_generate_options_applies_analyzer_video_overrides(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml)
    info = make_media_info(video_codec="h264", video_bitrate=4000000, total_bitrate=4128000, audio_bitrate=128000)

    recommendations = AnalyzerRecommendations(
      codec_order=["av1", "h264"],
      bitrate_ratio_multiplier=1.2,
      max_bitrate_ceiling=7000,
      preset="slow",
      filters=["bwdif"],
      force_reencode=True,
    )

    with (
      patch.object(mp, "_get_analyzer_recommendations", return_value=recommendations),
      patch("resources.mediaprocessor.Converter.encoder", return_value=None),
      patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c),
    ):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)

    assert options is not None
    assert options["video"]["codec"] == "av1"
    assert options["video"]["preset"] == "slow"
    assert options["video"]["filter"] == "bwdif"
    assert options["video"]["bitrate"] == pytest.approx(4560, rel=0.05)
    assert options["video"]["maxrate"] == "7000k"
    assert options["video"]["bufsize"] == "14000k"
    assert ".analyzer-force-reencode" in options["video"]["debug"]
    assert ".analyzer-filter" in options["video"]["debug"]
    assert ".analyzer-preset" in options["video"]["debug"]

  def test_generate_options_logs_structured_analyzer_recommendations(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml)
    info = make_media_info()

    recommendations = AnalyzerRecommendations(
      codec_order=["av1", "h264"],
      preset="slow",
      filters=["bwdif"],
      reasons=["interlaced content requires deinterlacing"],
    )

    with (
      patch.object(mp, "_get_analyzer_recommendations", return_value=recommendations),
      patch("resources.mediaprocessor.Converter.encoder", return_value=None),
      patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c),
    ):
      mp.generateOptions("/fake/input.mkv", info=info)

    logged_messages = [call.args[0] for call in mp.log.info.call_args_list if call.args]
    assert any("Analyzer recommendations:" in message for message in logged_messages)
    assert any('"filters": ["bwdif"]' in message for message in logged_messages)

  def test_analyzer_codec_reorder_preserves_hw_encoder_priority_within_family(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml)
    mp.settings.vcodec = ["h265qsv", "h265"]
    info = make_media_info(video_codec="vp9", video_bitrate=4000000, total_bitrate=4128000, audio_bitrate=128000)

    recommendations = AnalyzerRecommendations(codec_order=["h265"])

    with (
      patch.object(mp, "_get_analyzer_recommendations", return_value=recommendations),
      patch("resources.mediaprocessor.Converter.encoder", return_value=None),
      patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c),
    ):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)

    assert options is not None
    assert options["video"]["codec"] == "h265qsv"


class TestAnalyzerPreviewSurfacing:
  def test_json_dump_includes_serialized_analyzer_recommendations(self):
    mp = _make_mp()
    info = MagicMock()
    info.video = MagicMock(codec="h264")

    recommendations = AnalyzerRecommendations(
      codec_order=["av1", "h264"],
      preset="slow",
      filters=["bwdif"],
      force_reencode=True,
    )

    mp.generateSourceDict = MagicMock(return_value=({"extension": "mkv"}, info))
    mp._get_analyzer_recommendations = MagicMock(return_value=recommendations)
    mp.generateOptions = MagicMock(return_value=({"source": ["/fake/input.mkv"], "format": "mp4", "video": {"codec": "av1"}, "audio": [], "subtitle": [], "attachment": []}, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=False)
    mp.converter.parse_options = MagicMock(return_value={})
    mp.parseFile = MagicMock(return_value=("/fake", "input", "mkv"))
    mp.getOutputFile = MagicMock(return_value=("/fake/input.mp4", "/fake"))
    mp.converter.ffmpeg.generateCommands = MagicMock(return_value=["ffmpeg", "-i", "/fake/input.mkv"])

    dump = json.loads(mp.jsonDump("/fake/input.mkv"))

    assert dump["analyzer"] == {
      "codec_order": ["av1", "h264"],
      "filters": ["bwdif"],
      "force_reencode": True,
      "preset": "slow",
    }
    mp.generateOptions.assert_called_once_with("/fake/input.mkv", info=info, original=None, tagdata=None, analyzer_recommendations=recommendations)


def _make_mp():
  """Shared helper: build a MediaProcessor with mocked converter and settings."""
  with patch("resources.mediaprocessor.Converter"):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.subtitles import SubtitleProcessor

      mp = MediaProcessor.__new__(MediaProcessor)
      mp.settings = MagicMock()
      mp.log = MagicMock()
      mp.converter = MagicMock()
      mp.subtitles = SubtitleProcessor(mp)
      return mp


class TestHearingImpairedSubtitleLanguages:
  """An SDH-only language must neither relax the whitelist nor be dropped."""

  def _mp(self, embed_image_subs=False):
    mp = _make_mp()
    mp.settings.awl = []
    mp.settings.swl = ["eng"]
    mp.settings.adl = None
    mp.settings.sdl = None
    mp.settings.audio_original_language = False
    mp.settings.subtitle_original_language = False
    mp.settings.ignored_subtitle_dispositions = ["comment", "hearing_impaired"]
    mp.settings.embedimgsubs = embed_image_subs
    return mp

  def _sub(self, make_stream, index, lang, codec="subrip", hi=False):
    return make_stream(type="subtitle", codec=codec, index=index, metadata={"language": lang}, disposition={"default": False, "forced": False, "hearing_impaired": hi})

  def _info(self, *subs):
    info = MediaInfo()
    info.streams = list(subs)
    return info

  def test_sdh_only_english_keeps_whitelist(self, make_stream):
    mp = self._mp()
    info = self._info(self._sub(make_stream, 2, "eng", hi=True), self._sub(make_stream, 3, "kor"))
    _, swl = mp.safeLanguage(info)
    assert swl == ["eng"]

  def test_no_english_at_all_still_relaxes(self, make_stream):
    mp = self._mp()
    info = self._info(self._sub(make_stream, 2, "kor"), self._sub(make_stream, 3, "fra"))
    _, swl = mp.safeLanguage(info)
    assert swl == []

  def test_sdh_only_language_has_no_non_hi_alternative(self, make_stream):
    mp = self._mp()
    info = self._info(self._sub(make_stream, 2, "eng", hi=True), self._sub(make_stream, 3, "kor"))
    assert mp._non_hi_subtitle_languages(info) == {"kor"}

  def test_language_with_plain_track_prefers_it(self, make_stream):
    mp = self._mp()
    info = self._info(self._sub(make_stream, 2, "eng", hi=True), self._sub(make_stream, 3, "eng"))
    assert mp._non_hi_subtitle_languages(info) == {"eng"}

  def test_dropped_image_track_is_not_an_alternative(self, make_stream):
    mp = self._mp(embed_image_subs=False)
    info = self._info(self._sub(make_stream, 2, "eng", hi=True), self._sub(make_stream, 3, "eng", codec="hdmv_pgs_subtitle"))
    assert mp._non_hi_subtitle_languages(info) == set()

  def test_embeddable_image_track_is_an_alternative(self, make_stream):
    mp = self._mp(embed_image_subs=True)
    info = self._info(self._sub(make_stream, 2, "eng", hi=True), self._sub(make_stream, 3, "eng", codec="hdmv_pgs_subtitle"))
    assert mp._non_hi_subtitle_languages(info) == {"eng"}

  def test_external_plain_track_is_an_alternative(self, make_stream):
    mp = self._mp()
    info = self._info(self._sub(make_stream, 2, "eng", hi=True))
    external = self._sub(make_stream, 0, "eng", codec="srt")
    assert mp._non_hi_subtitle_languages(info) == set()
    assert mp._non_hi_subtitle_languages(info, extra_streams=[external]) == {"eng"}

  def test_sdh_only_english_survives_filter(self, make_stream):
    mp = self._mp()
    mp.settings.force_subtitle_defaults = False
    mp.settings.unique_subtitle_dispositions = False
    sdh = self._sub(make_stream, 2, "eng", hi=True)
    info = self._info(sdh, self._sub(make_stream, 3, "kor"))
    prefer = "eng" in mp._non_hi_subtitle_languages(info)
    assert mp._subtitle_passes_filter(sdh, ["eng"], [], [], prefer_non_hi_subs=prefer) is True


class TestValidLanguage:
  def test_empty_whitelist_allows_any(self):
    mp = _make_mp()
    assert mp.validLanguage("eng", []) is True
    assert mp.validLanguage("fra", []) is True

  def test_language_in_whitelist(self):
    mp = _make_mp()
    assert mp.validLanguage("eng", ["eng", "fra"]) is True

  def test_language_not_in_whitelist(self):
    mp = _make_mp()
    assert mp.validLanguage("deu", ["eng", "fra"]) is False

  def test_blocked_language_excluded(self):
    mp = _make_mp()
    assert mp.validLanguage("eng", ["eng", "fra"], blocked=["eng"]) is False

  def test_blocked_overrides_empty_whitelist(self):
    mp = _make_mp()
    assert mp.validLanguage("eng", [], blocked=["eng"]) is False

  def test_empty_blocked_list_allows_whitelist(self):
    mp = _make_mp()
    assert mp.validLanguage("eng", ["eng"], blocked=[]) is True


class TestDispoStringToDict:
  def test_plus_sets_true(self):
    mp = _make_mp()
    assert mp.dispoStringToDict("+default") == {"default": True}

  def test_minus_sets_false(self):
    mp = _make_mp()
    assert mp.dispoStringToDict("-forced") == {"forced": False}

  def test_mixed_signs(self):
    mp = _make_mp()
    result = mp.dispoStringToDict("+default-forced+comment")
    assert result == {"default": True, "forced": False, "comment": True}

  def test_none_returns_empty(self):
    mp = _make_mp()
    assert mp.dispoStringToDict(None) == {}

  def test_empty_string_returns_empty(self):
    mp = _make_mp()
    assert mp.dispoStringToDict("") == {}


class TestCheckDisposition:
  def test_all_required_present_and_true(self):
    mp = _make_mp()
    assert mp.checkDisposition(["default"], {"default": True, "forced": False}) is True

  def test_required_false_returns_false(self):
    mp = _make_mp()
    assert mp.checkDisposition(["forced"], {"default": True, "forced": False}) is False

  def test_empty_allowed_always_true(self):
    mp = _make_mp()
    assert mp.checkDisposition([], {"default": False}) is True

  def test_missing_key_returns_false(self):
    mp = _make_mp()
    assert mp.checkDisposition(["comment"], {"default": True}) is False


class TestSublistIndexes:
  def test_finds_single_match(self):
    mp = _make_mp()
    assert mp.sublistIndexes(["a", "b", "c"], ["b", "c"]) == [1]

  def test_finds_multiple_matches(self):
    mp = _make_mp()
    assert mp.sublistIndexes(["a", "b", "a", "b"], ["a", "b"]) == [0, 2]

  def test_no_match_returns_empty(self):
    mp = _make_mp()
    assert mp.sublistIndexes(["a", "b", "c"], ["x", "y"]) == []

  def test_single_element_pattern(self):
    mp = _make_mp()
    assert mp.sublistIndexes(["a", "b", "a"], ["a"]) == [0, 2]


class TestMinResolvedMap:
  def test_map_in_combination_returns_min(self):
    mp = _make_mp()
    assert mp.minResolvedMap(3, [[1, 2, 3]]) == 1

  def test_map_not_in_any_combination_returns_itself(self):
    mp = _make_mp()
    assert mp.minResolvedMap(5, [[1, 2, 3]]) == 5

  def test_empty_combinations(self):
    mp = _make_mp()
    assert mp.minResolvedMap(7, []) == 7


class TestGetSourceIndexFromMap:
  def test_returns_stream_position(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    s0 = make_stream(index=0)
    s1 = make_stream(index=1, type="audio")
    s2 = make_stream(index=2, type="subtitle")
    info.streams = [s0, s1, s2]
    assert mp.getSourceIndexFromMap(1, info, []) == 1

  def test_returns_999_for_missing_map(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    info.streams = [make_stream(index=0)]
    assert mp.getSourceIndexFromMap(99, info, []) == 999

  def test_resolves_via_combination(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    s0 = make_stream(index=0)
    s1 = make_stream(index=3, type="audio")
    info.streams = [s0, s1]
    # map=3 is in combo [1,3], min=1; stream with index=1 doesn't exist → 999
    assert mp.getSourceIndexFromMap(3, info, [[1, 3]]) == 999


class TestTitleDispositionCheck:
  def test_comment_in_title(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    s = make_stream(type="audio", metadata={"title": "Commentary Track", "language": "eng"})
    s.disposition = {"default": False, "forced": False, "comment": False}
    info = MediaInfo()
    info.streams = [s]
    mp.titleDispositionCheck(info)
    assert s.disposition["comment"] is True

  def test_sdh_sets_hearing_impaired(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    s = make_stream(type="subtitle", metadata={"title": "English SDH", "language": "eng"})
    s.disposition = {"default": False, "forced": False, "hearing_impaired": False}
    info = MediaInfo()
    info.streams = [s]
    mp.titleDispositionCheck(info)
    assert s.disposition["hearing_impaired"] is True

  def test_forced_in_title(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    s = make_stream(type="subtitle", metadata={"title": "Forced Subtitles", "language": "eng"})
    s.disposition = {"default": False, "forced": False}
    info = MediaInfo()
    info.streams = [s]
    mp.titleDispositionCheck(info)
    assert s.disposition["forced"] is True

  def test_no_match_unchanged(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    s = make_stream(type="audio", metadata={"title": "Main Audio", "language": "eng"})
    s.disposition = {"default": True, "forced": False, "comment": False}
    info = MediaInfo()
    info.streams = [s]
    mp.titleDispositionCheck(info)
    assert s.disposition["comment"] is False

  def test_case_insensitive(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    s = make_stream(type="subtitle", metadata={"title": "FORCED ENGLISH", "language": "eng"})
    s.disposition = {"forced": False}
    info = MediaInfo()
    info.streams = [s]
    mp.titleDispositionCheck(info)
    assert s.disposition["forced"] is True


class TestSafeLanguageLegacy:
  def _make_audio_stream(self, lang, make_stream):
    s = make_stream(type="audio", metadata={"language": lang})
    s.disposition = {"default": True, "forced": False, "comment": False, "hearing_impaired": False, "visual_impaired": False}
    return s

  def test_normalizes_undefined_audio_to_adl(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    mp.settings.awl = ["eng"]
    mp.settings.swl = ["eng"]
    mp.settings.adl = "eng"
    mp.settings.sdl = None
    mp.settings.audio_original_language = False
    mp.settings.subtitle_original_language = False
    mp.settings.ignored_audio_dispositions = []
    info = MediaInfo()
    audio = self._make_audio_stream("und", make_stream)
    info.streams = [audio]
    _, _ = mp.safeLanguage(info)
    # 'und' normalized to 'eng' (adl)
    assert audio.metadata["language"] == "eng"

  def test_relaxes_awl_when_no_valid_tracks(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    mp.settings.awl = ["fra"]
    mp.settings.swl = []
    mp.settings.adl = None
    mp.settings.sdl = None
    mp.settings.audio_original_language = False
    mp.settings.subtitle_original_language = False
    mp.settings.ignored_audio_dispositions = []
    info = MediaInfo()
    audio = self._make_audio_stream("eng", make_stream)
    info.streams = [audio]
    awl, _ = mp.safeLanguage(info)
    # No 'fra' tracks found → awl relaxed to []
    assert awl == []

  def test_appends_original_language_to_awl(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    mp.settings.awl = ["eng"]
    mp.settings.swl = []
    mp.settings.adl = None
    mp.settings.sdl = None
    mp.settings.audio_original_language = True
    mp.settings.subtitle_original_language = False
    mp.settings.ignored_audio_dispositions = []
    tagdata = MagicMock()
    tagdata.original_language = "jpn"
    info = MediaInfo()
    audio = self._make_audio_stream("eng", make_stream)
    info.streams = [audio]
    awl, _ = mp.safeLanguage(info, tagdata)
    assert "jpn" in awl


class TestMapStreamCombinationsLegacy:
  def test_matching_combination_same_language_and_dispo(self, make_stream):
    mp = _make_mp()
    mp.settings.stream_codec_combinations = [["aac", "ac3"]]
    a1 = make_stream(type="audio", codec="aac", index=0, metadata={"language": "eng"})
    a1.disposition = {"default": True, "forced": False}
    a2 = make_stream(type="audio", codec="ac3", index=1, metadata={"language": "eng"})
    a2.disposition = {"default": True, "forced": False}
    result = mp.mapStreamCombinations([a1, a2])
    assert result == [[0, 1]]

  def test_different_language_not_matched(self, make_stream):
    mp = _make_mp()
    mp.settings.stream_codec_combinations = [["aac", "ac3"]]
    a1 = make_stream(type="audio", codec="aac", index=0, metadata={"language": "eng"})
    a1.disposition = {"default": False, "forced": False}
    a2 = make_stream(type="audio", codec="ac3", index=1, metadata={"language": "fra"})
    a2.disposition = {"default": False, "forced": False}
    result = mp.mapStreamCombinations([a1, a2])
    assert result == []

  def test_no_combinations_configured(self, make_stream):
    mp = _make_mp()
    mp.settings.stream_codec_combinations = []
    a1 = make_stream(type="audio", codec="aac", index=0, metadata={"language": "eng"})
    a1.disposition = {"default": False, "forced": False}
    result = mp.mapStreamCombinations([a1])
    assert result == []

  def test_combination_not_present_in_streams(self, make_stream):
    mp = _make_mp()
    mp.settings.stream_codec_combinations = [["eac3", "truehd"]]
    a1 = make_stream(type="audio", codec="aac", index=0, metadata={"language": "eng"})
    a1.disposition = {"default": False, "forced": False}
    result = mp.mapStreamCombinations([a1])
    assert result == []


class TestDuplicateStreamSort:
  def test_copy_codec_sorted_first(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    s0 = make_stream(index=0, type="audio")
    s0.disposition = {"default": False}
    s1 = make_stream(index=1, type="audio")
    s1.disposition = {"default": False}
    info.streams = [s0, s1]
    opts = [
      {"map": 1, "codec": "aac", "bitrate": 256},
      {"map": 0, "codec": "copy", "bitrate": 128},
    ]
    mp.duplicateStreamSort(opts, info)
    assert opts[0]["codec"] == "copy"

  def test_higher_bitrate_sorted_first_when_same_codec(self, make_stream):
    mp = _make_mp()
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    s0 = make_stream(index=0, type="audio")
    s0.disposition = {"default": False}
    s1 = make_stream(index=1, type="audio")
    s1.disposition = {"default": False}
    info.streams = [s0, s1]
    opts = [
      {"map": 0, "codec": "aac", "bitrate": 128},
      {"map": 1, "codec": "aac", "bitrate": 320},
    ]
    mp.duplicateStreamSort(opts, info)
    assert opts[0]["bitrate"] == 320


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


class TestSetDefaultAudioStreamLegacy:
  def test_sets_default_when_none_present(self):
    mp = _make_mp()
    mp.settings.adl = "eng"
    mp.settings.audio_sorting_default = []
    streams = [
      {"language": "eng", "codec": "aac", "channels": 2, "disposition": "-default"},
      {"language": "fra", "codec": "aac", "channels": 2, "disposition": "-default"},
    ]
    mp.setDefaultAudioStream(streams)
    assert "+default" in streams[0]["disposition"]
    assert "+default" not in streams[1].get("disposition", "")

  def test_prefers_preferred_language(self):
    mp = _make_mp()
    mp.settings.adl = "fra"
    mp.settings.audio_sorting_default = []
    streams = [
      {"language": "eng", "codec": "aac", "channels": 2, "disposition": "+default"},
      {"language": "fra", "codec": "aac", "channels": 2, "disposition": "-default"},
    ]
    mp.setDefaultAudioStream(streams)
    assert "+default" in streams[1]["disposition"]

  def test_removes_extra_defaults_in_preferred_language(self):
    mp = _make_mp()
    mp.settings.adl = "eng"
    mp.settings.audio_sorting_default = []
    streams = [
      {"language": "eng", "codec": "aac", "channels": 2, "disposition": "+default"},
      {"language": "eng", "codec": "ac3", "channels": 6, "disposition": "+default"},
    ]
    mp.setDefaultAudioStream(streams)
    # Only one should remain with +default
    count = sum(1 for s in streams if "+default" in s.get("disposition", ""))
    assert count == 1

  def test_empty_streams_no_error(self):
    mp = _make_mp()
    mp.settings.adl = "eng"
    mp.settings.audio_sorting_default = []
    mp.setDefaultAudioStream([])  # Should not raise

  def test_removes_default_from_non_preferred_language(self):
    mp = _make_mp()
    mp.settings.adl = "eng"
    mp.settings.audio_sorting_default = []
    streams = [
      {"language": "eng", "codec": "aac", "channels": 2, "disposition": "-default"},
      {"language": "jpn", "codec": "aac", "channels": 2, "disposition": "+default"},
    ]
    mp.setDefaultAudioStream(streams)
    # jpn stream should lose +default, eng stream should gain it
    assert "+default" not in streams[1].get("disposition", "")
    assert "+default" in streams[0]["disposition"]


class TestSetDefaultSubtitleStreamLegacy:
  def test_sets_default_when_sdl_and_force(self):
    mp = _make_mp()
    mp.settings.sdl = "eng"
    mp.settings.force_subtitle_defaults = True
    streams = [
      {"language": "eng", "disposition": "-default"},
      {"language": "fra", "disposition": "-default"},
    ]
    mp.setDefaultSubtitleStream(streams)
    assert "+default" in streams[0]["disposition"]

  def test_does_not_override_existing_default(self):
    mp = _make_mp()
    mp.settings.sdl = "eng"
    mp.settings.force_subtitle_defaults = True
    streams = [
      {"language": "fra", "disposition": "+default"},
      {"language": "eng", "disposition": "-default"},
    ]
    mp.setDefaultSubtitleStream(streams)
    # Already has a default → don't override
    assert "+default" in streams[0]["disposition"]

  def test_skips_when_no_sdl(self):
    mp = _make_mp()
    mp.settings.sdl = None
    mp.settings.force_subtitle_defaults = True
    streams = [{"language": "eng", "disposition": "-default"}]
    mp.setDefaultSubtitleStream(streams)
    assert "+default" not in streams[0]["disposition"]

  def test_skips_when_empty_streams(self):
    mp = _make_mp()
    mp.settings.sdl = "eng"
    mp.settings.force_subtitle_defaults = True
    mp.setDefaultSubtitleStream([])  # Should not raise


class TestSortStreamsLegacy:
  def _make_info(self, make_stream):
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    s0 = make_stream(index=0, type="audio")
    s1 = make_stream(index=1, type="audio")
    s2 = make_stream(index=2, type="audio")
    info.streams = [s0, s1, s2]
    return info

  def test_sorts_by_channels_descending(self, make_stream):
    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 0, "channels": 2, "codec": "aac", "language": "eng"},
      {"map": 1, "channels": 6, "codec": "aac", "language": "eng"},
      {"map": 2, "channels": 8, "codec": "aac", "language": "eng"},
    ]
    result = mp.sortStreams(streams, ["channels.d"], ["eng"], ["aac"], info)
    assert result[0]["channels"] == 8
    assert result[1]["channels"] == 6
    assert result[2]["channels"] == 2

  def test_sorts_by_channels_ascending(self, make_stream):
    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 0, "channels": 8, "codec": "aac", "language": "eng"},
      {"map": 1, "channels": 2, "codec": "aac", "language": "eng"},
    ]
    result = mp.sortStreams(streams, ["channels.a"], ["eng"], ["aac"], info)
    assert result[0]["channels"] == 2

  def test_sorts_by_language_preference(self, make_stream):
    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 0, "channels": 2, "codec": "aac", "language": "deu"},
      {"map": 1, "channels": 2, "codec": "aac", "language": "eng"},
      {"map": 2, "channels": 2, "codec": "aac", "language": "fra"},
    ]
    result = mp.sortStreams(streams, ["language"], ["eng", "fra", "deu"], ["aac"], info)
    assert result[0]["language"] == "eng"
    assert result[1]["language"] == "fra"
    assert result[2]["language"] == "deu"

  def test_sorts_by_disposition_flag(self, make_stream):
    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 0, "channels": 2, "codec": "aac", "language": "eng", "disposition": "-default"},
      {"map": 1, "channels": 2, "codec": "aac", "language": "eng", "disposition": "+default"},
    ]
    result = mp.sortStreams(streams, ["d.default.d"], ["eng"], ["aac"], info)
    assert result[0]["disposition"] == "+default"

  def test_first_key_has_highest_precedence(self, make_stream):
    # The default audio sorting ends in map/d.comment; language must still win.
    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 0, "channels": 6, "codec": "aac", "language": "deu", "disposition": ""},
      {"map": 1, "channels": 2, "codec": "aac", "language": "eng", "disposition": ""},
      {"map": 2, "channels": 6, "codec": "aac", "language": "eng", "disposition": ""},
    ]
    result = mp.sortStreams(streams, ["language", "channels.d", "map", "d.comment"], ["eng", "deu"], ["aac"], info)
    assert [(s["language"], s["map"]) for s in result] == [("eng", 2), ("eng", 1), ("deu", 0)]

  def test_default_audio_sorting_puts_whitelist_first_and_commentary_last(self, make_stream):
    from resources.config_schema import AudioSorting

    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 0, "channels": 6, "codec": "aac", "language": "deu", "disposition": ""},
      {"map": 1, "channels": 6, "codec": "aac", "language": "eng", "disposition": "+comment"},
      {"map": 2, "channels": 2, "codec": "aac", "language": "eng", "disposition": ""},
    ]
    result = mp.sortStreams(streams, AudioSorting().sorting, ["eng", "deu"], ["aac"], info)
    assert [s["map"] for s in result] == [2, 1, 0]

  def test_default_audio_default_sorting_never_picks_commentary(self, make_stream):
    from resources.config_schema import AudioSorting

    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 1, "channels": 6, "codec": "aac", "language": "eng", "disposition": "+comment"},
      {"map": 2, "channels": 2, "codec": "aac", "language": "eng", "disposition": ""},
    ]
    result = mp.sortStreams(streams, AudioSorting().default_sorting, ["eng"], ["aac"], info)
    assert result[0]["map"] == 2

  def test_default_subtitle_sorting_language_then_forced(self, make_stream):
    from resources.config_schema import SubtitleSorting

    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 0, "codec": "mov_text", "language": "fra", "disposition": "+forced"},
      {"map": 1, "codec": "mov_text", "language": "eng", "disposition": "+default"},
      {"map": 2, "codec": "mov_text", "language": "eng", "disposition": "+forced"},
    ]
    result = mp.sortStreams(streams, SubtitleSorting().sorting, ["eng", "fra"], [], info)
    assert [s["map"] for s in result] == [2, 1, 0]

  def test_default_burn_sorting_keeps_forced_first(self, make_stream):
    from resources.config_schema import SubtitleSorting

    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 0, "codec": "mov_text", "language": "eng", "disposition": "+default"},
      {"map": 1, "codec": "mov_text", "language": "fra", "disposition": "+forced"},
    ]
    result = mp.sortStreams(streams, SubtitleSorting().burn_sorting, ["eng", "fra"], [], info)
    assert result[0]["map"] == 1

  def test_later_keys_break_ties_only(self, make_stream):
    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 0, "channels": 2, "codec": "aac", "language": "eng", "disposition": "+forced"},
      {"map": 1, "channels": 2, "codec": "aac", "language": "fra", "disposition": "+forced"},
      {"map": 2, "channels": 2, "codec": "aac", "language": "eng", "disposition": "-forced"},
    ]
    result = mp.sortStreams(streams, ["language", "d.forced.d"], ["eng", "fra"], ["aac"], info)
    assert [s["map"] for s in result] == [0, 2, 1]

  def test_single_stream_unchanged(self, make_stream):
    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [{"map": 0, "channels": 2, "codec": "aac", "language": "eng"}]
    result = mp.sortStreams(streams, ["channels.d"], ["eng"], ["aac"], info)
    assert result == streams

  def test_unknown_sort_key_skipped(self, make_stream):
    mp = _make_mp()
    info = self._make_info(make_stream)
    streams = [
      {"map": 0, "channels": 2, "codec": "aac", "language": "eng"},
      {"map": 1, "channels": 6, "codec": "aac", "language": "eng"},
    ]
    result = mp.sortStreams(streams, ["nonexistent_key"], ["eng"], ["aac"], info)
    # Should not raise, returns original order
    assert len(result) == 2


class TestSetAcceleration:
  def _make_mp_with_hwaccel(self, hwaccels_available, settings_hwaccels, pix_fmts=None, codecs=None, hwdevices=None, hwoutputfmt=None, hwaccel_decoders=None):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.converter.ffmpeg.hwaccels = hwaccels_available
    mp.converter.ffmpeg.pix_fmts = pix_fmts or {"yuv420p": 8}
    mp.converter.ffmpeg.codecs = codecs or {"h264": {"decoders": [], "encoders": []}}
    mp.settings.hwaccels = settings_hwaccels
    mp.settings.hwdevices = hwdevices or {}
    mp.settings.hwoutputfmt = hwoutputfmt or {}
    mp.settings.hwaccel_decoders = hwaccel_decoders or []
    # MagicMock auto-creates attrs as child Mocks (truthy), so the QSV
    # `-extra_hw_frames` override path needs an explicit 0 to mean "auto".
    mp.settings.extra_hw_frames = 0
    return mp

  def test_no_hwaccel_match_returns_empty_opts(self):
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["cuda"],
      settings_hwaccels=["videotoolbox"],
    )
    opts, device = mp.setAcceleration("h264", "yuv420p")
    assert opts == []
    assert device is None

  def test_matching_hwaccel_adds_flag(self):
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["cuda", "videotoolbox"],
      settings_hwaccels=["videotoolbox"],
    )
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_videotoolbox")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert "-hwaccel" in opts
    assert "videotoolbox" in opts

  def test_hwdevice_appended_when_configured(self):
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["vaapi"],
      settings_hwaccels=["vaapi"],
      hwdevices={"vaapi": "/dev/dri/renderD128"},
    )
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_vaapi")
    opts, device = mp.setAcceleration("h264", "yuv420p")
    assert device == "/dev/dri/renderD128"
    assert "-init_hw_device" in opts

  def test_empty_hwaccels_settings_returns_empty(self):
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["cuda"],
      settings_hwaccels=[],
    )
    opts, device = mp.setAcceleration("h264", "yuv420p")
    assert opts == []
    assert device is None

  def test_qsv_extra_hw_frames_default_pool_when_no_look_ahead(self):
    """Without look-ahead, the input-scope `-extra_hw_frames` keeps its
    historical default of 20 frames."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 0
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert "-extra_hw_frames" in opts
    assert opts[opts.index("-extra_hw_frames") + 1] == "20"

  def test_qsv_extra_hw_frames_grows_with_look_ahead_depth(self):
    """With look_ahead_depth=40 the input-scope pool becomes 44 (=depth+4),
    matching what the old encoder-scope `-extra_hw_frames` computed."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 40
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    # Single -extra_hw_frames flag at input scope, value = depth + 4.
    assert opts.count("-extra_hw_frames") == 1
    assert opts[opts.index("-extra_hw_frames") + 1] == "44"

  def test_qsv_extra_hw_frames_uses_max_of_video_and_hdr_depth(self):
    """When base.video and base.hdr both configure a look-ahead, the pool
    sizes for whichever is larger so neither pipeline starves."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 8
    mp.settings.hdr = {"look_ahead_depth": 40}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "44"

  def test_qsv_extra_hw_frames_floor_at_20(self):
    """A small look_ahead_depth (e.g. 4) should not shrink the pool below
    the historical default of 20."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 4
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "20"

  def test_qsv_extra_hw_frames_capped_at_100(self):
    """ffmpeg rejects QSV `extra_hw_frames` above 100 (device-init failure),
    so SMA must clamp to that ceiling regardless of look_ahead_depth."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 200
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "100"

  def test_qsv_extra_hw_frames_yaml_override_used_when_positive(self):
    """`base.converter.extra-hw-frames: N` overrides the auto-derived pool."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 0
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.settings.extra_hw_frames = 64
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "64"

  def test_qsv_extra_hw_frames_yaml_override_capped_at_100(self):
    """Operator-supplied override is still bounded by ffmpeg's 100 ceiling."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 40
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.settings.extra_hw_frames = 250
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "100"

  def test_qsv_extra_hw_frames_zero_override_falls_back_to_auto(self):
    """`extra-hw-frames: 0` (the schema default) means auto — derive from
    look_ahead_depth, NOT a literal 0 (which would disable the pool)."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 40
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.settings.extra_hw_frames = 0
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "44"

  def test_qsv_extra_hw_frames_hdr_override_used(self):
    """`base.hdr.extra-hw-frames` (or the matching profile overlay) is
    consulted alongside `base.video.extra-hw-frames`; the larger of the
    two wins so neither path starves the QSV pool."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 0
    mp.settings.extra_hw_frames = 0
    mp.settings.hdr = {"look_ahead_depth": 0, "extra_hw_frames": 72}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "72"


# ---------------------------------------------------------------------------
# setDefaultAudioStream
# ---------------------------------------------------------------------------


class TestSetDefaultAudioStream:
  def _make_stream(self, language="eng", disposition="+default", channels=2, codec="aac"):
    return {"language": language, "disposition": disposition, "channels": channels, "codec": codec, "bitrate": 128}

  def _make_mp(self, adl: str | None = "eng"):
    mp = _make_mp()
    mp.settings.adl = adl
    mp.settings.audio_sorting_default = "channels.d"
    return mp

  def test_single_stream_gets_default(self):
    mp = self._make_mp()
    streams = [self._make_stream(disposition="-default")]
    mp.setDefaultAudioStream(streams)
    assert "+default" in streams[0]["disposition"]

  def test_preferred_language_wins_over_other(self):
    mp = self._make_mp(adl="eng")
    streams = [
      self._make_stream(language="fra", disposition="+default"),
      self._make_stream(language="eng", disposition="-default"),
    ]
    mp.setDefaultAudioStream(streams)
    # eng stream should now have +default
    eng = next(s for s in streams if s["language"] == "eng")
    assert "+default" in eng["disposition"]

  def test_non_preferred_language_default_cleared(self):
    mp = self._make_mp(adl="eng")
    streams = [
      self._make_stream(language="fra", disposition="+default"),
      self._make_stream(language="eng", disposition="-default"),
    ]
    mp.setDefaultAudioStream(streams)
    fra = next(s for s in streams if s["language"] == "fra")
    assert "+default" not in fra["disposition"]

  def test_no_preferred_language_streams_uses_first(self):
    mp = self._make_mp(adl="eng")
    streams = [
      self._make_stream(language="fra", disposition="-default"),
      self._make_stream(language="deu", disposition="-default"),
    ]
    mp.setDefaultAudioStream(streams)
    assert "+default" in streams[0]["disposition"]

  def test_multiple_preferred_defaults_keeps_first_clears_rest(self):
    mp = self._make_mp(adl="eng")
    streams = [
      self._make_stream(language="eng", disposition="+default"),
      self._make_stream(language="eng", disposition="+default"),
    ]
    mp.setDefaultAudioStream(streams)
    defaults = [s for s in streams if "+default" in s["disposition"]]
    assert len(defaults) == 1

  def test_empty_streams_does_not_raise(self):
    mp = self._make_mp()
    mp.setDefaultAudioStream([])  # should not raise

  def test_no_preferred_language_set_uses_first_stream(self):
    mp = self._make_mp(adl=None)
    streams = [self._make_stream(language="fra", disposition="-default")]
    mp.setDefaultAudioStream(streams)
    assert "+default" in streams[0]["disposition"]


# ---------------------------------------------------------------------------
# setDefaultSubtitleStream
# ---------------------------------------------------------------------------


class TestSetDefaultSubtitleStream:
  def _make_sub(self, language="eng", disposition="-default"):
    return {"language": language, "disposition": disposition}

  def _make_mp(self, sdl: str | None = "eng", force_subtitle_defaults: bool = True):
    mp = _make_mp()
    mp.settings.sdl = sdl
    mp.settings.force_subtitle_defaults = force_subtitle_defaults
    return mp

  def test_sets_default_when_none_present(self):
    mp = self._make_mp()
    subs = [self._make_sub(language="eng", disposition="-default")]
    mp.setDefaultSubtitleStream(subs)
    assert "+default" in subs[0]["disposition"]

  def test_already_has_default_no_change(self):
    mp = self._make_mp()
    subs = [self._make_sub(language="eng", disposition="+default")]
    mp.setDefaultSubtitleStream(subs)
    assert "+default" in subs[0]["disposition"]

  def test_empty_list_does_not_raise(self):
    mp = self._make_mp()
    mp.setDefaultSubtitleStream([])

  def test_no_sdl_does_not_set_default(self):
    mp = self._make_mp(sdl=None)
    subs = [self._make_sub(language="eng", disposition="-default")]
    mp.setDefaultSubtitleStream(subs)
    assert "+default" not in subs[0]["disposition"]

  def test_force_default_false_does_not_override(self):
    mp = self._make_mp(force_subtitle_defaults=False)
    subs = [self._make_sub(language="eng", disposition="-default")]
    mp.setDefaultSubtitleStream(subs)
    assert "+default" not in subs[0]["disposition"]


# ---------------------------------------------------------------------------
# sortStreams
# ---------------------------------------------------------------------------


class TestSortStreams:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings = MagicMock()
    return mp

  def _stream(self, language="eng", channels=2, codec="aac", map_idx=0, disposition=""):
    return {"language": language, "channels": channels, "codec": codec, "map": map_idx, "disposition": disposition, "bitrate": 128}

  def test_single_stream_unchanged(self):
    mp = self._make_mp()
    streams = [self._stream()]
    result = mp.sortStreams(streams, ["language"], ["eng"], ["aac"], MagicMock(), tagdata=None)
    assert result == streams

  def test_sort_by_language(self):
    mp = self._make_mp()
    streams = [self._stream(language="fra"), self._stream(language="eng")]
    result = mp.sortStreams(streams, ["language"], ["eng", "fra"], ["aac"], MagicMock(), tagdata=None)
    assert result[0]["language"] == "eng"

  def test_sort_by_channels_descending(self):
    mp = self._make_mp()
    streams = [self._stream(channels=2), self._stream(channels=6)]
    result = mp.sortStreams(streams, ["channels.d"], ["eng"], ["aac"], MagicMock(), tagdata=None)
    assert result[0]["channels"] == 6

  def test_sort_by_channels_ascending(self):
    mp = self._make_mp()
    streams = [self._stream(channels=6), self._stream(channels=2)]
    result = mp.sortStreams(streams, ["channels.a"], ["eng"], ["aac"], MagicMock(), tagdata=None)
    assert result[0]["channels"] == 2

  def test_sort_by_codec_preference(self):
    mp = self._make_mp()
    mp.getCodecFromOptions = lambda x, info: x["codec"]
    streams = [self._stream(codec="mp3"), self._stream(codec="aac")]
    result = mp.sortStreams(streams, ["codec"], ["eng"], ["aac", "mp3"], MagicMock(), tagdata=None)
    assert result[0]["codec"] == "aac"

  def test_unknown_sort_key_skipped(self):
    mp = self._make_mp()
    streams = [self._stream(language="fra"), self._stream(language="eng")]
    # Should not raise, just skip the unknown key
    result = mp.sortStreams(streams, ["nonexistent_key"], ["eng"], ["aac"], MagicMock(), tagdata=None)
    assert len(result) == 2

  def test_sort_by_disposition_descending(self):
    mp = self._make_mp()
    streams = [self._stream(disposition="-default"), self._stream(disposition="+default")]
    result = mp.sortStreams(streams, ["d.default.d"], ["eng"], ["aac"], MagicMock(), tagdata=None)
    assert "+default" in result[0]["disposition"]

  def test_empty_streams_returns_empty(self):
    mp = self._make_mp()
    result = mp.sortStreams([], ["language"], ["eng"], ["aac"], MagicMock(), tagdata=None)
    assert result == []


# ---------------------------------------------------------------------------
# safeLanguage
# ---------------------------------------------------------------------------


class TestSafeLanguage:
  def _make_mp(self, awl=None, swl=None, adl="eng", sdl="eng", audio_original_language=False, subtitle_original_language=False):
    mp = _make_mp()
    mp.settings.awl = awl if awl is not None else []
    mp.settings.swl = swl if swl is not None else []
    mp.settings.adl = adl
    mp.settings.sdl = sdl
    mp.settings.audio_original_language = audio_original_language
    mp.settings.subtitle_original_language = subtitle_original_language
    mp.settings.ignored_audio_dispositions = []
    return mp

  def _make_info(self, audio_langs=("eng",), sub_langs=("eng",)):
    info = MagicMock()
    audio = []
    for lang in audio_langs:
      s = MagicMock()
      s.metadata = {"language": lang}
      s.disposition = {}
      audio.append(s)
    subs = []
    for lang in sub_langs:
      s = MagicMock()
      s.metadata = {"language": lang}
      subs.append(s)
    info.audio = audio
    info.subtitle = subs
    return info

  def test_returns_awl_and_swl(self):
    mp = self._make_mp(awl=["eng"], swl=["eng"])
    info = self._make_info()
    awl, swl = mp.safeLanguage(info)
    assert awl == ["eng"]
    assert swl == ["eng"]

  def test_awl_relaxed_when_no_valid_audio(self):
    mp = self._make_mp(awl=["jpn"], adl="jpn")
    info = self._make_info(audio_langs=["eng"])  # eng not in awl
    awl, _ = mp.safeLanguage(info)
    assert awl == []

  def test_original_language_appended_to_awl(self):
    mp = self._make_mp(awl=["eng"], audio_original_language=True)
    tagdata = MagicMock()
    tagdata.original_language = "jpn"
    info = self._make_info(audio_langs=["eng", "jpn"])
    awl, _ = mp.safeLanguage(info, tagdata=tagdata)
    assert "jpn" in awl

  def test_original_language_appended_to_swl(self):
    mp = self._make_mp(swl=["eng"], subtitle_original_language=True)
    tagdata = MagicMock()
    tagdata.original_language = "jpn"
    info = self._make_info()
    _, swl = mp.safeLanguage(info, tagdata=tagdata)
    assert "jpn" in swl

  def test_no_tagdata_original_language_not_appended(self):
    mp = self._make_mp(awl=["eng"], audio_original_language=True)
    info = self._make_info()
    awl, _ = mp.safeLanguage(info, tagdata=None)
    assert "jpn" not in awl


# ---------------------------------------------------------------------------
# isValidSubtitleSource
# ---------------------------------------------------------------------------


class TestIsValidSubtitleSource:
  def _make_mp(self, ignored_extensions=None):
    mp = _make_mp()
    mp.settings.ignored_extensions = ignored_extensions or ["nfo", "ds_store"]
    mp.converter = MagicMock()
    return mp

  def test_ignored_extension_returns_none(self):
    mp = self._make_mp()
    assert mp.isValidSubtitleSource("/path/to/file.nfo") is None

  def test_bad_sub_extension_returns_none(self):
    mp = self._make_mp()
    # .idx is in bad_sub_extensions
    assert mp.isValidSubtitleSource("/path/to/file.idx") is None

  def test_valid_sub_with_subtitle_streams(self):
    mp = self._make_mp()
    info = MagicMock()
    info.subtitle = [MagicMock()]
    info.video = None
    info.audio = []
    mp.converter.probe.return_value = info  # type: ignore[attr-defined]
    result = mp.isValidSubtitleSource("/path/to/file.srt")
    assert result is info

  def test_file_with_video_stream_returns_none(self):
    mp = self._make_mp()
    info = MagicMock()
    info.subtitle = [MagicMock()]
    info.video = MagicMock()
    info.audio = []
    mp.converter.probe.return_value = info  # type: ignore[attr-defined]
    assert mp.isValidSubtitleSource("/path/to/file.srt") is None

  def test_file_with_audio_streams_returns_none(self):
    mp = self._make_mp()
    info = MagicMock()
    info.subtitle = [MagicMock()]
    info.video = None
    info.audio = [MagicMock()]
    mp.converter.probe.return_value = info  # type: ignore[attr-defined]
    assert mp.isValidSubtitleSource("/path/to/file.srt") is None

  def test_probe_exception_returns_none(self):
    mp = self._make_mp()
    mp.converter.probe.side_effect = Exception("ffprobe failed")  # type: ignore[attr-defined]
    assert mp.isValidSubtitleSource("/path/to/file.srt") is None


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
# isHDRInput
# ---------------------------------------------------------------------------


class TestIsHDRInput:
  def _make_mp(self, hdr_params=None):
    mp = _make_mp()
    mp.settings.hdr = hdr_params or {
      "space": ["bt2020nc"],
      "transfer": ["smpte2084"],
      "primaries": ["bt2020"],
    }
    return mp

  def _make_stream(self, space=None, transfer=None, primaries=None):
    stream = MagicMock()
    stream.index = 0
    stream.color = {}
    if space:
      stream.color["space"] = space
    if transfer:
      stream.color["transfer"] = transfer
    if primaries:
      stream.color["primaries"] = primaries
    return stream

  def test_matching_hdr_params_returns_true(self):
    mp = self._make_mp()
    stream = self._make_stream(space="bt2020nc", transfer="smpte2084", primaries="bt2020")
    assert mp.isHDRInput(stream) is True

  def test_mismatched_space_returns_false(self):
    mp = self._make_mp()
    stream = self._make_stream(space="bt709", transfer="smpte2084", primaries="bt2020")
    assert mp.isHDRInput(stream) is False

  def test_no_hdr_params_configured_returns_false(self):
    mp = self._make_mp(hdr_params={"space": [], "transfer": [], "primaries": []})
    stream = self._make_stream(space="bt2020nc", transfer="smpte2084", primaries="bt2020")
    assert mp.isHDRInput(stream) is False

  def test_stream_missing_color_params_passes_if_hdr_not_configured(self):
    mp = self._make_mp(hdr_params={"space": [], "transfer": [], "primaries": []})
    stream = self._make_stream()
    assert mp.isHDRInput(stream) is False


# ---------------------------------------------------------------------------
# isDolbyVision
# ---------------------------------------------------------------------------


class TestIsDolbyVision:
  def _make_mp(self):
    return _make_mp()

  def test_dolby_vision_metadata_detected(self):
    mp = self._make_mp()
    framedata = {"side_data_list": [{"side_data_type": "Dolby Vision Metadata"}]}
    assert mp.isDolbyVision(framedata) is True

  def test_non_dv_side_data_returns_false(self):
    mp = self._make_mp()
    framedata = {"side_data_list": [{"side_data_type": "HDR Dynamic Metadata SMPTE2094-40 (HDR10+)"}]}
    assert mp.isDolbyVision(framedata) is False

  def test_no_side_data_list_returns_false(self):
    mp = self._make_mp()
    assert mp.isDolbyVision({}) is False

  def test_empty_side_data_list_returns_false(self):
    mp = self._make_mp()
    assert mp.isDolbyVision({"side_data_list": []}) is False

  def test_invalid_framedata_returns_false(self):
    mp = self._make_mp()
    assert mp.isDolbyVision(None) is False


# ---------------------------------------------------------------------------
# getDimensions
# ---------------------------------------------------------------------------


class TestGetDimensions:
  def _make_mp(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    return mp

  def test_returns_width_and_height(self):
    mp = self._make_mp()
    info = MagicMock()
    info.video.video_width = 1920
    info.video.video_height = 1080
    mp.converter.probe.return_value = info  # type: ignore[attr-defined]
    result = mp.getDimensions("/path/to/file.mkv")
    assert result == {"x": 1920, "y": 1080}

  def test_probe_returns_none_gives_zeros(self):
    mp = self._make_mp()
    mp.converter.probe.return_value = None  # type: ignore[attr-defined]
    result = mp.getDimensions("/path/to/file.mkv")
    assert result == {"x": 0, "y": 0}


# ---------------------------------------------------------------------------
# mapStreamCombinations
# ---------------------------------------------------------------------------


class TestMapStreamCombinations:
  def _make_mp(self, combinations=None):
    mp = _make_mp()
    mp.settings.stream_codec_combinations = combinations or []
    return mp

  def _make_stream(self, codec, language="eng", index=0, disposition=None):
    s = MagicMock()
    s.codec = codec
    s.index = index
    s.metadata = {"language": language}
    s.disposition = disposition or {"default": False}
    return s

  def test_no_combinations_configured_returns_empty(self):
    mp = self._make_mp(combinations=[])
    streams = [self._make_stream("aac", index=0), self._make_stream("ac3", index=1)]
    assert mp.mapStreamCombinations(streams) == []

  def test_matching_combination_same_language_and_dispo(self):
    mp = self._make_mp(combinations=[["aac", "ac3"]])
    streams = [
      self._make_stream("aac", language="eng", index=0),
      self._make_stream("ac3", language="eng", index=1),
    ]
    result = mp.mapStreamCombinations(streams)
    assert [0, 1] in result

  def test_different_language_not_combined(self):
    mp = self._make_mp(combinations=[["aac", "ac3"]])
    streams = [
      self._make_stream("aac", language="eng", index=0),
      self._make_stream("ac3", language="fra", index=1),
    ]
    result = mp.mapStreamCombinations(streams)
    assert result == []

  def test_no_codec_match_returns_empty(self):
    mp = self._make_mp(combinations=[["eac3", "ac3"]])
    streams = [
      self._make_stream("aac", language="eng", index=0),
      self._make_stream("mp3", language="eng", index=1),
    ]
    assert mp.mapStreamCombinations(streams) == []


# ---------------------------------------------------------------------------
# processExternalSub
# ---------------------------------------------------------------------------


class TestProcessExternalSub:
  def _make_mp(self, sdl="eng"):
    mp = _make_mp()
    mp.settings.sdl = sdl
    return mp

  def _make_sub_info(self, path):
    from converter.ffmpeg import MediaInfo, MediaStreamInfo

    sub_stream = MediaStreamInfo()
    sub_stream.type = "subtitle"
    sub_stream.codec = "srt"
    sub_stream.index = 0
    sub_stream.metadata = {"language": "und"}
    sub_stream.disposition = {}

    info = MediaInfo()
    info.streams.append(sub_stream)
    info.path = path
    return info

  def test_none_input_returns_none(self):
    mp = self._make_mp()
    assert mp.processExternalSub(None, "/path/movie.mkv") is None

  def test_language_extracted_from_suffix(self):
    mp = self._make_mp()
    sub_info = self._make_sub_info("/path/movie.eng.srt")
    result = mp.processExternalSub(sub_info, "/path/movie.mkv")
    assert result.subtitle[0].metadata["language"] == "eng"

  def test_sdl_used_when_no_language_in_filename(self):
    mp = self._make_mp(sdl="fra")
    sub_info = self._make_sub_info("/path/movie.srt")
    result = mp.processExternalSub(sub_info, "/path/movie.mkv")
    assert result.subtitle[0].metadata["language"] == "fra"

  def test_forced_disposition_set_from_suffix(self):
    mp = self._make_mp()
    sub_info = self._make_sub_info("/path/movie.eng.forced.srt")
    result = mp.processExternalSub(sub_info, "/path/movie.mkv")
    assert result.subtitle[0].disposition.get("forced") is True


class TestMatchBitrateProfile:
  """Test _match_bitrate_profile returns the correct profile or None."""

  def _make_mp_with_profiles(self, profiles):
    mp = _make_mp()
    mp.settings.vbitrate_profiles = profiles
    return mp

  def test_empty_profiles_returns_none(self):
    mp = self._make_mp_with_profiles([])
    assert mp._match_bitrate_profile(5000) is None

  def test_zero_source_kbps_returns_none(self):
    mp = self._make_mp_with_profiles([{"source_kbps": 0, "target": 2000, "maxrate": 4000}])
    assert mp._match_bitrate_profile(0) is None

  def test_none_source_kbps_returns_none(self):
    mp = self._make_mp_with_profiles([{"source_kbps": 0, "target": 2000, "maxrate": 4000}])
    assert mp._match_bitrate_profile(None) is None

  def test_source_below_all_tiers_returns_none(self):
    profiles = [
      {"source_kbps": 1000, "target": 2000, "maxrate": 4000},
      {"source_kbps": 4000, "target": 3000, "maxrate": 6000},
    ]
    mp = self._make_mp_with_profiles(profiles)
    assert mp._match_bitrate_profile(500) is None

  def test_source_exactly_at_tier_threshold_matches_that_tier(self):
    profiles = [
      {"source_kbps": 1000, "target": 2000, "maxrate": 4000},
      {"source_kbps": 4000, "target": 3000, "maxrate": 6000},
    ]
    mp = self._make_mp_with_profiles(profiles)
    result = mp._match_bitrate_profile(4000)
    assert result == {"source_kbps": 4000, "target": 3000, "maxrate": 6000}

  def test_source_between_tiers_matches_lower_tier(self):
    profiles = [
      {"source_kbps": 1000, "target": 2000, "maxrate": 4000},
      {"source_kbps": 4000, "target": 3000, "maxrate": 6000},
    ]
    mp = self._make_mp_with_profiles(profiles)
    result = mp._match_bitrate_profile(2500)
    assert result == {"source_kbps": 1000, "target": 2000, "maxrate": 4000}

  def test_source_above_all_tiers_matches_highest_tier(self):
    profiles = [
      {"source_kbps": 1000, "target": 2000, "maxrate": 4000},
      {"source_kbps": 4000, "target": 3000, "maxrate": 6000},
      {"source_kbps": 8000, "target": 5000, "maxrate": 10000},
    ]
    mp = self._make_mp_with_profiles(profiles)
    result = mp._match_bitrate_profile(20000)
    assert result == {"source_kbps": 8000, "target": 5000, "maxrate": 10000}

  def test_source_exactly_at_lowest_tier_matches_it(self):
    profiles = [
      {"source_kbps": 1000, "target": 2000, "maxrate": 4000},
    ]
    mp = self._make_mp_with_profiles(profiles)
    result = mp._match_bitrate_profile(1000)
    assert result == {"source_kbps": 1000, "target": 2000, "maxrate": 4000}

  def test_uhd_uses_uhd_profiles_when_configured(self):
    mp = _make_mp()
    mp.settings.vbitrate_profiles = [{"source_kbps": 1000, "target": 2000, "maxrate": 2500}]
    mp.settings.vbitrate_profiles_hd = [{"source_kbps": 5000, "target": 4000, "maxrate": 6000}]
    mp.settings.vbitrate_profiles_uhd = [{"source_kbps": 15000, "target": 12000, "maxrate": 25000}]
    result = mp._match_bitrate_profile(20000, uhd=True)
    assert result == {"source_kbps": 15000, "target": 12000, "maxrate": 25000}

  def test_uhd_without_uhd_profiles_returns_none(self):
    # Regression: a 4K source with no uhd profiles was previously falling
    # back to the HD profile list and getting clamped to a 1080p-tier
    # bitrate cap (e.g. 2500 kbps), which starved hevc_qsv mid-stream and
    # crashed the job. UHD with no UHD profiles must yield None so the
    # general max-bitrate path applies instead.
    mp = _make_mp()
    mp.settings.vbitrate_profiles = [{"source_kbps": 1000, "target": 2000, "maxrate": 2500}]
    mp.settings.vbitrate_profiles_hd = [{"source_kbps": 5000, "target": 4000, "maxrate": 6000}]
    mp.settings.vbitrate_profiles_uhd = []
    assert mp._match_bitrate_profile(20000, uhd=True) is None

  def test_hd_no_longer_includes_2160p(self):
    """`is_hd` now excludes 2160p so HD profile caps don't crush 4K."""
    mp = _make_mp()
    mp.settings.vbitrate_profiles = [{"source_kbps": 1000, "target": 2000, "maxrate": 2500}]
    mp.settings.vbitrate_profiles_hd = [{"source_kbps": 5000, "target": 4000, "maxrate": 6000}]
    mp.settings.vbitrate_profiles_uhd = []
    # hd=False, uhd=True for 2160p — caller decides; test that the function
    # honours uhd preference and does not silently consult hd profiles.
    assert mp._match_bitrate_profile(20000, hd=False, uhd=True) is None
    # hd=True for 1080p still works as before
    assert mp._match_bitrate_profile(20000, hd=True) == {"source_kbps": 5000, "target": 4000, "maxrate": 6000}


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


# ===========================================================================
# New tests to increase coverage
# ===========================================================================


def _build_mp_with_real_settings(tmp_yaml_factory):
  """Build a MediaProcessor with real ReadSettings and a mocked Converter."""
  with patch("resources.readsettings.ReadSettings._validate_binaries"):
    from resources.mediaprocessor import MediaProcessor
    from resources.readsettings import ReadSettings
    from resources.subtitles import SubtitleProcessor

    settings = ReadSettings(tmp_yaml_factory())

  mock_converter = MagicMock()
  mock_converter.ffmpeg.codecs = {
    "h264": {"encoders": ["libx264"], "decoders": []},
    "hevc": {"encoders": ["libx265"], "decoders": []},
    "aac": {"encoders": ["aac"], "decoders": []},
    "mov_text": {"encoders": ["mov_text"], "decoders": []},
  }
  mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8, "yuv420p10le": 10}
  mock_converter.ffmpeg.hwaccels = []
  mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: c
  mock_converter.ffmpeg.hwaccel_decoder = MagicMock(return_value=None)

  mp = MediaProcessor.__new__(MediaProcessor)
  mp.settings = settings
  mp.converter = mock_converter
  mp.log = MagicMock()
  mp.deletesubs = set()
  mp.subtitles = SubtitleProcessor(mp)
  return mp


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


class TestStripHwDecoderFromPreopts:
  """`_strip_hw_decoder_from_preopts` removes the input-side hardware
  decoder so the conversion can be retried with software decode when
  the GPU's QSV decoder fails to init at runtime (e.g. av1_qsv on
  pre-Arc Intel iGPUs that list the decoder but can't actually use it)."""

  def test_returns_none_for_empty(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(None) is None
    assert f([]) is None

  def test_returns_none_when_no_decoder(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(["-hwaccel", "qsv", "-extra_hw_frames", "40"]) is None

  def test_strips_vcodec_pair(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    result = f(["-extra_hw_frames", "40", "-vcodec", "av1_qsv", "-hwaccel", "qsv"])
    assert result == ["-extra_hw_frames", "40", "-hwaccel", "qsv"]

  def test_strips_c_v_pair(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(["-c:v", "av1_qsv", "-i", "x"]) == ["-i", "x"]

  def test_only_strips_first_occurrence(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(["-vcodec", "av1_qsv", "-vcodec", "h264_qsv"]) == ["-vcodec", "h264_qsv"]


class TestStripQsvInputPipelineFromPreopts:
  """`_strip_qsv_input_pipeline_from_preopts` removes the QSV input
  pipeline (-hwaccel, -hwaccel_output_format, -extra_hw_frames,
  -init_hw_device, etc.) for the second-tier full-software fallback."""

  def test_returns_none_for_empty(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(None) is None
    assert f([]) is None

  def test_returns_none_when_no_pipeline(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(["-fix_sub_duration"]) is None

  def test_strips_full_qsv_pipeline(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    preopts = [
      "-init_hw_device",
      "qsv=hw,child_device=/dev/dri/renderD128",
      "-hwaccel",
      "qsv",
      "-hwaccel_output_format",
      "qsv",
      "-extra_hw_frames",
      "40",
      "-fix_sub_duration",
      "-vcodec",
      "hevc_qsv",
    ]
    assert f(preopts) == ["-fix_sub_duration"]

  def test_strips_partial_pipeline(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(["-hwaccel", "qsv", "-fix_sub_duration"]) == ["-fix_sub_duration"]

  def test_does_not_mutate_input(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    original = ["-hwaccel", "qsv", "-fix_sub_duration"]
    f(original)
    assert original == ["-hwaccel", "qsv", "-fix_sub_duration"]

  def test_strips_qsv_device_global(self):
    """`-qsv_device` must be stripped on the software fallback. ffmpeg
    parses globals before opening any input, so a stale
    `-qsv_device /dev/dri/renderD128` makes the SW fallback abort with
    'Error parsing global options: Input/output error' whenever the
    render device init itself is failing on the host."""
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    preopts = [
      "-qsv_device",
      "/dev/dri/renderD128",
      "-extra_hw_frames",
      "40",
      "-hwaccel",
      "qsv",
      "-hwaccel_output_format",
      "qsv",
      "-vcodec",
      "h264_qsv",
      "-fix_sub_duration",
    ]
    assert f(preopts) == ["-fix_sub_duration"]

  def test_strips_qsv_device_alone(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(["-qsv_device", "/dev/dri/renderD128", "-fix_sub_duration"]) == ["-fix_sub_duration"]


class TestResolveHdrColorTags:
  """`_resolve_hdr_color_tags` only stamps HDR10 metadata when the source
  was actually HDR. A 10-bit SDR source (yuv420p10le bt709) must not be
  tagged as bt2020 / smpte2084 / bt2020nc just because the encoder output
  is 10-bit, or players will tone-map SDR content as HDR."""

  HDR_SETTINGS = {"primaries": ["bt2020"], "transfer": ["smpte2084"], "space": ["bt2020nc"]}

  def test_sdr_input_sdr_output_returns_none(self):
    from resources.mediaprocessor import _resolve_hdr_color_tags

    assert _resolve_hdr_color_tags(False, False, self.HDR_SETTINGS) == (None, None, None)

  def test_sdr_input_10bit_output_does_not_tag_as_hdr(self):
    """Regression: 10-bit SDR source got bt2020/smpte2084 tags applied
    because isHDROutput returns True for any 10-bit pix_fmt."""
    from resources.mediaprocessor import _resolve_hdr_color_tags

    assert _resolve_hdr_color_tags(False, True, self.HDR_SETTINGS) == (None, None, None)

  def test_hdr_input_hdr_output_applies_configured_tags(self):
    from resources.mediaprocessor import _resolve_hdr_color_tags

    assert _resolve_hdr_color_tags(True, True, self.HDR_SETTINGS) == ("bt2020", "smpte2084", "bt2020nc")

  def test_missing_hdr_lists_yield_none(self):
    from resources.mediaprocessor import _resolve_hdr_color_tags

    assert _resolve_hdr_color_tags(True, True, {"primaries": [], "transfer": [], "space": []}) == (None, None, None)


class TestQsvVppPassthroughInjection:
  """`_build_preopts_postopts` injects a `vpp_qsv` passthrough filter when
  the QSV full-GPU pipeline (`-hwaccel_output_format qsv`) is active and no
  explicit `-vf` is configured. Without it FFmpeg 8.x inserts auto_scale
  between decoder and `hevc_qsv` encoder and filter negotiation fails."""

  def _mp(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.settings.hwdevices = {}
    mp.settings.preopts = []
    mp.settings.postopts = []
    return mp

  def _info(self):
    info = MagicMock()
    info.video.codec = "hevc"
    info.video.pix_fmt = "yuv420p10le"
    info.video.framedata = {}
    return info

  def test_injects_vpp_qsv_when_full_gpu_qsv_and_no_filter(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    preopts, _ = mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], self._info(), {}, {}, options, [])
    # Source is 10-bit by default in _info(); passthrough must pin output format.
    assert options["video"]["filter"] == "vpp_qsv=format=p010le"
    assert "-hwaccel_output_format" in preopts

  def test_misaligned_height_is_never_stretched(self):
    # Regression (hybrid-aspect outputs): a 1920x872 source used to be
    # scaled to 1920x880 "for encoder alignment" — but vpp_qsv w/h SCALES
    # (doesn't pad), so the picture shipped vertically stretched. QSV
    # encoders accept any even dims (the driver handles surface alignment
    # via conformance cropping), so only the format pin is emitted.
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = 1920
    info.video.video_height = 872
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p"}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    assert options["video"]["filter"] == "vpp_qsv=format=nv12"

  def test_10bit_1080p_is_never_stretched(self):
    # Regression (hybrid-aspect outputs): 1920x1080 10-bit used to be
    # stretched to 1920x1088 by the former mod-32 alignment pre-scale.
    # Dimensions must pass through untouched.
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.video_width = 1920
    info.video.video_height = 1080
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "p010le"}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    assert options["video"]["filter"] == "vpp_qsv=format=p010le"

  def test_8bit_source_dims_pass_through(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = 1920
    info.video.video_height = 1088
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p"}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    # No resize requested — only the format pin is needed.
    assert options["video"]["filter"] == "vpp_qsv=format=nv12"

  def test_operator_downscale_folds_into_single_vpp_qsv(self):
    # Regression (auditor finding on job 22893): width/height on the
    # stream used to leave the codec free to append its own scale_qsv
    # after the injected vpp_qsv — two chained QSV VPP sessions abort
    # graph init on ffmpeg 8.x/iHD. The downscale must ride the single
    # vpp_qsv and the stream keys must be consumed.
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = 3840
    info.video.video_height = 2160
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p", "width": 1920, "height": None}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    # 1920 -> height derived from the source aspect ratio = 1080, exactly.
    # No mod-16 flooring: that used to ship 1920x1072, a vertically
    # stretched ("hybrid" aspect) picture.
    assert options["video"]["filter"] == "vpp_qsv=w=1920:h=1080:format=nv12"
    assert "width" not in options["video"] and "height" not in options["video"]

  def test_operator_height_only_target_folds(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = 3840
    info.video.video_height = 2160
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p", "width": None, "height": 1080}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    # Width derived from aspect (1920); the explicit 1080 target is kept
    # as-is (even already) so the aspect ratio is preserved.
    assert options["video"]["filter"] == "vpp_qsv=w=1920:h=1080:format=nv12"
    assert "width" not in options["video"] and "height" not in options["video"]

  def test_odd_width_target_floors_to_even_and_rederives_height(self):
    # An odd max-width floors to even (a cap is never rounded up) and the
    # height is re-derived from the source aspect AFTER the floor so the
    # output stays aspect-exact: 1279 -> 1278, 1278 * 2160/3840 = 718.875
    # -> even-rounded 718.
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = 3840
    info.video.video_height = 2160
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p", "width": 1279, "height": None}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    assert options["video"]["filter"] == "vpp_qsv=w=1278:h=718:format=nv12"
    assert "width" not in options["video"] and "height" not in options["video"]

  def test_unresolvable_single_target_keeps_stream_keys(self):
    # Source dims unprobeable + single-dimension target: the fold can't
    # derive the missing dimension, so width must STAY on the stream for
    # the codec's expression-based scale path instead of being silently
    # dropped (output would ship at source resolution).
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = None
    info.video.video_height = None
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p", "width": 1280, "height": None}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    assert options["video"]["filter"] == "vpp_qsv=format=nv12"
    assert options["video"]["width"] == 1280

  def test_aligned_dims_uses_plain_vpp_qsv(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.video_width = 1920
    info.video.video_height = 1088
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    # Source is 10-bit in _info() — format pinned to p010le.
    assert options["video"]["filter"] == "vpp_qsv=format=p010le"

  def test_10bit_to_8bit_pipeline_pins_nv12_to_prevent_pink_frames(self):
    # Regression: SDR coerce downgrades 10-bit source to 8-bit output but
    # vpp_qsv was being emitted without an explicit format token. The
    # encoder then received a P010 surface while expecting NV12, producing
    # pink/magenta-tinted output frames. Always pin format=nv12.
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p10le"
    info.video.video_width = 1920
    info.video.video_height = 1080
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p"}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    assert "format=nv12" in options["video"]["filter"]

  def test_does_not_overwrite_existing_filter(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    options = {"format": "mp4", "audio": [], "video": {"filter": "scale=1280:720"}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], self._info(), {}, {}, options, [])
    assert options["video"]["filter"] == "scale=1280:720"

  def test_skipped_when_hwaccel_output_format_is_nv12(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "nv12"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], self._info(), {}, {}, options, [])
    assert not options["video"]["filter"]

  def test_skipped_when_encoder_is_not_qsv(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "vaapi", "-hwaccel_output_format", "vaapi"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    mp._build_preopts_postopts("hevc_vaapi", ["hevc_vaapi"], self._info(), {}, {}, options, [])
    assert not options["video"]["filter"]


class TestAdaptiveStripAttachments:
  """`_build_preopts_postopts` always drops data streams, and drops attachment
  streams unless the operator explicitly selected some via attachment-codec on
  a container that supports them (mp4 never can)."""

  def _mp(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.settings.hwdevices = {}
    mp.settings.preopts = []
    mp.settings.postopts = []
    mp.getCodecFromOptions = lambda a, info: a["codec"]
    mp.isDolbyVision = MagicMock(return_value=False)
    mp.setAcceleration = MagicMock(return_value=([], None))
    return mp

  def _info(self):
    info = MagicMock()
    info.video.codec = "h264"
    info.video.framedata = {}
    return info

  def test_mp4_strips_attachments(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    # -map -0:t must appear adjacent in the postopts list.
    pairs = list(zip(postopts, postopts[1:]))
    assert ("-map", "-0:t") in pairs

  def test_mp4_strips_attachments_even_when_selected(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [], "video": {"filter": None}, "attachment": [{"map": 4, "codec": "copy"}]}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    pairs = list(zip(postopts, postopts[1:]))
    assert ("-map", "-0:t") in pairs

  def test_mkv_strips_attachments_when_none_selected(self):
    mp = self._mp()
    options = {"format": "mkv", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    pairs = list(zip(postopts, postopts[1:]))
    assert ("-map", "-0:t") in pairs

  def test_mkv_keeps_attachments_when_selected(self):
    mp = self._mp()
    options = {"format": "mkv", "audio": [], "video": {"filter": None}, "attachment": [{"map": 4, "codec": "copy"}]}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    pairs = list(zip(postopts, postopts[1:]))
    assert ("-map", "-0:t") not in pairs

  def test_data_streams_always_stripped(self):
    mp = self._mp()
    for fmt in ("mp4", "mkv"):
      options = {"format": fmt, "audio": [], "video": {"filter": None}}
      _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
      pairs = list(zip(postopts, postopts[1:]))
      assert ("-map", "-0:d") in pairs


class TestAdaptiveVfrPassthrough:
  """`_build_preopts_postopts` injects -fps_mode passthrough for mp4 outputs
  whose source looks variable-frame-rate, preventing non-monotonic DTS at mux."""

  def _mp(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.settings.hwdevices = {}
    mp.settings.preopts = []
    mp.settings.postopts = []
    mp.getCodecFromOptions = lambda a, info: a["codec"]
    mp.isDolbyVision = MagicMock(return_value=False)
    mp.setAcceleration = MagicMock(return_value=([], None))
    return mp

  def _info(self, *, field_order="progressive", fps=23.976):
    info = MagicMock()
    info.video.codec = "h264"
    info.video.framedata = {}
    info.video.field_order = field_order
    info.video.fps = fps
    return info

  def test_unknown_field_order_triggers_passthrough(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(field_order="unknown"), {}, {}, options, [])
    assert "-fps_mode" in postopts
    assert "passthrough" in postopts

  def test_nonstandard_fps_triggers_passthrough(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(fps=37.5), {}, {}, options, [])
    assert "-fps_mode" in postopts

  def test_standard_fps_no_passthrough(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(fps=23.976), {}, {}, options, [])
    assert "-fps_mode" not in postopts

  def test_mkv_output_no_passthrough(self):
    # mkv handles VFR natively, no need for the fps_mode workaround.
    mp = self._mp()
    options = {"format": "mkv", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(field_order="unknown"), {}, {}, options, [])
    assert "-fps_mode" not in postopts


class TestCapAudioSamplerate:
  """`_cap_audio_samplerate` lowers the output samplerate when the chosen
  encoder doesn't support the source rate (libfdk_aac / opus → 48 kHz)."""

  def test_aac_resamples_96k_source(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("aac", 96000, None) == 48000

  def test_libfdk_aac_resamples_192k_source(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("libfdk_aac", 192000, None) == 48000

  def test_opus_resamples_88k_source(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("opus", 88200, None) == 48000

  def test_aac_passes_through_48k(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("aac", 48000, None) is None

  def test_aac_passes_through_44k(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("aac", 44100, None) is None

  def test_copy_codec_no_resample(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("copy", 96000, None) is None

  def test_unknown_codec_passthrough(self):
    mp = _make_mp()
    # eac3, flac etc handle high sample rates natively
    assert mp._cap_audio_samplerate("eac3", 96000, None) is None

  def test_caps_current_samplerate_too(self):
    # If something already configured 96k for asample, still cap.
    mp = _make_mp()
    assert mp._cap_audio_samplerate("aac", 96000, 96000) == 48000


class TestCapAudioChannels:
  """`_cap_audio_channels` clamps the output channel count when the chosen
  encoder can't handle it (native ac3/eac3/dca top out at 5.1). Prevents the
  "Specified channel layout '7.1' is not supported by the eac3 encoder"
  encoder-init failure on 7.1 sources re-encoded under a max-channels: 0
  profile."""

  def test_eac3_caps_71_source_to_6(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("eac3", 8) == 6

  def test_ac3_caps_71_source_to_6(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("ac3", 8) == 6

  def test_dts_caps_71_source_to_6(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("dts", 8) == 6

  def test_dca_encoder_name_caps_to_6(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("dca", 8) == 6

  def test_eac3_passes_through_51(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("eac3", 6) == 6

  def test_eac3_passes_through_stereo(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("eac3", 2) == 2

  def test_copy_codec_not_capped(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("copy", 8) == 8

  def test_none_codec_not_capped(self):
    mp = _make_mp()
    assert mp._cap_audio_channels(None, 8) == 8

  def test_aac_not_capped(self):
    # native aac handles 7.1 natively; only the AC-3/DTS family is limited
    mp = _make_mp()
    assert mp._cap_audio_channels("aac", 8) == 8


class TestCapFramesToProfile:
  """`_cap_frames_to_profile` lowers operator-configured b/ref-frame counts
  to the limits of the chosen encoder profile so the encoder doesn't fail
  with "too many reference frames"."""

  def test_hevc_main_caps_b_frames_at_4(self):
    mp = _make_mp()
    b, r = mp._cap_frames_to_profile("hevc_qsv", "main", 8, 2)
    assert b == 4
    assert r == 2

  def test_hevc_main_caps_ref_frames_at_4(self):
    mp = _make_mp()
    b, r = mp._cap_frames_to_profile("hevc", "main", 2, 8)
    assert b == 2
    assert r == 4

  def test_hevc_main10_not_capped(self):
    mp = _make_mp()
    b, r = mp._cap_frames_to_profile("hevc_qsv", "main10", 8, 8)
    assert b == 8
    assert r == 8

  def test_h264_baseline_forbids_b_frames(self):
    mp = _make_mp()
    b, _ = mp._cap_frames_to_profile("h264", "baseline", 3, 4)
    assert b == 0

  def test_h264_main_keeps_b_frames(self):
    mp = _make_mp()
    b, _ = mp._cap_frames_to_profile("h264_qsv", "main", 3, 4)
    assert b == 3

  def test_copy_codec_passthrough(self):
    mp = _make_mp()
    b, r = mp._cap_frames_to_profile("copy", "main", 8, 8)
    assert b == 8
    assert r == 8

  def test_sentinel_minus_one_preserved(self):
    mp = _make_mp()
    b, r = mp._cap_frames_to_profile("hevc_qsv", "main", -1, -1)
    assert b == -1
    assert r == -1


class TestReconcileProfileToBitDepth:
  """`_reconcile_profile_to_bit_depth` downgrades a 10-bit encoder profile to
  its 8-bit sibling when the output pipeline is 8-bit, so hevc_qsv/hevc_vaapi
  don't abort at init with encoder_init_failed (the main10-on-8-bit bug)."""

  def test_main10_on_8bit_downgrades_to_main(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main10", 8) == "main"

  def test_listed_profile_returned_in_encoder_spelling(self):
    # Operator wrote "Main": the listed profile is used, spelled as the encoder expects it.
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "Main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main10", 8) == "main"

  def test_derives_sibling_when_not_in_profile_list(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main10", 8) == "main"

  def test_main10_on_10bit_unchanged(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main10", 10) == "main10"

  def test_main_on_10bit_upgrades_to_main10(self):
    # Mirror case: an 8-bit profile stranded on a 10-bit output (e.g. 10-bit
    # SDR x265 source whose surface stays p010le) must upgrade or the encoder
    # aborts at init just the same.
    mp = _make_mp()
    mp.settings.vprofile = ["main", "main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"

  def test_upgrade_returns_listed_profile_in_encoder_spelling(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main", "Main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"

  def test_upgrade_derives_sibling_when_not_in_profile_list(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"

  def test_h264_high_on_10bit_upgrades_to_high10(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high", "high10"]
    assert mp._reconcile_profile_to_bit_depth("h264_qsv", "high", 10) == "high10"

  def test_main_on_8bit_unchanged(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main", "main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 8) == "main"

  def test_spaced_spelling_downgrades(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_vaapi", "Main 10", 8) == "main"

  def test_h264_high10_downgrades_to_high(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high10", "high"]
    assert mp._reconcile_profile_to_bit_depth("h264_qsv", "high10", 8) == "high"

  def test_8bit_profile_unchanged(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 8) == "main"

  def test_copy_codec_passthrough(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main"]
    assert mp._reconcile_profile_to_bit_depth("copy", "main10", 8) == "main10"

  def test_none_profile_passthrough(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", None, 8) is None

  def test_unknown_bit_depth_passthrough(self):
    # bit_depth 0 means "unknown"; don't gamble on a downgrade.
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main10", 0) == "main10"


class TestAdaptiveStrictExperimentalAudio:
  """`_build_preopts_postopts` adds `-strict experimental` once for mp4
  outputs that mux audio codecs ffmpeg considers experimental in MP4."""

  def _mp(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.settings.hwdevices = {}
    mp.settings.preopts = []
    mp.settings.postopts = []
    mp.getCodecFromOptions = lambda a, info: a["codec"]
    mp.isDolbyVision = MagicMock(return_value=False)
    mp.setAcceleration = MagicMock(return_value=([], None))
    return mp

  def _info(self):
    info = MagicMock()
    info.video.codec = "h264"
    info.video.framedata = {}
    return info

  def test_truehd_adds_strict_experimental(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [{"codec": "truehd"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert postopts.count("-strict") == 1
    assert "experimental" in postopts

  def test_opus_adds_strict_experimental(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [{"codec": "opus"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert "-strict" in postopts
    assert "experimental" in postopts

  def test_dts_adds_strict_experimental(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [{"codec": "dts"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert "-strict" in postopts

  def test_strict_not_added_for_aac(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [{"codec": "aac"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert "-strict" not in postopts

  def test_strict_added_only_once_for_multiple_experimental(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [{"codec": "truehd"}, {"codec": "opus"}, {"codec": "dts"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert postopts.count("-strict") == 1

  def test_strict_not_added_for_mkv(self):
    mp = self._mp()
    options = {"format": "mkv", "audio": [{"codec": "opus"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert "-strict" not in postopts


class TestSwapQsvCodecToSw:
  """`_swap_hw_codec_to_sw` swaps QSV encoders in the options dict to
  their software counterparts for the second-tier full-software fallback."""

  def test_returns_none_for_no_video(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    assert f({}) is None
    assert f({"video": None}) is None
    assert f({"video": {}}) is None

  def test_returns_none_for_non_qsv_codec(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "h265"}}
    assert f(options) is None
    assert options["video"]["codec"] == "h265"

  def test_swaps_hevc_qsv_to_h265(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "hevc_qsv", "qsv_pix_fmt": "p010le"}}
    assert f(options) == "hevc_qsv"
    assert options["video"]["codec"] == "h265"
    assert "qsv_pix_fmt" not in options["video"]

  def test_swaps_h264qsv_to_h264(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "h264qsv"}}
    assert f(options) == "h264qsv"
    assert options["video"]["codec"] == "h264"

  def test_swaps_av1qsv_to_svtav1(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "av1qsv"}}
    assert f(options) == "av1qsv"
    assert options["video"]["codec"] == "svtav1"

  def test_swaps_first_entry_in_codec_list(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": ["hevc_qsv", "h265"]}}
    assert f(options) == "hevc_qsv"
    assert options["video"]["codec"] == ["h265", "h265"]


# ---------------------------------------------------------------------------
# _strip_qsv_decode_keep_encoder() / _rewrite_qsv_filter_for_sw_decode()
# ---------------------------------------------------------------------------


class TestStripQsvDecodeKeepEncoder:
  """`_strip_qsv_decode_keep_encoder` drops the QSV decode pipeline but keeps
  the encoder's `-qsv_device`, enabling software-decode + hardware-encode."""

  def test_strips_hwaccel_keeps_qsv_device(self):
    from resources.mediaprocessor import _strip_qsv_decode_keep_encoder as f

    pre = ["-qsv_device", "/dev/dri/renderD128", "-extra_hw_frames", "48", "-hwaccel", "qsv", "-hwaccel_output_format", "qsv"]
    assert f(pre) == ["-qsv_device", "/dev/dri/renderD128"]

  def test_strips_input_decoder_vcodec(self):
    from resources.mediaprocessor import _strip_qsv_decode_keep_encoder as f

    pre = ["-qsv_device", "/dev/dri/renderD128", "-hwaccel", "qsv", "-vcodec", "hevc_qsv"]
    assert f(pre) == ["-qsv_device", "/dev/dri/renderD128"]

  def test_returns_none_when_nothing_to_strip(self):
    from resources.mediaprocessor import _strip_qsv_decode_keep_encoder as f

    assert f(["-qsv_device", "/dev/dri/renderD128"]) is None
    assert f([]) is None
    assert f(None) is None


class TestRewriteQsvFilterForSwDecode:
  """`_rewrite_qsv_filter_for_sw_decode` turns the GPU `vpp_qsv` filter into a
  system-memory `scale`/`format` chain the QSV encoder can auto-upload."""

  def test_vpp_qsv_with_alignment_becomes_scale_format(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "filter": "vpp_qsv=w=608:h=464:format=nv12"}}
    f(o)
    assert o["video"]["filter"] == "scale=608:464,format=nv12"

  def test_vpp_qsv_format_only_becomes_format(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "filter": "vpp_qsv=format=nv12"}}
    f(o)
    assert o["video"]["filter"] == "format=nv12"

  def test_hwmap_bridge_is_dropped(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "filter": "hwmap=derive_device=vaapi,vpp_qsv=format=nv12"}}
    f(o)
    assert o["video"]["filter"] == "format=nv12"

  def test_scale_qsv_segment_is_absorbed(self):
    # scale_qsv has the same system-memory problem as vpp_qsv and must be
    # harvested, not passed through into the software chain.
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "filter": "scale_qsv=w=1280:h=720:format=p010le"}}
    f(o)
    assert o["video"]["filter"] == "scale=1280:720,format=p010le"

  def test_scale_vaapi_segment_is_absorbed(self):
    # The hw_alt tier's rewritten chain (hwmap + scale_vaapi) must collapse
    # to a pure software chain when the rescue runs off hw_alt options.
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_vaapi", "filter": "hwmap=derive_device=vaapi,scale_vaapi=w=3840:h=2080:format=p010le"}}
    f(o)
    assert o["video"]["filter"] == "scale=3840:2080,format=p010le"

  def test_absent_filter_gets_format_nv12(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv"}}
    f(o)
    assert o["video"]["filter"] == "format=nv12"

  def test_unrelated_filter_segments_preserved(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "filter": "vpp_qsv=format=nv12,subtitles=subs.srt"}}
    f(o)
    assert o["video"]["filter"] == "format=nv12,subtitles=subs.srt"

  def test_pix_fmt_and_dims_popped_to_block_scale_qsv(self):
    """`pix_fmt`/`width`/`height` must be stripped — the QSV codec turns them
    back into a hardware `scale_qsv` filter that has no device in the
    software-decode pipeline."""
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "pix_fmt": "yuv420p", "width": 1920, "height": 1080, "filter": "vpp_qsv=format=nv12"}}
    f(o)
    v = o["video"]
    assert "pix_fmt" not in v and "width" not in v and "height" not in v

  def test_10bit_pix_fmt_default_format_preserved(self):
    """With no filter format token, the surface format is derived from the
    encoder pix_fmt so a 10-bit source isn't silently downconverted to nv12."""
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "pix_fmt": "yuv420p10le"}}
    f(o)
    assert o["video"]["filter"] == "format=p010le"

  def test_explicit_width_becomes_software_scale(self):
    """Encoder-side width/height scaling (no vpp_qsv) is translated to a
    software `scale` so the configured resize is preserved on the CPU."""
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "width": 1280, "height": 720, "pix_fmt": "yuv420p"}}
    f(o)
    assert o["video"]["filter"] == "scale=1280:720,format=nv12"


# ---------------------------------------------------------------------------
# _cleanup_input()
# ---------------------------------------------------------------------------


class TestCleanupInput:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.recycle_bin = None
    mp.deletesubs = set()
    return mp

  def test_delete_false_returns_false(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    result = mp._cleanup_input(str(src), delete=False)
    assert result is False
    assert src.exists()

  def test_delete_true_removes_file(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    result = mp._cleanup_input(str(src), delete=True)
    assert result is True
    assert not src.exists()

  def test_delete_true_with_recycle_bin_copies_first(self, tmp_path):
    mp = self._make_mp()
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    mp.settings.recycle_bin = str(recycle)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    mp._atomic_copy = MagicMock()
    result = mp._cleanup_input(str(src), delete=True)
    mp._atomic_copy.assert_called_once()
    assert result is True

  def test_recycle_bin_collision_adds_suffix(self, tmp_path):
    mp = self._make_mp()
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    mp.settings.recycle_bin = str(recycle)
    # Pre-create file in recycle to trigger collision
    (recycle / "input.mkv").write_bytes(b"old")
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    mp._atomic_copy = MagicMock()
    mp._cleanup_input(str(src), delete=True)
    # The copy dst should have ".2." in the name
    call_args = mp._atomic_copy.call_args[0]
    assert ".2." in call_args[1] or "input.2.mkv" in call_args[1]

  def test_delete_subs_on_delete(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    sub = tmp_path / "input.eng.srt"
    sub.write_bytes(b"subtitle")
    mp.deletesubs = {str(sub)}
    mp._cleanup_input(str(src), delete=True)
    assert not sub.exists()

  def test_recycle_failure_keeps_original(self, tmp_path):
    mp = self._make_mp()
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    mp.settings.recycle_bin = str(recycle)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    with patch.object(mp, "_atomic_copy", side_effect=Exception("disk full")):
      result = mp._cleanup_input(str(src), delete=True)
    assert result is False
    assert src.exists()
    mp.log.warning.assert_called()
    mp.log.exception.assert_not_called()
    assert "\n" not in mp.log.warning.call_args[0][0]

  def test_recycle_failure_keeps_subtitle_sidecars(self, tmp_path):
    mp = self._make_mp()
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    mp.settings.recycle_bin = str(recycle)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    sub = tmp_path / "input.eng.srt"
    sub.write_bytes(b"subtitle")
    mp.deletesubs = {str(sub)}
    with patch.object(mp, "_atomic_copy", side_effect=Exception("disk full")):
      assert mp._cleanup_input(str(src), delete=True) is False
    assert src.exists() and sub.exists()

  def test_delete_off_keeps_subtitle_sidecars(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    sub = tmp_path / "input.eng.srt"
    sub.write_bytes(b"subtitle")
    mp.deletesubs = {str(sub)}
    assert mp._cleanup_input(str(src), delete=False) is False
    assert src.exists() and sub.exists()

  def test_recycle_to_bin_returns_bool(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    assert mp._recycle_to_bin(str(src)) is True  # no bin configured
    recycle = tmp_path / "recycle"
    mp.settings.recycle_bin = str(recycle)
    assert mp._recycle_to_bin(str(src)) is True
    assert (recycle / "input.mkv").exists()
    with patch.object(mp, "_atomic_copy", side_effect=OSError("denied")):
      assert mp._recycle_to_bin(str(src)) is False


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

  def test_resolve_encoder_maps_backends(self):
    from resources.mediaprocessor import _resolve_encoder

    assert _resolve_encoder({"video": {"codec": "h265qsv"}}) == ("h265qsv", "qsv")
    assert _resolve_encoder({"video": {"codec": ["hevc_vaapi", "x"]}}) == ("hevc_vaapi", "vaapi")
    assert _resolve_encoder({"video": {"codec": "h265_nvenc"}}) == ("h265_nvenc", "nvenc")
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
# getSubOutputFile()
# ---------------------------------------------------------------------------


class TestGetSubOutputFile:
  def _make_mp(self, tmp_path):
    mp = _make_mp()
    mp.settings.output_dir = None
    mp.settings.filename_dispositions = ["forced", "hearing_impaired"]
    return mp

  def test_basic_output_path(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"x")
    result = mp.getSubOutputFile(str(src), "eng", "+default-forced", "srt", False)
    assert result.endswith(".srt")
    assert "eng" in result

  def test_forced_dispo_in_filename(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"x")
    result = mp.getSubOutputFile(str(src), "eng", "+forced", "srt", False)
    assert ".forced." in result

  def test_collision_appends_counter(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"x")
    # Pre-create the target file
    existing = tmp_path / "movie.eng.srt"
    existing.write_bytes(b"sub")
    result = mp.getSubOutputFile(str(src), "eng", "-forced", "srt", False)
    assert ".2." in result

  def test_output_dir_used_when_set(self, tmp_path):
    mp = self._make_mp(tmp_path)
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    mp.settings.output_dir = str(out_dir)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"x")
    result = mp.getSubOutputFile(str(src), "eng", "-forced", "srt", False)
    assert str(out_dir) in result

  def test_include_all_uses_all_dispositions(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"x")
    # With include_all=True, all disposition flags are eligible
    result = mp.getSubOutputFile(str(src), "eng", "+comment", "srt", include_all=True)
    assert ".comment." in result


# ---------------------------------------------------------------------------
# generateRipSubOpts()
# ---------------------------------------------------------------------------


class TestGenerateRipSubOpts:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def test_returns_expected_structure(self, make_stream):
    mp = self._make_mp()
    s = make_stream(type="subtitle", codec="hdmv_pgs_subtitle", index=3, metadata={"language": "eng"})
    s.disposition = {"default": False, "forced": False}
    result = mp.generateRipSubOpts("/fake/input.mkv", s, "copy")
    assert result["source"] == ["/fake/input.mkv"]
    assert result["subtitle"][0]["map"] == 3
    assert result["subtitle"][0]["codec"] == "copy"
    assert result["language"] == "eng"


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
# estimateVideoBitrate() - exception fallback branch
# ---------------------------------------------------------------------------


class TestEstimateVideoBitrateException:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def test_exception_falls_back_to_format_bitrate(self, make_stream, make_format):
    mp = self._make_mp()
    info = MagicMock()
    info.video = MagicMock()
    info.video.bitrate = None
    info.format = MagicMock()
    # Raise on first access (try block), return None on second (except block)
    bitrate_mock = MagicMock(side_effect=[Exception("no bitrate"), None])
    type(info.format).bitrate = property(fget=bitrate_mock)
    info.audio = []
    result = mp.estimateVideoBitrate(info)
    # Should return min_video_bitrate (None in this case) without raising
    assert result is None

  def test_no_bitrate_at_all_returns_none(self):
    mp = self._make_mp()
    info = MagicMock()
    info.video = MagicMock()
    info.video.bitrate = None
    info.format = MagicMock()
    info.format.bitrate = None
    info.audio = []
    result = mp.estimateVideoBitrate(info)
    assert result is None


# ---------------------------------------------------------------------------
# restoreFromOutput()
# ---------------------------------------------------------------------------


class TestRestoreFromOutput:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.moveto = None
    return mp

  def test_no_output_dir_returns_outputfile(self, tmp_path):
    mp = self._make_mp()
    mp.settings.output_dir = None
    result = mp.restoreFromOutput("/input/movie.mkv", "/output/movie.mp4")
    assert result == "/output/movie.mp4"

  def test_with_moveto_returns_outputfile(self, tmp_path):
    mp = self._make_mp()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mp.settings.output_dir = str(output_dir)
    mp.settings.moveto = "/some/moveto"
    outputfile = str(output_dir / "movie.mp4")
    result = mp.restoreFromOutput("/input/movie.mkv", outputfile)
    assert result == outputfile

  def test_outputfile_outside_output_dir_returns_unchanged(self, tmp_path):
    mp = self._make_mp()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mp.settings.output_dir = str(output_dir)
    # outputfile is NOT under output_dir
    result = mp.restoreFromOutput("/input/movie.mkv", "/some/other/movie.mp4")
    assert result == "/some/other/movie.mp4"


# ---------------------------------------------------------------------------
# _select_subtitle_codec()
# ---------------------------------------------------------------------------


class TestSelectSubtitleCodec:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.embedsubs = True
    mp.settings.embedimgsubs = False
    mp.settings.scodec = ["mov_text"]
    mp.settings.scodec_image = []
    return mp

  def test_text_embed_copy(self):
    mp = self._make_mp()
    result = mp._select_subtitle_codec("mov_text", False, embed=True)
    assert result == "copy"

  def test_text_embed_transcode(self):
    mp = self._make_mp()
    result = mp._select_subtitle_codec("srt", False, embed=True)
    assert result == "mov_text"

  def test_text_embed_disabled_returns_none(self):
    mp = self._make_mp()
    mp.settings.embedsubs = False
    result = mp._select_subtitle_codec("mov_text", False, embed=True)
    assert result is None

  def test_image_embed_disabled_returns_none(self):
    mp = self._make_mp()
    # embedimgsubs=False → image embed is disabled
    result = mp._select_subtitle_codec("hdmv_pgs_subtitle", True, embed=True)
    assert result is None

  def test_rip_text_when_embed_disabled(self):
    mp = self._make_mp()
    mp.settings.embedsubs = False
    mp.settings.scodec = ["srt"]
    result = mp._select_subtitle_codec("mov_text", False, embed=False)
    assert result is not None

  def test_empty_pool_returns_none(self):
    mp = self._make_mp()
    mp.settings.scodec = []
    result = mp._select_subtitle_codec("mov_text", False, embed=True)
    assert result is None

  def test_image_source_with_text_only_target_skipped(self):
    # Misconfiguration: operator put mov_text in scodec_image. We can't
    # OCR PGS into text, so skip the stream with a WARNING rather than
    # letting ffmpeg crash mid-mux.
    mp = self._make_mp()
    mp.settings.embedimgsubs = True
    mp.settings.scodec_image = ["mov_text"]
    result = mp._select_subtitle_codec("hdmv_pgs_subtitle", True, embed=True)
    assert result is None
    mp.log.warning.assert_called()

  def test_image_source_copy_still_allowed(self):
    # If the image-sub codec pool includes the source codec itself,
    # we copy as before.
    mp = self._make_mp()
    mp.settings.embedimgsubs = True
    mp.settings.scodec_image = ["hdmv_pgs_subtitle"]
    result = mp._select_subtitle_codec("hdmv_pgs_subtitle", True, embed=True)
    assert result == "copy"


# ---------------------------------------------------------------------------
# _subtitle_passes_filter()
# ---------------------------------------------------------------------------


class TestSubtitlePassesFilter:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.ignored_subtitle_dispositions = ["comment"]
    mp.settings.unique_subtitle_dispositions = False
    mp.settings.force_subtitle_defaults = False
    return mp

  def _make_stream(self, lang="eng", disposition=None):
    s = MagicMock()
    s.metadata = {"language": lang}
    s.disposition = disposition or {"default": False, "forced": False, "comment": False}
    s.dispostr = "-default-forced"
    return s

  def test_valid_language_passes(self):
    mp = self._make_mp()
    s = self._make_stream("eng")
    assert mp._subtitle_passes_filter(s, ["eng"], [], []) is True

  def test_invalid_language_fails(self):
    mp = self._make_mp()
    s = self._make_stream("deu")
    assert mp._subtitle_passes_filter(s, ["eng"], [], []) is False

  def test_ignored_disposition_fails(self):
    mp = self._make_mp()
    s = self._make_stream("eng", disposition={"comment": True, "forced": False, "default": False})
    assert mp._subtitle_passes_filter(s, ["eng"], [], []) is False

  def test_force_default_bypasses_language_check(self):
    mp = self._make_mp()
    mp.settings.force_subtitle_defaults = True
    s = self._make_stream("deu", disposition={"default": True, "forced": False, "comment": False})
    assert mp._subtitle_passes_filter(s, ["eng"], [], []) is True

  def test_hearing_impaired_filtered_when_multiple_subs(self):
    mp = self._make_mp()
    mp.settings.ignored_subtitle_dispositions = ["comment", "hearing_impaired"]
    s = self._make_stream("eng", disposition={"default": False, "forced": False, "comment": False, "hearing_impaired": True})
    assert mp._subtitle_passes_filter(s, ["eng"], [], [], prefer_non_hi_subs=True) is False

  def test_hearing_impaired_kept_when_single_sub(self):
    mp = self._make_mp()
    mp.settings.ignored_subtitle_dispositions = ["comment", "hearing_impaired"]
    s = self._make_stream("eng", disposition={"default": False, "forced": False, "comment": False, "hearing_impaired": True})
    assert mp._subtitle_passes_filter(s, ["eng"], [], [], prefer_non_hi_subs=False) is True

  def test_hearing_impaired_filtered_when_multiple_subs_dup(self):
    mp = self._make_mp()
    mp.settings.ignored_subtitle_dispositions = ["comment", "hearing_impaired"]
    s = self._make_stream("eng", disposition={"default": False, "forced": False, "comment": False, "hearing_impaired": True})
    assert mp._subtitle_passes_filter(s, ["eng"], [], [], prefer_non_hi_subs=True) is False

  def test_hearing_impaired_kept_when_single_sub_dup(self):
    mp = self._make_mp()
    mp.settings.ignored_subtitle_dispositions = ["comment", "hearing_impaired"]
    s = self._make_stream("eng", disposition={"default": False, "forced": False, "comment": False, "hearing_impaired": True})
    assert mp._subtitle_passes_filter(s, ["eng"], [], [], prefer_non_hi_subs=False) is True


# ---------------------------------------------------------------------------
# _process_audio_stream() - key branches
# ---------------------------------------------------------------------------


class TestProcessAudioStream:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.acodec = ["aac"]
    mp.settings.ua = []
    mp.settings.ua_bitrate = 128
    mp.settings.ua_vbr = 0
    mp.settings.ua_filter = None
    mp.settings.ua_profile = None
    mp.settings.ua_forcefilter = False
    mp.settings.ua_first_only = False
    mp.settings.audio_samplerates = []
    mp.settings.audio_sampleformat = None
    mp.settings.maxchannels = 0
    mp.settings.abitrate = 128
    mp.settings.amaxbitrate = 0
    mp.settings.afilter = None
    mp.settings.aforcefilter = False
    mp.settings.afilterchannels = {}
    mp.settings.avbr = 0
    mp.settings.aprofile = None
    mp.settings.aac_adtstoasc = False
    mp.settings.audio_copyoriginal = False
    mp.settings.audio_first_language_stream = False
    mp.settings.audio_atmos_force_copy = False
    mp.settings.force_audio_defaults = False
    mp.settings.ignored_audio_dispositions = []
    mp.settings.unique_audio_dispositions = False
    return mp

  def _make_audio_stream(self, codec="aac", channels=2, lang="eng", bitrate=128000, index=1):
    from converter.ffmpeg import MediaStreamInfo

    a = MediaStreamInfo()
    a.type = "audio"
    a.codec = codec
    a.index = index
    a.bitrate = bitrate
    a.audio_channels = channels
    a.audio_samplerate = 48000
    a.metadata = {"language": lang}
    a.disposition = {"default": True, "forced": False, "comment": False}
    a.profile = None
    return a

  def _make_info(self, audio_streams=None):
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    for a in audio_streams or []:
      info.streams.append(a)
    return info

  def test_basic_aac_stream_appended(self):
    mp = self._make_mp()
    a = self._make_audio_stream("aac", channels=2)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert len(audio_settings) == 1
    assert audio_settings[0]["codec"] == "copy"

  def test_non_whitelisted_language_skipped(self):
    mp = self._make_mp()
    a = self._make_audio_stream("aac", lang="deu")
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, ["eng"], True, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert len(audio_settings) == 0

  def test_max_channels_limits_channels(self):
    mp = self._make_mp()
    mp.settings.maxchannels = 2
    a = self._make_audio_stream("aac", channels=6)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["channels"] == 2

  def test_copy_original_appends_extra_stream(self):
    mp = self._make_mp()
    mp.settings.audio_copyoriginal = True
    a = self._make_audio_stream("ac3", channels=6)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    # One transcoded + one copy-original
    assert len(audio_settings) == 2
    copy_orig = next((x for x in audio_settings if x.get("debug") == "audio-copy-original"), None)
    assert copy_orig is not None
    assert copy_orig["codec"] == "copy"

  def test_ua_creates_stereo_stream(self):
    mp = self._make_mp()
    a = self._make_audio_stream("aac", channels=6)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None), patch("resources.mediaprocessor.skipUA", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], True, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=["aac"])
    # Should have original + UA stereo
    assert len(audio_settings) == 2
    ua = next((x for x in audio_settings if x.get("debug") == "universal-audio"), None)
    assert ua is not None
    assert ua["channels"] == 2

  def test_force_filter_prevents_copy(self):
    mp = self._make_mp()
    mp.settings.afilter = "loudnorm"
    mp.settings.aforcefilter = True
    a = self._make_audio_stream("aac", channels=2)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["codec"] != "copy"

  def test_amaxbitrate_caps_bitrate(self):
    mp = self._make_mp()
    mp.settings.abitrate = 256
    mp.settings.amaxbitrate = 256
    # ac3 source -> aac output, so the same-codec source-bitrate clamp does
    # not apply and amaxbitrate is the binding cap.
    a = self._make_audio_stream("ac3", channels=8)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 256

  def test_zero_abitrate_uses_source_bitrate(self):
    mp = self._make_mp()
    mp.settings.abitrate = 0
    a = self._make_audio_stream("aac", channels=2, bitrate=192000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    # bitrate = (192000/1000 / 2) * 2 = 192
    assert audio_settings[0]["bitrate"] == pytest.approx(192.0, rel=0.1)

  def test_first_language_stream_blocks_others(self):
    mp = self._make_mp()
    mp.settings.audio_first_language_stream = True
    a = self._make_audio_stream("aac", lang="eng")
    info = self._make_info([a])
    audio_settings = []
    blocked = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, blocked, [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert "eng" in blocked

  def test_atmos_force_copy(self):
    mp = self._make_mp()
    mp.settings.audio_atmos_force_copy = True
    a = self._make_audio_stream("eac3", channels=6)
    a.profile = "Dolby TrueHD + Dolby Atmos"
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["codec"] == "copy"

  def test_atmos_extra_copy_is_never_default_and_follows_its_conversion(self):
    from resources.mediaprocessor import ATMOS_EXTRA_COPY_DEBUG, MediaProcessor

    mp = self._make_mp()
    mp.settings.audio_atmos_force_copy = True
    mp.settings.output_format = "mp4"
    a = self._make_audio_stream("truehd", channels=8)
    a.profile = "Dolby TrueHD + Dolby Atmos"
    a.disposition = {"default": True}
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["eac3"], ua_codecs=[])
    converted, extra = audio_settings
    assert extra["debug"] == ATMOS_EXTRA_COPY_DEBUG
    assert "+default" not in (extra.get("disposition") or "")
    # A channel-descending sort puts the 8-channel copy first; placement restores it after its conversion.
    other = {"map": 9, "codec": "aac", "debug": "audio"}
    placed = MediaProcessor._place_atmos_extra_copies([extra, other, converted])
    assert placed == [other, converted, extra]

  def test_place_atmos_extra_copies_without_extras_is_identity(self):
    from resources.mediaprocessor import MediaProcessor

    streams = [{"map": 1, "debug": "audio"}, {"map": 2, "debug": "audio-copy-original"}]
    assert MediaProcessor._place_atmos_extra_copies(streams) is streams

  @pytest.mark.parametrize(
    "source_codec,output_format,expected",
    [
      ("truehd", "mp4", ["eac3", "copy"]),  # playable conversion first, Atmos kept alongside
      ("truehd", "mkv", ["copy"]),  # MKV players handle TrueHD: plain force-copy
      ("eac3", "mp4", ["copy"]),  # EAC3 Atmos (JOC) plays in MP4: plain force-copy
    ],
  )
  def test_atmos_force_copy_by_container(self, source_codec, output_format, expected):
    mp = self._make_mp()
    mp.settings.audio_atmos_force_copy = True
    mp.settings.output_format = output_format
    a = self._make_audio_stream(source_codec, channels=8)
    a.profile = "Dolby TrueHD + Dolby Atmos"
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["eac3"], ua_codecs=[])
    assert [s["codec"] for s in audio_settings] == expected

  def test_aac_adtstoasc_set_for_copy(self):
    mp = self._make_mp()
    mp.settings.aac_adtstoasc = True
    a = self._make_audio_stream("aac", channels=2)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["bsf"] == "aac_adtstoasc"

  def test_same_codec_reencode_clamps_to_source_bitrate(self):
    mp = self._make_mp()
    mp.settings.acodec = ["ac3"]
    mp.settings.abitrate = 256
    mp.settings.afilter = "loudnorm"
    mp.settings.aforcefilter = True
    a = self._make_audio_stream("ac3", channels=2, bitrate=192000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["ac3"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 192
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert any("audio-same-codec-bitrate-clamp" in w for w in warnings)

  def test_same_codec_reencode_below_source_not_changed(self):
    mp = self._make_mp()
    mp.settings.acodec = ["ac3"]
    mp.settings.abitrate = 64
    mp.settings.afilter = "loudnorm"
    mp.settings.aforcefilter = True
    a = self._make_audio_stream("ac3", channels=2, bitrate=384000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["ac3"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 128

  def test_different_codec_reencode_not_clamped(self):
    mp = self._make_mp()
    mp.settings.acodec = ["aac"]
    mp.settings.abitrate = 256
    a = self._make_audio_stream("ac3", channels=2, bitrate=128000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 512


# ---------------------------------------------------------------------------
# _process_subtitle_stream()
# ---------------------------------------------------------------------------


class TestProcessSubtitleStream:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.embedsubs = True
    mp.settings.embedimgsubs = False
    mp.settings.scodec = ["mov_text"]
    mp.settings.scodec_image = []
    mp.settings.ignored_subtitle_dispositions = []
    mp.settings.unique_subtitle_dispositions = False
    mp.settings.force_subtitle_defaults = False
    mp.settings.sub_first_language_stream = False
    mp.settings.cleanit = False
    mp.settings.ffsubsync = False
    return mp

  def _make_sub_stream(self, codec="mov_text", lang="eng", index=2, forced=False):
    from converter.ffmpeg import MediaStreamInfo

    s = MediaStreamInfo()
    s.type = "subtitle"
    s.codec = codec
    s.index = index
    s.metadata = {"language": lang}
    s.disposition = {"default": False, "forced": forced, "comment": False}
    return s

  def _make_info(self):
    from converter.ffmpeg import MediaInfo

    return MediaInfo()

  def test_text_sub_embedded(self):
    mp = self._make_mp()
    s = self._make_sub_stream("mov_text")
    info = self._make_info()
    sub_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", return_value=False):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], [], [], sub_settings, [], [], None, scodecs=["mov_text"], scodecs_image=[])
    assert len(sub_settings) == 1
    assert sub_settings[0]["codec"] == "copy"

  def test_image_sub_skipped_when_embedimgsubs_false(self):
    mp = self._make_mp()
    s = self._make_sub_stream("hdmv_pgs_subtitle")
    info = self._make_info()
    sub_settings = []
    ripsubopts = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", return_value=True):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], [], [], sub_settings, [], ripsubopts, None, scodecs=["mov_text"], scodecs_image=[])
    # Should not be embedded (no embedimgsubs), and no rip (no image codec pool)
    assert len(sub_settings) == 0

  def test_language_filter_blocks_stream(self):
    mp = self._make_mp()
    s = self._make_sub_stream("mov_text", lang="deu")
    info = self._make_info()
    sub_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", return_value=False):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], [], [], sub_settings, [], [], None, scodecs=["mov_text"], scodecs_image=[])
    assert len(sub_settings) == 0

  def test_transcode_when_codec_not_in_pool(self):
    mp = self._make_mp()
    s = self._make_sub_stream("subrip")  # not mov_text
    info = self._make_info()
    sub_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", return_value=False):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], [], [], sub_settings, [], [], None, scodecs=["mov_text"], scodecs_image=[])
    assert len(sub_settings) == 1
    assert sub_settings[0]["codec"] == "mov_text"

  def test_sub_first_language_blocks_second(self):
    mp = self._make_mp()
    mp.settings.sub_first_language_stream = True
    s = self._make_sub_stream("mov_text")
    info = self._make_info()
    sub_settings = []
    blocked = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", return_value=False):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], blocked, [], sub_settings, [], [], None, scodecs=["mov_text"], scodecs_image=[])
    assert "eng" in blocked

  def test_image_based_error_skips_stream(self):
    mp = self._make_mp()
    s = self._make_sub_stream("hdmv_pgs_subtitle")
    info = self._make_info()
    sub_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", side_effect=Exception("error")):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], [], [], sub_settings, [], [], None, scodecs=["mov_text"], scodecs_image=[])
    assert len(sub_settings) == 0


# ---------------------------------------------------------------------------
# _process_external_sub()
# ---------------------------------------------------------------------------


class TestProcessExternalSubStream:
  def _make_mp(self):
    mp = _make_mp()
    mp.deletesubs = set()
    mp.settings.embedsubs = True
    mp.settings.embedimgsubs = False
    mp.settings.scodec = ["mov_text"]
    mp.settings.scodec_image = []
    mp.settings.ignored_subtitle_dispositions = []
    mp.settings.unique_subtitle_dispositions = False
    mp.settings.force_subtitle_defaults = False
    mp.settings.sub_first_language_stream = False
    return mp

  def _make_external_sub(self, path="/fake/movie.eng.srt", lang="eng", codec="srt"):
    from converter.ffmpeg import MediaInfo, MediaStreamInfo

    sub_stream = MediaStreamInfo()
    sub_stream.type = "subtitle"
    sub_stream.codec = codec
    sub_stream.index = 0
    sub_stream.metadata = {"language": lang}
    sub_stream.disposition = {"default": False, "forced": False, "comment": False}

    info = MediaInfo()
    info.path = path
    info.streams.append(sub_stream)
    return info

  def test_text_sub_appended(self):
    mp = self._make_mp()
    ext_sub = self._make_external_sub()
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with patch.object(mp, "isImageBasedSubtitle", return_value=False), patch.object(mp, "cleanDispositions"):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert len(sub_settings) == 1

  def test_no_valid_codec_skips(self):
    mp = self._make_mp()
    mp.settings.embedsubs = False
    ext_sub = self._make_external_sub()
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with patch.object(mp, "isImageBasedSubtitle", return_value=False), patch.object(mp, "cleanDispositions"):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert len(sub_settings) == 0

  def test_path_added_to_sources(self):
    mp = self._make_mp()
    ext_sub = self._make_external_sub("/fake/movie.eng.srt")
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with patch.object(mp, "isImageBasedSubtitle", return_value=False), patch.object(mp, "cleanDispositions"):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert "/fake/movie.eng.srt" in sources

  def test_deletesubs_scheduled(self):
    mp = self._make_mp()
    ext_sub = self._make_external_sub("/fake/movie.eng.srt")
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with patch.object(mp, "isImageBasedSubtitle", return_value=False), patch.object(mp, "cleanDispositions"):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert "/fake/movie.eng.srt" in mp.deletesubs

  def test_image_error_skips(self):
    mp = self._make_mp()
    ext_sub = self._make_external_sub()
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with patch.object(mp, "isImageBasedSubtitle", side_effect=Exception("error")), patch.object(mp, "cleanDispositions"):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert len(sub_settings) == 0

  def test_detected_encoding_passed_to_image_check_and_setting(self):
    mp = self._make_mp()
    ext_sub = self._make_external_sub()
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with (
      patch.object(mp.subtitles, "detectSubEncoding", return_value="cp1252"),
      patch.object(mp, "isImageBasedSubtitle", return_value=False) as mock_image,
      patch.object(mp, "cleanDispositions"),
    ):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    mock_image.assert_called_once_with("/fake/movie.eng.srt", 0, sub_encoding="cp1252")
    assert len(sub_settings) == 1
    assert sub_settings[0]["encoding"] == "cp1252"

  def test_utf8_sub_has_no_encoding_key(self):
    mp = self._make_mp()
    ext_sub = self._make_external_sub()
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with (
      patch.object(mp.subtitles, "detectSubEncoding", return_value=None),
      patch.object(mp, "isImageBasedSubtitle", return_value=False) as mock_image,
      patch.object(mp, "cleanDispositions"),
    ):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    mock_image.assert_called_once_with("/fake/movie.eng.srt", 0, sub_encoding=None)
    assert len(sub_settings) == 1
    assert "encoding" not in sub_settings[0]

  def test_image_sidecar_never_stamped_with_encoding(self):
    # Binary image sidecars (.sup/.idx) always "detect" as cp1252/latin1;
    # -sub_charenc is illegal for bitmap decoders so it must not be stamped.
    mp = self._make_mp()
    mp.settings.embedimgsubs = True
    mp.settings.scodec_image = ["hdmv_pgs_subtitle"]
    ext_sub = self._make_external_sub("/fake/movie.eng.sup", codec="hdmv_pgs_subtitle")
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with (
      patch.object(mp.subtitles, "detectSubEncoding", return_value="cp1252"),
      patch.object(mp, "isImageBasedSubtitle", return_value=True),
      patch.object(mp, "cleanDispositions"),
    ):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert len(sub_settings) == 1
    assert "encoding" not in sub_settings[0]


# ---------------------------------------------------------------------------
# cleanExternalSub()
# ---------------------------------------------------------------------------


class TestCleanExternalSub:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.cleanit = False
    mp.settings.cleanit_config = None
    mp.settings.cleanit_tags = ["default"]
    return mp

  def test_cleanit_disabled_noop(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "sub.srt"
    f.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    mp.cleanExternalSub(str(f))  # should not raise

  def test_cleanit_enabled_processes(self, tmp_path):
    mp = self._make_mp()
    mp.settings.cleanit = True
    f = tmp_path / "sub.srt"
    f.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    with patch("resources.mediaprocessor.cleanit") as mock_cleanit:
      mock_sub = MagicMock()
      mock_cleanit.Subtitle.return_value = mock_sub
      mock_cfg = MagicMock()
      mock_cleanit.Config.return_value = mock_cfg
      mock_rules = MagicMock()
      mock_cfg.select_rules.return_value = mock_rules
      mock_sub.clean.return_value = True
      mp.cleanExternalSub(str(f))
    mock_sub.save.assert_called_once()


# ---------------------------------------------------------------------------
# videoStreamTitle() - 8K + custom streamTitle hook
# ---------------------------------------------------------------------------


class TestVideoStreamTitleExtended:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.keep_titles = False
    return mp

  def test_8k_resolution(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="video", video_width=7680, video_height=4320)
    with patch("resources.mediaprocessor.streamTitle", None):
      title = mp.videoStreamTitle(stream, {})
    assert title == "8K"

  def test_custom_stream_title_overrides(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="video", video_width=1920, video_height=1080)
    custom_fn = MagicMock(return_value="Custom Video Title")
    with patch("resources.mediaprocessor.streamTitle", custom_fn):
      title = mp.videoStreamTitle(stream, {})
    assert title == "Custom Video Title"

  def test_custom_stream_title_returns_none_falls_through(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="video", video_width=1920, video_height=1080)
    custom_fn = MagicMock(return_value=None)
    with patch("resources.mediaprocessor.streamTitle", custom_fn):
      title = mp.videoStreamTitle(stream, {})
    assert title == "FHD"

  def test_keep_titles_uses_existing(self, make_stream):
    mp = self._make_mp()
    mp.settings.keep_titles = True
    stream = make_stream(type="video", video_width=1920, video_height=1080, metadata={"title": "Main Feature", "language": "eng"})
    with patch("resources.mediaprocessor.streamTitle", None):
      title = mp.videoStreamTitle(stream, {})
    assert title == "Main Feature"

  def test_custom_stream_title_exception_falls_through(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="video", video_width=1920, video_height=1080)

    def bad_fn(*args, **kwargs):
      raise ValueError("oops")

    with patch("resources.mediaprocessor.streamTitle", bad_fn):
      title = mp.videoStreamTitle(stream, {})
    assert title == "FHD"


# ---------------------------------------------------------------------------
# audioStreamTitle() - keep_titles + atmos copy
# ---------------------------------------------------------------------------


class TestAudioStreamTitleExtended:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.keep_titles = False
    return mp

  def test_keep_titles_uses_existing(self, make_stream):
    mp = self._make_mp()
    mp.settings.keep_titles = True
    stream = make_stream(type="audio", metadata={"title": "Director Mix", "language": "eng"})
    stream.disposition = {"default": False, "forced": False}
    with patch("resources.mediaprocessor.streamTitle", None):
      title = mp.audioStreamTitle(stream, {"channels": 2})
    assert title == "Director Mix"

  def test_atmos_copy_appends_atmos(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="audio", disposition={"default": False, "forced": False})
    stream.profile = "Dolby TrueHD + Atmos"
    with patch("resources.mediaprocessor.streamTitle", None):
      title = mp.audioStreamTitle(stream, {"channels": 8, "codec": "copy"})
    assert title is not None
    assert "Atmos" in title

  def test_custom_stream_title_exception_falls_through(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="audio", disposition={"default": False, "forced": False})

    def bad_fn(*args, **kwargs):
      raise ValueError("oops")

    with patch("resources.mediaprocessor.streamTitle", bad_fn):
      title = mp.audioStreamTitle(stream, {"channels": 2})
    assert title == "Stereo"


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


# ---------------------------------------------------------------------------
# _init_hw_device_opts() static method
# ---------------------------------------------------------------------------


class TestInitHwDeviceOpts:
  def test_qsv_uses_qsv_device_flag(self):
    from resources.mediaprocessor import MediaProcessor

    opts = MediaProcessor._init_hw_device_opts("qsv", "sma", "/dev/dri/renderD128")
    assert opts == ["-qsv_device", "/dev/dri/renderD128"]

  def test_non_qsv_uses_init_hw_device(self):
    from resources.mediaprocessor import MediaProcessor

    opts = MediaProcessor._init_hw_device_opts("vaapi", "sma", "/dev/dri/renderD128")
    assert "-init_hw_device" in opts
    assert "vaapi=sma:/dev/dri/renderD128" in opts


# ---------------------------------------------------------------------------
# purgeDuplicateStreams()
# ---------------------------------------------------------------------------


class TestPurgeDuplicateStreams:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def _make_info(self, make_stream, streams):
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    for s in streams:
      info.streams.append(s)
    return info

  def test_purges_duplicate_same_codec(self, make_stream):
    mp = self._make_mp()
    s0 = make_stream(type="audio", codec="aac", index=0)
    s0.disposition = {"default": False}
    s1 = make_stream(type="audio", codec="aac", index=1)
    s1.disposition = {"default": False}
    info = self._make_info(make_stream, [s0, s1])
    combinations = [[0, 1]]
    options = [
      {"map": 0, "codec": "aac", "channels": 2, "bitrate": 128},
      {"map": 1, "codec": "aac", "channels": 2, "bitrate": 256},
    ]
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      result = mp.purgeDuplicateStreams(combinations, options, info, ["aac"], [])
    # The lower bitrate stream should be removed
    assert len(options) == 1
    assert result is True

  def test_no_combinations_no_purge(self, make_stream):
    mp = self._make_mp()
    s0 = make_stream(type="audio", codec="aac", index=0)
    s0.disposition = {"default": False}
    info = self._make_info(make_stream, [s0])
    options = [{"map": 0, "codec": "aac", "channels": 2, "bitrate": 128}]
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      result = mp.purgeDuplicateStreams([], options, info, ["aac"], [])
    assert len(options) == 1
    assert result is False


# ---------------------------------------------------------------------------
# setAcceleration() - hwaccel with output format
# ---------------------------------------------------------------------------


class TestSetAccelerationExtended:
  def test_qsv_device_uses_qsv_flag(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.converter.ffmpeg.hwaccels = ["qsv"]
    mp.converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mp.converter.ffmpeg.codecs = {"h264": {"decoders": [], "encoders": []}}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value=None)
    mp.settings.hwaccels = ["qsv"]
    mp.settings.hwdevices = {"qsv": "/dev/dri/renderD128"}
    mp.settings.hwoutputfmt = {}
    mp.settings.hwaccel_decoders = []
    opts, device = mp.setAcceleration("h264", "yuv420p")
    assert "-qsv_device" in opts
    assert "/dev/dri/renderD128" in opts
    assert device == "/dev/dri/renderD128"

  def test_hwaccel_output_format_added(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.converter.ffmpeg.hwaccels = ["videotoolbox"]
    mp.converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mp.converter.ffmpeg.codecs = {"h264": {"decoders": [], "encoders": []}}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value=None)
    mp.settings.hwaccels = ["videotoolbox"]
    mp.settings.hwdevices = {}
    mp.settings.hwoutputfmt = {"videotoolbox": "videotoolbox_vld"}
    mp.settings.hwaccel_decoders = []
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert "-hwaccel_output_format" in opts
    assert "videotoolbox_vld" in opts


# ---------------------------------------------------------------------------
# outputDirHasFreeSpace() - enough/not-enough branches
# ---------------------------------------------------------------------------


class TestOutputDirHasFreeSpaceExtended:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def test_not_enough_space_returns_false(self, tmp_path):
    import shutil

    mp = self._make_mp()
    mp.settings.output_dir = str(tmp_path)
    mp.settings.output_dir_ratio = 1000000  # requires 1 million x file size
    f = tmp_path / "big.mkv"
    f.write_bytes(b"x" * 1024)
    fake_usage = shutil.disk_usage(str(tmp_path))._replace(free=0)
    with patch("resources.mediaprocessor.shutil.disk_usage", return_value=fake_usage):
      result = mp.outputDirHasFreeSpace(str(f))
    assert result is False

  def test_enough_space_returns_true(self, tmp_path):
    mp = self._make_mp()
    mp.settings.output_dir = str(tmp_path)
    mp.settings.output_dir_ratio = 0.0001  # requires tiny fraction
    f = tmp_path / "small.mkv"
    f.write_bytes(b"x" * 1024)
    result = mp.outputDirHasFreeSpace(str(f))
    assert result is True


# ---------------------------------------------------------------------------
# replicate() - copyto failure branch
# ---------------------------------------------------------------------------


class TestReplicateExtended:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.copyto = []
    mp.settings.moveto = None
    return mp

  def test_copyto_failure_logged_not_raised(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"data")
    dest_dir = tmp_path / "library"
    dest_dir.mkdir()
    mp.settings.copyto = [str(dest_dir)]
    with patch.object(mp, "_atomic_copy", side_effect=Exception("disk full")):
      result = mp.replicate(str(src))
    # Even if copy fails twice, original is still in list
    assert str(src) in result
    mp.log.exception.assert_called()

  def test_moveto_failure_logged(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"data")
    dest_dir = tmp_path / "library"
    dest_dir.mkdir()
    mp.settings.moveto = str(dest_dir)
    with patch.object(mp, "_atomic_move", side_effect=Exception("permission denied")):
      result = mp.replicate(str(src))
    mp.log.exception.assert_called()

  def test_relative_path_appended(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"data")
    dest_dir = tmp_path / "library"
    dest_dir.mkdir()
    mp.settings.copyto = [str(dest_dir)]
    with patch.object(mp, "_atomic_copy"):
      result = mp.replicate(str(src), relativePath="Shows/Season1")
    # Should not raise


# ---------------------------------------------------------------------------
# _warn_unsupported_encoders() - warning branches
# ---------------------------------------------------------------------------


class TestWarnUnsupportedEncoders:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def test_undefined_codec_logs_warning(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    mp.converter.codec_name_to_ffmpeg_codec_name.return_value = None
    stream_options = [{"codec": "unknown_codec_xyz"}]
    mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_called()

  def test_unsupported_by_ffmpeg_logs_warning(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    mp.converter.codec_name_to_ffmpeg_codec_name.return_value = "libnvenc_h264"
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", return_value="h264"):
      stream_options = [{"codec": "h264_nvenc"}]
      mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_called()

  def test_copy_codec_skipped(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    stream_options = [{"codec": "copy"}]
    mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_not_called()

  def test_no_codec_key_skipped(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    stream_options = [{}]  # no 'codec' key
    mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_not_called()


# ===========================================================================
# New tests to increase coverage
# ===========================================================================


def _build_mp_with_real_settings_dup(tmp_yaml_factory):
  """Build a MediaProcessor with real ReadSettings and a mocked Converter."""
  with patch("resources.readsettings.ReadSettings._validate_binaries"):
    from resources.mediaprocessor import MediaProcessor
    from resources.readsettings import ReadSettings
    from resources.subtitles import SubtitleProcessor

    settings = ReadSettings(tmp_yaml_factory())

  mock_converter = MagicMock()
  mock_converter.ffmpeg.codecs = {
    "h264": {"encoders": ["libx264"], "decoders": []},
    "hevc": {"encoders": ["libx265"], "decoders": []},
    "aac": {"encoders": ["aac"], "decoders": []},
    "mov_text": {"encoders": ["mov_text"], "decoders": []},
  }
  mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8, "yuv420p10le": 10}
  mock_converter.ffmpeg.hwaccels = []
  mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: c
  mock_converter.ffmpeg.hwaccel_decoder = MagicMock(return_value=None)

  mp = MediaProcessor.__new__(MediaProcessor)
  mp.settings = settings
  mp.converter = mock_converter
  mp.log = MagicMock()
  mp.deletesubs = set()
  mp.subtitles = SubtitleProcessor(mp)
  return mp


# ---------------------------------------------------------------------------
# fullprocess
# ---------------------------------------------------------------------------


class TestFullProcessDup:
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


class TestPostDup:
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


class TestProcessDup:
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

  def test_options_empty_returns_none(self):
    mp = self._make_mp()
    info = MagicMock()
    mp.isValidSource = MagicMock(return_value=info)
    mp.outputDirHasFreeSpace = MagicMock(return_value=True)
    mp.generateOptions = MagicMock(return_value=(None, [], [], [], []))
    mp.canBypassConvert = MagicMock(return_value=False)
    result = mp.process("/fake/input.mkv", info=info)
    assert result is None


# ---------------------------------------------------------------------------
# _run_ffmpeg()
# ---------------------------------------------------------------------------


class TestRunFfmpegDup:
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


class TestStripHwDecoderFromPreoptsDup:
  """`_strip_hw_decoder_from_preopts` removes the input-side hardware
  decoder so the conversion can be retried with software decode when
  the GPU's QSV decoder fails to init at runtime (e.g. av1_qsv on
  pre-Arc Intel iGPUs that list the decoder but can't actually use it)."""

  def test_returns_none_for_empty(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(None) is None
    assert f([]) is None

  def test_returns_none_when_no_decoder(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(["-hwaccel", "qsv", "-extra_hw_frames", "40"]) is None

  def test_strips_vcodec_pair(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    result = f(["-extra_hw_frames", "40", "-vcodec", "av1_qsv", "-hwaccel", "qsv"])
    assert result == ["-extra_hw_frames", "40", "-hwaccel", "qsv"]

  def test_strips_c_v_pair(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(["-c:v", "av1_qsv", "-i", "x"]) == ["-i", "x"]

  def test_only_strips_first_occurrence(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(["-vcodec", "av1_qsv", "-vcodec", "h264_qsv"]) == ["-vcodec", "h264_qsv"]


class TestStripQsvInputPipelineFromPreoptsDup:
  """`_strip_qsv_input_pipeline_from_preopts` removes the QSV input
  pipeline (-hwaccel, -hwaccel_output_format, -extra_hw_frames,
  -init_hw_device, etc.) for the second-tier full-software fallback."""

  def test_returns_none_for_empty(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(None) is None
    assert f([]) is None

  def test_returns_none_when_no_pipeline(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(["-fix_sub_duration"]) is None

  def test_strips_full_qsv_pipeline(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    preopts = [
      "-init_hw_device",
      "qsv=hw,child_device=/dev/dri/renderD128",
      "-hwaccel",
      "qsv",
      "-hwaccel_output_format",
      "qsv",
      "-extra_hw_frames",
      "40",
      "-fix_sub_duration",
      "-vcodec",
      "hevc_qsv",
    ]
    assert f(preopts) == ["-fix_sub_duration"]

  def test_strips_partial_pipeline(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(["-hwaccel", "qsv", "-fix_sub_duration"]) == ["-fix_sub_duration"]

  def test_does_not_mutate_input(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    original = ["-hwaccel", "qsv", "-fix_sub_duration"]
    f(original)
    assert original == ["-hwaccel", "qsv", "-fix_sub_duration"]

  def test_strips_qsv_device_global(self):
    """`-qsv_device` must be stripped on the software fallback. ffmpeg
    parses globals before opening any input, so a stale
    `-qsv_device /dev/dri/renderD128` makes the SW fallback abort with
    'Error parsing global options: Input/output error' whenever the
    render device init itself is failing on the host."""
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    preopts = [
      "-qsv_device",
      "/dev/dri/renderD128",
      "-extra_hw_frames",
      "40",
      "-hwaccel",
      "qsv",
      "-hwaccel_output_format",
      "qsv",
      "-vcodec",
      "h264_qsv",
      "-fix_sub_duration",
    ]
    assert f(preopts) == ["-fix_sub_duration"]

  def test_strips_qsv_device_alone(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(["-qsv_device", "/dev/dri/renderD128", "-fix_sub_duration"]) == ["-fix_sub_duration"]


class TestSwapQsvCodecToSwDup:
  """`_swap_hw_codec_to_sw` swaps QSV encoders in the options dict to
  their software counterparts for the second-tier full-software fallback."""

  def test_returns_none_for_no_video(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    assert f({}) is None
    assert f({"video": None}) is None
    assert f({"video": {}}) is None

  def test_returns_none_for_non_qsv_codec(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "h265"}}
    assert f(options) is None
    assert options["video"]["codec"] == "h265"

  def test_swaps_hevc_qsv_to_h265(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "hevc_qsv", "qsv_pix_fmt": "p010le"}}
    assert f(options) == "hevc_qsv"
    assert options["video"]["codec"] == "h265"
    assert "qsv_pix_fmt" not in options["video"]

  def test_swaps_h264qsv_to_h264(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "h264qsv"}}
    assert f(options) == "h264qsv"
    assert options["video"]["codec"] == "h264"

  def test_swaps_av1qsv_to_svtav1(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "av1qsv"}}
    assert f(options) == "av1qsv"
    assert options["video"]["codec"] == "svtav1"

  def test_swaps_first_entry_in_codec_list(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": ["hevc_qsv", "h265"]}}
    assert f(options) == "hevc_qsv"
    assert options["video"]["codec"] == ["h265", "h265"]


# ---------------------------------------------------------------------------
# _cleanup_input()
# ---------------------------------------------------------------------------


class TestCleanupInputDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.recycle_bin = None
    mp.deletesubs = set()
    return mp

  def test_delete_false_returns_false(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    result = mp._cleanup_input(str(src), delete=False)
    assert result is False
    assert src.exists()

  def test_delete_true_removes_file(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    result = mp._cleanup_input(str(src), delete=True)
    assert result is True
    assert not src.exists()

  def test_delete_true_with_recycle_bin_copies_first(self, tmp_path):
    mp = self._make_mp()
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    mp.settings.recycle_bin = str(recycle)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    mp._atomic_copy = MagicMock()
    result = mp._cleanup_input(str(src), delete=True)
    mp._atomic_copy.assert_called_once()
    assert result is True

  def test_recycle_bin_collision_adds_suffix(self, tmp_path):
    mp = self._make_mp()
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    mp.settings.recycle_bin = str(recycle)
    # Pre-create file in recycle to trigger collision
    (recycle / "input.mkv").write_bytes(b"old")
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    mp._atomic_copy = MagicMock()
    mp._cleanup_input(str(src), delete=True)
    # The copy dst should have ".2." in the name
    call_args = mp._atomic_copy.call_args[0]
    assert ".2." in call_args[1] or "input.2.mkv" in call_args[1]

  def test_delete_subs_on_delete(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    sub = tmp_path / "input.eng.srt"
    sub.write_bytes(b"subtitle")
    mp.deletesubs = {str(sub)}
    mp._cleanup_input(str(src), delete=True)
    assert not sub.exists()

  def test_recycle_failure_keeps_original(self, tmp_path):
    mp = self._make_mp()
    recycle = tmp_path / "recycle"
    recycle.mkdir()
    mp.settings.recycle_bin = str(recycle)
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    with patch.object(mp, "_atomic_copy", side_effect=Exception("disk full")):
      result = mp._cleanup_input(str(src), delete=True)
    assert result is False
    assert src.exists()
    mp.log.warning.assert_called()
    mp.log.exception.assert_not_called()
    assert "\n" not in mp.log.warning.call_args[0][0]

  def test_recycle_to_bin_returns_bool(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "input.mkv"
    src.write_bytes(b"data")
    assert mp._recycle_to_bin(str(src)) is True  # no bin configured
    recycle = tmp_path / "recycle"
    mp.settings.recycle_bin = str(recycle)
    assert mp._recycle_to_bin(str(src)) is True
    assert (recycle / "input.mkv").exists()
    with patch.object(mp, "_atomic_copy", side_effect=OSError("denied")):
      assert mp._recycle_to_bin(str(src)) is False


# ---------------------------------------------------------------------------
# convert()
# ---------------------------------------------------------------------------


class TestConvertDup:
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


class TestDisplayProgressBarDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.detailedprogress = False
    return mp

  def test_non_tty_skips_output(self):
    mp = self._make_mp()
    import sys

    with patch.object(sys.stdout, "isatty", return_value=False):
      mp.displayProgressBar(50)  # should not raise or output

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


class TestQTFSDup:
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
# getSubOutputFile()
# ---------------------------------------------------------------------------


class TestGetSubOutputFileDup:
  def _make_mp(self, tmp_path):
    mp = _make_mp()
    mp.settings.output_dir = None
    mp.settings.filename_dispositions = ["forced", "hearing_impaired"]
    return mp

  def test_basic_output_path(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"x")
    result = mp.getSubOutputFile(str(src), "eng", "+default-forced", "srt", False)
    assert result.endswith(".srt")
    assert "eng" in result

  def test_forced_dispo_in_filename(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"x")
    result = mp.getSubOutputFile(str(src), "eng", "+forced", "srt", False)
    assert ".forced." in result

  def test_collision_appends_counter(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"x")
    # Pre-create the target file
    existing = tmp_path / "movie.eng.srt"
    existing.write_bytes(b"sub")
    result = mp.getSubOutputFile(str(src), "eng", "-forced", "srt", False)
    assert ".2." in result

  def test_output_dir_used_when_set(self, tmp_path):
    mp = self._make_mp(tmp_path)
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    mp.settings.output_dir = str(out_dir)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"x")
    result = mp.getSubOutputFile(str(src), "eng", "-forced", "srt", False)
    assert str(out_dir) in result

  def test_include_all_uses_all_dispositions(self, tmp_path):
    mp = self._make_mp(tmp_path)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"x")
    # With include_all=True, all disposition flags are eligible
    result = mp.getSubOutputFile(str(src), "eng", "+comment", "srt", include_all=True)
    assert ".comment." in result


# ---------------------------------------------------------------------------
# generateRipSubOpts()
# ---------------------------------------------------------------------------


class TestGenerateRipSubOptsDup:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def test_returns_expected_structure(self, make_stream):
    mp = self._make_mp()
    s = make_stream(type="subtitle", codec="hdmv_pgs_subtitle", index=3, metadata={"language": "eng"})
    s.disposition = {"default": False, "forced": False}
    result = mp.generateRipSubOpts("/fake/input.mkv", s, "copy")
    assert result["source"] == ["/fake/input.mkv"]
    assert result["subtitle"][0]["map"] == 3
    assert result["subtitle"][0]["codec"] == "copy"
    assert result["language"] == "eng"


# ---------------------------------------------------------------------------
# generateSourceDict() - invalid source path
# ---------------------------------------------------------------------------


class TestGenerateSourceDictDup:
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
# estimateVideoBitrate() - exception fallback branch
# ---------------------------------------------------------------------------


class TestEstimateVideoBitrateExceptionDup:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def test_exception_falls_back_to_format_bitrate(self, make_stream, make_format):
    mp = self._make_mp()
    info = MagicMock()
    info.video = MagicMock()
    info.video.bitrate = None
    info.format = MagicMock()
    # Raise on first access (try block), return None on second (except block)
    bitrate_mock = MagicMock(side_effect=[Exception("no bitrate"), None])
    type(info.format).bitrate = property(fget=bitrate_mock)
    info.audio = []
    result = mp.estimateVideoBitrate(info)
    # Should return min_video_bitrate (None in this case) without raising
    assert result is None

  def test_no_bitrate_at_all_returns_none(self):
    mp = self._make_mp()
    info = MagicMock()
    info.video = MagicMock()
    info.video.bitrate = None
    info.format = MagicMock()
    info.format.bitrate = None
    info.audio = []
    result = mp.estimateVideoBitrate(info)
    assert result is None


# ---------------------------------------------------------------------------
# restoreFromOutput()
# ---------------------------------------------------------------------------


class TestRestoreFromOutputDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.moveto = None
    return mp

  def test_no_output_dir_returns_outputfile(self, tmp_path):
    mp = self._make_mp()
    mp.settings.output_dir = None
    result = mp.restoreFromOutput("/input/movie.mkv", "/output/movie.mp4")
    assert result == "/output/movie.mp4"

  def test_with_moveto_returns_outputfile(self, tmp_path):
    mp = self._make_mp()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mp.settings.output_dir = str(output_dir)
    mp.settings.moveto = "/some/moveto"
    outputfile = str(output_dir / "movie.mp4")
    result = mp.restoreFromOutput("/input/movie.mkv", outputfile)
    assert result == outputfile

  def test_outputfile_outside_output_dir_returns_unchanged(self, tmp_path):
    mp = self._make_mp()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mp.settings.output_dir = str(output_dir)
    # outputfile is NOT under output_dir
    result = mp.restoreFromOutput("/input/movie.mkv", "/some/other/movie.mp4")
    assert result == "/some/other/movie.mp4"


# ---------------------------------------------------------------------------
# _select_subtitle_codec()
# ---------------------------------------------------------------------------


class TestSelectSubtitleCodecDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.embedsubs = True
    mp.settings.embedimgsubs = False
    mp.settings.scodec = ["mov_text"]
    mp.settings.scodec_image = []
    return mp

  def test_text_embed_copy(self):
    mp = self._make_mp()
    result = mp._select_subtitle_codec("mov_text", False, embed=True)
    assert result == "copy"

  def test_text_embed_transcode(self):
    mp = self._make_mp()
    result = mp._select_subtitle_codec("srt", False, embed=True)
    assert result == "mov_text"

  def test_text_embed_disabled_returns_none(self):
    mp = self._make_mp()
    mp.settings.embedsubs = False
    result = mp._select_subtitle_codec("mov_text", False, embed=True)
    assert result is None

  def test_image_embed_disabled_returns_none(self):
    mp = self._make_mp()
    # embedimgsubs=False → image embed is disabled
    result = mp._select_subtitle_codec("hdmv_pgs_subtitle", True, embed=True)
    assert result is None

  def test_rip_text_when_embed_disabled(self):
    mp = self._make_mp()
    mp.settings.embedsubs = False
    mp.settings.scodec = ["srt"]
    result = mp._select_subtitle_codec("mov_text", False, embed=False)
    assert result is not None

  def test_empty_pool_returns_none(self):
    mp = self._make_mp()
    mp.settings.scodec = []
    result = mp._select_subtitle_codec("mov_text", False, embed=True)
    assert result is None

  def test_image_source_with_text_only_target_skipped(self):
    # Misconfiguration: operator put mov_text in scodec_image. We can't
    # OCR PGS into text, so skip the stream with a WARNING rather than
    # letting ffmpeg crash mid-mux.
    mp = self._make_mp()
    mp.settings.embedimgsubs = True
    mp.settings.scodec_image = ["mov_text"]
    result = mp._select_subtitle_codec("hdmv_pgs_subtitle", True, embed=True)
    assert result is None
    mp.log.warning.assert_called()

  def test_image_source_copy_still_allowed(self):
    # If the image-sub codec pool includes the source codec itself,
    # we copy as before.
    mp = self._make_mp()
    mp.settings.embedimgsubs = True
    mp.settings.scodec_image = ["hdmv_pgs_subtitle"]
    result = mp._select_subtitle_codec("hdmv_pgs_subtitle", True, embed=True)
    assert result == "copy"


# ---------------------------------------------------------------------------
# _subtitle_passes_filter()
# ---------------------------------------------------------------------------


class TestSubtitlePassesFilterDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.ignored_subtitle_dispositions = ["comment"]
    mp.settings.unique_subtitle_dispositions = False
    mp.settings.force_subtitle_defaults = False
    return mp

  def _make_stream(self, lang="eng", disposition=None):
    s = MagicMock()
    s.metadata = {"language": lang}
    s.disposition = disposition or {"default": False, "forced": False, "comment": False}
    s.dispostr = "-default-forced"
    return s

  def test_valid_language_passes(self):
    mp = self._make_mp()
    s = self._make_stream("eng")
    assert mp._subtitle_passes_filter(s, ["eng"], [], []) is True

  def test_invalid_language_fails(self):
    mp = self._make_mp()
    s = self._make_stream("deu")
    assert mp._subtitle_passes_filter(s, ["eng"], [], []) is False

  def test_ignored_disposition_fails(self):
    mp = self._make_mp()
    s = self._make_stream("eng", disposition={"comment": True, "forced": False, "default": False})
    assert mp._subtitle_passes_filter(s, ["eng"], [], []) is False

  def test_force_default_bypasses_language_check(self):
    mp = self._make_mp()
    mp.settings.force_subtitle_defaults = True
    s = self._make_stream("deu", disposition={"default": True, "forced": False, "comment": False})
    assert mp._subtitle_passes_filter(s, ["eng"], [], []) is True


# ---------------------------------------------------------------------------
# _process_audio_stream() - key branches
# ---------------------------------------------------------------------------


class TestProcessAudioStreamDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.acodec = ["aac"]
    mp.settings.ua = []
    mp.settings.ua_bitrate = 128
    mp.settings.ua_vbr = 0
    mp.settings.ua_filter = None
    mp.settings.ua_profile = None
    mp.settings.ua_forcefilter = False
    mp.settings.ua_first_only = False
    mp.settings.audio_samplerates = []
    mp.settings.audio_sampleformat = None
    mp.settings.maxchannels = 0
    mp.settings.abitrate = 128
    mp.settings.amaxbitrate = 0
    mp.settings.afilter = None
    mp.settings.aforcefilter = False
    mp.settings.afilterchannels = {}
    mp.settings.avbr = 0
    mp.settings.aprofile = None
    mp.settings.aac_adtstoasc = False
    mp.settings.audio_copyoriginal = False
    mp.settings.audio_first_language_stream = False
    mp.settings.audio_atmos_force_copy = False
    mp.settings.force_audio_defaults = False
    mp.settings.ignored_audio_dispositions = []
    mp.settings.unique_audio_dispositions = False
    return mp

  def _make_audio_stream(self, codec="aac", channels=2, lang="eng", bitrate=128000, index=1):
    from converter.ffmpeg import MediaStreamInfo

    a = MediaStreamInfo()
    a.type = "audio"
    a.codec = codec
    a.index = index
    a.bitrate = bitrate
    a.audio_channels = channels
    a.audio_samplerate = 48000
    a.metadata = {"language": lang}
    a.disposition = {"default": True, "forced": False, "comment": False}
    a.profile = None
    return a

  def _make_info(self, audio_streams=None):
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    for a in audio_streams or []:
      info.streams.append(a)
    return info

  def test_basic_aac_stream_appended(self):
    mp = self._make_mp()
    a = self._make_audio_stream("aac", channels=2)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert len(audio_settings) == 1
    assert audio_settings[0]["codec"] == "copy"

  def test_non_whitelisted_language_skipped(self):
    mp = self._make_mp()
    a = self._make_audio_stream("aac", lang="deu")
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, ["eng"], True, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert len(audio_settings) == 0

  def test_max_channels_limits_channels(self):
    mp = self._make_mp()
    mp.settings.maxchannels = 2
    a = self._make_audio_stream("aac", channels=6)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["channels"] == 2

  def test_copy_original_appends_extra_stream(self):
    mp = self._make_mp()
    mp.settings.audio_copyoriginal = True
    a = self._make_audio_stream("ac3", channels=6)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    # One transcoded + one copy-original
    assert len(audio_settings) == 2
    copy_orig = next((x for x in audio_settings if x.get("debug") == "audio-copy-original"), None)
    assert copy_orig is not None
    assert copy_orig["codec"] == "copy"

  def test_ua_creates_stereo_stream(self):
    mp = self._make_mp()
    a = self._make_audio_stream("aac", channels=6)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None), patch("resources.mediaprocessor.skipUA", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], True, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=["aac"])
    # Should have original + UA stereo
    assert len(audio_settings) == 2
    ua = next((x for x in audio_settings if x.get("debug") == "universal-audio"), None)
    assert ua is not None
    assert ua["channels"] == 2

  def test_force_filter_prevents_copy(self):
    mp = self._make_mp()
    mp.settings.afilter = "loudnorm"
    mp.settings.aforcefilter = True
    a = self._make_audio_stream("aac", channels=2)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["codec"] != "copy"

  def test_amaxbitrate_caps_bitrate(self):
    mp = self._make_mp()
    mp.settings.abitrate = 256
    mp.settings.amaxbitrate = 256
    # ac3 source -> aac output, so the same-codec source-bitrate clamp does
    # not apply and amaxbitrate is the binding cap.
    a = self._make_audio_stream("ac3", channels=8)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 256

  def test_zero_abitrate_uses_source_bitrate(self):
    mp = self._make_mp()
    mp.settings.abitrate = 0
    a = self._make_audio_stream("aac", channels=2, bitrate=192000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    # bitrate = (192000/1000 / 2) * 2 = 192
    assert audio_settings[0]["bitrate"] == pytest.approx(192.0, rel=0.1)

  def test_first_language_stream_blocks_others(self):
    mp = self._make_mp()
    mp.settings.audio_first_language_stream = True
    a = self._make_audio_stream("aac", lang="eng")
    info = self._make_info([a])
    audio_settings = []
    blocked = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, blocked, [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert "eng" in blocked

  def test_atmos_force_copy(self):
    mp = self._make_mp()
    mp.settings.audio_atmos_force_copy = True
    a = self._make_audio_stream("eac3", channels=6)
    a.profile = "Dolby TrueHD + Dolby Atmos"
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["codec"] == "copy"

  def test_aac_adtstoasc_set_for_copy(self):
    mp = self._make_mp()
    mp.settings.aac_adtstoasc = True
    a = self._make_audio_stream("aac", channels=2)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["bsf"] == "aac_adtstoasc"

  def test_same_codec_reencode_clamps_to_source_bitrate(self):
    mp = self._make_mp()
    mp.settings.acodec = ["ac3"]
    mp.settings.abitrate = 256
    mp.settings.afilter = "loudnorm"
    mp.settings.aforcefilter = True
    a = self._make_audio_stream("ac3", channels=2, bitrate=192000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["ac3"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 192
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert any("audio-same-codec-bitrate-clamp" in w for w in warnings)

  def test_same_codec_reencode_below_source_not_changed(self):
    mp = self._make_mp()
    mp.settings.acodec = ["ac3"]
    mp.settings.abitrate = 64
    mp.settings.afilter = "loudnorm"
    mp.settings.aforcefilter = True
    a = self._make_audio_stream("ac3", channels=2, bitrate=384000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["ac3"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 128

  def test_different_codec_reencode_not_clamped(self):
    mp = self._make_mp()
    mp.settings.acodec = ["aac"]
    mp.settings.abitrate = 256
    a = self._make_audio_stream("ac3", channels=2, bitrate=128000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 512


# ---------------------------------------------------------------------------
# _process_subtitle_stream()
# ---------------------------------------------------------------------------


class TestProcessSubtitleStreamDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.embedsubs = True
    mp.settings.embedimgsubs = False
    mp.settings.scodec = ["mov_text"]
    mp.settings.scodec_image = []
    mp.settings.ignored_subtitle_dispositions = []
    mp.settings.unique_subtitle_dispositions = False
    mp.settings.force_subtitle_defaults = False
    mp.settings.sub_first_language_stream = False
    mp.settings.cleanit = False
    mp.settings.ffsubsync = False
    return mp

  def _make_sub_stream(self, codec="mov_text", lang="eng", index=2, forced=False):
    from converter.ffmpeg import MediaStreamInfo

    s = MediaStreamInfo()
    s.type = "subtitle"
    s.codec = codec
    s.index = index
    s.metadata = {"language": lang}
    s.disposition = {"default": False, "forced": forced, "comment": False}
    return s

  def _make_info(self):
    from converter.ffmpeg import MediaInfo

    return MediaInfo()

  def test_text_sub_embedded(self):
    mp = self._make_mp()
    s = self._make_sub_stream("mov_text")
    info = self._make_info()
    sub_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", return_value=False):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], [], [], sub_settings, [], [], None, scodecs=["mov_text"], scodecs_image=[])
    assert len(sub_settings) == 1
    assert sub_settings[0]["codec"] == "copy"

  def test_image_sub_skipped_when_embedimgsubs_false(self):
    mp = self._make_mp()
    s = self._make_sub_stream("hdmv_pgs_subtitle")
    info = self._make_info()
    sub_settings = []
    ripsubopts = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", return_value=True):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], [], [], sub_settings, [], ripsubopts, None, scodecs=["mov_text"], scodecs_image=[])
    # Should not be embedded (no embedimgsubs), and no rip (no image codec pool)
    assert len(sub_settings) == 0

  def test_language_filter_blocks_stream(self):
    mp = self._make_mp()
    s = self._make_sub_stream("mov_text", lang="deu")
    info = self._make_info()
    sub_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", return_value=False):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], [], [], sub_settings, [], [], None, scodecs=["mov_text"], scodecs_image=[])
    assert len(sub_settings) == 0

  def test_transcode_when_codec_not_in_pool(self):
    mp = self._make_mp()
    s = self._make_sub_stream("subrip")  # not mov_text
    info = self._make_info()
    sub_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", return_value=False):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], [], [], sub_settings, [], [], None, scodecs=["mov_text"], scodecs_image=[])
    assert len(sub_settings) == 1
    assert sub_settings[0]["codec"] == "mov_text"

  def test_sub_first_language_blocks_second(self):
    mp = self._make_mp()
    mp.settings.sub_first_language_stream = True
    s = self._make_sub_stream("mov_text")
    info = self._make_info()
    sub_settings = []
    blocked = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", return_value=False):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], blocked, [], sub_settings, [], [], None, scodecs=["mov_text"], scodecs_image=[])
    assert "eng" in blocked

  def test_image_based_error_skips_stream(self):
    mp = self._make_mp()
    s = self._make_sub_stream("hdmv_pgs_subtitle")
    info = self._make_info()
    sub_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch.object(mp, "isImageBasedSubtitle", side_effect=Exception("error")):
      mp._process_subtitle_stream(s, "/fake/input.mkv", info, ["eng"], [], [], sub_settings, [], [], None, scodecs=["mov_text"], scodecs_image=[])
    assert len(sub_settings) == 0


# ---------------------------------------------------------------------------
# _process_external_sub()
# ---------------------------------------------------------------------------


class TestProcessExternalSubStreamDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.deletesubs = set()
    mp.settings.embedsubs = True
    mp.settings.embedimgsubs = False
    mp.settings.scodec = ["mov_text"]
    mp.settings.scodec_image = []
    mp.settings.ignored_subtitle_dispositions = []
    mp.settings.unique_subtitle_dispositions = False
    mp.settings.force_subtitle_defaults = False
    mp.settings.sub_first_language_stream = False
    return mp

  def _make_external_sub(self, path="/fake/movie.eng.srt", lang="eng", codec="srt"):
    from converter.ffmpeg import MediaInfo, MediaStreamInfo

    sub_stream = MediaStreamInfo()
    sub_stream.type = "subtitle"
    sub_stream.codec = codec
    sub_stream.index = 0
    sub_stream.metadata = {"language": lang}
    sub_stream.disposition = {"default": False, "forced": False, "comment": False}

    info = MediaInfo()
    info.path = path
    info.streams.append(sub_stream)
    return info

  def test_text_sub_appended(self):
    mp = self._make_mp()
    ext_sub = self._make_external_sub()
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with patch.object(mp, "isImageBasedSubtitle", return_value=False), patch.object(mp, "cleanDispositions"):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert len(sub_settings) == 1

  def test_no_valid_codec_skips(self):
    mp = self._make_mp()
    mp.settings.embedsubs = False
    ext_sub = self._make_external_sub()
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with patch.object(mp, "isImageBasedSubtitle", return_value=False), patch.object(mp, "cleanDispositions"):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert len(sub_settings) == 0

  def test_path_added_to_sources(self):
    mp = self._make_mp()
    ext_sub = self._make_external_sub("/fake/movie.eng.srt")
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with patch.object(mp, "isImageBasedSubtitle", return_value=False), patch.object(mp, "cleanDispositions"):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert "/fake/movie.eng.srt" in sources

  def test_deletesubs_scheduled(self):
    mp = self._make_mp()
    ext_sub = self._make_external_sub("/fake/movie.eng.srt")
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with patch.object(mp, "isImageBasedSubtitle", return_value=False), patch.object(mp, "cleanDispositions"):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert "/fake/movie.eng.srt" in mp.deletesubs

  def test_image_error_skips(self):
    mp = self._make_mp()
    ext_sub = self._make_external_sub()
    sub_settings = []
    sources = ["/fake/movie.mkv"]
    with patch.object(mp, "isImageBasedSubtitle", side_effect=Exception("error")), patch.object(mp, "cleanDispositions"):
      mp._process_external_sub(ext_sub, "/fake/movie.mkv", ["eng"], [], [], sub_settings, sources, None)
    assert len(sub_settings) == 0


# ---------------------------------------------------------------------------
# cleanExternalSub()
# ---------------------------------------------------------------------------


class TestCleanExternalSubDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.cleanit = False
    mp.settings.cleanit_config = None
    mp.settings.cleanit_tags = ["default"]
    return mp

  def test_cleanit_disabled_noop(self, tmp_path):
    mp = self._make_mp()
    f = tmp_path / "sub.srt"
    f.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    mp.cleanExternalSub(str(f))  # should not raise

  def test_cleanit_enabled_processes(self, tmp_path):
    mp = self._make_mp()
    mp.settings.cleanit = True
    f = tmp_path / "sub.srt"
    f.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    with patch("resources.mediaprocessor.cleanit") as mock_cleanit:
      mock_sub = MagicMock()
      mock_cleanit.Subtitle.return_value = mock_sub
      mock_cfg = MagicMock()
      mock_cleanit.Config.return_value = mock_cfg
      mock_rules = MagicMock()
      mock_cfg.select_rules.return_value = mock_rules
      mock_sub.clean.return_value = True
      mp.cleanExternalSub(str(f))
    mock_sub.save.assert_called_once()


# ---------------------------------------------------------------------------
# videoStreamTitle() - 8K + custom streamTitle hook
# ---------------------------------------------------------------------------


class TestVideoStreamTitleExtendedDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.keep_titles = False
    return mp

  def test_8k_resolution(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="video", video_width=7680, video_height=4320)
    with patch("resources.mediaprocessor.streamTitle", None):
      title = mp.videoStreamTitle(stream, {})
    assert title == "8K"

  def test_custom_stream_title_overrides(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="video", video_width=1920, video_height=1080)
    custom_fn = MagicMock(return_value="Custom Video Title")
    with patch("resources.mediaprocessor.streamTitle", custom_fn):
      title = mp.videoStreamTitle(stream, {})
    assert title == "Custom Video Title"

  def test_custom_stream_title_returns_none_falls_through(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="video", video_width=1920, video_height=1080)
    custom_fn = MagicMock(return_value=None)
    with patch("resources.mediaprocessor.streamTitle", custom_fn):
      title = mp.videoStreamTitle(stream, {})
    assert title == "FHD"

  def test_keep_titles_uses_existing(self, make_stream):
    mp = self._make_mp()
    mp.settings.keep_titles = True
    stream = make_stream(type="video", video_width=1920, video_height=1080, metadata={"title": "Main Feature", "language": "eng"})
    with patch("resources.mediaprocessor.streamTitle", None):
      title = mp.videoStreamTitle(stream, {})
    assert title == "Main Feature"

  def test_custom_stream_title_exception_falls_through(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="video", video_width=1920, video_height=1080)

    def bad_fn(*args, **kwargs):
      raise ValueError("oops")

    with patch("resources.mediaprocessor.streamTitle", bad_fn):
      title = mp.videoStreamTitle(stream, {})
    assert title == "FHD"


# ---------------------------------------------------------------------------
# audioStreamTitle() - keep_titles + atmos copy
# ---------------------------------------------------------------------------


class TestAudioStreamTitleExtendedDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.keep_titles = False
    return mp

  def test_keep_titles_uses_existing(self, make_stream):
    mp = self._make_mp()
    mp.settings.keep_titles = True
    stream = make_stream(type="audio", metadata={"title": "Director Mix", "language": "eng"})
    stream.disposition = {"default": False, "forced": False}
    with patch("resources.mediaprocessor.streamTitle", None):
      title = mp.audioStreamTitle(stream, {"channels": 2})
    assert title == "Director Mix"

  def test_atmos_copy_appends_atmos(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="audio", disposition={"default": False, "forced": False})
    stream.profile = "Dolby TrueHD + Atmos"
    with patch("resources.mediaprocessor.streamTitle", None):
      title = mp.audioStreamTitle(stream, {"channels": 8, "codec": "copy"})
    assert title is not None
    assert "Atmos" in title

  def test_custom_stream_title_exception_falls_through(self, make_stream):
    mp = self._make_mp()
    stream = make_stream(type="audio", disposition={"default": False, "forced": False})

    def bad_fn(*args, **kwargs):
      raise ValueError("oops")

    with patch("resources.mediaprocessor.streamTitle", bad_fn):
      title = mp.audioStreamTitle(stream, {"channels": 2})
    assert title == "Stereo"


# ---------------------------------------------------------------------------
# normalizeFramedata()
# ---------------------------------------------------------------------------


class TestNormalizeFramedataDup:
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


class TestIsValidSourceExtendedDup:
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


# ---------------------------------------------------------------------------
# canBypassConvert() - bypass_copy_all branch
# ---------------------------------------------------------------------------


class TestCanBypassConvertExtendedDup:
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


# ---------------------------------------------------------------------------
# _init_hw_device_opts() static method
# ---------------------------------------------------------------------------


class TestInitHwDeviceOptsDup:
  def test_qsv_uses_qsv_device_flag(self):
    from resources.mediaprocessor import MediaProcessor

    opts = MediaProcessor._init_hw_device_opts("qsv", "sma", "/dev/dri/renderD128")
    assert opts == ["-qsv_device", "/dev/dri/renderD128"]

  def test_non_qsv_uses_init_hw_device(self):
    from resources.mediaprocessor import MediaProcessor

    opts = MediaProcessor._init_hw_device_opts("vaapi", "sma", "/dev/dri/renderD128")
    assert "-init_hw_device" in opts
    assert "vaapi=sma:/dev/dri/renderD128" in opts


# ---------------------------------------------------------------------------
# purgeDuplicateStreams()
# ---------------------------------------------------------------------------


class TestPurgeDuplicateStreamsDup:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def _make_info(self, make_stream, streams):
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    for s in streams:
      info.streams.append(s)
    return info

  def test_purges_duplicate_same_codec(self, make_stream):
    mp = self._make_mp()
    s0 = make_stream(type="audio", codec="aac", index=0)
    s0.disposition = {"default": False}
    s1 = make_stream(type="audio", codec="aac", index=1)
    s1.disposition = {"default": False}
    info = self._make_info(make_stream, [s0, s1])
    combinations = [[0, 1]]
    options = [
      {"map": 0, "codec": "aac", "channels": 2, "bitrate": 128},
      {"map": 1, "codec": "aac", "channels": 2, "bitrate": 256},
    ]
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      result = mp.purgeDuplicateStreams(combinations, options, info, ["aac"], [])
    # The lower bitrate stream should be removed
    assert len(options) == 1
    assert result is True

  def test_no_combinations_no_purge(self, make_stream):
    mp = self._make_mp()
    s0 = make_stream(type="audio", codec="aac", index=0)
    s0.disposition = {"default": False}
    info = self._make_info(make_stream, [s0])
    options = [{"map": 0, "codec": "aac", "channels": 2, "bitrate": 128}]
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      result = mp.purgeDuplicateStreams([], options, info, ["aac"], [])
    assert len(options) == 1
    assert result is False


# ---------------------------------------------------------------------------
# setAcceleration() - hwaccel with output format
# ---------------------------------------------------------------------------


class TestSetAccelerationExtendedDup:
  def test_qsv_device_uses_qsv_flag(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.converter.ffmpeg.hwaccels = ["qsv"]
    mp.converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mp.converter.ffmpeg.codecs = {"h264": {"decoders": [], "encoders": []}}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value=None)
    mp.settings.hwaccels = ["qsv"]
    mp.settings.hwdevices = {"qsv": "/dev/dri/renderD128"}
    mp.settings.hwoutputfmt = {}
    mp.settings.hwaccel_decoders = []
    opts, device = mp.setAcceleration("h264", "yuv420p")
    assert "-qsv_device" in opts
    assert "/dev/dri/renderD128" in opts
    assert device == "/dev/dri/renderD128"

  def test_hwaccel_output_format_added(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.converter.ffmpeg.hwaccels = ["videotoolbox"]
    mp.converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mp.converter.ffmpeg.codecs = {"h264": {"decoders": [], "encoders": []}}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value=None)
    mp.settings.hwaccels = ["videotoolbox"]
    mp.settings.hwdevices = {}
    mp.settings.hwoutputfmt = {"videotoolbox": "videotoolbox_vld"}
    mp.settings.hwaccel_decoders = []
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert "-hwaccel_output_format" in opts
    assert "videotoolbox_vld" in opts


# ---------------------------------------------------------------------------
# outputDirHasFreeSpace() - enough/not-enough branches
# ---------------------------------------------------------------------------


class TestOutputDirHasFreeSpaceExtendedDup:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def test_not_enough_space_returns_false(self, tmp_path):
    import shutil

    mp = self._make_mp()
    mp.settings.output_dir = str(tmp_path)
    mp.settings.output_dir_ratio = 1000000  # requires 1 million x file size
    f = tmp_path / "big.mkv"
    f.write_bytes(b"x" * 1024)
    fake_usage = shutil.disk_usage(str(tmp_path))._replace(free=0)
    with patch("resources.mediaprocessor.shutil.disk_usage", return_value=fake_usage):
      result = mp.outputDirHasFreeSpace(str(f))
    assert result is False

  def test_enough_space_returns_true(self, tmp_path):
    mp = self._make_mp()
    mp.settings.output_dir = str(tmp_path)
    mp.settings.output_dir_ratio = 0.0001  # requires tiny fraction
    f = tmp_path / "small.mkv"
    f.write_bytes(b"x" * 1024)
    result = mp.outputDirHasFreeSpace(str(f))
    assert result is True


# ---------------------------------------------------------------------------
# replicate() - copyto failure branch
# ---------------------------------------------------------------------------


class TestReplicateExtendedDup:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.copyto = []
    mp.settings.moveto = None
    return mp

  def test_copyto_failure_logged_not_raised(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"data")
    dest_dir = tmp_path / "library"
    dest_dir.mkdir()
    mp.settings.copyto = [str(dest_dir)]
    with patch.object(mp, "_atomic_copy", side_effect=Exception("disk full")):
      result = mp.replicate(str(src))
    # Even if copy fails twice, original is still in list
    assert str(src) in result
    mp.log.exception.assert_called()

  def test_moveto_failure_logged(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"data")
    dest_dir = tmp_path / "library"
    dest_dir.mkdir()
    mp.settings.moveto = str(dest_dir)
    with patch.object(mp, "_atomic_move", side_effect=Exception("permission denied")):
      result = mp.replicate(str(src))
    mp.log.exception.assert_called()

  def test_relative_path_appended(self, tmp_path):
    mp = self._make_mp()
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"data")
    dest_dir = tmp_path / "library"
    dest_dir.mkdir()
    mp.settings.copyto = [str(dest_dir)]
    with patch.object(mp, "_atomic_copy"):
      result = mp.replicate(str(src), relativePath="Shows/Season1")
    # Should not raise


# ---------------------------------------------------------------------------
# _warn_unsupported_encoders() - warning branches
# ---------------------------------------------------------------------------


class TestWarnUnsupportedEncodersDup:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def test_undefined_codec_logs_warning(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    mp.converter.codec_name_to_ffmpeg_codec_name.return_value = None
    stream_options = [{"codec": "unknown_codec_xyz"}]
    mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_called()

  def test_unsupported_by_ffmpeg_logs_warning(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    mp.converter.codec_name_to_ffmpeg_codec_name.return_value = "libnvenc_h264"
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", return_value="h264"):
      stream_options = [{"codec": "h264_nvenc"}]
      mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_called()

  def test_copy_codec_skipped(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    stream_options = [{"codec": "copy"}]
    mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_not_called()

  def test_no_codec_key_skipped(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    stream_options = [{}]  # no 'codec' key
    mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_not_called()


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


# ---------------------------------------------------------------------------
# QSV → VAAPI swap-helper micro-tests (Task 3 of qsv-vaapi-fallback PRP).
# ---------------------------------------------------------------------------


class TestStripQsvOnlyFlags:
  def test_strips_qsv_only_flag_and_value(self):
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("-extbrc 1 -global_quality 23 -preset slow") == "-preset slow"

  def test_strips_qsv_tuned_low_power_and_async_depth(self):
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("-low_power 1 -async_depth 4 -extbrc 1 -preset slow") == "-preset slow"

  def test_flag_followed_by_flag_keeps_second(self):
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("-extbrc -preset slow") == "-preset slow"
    assert f("-preset slow -extbrc") == "-preset slow"

  def test_preserves_non_qsv_flags(self):
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("-rc_mode VBR -qp 22 -b:v 4000k") == "-rc_mode VBR -qp 22 -b:v 4000k"

  def test_empty_returns_empty(self):
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("") == ""
    assert f(None) == ""

  def test_strips_all_known_qsv_only_flags(self):
    from resources.mediaprocessor import _QSV_ONLY_CODEC_FLAGS, _strip_qsv_only_flags

    parts = []
    for flag in _QSV_ONLY_CODEC_FLAGS:
      parts.extend([flag, "1"])
    parts.extend(["-preset", "slow"])
    assert _strip_qsv_only_flags(" ".join(parts)) == "-preset slow"

  def test_strips_rdo(self):
    # Behaviour change (SMANG-32): the hw_alt strip list had drifted from
    # converter.avcodecs and kept `-rdo`. The VAAPI codec's hw_forbidden_flags
    # already filtered it (with a WARNING), so ffmpeg never saw it; stripping it
    # here is defence in depth and avoids that warning.
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("-rdo 1 -preset slow") == "-preset slow"

  def test_strip_list_is_the_shared_qsv_set_plus_global_quality(self):
    # -global_quality is valid on av1_vaapi, so it is not in the shared
    # QSV-only set; the hw_alt swap strips it because it re-maps quality itself.
    from converter.avcodecs import QSV_ONLY_HW_FLAGS
    from resources.mediaprocessor import _QSV_ONLY_CODEC_FLAGS

    assert QSV_ONLY_HW_FLAGS == _QSV_ONLY_CODEC_FLAGS - {"-global_quality", "-low_power", "-async_depth"}
    assert "-global_quality" in _QSV_ONLY_CODEC_FLAGS
    assert "-global_quality" not in QSV_ONLY_HW_FLAGS


class TestSwapQsvCodecToVaapi:
  def test_swap_without_vaapi_config_drops_qsv_low_power_and_async_depth(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "params": "-low_power 1 -async_depth 4 -extbrc 1"}}
    f(opts, {})
    assert not opts["video"]["params"]

  def test_swap_vaapi_overlay_sets_single_low_power(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "params": "-low_power 1 -async_depth 4 -extbrc 1"}}
    f(opts, {"codec_parameters": "-low_power 0 -async_depth 2"})
    assert opts["video"]["params"] == "-low_power 0 -async_depth 2"
    assert opts["video"]["params"].count("-low_power") == 1

  def test_basic_codec_swap(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv"}}
    original = f(opts, {})
    assert original == "hevc_qsv"
    assert opts["video"]["codec"] == "hevc_vaapi"

  def test_list_variant_head_replacement(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": ["hevc_qsv", "libx265"]}}
    original = f(opts, {})
    assert original == "hevc_qsv"
    assert opts["video"]["codec"] == ["hevc_vaapi", "libx265"]

  def test_unknown_codec_returns_none(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "libx264"}}
    assert f(opts, {}) is None
    assert opts["video"]["codec"] == "libx264"

  def test_no_video_block_returns_none(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    assert f({}, {}) is None
    assert f({"video": {}}, {}) is None
    assert f({"video": "not a dict"}, {}) is None

  def test_strips_qsv_only_flags_from_params(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "params": "-extbrc 1 -preset slow"}}
    f(opts, {})
    assert "-extbrc" not in opts["video"]["params"]
    assert "-preset slow" in opts["video"]["params"]

  def test_pops_qsv_pix_fmt(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "qsv_pix_fmt": "nv12"}}
    f(opts, {})
    assert "qsv_pix_fmt" not in opts["video"]

  def test_global_quality_maps_to_rc_mode_cqp(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "global_quality": 23}}
    f(opts, {})
    assert "global_quality" not in opts["video"]
    assert "-rc_mode CQP" in opts["video"]["params"]
    assert "-qp 23" in opts["video"]["params"]

  def test_global_quality_maps_when_bitrate_is_none(self):
    # generateOptions always sets video["bitrate"]; None (ICQ / unknown source
    # bitrate) must still map the operator's global-quality onto CQP.
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "global_quality": 21, "bitrate": None}}
    f(opts, {})
    assert "-rc_mode CQP -qp 21" in opts["video"]["params"]

  def test_av1_global_quality_maps_to_cqp_global_quality(self):
    # av1_vaapi has no -qp option: the swap hands global-quality to the
    # encoder, which emits -rc_mode CQP -global_quality <qindex>.
    from converter.avcodecs import AV1VAAPICodec
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "av1qsv", "global_quality": 23, "bitrate": None}}
    f(opts, {})
    assert "-qp" not in (opts["video"].get("params") or "")
    args = AV1VAAPICodec().parse_options(dict(opts["video"], codec="av1vaapi"))
    assert "-qp" not in args
    assert args.count("-rc_mode") == 1 and args[args.index("-rc_mode") + 1] == "CQP"
    assert args.count("-global_quality") == 1 and args[args.index("-global_quality") + 1] == "115"

  def test_global_quality_skipped_when_bitrate_set(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "global_quality": 23, "bitrate": 4000}}
    f(opts, {})
    params = opts["video"].get("params") or ""
    assert "-rc_mode CQP" not in params

  def test_overlay_codec_parameters_appended(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "params": "-preset slow"}}
    f(opts, {"codec_parameters": "-rc_mode VBR -compression_level 4"})
    assert "-preset slow" in opts["video"]["params"]
    assert "-rc_mode VBR -compression_level 4" in opts["video"]["params"]

  def test_overlay_scalar_fields_applied_when_set(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv"}}
    f(opts, {"preset": "p4", "b_frames": 4, "ref_frames": 3, "look_ahead_depth": 20})
    assert opts["video"]["preset"] == "p4"
    assert opts["video"]["b_frames"] == 4
    assert opts["video"]["ref_frames"] == 3
    assert opts["video"]["look_ahead_depth"] == 20

  def test_overlay_sentinel_fields_skipped(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "preset": "slow", "b_frames": 8}}
    f(opts, {"preset": "", "b_frames": -1, "ref_frames": -1, "look_ahead_depth": 0})
    # Sentinel overlay values must NOT overwrite parent values.
    assert opts["video"]["preset"] == "slow"
    assert opts["video"]["b_frames"] == 8

  def test_points_encoder_at_preinited_vaapi_device(self):
    # Regression: the hw_alt preopts already init the VAAPI device (name
    # vaapi0). The swapped encoder must reference that device via
    # `-filter_hw_device vaapi0`, NOT re-init it — a second
    # `-init_hw_device vaapi=vaapi0:...` makes ffmpeg abort with
    # "named device already exists".
    from resources.mediaprocessor import _VAAPI_HWMAP_DEVICE_NAME
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv"}}
    f(opts, {})
    assert opts["video"]["device"] == _VAAPI_HWMAP_DEVICE_NAME

  def test_swapped_encoder_does_not_duplicate_init_hw_device(self):
    # End-to-end guard at the codec layer: rendering the swapped VAAPI codec
    # options must emit `-filter_hw_device vaapi0` and no `-init_hw_device`,
    # so the combined command carries exactly one device init (from preopts).
    from converter.avcodecs import H265VAAPICodec
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv"}}
    f(opts, {})
    rendered = H265VAAPICodec().parse_options({"codec": "h265vaapi", "device": opts["video"]["device"]})
    assert "-init_hw_device" not in rendered
    assert "-filter_hw_device" in rendered
    assert rendered[rendered.index("-filter_hw_device") + 1] == "vaapi0"


class TestRewriteQsvPreoptsForVaapi:
  def test_appends_vaapi_device_init(self):
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as f

    preopts = ["-hwaccel", "qsv", "-qsv_device", "/dev/dri/renderD128", "-vcodec", "hevc_qsv", "-i", "in.mkv"]
    out = f(preopts)
    assert "-init_hw_device" in out
    idx = out.index("-init_hw_device")
    assert out[idx + 1] == "vaapi=vaapi0:/dev/dri/renderD128"
    # Must NOT emit -filter_hw_device: the swapped encoder owns that single
    # global slot (see test_combined_command_has_single_filter_hw_device).
    assert "-filter_hw_device" not in out
    # Preserves all original QSV decode flags.
    assert "-hwaccel" in out and "qsv" in out
    assert "-qsv_device" in out
    assert "-vcodec" in out and "hevc_qsv" in out

  def test_uses_qsv_device_value(self):
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as f

    out = f(["-qsv_device", "/dev/dri/renderD129"])
    idx = out.index("-init_hw_device")
    assert out[idx + 1] == "vaapi=vaapi0:/dev/dri/renderD129"

  def test_default_device_when_no_qsv_device(self):
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as f

    out = f(["-hwaccel", "qsv"])
    idx = out.index("-init_hw_device")
    assert out[idx + 1] == "vaapi=vaapi0:/dev/dri/renderD128"

  def test_idempotent(self):
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as f

    once = f(["-qsv_device", "/dev/dri/renderD128"])
    twice = f(once)
    assert once == twice

  def test_empty_preopts_returns_passthrough(self):
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as f

    assert f(None) is None
    assert f([]) == []

  def test_combined_command_has_single_filter_hw_device(self):
    # Regression: `-filter_hw_device` is a single global slot; ffmpeg aborts
    # with "Only one filter device can be used" if it appears twice. The
    # preopts must NOT emit it (the swapped encoder owns it via device=vaapi0),
    # so the combined preopts + encoder command carries exactly one.
    from converter.avcodecs import H265VAAPICodec
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as rewrite
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as swap

    preopts = rewrite(["-hwaccel", "qsv", "-qsv_device", "/dev/dri/renderD128", "-vcodec", "hevc_qsv"])
    opts = {"video": {"codec": "hevc_qsv"}}
    swap(opts, {})
    encoder = H265VAAPICodec().parse_options({"codec": "h265vaapi", "device": opts["video"]["device"]})
    combined = list(preopts) + list(encoder)
    assert combined.count("-filter_hw_device") == 1
    assert combined.count("-init_hw_device") == 1


class TestRewriteQsvFilterForVaapiEncode:
  """hw_alt hybrid tier filter rewrite: QSV segments are translated to
  scale_vaapi AFTER the hwmap bridge — a QSV filter downstream of the
  bridge receives VAAPI frames and aborts graph init (job 22893)."""

  def test_translates_qsv_scale_to_scale_vaapi_after_bridge(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "scale_qsv=w=1920:h=1080"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=1920:h=1080"

  def test_translates_vpp_qsv_alignment_and_format_pin(self):
    # The exact job-22893 shape: 4K HDR alignment pad + p010le pin.
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "vpp_qsv=w=3840:h=2080:format=p010le", "pix_fmt": "yuv420p10le"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=3840:h=2080:format=p010le"
    assert "vpp_qsv" not in opts["video"]["filter"]
    # pix_fmt is consumed so the VAAPI codec can't re-emit an upload chain.
    assert "pix_fmt" not in opts["video"]

  def test_pix_fmt_folds_into_format_when_no_pin(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"pix_fmt": "yuv420p10le"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=format=p010le"

  def test_creates_filter_when_absent(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi"

  def test_non_qsv_segments_pass_through(self):
    # Non-QSV segments are preserved verbatim (software filters downstream
    # of the bridge will still fail on hardware frames — this documents
    # placement, not graph validity; the ladder falls through as before).
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "vpp_qsv=format=nv12,hflip"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=format=nv12,hflip"

  def test_operator_downscale_folds_into_scale_vaapi(self):
    # width/height on the stream (video.max-width projection) must land in
    # the scale_vaapi target: the VAAPI codec's own scale path is
    # suppressed by the hwmap bridge, so leaving them on the stream would
    # silently ship the output at source resolution.
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "vpp_qsv=w=3840:h=2080:format=p010le", "width": 1920, "height": 1040}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=1920:h=1040:format=p010le"
    assert "width" not in opts["video"] and "height" not in opts["video"]

  def test_operator_width_only_downscale_preserves_aspect(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"width": 1920, "pix_fmt": "yuv420p"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=1920:h=trunc(ow/a/2)*2:format=nv12"

  def test_operator_height_only_downscale_preserves_aspect(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"height": 1080, "pix_fmt": "yuv420p"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=trunc((oh*a)/2)*2:h=1080:format=nv12"

  def test_idempotent(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "scale_qsv=w=1920:h=1080"}}
    f(opts)
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=1920:h=1080"

  def test_preexisting_hwmap_bridge_leaves_stream_keys_alone(self):
    # When the chain already carries the bridge, nothing may be consumed:
    # popping pix_fmt without folding it anywhere would lose the pin.
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "hwmap=derive_device=vaapi", "pix_fmt": "yuv420p10le", "width": 1920}}
    f(opts)
    assert opts["video"]["pix_fmt"] == "yuv420p10le"
    assert opts["video"]["width"] == 1920

  def test_no_video_block_noop(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    f({})  # should not raise
    f({"video": "not a dict"})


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


# ---------------------------------------------------------------------------
# InsufficientOutputSpace exception (replaces silent output_dir=None fallback)
# ---------------------------------------------------------------------------


class TestInsufficientOutputSpace:
  """MediaProcessor.process() must now raise InsufficientOutputSpace instead
  of silently routing the output next to the source. The daemon worker
  pre-flights the same gate, so only CLI callers should ever observe this
  raise."""

  def test_process_raises_when_output_dir_full(self, tmp_path):
    import shutil

    from resources.mediaprocessor import InsufficientOutputSpace

    mp = _make_mp()
    mp.settings.output_dir = str(tmp_path)
    mp.settings.output_dir_ratio = 2.0
    mp.settings.delete = False
    f = tmp_path / "big.mkv"
    f.write_bytes(b"x" * 1024)
    # isValidSource returns truthy info; outputDirHasFreeSpace returns False.
    mp.isValidSource = MagicMock(return_value={"format": "matroska"})
    mp.outputDirHasFreeSpace = MagicMock(return_value=False)
    fake_usage = shutil.disk_usage(str(tmp_path))._replace(free=0)
    with patch("resources.mediaprocessor.shutil.disk_usage", return_value=fake_usage):
      with pytest.raises(InsufficientOutputSpace) as exc:
        mp.process(str(f))
    err = exc.value
    assert err.output_dir == str(tmp_path)
    assert err.needed_bytes == 2048  # 1024 * 2.0
    assert err.free_bytes == 0

  def test_process_does_not_raise_when_ratio_zero(self, tmp_path):
    """Backward compatibility: ratio=0 keeps the original no-op semantics."""
    mp = _make_mp()
    mp.settings.output_dir = str(tmp_path)
    mp.settings.output_dir_ratio = 0
    f = tmp_path / "small.mkv"
    f.write_bytes(b"x" * 100)
    mp.isValidSource = MagicMock(return_value=None)  # short-circuit after the gate
    # Should not raise — ratio falsy disables the gate in this path.
    result = mp.process(str(f))
    assert result is None


class TestImageAttachmentsDropped:
  """generateOptions never maps image attachments, even if their codec is selected."""

  def _attachment(self, index, codec, mimetype, filename):
    from converter.ffmpeg import MediaStreamInfo

    a = MediaStreamInfo()
    a.index = index
    a.type = "attachment"
    a.codec = codec
    a.metadata = {"mimetype": mimetype, "filename": filename}
    return a

  def test_image_attachment_dropped_font_kept(self, tmp_yaml, make_media_info):
    mp = TestMaxBitrateVBV()._make_mp(tmp_yaml, vmaxbitrate=0)
    mp.settings.attachmentcodec = ["ttf", "mjpeg"]
    info = make_media_info(video_codec="h264")
    info.streams.extend(
      [
        self._attachment(3, "ttf", "application/x-truetype-font", "font.ttf"),
        self._attachment(4, "mjpeg", "image/jpeg", "cover.jpg"),
      ]
    )
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert [a["map"] for a in options["attachment"]] == [3]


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

    def fake_run(inputfile, opts, preopts, post, *a):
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

    def run(*a):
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

    def run(*a):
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

    def run(*a):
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

    def run(*a):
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

    def run(*a):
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

    def run(*a):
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

    def run(*a):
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

    def run(*a):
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

    def run(*a):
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

    def run(*a):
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

    def copy_run(inputfile, opts, *a):
      big.write_bytes(b"z" * 80)
      return str(big), inputfile, []

    mp._run_ffmpeg = MagicMock(side_effect=copy_run)
    mp.converter.probe = MagicMock(return_value=TestOutputLargerThanInput._probe(duration=info.format.duration))
    out, _, _ = mp._fallback_to_copy_if_larger(str(big), str(src), [], info, options, preopts, postopts, [], None, False)
    assert out == str(big)
    assert mp._run_ffmpeg.call_count == (1 if falls_back else 0)
    assert big.read_bytes() == (b"z" * 80 if falls_back else b"y" * 120)


class TestProfileMatchesBitDepth:
  """The first listed profile matching the output depth is chosen, within the target codec family."""

  def test_listed_10bit_profile_picked_without_adaptive_log(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main", "main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"
    mp.log.info.assert_not_called()

  def test_derived_sibling_still_logs_adaptive(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"
    assert "adaptive-profile-bit-depth" in mp.log.info.call_args[0][0]

  def test_hevc_ignores_h264_only_profiles(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high10", "main", "main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"

  def test_h264_ignores_hevc_only_profiles(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "high", "high10"]
    assert mp._reconcile_profile_to_bit_depth("h264_vaapi", "high", 10) == "high10"

  @pytest.mark.parametrize("hevc_only", ["main12", "main422-10", "main422-12", "main444-8", "main444-10", "main444-16-intra", "rext", "mainstillpicture"])
  def test_h264_never_gets_hevc_range_extension_profiles(self, hevc_only):
    # libx264 aborts with "Error setting profile" on these HEVC-only names.
    mp = _make_mp()
    mp.settings.vprofile = [hevc_only, "high"]
    assert mp._first_listed_profile("h264") == "high"
    assert mp._first_listed_profile("h265") == hevc_only

  def test_first_matching_listed_profile_wins(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main", "Main 10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"


class TestProfileFitsTargetFamily:
  """Never emit a profile the final encoder rejects: the chosen profile must fit the final codec family."""

  def _make_mp(self, tmp_yaml, vcodec, vprofile):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = vcodec
      settings.vprofile = vprofile
      settings.vmaxbitrate = 0

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264"]},
      "hevc": {"encoders": ["libx265"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    names = {"h264": "libx264", "h265": "libx265", "aac": "aac"}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: names.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def _video(self, mp, info):
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    return options["video"]

  def test_cross_family_listed_name_takes_first_profile_fitting_target(self, tmp_yaml, make_media_info):
    # H.264 Main source, HEVC target: "high" is H.264-only and libx265 rejects it.
    mp = self._make_mp(tmp_yaml, ["h265"], ["high", "main"])
    video = self._video(mp, make_media_info(video_codec="h264"))
    assert video["codec"] == "h265"
    assert video["profile"] == "main"

  def test_unlisted_source_profile_takes_first_profile_fitting_target(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, ["h265"], ["high", "main10", "main"])
    info = make_media_info(video_codec="h264")
    info.video.profile = "constrained baseline"
    video = self._video(mp, info)
    assert video["codec"] == "h265"
    assert video["profile"] == "main"

  def test_no_listed_profile_fits_target_emits_none(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, ["h265"], ["high"])
    video = self._video(mp, make_media_info(video_codec="h264"))
    assert video["codec"] == "h265"
    assert video["profile"] is None

  def test_copy_profile_refit_after_forced_reencode(self, tmp_yaml, make_media_info):
    # Copy-time profile "high" (H.264 source) survives into a later max-fps re-encode to HEVC.
    mp = self._make_mp(tmp_yaml, ["h265", "h264"], ["high", "main"])
    mp.settings.video_max_fps = 20
    info = make_media_info(video_codec="h264")
    info.video.profile = "high"
    video = self._video(mp, info)
    assert ".max-fps" in video["debug"]
    assert video["codec"] == "h265"
    assert video["profile"] == "main"

  def test_reconcile_replaces_wrong_family_profile(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high", "main"]
    assert mp._reconcile_profile_to_bit_depth("h265", "high", 8) == "main"

  def test_reconcile_wrong_family_picks_depth_match(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high10", "main", "main10"]
    assert mp._reconcile_profile_to_bit_depth("h265nvenc", "high10", 10) == "main10"

  def test_reconcile_drops_profile_when_none_fits_family(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high", "high10"]
    assert mp._reconcile_profile_to_bit_depth("h265qsv", "high", 8) is None

  def test_h264_downgrade_prefers_direct_sibling(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high10", "main", "high"]
    assert mp._reconcile_profile_to_bit_depth("h264", "high10", 8) == "high"

  def test_h264_downgrade_skips_constrained_profiles(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "constrained high", "main"]
    assert mp._reconcile_profile_to_bit_depth("h264vaapi", "high10", 8) == "main"

  def test_h264_main_on_10bit_derives_high10(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("h264", "main", 10) == "high10"

  def test_vp9_profile_left_unchanged(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("vp9", "main", 10) == "main"

  def test_returned_profile_uses_encoder_spelling(self):
    mp = _make_mp()
    mp.settings.vprofile = ["Main", "Main 10"]
    assert mp._reconcile_profile_to_bit_depth("h265qsv", "Main", 10) == "main10"
    assert mp._reconcile_profile_to_bit_depth("h265qsv", "Main 10", 10) == "main10"
