"""Tests for ``resources.daemon.log_archiver.LogArchiver``.

Drives the archiver against a mocked job_db so the gzipped JSONL writer +
the `prune_old_files` walk are exercised without touching a real DB.
"""

from __future__ import annotations

import datetime
import gzip
import json
import logging
import os
import time
from unittest.mock import MagicMock, patch

import pytest

from resources.daemon.log_archiver import LogArchiver


class _FakeLogDB:
  """In-memory stand-in for PostgreSQLJobDatabase.archive_logs.

  ``aged`` holds the rows past the cutoff. ``during_write`` runs inside the
  write callback, the way rows can cross the cutoff while a run is writing.
  """

  def __init__(self, aged=None):
    self.aged = list(aged or [])
    self.deleted_ids = []
    self.during_write = None
    self.calls = []

  def archive_logs(self, before_days, write_batch):
    self.calls.append(before_days)
    rows = [dict(r) for r in self.aged]
    if not rows:
      return 0
    archived = set(write_batch(rows) or ())
    if self.during_write:
      self.during_write(self)
    deleted = [r["id"] for r in self.aged if r["id"] in archived]
    self.aged = [r for r in self.aged if r["id"] not in archived]
    self.deleted_ids.extend(deleted)
    return len(deleted)


def _row(row_id, node="n1", ts=None, message="m"):
  ts = ts or datetime.datetime(2026, 5, 1, 10, 0, 0, tzinfo=datetime.UTC)
  return {"id": row_id, "node_id": node, "level": "INFO", "logger": "app", "message": message, "timestamp": ts}


def _archived_rows(root):
  rows = []
  for path in sorted(root.rglob("*.jsonl.gz")):
    with gzip.open(path, "rt") as f:
      rows.extend(json.loads(line) for line in f if line.strip())
  return rows


@pytest.fixture
def fake_job_db():
  return _FakeLogDB()


@pytest.fixture
def archiver(tmp_path):
  log = logging.getLogger("test.archiver")
  return LogArchiver(
    archive_dir=str(tmp_path / "archive"),
    archive_after_days=30,
    delete_after_days=90,
    logger=log,
  )


# ---------------------------------------------------------------------------
# run()
# ---------------------------------------------------------------------------


class TestRun:
  def test_run_no_records(self, archiver, fake_job_db, tmp_path):
    archiver.run(fake_job_db)
    assert fake_job_db.calls == [30]
    assert fake_job_db.deleted_ids == []
    assert not (tmp_path / "archive").exists()

  def test_run_archives_and_deletes(self, archiver, fake_job_db, tmp_path):
    ts = datetime.datetime(2026, 5, 1, 10, 0, 0, tzinfo=datetime.UTC)
    fake_job_db.aged = [_row(1, ts=ts, message="hi"), _row(2, ts=ts, message="oops")]
    archiver.run(fake_job_db)
    assert fake_job_db.deleted_ids == [1, 2]
    files = list((tmp_path / "archive" / "n1").glob("2026-05-01.*.jsonl.gz"))
    assert len(files) == 1
    rows = _archived_rows(tmp_path / "archive")
    assert [r["message"] for r in rows] == ["hi", "oops"]
    assert rows[0]["timestamp"] == ts.isoformat()

  def test_two_runs_for_same_day_keep_rows_from_both(self, archiver, fake_job_db, tmp_path):
    """The rolling cutoff archives one day over several runs; no run may drop an earlier run's rows."""
    early = datetime.datetime(2026, 5, 1, 9, 0, 0, tzinfo=datetime.UTC)
    late = datetime.datetime(2026, 5, 1, 21, 0, 0, tzinfo=datetime.UTC)
    fake_job_db.aged = [_row(1, ts=early, message="first run")]
    archiver.run(fake_job_db)
    fake_job_db.aged = [_row(2, ts=late, message="second run")]
    archiver.run(fake_job_db)

    files = list((tmp_path / "archive" / "n1").glob("2026-05-01.*.jsonl.gz"))
    assert len(files) == 2
    assert sorted(r["message"] for r in _archived_rows(tmp_path / "archive")) == ["first run", "second run"]
    assert fake_job_db.deleted_ids == [1, 2]

  def test_row_crossing_cutoff_during_run_is_not_deleted(self, archiver, fake_job_db, tmp_path):
    """A row that ages past the cutoff mid-run stays in the DB; every deleted row is in an archive."""
    fake_job_db.aged = [_row(1), _row(2)]
    fake_job_db.during_write = lambda db: db.aged.append(_row(3, message="crossed"))
    archiver.run(fake_job_db)

    archived_ids = {r["id"] for r in _archived_rows(tmp_path / "archive")}
    assert set(fake_job_db.deleted_ids) <= archived_ids
    assert [r["id"] for r in fake_job_db.aged] == [3]

    # The next run archives it.
    fake_job_db.during_write = None
    archiver.run(fake_job_db)
    assert {r["id"] for r in _archived_rows(tmp_path / "archive")} == {1, 2, 3}
    assert fake_job_db.aged == []

  def test_failed_group_keeps_only_its_rows(self, archiver, fake_job_db, tmp_path, monkeypatch):
    fake_job_db.aged = [_row(1, node="ok"), _row(2, node="bad")]
    real_write = archiver._write_archive
    monkeypatch.setattr(archiver, "_write_archive", lambda node, date, recs: node != "bad" and real_write(node, date, recs))
    archiver.run(fake_job_db)
    assert fake_job_db.deleted_ids == [1]
    assert [r["id"] for r in fake_job_db.aged] == [2]

  def test_run_swallows_archival_exception(self, archiver):
    db = MagicMock()
    db.archive_logs.side_effect = RuntimeError("db down")
    # Should NOT raise.
    archiver.run(db)

  def test_run_swallows_prune_exception(self, archiver, fake_job_db, monkeypatch):
    """Prune step is best-effort even when scandir fails."""
    monkeypatch.setattr(
      "os.scandir",
      MagicMock(side_effect=OSError("permission denied")),
    )
    archiver.run(fake_job_db)

  def test_run_skips_prune_when_delete_disabled(self, archiver, fake_job_db, monkeypatch):
    archiver._delete_after_days = 0
    pruned = MagicMock()
    monkeypatch.setattr(archiver, "_prune_old_files", pruned)
    archiver.run(fake_job_db)
    pruned.assert_not_called()


# ---------------------------------------------------------------------------
# _write_archive() — happy + failure paths
# ---------------------------------------------------------------------------


class TestWriteArchive:
  def test_write_archive_creates_file(self, archiver, tmp_path):
    ts = datetime.datetime(2026, 5, 1, 10, 0)
    records = [
      {"id": 1, "node_id": "n1", "level": "INFO", "message": "x", "timestamp": ts},
    ]
    ok = archiver._write_archive("n1", ts.date(), records)
    assert ok is True
    assert len(list((tmp_path / "archive" / "n1").glob("2026-05-01.*.jsonl.gz"))) == 1

  def test_write_archive_never_replaces_an_earlier_file(self, archiver, tmp_path):
    d = datetime.date(2026, 5, 1)
    assert archiver._write_archive("n1", d, [_row(1)]) is True
    assert archiver._write_archive("n1", d, [_row(2)]) is True
    assert sorted(r["id"] for r in _archived_rows(tmp_path / "archive")) == [1, 2]

  def test_write_archive_file_mode_follows_umask(self, archiver, tmp_path):
    old = os.umask(0o022)
    try:
      assert archiver._write_archive("n1", datetime.date(2026, 5, 1), [_row(1)]) is True
    finally:
      os.umask(old)
    (path,) = (tmp_path / "archive" / "n1").glob("*.jsonl.gz")
    assert path.stat().st_mode & 0o777 == 0o644

  def test_write_archive_existing_tmp_is_left_alone(self, archiver, tmp_path, monkeypatch):
    def exists(*_a, **_kw):
      raise FileExistsError("taken")

    monkeypatch.setattr("gzip.open", exists)
    unlink = MagicMock()
    monkeypatch.setattr(os, "unlink", unlink)
    assert archiver._write_archive("n1", datetime.date(2026, 5, 1), [_row(1)]) is False
    unlink.assert_not_called()

  def test_write_archive_handles_naive_date(self, archiver, tmp_path):
    """date may already BE a date object (no .date() method)."""
    d = datetime.date(2026, 5, 1)
    records = [
      {"id": 1, "node_id": "n1", "level": "INFO", "message": "x", "timestamp": d},
    ]
    ok = archiver._write_archive("n1", d, records)
    assert ok is True
    # Verify date passed through (no further isoformat)
    rec = _archived_rows(tmp_path / "archive")[0]
    assert rec["timestamp"] == d.isoformat()

  def test_write_archive_failure_returns_false(self, archiver, tmp_path, monkeypatch):
    def boom(*_a, **_kw):
      raise OSError("disk full")

    monkeypatch.setattr("gzip.open", boom)
    ok = archiver._write_archive("n1", datetime.date(2026, 5, 1), [{"id": 1}])
    assert ok is False
    assert list((tmp_path / "archive" / "n1").iterdir()) == []

  def test_write_archive_cleans_up_tmpfile_on_failure(self, archiver, tmp_path, monkeypatch):
    """When os.replace fails, the .tmp file should be removed."""

    def picky_replace(src, dst):
      raise OSError("rename failed")

    monkeypatch.setattr(os, "replace", picky_replace)
    ok = archiver._write_archive("n1", datetime.date(2026, 5, 1), [{"id": 1, "node_id": "n1", "message": "x", "timestamp": "2026-05-01"}])
    assert ok is False
    leftover = list((tmp_path / "archive" / "n1").glob("*.tmp"))
    assert leftover == []

  def test_write_failure_skips_delete(self, archiver, fake_job_db, monkeypatch):
    """If an archive fails to write, its DB rows are NOT deleted."""
    fake_job_db.aged = [_row(1)]
    monkeypatch.setattr(archiver, "_write_archive", lambda *a, **k: False)
    archiver.run(fake_job_db)
    assert fake_job_db.deleted_ids == []
    assert [r["id"] for r in fake_job_db.aged] == [1]

  def test_write_failure_warning_omits_node_id(self, archiver, fake_job_db, monkeypatch):
    fake_job_db.aged = [_row(1, node="node-secret-id")]
    monkeypatch.setattr(archiver, "_write_archive", lambda *a, **k: False)
    with patch.object(archiver, "_log") as log:
      archiver.run(fake_job_db)
    warnings = [c.args[0] for c in log.warning.call_args_list]
    assert warnings and all("node-secret-id" not in w for w in warnings)


# ---------------------------------------------------------------------------
# _prune_old_files()
# ---------------------------------------------------------------------------


class TestPruneOldFiles:
  def test_prune_returns_zero_when_dir_missing(self, archiver):
    assert archiver._prune_old_files() == 0

  def test_prune_deletes_old_files(self, archiver, tmp_path):
    archive_dir = tmp_path / "archive" / "n1"
    archive_dir.mkdir(parents=True)
    old_file = archive_dir / "2025-01-01.jsonl.gz"
    new_file = archive_dir / "2026-05-01.jsonl.gz"
    old_file.write_bytes(b"old")
    new_file.write_bytes(b"new")
    # Make old_file 100 days old; new_file is now (within delete_after_days=90)
    old_time = time.time() - 100 * 86400
    os.utime(old_file, (old_time, old_time))
    deleted = archiver._prune_old_files()
    assert deleted == 1
    assert not old_file.exists()
    assert new_file.exists()

  def test_prune_skips_non_directory_entries(self, archiver, tmp_path):
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    # A regular file at the top level (not a node directory) is skipped.
    (archive_dir / "stray.txt").write_bytes(b"x")
    assert archiver._prune_old_files() == 0

  def test_prune_skips_non_gz_files(self, archiver, tmp_path):
    archive_dir = tmp_path / "archive" / "n1"
    archive_dir.mkdir(parents=True)
    (archive_dir / "notes.txt").write_bytes(b"old")
    old_time = time.time() - 200 * 86400
    os.utime(archive_dir / "notes.txt", (old_time, old_time))
    assert archiver._prune_old_files() == 0

  def test_prune_swallows_oserror(self, archiver, tmp_path, monkeypatch):
    archive_dir = tmp_path / "archive" / "n1"
    archive_dir.mkdir(parents=True)
    f = archive_dir / "old.jsonl.gz"
    f.write_bytes(b"x")
    old_time = time.time() - 200 * 86400
    os.utime(f, (old_time, old_time))

    real_unlink = os.unlink

    def picky_unlink(p):
      if str(p).endswith("old.jsonl.gz"):
        raise OSError("locked")
      return real_unlink(p)

    monkeypatch.setattr(os, "unlink", picky_unlink)
    # Should NOT raise; failure is logged + swallowed.
    out = archiver._prune_old_files()
    assert out == 0
