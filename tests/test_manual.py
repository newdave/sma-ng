"""Tests for manual.py — CLI argument parsing, helper functions, and main() flow."""

import json
import os
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Helpers to import manual.py without executing module-level side effects that
# require TMDB or FFmpeg at import time.
# ---------------------------------------------------------------------------
from manual import (
  RESCAN_RETRY_DELAY,
  SkipFileException,
  _tmdb_search,
  addtoProcessedArchive,
  apply_cli_overrides,
  checkAlreadyProcessed,
  find_arr_instance,
  guessInfo,
  loadProcessedArchive,
  main,
  movieInfo,
  processFile,
  resolveInputPath,
  showCodecs,
  triggerRescan,
  tvInfo,
)
from resources.media_repair import STATUS_FAILED, STATUS_REPAIRED, RepairResult

# ---------------------------------------------------------------------------
# checkAlreadyProcessed
# ---------------------------------------------------------------------------


class TestCheckAlreadyProcessed:
  def test_none_list_returns_false(self):
    assert checkAlreadyProcessed("/some/file.mp4", None) is False

  def test_file_in_list_returns_true(self):
    assert checkAlreadyProcessed("/some/file.mp4", {"/some/file.mp4"}) is True

  def test_file_not_in_list_returns_false(self):
    assert checkAlreadyProcessed("/other/file.mp4", {"/some/file.mp4"}) is False

  def test_empty_list_returns_false(self):
    assert checkAlreadyProcessed("/some/file.mp4", set()) is False


# ---------------------------------------------------------------------------
# addtoProcessedArchive
# ---------------------------------------------------------------------------


class TestAddToProcessedArchive:
  def test_noop_when_list_is_none(self, tmp_path):
    archive = str(tmp_path / "archive.json")
    addtoProcessedArchive(["/file.mp4"], None, archive)
    assert not os.path.exists(archive)

  def test_noop_when_archive_is_none(self):
    lst = set()
    addtoProcessedArchive(["/file.mp4"], lst, None)
    assert lst == set()

  def test_appends_to_list_and_writes_file(self, tmp_path):
    archive = str(tmp_path / "archive.json")
    lst = {"/existing.mp4"}
    addtoProcessedArchive(["/new.mp4"], lst, archive)
    assert "/new.mp4" in lst
    with open(archive, encoding="utf8") as f:
      data = json.load(f)
    assert "/new.mp4" in data
    assert "/existing.mp4" in data

  def test_deduplicates_on_write(self, tmp_path):
    archive = str(tmp_path / "archive.json")
    lst = {"/dupe.mp4"}
    addtoProcessedArchive(["/dupe.mp4"], lst, archive)
    with open(archive, encoding="utf8") as f:
      data = json.load(f)
    assert data.count("/dupe.mp4") == 1


class TestProcessedArchiveRecovery:
  def test_loads_existing_list(self, tmp_path):
    archive = tmp_path / "a.json"
    archive.write_text('["/x.mp4"]')
    assert loadProcessedArchive(str(archive)) == {"/x.mp4"}

  @pytest.mark.parametrize("content", ["{not json", "", '{"a": 1}'])
  def test_corrupt_archive_is_backed_up_and_empty(self, tmp_path, content):
    archive = tmp_path / "a.json"
    archive.write_text(content)
    assert loadProcessedArchive(str(archive)) == set()
    backups = [f for f in os.listdir(tmp_path) if f.startswith("a.json.corrupt-")]
    assert len(backups) == 1
    assert (tmp_path / backups[0]).read_text() == content

  def test_second_corruption_does_not_overwrite_first_backup(self, tmp_path):
    archive = tmp_path / "a.json"
    for content in ("{one", "{two"):
      archive.write_text(content)
      loadProcessedArchive(str(archive))
    backups = sorted(f for f in os.listdir(tmp_path) if f.startswith("a.json.corrupt-"))
    assert sorted((tmp_path / b).read_text() for b in backups) == ["{one", "{two"]

  def test_read_error_does_not_rename_archive(self, tmp_path):
    archive = tmp_path / "a.json"
    archive.write_text('["/x.mp4"]')
    with patch("builtins.open", side_effect=PermissionError("denied")):
      assert loadProcessedArchive(str(archive)) == set()
    assert os.listdir(tmp_path) == ["a.json"]

  def test_non_string_entries_are_dropped(self, tmp_path):
    archive = tmp_path / "a.json"
    archive.write_text('["/x.mp4", 5, null, ["y"]]')
    lst = loadProcessedArchive(str(archive))
    assert lst == {"/x.mp4"}
    addtoProcessedArchive(["/n.mp4"], lst, str(archive))
    assert json.loads(archive.read_text()) == ["/n.mp4", "/x.mp4"]

  def test_write_is_atomic_and_leaves_no_temp(self, tmp_path):
    archive = tmp_path / "a.json"
    addtoProcessedArchive(["/n.mp4"], set(), str(archive))
    assert json.loads(archive.read_text()) == ["/n.mp4"]
    assert os.listdir(tmp_path) == ["a.json"]


class TestResolveInputPath:
  def test_bracketed_literal_name_resolves_to_itself(self, tmp_path):
    other = tmp_path / "Movie 1.mkv"
    real = tmp_path / "Movie [1080p].mkv"
    other.write_text("x")
    real.write_text("x")
    assert resolveInputPath(str(real)) == str(real)

  def test_glob_used_when_literal_absent(self, tmp_path):
    (tmp_path / "a.mkv").write_text("x")
    assert resolveInputPath(str(tmp_path / "*.mkv")) == str(tmp_path / "a.mkv")

  def test_missing_path_returned_unchanged(self, tmp_path):
    assert resolveInputPath(str(tmp_path / "nope.mkv")) == str(tmp_path / "nope.mkv")


# ---------------------------------------------------------------------------
# apply_cli_overrides
# ---------------------------------------------------------------------------


def _base_args(**overrides):
  """Return a minimal args dict with all keys that apply_cli_overrides reads."""
  defaults = {
    "nomove": False,
    "moveto": None,
    "nocopy": False,
    "nodelete": False,
    "processsameextensions": False,
    "forceconvert": False,
    "tagonly": False,
    "notag": False,
    "nopost": False,
    "optionsonly": False,
    "minsize": None,
    "tv": False,
    "movie": False,
  }
  defaults.update(overrides)
  return defaults


class TestApplyCliOverrides:
  def _mock_settings(self):
    s = MagicMock()
    s.output_dir = "/out"
    s.moveto = "/move"
    s.copyto = "/copy"
    s.delete = True
    s.process_same_extensions = False
    s.force_convert = False
    s.tagfile = True
    s.postprocess = True
    s.minimum_size = 0
    return s

  def test_nomove_clears_moveto(self):
    s = self._mock_settings()
    apply_cli_overrides(_base_args(nomove=True), s)
    assert s.output_dir is None
    assert s.moveto is None

  def test_moveto_override(self):
    s = self._mock_settings()
    apply_cli_overrides(_base_args(moveto="/custom"), s)
    assert s.moveto == "/custom"

  def test_nocopy_clears_copyto(self):
    s = self._mock_settings()
    apply_cli_overrides(_base_args(nocopy=True), s)
    assert s.copyto is None

  def test_nodelete_sets_delete_false(self):
    s = self._mock_settings()
    apply_cli_overrides(_base_args(nodelete=True), s)
    assert s.delete is False

  def test_processsameextensions(self):
    s = self._mock_settings()
    apply_cli_overrides(_base_args(processsameextensions=True), s)
    assert s.process_same_extensions is True

  def test_forceconvert(self):
    s = self._mock_settings()
    apply_cli_overrides(_base_args(forceconvert=True), s)
    assert s.force_convert is True
    assert s.process_same_extensions is True

  def test_notag_disables_tagfile(self):
    s = self._mock_settings()
    apply_cli_overrides(_base_args(notag=True), s)
    assert s.tagfile is False

  def test_nopost_disables_postprocess(self):
    s = self._mock_settings()
    apply_cli_overrides(_base_args(nopost=True), s)
    assert s.postprocess is False

  def test_type_hint_tv(self):
    s = self._mock_settings()
    hint = apply_cli_overrides(_base_args(tv=True), s)
    assert hint == "tv"

  def test_type_hint_movie(self):
    s = self._mock_settings()
    hint = apply_cli_overrides(_base_args(movie=True), s)
    assert hint == "movie"

  def test_type_hint_none_when_neither(self):
    s = self._mock_settings()
    hint = apply_cli_overrides(_base_args(), s)
    assert hint is None

  def test_minsize_sets_minimum_size(self):
    s = self._mock_settings()
    apply_cli_overrides(_base_args(minsize="100"), s)
    assert s.minimum_size == 100

  def test_minsize_invalid_logs_error(self):
    s = self._mock_settings()
    # Should not raise; invalid minsize is silently logged
    apply_cli_overrides(_base_args(minsize=None), s)


# ---------------------------------------------------------------------------
# find_arr_instance
# ---------------------------------------------------------------------------


class TestFindArrInstance:
  def _settings_with(self, sonarr=None, radarr=None):
    s = MagicMock()
    s.sonarr_instances = sonarr or []
    s.radarr_instances = radarr or []
    return s

  def test_no_instances_returns_none(self):
    s = self._settings_with()
    inst, kind = find_arr_instance("/mnt/unionfs/Media/TV/show.mkv", s)
    assert inst is None
    assert kind is None

  def test_sonarr_match_by_path_prefix(self):
    instance = {"path": "/mnt/unionfs/Media/TV", "apikey": "abc", "section": "sonarr"}
    s = self._settings_with(sonarr=[instance])
    inst, kind = find_arr_instance("/mnt/unionfs/Media/TV/show/ep.mkv", s)
    assert inst is instance
    assert kind == "sonarr"

  def test_radarr_match_by_path_prefix(self):
    instance = {"path": "/mnt/unionfs/Media/Movies", "apikey": "xyz", "section": "radarr"}
    s = self._settings_with(radarr=[instance])
    inst, kind = find_arr_instance("/mnt/unionfs/Media/Movies/film.mkv", s)
    assert inst is instance
    assert kind == "radarr"

  def test_no_match_when_path_not_prefix(self):
    instance = {"path": "/mnt/unionfs/Media/TV", "apikey": "abc", "section": "sonarr"}
    s = self._settings_with(sonarr=[instance])
    inst, kind = find_arr_instance("/mnt/unionfs/Media/Movies/film.mkv", s)
    assert inst is None

  def test_no_match_when_apikey_missing(self):
    instance = {"path": "/mnt/unionfs/Media/TV", "section": "sonarr"}  # no apikey
    s = self._settings_with(sonarr=[instance])
    inst, kind = find_arr_instance("/mnt/unionfs/Media/TV/ep.mkv", s)
    assert inst is None

  def test_no_match_on_sibling_directory_sharing_a_prefix(self):
    # Behaviour change (SMANG-32): matching is separator-aware, so /TV does not claim /TV-Anime.
    instance = {"path": "/mnt/unionfs/Media/TV", "apikey": "abc"}
    s = self._settings_with(sonarr=[instance])
    assert find_arr_instance("/mnt/unionfs/Media/TV-Anime/S/ep.mkv", s) == (None, None)

  def test_longest_prefix_wins_across_sonarr_and_radarr(self):
    # Behaviour change (SMANG-32): a deeper Radarr path beats a broader Sonarr path.
    broad = {"path": "/mnt/unionfs/Media", "apikey": "abc"}
    narrow = {"path": "/mnt/unionfs/Media/Movies", "apikey": "xyz"}
    s = self._settings_with(sonarr=[broad], radarr=[narrow])
    assert find_arr_instance("/mnt/unionfs/Media/Movies/F/f.mkv", s) == (narrow, "radarr")


# ---------------------------------------------------------------------------
# _tmdb_search
# ---------------------------------------------------------------------------


class TestTmdbSearch:
  def test_returns_first_result_for_movie(self):
    mock_search = MagicMock()
    mock_search.results = [{"id": 603, "title": "The Matrix"}]
    with patch("manual.tmdb.Search", return_value=mock_search):
      result = _tmdb_search("movie", "The Matrix", 1999)
    assert result == {"id": 603, "title": "The Matrix"}

  def test_returns_none_when_no_results(self):
    mock_search = MagicMock()
    mock_search.results = []
    with patch("manual.tmdb.Search", return_value=mock_search):
      result = _tmdb_search("movie", "Nonexistent Film", None)
    assert result is None

  def test_falls_back_to_yearless_search_for_movie(self):
    mock_search = MagicMock()
    # First call (with year) has no results; second (without year) has results
    mock_search.results = []
    second_result = [{"id": 1, "title": "Test"}]

    def side_effect_movie(query, year=None):
      if year is not None:
        mock_search.results = []
      else:
        mock_search.results = second_result

    mock_search.movie = side_effect_movie
    with patch("manual.tmdb.Search", return_value=mock_search):
      result = _tmdb_search("movie", "Test", 2000)
    assert result == {"id": 1, "title": "Test"}

  def test_tv_search(self):
    mock_search = MagicMock()
    mock_search.results = [{"id": 1399, "name": "Game of Thrones"}]
    with patch("manual.tmdb.Search", return_value=mock_search):
      result = _tmdb_search("tv", "Game of Thrones", None)
    assert result is not None
    assert result["id"] == 1399


# ---------------------------------------------------------------------------
# movieInfo / tvInfo
# ---------------------------------------------------------------------------


class TestMovieInfo:
  def test_with_tmdbid_skips_search(self):
    mock_meta = MagicMock()
    mock_meta.title = "The Matrix"
    mock_meta.date = "1999"
    mock_meta.tmdbid = 603
    with patch("manual.Metadata", return_value=mock_meta) as MockMeta:
      result = movieInfo({}, tmdbid=603)
    assert result is mock_meta

  def test_returns_none_when_search_fails(self):
    with patch("manual._tmdb_search", return_value=None):
      result = movieInfo({"title": "Unknown Film", "year": 2020})
    assert result is None

  def test_searches_and_creates_metadata(self):
    mock_meta = MagicMock()
    mock_meta.title = "Test"
    mock_meta.date = "2020"
    mock_meta.tmdbid = 99
    with patch("manual._tmdb_search", return_value={"id": 99}):
      with patch("manual.Metadata", return_value=mock_meta):
        result = movieInfo({"title": "Test", "year": 2020})
    assert result is mock_meta


class TestTvInfo:
  def test_with_tmdbid_skips_search(self):
    mock_meta = MagicMock()
    mock_meta.showname = "Breaking Bad"
    mock_meta.tmdbid = 1396
    mock_meta.season = 1
    mock_meta.episodes = [1]
    with patch("manual.Metadata", return_value=mock_meta):
      result = tvInfo({"season": 1, "episode": 1}, tmdbid=1396)
    assert result is mock_meta

  def test_returns_none_when_search_fails(self):
    with patch("manual._tmdb_search", return_value=None):
      result = tvInfo({"title": "Unknown Show"})
    assert result is None

  def test_season_episode_fallback_to_guessdata(self):
    mock_meta = MagicMock()
    mock_meta.showname = "Show"
    mock_meta.tmdbid = 100
    mock_meta.season = 2
    mock_meta.episodes = [3]
    with patch("manual._tmdb_search", return_value={"id": 100}):
      with patch("manual.Metadata", return_value=mock_meta) as MockMeta:
        tvInfo({"title": "Show", "season": 2, "episode": 3})
    call_kwargs = MockMeta.call_args[1]
    assert call_kwargs["season"] == 2
    assert call_kwargs["episode"] == 3


# ---------------------------------------------------------------------------
# guessInfo
# ---------------------------------------------------------------------------


class TestGuessInfo:
  def test_fullpathguess_false_strips_path(self):
    settings = MagicMock()
    settings.fullpathguess = False
    with patch("manual.guessit.guessit", return_value={"type": "movie", "title": "Test"}) as mock_guess:
      with patch("manual.movieInfo", return_value=MagicMock()):
        guessInfo("/path/to/Test.mkv", settings)
    # Should be called with just basename
    mock_guess.assert_called_once_with("Test.mkv", {})

  def test_type_hint_tv_passes_episode_type(self):
    settings = MagicMock()
    settings.fullpathguess = True
    with patch("manual.guessit.guessit", return_value={"type": "episode", "title": "Show", "season": 1, "episode": 1}) as mock_guess:
      with patch("manual.tvInfo", return_value=MagicMock()):
        guessInfo("Show.S01E01.mkv", settings, type_hint="tv")
    mock_guess.assert_called_once_with("Show.S01E01.mkv", {"type": "episode"})

  def test_filename_used_as_original_when_unset(self):
    # Daemon jobs carry no --original; Metadata still needs the source name
    # to recover daily-show episodes by air date (S24E2517 -> S25E17).
    settings = MagicMock()
    settings.fullpathguess = False
    path = "/tv/Show (2003)/Season 24/Show (2003) - 2026-10-06 - Guest.mkv"
    with patch("manual.guessit.guessit", return_value={"type": "episode", "title": "Show"}):
      with patch("manual.tvInfo", return_value=MagicMock()) as mock_tv:
        guessInfo(path, settings, tvdbid=71998, season=24, episode=2517)
    assert mock_tv.call_args[1]["original"] == "Show (2003) - 2026-10-06 - Guest.mkv"

  def test_explicit_original_preserved(self):
    settings = MagicMock()
    settings.fullpathguess = True
    with patch("manual.guessit.guessit", return_value={"type": "movie", "title": "Test"}):
      with patch("manual.movieInfo", return_value=MagicMock()) as mock_movie:
        guessInfo("/movies/Test.mkv", settings, original="Test.2020.1080p.mkv")
    assert mock_movie.call_args[1]["original"] == "Test.2020.1080p.mkv"

  def test_returns_none_on_exception(self):
    settings = MagicMock()
    settings.fullpathguess = True
    # guessit returns a dict but movieInfo raises — exception is caught inside guessInfo
    with patch("manual.guessit.guessit", return_value={"type": "movie", "title": "Test"}):
      with patch("manual.movieInfo", side_effect=Exception("tmdb fail")):
        result = guessInfo("bad.mkv", settings)
    assert result is None


# ---------------------------------------------------------------------------
# showCodecs
# ---------------------------------------------------------------------------


class TestShowCodecs:
  def test_outputs_codec_list(self, capsys):
    showCodecs()
    out = capsys.readouterr().out
    assert "video" in out
    assert "audio" in out


# ---------------------------------------------------------------------------
# processFile
# ---------------------------------------------------------------------------


class TestProcessFile:
  def _make_mp(self):
    mp = MagicMock()
    mp.settings.taglanguage = None
    mp.settings.tagfile = True
    mp.settings.relocate_moov = False
    mp.settings.postprocess = False
    mp.settings.plexmatch_enabled = False
    mp.settings.naming_enabled = False
    mp.settings.sonarr_instances = []
    mp.settings.radarr_instances = []
    return mp

  def test_skips_already_processed_file(self):
    mp = self._make_mp()
    result = processFile("/file.mp4", mp, processedList=["/file.mp4"])
    assert result is None

  def test_skips_invalid_source(self):
    mp = self._make_mp()
    mp.isValidSource.return_value = None
    result = processFile("/bad.mp4", mp)
    assert result is None

  def test_options_only_calls_display_and_returns_none(self):
    mp = self._make_mp()
    mp.isValidSource.return_value = MagicMock()
    with patch("manual.getInfo", return_value=None):
      with patch("manual.displayOptions") as mock_display:
        result = processFile("/file.mp4", mp, optionsOnly=True, info=MagicMock())
    mock_display.assert_called_once()
    assert result is None

  def test_returns_false_when_mp_process_returns_none(self):
    mp = self._make_mp()
    mp.process.return_value = None
    with patch("manual.getInfo", return_value=None):
      result = processFile("/file.mp4", mp, info=MagicMock())
    assert result is False

  def test_returns_true_on_success(self):
    mp = self._make_mp()
    mp.process.return_value = {
      "output": "/out/file.mp4",
      "input": "/file.mp4",
      "input_deleted": False,
      "delete": False,
      "external_subs": [],
      "options": {},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = ["/out/file.mp4"]
    mp.getDefaultAudioLanguage.return_value = None
    mp.restoreFromOutput.return_value = "/out/file.mp4"
    with patch("manual.getInfo", return_value=None):
      with patch("manual.find_arr_instance", return_value=(None, None)):
        with patch("manual.triggerRescan", return_value=None):
          result = processFile("/file.mp4", mp, info=MagicMock())
    assert result is True

  def test_success_sends_final_output_event_after_arr_rename(self, monkeypatch, capsys):
    from resources import child_events

    monkeypatch.setattr(child_events, "_enabled", True)
    mp = self._make_mp()
    mp.process.return_value = {
      "output": "/out/file.mp4",
      "input": "/file.mp4",
      "input_deleted": False,
      "delete": False,
      "external_subs": [],
      "options": {},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = ["/out/file.mp4"]
    mp.getDefaultAudioLanguage.return_value = None
    mp.restoreFromOutput.return_value = "/out/file.mp4"
    with patch("manual.getInfo", return_value=None), patch("manual.find_arr_instance", return_value=(None, None)):
      with patch("manual.triggerRescan", return_value="/library/Show - S01E01.mp4"), patch("manual.log") as log:
        assert processFile("/file.mp4", mp, info=MagicMock()) is True
    # The human marker line is still logged.
    log.info.assert_any_call("SMA_FINAL_OUTPUT: %s", "/library/Show - S01E01.mp4")
    events = [child_events.parse(ln) for ln in capsys.readouterr().out.splitlines()]
    assert {"path": "/library/Show - S01E01.mp4", "type": "sma.final_output"} in events

  def test_tofa_is_told_the_final_path_after_arr_rename(self):
    mp = self._make_mp()
    mp.process.return_value = {
      "output": "/out/file.mp4",
      "input": "/file.mp4",
      "input_deleted": False,
      "delete": False,
      "external_subs": [],
      "options": {},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = ["/out/file.mp4"]
    mp.getDefaultAudioLanguage.return_value = None
    mp.restoreFromOutput.return_value = "/out/file.mp4"
    mp.settings.tofa_instances = [{"section": "main"}]
    with patch("manual.getInfo", return_value=None), patch("manual.find_arr_instance", return_value=(None, None)):
      with patch("manual.triggerRescan", return_value="/library/Show - S01E01.mp4"), patch("manual.tofa.triggerTofa") as trigger:
        assert processFile("/file.mp4", mp, info=MagicMock()) is True
    assert trigger.call_args.args[:2] == (mp.settings, "/library/Show - S01E01.mp4")

  def test_tofa_is_told_the_move_to_path_without_arr_rename(self):
    mp = self._make_mp()
    mp.process.return_value = {
      "output": "/out/file.mp4",
      "input": "/file.mp4",
      "input_deleted": False,
      "delete": False,
      "external_subs": [],
      "options": {},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = ["/moved/file.mp4"]
    mp.getDefaultAudioLanguage.return_value = None
    mp.restoreFromOutput.return_value = "/out/file.mp4"
    mp.settings.tofa_instances = [{"section": "main"}]
    with patch("manual.getInfo", return_value=None), patch("manual.find_arr_instance", return_value=(None, None)):
      with patch("manual.triggerRescan", return_value=None), patch("manual.tofa.triggerTofa") as trigger:
        assert processFile("/file.mp4", mp, info=MagicMock()) is True
    assert trigger.call_args.args[:2] == (mp.settings, "/moved/file.mp4")

  def test_emits_source_and_dest_job_summary_events(self):
    mp = self._make_mp()
    out_info = TestJobSummaryEvent._info(codec="h264", transfer="bt709", duration=60.0)
    mp.converter.probe.return_value = out_info
    mp.process.return_value = {
      "output": "/out/file.mp4",
      "input": "/file.mp4",
      "input_deleted": False,
      "delete": False,
      "external_subs": [],
      "options": {},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = ["/out/file.mp4"]
    mp.getDefaultAudioLanguage.return_value = None
    mp.restoreFromOutput.return_value = "/out/file.mp4"
    with patch("manual.getInfo", return_value=None), patch("manual.find_arr_instance", return_value=(None, None)), patch("manual.triggerRescan", return_value=None):
      with patch("manual.emit_job_summary") as emit:
        processFile("/file.mp4", mp, info=TestJobSummaryEvent._info())
    assert emit.call_args_list[0].args[0].video.codec == "hevc"
    assert emit.call_args_list[1].kwargs["dest_info"] is out_info
    mp.converter.probe.assert_called_once_with("/out/file.mp4")

  def test_reuses_output_probe_for_job_summary(self):
    """When mp.process() already probed the output for verification, processFile must not probe it again."""
    mp = self._make_mp()
    out_info = TestJobSummaryEvent._info(codec="h264", transfer="bt709", duration=60.0)
    mp.process.return_value = {
      "output": "/out/file.mp4",
      "input": "/file.mp4",
      "input_deleted": False,
      "delete": False,
      "external_subs": [],
      "options": {},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
      "output_info": out_info,
    }
    mp.replicate.return_value = ["/out/file.mp4"]
    mp.getDefaultAudioLanguage.return_value = None
    mp.restoreFromOutput.return_value = "/out/file.mp4"
    with patch("manual.getInfo", return_value=None), patch("manual.find_arr_instance", return_value=(None, None)), patch("manual.triggerRescan", return_value=None):
      with patch("manual.emit_job_summary") as emit:
        processFile("/file.mp4", mp, info=TestJobSummaryEvent._info())
    assert emit.call_args_list[1].kwargs["dest_info"] is out_info
    mp.converter.probe.assert_not_called()

  def test_failed_conversion_still_emits_source_summary(self):
    mp = self._make_mp()
    mp.process.return_value = None
    with patch("manual.getInfo", return_value=None), patch("manual.emit_job_summary") as emit:
      assert processFile("/file.mp4", mp, info=MagicMock()) is False
    emit.assert_called_once()

  def test_tagonly_writes_tags(self):
    mp = self._make_mp()
    mock_tagdata = MagicMock()
    with patch("manual.getInfo", return_value=mock_tagdata):
      result = processFile("/file.mp4", mp, info=MagicMock(), tagOnly=True)
    mock_tagdata.writeTags.assert_called_once()
    assert result is None  # tagOnly returns early (None)

  def test_tagonly_no_tagdata_with_posters_strips_cover_art(self):
    mp = self._make_mp()
    info = MagicMock()
    info.cover_art = [MagicMock()]
    mp.converter.tag.return_value = iter([(1, "")])
    with patch("manual.getInfo", return_value=None):
      result = processFile("/file.mp4", mp, info=info, tagOnly=True)
    mp.converter.tag.assert_called_once()
    assert mp.converter.tag.call_args[0][0] == "/file.mp4"
    assert result is None

  def test_tagonly_no_tagdata_font_only_does_not_tag(self):
    mp = self._make_mp()
    info = MagicMock()
    info.cover_art = []
    with patch("manual.getInfo", return_value=None):
      result = processFile("/file.mp4", mp, info=info, tagOnly=True)
    mp.converter.tag.assert_not_called()
    assert result is None

  def test_tagonly_strip_failure_is_swallowed(self):
    mp = self._make_mp()
    info = MagicMock()
    info.cover_art = [MagicMock()]
    mp.converter.tag.side_effect = Exception("boom")
    with patch("manual.getInfo", return_value=None):
      result = processFile("/file.mp4", mp, info=info, tagOnly=True)
    assert result is None

  def test_overwrite_input_unlinks_original_when_extension_changed(self, tmp_path):
    """Regression: in the no-moveto + output_dir case, restoreFromOutput
    only atomically replaces the input when input/output share a filename
    + extension. For mkv -> mp4 (and any extension change) the original
    sits next to the new output. Previous code skipped the unlink based
    on _overwrite_input alone, leaving the .mkv on disk forever."""
    src = tmp_path / "Show - S02E03.mkv"
    src.write_bytes(b"x")
    out_in_input_dir = tmp_path / "Show - S02E03.mp4"
    out_in_input_dir.write_bytes(b"y")

    mp = self._make_mp()
    mp.settings.output_dir = str(tmp_path / "transcodes")
    mp.settings.moveto = None
    mp.deletesubs = set()
    mp.process.return_value = {
      "output": str(tmp_path / "transcodes" / "Show - S02E03.mp4"),
      "input": str(src),
      "input_deleted": False,
      "delete": True,
      "external_subs": [],
      "options": {},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = [str(out_in_input_dir)]
    mp.getDefaultAudioLanguage.return_value = None
    # Simulate restoreFromOutput moving the .mp4 next to the .mkv.
    mp.restoreFromOutput.return_value = str(out_in_input_dir)
    # Real removeFile so we can assert filesystem state.
    mp.removeFile.side_effect = lambda p, *a, **kw: (os.remove(p) or True) if os.path.isfile(p) else True

    with patch("manual.getInfo", return_value=None):
      with patch("manual.find_arr_instance", return_value=(None, None)):
        with patch("manual.triggerRescan", return_value=None):
          result = processFile(str(src), mp, info=MagicMock())

    assert result is True
    assert not src.exists(), "Original .mkv must be unlinked when output extension differs"
    assert out_in_input_dir.exists(), "New .mp4 must remain in the input directory"

  @pytest.mark.parametrize("action,expected_copy", [("copy", True), ("transcode", False)])
  def test_rename_passes_copy_flag_and_original_guess(self, tmp_path, action, expected_copy):
    src = tmp_path / "Show.mkv"
    src.write_bytes(b"x")
    out = tmp_path / "Show.mp4"
    out.write_bytes(b"y")
    mp = self._make_mp()
    mp.settings.naming_enabled = True
    mp.settings.output_dir = None
    mp.settings.moveto = None
    mp.deletesubs = set()
    mp.process.return_value = {
      "output": str(out),
      "input": str(src),
      "input_deleted": False,
      "delete": False,
      "external_subs": [],
      "options": {"video": {"action": action}},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = [str(out)]
    mp.getDefaultAudioLanguage.return_value = None
    mp.restoreFromOutput.return_value = str(out)
    with (
      patch("manual.getInfo", return_value=MagicMock()),
      patch("manual.find_arr_instance", return_value=(None, None)),
      patch("manual.triggerRescan", return_value=None),
      patch("guessit.guessit", return_value={"source": "Web"}) as g,
      patch("resources.naming.generate_name", return_value=None) as gn,
    ):
      processFile(str(src), mp, info=MagicMock(), original="Orig.2020.WEBRip.mkv")
    g.assert_called_once_with("Orig.2020.WEBRip.mkv")
    assert gn.call_args.kwargs["guess_data"] == {"source": "Web"}
    assert gn.call_args.kwargs["video_copied"] is expected_copy

  def test_rename_guessit_failure_falls_back_to_no_guess(self, tmp_path):
    src = tmp_path / "Show.mkv"
    src.write_bytes(b"x")
    out = tmp_path / "Show.mp4"
    out.write_bytes(b"y")
    mp = self._make_mp()
    mp.settings.naming_enabled = True
    mp.settings.output_dir = None
    mp.settings.moveto = None
    mp.deletesubs = set()
    mp.process.return_value = {
      "output": str(out),
      "input": str(src),
      "input_deleted": False,
      "delete": False,
      "external_subs": [],
      "options": {"video": {"action": "copy"}},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = [str(out)]
    mp.getDefaultAudioLanguage.return_value = None
    mp.restoreFromOutput.return_value = str(out)
    with (
      patch("manual.getInfo", return_value=MagicMock()),
      patch("manual.find_arr_instance", return_value=(None, None)),
      patch("manual.triggerRescan", return_value=None),
      patch("guessit.guessit", side_effect=ValueError("boom")),
      patch("resources.naming.generate_name", return_value=None) as gn,
    ):
      processFile(str(src), mp, info=MagicMock(), original="Orig.2020.h264.mkv")
    gn.assert_called_once()
    assert gn.call_args.kwargs["guess_data"] is None
    assert gn.call_args.kwargs["original"] == "Orig.2020.h264.mkv"

  def test_overwrite_input_skips_unlink_when_extensions_match(self, tmp_path):
    """When input and output share filename + extension, restoreFromOutput
    has already atomically overwritten the original. The cleanup branch
    must NOT issue a redundant unlink against the (now-new) file."""
    src = tmp_path / "Show.mp4"
    src.write_bytes(b"new-content")  # already overwritten by restoreFromOutput

    mp = self._make_mp()
    mp.settings.output_dir = str(tmp_path / "transcodes")
    mp.settings.moveto = None
    mp.deletesubs = set()
    mp.process.return_value = {
      "output": str(tmp_path / "transcodes" / "Show.mp4"),
      "input": str(src),
      "input_deleted": False,
      "delete": True,
      "external_subs": [],
      "options": {},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = [str(src)]
    mp.getDefaultAudioLanguage.return_value = None
    # restoreFromOutput collapses output back to input path.
    mp.restoreFromOutput.return_value = str(src)
    mp.removeFile.side_effect = AssertionError("removeFile must not be called when input was atomically overwritten")

    with patch("manual.getInfo", return_value=None):
      with patch("manual.find_arr_instance", return_value=(None, None)):
        with patch("manual.triggerRescan", return_value=None):
          result = processFile(str(src), mp, info=MagicMock())

    assert result is True
    assert src.exists()

  def test_overwrite_input_recycle_failure_keeps_original(self, tmp_path):
    """A failed recycle copy must not let restoreFromOutput replace the input
    or the cleanup branch unlink it: no backup means the original stays."""
    src = tmp_path / "Show - S02E03.mkv"
    src.write_bytes(b"x")
    out_in_input_dir = tmp_path / "Show - S02E03.mp4"
    out_in_input_dir.write_bytes(b"y")

    mp = self._make_mp()
    mp.settings.output_dir = str(tmp_path / "transcodes")
    mp.settings.moveto = None
    mp.settings.delete = True
    mp.deletesubs = set()
    mp.process.return_value = {
      "output": str(tmp_path / "transcodes" / "Show - S02E03.mp4"),
      "input": str(src),
      "input_deleted": False,
      "delete": True,
      "external_subs": [],
      "options": {},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = [str(out_in_input_dir)]
    mp.getDefaultAudioLanguage.return_value = None
    mp._recycle_to_bin.return_value = False
    seen = {}

    def _restore(inp, out, **kw):
      seen["delete"] = mp.settings.delete
      return str(out_in_input_dir)

    mp.restoreFromOutput.side_effect = _restore
    mp.removeFile.side_effect = AssertionError("removeFile must not delete the original after a failed recycle")

    with patch("manual.getInfo", return_value=None):
      with patch("manual.find_arr_instance", return_value=(None, None)):
        with patch("manual.triggerRescan", return_value=None):
          result = processFile(str(src), mp, info=MagicMock())

    assert result is True
    assert src.exists()
    assert seen["delete"] is False, "restoreFromOutput must run with delete off so it numbers instead of replacing"
    assert mp.settings.delete is True, "delete setting must be restored afterwards"

  @pytest.mark.parametrize("delete, recycled", [(True, False), (False, True)], ids=["recycle-failed", "delete-off"])
  def test_overwrite_input_keeps_source_subtitle_sidecars_when_original_kept(self, tmp_path, delete, recycled):
    """Sidecar subtitles of the source are only removed together with the
    source: a failed recycle copy or delete off keeps both."""
    src = tmp_path / "Show - S02E03.mkv"
    src.write_bytes(b"x")
    sidecar = tmp_path / "Show - S02E03.eng.srt"
    sidecar.write_text("1")
    out_in_input_dir = tmp_path / "Show - S02E03.mp4"
    out_in_input_dir.write_bytes(b"y")

    mp = self._make_mp()
    mp.settings.output_dir = str(tmp_path / "transcodes")
    mp.settings.moveto = None
    mp.settings.delete = delete
    mp.deletesubs = {str(sidecar)}
    mp.process.return_value = {
      "output": str(tmp_path / "transcodes" / "Show - S02E03.mp4"),
      "input": str(src),
      "input_deleted": False,
      "delete": delete,
      "external_subs": [],
      "options": {},
      "x": 1920,
      "y": 1080,
      "cues_to_front": False,
    }
    mp.replicate.return_value = [str(out_in_input_dir)]
    mp.getDefaultAudioLanguage.return_value = None
    mp._recycle_to_bin.return_value = recycled
    mp.restoreFromOutput.return_value = str(out_in_input_dir)
    mp.removeFile.side_effect = lambda p, *a, **kw: (os.remove(p) or True) if os.path.isfile(p) else True

    with patch("manual.getInfo", return_value=None):
      with patch("manual.find_arr_instance", return_value=(None, None)):
        with patch("manual.triggerRescan", return_value=None):
          result = processFile(str(src), mp, info=MagicMock())

    assert result is True
    assert src.exists()
    assert sidecar.exists()


# ---------------------------------------------------------------------------
# main() — arg parsing and branching
# ---------------------------------------------------------------------------


class TestMain:
  def _mock_settings(self):
    s = MagicMock()
    s.tagfile = True
    s.postprocess = True
    s.output_dir = None
    s.moveto = None
    s.copyto = None
    s.delete = True
    s.process_same_extensions = False
    s.force_convert = False
    s.minimum_size = 0
    s.naming_enabled = False
    s.sonarr_instances = []
    s.radarr_instances = []
    return s

  def test_codeclist_exits_early(self, capsys):
    with patch("sys.argv", ["manual.py", "-cl"]):
      with patch("manual.showCodecs") as mock_sc:
        main()
    mock_sc.assert_called_once()

  def test_job_id_flag_adopted_into_log_context(self):
    # The daemon worker passes --job-id so subprocess log lines and the
    # ffmpeg-stderr sidecar name carry the job id instead of "-".
    from resources.daemon.context import _job_id

    token = _job_id.set("-")
    try:
      # Patched so the process-wide SMA_LEVEL= and event-channel flags do not leak into later tests.
      with patch("sys.argv", ["manual.py", "-cl", "--job-id", "42"]):
        with patch("manual.showCodecs"), patch("manual.enable_level_token") as enable, patch("manual.child_events.enable") as enable_events:
          main()
      assert _job_id.get() == "42"
      enable.assert_called_once_with()
      enable_events.assert_called_once_with()
    finally:
      _job_id.reset(token)

  def test_file_input_processes_file(self, tmp_path):
    fake_file = tmp_path / "movie.mkv"
    fake_file.write_bytes(b"fake")

    mock_mp = MagicMock()
    mock_mp.isValidSource.return_value = MagicMock()
    mock_mp.settings = self._mock_settings()

    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        with patch("manual.MediaProcessor", return_value=mock_mp):
          with patch("manual.processFile", return_value=True):
            main()

  def test_main_resolves_input_through_resolve_input_path(self, tmp_path):
    fake_file = tmp_path / "Movie [1080p].mkv"
    fake_file.write_bytes(b"fake")
    (tmp_path / "Movie 1.mkv").write_bytes(b"other")
    mock_mp = MagicMock()
    mock_mp.isValidSource.return_value = MagicMock()
    mock_mp.settings = self._mock_settings()
    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        with patch("manual.MediaProcessor", return_value=mock_mp):
          with patch("manual.resolveInputPath", wraps=resolveInputPath) as resolver:
            with patch("manual.processFile", return_value=True) as proc:
              main()
    resolver.assert_called_once_with(str(fake_file))
    assert proc.call_args[0][0] == str(fake_file)

  def test_nonexistent_file_logs_message(self, capsys):
    with patch("sys.argv", ["manual.py", "-i", "/nonexistent/path.mkv"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        main()  # should not raise

  def test_directory_calls_walkdir(self, tmp_path):
    with patch("sys.argv", ["manual.py", "-i", str(tmp_path), "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        with patch("manual.walkDir", return_value=True) as mock_walk:
          main()
    mock_walk.assert_called_once()

  def test_directory_walkdir_failure_exits_1(self, tmp_path):
    with patch("sys.argv", ["manual.py", "-i", str(tmp_path), "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        with patch("manual.walkDir", return_value=False):
          with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 1

  def test_processfile_failure_exits_1(self, tmp_path):
    fake_file = tmp_path / "movie.mkv"
    fake_file.write_bytes(b"fake")

    mock_mp = MagicMock()
    mock_mp.isValidSource.return_value = MagicMock()
    mock_mp.settings = self._mock_settings()

    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        with patch("manual.MediaProcessor", return_value=mock_mp):
          with patch("manual.processFile", return_value=False):
            with pytest.raises(SystemExit) as exc:
              main()
    assert exc.value.code == 1

  def test_config_file_used_when_provided(self, tmp_path):
    config = tmp_path / "custom.ini"
    config.write_text("[Converter]\n")

    with patch("sys.argv", ["manual.py", "-cl", "-c", str(config)]):
      with patch("manual.showCodecs") as mock_sc:
        main()
    mock_sc.assert_called_once()

  def test_processedarchive_created_when_not_exists(self, tmp_path):
    fake_file = tmp_path / "movie.mkv"
    fake_file.write_bytes(b"fake")
    archive = tmp_path / "archive.json"

    mock_mp = MagicMock()
    mock_mp.isValidSource.return_value = MagicMock()
    mock_mp.settings = self._mock_settings()

    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "-a", "-pa", str(archive)]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        with patch("manual.MediaProcessor", return_value=mock_mp):
          with patch("manual.processFile", return_value=True):
            main()
    assert archive.exists()

  def test_invalid_source_does_not_call_processfile(self, tmp_path):
    fake_file = tmp_path / "notmedia.txt"
    fake_file.write_bytes(b"text")

    mock_mp = MagicMock()
    mock_mp.isValidSource.return_value = None  # not a valid media source

    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        with patch("manual.MediaProcessor", return_value=mock_mp):
          with patch("manual.processFile") as mock_pf:
            main()
    mock_pf.assert_not_called()

  def test_skip_file_exception_is_caught(self, tmp_path):
    fake_file = tmp_path / "movie.mkv"
    fake_file.write_bytes(b"fake")

    mock_mp = MagicMock()
    mock_mp.isValidSource.return_value = MagicMock()
    mock_mp.settings = self._mock_settings()

    with patch("sys.argv", ["manual.py", "-i", str(fake_file)]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        with patch("manual.MediaProcessor", return_value=mock_mp):
          with patch("manual.processFile", side_effect=SkipFileException):
            main()  # should not raise


# ---------------------------------------------------------------------------
# main() — --repair-hybrid (hybrid-aspect repair)
# ---------------------------------------------------------------------------

_HYBRID_DETAILS = {
  "reason": "stretched_dims",
  "width": 1920,
  "height": 1088,
  "true_height": 1080,
  "dar": "1920:1080",
}


class TestAuditCliFlags:
  def _settings(self, recycle_bin=""):
    s = MagicMock()
    s.recycle_bin = recycle_bin
    s.ffmpeg_dir = None
    return s

  def test_audit_with_reencode_errors(self, tmp_path):
    with patch("sys.argv", ["manual.py", "-i", str(tmp_path), "--audit", "--repair-hybrid", "reencode", "-a"]):
      with patch("manual.ReadSettings", return_value=self._settings()):
        with pytest.raises(SystemExit) as exc:
          main()
    assert exc.value.code == 2

  def test_recycle_failed_without_audit_errors(self, tmp_path):
    with patch("sys.argv", ["manual.py", "-i", str(tmp_path), "--recycle-failed", "-a"]):
      with patch("manual.ReadSettings", return_value=self._settings(recycle_bin="/bin")):
        with pytest.raises(SystemExit) as exc:
          main()
    assert exc.value.code == 2

  def test_recycle_failed_without_bin_errors(self, tmp_path):
    with patch("sys.argv", ["manual.py", "-i", str(tmp_path), "--audit", "--recycle-failed", "-a"]):
      with patch("manual.ReadSettings", return_value=self._settings(recycle_bin="")):
        with pytest.raises(SystemExit) as exc:
          main()
    assert exc.value.code == 2

  def test_audit_passes_fix_flags_to_inline_runner(self, tmp_path):
    with patch("sys.argv", ["manual.py", "-i", str(tmp_path), "--audit", "--repair-hybrid", "--recycle-failed", "-a"]):
      with patch("manual.ReadSettings", return_value=self._settings(recycle_bin="/bin")):
        with patch("resources.library_audit.run_audit_inline", return_value=0) as mock_run:
          with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 0
    kwargs = mock_run.call_args.kwargs
    assert kwargs["repair_hybrid"] is True
    assert kwargs["recycle_failed"] is True
    assert kwargs["recycle_bin"] == "/bin"
    assert kwargs["repairer"] is not None
    assert "temp_extension" in kwargs

  def test_audit_without_repair_hybrid_passes_no_repairer(self, tmp_path):
    with patch("sys.argv", ["manual.py", "-i", str(tmp_path), "--audit", "-a"]):
      with patch("manual.ReadSettings", return_value=self._settings()):
        with patch("resources.library_audit.run_audit_inline", return_value=0) as mock_run:
          with pytest.raises(SystemExit):
            main()
    assert mock_run.call_args.kwargs["repairer"] is None


class TestRepairHybrid:
  def _mock_settings(self):
    s = MagicMock()
    s.tagfile = True
    s.postprocess = True
    s.output_dir = None
    s.moveto = None
    s.copyto = None
    s.delete = True
    s.process_same_extensions = False
    s.force_convert = False
    s.minimum_size = 0
    s.naming_enabled = False
    s.sonarr_instances = []
    s.radarr_instances = []
    return s

  def test_remux_no_hybrid_exits_0(self, tmp_path):
    fake_file = tmp_path / "movie.mp4"
    fake_file.write_bytes(b"fake")
    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "--repair-hybrid", "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()), patch("manual.RepairProcessor") as mock_rp:
        with patch("resources.library_audit.probes.hybrid_aspect_check", return_value=None) as mock_check:
          with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 0
    mock_check.assert_called_once()
    assert mock_check.call_args.args[0] == str(fake_file)
    mock_rp.return_value.repair_file.assert_not_called()

  def test_bare_flag_defaults_to_remux_and_sweeps_directory(self, tmp_path):
    # const="remux": the flag with no value takes the remux path, which
    # sweeps every .mp4 under a directory input (non-mp4 files skipped).
    (tmp_path / "a.mp4").write_bytes(b"fake")
    (tmp_path / "b.mkv").write_bytes(b"fake")
    with patch("sys.argv", ["manual.py", "-i", str(tmp_path), "--repair-hybrid", "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()), patch("manual.RepairProcessor"):
        with patch("resources.library_audit.probes.hybrid_aspect_check", return_value=None) as mock_check:
          with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 0
    checked = [c.args[0] for c in mock_check.call_args_list]
    assert checked == [str(tmp_path / "a.mp4")]

  def test_remux_repairs_detected_file(self, tmp_path):
    fake_file = tmp_path / "movie.mp4"
    fake_file.write_bytes(b"fake")
    settings = self._mock_settings()
    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "--repair-hybrid", "remux", "-a"]):
      with patch("manual.ReadSettings", return_value=settings), patch("manual.RepairProcessor") as mock_rp:
        mock_rp.return_value.repair_file.return_value = RepairResult(str(fake_file), STATUS_REPAIRED, "dar 1920:1080")
        with patch("resources.library_audit.probes.hybrid_aspect_check", return_value=dict(_HYBRID_DETAILS)):
          with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 0
    assert mock_rp.call_args.args[0] is settings
    mock_rp.return_value.repair_file.assert_called_once_with(str(fake_file))

  def test_remux_builds_single_processor_for_multiple_files(self, tmp_path):
    for n in ("a.mp4", "b.mp4"):
      (tmp_path / n).write_bytes(b"fake")
    with patch("sys.argv", ["manual.py", "-i", str(tmp_path), "--repair-hybrid", "remux", "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()), patch("manual.RepairProcessor") as mock_rp:
        mock_rp.return_value.repair_file.return_value = RepairResult("x", STATUS_REPAIRED, "ok")
        with patch("resources.library_audit.probes.hybrid_aspect_check", return_value=dict(_HYBRID_DETAILS)):
          with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 0
    assert mock_rp.call_count == 1
    assert mock_rp.return_value.repair_file.call_count == 2

  def test_remux_repair_failure_exits_1(self, tmp_path):
    fake_file = tmp_path / "movie.mp4"
    fake_file.write_bytes(b"fake")
    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "--repair-hybrid", "remux", "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()), patch("manual.RepairProcessor") as mock_rp:
        mock_rp.return_value.repair_file.return_value = RepairResult(str(fake_file), STATUS_FAILED, "boom")
        with patch("resources.library_audit.probes.hybrid_aspect_check", return_value=dict(_HYBRID_DETAILS)):
          with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 1

  def test_reencode_on_directory_exits_2(self, tmp_path):
    with patch("sys.argv", ["manual.py", "-i", str(tmp_path), "--repair-hybrid", "reencode", "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        with pytest.raises(SystemExit) as exc:
          main()
    assert exc.value.code == 2

  def test_reencode_on_non_hybrid_file_exits_2(self, tmp_path):
    fake_file = tmp_path / "movie.mp4"
    fake_file.write_bytes(b"fake")
    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "--repair-hybrid", "reencode", "-a"]):
      with patch("manual.ReadSettings", return_value=self._mock_settings()):
        with patch("resources.library_audit.probes.hybrid_aspect_check", return_value=None):
          with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 2

  def test_reencode_sets_dims_override_and_converts(self, tmp_path):
    fake_file = tmp_path / "movie.mp4"
    fake_file.write_bytes(b"fake")
    settings = self._mock_settings()

    mock_mp = MagicMock()
    mock_mp.isValidSource.return_value = MagicMock()
    mock_mp.settings = settings

    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "--repair-hybrid", "reencode", "-a"]):
      with patch("manual.ReadSettings", return_value=settings):
        with patch("resources.library_audit.probes.hybrid_aspect_check", return_value=dict(_HYBRID_DETAILS)):
          with patch("manual.MediaProcessor", return_value=mock_mp):
            with patch("manual.processFile", return_value=True) as mock_pf:
              main()  # falls through to normal single-file conversion
    assert settings.video_dims_override == (1920, 1080)
    assert settings.process_same_extensions is True
    mock_pf.assert_called_once()

  def test_invalid_mode_rejected_by_argparse(self, tmp_path):
    fake_file = tmp_path / "movie.mp4"
    fake_file.write_bytes(b"fake")
    with patch("sys.argv", ["manual.py", "-i", str(fake_file), "--repair-hybrid", "transmux", "-a"]):
      with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2


class TestPromptsWithoutInput:
  """Closed stdin (cron, scripts, `sma` without a TTY) must stop, not re-prompt forever."""

  @pytest.mark.parametrize(
    "call",
    [lambda m: m.getYesNo(), lambda m: m.getValue("TMDB ID", num=True), lambda m: m.mediatype()],
    ids=["getYesNo", "getValue", "mediatype"],
  )
  def test_eof_exits_with_hint(self, call):
    import manual

    with patch("builtins.input", side_effect=EOFError), patch.object(manual, "log") as log, pytest.raises(SystemExit) as exc:
      call(manual)
    assert exc.value.code == 2
    assert "re-run with -a" in log.error.call_args.args[0]

  def test_invalid_answer_still_reprompts(self):
    import manual

    with patch("builtins.input", side_effect=["maybe", "y"]):
      assert manual.getYesNo() is True


class TestJobSummaryEvent:
  @staticmethod
  def _info(codec="hevc", transfer="smpte2084", duration=60.0):
    from converter.ffmpeg import MediaInfo, MediaStreamInfo

    info = MediaInfo()
    v = MediaStreamInfo()
    v.type = "video"
    v.codec = codec
    v.video_width = 3840
    v.video_height = 2160
    v.color = {"transfer": transfer}
    a = MediaStreamInfo()
    a.type = "audio"
    a.codec = "eac3"
    a.audio_channels = 6
    info.streams = [v, a]
    info.format.duration = duration
    return info

  def test_media_facts_maps_streams_and_hdr(self):
    from manual import media_facts

    assert media_facts(self._info()) == {
      "video_codec": "hevc",
      "video_width": 3840,
      "video_height": 2160,
      "audio_codec": "eac3",
      "audio_channels": 6,
      "hdr": "hdr10",
    }
    assert media_facts(self._info(transfer="arib-std-b67"))["hdr"] == "hlg"
    assert media_facts(self._info(transfer="bt709"))["hdr"] == "sdr"
    assert media_facts(None) is None

  def test_emit_job_summary_logs_single_line_compact_json(self):
    from manual import emit_job_summary

    with patch("manual.log") as log:
      emit_job_summary(self._info(), self._info(codec="h264", transfer="bt709"))
    line = log.info.call_args[0][0]
    assert "\n" not in line
    payload = json.loads(line)
    assert payload["event"] == "sma.job.summary"
    assert payload["source"]["video_codec"] == "hevc"
    assert payload["dest"]["video_codec"] == "h264"
    assert payload["duration_seconds"] == 60.0
    assert '"event":"sma.job.summary"' in line

  def test_emit_job_summary_skips_empty_event(self, monkeypatch, capsys):
    from manual import emit_job_summary
    from resources import child_events

    monkeypatch.setattr(child_events, "_enabled", True)
    with patch("manual.log") as log:
      emit_job_summary()
    log.info.assert_not_called()
    assert capsys.readouterr().out == ""

  def test_emit_job_summary_sends_no_frame_without_job_id(self, capsys):
    from manual import emit_job_summary

    with patch("manual.log") as log:
      emit_job_summary(self._info())
    log.info.assert_called_once()
    assert "SMA_EVENT" not in capsys.readouterr().out

  def test_worker_parses_what_manual_emits(self, monkeypatch, capsys):
    from manual import emit_job_summary
    from resources import child_events
    from tests.test_worker import _make_worker

    monkeypatch.setattr(child_events, "_enabled", True)
    with patch("manual.log"):
      emit_job_summary(self._info(), self._info(codec="h264", transfer="bt709"))
    frames = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith(child_events.EVENT_PREFIX)]
    assert len(frames) == 1
    event = child_events.parse(frames[0])
    assert event["type"] == child_events.JOB_SUMMARY
    assert "event" not in event
    worker = _make_worker()
    worker._record_child_event(event)
    assert worker._job_telemetry["source_video_codec"] == "hevc"
    assert worker._job_telemetry["dest_video_codec"] == "h264"
    assert worker._job_telemetry["source_duration_seconds"] == 60.0


# ---------------------------------------------------------------------------
# triggerRescan
# ---------------------------------------------------------------------------


class TestTriggerRescan:
  INSTANCE = {"section": "main", "host": "h", "port": 8989, "webroot": "", "apikey": "k", "rescan": True}

  def _run(self, wait_results, rename=False, rescan_ids=(7, 9)):
    inst = dict(self.INSTANCE, rename=rename)
    with (
      patch("manual.find_arr_instance", return_value=(inst, "sonarr")),
      patch("resources.mediamanager.rescan_via_arr", side_effect=list(rescan_ids)) as resc,
      patch("resources.mediamanager.downloaded_scan_via_arr", return_value=8) as scan,
      patch("resources.mediamanager.rename_via_arr", return_value="/new.mp4") as ren,
      patch("resources.mediamanager.wait_for_command", side_effect=wait_results) as wait,
      patch("manual.time.sleep") as sleep,
      patch("manual.log") as mlog,
    ):
      result = triggerRescan("/tv/show/ep.mkv", MagicMock())
    self.rescan_mock, self.sleep_mock = resc, sleep
    return result, scan, ren, wait, mlog

  def test_rescan_success_no_retry(self):
    self._run([True, True])
    assert self.rescan_mock.call_count == 1
    self.sleep_mock.assert_not_called()

  def test_rescan_failure_retries_once_and_succeeds(self):
    result, scan, _, wait, mlog = self._run([False, True, True])
    assert self.rescan_mock.call_count == 2
    self.sleep_mock.assert_called_once_with(RESCAN_RETRY_DELAY)
    assert [c.args[2] for c in wait.call_args_list] == [7, 9, 8]
    scan.assert_called_once()
    assert not any("importing anyway" in c.args[0] for c in mlog.warning.call_args_list)

  def test_rescan_retry_also_fails_still_imports(self):
    result, scan, _, wait, mlog = self._run([False, False, True])
    assert self.rescan_mock.call_count == 2
    scan.assert_called_once()
    assert wait.call_count == 3
    assert any("after retry; importing anyway" in c.args[0] for c in mlog.warning.call_args_list)
    assert result is None

  def test_rescan_retry_lookup_fails_still_imports(self):
    _, scan, _, wait, mlog = self._run([False, True], rescan_ids=(7, None))
    scan.assert_called_once()
    assert wait.call_count == 2
    assert any("importing anyway" in c.args[0] for c in mlog.warning.call_args_list)

  def test_rescan_timeout_then_rename(self):
    result, scan, ren, _, _ = self._run([False, False, True], rename=True)
    scan.assert_called_once()
    assert result == "/new.mp4"

  def test_import_timeout_skips_rename(self):
    result, _, ren, _, _ = self._run([True, False], rename=True)
    ren.assert_not_called()
    assert result is None

  def test_passes_media_ids_to_rescan(self):
    with (
      patch("manual.find_arr_instance", return_value=(dict(self.INSTANCE), "sonarr")),
      patch("resources.mediamanager.rescan_via_arr", return_value=7) as rescan,
      patch("resources.mediamanager.downloaded_scan_via_arr", return_value=8),
      patch("resources.mediamanager.wait_for_command", return_value=True),
    ):
      triggerRescan("/tv/show/ep.mp4", MagicMock(), tvdbid="424855", tmdbid=1234)
    assert rescan.call_args.kwargs == {"tvdbid": "424855", "tmdbid": 1234, "path_mapping": None}

  def test_passes_path_mapping_to_rescan_and_rename(self):
    mapping = {"/media/tv": "/data/tv"}
    inst = dict(self.INSTANCE, rename=True, **{"path-mapping": mapping})
    with (
      patch("manual.find_arr_instance", return_value=(inst, "sonarr")),
      patch("resources.mediamanager.rescan_via_arr", return_value=7) as rescan,
      patch("resources.mediamanager.downloaded_scan_via_arr", return_value=8),
      patch("resources.mediamanager.rename_via_arr", return_value="/new.mp4") as ren,
      patch("resources.mediamanager.wait_for_command", return_value=True),
    ):
      triggerRescan("/media/tv/show/ep.mp4", MagicMock())
    assert rescan.call_args.kwargs["path_mapping"] == mapping
    assert ren.call_args.kwargs["path_mapping"] == mapping
