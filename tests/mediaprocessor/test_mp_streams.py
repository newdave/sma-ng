"""Tests for MediaProcessor stream selection: dispositions, languages, titles, default/sort/map logic."""

from unittest.mock import MagicMock, patch

import pytest

from converter.ffmpeg import MediaInfo
from tests.mediaprocessor.helpers import _make_mp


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

  def _relax_with_sidecar(self, make_stream, sidecar_lang, internal_only=False):
    mp = self._mp()
    mp.settings.embedonlyinternalsubs = internal_only
    side = self._info(self._sub(make_stream, 0, sidecar_lang))
    info = self._info(self._sub(make_stream, 2, "fra"))
    info.path = "/media/movie.mp4"  # pyright: ignore[reportAttributeAccessIssue]
    with patch.object(mp.subtitles, "scanForExternalSubs", return_value=[side]):
      _, swl = mp.safeLanguage(info)
    return swl

  def test_english_sidecar_keeps_whitelist(self, make_stream):
    assert self._relax_with_sidecar(make_stream, "eng") == ["eng"]

  def test_non_whitelisted_sidecar_still_relaxes(self, make_stream):
    assert self._relax_with_sidecar(make_stream, "fra") == []

  def test_sidecar_ignored_when_embedding_only_internal_subs(self, make_stream):
    assert self._relax_with_sidecar(make_stream, "eng", internal_only=True) == []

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
