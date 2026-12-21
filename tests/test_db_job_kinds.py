"""Job kinds, captured output and node capabilities in both DB backends.

SQLite runs for real; PostgreSQL is checked against the SQL it executes
(the repo's mocked-pool pattern), since CI has no database.
"""

import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from resources.daemon import db as dbmod
from resources.daemon.constants import STATUS_PENDING
from resources.daemon.db import _JOB_KIND_COLUMNS, _METRICS_EXPANSION_COLUMNS, PostgreSQLJobDatabase, SQLiteJobDatabase


def _db(tmp_path):
  return SQLiteJobDatabase(f"sqlite:///{tmp_path / 'sma-ng.db'}")


def _cols(path, table):
  with sqlite3.connect(str(path)) as raw:
    return {row[1] for row in raw.execute("PRAGMA table_info(%s)" % table)}


class TestSQLiteMigration:
  def test_legacy_db_gains_columns_once(self, tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(str(path)) as raw:
      raw.execute(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, config TEXT NOT NULL, args TEXT DEFAULT '[]', status TEXT DEFAULT 'pending', worker_id INTEGER, node_id TEXT, error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, started_at TEXT, completed_at TEXT, retry_count INTEGER DEFAULT 0, max_retries INTEGER DEFAULT 0, next_attempt_at TEXT, priority INTEGER DEFAULT 0)"
      )
      raw.execute(
        "CREATE TABLE cluster_nodes (node_id TEXT PRIMARY KEY, host TEXT NOT NULL, workers INTEGER NOT NULL DEFAULT 0, last_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, status TEXT NOT NULL DEFAULT 'online', running_jobs INTEGER NOT NULL DEFAULT 0, pending_jobs INTEGER NOT NULL DEFAULT 0, version TEXT, hwaccel TEXT, node_name TEXT)"
      )
      raw.execute("INSERT INTO jobs (path, config) VALUES ('/old.mkv', '/c.yml')")
    for _ in range(2):
      SQLiteJobDatabase(f"sqlite:///{path}").close()
    assert {"kind", "output", "output_dropped"} <= _cols(path, "jobs")
    assert "capabilities" in _cols(path, "cluster_nodes")
    db = SQLiteJobDatabase(f"sqlite:///{path}")
    job = db.get_job(1)
    assert job["kind"] == "convert" and job["output_dropped"] == 0

  def test_metrics_tuple_untouched(self):
    assert not {name for name, _s, _p in _JOB_KIND_COLUMNS} & {name for name, _s, _p in _METRICS_EXPANSION_COLUMNS}


class TestSQLiteKinds:
  def test_same_path_two_kinds_and_duplicates(self, tmp_path):
    db = _db(tmp_path)
    convert = db.add_job("/m/a.mkv", "/c.yml")
    repair = db.add_job("/m/a.mkv", "/c.yml", ["-n"], kind="repair")
    assert convert and repair and convert != repair
    assert db.add_job("/m/a.mkv", "/c.yml", kind="repair") is None
    assert db.add_job("/m/a.mkv", "/c.yml") is None
    assert db.get_job(repair)["kind"] == "repair"
    assert db.find_active_job("/m/a.mkv")["id"] == convert
    assert db.find_active_job("/m/a.mkv", kind="repair")["id"] == repair
    assert db.find_active_job("/m/a.mkv", kind="audit") is None

  def test_priority_stored(self, tmp_path):
    db = _db(tmp_path)
    job = db.add_job("/m/a.mkv", "/c.yml", kind="preview", priority=100)
    assert db.get_job(job)["priority"] == 100

  def test_claim_filters_kinds(self, tmp_path):
    db = _db(tmp_path)
    db.add_job("/m/a.mkv", "/c.yml", kind="repair")
    assert db.claim_next_job(1, "n", kinds=["convert"]) is None
    claimed = db.claim_next_job(1, "n", kinds=["convert", "repair"])
    assert claimed["kind"] == "repair"

  def test_claim_without_kinds_takes_any(self, tmp_path):
    db = _db(tmp_path)
    db.add_job("/m/a.mkv", "/c.yml", kind="audit")
    assert db.claim_next_job(1, "n")["kind"] == "audit"


class TestOutputTail:
  def test_append_and_read(self, tmp_path):
    db = _db(tmp_path)
    job = db.add_job("/m/a.mkv", "/c.yml", kind="repair")
    assert db.get_job_output(job) == ("", 0)
    db.append_job_output(job, "line 1\n")
    db.append_job_output(job, "")
    db.append_job_output(job, "line 2 é\n")
    assert db.get_job_output(job) == ("line 1\nline 2 é\n", 0)
    assert db.get_job_output(9999) is None
    db.append_job_output(9999, "ignored")

  def test_tail_kept_and_dropped_counted(self, tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "_JOB_OUTPUT_MAX_BYTES", 10)
    db = _db(tmp_path)
    job = db.add_job("/m/a.mkv", "/c.yml", kind="repair")
    db.append_job_output(job, "0123456789")
    db.append_job_output(job, "abcd")
    assert db.get_job_output(job) == ("456789abcd", 4)

  def test_many_appends_keep_cap_and_tail(self, tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "_JOB_OUTPUT_MAX_BYTES", 10)
    db = _db(tmp_path)
    job = db.add_job("/m/a.mkv", "/c.yml", kind="repair")
    stream = ""
    for n in range(40):
      chunk = "%02d,\n" % n
      stream += chunk
      db.append_job_output(job, chunk)
    out, dropped = db.get_job_output(job)
    assert out == stream[-10:]
    assert dropped == len(stream) - 10
    with db._conn() as conn:
      rows = conn.execute("SELECT COUNT(*) FROM job_output_chunks WHERE job_id = ?", (job,)).fetchone()[0]
    assert rows < 40

  def test_blob_not_rewritten_on_append(self, tmp_path):
    db = _db(tmp_path)
    job = db.add_job("/m/a.mkv", "/c.yml", kind="repair")
    db.append_job_output(job, "x")
    with db._conn() as conn:
      assert conn.execute("SELECT output FROM jobs WHERE id = ?", (job,)).fetchone()["output"] is None

  def test_legacy_blob_is_prefix_of_chunks(self, tmp_path):
    db = _db(tmp_path)
    job = db.add_job("/m/a.mkv", "/c.yml", kind="repair")
    with db._conn() as conn:
      conn.execute("UPDATE jobs SET output = 'old\n', output_dropped = 3 WHERE id = ?", (job,))
    db.append_job_output(job, "new\n")
    assert db.get_job_output(job) == ("old\nnew\n", 3)

  @pytest.mark.parametrize("cap", [10, 1000])
  def test_since_matches_full_read_for_every_offset(self, tmp_path, monkeypatch, cap):
    monkeypatch.setattr(dbmod, "_JOB_OUTPUT_MAX_BYTES", cap)
    db = _db(tmp_path)
    job = db.add_job("/m/a.mkv", "/c.yml", kind="repair")
    with db._conn() as conn:
      conn.execute("UPDATE jobs SET output = 'old\n', output_dropped = 3 WHERE id = ?", (job,))
    for n in range(12):
      db.append_job_output(job, "%02d,\n" % n)
    text, dropped = db.get_job_output(job)
    data = text.encode()
    for offset in range(0, dropped + len(data) + 3):
      got, start, got_dropped = db.get_job_output_since(job, offset)
      body = got.encode()[max(offset - start, 0) :]
      assert got_dropped == dropped
      assert start + len(got.encode()) == dropped + len(data)
      assert body == data[max(offset - dropped, 0) :]
    assert db.get_job_output_since(9999, 0) is None

  def test_plan_skips_chunks_before_offset(self):
    # legacy 4 bytes, chunks 7,7,7; offset inside the last chunk: neither legacy nor earlier chunks are fetched
    plan = dbmod._plan_output_read(0, 4, [7, 7, 7], 4 + 14 + 2)
    eff_dropped, total, need_from, first, use_legacy, piece_start = plan
    assert (first, use_legacy, piece_start, need_from, total) == (2, False, 18, 20, 25)

  def test_since_returns_only_new_tail(self, tmp_path):
    db = _db(tmp_path)
    job = db.add_job("/m/a.mkv", "/c.yml", kind="repair")
    for n in range(5):
      db.append_job_output(job, "chunk%d\n" % n)
    got, start, _ = db.get_job_output_since(job, len("chunk0\nchunk1\nchunk2\nchunk3\n"))
    assert (got, start) == ("chunk4\n", 28)

  def test_bulk_requeue_cancel_statuses_are_set_based(self, tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "_ID_BATCH", 2)
    db = _db(tmp_path)
    jobs = [db.add_job("/m/%d.mkv" % n, "/c.yml") for n in range(5)]
    for jid in jobs[:3]:
      with db._conn() as conn:
        conn.execute("UPDATE jobs SET status = 'failed' WHERE id = ?", (jid,))
    with db._conn() as conn:
      conn.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (jobs[3],))
    statuses = db.get_job_statuses(jobs + [9999])
    assert set(statuses) == set(jobs)
    assert statuses[jobs[3]]["status"] == "completed"
    assert db.requeue_jobs(jobs + [9999]) == jobs[:3]
    assert db.requeue_jobs([]) == []
    assert db.get_job_statuses(jobs[:3])[jobs[0]]["status"] == STATUS_PENDING
    assert sorted(db.cancel_jobs(jobs + [9999])) == sorted([*jobs[:3], jobs[4]])
    assert db.get_job_statuses([jobs[0]])[jobs[0]]["status"] == "cancelled"
    assert db.get_job_statuses([jobs[3]])[jobs[3]]["status"] == "completed"
    assert db.cancel_jobs([]) == []

  def test_get_job_status_narrow(self, tmp_path):
    db = _db(tmp_path)
    job = db.add_job("/m/a.mkv", "/c.yml", kind="repair")
    assert set(db.get_job_status(job)) == {"id", "status", "node_id", "claim_token"}
    assert db.get_job_status(job)["status"] == STATUS_PENDING
    assert db.get_job_status(9999) is None

  def test_tail_cut_on_character_boundary(self, monkeypatch):
    monkeypatch.setattr(dbmod, "_JOB_OUTPUT_MAX_BYTES", 5)
    kept, dropped = dbmod._append_output_tail("", "aé€b", 0)  # 1 + 2 + 3 + 1 bytes
    assert kept == "€b"
    assert dropped == 3
    assert len(kept.encode("utf-8")) + dropped == 7

  def test_cleanup_purges_output_with_row(self, tmp_path):
    db = _db(tmp_path)
    job = db.add_job("/m/a.mkv", "/c.yml", kind="repair")
    db.append_job_output(job, "x")
    db.claim_next_job(1, "n")
    db.complete_job(job)
    with db._conn() as conn:
      conn.execute("UPDATE jobs SET completed_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (job,))
    assert db.cleanup_old_jobs(days=1) == 1
    assert db.get_job_output(job) is None


class TestSQLiteCapabilities:
  def test_heartbeat_stores_capabilities_and_keeps_them(self, tmp_path):
    db = _db(tmp_path)
    db.heartbeat("node-a", "host", 2, "2026-01-01T00:00:00", capabilities="job-kinds-v1")
    db.heartbeat("node-a", "host", 2, "2026-01-01T00:00:00")
    with db._conn() as conn:
      row = conn.execute("SELECT capabilities FROM cluster_nodes WHERE node_id = 'node-a'").fetchone()
    assert row["capabilities"] == "job-kinds-v1"
    assert db.nodes_missing_capability("job-kinds-v1") == []


def _pg(fetchone=None, fetchall=None):
  cur = MagicMock()
  cur.fetchone.return_value = fetchone
  cur.fetchall.return_value = fetchall or []
  cur.rowcount = 0
  conn = MagicMock()
  conn.cursor.return_value.__enter__ = lambda _s: cur
  conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
  psycopg_pool_mock = MagicMock()
  pool = MagicMock()
  psycopg_pool_mock.ConnectionPool.return_value = pool
  pool.getconn.return_value = conn
  modules = {"psycopg": MagicMock(), "psycopg.rows": MagicMock(), "psycopg_pool": psycopg_pool_mock}
  return cur, modules


def _sql(cur):
  return [call.args[0] for call in cur.execute.call_args_list if call.args]


def _pg_db(cur, modules):
  with patch.dict("sys.modules", modules):
    with patch.object(PostgreSQLJobDatabase, "_init_db"), patch.object(PostgreSQLJobDatabase, "_reset_running_jobs"):
      return PostgreSQLJobDatabase("postgresql://mock/test")


class TestPostgreSQL:
  def test_init_adds_columns_if_not_exists(self):
    cur, modules = _pg()
    with patch.dict("sys.modules", modules), patch.object(PostgreSQLJobDatabase, "_reset_running_jobs"):
      PostgreSQLJobDatabase("postgresql://mock/test")
    statements = _sql(cur)
    for name, _s, pg_type in _JOB_KIND_COLUMNS:
      assert any("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS %s %s" % (name, pg_type) in s for s in statements), name
    assert any("ALTER TABLE cluster_nodes ADD COLUMN IF NOT EXISTS capabilities TEXT" in s for s in statements)

  def test_add_job_dedupes_per_kind_and_inserts_kind(self):
    cur, modules = _pg(fetchone={"id": 5})
    db = _pg_db(cur, modules)
    cur.fetchone.side_effect = [None, {"id": 6}]
    assert db.add_job("/m/a.mkv", "/c.yml", ["-n"], kind="repair", priority=100) == 6
    select, insert = [c for c in cur.execute.call_args_list if c.args and "jobs" in c.args[0]][:2]
    assert "COALESCE(kind, 'convert') = %s" in select.args[0] and select.args[1][1] == "repair"
    assert "kind, priority" in insert.args[0] and insert.args[1][-2:] == ("repair", 100)

  def test_add_job_duplicate_returns_none(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.fetchone.return_value = {"id": 3}
    assert db.add_job("/m/a.mkv", "/c.yml") is None

  def test_add_job_window_skips_recently_completed(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.fetchone.side_effect = [None, {"id": 8}]
    assert db.add_job("/m//a.mkv", "/c.yml", dedupe_window_seconds=600) is None
    window = next(c for c in cur.execute.call_args_list if c.args and "completed_at" in c.args[0])
    assert "status = %s AND completed_at >= NOW() - make_interval(secs => %s)" in window.args[0]
    assert window.args[1] == ("/m/a.mkv", "convert", "completed", 600)

  def test_add_job_window_zero_has_no_completion_query(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.fetchone.side_effect = [None, {"id": 2}]
    assert db.add_job("/m/a.mkv", "/c.yml", dedupe_window_seconds=0) == 2
    assert not [c for c in cur.execute.call_args_list if c.args and "completed_at >=" in c.args[0]]

  def test_find_recent_completed_job_sql(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.fetchone.return_value = {"id": 5}
    assert db.find_recent_completed_job("/m//a.mkv", "convert", 600) == {"id": 5}
    call = cur.execute.call_args_list[-1]
    assert "completed_at >= NOW() - make_interval(secs => %s)" in call.args[0]
    assert call.args[1] == ("/m/a.mkv", "convert", "completed", 600)

  def test_find_active_job_filters_kind(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    db.find_active_job("/m/a.mkv", kind="audit")
    call = cur.execute.call_args_list[-1]
    assert "COALESCE(kind, 'convert') = %s" in call.args[0] and call.args[1][1] == "audit"

  def test_claim_filters_kinds(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    assert db.claim_next_job(1, "n", kinds=["convert", "repair"]) is None
    select = next(c for c in cur.execute.call_args_list if c.args and "FOR UPDATE SKIP LOCKED" in c.args[0])
    assert "COALESCE(kind, 'convert') = ANY(%s)" in select.args[0]
    assert ["convert", "repair"] in list(select.args[1])

  def test_append_inserts_chunk_without_rewriting_blob(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.rowcount = 1
    cur.fetchone.return_value = {"total": 10}
    db.append_job_output(4, "b")
    sqls = [c.args[0] for c in cur.execute.call_args_list]
    insert = next(c for c in cur.execute.call_args_list if c.args[0].startswith("INSERT INTO job_output_chunks"))
    assert insert.args[1] == (4, 1, "b")
    lock = sqls.index("SELECT id FROM jobs WHERE id = %s FOR UPDATE")
    assert lock < sqls.index(insert.args[0])
    assert not any(q.startswith("UPDATE jobs SET output") for q in sqls)
    assert not any(q.startswith("DELETE FROM job_output_chunks") for q in sqls)

  def test_append_ignores_empty_and_missing_job(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.fetchone.return_value = None
    before = cur.execute.call_count
    db.append_job_output(4, "")
    assert cur.execute.call_count == before
    db.append_job_output(4, "c")
    assert not any("INSERT INTO job_output_chunks" in c.args[0] for c in cur.execute.call_args_list)
    assert not any("SUM(size)" in c.args[0] for c in cur.execute.call_args_list)

  def test_append_trims_oldest_chunks_over_twice_cap(self, monkeypatch):
    monkeypatch.setattr(dbmod, "_JOB_OUTPUT_MAX_BYTES", 10)
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.rowcount = 1
    cur.fetchone.return_value = {"total": 25}
    cur.fetchall.return_value = [{"id": 1, "size": 8}, {"id": 2, "size": 8}, {"id": 3, "size": 9}]
    db.append_job_output(4, "x")
    delete = next(c for c in cur.execute.call_args_list if c.args[0].startswith("DELETE FROM job_output_chunks"))
    assert delete.args[1] == (4, 1)
    update = cur.execute.call_args_list[-1]
    assert update.args[0].startswith("UPDATE jobs SET output_dropped") and update.args[1] == (8, 4)

  def test_get_output_joins_legacy_and_chunks(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.fetchone.return_value = {"output": "a", "output_dropped": 2}
    cur.fetchall.return_value = [{"text": "b"}, {"text": "c"}]
    assert db.get_job_output(4) == ("abc", 2)
    cur.fetchone.return_value = None
    assert db.get_job_output(4) is None

  def test_get_output_since_fetches_only_new_chunks(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.fetchone.return_value = {"output": None, "output_dropped": 2, "legacy_len": 0}
    cur.fetchall.side_effect = [[{"id": 7, "size": 1}, {"id": 8, "size": 1}, {"id": 9, "size": 1}], [{"text": "c"}]]
    assert db.get_job_output_since(4, 4) == ("c", 4, 2)
    fetch = cur.execute.call_args_list[-1]
    assert "id >= %s" in fetch.args[0] and fetch.args[1] == (4, 9)
    cur.fetchone.return_value = None
    assert db.get_job_output_since(4, 0) is None

  def test_bulk_statements_use_any_and_returning(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.fetchall.return_value = [{"id": 1}, {"id": 2}]
    with patch.object(dbmod, "_backfill_request_profile"):
      assert db.requeue_jobs([1, 2, 3]) == [1, 2]
    assert db.cancel_jobs([1, 2, 3]) == [1, 2]
    sqls = [c.args[0] for c in cur.execute.call_args_list]
    assert any("id = ANY(%s)" in q and "RETURNING id" in q and "status = %s" in q for q in sqls)
    assert any("'cancelled'" in q and "id = ANY(%s)" in q for q in sqls)
    cur.fetchall.return_value = [{"id": 1, "status": "failed"}]
    assert db.get_job_statuses([1]) == {1: {"id": 1, "status": "failed"}}
    assert db.get_job_statuses([]) == {} and db.requeue_jobs([]) == [] and db.cancel_jobs([]) == []

  def test_get_job_status_selects_narrow_columns(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.fetchone.return_value = {"id": 4, "status": "running", "node_id": "n", "claim_token": "t"}
    assert db.get_job_status(4)["status"] == "running"
    sql = cur.execute.call_args_list[-1].args[0]
    assert "SELECT id, status, node_id, claim_token FROM jobs" in sql and "*" not in sql
    cur.fetchone.return_value = None
    assert db.get_job_status(4) is None

  def test_nodes_missing_capability(self):
    cur, modules = _pg(fetchall=[{"name": "sma-slave0"}])
    db = _pg_db(cur, modules)
    assert db.nodes_missing_capability("job-kinds-v1", online_within_seconds=90) == ["sma-slave0"]
    call = cur.execute.call_args_list[-1]
    assert "string_to_array" in call.args[0] and call.args[1] == (90, "job-kinds-v1")

  def test_heartbeat_passes_capabilities(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    db.heartbeat("n", "h", 1, "2026-01-01", capabilities="job-kinds-v1")
    call = cur.execute.call_args_list[-1]
    assert "capabilities" in call.args[0] and call.args[1][-3] == "job-kinds-v1"
    assert call.args[1][-2] is None, "no missing_roots given: the column is written NULL"
    assert call.args[1][-1] is None, "no hwaccel_backends given: the column keeps its last report"


@pytest.mark.parametrize("status", [STATUS_PENDING])
def test_kind_default_for_old_callers(tmp_path, status):
  db = _db(tmp_path)
  job = db.add_job("/m/a.mkv", "/c.yml")
  assert db.get_job(job)["kind"] == "convert" and db.get_job(job)["status"] == status


class TestSearchEscaping:
  def test_like_wildcards_match_literally(self, tmp_path):
    db = _db(tmp_path)
    for name in ("/m/100%_done.mkv", "/m/1000x_done.mkv", "/m/a\\b.mkv", "/m/plain.mkv"):
      db.add_job(name, "/c.yml")
    assert [j["path"] for j in db.get_jobs(path="100%")] == ["/m/100%_done.mkv"]
    assert [j["path"] for j in db.get_jobs(path="0%_d")] == ["/m/100%_done.mkv"]
    assert [j["path"] for j in db.get_jobs(path="a\\b")] == ["/m/a\\b.mkv"]
    assert db.get_jobs(path="%") == [j for j in db.get_jobs(path="%") if "%" in j["path"]]
    assert len(db.get_jobs(path="PLAIN")) == 1

  def test_postgres_search_escapes(self):
    cur, modules = _pg()
    db = _pg_db(cur, modules)
    cur.fetchall.return_value = []
    db.get_jobs(path="50%_x")
    call = cur.execute.call_args_list[-1]
    assert "ILIKE %s ESCAPE" in call.args[0]
    assert "%50\\%\\_x%" in call.args[1]
