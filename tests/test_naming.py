"""Tests for resources/naming.py - template-based file naming engine."""

import os
from unittest.mock import MagicMock, patch

import pytest

from converter.ffmpeg import MediaInfo
from resources.metadata import MediaType, update_plexmatch
from resources.naming import (
  DEFAULT_MOVIE_TEMPLATE,
  DEFAULT_TV_TEMPLATE,
  NamingData,
  apply_template,
  generate_name,
  rename_file,
  sanitize_filename,
)


class TestSanitizeFilename:
  def test_removes_unsafe_chars(self):
    assert sanitize_filename('movie: the "sequel"') == "movie the sequel"

  def test_removes_path_separators(self):
    assert sanitize_filename("a/b\\c") == "abc"

  def test_strips_dots_and_spaces(self):
    assert sanitize_filename("  title. ") == "title"

  def test_preserves_normal_chars(self):
    assert sanitize_filename("The Matrix (1999)") == "The Matrix (1999)"


class TestApplyTemplate:
  def _tv_data(self, **overrides):
    d = NamingData()
    d.series_title = "Doc (US)"
    d.series_year = "2025"
    d.series_titleyear = "Doc (US) (2025)"
    d.season = 2
    d.episode = 18
    d.episodes = [18]
    d.episode_title = "Orientation"
    d.episode_cleantitle = "Orientation"
    d.quality = "1080p"
    d.quality_full = "HDTV-1080p"
    d.source = "HDTV"
    d.video_codec = "x265"
    d.audio_codec = "EAC3"
    d.audio_channels = "5.1"
    d.hdr = ""
    d.release_group = "MeGusta"
    for k, v in overrides.items():
      setattr(d, k, v)
    return d

  def _movie_data(self, **overrides):
    d = NamingData()
    d.movie_title = "The Matrix"
    d.movie_cleantitle = "The Matrix"
    d.movie_year = "1999"
    d.quality = "1080p"
    d.quality_full = "BluRay-1080p"
    d.source = "BluRay"
    d.video_codec = "x265"
    d.audio_codec = "DTS-HD MA"
    d.audio_channels = "7.1"
    d.hdr = ""
    d.release_group = "FGT"
    for k, v in overrides.items():
      setattr(d, k, v)
    return d

  def test_tv_default_template(self):
    data = self._tv_data()
    result = apply_template(DEFAULT_TV_TEMPLATE, data)
    assert "Doc (US) (2025)" in result
    assert "S02E18" in result
    assert "Orientation" in result
    assert "HDTV-1080p" in result
    assert "EAC3 5.1" in result
    assert "x265" in result
    assert "-MeGusta" in result

  def test_movie_default_template(self):
    data = self._movie_data()
    result = apply_template(DEFAULT_MOVIE_TEMPLATE, data)
    assert "The Matrix" in result
    assert "1999" in result
    assert "BluRay-1080p" in result
    assert "DTS-HD MA 7.1" in result
    assert "x265" in result
    assert "-FGT" in result

  def test_zero_padded_season_episode(self):
    data = self._tv_data(season=1, episode=5)
    result = apply_template("S{season:00}E{episode:00}", data)
    assert result == "S01E05"

  def test_optional_release_group_present(self):
    data = self._tv_data(release_group="LOL")
    result = apply_template("{Series TitleYear}{-ReleaseGroup}", data)
    assert result == "Doc (US) (2025)-LOL"

  def test_optional_release_group_absent(self):
    data = self._tv_data(release_group="")
    result = apply_template("{Series TitleYear}{-ReleaseGroup}", data)
    assert result == "Doc (US) (2025)"

  def test_bracket_optional_present(self):
    data = self._tv_data()
    result = apply_template("{[Quality Full]}", data)
    assert result == "[HDTV-1080p]"

  def test_bracket_optional_absent(self):
    data = self._tv_data(quality_full="")
    result = apply_template("{[Quality Full]}", data)
    assert result == ""

  def test_hdr_token_present(self):
    data = self._tv_data(hdr="HDR")
    result = apply_template("{[VideoDynamicRangeType]}", data)
    assert result == "[HDR]"

  def test_hdr_token_absent(self):
    data = self._tv_data(hdr="")
    result = apply_template("{[VideoDynamicRangeType]}", data)
    assert result == ""

  def test_full_example_output(self):
    """Verify the exact example from the requirements."""
    data = self._tv_data()
    template = "{Series TitleYear} - S{season:00}E{episode:00} - {Episode CleanTitle} [{Quality Full}][{AudioCodec} {AudioChannels}][{VideoCodec}]{-ReleaseGroup}"
    result = apply_template(template, data)
    expected = "Doc (US) (2025) - S02E18 - Orientation [HDTV-1080p][EAC3 5.1][x265]-MeGusta"
    assert result == expected

  def test_cleans_double_spaces(self):
    data = self._tv_data(episode_cleantitle="")
    result = apply_template("{Series TitleYear} - {Episode CleanTitle} test", data)
    assert "  " not in result

  def test_sanitizes_result(self):
    data = self._tv_data(episode_cleantitle='What: "Really"?')
    result = apply_template("{Episode CleanTitle}", data)
    assert ":" not in result
    assert '"' not in result


class TestNamingDataFromMediaInfo:
  def test_video_codec_mapping(self, make_media_info):
    info = make_media_info(video_codec="h264", video_width=1920)
    data = NamingData()
    data.from_mediainfo(info)
    assert data.video_codec == "x264"
    assert data.quality == "1080p"

  def test_audio_codec_mapping(self, make_media_info):
    info = make_media_info(audio_codec="eac3", audio_channels=6)
    data = NamingData()
    data.from_mediainfo(info)
    assert data.audio_codec == "EAC3"
    assert data.audio_channels == "5.1"

  def test_4k_quality(self, make_media_info):
    info = make_media_info(video_width=3840)
    data = NamingData()
    data.from_mediainfo(info)
    assert data.quality == "2160p"

  def test_720p_quality(self, make_media_info):
    info = make_media_info(video_width=1280)
    data = NamingData()
    data.from_mediainfo(info)
    assert data.quality == "720p"

  def test_guessit_source(self, make_media_info):
    info = make_media_info()
    data = NamingData()
    data.from_mediainfo(info, guess_data={"source": "bluray", "release_group": "FGT"})
    assert data.source == "Bluray"
    assert data.release_group == "FGT"


class TestNamingDataFromTagdata:
  def test_tv_metadata(self):
    tagdata = MagicMock()
    tagdata.mediatype = MagicMock()
    tagdata.mediatype.name = "TV"
    # Make MediaType.TV comparison work
    from resources.metadata import MediaType

    tagdata.mediatype = MediaType.TV
    tagdata.showname = "Breaking Bad"
    tagdata.showdata = {"first_air_date": "2008-01-20"}
    tagdata.season = 3
    tagdata.episode = 10
    tagdata.episodes = [10]
    tagdata.title = "Fly"

    data = NamingData()
    data.from_tagdata(tagdata)
    assert data.series_title == "Breaking Bad"
    assert data.series_year == "2008"
    assert data.series_titleyear == "Breaking Bad (2008)"
    assert data.season == 3
    assert data.episode == 10
    assert data.episode_cleantitle == "Fly"

  def test_movie_metadata(self):
    from resources.metadata import MediaType

    tagdata = MagicMock()
    tagdata.mediatype = MediaType.Movie
    tagdata.title = "The Matrix"
    tagdata.date = "1999-03-31"

    data = NamingData()
    data.from_tagdata(tagdata)
    assert data.movie_title == "The Matrix"
    assert data.movie_cleantitle == "The Matrix"
    assert data.movie_year == "1999"


class TestRenameFile:
  def test_rename_success(self, tmp_path):
    src = tmp_path / "old_name.mp4"
    src.touch()
    result = rename_file(str(src), "new_name")
    assert os.path.basename(result) == "new_name.mp4"
    assert os.path.exists(result)
    assert not os.path.exists(str(src))

  def test_preserves_extension(self, tmp_path):
    src = tmp_path / "file.mkv"
    src.touch()
    result = rename_file(str(src), "renamed")
    assert result.endswith(".mkv")

  def test_no_change_if_same_name(self, tmp_path):
    src = tmp_path / "same.mp4"
    src.touch()
    result = rename_file(str(src), "same")
    assert result == str(src)

  def test_no_overwrite_existing(self, tmp_path):
    src = tmp_path / "file1.mp4"
    existing = tmp_path / "file2.mp4"
    src.touch()
    existing.touch()
    result = rename_file(str(src), "file2")
    # Should NOT overwrite, returns original
    assert result == str(src)


class TestGenerateName:
  @patch("resources.readsettings.ReadSettings._validate_binaries")
  def test_disabled_returns_none(self, mock_validate, make_media_info):
    settings = MagicMock()
    settings.naming_enabled = False
    result = generate_name("/file.mp4", make_media_info(), None, settings)
    assert result is None

  @patch("resources.readsettings.ReadSettings._validate_binaries")
  def test_generates_tv_name(self, mock_validate, make_media_info):
    from resources.metadata import MediaType

    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = DEFAULT_TV_TEMPLATE
    settings.sonarr_instances = []

    tagdata = MagicMock()
    tagdata.mediatype = MediaType.TV
    tagdata.showname = "Test Show"
    tagdata.showdata = {"first_air_date": "2020-01-01"}
    tagdata.season = 1
    tagdata.episode = 1
    tagdata.episodes = [1]
    tagdata.title = "Pilot"

    info = make_media_info(video_codec="hevc", video_width=1920, audio_codec="aac", audio_channels=2)
    result = generate_name("/tv/test.mp4", info, tagdata, settings)
    assert result is not None
    assert "Test Show" in result
    assert "S01E01" in result
    assert "Pilot" in result


class TestGenerateNameEdgeCases:
  """Tests covering naming.py generate_name branches not yet hit."""

  def _tv_tagdata(self):
    from resources.metadata import MediaType

    td = MagicMock()
    td.mediatype = MediaType.TV
    td.showname = "My Show"
    td.showdata = {"first_air_date": "2021-01-01"}
    td.season = 1
    td.episode = 2
    td.episodes = [2]
    td.title = "Episode Two"
    return td

  def _movie_tagdata(self):
    from resources.metadata import MediaType

    td = MagicMock()
    td.mediatype = MediaType.Movie
    td.title = "My Movie"
    td.date = "2021-06-01"
    return td

  def test_empty_template_returns_none(self, make_media_info):
    """apply_template returning '' causes generate_name to return None."""
    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_movie_template = ""  # empty → sanitize_filename('') == ''
    settings.radarr_instances = []
    result = generate_name("/movies/film.mp4", make_media_info(), self._movie_tagdata(), settings)
    assert result is None

  @patch("resources.naming._requests")
  def test_sonarr_instance_path_match(self, mock_requests, make_media_info):
    """generate_name tries Sonarr API when filepath starts with instance path."""
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
      "series": {"title": "API Show", "year": 2021},
      "episodes": [{"seasonNumber": 1, "episodeNumber": 2, "title": "API Episode"}],
      "parsedEpisodeInfo": {"quality": {"quality": {"name": "WEBDL-1080p", "resolution": 1080}}, "releaseGroup": "GRP"},
    }
    mock_requests.get.return_value = mock_resp

    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = DEFAULT_TV_TEMPLATE
    settings.sonarr_instances = [{"path": "/tv/", "host": "localhost", "port": 8989, "apikey": "key", "ssl": False, "webroot": ""}]

    result = generate_name("/tv/show/ep.mp4", make_media_info(), self._tv_tagdata(), settings)
    assert result is not None
    assert "API Show" in result

  @patch("resources.naming._requests")
  def test_radarr_instance_path_match(self, mock_requests, make_media_info):
    """generate_name tries Radarr API when filepath starts with instance path."""
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
      "movie": {"title": "API Movie", "year": 2021},
      "parsedMovieInfo": {"quality": {"quality": {"name": "Bluray-2160p", "resolution": 2160}}, "releaseGroup": "FGT"},
    }
    mock_requests.get.return_value = mock_resp

    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_movie_template = DEFAULT_MOVIE_TEMPLATE
    settings.radarr_instances = [{"path": "/movies/", "host": "localhost", "port": 7878, "apikey": "key", "ssl": False, "webroot": ""}]

    result = generate_name("/movies/film.mp4", make_media_info(), self._movie_tagdata(), settings)
    assert result is not None
    assert "API Movie" in result

  def test_instance_path_no_match_uses_local(self, make_media_info):
    """Instance with non-matching path falls back to local data."""
    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = "{Series TitleYear} - S{season:00}E{episode:00}"
    settings.sonarr_instances = [{"path": "/other/", "host": "localhost", "port": 8989, "apikey": "key"}]

    result = generate_name("/tv/show/ep.mp4", make_media_info(), self._tv_tagdata(), settings)
    assert result is not None
    assert "My Show" in result  # local data used

  @patch("resources.naming._requests")
  def test_instance_without_apikey_or_on_sibling_path_is_not_queried(self, mock_requests, make_media_info):
    """Behaviour change (SMANG-32): naming uses the shared arr lookup, which skips
    instances with no API key and matches paths on directory boundaries."""
    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = "{Series TitleYear} - S{season:00}E{episode:00}"
    settings.sonarr_instances = [
      {"path": "/tv-anime", "host": "localhost", "port": 8989, "apikey": ""},
      {"path": "/tv", "host": "localhost", "port": 8989, "apikey": "key"},
    ]

    result = generate_name("/tv-anime/show/ep.mp4", make_media_info(), self._tv_tagdata(), settings)
    mock_requests.get.assert_not_called()
    assert "My Show" in result

  @patch("resources.naming._requests")
  def test_lookup_path_used_for_api_match_when_output_in_temp_dir(self, mock_requests, make_media_info):
    """When the output file is in a temp/output dir, lookup_path (the original
    input path) is used for Sonarr path-prefix matching instead of filepath.

    Regression test: without lookup_path the Sonarr API is never called when
    output-directory is set, causing the renamer to fall back to TMDB data
    which may return a placeholder name like 'Episode 0'.
    """
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
      "series": {"title": "The Late Show with Stephen Colbert", "year": 2015},
      "episodes": [{"seasonNumber": 11, "episodeNumber": 135, "title": "Anne Hathaway / Josh Johnson"}],
      "parsedEpisodeInfo": {"quality": {"quality": {"name": "HDTV-720p", "resolution": 720}}, "releaseGroup": "MeGusta"},
    }
    mock_requests.get.return_value = mock_resp

    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = DEFAULT_TV_TEMPLATE
    settings.sonarr_instances = [{"path": "/mnt/unionfs/Media/TV/", "host": "sonarr", "port": 8989, "apikey": "key", "ssl": False, "webroot": ""}]

    # filepath is in the temp output-directory — does NOT start with instance path
    temp_output = "/transcodes/sma/The Late Show with Stephen Colbert (2015) - S11E00.mp4"
    # lookup_path is the original source file — DOES start with instance path
    original_input = "/mnt/unionfs/Media/TV/1080P/The Late Show with Stephen Colbert (2015)/Season 11/episode.mkv"

    result = generate_name(temp_output, make_media_info(), self._tv_tagdata(), settings, lookup_path=original_input)
    assert result is not None
    assert "Anne Hathaway" in result
    assert "S11E135" in result or "E135" in result

  @patch("resources.naming._requests")
  def test_without_lookup_path_temp_dir_misses_api(self, mock_requests, make_media_info):
    """Without lookup_path, a temp output path does not match the Sonarr
    instance path and falls back to local TMDB data (the pre-fix behaviour).
    """
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
      "series": {"title": "The Late Show with Stephen Colbert", "year": 2015},
      "episodes": [{"seasonNumber": 11, "episodeNumber": 135, "title": "Anne Hathaway / Josh Johnson"}],
    }
    mock_requests.get.return_value = mock_resp

    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = "{Series TitleYear} - S{season:00}E{episode:00} - {Episode CleanTitle}"
    settings.sonarr_instances = [{"path": "/mnt/unionfs/Media/TV/", "host": "sonarr", "port": 8989, "apikey": "key", "ssl": False, "webroot": ""}]

    temp_output = "/transcodes/sma/The Late Show with Stephen Colbert (2015) - S11E00.mp4"

    # No lookup_path → API is never reached → local tagdata (episode 2, "Episode Two") used
    result = generate_name(temp_output, make_media_info(), self._tv_tagdata(), settings)
    assert result is not None
    # Sonarr mock should NOT have been called (temp path doesn't match instance path)
    mock_requests.get.assert_not_called()
    assert "My Show" in result  # local tagdata used

  def test_episode0_with_date_uses_airdate_template(self, make_media_info):
    """Episode 0 with a date in the filename uses the airdate template.
    The placeholder 'Episode 0' title must be stripped from the result.
    """
    from resources.metadata import MediaType

    td = MagicMock()
    td.mediatype = MediaType.TV
    td.showname = "The Late Show with Stephen Colbert"
    td.showdata = {"first_air_date": "2015-09-08"}
    td.season = 11
    td.episode = 0
    td.episodes = [0]
    td.title = "Episode 0"

    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = "{Series TitleYear} - S{season:00}E{episode:00} - {Episode CleanTitle}"
    settings.naming_tv_airdate_template = "{Series TitleYear} - {Air-Date} - {Episode CleanTitle}"
    settings.sonarr_instances = []

    date_based_path = (
      "/mnt/unionfs/Media/TV/1080P/The Late Show with Stephen Colbert (2015) {tvdb-289574}"
      "/Season 11/The Late Show with Stephen Colbert (2015) - 2026-04-15 - "
      "Bette Midler Tim Meadows [HDTV-1080p][AAC 2.0][x265]-MeGusta.mkv"
    )

    result = generate_name(date_based_path, make_media_info(), td, settings)
    assert result is not None
    assert "2026-04-15" in result
    assert "E00" not in result
    assert "Episode 0" not in result

  def test_date_based_guard_only_applies_to_episode0(self, make_media_info):
    """The date-based guard must NOT fire when the episode number is non-zero,
    even if the filename contains a date.  A valid episode should still be renamed.
    """
    from resources.metadata import MediaType

    td = MagicMock()
    td.mediatype = MediaType.TV
    td.showname = "Some Show"
    td.showdata = {"first_air_date": "2020-01-01"}
    td.season = 3
    td.episode = 5
    td.episodes = [5]
    td.title = "Good Episode"

    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = "{Series TitleYear} - S{season:00}E{episode:00} - {Episode CleanTitle}"
    settings.sonarr_instances = []

    date_path = "/tv/Some Show/Season 03/Some Show - 2020-03-10 - Good Episode.mkv"

    result = generate_name(date_path, make_media_info(), td, settings)
    assert result is not None
    assert "S03E05" in result

  def test_episode0_without_date_skips_rename(self, make_media_info):
    """Episode 0 with no air date anywhere (no Sonarr data, no date in
    filename) must return None — there is nothing useful to name it.
    A non-date title ('Unaired Pilot') is NOT a placeholder so it should
    still be usable if an air date is found; without one, skip.
    """
    from resources.metadata import MediaType

    td = MagicMock()
    td.mediatype = MediaType.TV
    td.showname = "Breaking Bad"
    td.showdata = {"first_air_date": "2008-01-20"}
    td.season = 0
    td.episode = 0
    td.episodes = [0]
    td.title = "Unaired Pilot"

    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = "{Series TitleYear} - S{season:00}E{episode:00} - {Episode CleanTitle}"
    settings.naming_tv_airdate_template = "{Series TitleYear} - {Air-Date} - {Episode CleanTitle}"
    settings.sonarr_instances = []

    # No date in path at all
    path = "/tv/Breaking Bad/Specials/Breaking.Bad.S00E00.Unaired.Pilot.mkv"

    result = generate_name(path, make_media_info(), td, settings)
    assert result is None


class TestApplyFormatBranches:
  """Cover uncovered _apply_format branches inside apply_template."""

  def _data(self):
    d = NamingData()
    d.series_titleyear = "Show (2020)"
    d.season = 1
    d.episode = 3
    d.episodes = [3]
    d.episode_cleantitle = "Ep"
    d.quality_full = ""
    d.audio_codec = ""
    d.audio_channels = ""
    d.video_codec = ""
    d.release_group = ""
    d.movie_title = ""
    d.movie_cleantitle = ""
    d.movie_year = ""
    d.series_title = ""
    d.series_year = ""
    d.source = ""
    d.quality = ""
    d.hdr = ""
    d.episode_title = ""
    return d

  def test_single_element_list_returns_first(self):
    """_apply_format([x], fmt) returns just the formatted element (line 328)."""
    d = self._data()
    d.episodes = [7]
    d.episode = 7
    result = apply_template("S{season:00}E{episode:00}", d)
    assert result == "S01E07"

  def test_string_digit_zero_padded(self):
    """_apply_format pads a string digit value (lines 339-340)."""
    # season as string digit — token_map always uses int but we can exercise
    # via a custom token by calling the template with a string-season attribute
    # The easiest path: NamingData.season is an int, but if we make a direct
    # call we need access to _apply_format. Test via apply_template with
    # a string value in the map → not directly accessible. Instead verify the
    # real path: when episode is int, zfill is used on str(val).
    d = self._data()
    d.episode = 5
    d.episodes = [5]
    result = apply_template("E{episode:000}", d)
    assert result == "E005"

  def test_format_truncation(self):
    """_apply_format truncates string with numeric spec like :10 (line 343-344)."""
    d = self._data()
    d.episode_cleantitle = "A Very Long Episode Title Here"
    result = apply_template("{Episode CleanTitle:10}", d)
    assert result == "A Very Lon"

  def test_format_unknown_spec_returns_str(self):
    """_apply_format falls through to str(val) for unrecognised format (line 344)."""
    d = self._data()
    d.season = 3
    # Non-digit, non-zero-pad spec → falls through to return str(val)[:int_or_all]
    # ':0x' is not all-zeros and not all-digits → hits the last `return str(val)`
    result = apply_template("{season:0x}", d)
    assert "3" in result  # still produces something sensible


class TestGetSourceBranches:
  def test_non_string_source_returns_empty(self):
    """_get_source returns '' when guess_data source is not a str (line 87)."""
    from resources.naming import _get_source

    # Pass a list value for 'source' — the isinstance(source, str) check fails
    result = _get_source({"source": ["bluray", "web"]})
    assert result == ""


class TestPlexmatch:
  """Test .plexmatch file generation."""

  def _tv_tagdata(self, episode=3, episodes=None):
    tagdata = MagicMock()
    tagdata.mediatype = MediaType.TV
    tagdata.showname = "Detectorists"
    tagdata.showdata = {"first_air_date": "2014-10-02"}
    tagdata.season = 1
    tagdata.episode = episode
    tagdata.episodes = episodes or [episode]
    tagdata.title = "Episode 3"
    tagdata.tmdbid = "61855"
    tagdata.tvdbid = "280847"
    tagdata.imdbid = "tt4082744"
    return tagdata

  def _movie_tagdata(self):
    tagdata = MagicMock()
    tagdata.mediatype = MediaType.Movie
    tagdata.title = "The Matrix"
    tagdata.date = "1999-03-31"
    tagdata.tmdbid = "603"
    tagdata.imdbid = None
    return tagdata

  def _settings(self, enabled=True):
    s = MagicMock()
    s.plexmatch_enabled = enabled
    return s

  def test_tv_creates_plexmatch(self, tmp_path):
    show_dir = tmp_path / "Detectorists"
    season_dir = show_dir / "Season 01"
    season_dir.mkdir(parents=True)
    ep_file = season_dir / "Detectorists S01E03.mp4"
    ep_file.touch()

    update_plexmatch(str(ep_file), self._tv_tagdata(), self._settings())

    plexmatch = show_dir / ".plexmatch"
    assert plexmatch.exists()
    content = plexmatch.read_text()
    assert "Title: Detectorists" in content
    assert "Year: 2014" in content
    assert "tvdbid: 280847" in content
    assert "imdbid: tt4082744" in content
    assert "Episode: S01E03:" in content

  def test_tv_accumulates_episodes(self, tmp_path):
    show_dir = tmp_path / "Show"
    s1_dir = show_dir / "Season 01"
    s1_dir.mkdir(parents=True)

    # First episode
    ep1 = s1_dir / "ep01.mp4"
    ep1.touch()
    td1 = self._tv_tagdata(episode=1, episodes=[1])
    td1.season = 1
    update_plexmatch(str(ep1), td1, self._settings())

    # Second episode
    ep2 = s1_dir / "ep02.mp4"
    ep2.touch()
    td2 = self._tv_tagdata(episode=2, episodes=[2])
    td2.season = 1
    update_plexmatch(str(ep2), td2, self._settings())

    content = (show_dir / ".plexmatch").read_text()
    assert "Episode: S01E01:" in content
    assert "Episode: S01E02:" in content

  def test_tv_episodes_sorted(self, tmp_path):
    show_dir = tmp_path / "Show"
    s_dir = show_dir / "Season 02"
    s_dir.mkdir(parents=True)

    for ep_num in [5, 2, 8]:
      f = s_dir / ("ep%02d.mp4" % ep_num)
      f.touch()
      td = self._tv_tagdata(episode=ep_num, episodes=[ep_num])
      td.season = 2
      update_plexmatch(str(f), td, self._settings())

    lines = (show_dir / ".plexmatch").read_text().strip().split("\n")
    ep_lines = [l for l in lines if l.startswith("Episode:")]
    keys = [l.split(":")[1].strip() for l in ep_lines]
    assert keys == sorted(keys)

  def test_movie_creates_plexmatch(self, tmp_path):
    movie_dir = tmp_path / "The Matrix (1999)"
    movie_dir.mkdir()
    movie_file = movie_dir / "The Matrix.mp4"
    movie_file.touch()

    update_plexmatch(str(movie_file), self._movie_tagdata(), self._settings())

    plexmatch = movie_dir / ".plexmatch"
    assert plexmatch.exists()
    content = plexmatch.read_text()
    assert "Title: The Matrix" in content
    assert "Year: 1999" in content
    assert "Guid: tmdb://603" in content

  def test_disabled_no_file(self, tmp_path):
    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    f = movie_dir / "movie.mp4"
    f.touch()

    update_plexmatch(str(f), self._movie_tagdata(), self._settings(enabled=False))
    assert not (movie_dir / ".plexmatch").exists()

  def test_no_tagdata_no_file(self, tmp_path):
    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    f = movie_dir / "movie.mp4"
    f.touch()

    update_plexmatch(str(f), None, self._settings())
    assert not (movie_dir / ".plexmatch").exists()


class TestGetQualityLabel:
  from resources.naming import _get_quality_label

  def test_8k(self):
    from resources.naming import _get_quality_label

    assert _get_quality_label(7680) == "4320p"

  def test_4k(self):
    from resources.naming import _get_quality_label

    assert _get_quality_label(3840) == "2160p"

  def test_1080p(self):
    from resources.naming import _get_quality_label

    assert _get_quality_label(1920) == "1080p"

  def test_720p(self):
    from resources.naming import _get_quality_label

    assert _get_quality_label(1280) == "720p"

  def test_sd(self):
    from resources.naming import _get_quality_label

    assert _get_quality_label(640) == "SD"

  def test_zero(self):
    from resources.naming import _get_quality_label

    assert _get_quality_label(0) == "SD"


class TestGetSource:
  def test_known_source(self):
    from resources.naming import _get_source

    assert _get_source({"source": "bluray"}) == "Bluray"

  def test_unknown_source_passthrough(self):
    from resources.naming import _get_source

    assert _get_source({"source": "unknown"}) == "unknown"

  def test_empty_source(self):
    from resources.naming import _get_source

    assert _get_source({}) == ""

  def test_webrip(self):
    from resources.naming import _get_source

    assert _get_source({"source": "webrip"}) == "WEBRip"


class TestGetReleaseGroup:
  def test_present(self):
    from resources.naming import _get_release_group

    assert _get_release_group({"release_group": "FGT"}) == "FGT"

  def test_absent(self):
    from resources.naming import _get_release_group

    assert _get_release_group({}) == ""


class TestApplyTemplateFormatSpec:
  def test_zero_pad_three_digits(self):
    data = NamingData()
    data.season = 1
    data.episode = 5
    result = apply_template("S{season:000}E{episode:000}", data)
    assert result == "S001E005"

  def test_truncation(self):
    data = NamingData()
    data.movie_title = "A Very Long Title"
    result = apply_template("{Movie Title:10}", data)
    assert result == "A Very Lon"


class TestNamingDataFromTagdataEdgeCases:
  def test_none_tagdata(self):
    data = NamingData()
    data.from_tagdata(None)
    assert data.series_title == ""

  def test_tv_no_year(self):
    from resources.metadata import MediaType

    tagdata = MagicMock()
    tagdata.mediatype = MediaType.TV
    tagdata.showname = "Show"
    tagdata.showdata = {}
    tagdata.season = 1
    tagdata.episode = 1
    tagdata.episodes = [1]
    tagdata.title = "Pilot"
    data = NamingData()
    data.from_tagdata(tagdata)
    assert data.series_titleyear == "Show"

  def test_movie_no_date(self):
    from resources.metadata import MediaType

    tagdata = MagicMock()
    tagdata.mediatype = MediaType.Movie
    tagdata.title = "Movie"
    tagdata.date = ""
    data = NamingData()
    data.from_tagdata(tagdata)
    assert data.movie_year == ""


class TestNamingDataFromMediaInfoEdgeCases:
  def test_no_video(self):
    info = MediaInfo()
    data = NamingData()
    data.from_mediainfo(info)
    assert data.video_codec == ""
    assert data.quality == ""

  def test_no_audio(self, make_stream):
    info = MediaInfo()
    v = make_stream(type="video", codec="h264", video_width=1920)
    v.framedata = {}
    info.streams.append(v)
    data = NamingData()
    data.from_mediainfo(info)
    assert data.audio_codec == ""

  def test_atmos_detection(self, make_stream):
    info = MediaInfo()
    v = make_stream(type="video", codec="h264", video_width=1920)
    v.framedata = {}
    info.streams.append(v)
    a = make_stream(type="audio", codec="eac3", index=1, audio_channels=8, audio_samplerate=48000, profile="Atmos")
    info.streams.append(a)
    data = NamingData()
    data.from_mediainfo(info)
    assert "Atmos" in data.audio_codec

  def test_dts_hd_ma_detection(self, make_stream):
    info = MediaInfo()
    v = make_stream(type="video", codec="h264", video_width=1920)
    v.framedata = {}
    info.streams.append(v)
    a = make_stream(type="audio", codec="dts", index=1, audio_channels=8, audio_samplerate=48000, profile="DTS-HD MA")
    info.streams.append(a)
    data = NamingData()
    data.from_mediainfo(info)
    assert data.audio_codec == "DTS-HD MA"

  def test_hdr_detection(self, make_stream):
    info = MediaInfo()
    v = make_stream(type="video", codec="h265", video_width=3840)
    v.framedata = {"color_transfer": "smpte2084"}
    v.color = {}
    info.streams.append(v)
    data = NamingData()
    data.from_mediainfo(info)
    assert data.hdr == "HDR10"

  @pytest.mark.parametrize(
    "transfer, side_data, dv_profile, expected",
    [
      ("arib-std-b67", [], None, "HLG"),
      ("smpte2084", [{"side_data_type": "HDR Dynamic Metadata SMPTE2094-40 (HDR10+)"}], None, "HDR10Plus"),
      ("smpte2084", [], 8, "DV HDR10"),
      ("", [], 5, "DV"),
      ("bt709", [], None, ""),
    ],
  )
  def test_hdr_matches_arr_dynamic_range_type(self, make_stream, transfer, side_data, dv_profile, expected):
    info = MediaInfo()
    v = make_stream(type="video", codec="h265", video_width=3840)
    v.framedata = {"color_transfer": transfer, "side_data_list": side_data}
    v.color = {}
    v.dv_profile = dv_profile
    info.streams.append(v)
    data = NamingData()
    data.from_mediainfo(info)
    assert data.hdr == expected


class TestArrParseResponse:
  """Sonarr/Radarr /api/v3/parse nest quality and release group under parsed*Info."""

  RADARR = {
    "parsedMovieInfo": {
      "quality": {"quality": {"id": 19, "name": "Bluray-2160p", "source": "bluray", "resolution": 2160}},
      "releaseGroup": "hallowed",
    },
    "movie": {"title": "Deadpool 2", "year": 2018, "tmdbId": 383498},
  }

  def test_radarr_quality_name_is_quality_full(self):
    d = NamingData()
    d.quality, d.source, d.quality_full = "2160p", "Ultra HD Blu-ray", "Ultra HD Blu-ray-2160p"
    d._apply_arr_quality(self.RADARR)
    assert (d.quality_full, d.quality, d.source, d.release_group) == ("Bluray-2160p", "2160p", "Bluray", "hallowed")

  def test_sonarr_parsed_episode_info(self):
    d = NamingData()
    d._apply_arr_quality({"parsedEpisodeInfo": {"quality": {"quality": {"name": "WEBDL-1080p", "resolution": 1080}}, "releaseGroup": "NTb"}})
    assert (d.quality_full, d.release_group) == ("WEBDL-1080p", "NTb")

  def test_unknown_quality_keeps_local_data(self):
    d = NamingData()
    d.quality, d.source = "1080p", "Bluray"
    d._apply_arr_quality({"parsedMovieInfo": {"quality": {"quality": {"name": "Unknown", "resolution": 0}}}})
    assert d.quality_full == "Bluray-1080p"

  def test_deadpool_renders_like_radarr_plex_tmdb(self):
    d = NamingData()
    d.audio_codec, d.audio_channels, d.video_codec, d.hdr = "EAC3 Atmos", "7.1", "x265", "HDR10"
    d.quality, d.source = "2160p", "Ultra HD Blu-ray"
    d._apply_arr_quality(self.RADARR)
    d._apply_radarr_data(self.RADARR, MagicMock())
    assert apply_template(DEFAULT_MOVIE_TEMPLATE, d) == "Deadpool 2 (2018) {tmdb-383498} - [Bluray-2160p][EAC3 Atmos 7.1][HDR10][x265]-hallowed"


class TestArrTokenGrammar:
  def _data(self, **kw):
    d = NamingData()
    for k, v in kw.items():
      setattr(d, k, v)
    return d

  def test_bracket_spanning_two_tokens(self):
    tpl = "{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}"
    assert apply_template(tpl, self._data(audio_codec="EAC3", audio_channels="5.1")) == "[EAC3 5.1]"
    assert apply_template(tpl, self._data()) == ""

  def test_sonarr_default_episode_format(self):
    d = self._data(series_title="The Bear", series_year="2022", season=1, episode=1, episodes=[1], episode_cleantitle="System")
    d.quality_full, d.audio_codec, d.audio_channels, d.video_codec, d.release_group = "WEBDL-1080p", "EAC3", "5.1", "h264", "NTb"
    assert apply_template(DEFAULT_TV_TEMPLATE, d) == "The Bear (2022) - S01E01 - System [WEBDL-1080p][EAC3 5.1][h264]-NTb"

  def test_ultra_hd_bluray_guessit_source(self):
    from resources.naming import _get_source

    assert _get_source({"source": "Ultra HD Blu-ray"}) == "Bluray"
    assert _get_source({"source": "Ultra HD Blu-ray", "other": ["Remux"]}) == "Remux"


class TestRenameFileEdgeCases:
  def test_oserror_returns_original(self, tmp_path):
    src = tmp_path / "file.mp4"
    src.touch()
    with patch("os.link", side_effect=OSError("permission denied")), patch("os.rename", side_effect=OSError("permission denied")):
      result = rename_file(str(src), "new_name")
    assert result == str(src)


class TestNamingDataFromArrApi:
  def test_no_requests_returns_false(self):
    data = NamingData()
    with patch("resources.naming._requests", None):
      assert data._from_arr_api(None, "/file.mkv", "sonarr", MagicMock()) is False

  def test_no_apikey_returns_false(self):
    data = NamingData()
    assert data._from_arr_api({"host": "localhost", "port": 8989}, "/file.mkv", "sonarr", MagicMock()) is False

  @patch("resources.naming._requests")
  def test_sonarr_success(self, mock_requests):
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
      "series": {"title": "My Show", "year": 2023},
      "episodes": [{"seasonNumber": 1, "episodeNumber": 5, "title": "The One"}],
      "parsedEpisodeInfo": {"quality": {"quality": {"name": "HDTV-1080p", "resolution": 1080}}, "releaseGroup": "LOL"},
    }
    mock_requests.get.return_value = mock_resp
    data = NamingData()
    result = data._from_arr_api({"host": "localhost", "port": 8989, "apikey": "key"}, "/tv/show.mkv", "sonarr", MagicMock())
    assert result is True
    assert data.series_title == "My Show"
    assert data.episode == 5
    assert (data.quality_full, data.release_group) == ("HDTV-1080p", "LOL")

  @patch("resources.naming._requests")
  def test_radarr_success(self, mock_requests):
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"movie": {"title": "Movie Title", "year": 2020}, "parsedMovieInfo": {"quality": {"quality": {"name": "Bluray-2160p", "resolution": 2160}}, "releaseGroup": "FGT"}}
    mock_requests.get.return_value = mock_resp
    data = NamingData()
    result = data._from_arr_api({"host": "localhost", "port": 7878, "apikey": "key"}, "/movies/film.mkv", "radarr", MagicMock())
    assert result is True
    assert data.movie_title == "Movie Title"
    assert (data.quality_full, data.release_group) == ("Bluray-2160p", "FGT")


class TestMultiEpisodeNaming:
  """Tests for multi-episode filename formatting."""

  def _tv_data(self, **overrides):
    d = NamingData()
    d.series_title = "Breaking Bad"
    d.series_year = "2008"
    d.series_titleyear = "Breaking Bad (2008)"
    d.season = 3
    d.episode = 10
    d.episodes = [10]
    d.episode_title = "Fly"
    d.episode_cleantitle = "Fly"
    d.quality = "1080p"
    d.quality_full = "BluRay-1080p"
    d.source = "BluRay"
    d.video_codec = "x265"
    d.audio_codec = "AAC"
    d.audio_channels = "2.0"
    d.hdr = ""
    d.release_group = ""
    for k, v in overrides.items():
      setattr(d, k, v)
    return d

  def test_single_episode_unchanged(self):
    data = self._tv_data()
    result = apply_template("S{season:00}E{episode:00}", data)
    assert result == "S03E10"

  def test_two_episodes(self):
    data = self._tv_data(episodes=[1, 2], episode=1)
    result = apply_template("S{season:00}E{episode:00}", data)
    assert result == "S03E01-E02"

  def test_three_episodes(self):
    data = self._tv_data(episodes=[5, 6, 7], episode=5)
    result = apply_template("S{season:00}E{episode:00}", data)
    assert result == "S03E05-E07"

  def test_multi_episode_three_digit_pad(self):
    data = self._tv_data(episodes=[1, 2], episode=1)
    result = apply_template("S{season:000}E{episode:000}", data)
    assert result == "S003E001-E002"

  def test_multi_episode_no_format(self):
    data = self._tv_data(episodes=[10, 11], episode=10)
    result = apply_template("S{season}E{episode}", data)
    assert result == "S3E10-E11"

  def test_multi_episode_full_template(self):
    data = self._tv_data(episodes=[1, 2], episode=1, episode_title="Pilot / The Cat's in the Bag...", episode_cleantitle="Pilot  The Cat's in the Bag...", release_group="LOL")
    result = apply_template(DEFAULT_TV_TEMPLATE, data)
    assert "S03E01-E02" in result
    assert "The Cat's in the Bag..." in result
    assert "-LOL" in result

  def test_multi_episode_from_tagdata(self):
    """Test that NamingData.from_tagdata preserves multi-episode info."""
    from resources.metadata import MediaType

    tagdata = MagicMock()
    tagdata.mediatype = MediaType.TV
    tagdata.showname = "Test Show"
    tagdata.showdata = {"first_air_date": "2020-01-01"}
    tagdata.season = 1
    tagdata.episode = 1
    tagdata.episodes = [1, 2, 3]
    tagdata.title = "Part 1 / Part 2 / Part 3"

    data = NamingData()
    data.from_tagdata(tagdata)
    assert data.episodes == [1, 2, 3]
    assert data.episode == 1

    result = apply_template("S{season:00}E{episode:00}", data)
    assert result == "S01E01-E03"

  def test_multi_episode_from_tagdata_no_episodes_attr(self):
    """Test fallback when tagdata has no episodes attribute."""
    from resources.metadata import MediaType

    tagdata = MagicMock(spec=["mediatype", "showname", "showdata", "season", "episode", "title"])
    tagdata.mediatype = MediaType.TV
    tagdata.showname = "Test Show"
    tagdata.showdata = {"first_air_date": "2020-01-01"}
    tagdata.season = 1
    tagdata.episode = 5
    tagdata.title = "Episode 5"

    data = NamingData()
    data.from_tagdata(tagdata)
    assert data.episodes == [5]


class TestMultiEpisodePlexmatch:
  """Tests for multi-episode .plexmatch entries."""

  def test_multi_episode_creates_entries_for_all(self, tmp_path):
    show_root = tmp_path / "Show Name"
    season_dir = show_root / "Season 01"
    season_dir.mkdir(parents=True)
    ep_file = season_dir / "S01E01E02.mp4"
    ep_file.write_text("x")

    tagdata = MagicMock()
    tagdata.mediatype = MediaType.TV
    tagdata.showname = "Show Name"
    tagdata.showdata = {"first_air_date": "2020-01-15"}
    tagdata.tvdbid = 12345
    tagdata.imdbid = "tt1234567"
    tagdata.tmdbid = 99999
    tagdata.season = 1
    tagdata.episode = 1
    tagdata.episodes = [1, 2]

    from resources.metadata import _write_tv_plexmatch

    _write_tv_plexmatch(str(ep_file), tagdata, MagicMock())

    plexmatch = show_root / ".plexmatch"
    assert plexmatch.exists()
    content = plexmatch.read_text()
    assert "Episode: S01E01:" in content
    assert "Episode: S01E02:" in content

  def test_multi_episode_same_file_path(self, tmp_path):
    """Both episode entries should point to the same file."""
    show_root = tmp_path / "Show"
    season_dir = show_root / "Season 02"
    season_dir.mkdir(parents=True)
    ep_file = season_dir / "S02E05E06E07.mp4"
    ep_file.write_text("x")

    tagdata = MagicMock()
    tagdata.mediatype = MediaType.TV
    tagdata.showname = "Show"
    tagdata.showdata = {}
    tagdata.tvdbid = None
    tagdata.imdbid = None
    tagdata.tmdbid = 100
    tagdata.season = 2
    tagdata.episode = 5
    tagdata.episodes = [5, 6, 7]

    from resources.metadata import _write_tv_plexmatch

    _write_tv_plexmatch(str(ep_file), tagdata, MagicMock())

    content = (show_root / ".plexmatch").read_text()
    lines = [l for l in content.strip().split("\n") if l.startswith("Episode:")]
    assert len(lines) == 3
    # All entries point to same file
    paths = [l.split(":", 2)[2].strip() for l in lines]
    assert len(set(paths)) == 1


class TestExtractAirDate:
  """extract_air_date accepts common release-name date separators."""

  def _fn(self):
    from resources.naming import extract_air_date

    return extract_air_date

  def test_hyphenated(self):
    assert self._fn()("Show - 2026-09-16 - Title.mkv") == "2026-09-16"

  def test_dotted(self):
    assert self._fn()("Jimmy.Kimmel.2026.09.22.Sarah.Paulson.720p.HDTV.x264-MeGusta.mkv") == "2026-09-22"

  def test_underscored(self):
    assert self._fn()("Show_2026_09_16_Title.mkv") == "2026-09-16"

  def test_spaced(self):
    assert self._fn()("Show 2026 09 16 Title.mkv") == "2026-09-16"

  def test_mixed_separators_rejected(self):
    # Separator must be consistent — avoids matching '2049.10 80'-style noise.
    assert self._fn()("Blade Runner 2049.10-80.mkv") is None

  def test_invalid_month_rejected(self):
    assert self._fn()("Show.2026.13.01.mkv") is None

  def test_resolution_not_matched(self):
    assert self._fn()("Blade.Runner.2049.1080p.x265.mkv") is None

  def test_no_date(self):
    assert self._fn()("Some.Show.S01E02.mkv") is None


class TestDailySeriesNaming:
  """Daily (air-date) series must be named with the airdate template even when
  the episode number is non-zero — Sonarr numbers daily episodes with large
  per-season values (e.g. Jimmy Kimmel S24E2510) that TMDB does not share, so
  SxxExx names are unmatchable on re-import."""

  def _settings(self):
    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = "{Series TitleYear} - S{season:00}E{episode:00} - {Episode CleanTitle}"
    settings.naming_tv_airdate_template = "{Series TitleYear} - {Air-Date} - {Episode CleanTitle}"
    settings.sonarr_instances = []
    return settings

  def _kimmel_tagdata(self, title="Episode 2510"):
    td = MagicMock()
    td.mediatype = MediaType.TV
    td.showname = "Jimmy Kimmel Live!"
    td.showdata = {"first_air_date": "2003-01-26"}
    td.season = 24
    td.episode = 2510
    td.episodes = [2510]
    td.title = title
    td.date = None
    td.episode_substituted = False
    return td

  @patch("resources.naming._requests")
  def test_sonarr_daily_series_uses_airdate_template(self, mock_requests, make_media_info):
    """Sonarr parse reporting seriesType 'daily' forces the airdate template."""
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
      "series": {"title": "Jimmy Kimmel Live!", "year": 2003, "seriesType": "daily"},
      "episodes": [{"seasonNumber": 24, "episodeNumber": 2505, "title": "Bill Burr, H.E.R.", "airDate": "2026-09-16"}],
      "parsedEpisodeInfo": {"quality": {"quality": {"name": "HDTV-720p", "resolution": 720}}, "releaseGroup": "MeGusta"},
    }
    mock_requests.get.return_value = mock_resp

    settings = self._settings()
    settings.sonarr_instances = [{"path": "/tv/", "host": "sonarr", "port": 8989, "apikey": "key", "ssl": False, "webroot": ""}]

    td = self._kimmel_tagdata(title="Bill Burr, H.E.R.")
    path = "/tv/Jimmy Kimmel Live!/Season 24/Jimmy.Kimmel.2026.09.16.Bill.Burr.720p.HDTV.x264-MeGusta.mkv"
    result = generate_name(path, make_media_info(), td, settings)
    assert result is not None
    assert "2026-09-16" in result
    assert "Bill Burr" in result
    assert "E2505" not in result

  def test_placeholder_title_with_dotted_date_uses_airdate_template(self, make_media_info):
    """No Sonarr data: a TMDB placeholder title ('Episode 2510') plus a date in
    the source filename means the S/E numbering is untrustworthy — use the
    airdate template and drop the placeholder title."""
    td = self._kimmel_tagdata()
    path = "/tv/Jimmy Kimmel Live!/Season 24/Jimmy.Kimmel.2026.09.22.Sarah.Paulson.720p.HDTV.x264-MeGusta.mkv"
    result = generate_name(path, make_media_info(), td, self._settings())
    assert result is not None
    assert "2026-09-22" in result
    assert "E2510" not in result
    assert "Episode 2510" not in result

  def test_placeholder_title_without_date_keeps_standard_template(self, make_media_info):
    """Placeholder title but no date anywhere: nothing better to offer, keep SxxExx."""
    td = self._kimmel_tagdata()
    path = "/tv/Jimmy Kimmel Live!/Season 24/Jimmy.Kimmel.S24E2510.720p.HDTV.x264-MeGusta.mkv"
    result = generate_name(path, make_media_info(), td, self._settings())
    assert result is not None
    assert "S24E2510" in result

  def test_episode_substituted_uses_airdate_template(self, make_media_info):
    """Metadata that recovered the real episode via air-date matching proved the
    arr/TMDB numbering disagree — name by date, keeping the real title."""
    td = self._kimmel_tagdata(title="Sarah Paulson, Dua Lipa")
    td.episode = 108
    td.episodes = [108]
    td.date = "2026-09-22"
    td.episode_substituted = True
    path = "/tv/Jimmy Kimmel Live!/Season 24/Jimmy.Kimmel.2026.09.22.Sarah.Paulson.720p.HDTV.x264-MeGusta.mkv"
    result = generate_name(path, make_media_info(), td, self._settings())
    assert result is not None
    assert "2026-09-22" in result
    assert "Sarah Paulson" in result
    assert "E108" not in result

  def test_real_title_and_date_keeps_standard_template(self, make_media_info):
    """A weekly show whose filename happens to contain a date still uses SxxExx
    when the numbering was confirmed (real title, no daily signals)."""
    td = self._kimmel_tagdata(title="Good Episode")
    td.season = 3
    td.episode = 5
    td.episodes = [5]
    path = "/tv/Some Show/Season 03/Some Show - 2020-03-10 - Good Episode.mkv"
    result = generate_name(path, make_media_info(), td, self._settings())
    assert result is not None
    assert "S03E05" in result

  @patch("resources.naming._requests")
  def test_standard_series_with_literal_episode_title_keeps_sxxexx(self, mock_requests, make_media_info):
    """A standard weekly series whose episode is genuinely titled 'Episode 1'
    (common on international shows) must keep the SxxExx template even though
    Sonarr supplies an airDate — Sonarr affirmed the numbering."""
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
      "series": {"title": "Happy Valley", "year": 2014, "seriesType": "standard"},
      "episodes": [{"seasonNumber": 1, "episodeNumber": 1, "title": "Episode 1", "airDate": "2014-04-29"}],
      "parsedEpisodeInfo": {"quality": {"quality": {"name": "WEBDL-1080p", "resolution": 1080}}},
    }
    mock_requests.get.return_value = mock_resp

    settings = self._settings()
    settings.sonarr_instances = [{"path": "/tv/", "host": "sonarr", "port": 8989, "apikey": "key", "ssl": False, "webroot": ""}]

    td = self._kimmel_tagdata(title="Episode 1")
    td.showname = "Happy Valley"
    td.season = 1
    td.episode = 1
    td.episodes = [1]
    path = "/tv/Happy Valley/Season 01/Happy.Valley.S01E01.1080p.WEB-DL.mkv"
    result = generate_name(path, make_media_info(), td, settings)
    assert result is not None
    assert "S01E01" in result
    assert "Episode 1" in result
    assert "2014-04-29" not in result

  @patch("resources.naming._requests")
  def test_anime_series_keeps_sxxexx(self, mock_requests, make_media_info):
    """Sonarr seriesType 'anime' is not air-date based — keep SxxExx even with
    a placeholder-looking title and a date in the filename."""
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
      "series": {"title": "Some Anime", "year": 2020, "seriesType": "anime"},
      "episodes": [{"seasonNumber": 2, "episodeNumber": 7, "title": "Episode 7", "airDate": "2020-05-17"}],
    }
    mock_requests.get.return_value = mock_resp

    settings = self._settings()
    settings.sonarr_instances = [{"path": "/tv/", "host": "sonarr", "port": 8989, "apikey": "key", "ssl": False, "webroot": ""}]

    td = self._kimmel_tagdata(title="Episode 7")
    td.season = 2
    td.episode = 7
    td.episodes = [7]
    path = "/tv/Some Anime/Season 02/Some.Anime.2020.05.17.720p.mkv"
    result = generate_name(path, make_media_info(), td, settings)
    assert result is not None
    assert "S02E07" in result

  def test_impossible_date_rejected(self):
    """extract_air_date validates against the real calendar."""
    from resources.naming import extract_air_date

    assert extract_air_date("Show.2026.02.31.mkv") is None


class TestTrailingYearStripped:
  """Titles already ending in (YYYY) must not get the year appended twice."""

  def _tv_tagdata(self, showname, first_air="2026-01-01"):
    from resources.metadata import MediaType

    tagdata = MagicMock()
    tagdata.mediatype = MediaType.TV
    tagdata.showname = showname
    tagdata.showdata = {"first_air_date": first_air}
    tagdata.season = 1
    tagdata.episode = 5
    tagdata.episodes = [5]
    tagdata.title = "Ep"
    return tagdata

  def test_strip_helper(self):
    from resources.naming import strip_trailing_year

    assert strip_trailing_year("Rivals (2024)", "2024") == "Rivals"
    assert strip_trailing_year("Rivals (2024) ", 2024) == "Rivals"
    assert strip_trailing_year("Rivals", "2024") == "Rivals"
    assert strip_trailing_year("Show (US)", "2024") == "Show (US)"
    assert strip_trailing_year("Show (UK) (2020)", "2020") == "Show (UK)"
    assert strip_trailing_year("(2024)", "2024") == "(2024)"
    assert strip_trailing_year("Blade Runner 2049", "2049") == "Blade Runner 2049"
    assert strip_trailing_year("Rivals (2024)", "") == "Rivals (2024)"
    assert strip_trailing_year("Rivals (2024)", "2023") == "Rivals (2024)"
    assert strip_trailing_year(None, "2024") == ""

  def test_sonarr_title_with_year(self):
    data = NamingData()
    data._apply_sonarr_data({"series": {"title": "Treasure Island (2026)", "year": 2026}}, MagicMock())
    assert data.series_titleyear == "Treasure Island (2026)"
    assert data.series_title == "Treasure Island"

  def test_sonarr_title_without_year_unchanged(self):
    data = NamingData()
    data._apply_sonarr_data({"series": {"title": "Rivals", "year": 2024}}, MagicMock())
    assert data.series_titleyear == "Rivals (2024)"

  def test_sonarr_season_override_logged_single_line(self):
    data = NamingData()
    data.season = 2
    data.episode = 4
    log = MagicMock()
    data._apply_sonarr_data({"episodes": [{"seasonNumber": 3, "episodeNumber": 4}]}, log)
    assert data.season == 3
    msgs = [c.args[0] % c.args[1:] if len(c.args) > 1 else c.args[0] for c in log.info.call_args_list]
    assert any("S02E04" in m and "S03E04" in m and "Sonarr" in m and "\n" not in m for m in msgs)

  def test_sonarr_season_same_not_logged_at_info(self):
    data = NamingData()
    data.season = 2
    data.episode = 4
    log = MagicMock()
    data._apply_sonarr_data({"episodes": [{"seasonNumber": 2, "episodeNumber": 4}]}, log)
    log.info.assert_not_called()

  def test_sonarr_keeps_non_year_parenthetical(self):
    data = NamingData()
    data._apply_sonarr_data({"series": {"title": "Show (US)", "year": 2024}}, MagicMock())
    assert data.series_titleyear == "Show (US) (2024)"

  def test_tmdb_tv_title_with_year(self):
    data = NamingData()
    data.from_tagdata(self._tv_tagdata("Rivals (2026)"))
    assert data.series_titleyear == "Rivals (2026)"
    assert data.series_title == "Rivals"

  def test_tmdb_movie_title_with_year(self):
    from resources.metadata import MediaType

    tagdata = MagicMock()
    tagdata.mediatype = MediaType.Movie
    tagdata.title = "Dune (2021)"
    tagdata.date = "2021-10-22"
    data = NamingData()
    data.from_tagdata(tagdata)
    assert data.movie_title == "Dune"
    assert data.movie_cleantitle == "Dune"

  def test_radarr_movie_title_with_year(self):
    data = NamingData()
    data._apply_radarr_data({"movie": {"title": "Dune (2021)", "year": 2021}}, MagicMock())
    assert data.movie_title == "Dune"
    assert data.movie_cleantitle == "Dune"


class TestReleaseSourceAndCodecTags:
  """SMANG-16: keep release source and codec tags on rename."""

  def _guess(self, name):
    import guessit

    return guessit.guessit(name)

  @pytest.mark.parametrize(
    "name,expected",
    [
      ("Show.S01E01.1080p.WEBRip.x265-GRP.mkv", "WEBRip"),
      ("Show.S01E01.1080p.WEB-DL.h264-GRP.mkv", "WEBDL"),
      ("Movie.2020.BDRip.x264-G.mkv", "Bluray"),
      ("Movie.2020.1080p.BluRay.x264-G.mkv", "Bluray"),
      ("Movie.2020.1080p.BluRay.Remux.AVC-G.mkv", "Remux"),
      ("Movie.2020.DVDRip-G.mkv", "DVDRip"),
      ("Show.S01E01.720p.HDTV.x264-G.mkv", "HDTV"),
    ],
  )
  def test_source_mapping(self, name, expected):
    from resources.naming import _get_source

    assert _get_source(self._guess(name)) == expected

  def test_no_source_does_not_fall_back_to_resolution(self, make_media_info):
    from resources.naming import _get_source

    guess = self._guess("Movie.2020.1080p.x264-G.mkv")
    assert _get_source(guess) == ""
    data = NamingData()
    data.from_mediainfo(make_media_info(video_width=1920), guess_data=guess)
    assert data.source == ""
    assert data.quality_full == "1080p"

  @pytest.mark.parametrize(
    "src_codec,name,expected",
    [
      ("h264", "Show.S01E01.1080p.WEB-DL.h264-GRP.mkv", "h264"),
      ("hevc", "Show.S01E01.1080p.WEB-DL.H.265-GRP.mkv", "H.265"),
      ("h264", "Show.S01E01.1080p.WEB-DL.x264-GRP.mkv", "x264"),
      ("hevc", "Show.S01E01.1080p.WEB-DL.h264-GRP.mkv", "x265"),
      ("h264", "Show.S01E01.1080p.WEB-DL-GRP.mkv", "x264"),
    ],
  )
  def test_keep_source_codec(self, make_media_info, src_codec, name, expected):
    data = NamingData()
    data.from_mediainfo(make_media_info(video_codec=src_codec))
    data.keep_source_codec(name)
    assert data.video_codec == expected


class TestCodecTagFollowsCopyDecision:
  """SMANG-16 review: the source codec token is kept only on a real video copy."""

  def _generate(self, make_media_info, codec, source_name, video_copied=None):
    from resources.naming import generate_name

    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_movie_template = "{Movie CleanTitle} [{VideoCodec}]"
    settings.radarr_instances = []
    settings.sonarr_instances = []
    info = make_media_info(video_codec=codec)
    tagdata = MagicMock()
    tagdata.mediatype = MediaType.Movie
    tagdata.title = "Movie"
    tagdata.date = "2020-01-01"
    kwargs = {} if video_copied is None else {"video_copied": video_copied}
    return generate_name("/tmp/out.mp4", info, tagdata, settings, lookup_path=source_name, **kwargs)

  @pytest.mark.parametrize("codec,name,expected", [("h264", "Movie.2020.h264-G.mkv", "x264"), ("hevc", "Movie.2020.H.265-G.mkv", "x265")])
  def test_same_family_transcode_uses_encoded_token(self, make_media_info, codec, name, expected):
    out = self._generate(make_media_info, codec, "/in/" + name, video_copied=False)
    assert out is not None and "[%s]" % expected in out

  def test_default_does_not_keep(self, make_media_info):
    out = self._generate(make_media_info, "h264", "/in/Movie.2020.h264-G.mkv")
    assert out is not None and "[x264]" in out

  @pytest.mark.parametrize("codec,name,expected", [("h264", "Movie.2020.h264-G.mkv", "h264"), ("hevc", "Movie.2020.H.265-G.mkv", "H.265")])
  def test_copy_keeps_source_token(self, make_media_info, codec, name, expected):
    out = self._generate(make_media_info, codec, "/in/" + name, video_copied=True)
    assert out is not None and "[%s]" % expected in out

  @pytest.mark.parametrize("codec,name,expected", [("av1", "Movie.2020.av1-G.mkv", "AV1"), ("h264", "Movie.2020.AVC-G.mkv", "AVC")])
  def test_kept_token_normalisation(self, make_media_info, codec, name, expected):
    data = NamingData()
    data.from_mediainfo(make_media_info(video_codec=codec))
    data.keep_source_codec(name)
    assert data.video_codec == expected

  def test_video_is_copy_helper(self):
    from resources.naming import video_is_copy

    assert video_is_copy({"video": {"action": "copy"}}) is True
    assert video_is_copy({"video": {"action": "transcode"}}) is False
    assert video_is_copy({"video": {"codec": "copy"}}) is True
    assert video_is_copy({"video": None}) is False
    assert video_is_copy(None) is False


class TestOtherFlagShapes:
  def test_other_list_and_str(self):
    from resources.naming import _get_source

    assert _get_source({"source": "Web", "other": ["Rip"]}) == "WEBRip"
    assert _get_source({"source": "Web", "other": "Rip"}) == "WEBRip"
    assert _get_source({"source": "Blu-ray", "other": ["Rip"]}) == "Bluray"
    assert _get_source({"source": "Blu-ray", "other": "Rip"}) == "Bluray"


class TestTitleYearRule:
  """Final review: Sonarr TitleYear rule, null-safe Sonarr episodes, original-name codec."""

  @staticmethod
  def _settings():
    settings = MagicMock()
    settings.naming_enabled = True
    settings.naming_tv_template = "{Series TitleYear} S{season:00}E{episode:00}"
    settings.naming_movie_template = "{Movie CleanTitle} ({Release Year})"
    settings.radarr_instances = []
    settings.sonarr_instances = []
    return settings

  @staticmethod
  def _tv_tag(showname, first_air="2024-01-01"):
    tagdata = MagicMock()
    tagdata.mediatype = MediaType.TV
    tagdata.showname = showname
    tagdata.showdata = {"first_air_date": first_air} if first_air else {}
    tagdata.season = 1
    tagdata.episode = 1
    tagdata.episodes = [1]
    tagdata.title = "Ep"
    return tagdata

  @staticmethod
  def _movie_tag(title, date="2021-10-22"):
    tagdata = MagicMock()
    tagdata.mediatype = MediaType.Movie
    tagdata.title = title
    tagdata.date = date
    return tagdata

  @pytest.mark.parametrize("year", [0, None])
  def test_sonarr_year_missing_keeps_title_year(self, year):
    data = NamingData()
    data._apply_sonarr_data({"series": {"title": "Rivals (2024)", "year": year}}, MagicMock())
    assert data.series_titleyear == "Rivals (2024)"

  def test_sonarr_year_mismatch_keeps_title_year(self):
    data = NamingData()
    data._apply_sonarr_data({"series": {"title": "X (2003)", "year": 2004}}, MagicMock())
    assert data.series_titleyear == "X (2003) (2004)"

  def test_tmdb_tv_without_air_date_keeps_title_year(self):
    data = NamingData()
    data.from_tagdata(self._tv_tag("Rivals (2024)", first_air=""))
    assert data.series_titleyear == "Rivals (2024)"

  def test_radarr_year_missing_keeps_title_year(self):
    data = NamingData()
    data._apply_radarr_data({"movie": {"title": "Dune (2021)", "year": 0}}, MagicMock())
    assert data.movie_title == "Dune (2021)"

  def test_tmdb_movie_without_date_keeps_title_year(self):
    data = NamingData()
    data.from_tagdata(self._movie_tag("Dune (2021)", date=""))
    assert data.movie_title == "Dune (2021)"

  def test_generate_name_year_once_sonarr(self, make_media_info):
    settings = self._settings()
    settings.sonarr_instances = [{"path": "/tv", "host": "s", "port": 8989, "apikey": "k"}]
    resp = {"series": {"title": "Rivals (2024)", "year": 2024, "seriesType": "standard"}, "episodes": [{"seasonNumber": 1, "episodeNumber": 1}]}
    with patch("resources.naming._requests.get") as get:
      get.return_value.json.return_value = resp
      out = generate_name("/tv/r.mp4", make_media_info(), self._tv_tag("Rivals"), settings, lookup_path="/tv/r.mkv")
    assert out is not None and out.count("2024") == 1

  def test_generate_name_year_once_tmdb_tv(self, make_media_info):
    out = generate_name("/tv/r.mp4", make_media_info(), self._tv_tag("Rivals (2024)"), self._settings())
    assert out.count("2024") == 1

  def test_generate_name_year_once_tmdb_movie(self, make_media_info):
    out = generate_name("/m/d.mp4", make_media_info(), self._movie_tag("Dune (2021)"), self._settings())
    assert out.count("2021") == 1

  def test_generate_name_year_once_radarr(self, make_media_info):
    settings = self._settings()
    settings.radarr_instances = [{"path": "/m", "host": "r", "port": 7878, "apikey": "k"}]
    with patch("resources.naming._requests.get") as get:
      get.return_value.json.return_value = {"movie": {"title": "Dune (2021)", "year": 2021}}
      out = generate_name("/m/d.mp4", make_media_info(), self._movie_tag("Dune"), settings, lookup_path="/m/d.mkv")
    assert out.count("2021") == 1

  def test_sonarr_null_episode_numbers_do_not_raise(self):
    data = NamingData()
    data.season = 2
    data.episode = 4
    data._apply_sonarr_data({"episodes": [{"seasonNumber": None, "episodeNumber": None}]}, MagicMock())
    assert data.season == 2 and data.episode == 4

  def test_codec_kept_from_original_name(self, make_media_info):
    settings = self._settings()
    settings.naming_movie_template = "{Movie CleanTitle} [{VideoCodec}]"
    out = generate_name("/tmp/out.mp4", make_media_info(video_codec="h264"), self._movie_tag("Movie"), settings, lookup_path="/in/tmpname.mkv", video_copied=True, original="Movie.2020.h264-G.mkv")
    assert "[h264]" in out


class TestMovieTmdbEditionTags:
  def _data(self, **overrides):
    d = NamingData()
    d.movie_cleantitle, d.movie_year, d.quality_full = "Meet the Fockers", "2004", "Bluray-1080p"
    d.audio_codec, d.audio_channels, d.video_codec, d.release_group = "AAC", "5.1", "x265", "BONE"
    for k, v in overrides.items():
      setattr(d, k, v)
    return d

  def test_default_template_keeps_tmdb_and_edition(self):
    name = apply_template(DEFAULT_MOVIE_TEMPLATE, self._data(tmdbid="693", edition="Remastered"))
    assert name == "Meet the Fockers (2004) {tmdb-693} - {edition-Remastered} [Bluray-1080p][AAC 5.1][x265]-BONE"

  def test_default_template_omits_missing_tags(self):
    name = apply_template(DEFAULT_MOVIE_TEMPLATE, self._data())
    assert name == "Meet the Fockers (2004) - [Bluray-1080p][AAC 5.1][x265]-BONE"

  def test_edition_from_guessit(self):
    d = NamingData()
    d.from_mediainfo(MediaInfo(), {"edition": ["Director's Cut", "Extended"]})
    assert d.edition == "Director's Cut Extended"

  def test_radarr_supplies_tmdb_and_edition(self):
    d = self._data()
    d._apply_radarr_data({"movie": {"title": "Meet the Fockers", "year": 2004, "tmdbId": 693}, "parsedMovieInfo": {"edition": "Remastered"}}, MagicMock())
    assert (d.tmdbid, d.edition) == ("693", "Remastered")
