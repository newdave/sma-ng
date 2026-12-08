"""Tests for MediaProcessor subtitle handling: codec selection, filtering, external and ripped subs."""

from unittest.mock import MagicMock, patch

import pytest

from converter.ffmpeg import FFMpegConvertError, MediaInfo
from tests.mediaprocessor.helpers import _make_mp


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


class TestIsImageBasedSubtitleByCodec:
  def _mp(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    return mp

  @pytest.mark.parametrize("codec", ["hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"])
  def test_image_codecs_spawn_nothing(self, codec):
    mp = self._mp()
    assert mp.isImageBasedSubtitle("/f.mkv", 2, codec=codec) is True
    mp.converter.convert.assert_not_called()

  @pytest.mark.parametrize("codec", ["subrip", "ass", "ssa", "mov_text", "webvtt", "text"])
  def test_text_codecs_spawn_nothing_even_if_ffmpeg_would_fail(self, codec):
    mp = self._mp()
    mp.converter.convert.side_effect = FFMpegConvertError("corrupt", "cmd", "")
    assert mp.isImageBasedSubtitle("/f.mkv", 2, codec=codec) is False
    mp.converter.convert.assert_not_called()

  def test_unknown_codec_test_converts_with_info(self):
    mp = self._mp()
    info = MagicMock()
    mp.converter.convert.return_value = iter([(None, ["ffmpeg"])])
    assert mp.isImageBasedSubtitle("/f.mkv", 2, codec="mystery", info=info) is False
    assert mp.converter.convert.call_args.kwargs["info"] is info

  def test_unknown_codec_failure_is_image(self):
    mp = self._mp()
    mp.converter.convert.side_effect = FFMpegConvertError("bad", "cmd", "")
    assert mp.isImageBasedSubtitle("/f.mkv", 2, codec="mystery") is True
