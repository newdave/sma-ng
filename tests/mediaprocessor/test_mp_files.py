"""Tests for MediaProcessor file handling: output paths, cleanup, restore, permissions, free space."""

import os
import time
from unittest.mock import MagicMock, patch

import pytest

from resources.mediaprocessor import MediaProcessor
from tests.mediaprocessor.helpers import _make_mp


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

  def test_plain_copy_writes_directly_no_temp_file(self, tmp_path):
    mp = self._make_processor()
    src = tmp_path / "source.mp4"
    src.write_bytes(b"media data")
    dst = tmp_path / "dest" / "output.mp4"
    dst.parent.mkdir()
    mp._plain_copy(str(src), str(dst))
    assert dst.read_bytes() == b"media data"
    assert not (tmp_path / "dest" / "output.mp4.smatmp").exists()

  def test_recycled_copy_is_dated_when_recycled(self, tmp_path):
    """Radarr/Sonarr purge a shared bin by mtime, so an old source must not arrive already expired."""
    mp = self._make_processor()
    src = tmp_path / "source.mkv"
    src.write_bytes(b"media data")
    os.utime(src, (1_000_000, 1_000_000))
    mp.settings.recycle_bin = str(tmp_path / "bin")
    assert mp._recycle_to_bin(str(src)) is True
    assert time.time() - (tmp_path / "bin" / "source.mkv").stat().st_mtime < 60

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
    mp._plain_copy = MagicMock()
    result = mp._cleanup_input(str(src), delete=True)
    mp._plain_copy.assert_called_once()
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
    mp._plain_copy = MagicMock()
    mp._cleanup_input(str(src), delete=True)
    # The copy dst should have ".2." in the name
    call_args = mp._plain_copy.call_args[0]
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
    with patch.object(mp, "_plain_copy", side_effect=Exception("disk full")):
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
    with patch.object(mp, "_plain_copy", side_effect=Exception("disk full")):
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
    with patch.object(mp, "_plain_copy", side_effect=OSError("denied")):
      assert mp._recycle_to_bin(str(src)) is False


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


class TestFirstFreeNumberedPath:
  """`_first_free_numbered_path` is the one numbering scheme for collisions."""

  def test_starts_at_two(self, tmp_path):
    base = str(tmp_path / "movie")
    assert MediaProcessor._first_free_numbered_path(base, ".mp4") == base + ".2.mp4"

  def test_skips_taken_numbers(self, tmp_path):
    base = str(tmp_path / "movie")
    for n in (2, 3):
      (tmp_path / ("movie.%d.mp4" % n)).write_bytes(b"x")
    assert MediaProcessor._first_free_numbered_path(base, ".mp4") == base + ".4.mp4"

  def test_default_ext_is_empty_for_failed_names(self, tmp_path):
    base = str(tmp_path / "movie.mp4.failed")
    (tmp_path / "movie.mp4.failed.2").write_bytes(b"x")
    assert MediaProcessor._first_free_numbered_path(base) == base + ".3"

  def test_default_probe_counts_broken_symlinks_as_taken(self, tmp_path):
    base = str(tmp_path / "movie")
    (tmp_path / "movie.2.mp4").symlink_to(tmp_path / "missing")
    assert MediaProcessor._first_free_numbered_path(base, ".mp4") == base + ".3.mp4"

  def test_custom_probe_is_used(self, tmp_path):
    base = str(tmp_path / "movie")
    (tmp_path / "movie.2.mp4").symlink_to(tmp_path / "missing")
    # os.path.exists follows the broken link, so the slot counts as free.
    assert MediaProcessor._first_free_numbered_path(base, ".mp4", exists=os.path.exists) == base + ".2.mp4"


class TestQuarantineFailedOutput:
  def test_first_failure_uses_plain_failed_suffix(self, tmp_path):
    mp = _make_mp()
    out = tmp_path / "movie.mp4"
    out.write_bytes(b"bad")
    assert mp._quarantine_failed_output(str(out)) == str(out) + ".failed"
    assert (tmp_path / "movie.mp4.failed").read_bytes() == b"bad"

  def test_taken_names_are_numbered_not_overwritten(self, tmp_path):
    mp = _make_mp()
    out = tmp_path / "movie.mp4"
    (tmp_path / "movie.mp4.failed").write_bytes(b"old1")
    (tmp_path / "movie.mp4.failed.2").write_bytes(b"old2")
    out.write_bytes(b"bad")
    assert mp._quarantine_failed_output(str(out)) == str(out) + ".failed.3"
    assert (tmp_path / "movie.mp4.failed").read_bytes() == b"old1"
    assert (tmp_path / "movie.mp4.failed.2").read_bytes() == b"old2"


class TestMoveAsideNumbering:
  def test_free_name_is_plain_larger(self, tmp_path):
    mp = _make_mp()
    out = tmp_path / "movie.mp4"
    out.write_bytes(b"big")
    assert mp._move_aside(str(out)) == str(out) + ".larger"
    assert (tmp_path / "movie.mp4.larger").read_bytes() == b"big"

  def test_taken_names_are_numbered_from_two(self, tmp_path):
    mp = _make_mp()
    out = tmp_path / "movie.mp4"
    (tmp_path / "movie.mp4.larger").write_bytes(b"a")
    (tmp_path / "movie.mp4.larger.2").write_bytes(b"b")
    out.write_bytes(b"big")
    assert mp._move_aside(str(out)) == str(out) + ".larger.3"
    assert (tmp_path / "movie.mp4.larger").read_bytes() == b"a"
    assert (tmp_path / "movie.mp4.larger.2").read_bytes() == b"b"


class TestRecycleBinNumbering:
  def _mp(self, bin_dir):
    mp = _make_mp()
    mp.settings.recycle_bin = str(bin_dir)
    return mp

  def test_collisions_number_the_recycled_copy(self, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "movie.mkv").write_bytes(b"old1")
    (bin_dir / "movie.2.mkv").write_bytes(b"old2")
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"new")
    mp = self._mp(bin_dir)
    mp._plain_copy = MagicMock()
    assert mp._recycle_to_bin(str(src)) is True
    mp._plain_copy.assert_called_once_with(str(src), str(bin_dir / "movie.3.mkv"))

  def test_free_name_is_kept_unnumbered(self, tmp_path):
    bin_dir = tmp_path / "bin"
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"new")
    mp = self._mp(bin_dir)
    mp._plain_copy = MagicMock()
    assert mp._recycle_to_bin(str(src)) is True
    mp._plain_copy.assert_called_once_with(str(src), str(bin_dir / "movie.mkv"))


class TestResolveRestoreCollisionNumbering:
  def _mp(self):
    mp = _make_mp()
    mp.settings.delete = False
    return mp

  def test_unrelated_target_gets_next_free_number(self, tmp_path):
    mp = self._mp()
    out = tmp_path / "out.mp4"
    out.write_bytes(b"new")
    target = tmp_path / "movie.mp4"
    target.write_bytes(b"other")
    (tmp_path / "movie.2.mp4").write_bytes(b"x")
    assert mp._resolve_restore_collision(str(tmp_path / "in.mkv"), str(out), str(target)) == str(tmp_path / "movie.3.mp4")

  def test_identical_content_drops_output(self, tmp_path):
    mp = self._mp()
    mp.removeFile = MagicMock()
    out = tmp_path / "out.mp4"
    out.write_bytes(b"same")
    target = tmp_path / "movie.mp4"
    target.write_bytes(b"same")
    assert mp._resolve_restore_collision(str(tmp_path / "in.mkv"), str(out), str(target)) is None
    mp.removeFile.assert_called_once_with(str(out))

  def test_input_replaced_without_recycle_bin_configured(self, tmp_path):
    """No recycle bin configured: _recycle_to_bin is a no-op, input is replaced by design."""
    mp = self._mp()
    mp.settings.delete = True
    mp.settings.recycle_bin = None
    out = tmp_path / "movie.mp4"
    out.write_bytes(b"new")
    target = tmp_path / "in.mp4"
    target.write_bytes(b"original")
    assert mp._resolve_restore_collision(str(target), str(out), str(target)) == str(target)

  def test_input_replaced_after_successful_recycle(self, tmp_path):
    mp = self._mp()
    mp.settings.delete = True
    mp.settings.recycle_bin = str(tmp_path / "bin")
    mp._recycle_to_bin = MagicMock(return_value=True)
    out = tmp_path / "movie.mp4"
    out.write_bytes(b"new")
    target = tmp_path / "in.mp4"
    target.write_bytes(b"original")
    assert mp._resolve_restore_collision(str(target), str(out), str(target)) == str(target)
    mp._recycle_to_bin.assert_called_once_with(str(target))

  def test_input_kept_and_numbered_when_recycle_fails(self, tmp_path):
    """A failed recycle-bin backup must never cost the original: keep it and number instead."""
    mp = self._mp()
    mp.settings.delete = True
    mp.settings.recycle_bin = str(tmp_path / "bin")
    mp._recycle_to_bin = MagicMock(return_value=False)
    out = tmp_path / "movie.mp4"
    out.write_bytes(b"new")
    target = tmp_path / "in.mp4"
    target.write_bytes(b"original")
    assert mp._resolve_restore_collision(str(target), str(out), str(target)) == str(tmp_path / "in.2.mp4")
    assert target.read_bytes() == b"original"
