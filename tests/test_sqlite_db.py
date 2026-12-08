import sqlite3

from resources.daemon.constants import STATUS_COMPLETED, STATUS_FAILED, STATUS_PENDING, STATUS_RUNNING, set_node_id_cache
from resources.daemon.db import _METRICS_EXPANSION_COLUMNS, SQLiteJobDatabase


def _db(tmp_path):
  return SQLiteJobDatabase(f"sqlite:///{tmp_path / 'sma-ng.db'}")


class TestSQLiteJobDatabase:
  def test_add_claim_complete_job_persists_to_file(self, tmp_path):
    db = _db(tmp_path)
    job_id = db.add_job("/mnt/unionfs/Media/movie.mkv", "/config/sma-ng.yml", ["--profile", "rq"])
    assert job_id == 1
    assert db.add_job("/mnt/unionfs/Media/movie.mkv", "/config/sma-ng.yml") is None

    job = db.claim_next_job(worker_id=1, node_id="node-a")
    assert job is not None
    assert job["id"] == job_id
    assert job["status"] == STATUS_RUNNING
    assert job["args"] == '["--profile", "rq"]'

    db.complete_job(job_id, input_size=100, output_size=60)
    _row = db.get_job(job_id)
    assert _row is not None
    assert _row["status"] == STATUS_COMPLETED
    db.close()

    reopened = _db(tmp_path)
    _row = reopened.get_job(job_id)
    assert _row is not None
    assert _row["status"] == STATUS_COMPLETED
    assert reopened.get_stats()["total"] == 1
    reopened.close()

  def test_completed_job_keeps_source_and_output_sizes(self, tmp_path):
    db = _db(tmp_path)
    job_id = db.add_job("/mnt/unionfs/Media/movie.mkv", "/config/sma-ng.yml")
    db.claim_next_job(worker_id=1, node_id="node-a")
    db.complete_job(job_id, input_size=1000, output_size=600)
    listed = db.get_jobs()[0]
    assert (listed["input_size_bytes"], listed["output_size_bytes"]) == (1000, 600)
    db.close()

  def test_failed_job_keeps_source_size(self, tmp_path):
    db = _db(tmp_path)
    job_id = db.add_job("/mnt/unionfs/Media/bad.mkv", "/config/sma-ng.yml")
    db.claim_next_job(worker_id=1, node_id="node-a")
    assert db.fail_job(job_id, "boom", input_size=4321) is True
    row = db.get_job(job_id)
    assert row is not None
    assert row["status"] == STATUS_FAILED
    assert row["input_size_bytes"] == 4321
    assert row["output_size_bytes"] is None
    db.close()

  def test_failed_jobs_can_be_requeued_cancelled_and_deleted(self, tmp_path):
    db = _db(tmp_path)
    failed_id = db.add_job("/mnt/unionfs/Media/bad.mkv", "/config/sma-ng.yml")
    db.claim_next_job(worker_id=1, node_id="node-a")
    db.fail_job(failed_id, "boom")
    _row = db.get_job(failed_id)
    assert _row is not None
    assert _row["status"] == STATUS_FAILED

    assert db.requeue_job(failed_id) is True
    _row = db.get_job(failed_id)
    assert _row is not None
    assert _row["status"] == STATUS_PENDING
    assert db.cancel_job(failed_id) is True
    _row = db.get_job(failed_id)
    assert _row is not None
    assert _row["status"] == "cancelled"

    failed_id_2 = db.add_job("/mnt/unionfs/Media/bad2.mkv", "/config/sma-ng.yml")
    db.claim_next_job(worker_id=1, node_id="node-a")
    db.fail_job(failed_id_2, "boom")
    assert db.delete_failed_jobs() == 1
    assert db.get_job(failed_id_2) is None
    db.close()

  def test_scanner_state_filters_recorded_paths(self, tmp_path):
    db = _db(tmp_path)
    paths = ["/mnt/unionfs/Media/a.mkv", "/mnt/unionfs/Media/b.mkv"]
    assert db.filter_unscanned(paths) == paths
    db.record_scanned([paths[0]])
    assert db.filter_unscanned(paths) == [paths[1]]
    db.close()

  def test_jobs_table_has_ffmpeg_stderr_column(self, tmp_path):
    db = _db(tmp_path)
    with db._conn() as conn:
      cols = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    assert "ffmpeg_stderr" in cols
    db.close()

  def test_migrates_existing_jobs_table_to_add_ffmpeg_stderr(self, tmp_path):
    """Pre-existing deployments have a jobs table without ffmpeg_stderr.
    Reopening with the current code must add the column idempotently."""
    import sqlite3

    db_path = tmp_path / "sma-ng.db"
    raw = sqlite3.connect(str(db_path))
    raw.execute(
      "CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, "
      "config TEXT NOT NULL, args TEXT, status TEXT, worker_id INTEGER, node_id TEXT, "
      "error TEXT, created_at TEXT, started_at TEXT, completed_at TEXT)"
    )
    raw.commit()
    raw.close()

    db = SQLiteJobDatabase(f"sqlite:///{db_path}")
    with db._conn() as conn:
      cols = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    assert "ffmpeg_stderr" in cols
    db.close()

  def test_update_job_ffmpeg_stderr_persists_and_truncates(self, tmp_path):
    from resources.daemon import db as db_mod

    db = _db(tmp_path)
    job_id = db.add_job("/mnt/unionfs/Media/movie.mkv", "/config/sma-ng.yml")
    assert job_id is not None
    db.update_job_ffmpeg_stderr(job_id, "first failure\nstderr line")
    _row = db.get_job(job_id)
    assert _row is not None
    assert _row["ffmpeg_stderr"] == "first failure\nstderr line"

    # Overwrites
    db.update_job_ffmpeg_stderr(job_id, "second")
    _row = db.get_job(job_id)
    assert _row is not None
    assert _row["ffmpeg_stderr"] == "second"

    # Truncates to last _FFMPEG_STDERR_MAX_BYTES, tail preserved
    big = ("x" * db_mod._FFMPEG_STDERR_MAX_BYTES) + "TAIL"
    db.update_job_ffmpeg_stderr(job_id, big)
    _row = db.get_job(job_id)
    assert _row is not None
    stored = _row["ffmpeg_stderr"]
    assert len(stored.encode("utf-8")) <= db_mod._FFMPEG_STDERR_MAX_BYTES
    assert stored.endswith("TAIL")

    # None is a no-op
    db.update_job_ffmpeg_stderr(job_id, None)
    _row = db.get_job(job_id)
    assert _row is not None
    assert _row["ffmpeg_stderr"] == stored
    db.close()

  def test_metrics_expansion_columns_present_on_fresh_db(self, tmp_path):
    """Every column declared in _METRICS_EXPANSION_COLUMNS exists on a freshly created jobs table."""
    db = _db(tmp_path)
    expected = {name for name, _, _ in _METRICS_EXPANSION_COLUMNS}
    with db._conn() as conn:
      actual = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    missing = expected - actual
    assert not missing, "metrics-expansion columns missing on fresh DB: %r" % missing
    db.close()

  def test_metrics_expansion_columns_added_idempotently_on_upgrade(self, tmp_path):
    """Old database lacking the new columns gets them via the upgrade migrator without data loss."""
    import sqlite3

    db_path = tmp_path / "legacy.db"
    # Simulate an old-shape jobs table: pre-metrics-expansion columns only.
    with sqlite3.connect(str(db_path)) as raw:
      raw.execute("""
        CREATE TABLE jobs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          path TEXT NOT NULL,
          config TEXT NOT NULL,
          args TEXT DEFAULT '[]',
          status TEXT DEFAULT 'pending',
          worker_id INTEGER,
          node_id TEXT,
          error TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          started_at TEXT,
          completed_at TEXT,
          retry_count INTEGER DEFAULT 0,
          max_retries INTEGER DEFAULT 0,
          next_attempt_at TEXT,
          priority INTEGER DEFAULT 0,
          input_size_bytes INTEGER,
          output_size_bytes INTEGER
        )
      """)
      raw.execute(
        "INSERT INTO jobs (path, config, status) VALUES (?, ?, ?)",
        ("/legacy.mkv", "/cfg.yml", STATUS_COMPLETED),
      )
      raw.commit()

    db = SQLiteJobDatabase(f"sqlite:///{db_path}")
    expected = {name for name, _, _ in _METRICS_EXPANSION_COLUMNS}
    with db._conn() as conn:
      actual = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
      assert expected.issubset(actual)
      # Pre-existing row survives the migration.
      row = conn.execute("SELECT path, status, encoder_backend FROM jobs WHERE id=1").fetchone()
    assert row is not None
    assert row["path"] == "/legacy.mkv"
    assert row["status"] == STATUS_COMPLETED
    assert row["encoder_backend"] is None
    db.close()

  def test_add_job_persists_request_source_and_profile(self, tmp_path):
    db = _db(tmp_path)
    job_id = db.add_job(
      "/mnt/Media/show.mkv",
      "/cfg.yml",
      [],
      request_source="sonarr",
      request_profile="1080p",
    )
    row = db.get_job(job_id)
    assert row is not None
    assert row["request_source"] == "sonarr"
    assert row["request_profile"] == "1080p"
    db.close()

  def test_add_job_request_attribution_defaults_to_none(self, tmp_path):
    db = _db(tmp_path)
    job_id = db.add_job("/mnt/Media/other.mkv", "/cfg.yml", [])
    row = db.get_job(job_id)
    assert row is not None
    assert row["request_source"] is None
    assert row["request_profile"] is None
    db.close()

  def test_running_jobs_reset_on_reopen_for_same_node(self, tmp_path, monkeypatch):
    set_node_id_cache("node-a")
    db = _db(tmp_path)
    job_id = db.add_job("/mnt/unionfs/Media/movie.mkv", "/config/sma-ng.yml")
    db.claim_next_job(worker_id=1, node_id="node-a")
    db.close()

    reopened = _db(tmp_path)
    _row = reopened.get_job(job_id)
    assert _row is not None
    assert _row["status"] == STATUS_PENDING
    reopened.close()
    set_node_id_cache("")

  def test_profile_cap_skips_pending_when_running_count_reached(self, tmp_path):
    db = _db(tmp_path)
    # Two hq jobs queued; cap=1.
    a = db.add_job("/m/4k/a.mkv", "/cfg.yml", [], request_profile="hq")
    b = db.add_job("/m/4k/b.mkv", "/cfg.yml", [], request_profile="hq")
    # First claim runs hq, leaving the second pending.
    first = db.claim_next_job(worker_id=1, node_id="node-a", profile_caps={"hq": 1})
    assert first is not None
    assert first["id"] == a
    # Second claim from a different worker must be blocked by the cap.
    second = db.claim_next_job(worker_id=2, node_id="node-a", profile_caps={"hq": 1})
    assert second is None
    # An rq job sneaks through even while hq is at cap.
    rq_id = db.add_job("/m/rq.mkv", "/cfg.yml", [], request_profile="rq")
    third = db.claim_next_job(worker_id=2, node_id="node-a", profile_caps={"hq": 1})
    assert third is not None
    assert third["id"] == rq_id
    # When the running hq finishes, the second hq is claimable.
    db.complete_job(a)
    fourth = db.claim_next_job(worker_id=3, node_id="node-a", profile_caps={"hq": 1})
    assert fourth is not None
    assert fourth["id"] == b
    db.close()

  def test_no_profile_caps_disables_gating(self, tmp_path):
    db = _db(tmp_path)
    a = db.add_job("/m/a.mkv", "/cfg.yml", [], request_profile="hq")
    b = db.add_job("/m/b.mkv", "/cfg.yml", [], request_profile="hq")
    assert db.claim_next_job(worker_id=1, node_id="node-a")["id"] == a
    # No caps passed → second claim succeeds (default unlimited).
    assert db.claim_next_job(worker_id=2, node_id="node-a")["id"] == b
    db.close()

  def test_profile_cap_is_serialised_within_single_writer(self, tmp_path):
    """SQLite serialises writers via the connection lock; even with the
    same caps dict passed twice, the second call sees the first claim."""
    db = _db(tmp_path)
    a = db.add_job("/m/a.mkv", "/cfg.yml", [], request_profile="hq")
    b = db.add_job("/m/b.mkv", "/cfg.yml", [], request_profile="hq")
    caps = {"hq": 1}
    first = db.claim_next_job(worker_id=1, node_id="n", profile_caps=caps)
    second = db.claim_next_job(worker_id=2, node_id="n", profile_caps=caps)
    assert first["id"] == a
    assert second is None
    db.close()

  def test_legacy_request_profile_null_is_backfilled_from_args(self, tmp_path):
    """Jobs queued before request_profile existed must still respect the cap.
    The backfill in _init_db parses --profile from args and updates the column."""
    db = _db(tmp_path)
    # Simulate a legacy row: insert directly with NULL request_profile.
    with db._conn() as conn:
      conn.execute(
        "INSERT INTO jobs (path, config, args, status, max_retries) VALUES (?, ?, ?, ?, ?)",
        ("/m/legacy.mkv", "/cfg.yml", '["--profile", "hq"]', "pending", 0),
      )
    db.close()
    # Reopen — _init_db backfills.
    db = _db(tmp_path)
    row = db.get_next_pending_job()
    assert row["request_profile"] == "hq"
    db.close()

  def test_cap_counts_running_jobs_via_args_when_column_null(self, tmp_path):
    """Even before backfill runs (within a single session), the cap must
    correctly count running jobs whose request_profile is NULL but whose
    args carry --profile."""
    from resources.daemon.db import _profile_from_args, _profiles_at_cap

    db = _db(tmp_path)
    # Manually create a running row with NULL request_profile.
    with db._conn() as conn:
      conn.execute(
        "INSERT INTO jobs (path, config, args, status, worker_id) VALUES (?, ?, ?, ?, ?)",
        ("/m/running.mkv", "/cfg.yml", '["--profile", "hq"]', "running", 1),
      )
    # Helper sanity.
    assert _profile_from_args('["--profile", "hq"]') == "hq"
    # _profiles_at_cap must see the running hq via args parsing.
    with db._conn() as conn:
      over = _profiles_at_cap(conn, {"hq": 1}, is_sqlite=True)
    assert over == {"hq"}
    db.close()

  def test_requeue_failed_job_backfills_request_profile(self, tmp_path):
    """A failed legacy job (request_profile=NULL) must get its column
    populated when requeued, so the next claim's cap query sees it."""
    db = _db(tmp_path)
    with db._conn() as conn:
      conn.execute(
        "INSERT INTO jobs (path, config, args, status) VALUES (?, ?, ?, ?)",
        ("/m/old.mkv", "/cfg.yml", '["--profile", "hq"]', "failed"),
      )
      job_id = conn.execute("SELECT id FROM jobs WHERE path = ?", ("/m/old.mkv",)).fetchone()["id"]
    # Wipe the column so we can prove requeue heals it.
    with db._conn() as conn:
      conn.execute("UPDATE jobs SET request_profile = NULL WHERE id = ?", (job_id,))
    assert db.requeue_job(job_id) is True
    row = db.get_job(job_id)
    assert row["request_profile"] == "hq"
    assert row["status"] == "pending"
    db.close()

  def test_fail_job_retry_branch_backfills_request_profile(self, tmp_path):
    """The retry path inside fail_job also leaves the row pending; the
    cap depends on request_profile being populated before the next claim."""
    db = _db(tmp_path)
    job_id = db.add_job("/m/retry.mkv", "/cfg.yml", ["--profile", "hq"], max_retries=2)
    # Clear request_profile to simulate the legacy state.
    with db._conn() as conn:
      conn.execute("UPDATE jobs SET request_profile = NULL WHERE id = ?", (job_id,))
      conn.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job_id,))
    db.fail_job(job_id, "transient")
    row = db.get_job(job_id)
    assert row["status"] == "pending"
    assert row["request_profile"] == "hq"
    db.close()

  def test_requeue_failed_jobs_bulk_backfills(self, tmp_path):
    db = _db(tmp_path)
    with db._conn() as conn:
      for path in ("/m/a.mkv", "/m/b.mkv"):
        conn.execute(
          "INSERT INTO jobs (path, config, args, status, request_profile) VALUES (?, ?, ?, ?, ?)",
          (path, "/cfg.yml", '["--profile", "hq"]', "failed", None),
        )
    assert db.requeue_failed_jobs() == 2
    rows = db.get_pending_jobs()
    assert all(r["request_profile"] == "hq" for r in rows)
    db.close()

  def test_budget_blocks_second_claim_when_cost_exhausts(self, tmp_path):
    """One hq costs 6; budget 6 → second hq blocked (budget over), and
    so is any other profile because its cost would also push over."""
    db = _db(tmp_path)
    a = db.add_job("/m/hq-a.mkv", "/cfg.yml", ["--profile", "hq"], request_profile="hq")
    db.add_job("/m/hq-b.mkv", "/cfg.yml", ["--profile", "hq"], request_profile="hq")
    db.add_job("/m/rq.mkv", "/cfg.yml", ["--profile", "rq"], request_profile="rq")
    costs = {"hq": 6, "rq": 2, "lq": 1}
    budget = 6
    first = db.claim_next_job(worker_id=1, node_id="n", profile_costs=costs, concurrency_budget=budget)
    assert first["id"] == a
    second = db.claim_next_job(worker_id=2, node_id="n", profile_costs=costs, concurrency_budget=budget)
    assert second is None
    db.close()

  def test_budget_allows_mixed_within_ceiling(self, tmp_path):
    """1 rq (cost 2) leaves 4 of a 6-budget — 4 lq (cost 1 each) all fit."""
    db = _db(tmp_path)
    rq = db.add_job("/m/rq.mkv", "/cfg.yml", ["--profile", "rq"], request_profile="rq")
    lqs = [db.add_job(f"/m/lq-{i}.mkv", "/cfg.yml", ["--profile", "lq"], request_profile="lq") for i in range(5)]
    costs = {"hq": 6, "rq": 2, "lq": 1}
    budget = 6
    claimed = []
    for w in range(1, 6):
      job = db.claim_next_job(worker_id=w, node_id="n", profile_costs=costs, concurrency_budget=budget)
      if job is None:
        break
      claimed.append(job["id"])
    assert claimed[0] == rq  # rq is queued first
    # 5 claims fit: rq(2) + 4*lq(1) = 6. 6th lq blocked.
    assert len(claimed) == 5
    assert lqs[4] not in claimed
    db.close()

  def test_budget_default_unset_is_byte_identical(self, tmp_path):
    """With no profile_costs / budget passed, two hq jobs both claim
    (matches today's pre-budget behaviour)."""
    db = _db(tmp_path)
    a = db.add_job("/m/a.mkv", "/cfg.yml", ["--profile", "hq"], request_profile="hq")
    b = db.add_job("/m/b.mkv", "/cfg.yml", ["--profile", "hq"], request_profile="hq")
    assert db.claim_next_job(worker_id=1, node_id="n")["id"] == a
    assert db.claim_next_job(worker_id=2, node_id="n")["id"] == b
    db.close()

  def test_budget_counts_legacy_null_request_profile_via_args(self, tmp_path):
    """A running job with request_profile NULL but args=['--profile','hq']
    still counts toward the cost sum — same heuristic as the cap path."""
    from resources.daemon.db import _budget_exhausted_profiles

    db = _db(tmp_path)
    with db._conn() as conn:
      conn.execute(
        "INSERT INTO jobs (path, config, args, status, worker_id) VALUES (?, ?, ?, ?, ?)",
        ("/m/legacy-hq.mkv", "/cfg.yml", '["--profile", "hq"]', "running", 1),
      )
    costs = {"hq": 6, "rq": 2, "lq": 1}
    with db._conn() as conn:
      over = _budget_exhausted_profiles(conn, costs, 6, is_sqlite=True)
    # 6 already running → every profile (cost ≥ 1) exceeds remaining 0.
    assert over == {"hq", "rq", "lq"}
    db.close()

  def test_budget_zero_disables_gating(self, tmp_path):
    """budget=None / 0 must be a no-op (returns empty set)."""
    from resources.daemon.db import _budget_exhausted_profiles

    db = _db(tmp_path)
    with db._conn() as conn:
      assert _budget_exhausted_profiles(conn, {"hq": 6}, 0, is_sqlite=True) == set()
      assert _budget_exhausted_profiles(conn, {"hq": 6}, None, is_sqlite=True) == set()
      assert _budget_exhausted_profiles(conn, {}, 6, is_sqlite=True) == set()
    db.close()

  def test_cap_and_budget_compose_tightest_wins(self, tmp_path):
    """hq.max-concurrent=1 fires even when the budget would still allow
    another hq — both gates apply, the tightest wins."""
    db = _db(tmp_path)
    a = db.add_job("/m/a.mkv", "/cfg.yml", ["--profile", "hq"], request_profile="hq")
    db.add_job("/m/b.mkv", "/cfg.yml", ["--profile", "hq"], request_profile="hq")
    # Budget allows 2 hq (cost 6 each, budget 12). But cap is 1.
    caps = {"hq": 1}
    costs = {"hq": 6}
    first = db.claim_next_job(worker_id=1, node_id="n", profile_caps=caps, profile_costs=costs, concurrency_budget=12)
    assert first["id"] == a
    second = db.claim_next_job(worker_id=2, node_id="n", profile_caps=caps, profile_costs=costs, concurrency_budget=12)
    assert second is None  # max-concurrent fires before budget would
    db.close()

  def test_get_jobs_filter_by_profile(self, tmp_path):
    db = _db(tmp_path)
    db.add_job("/m/a.mkv", "/cfg.yml", ["--profile", "hq"], request_profile="hq")
    db.add_job("/m/b.mkv", "/cfg.yml", ["--profile", "rq"], request_profile="rq")
    db.add_job("/m/c.mkv", "/cfg.yml", ["--profile", "lq"], request_profile="lq")
    hq = db.get_jobs(profile="hq")
    rq_via_alias = db.get_jobs(profile="rq")
    assert [j["path"] for j in hq] == ["/m/a.mkv"]
    assert [j["path"] for j in rq_via_alias] == ["/m/b.mkv"]
    db.close()

  def test_get_jobs_sort_by_profile_groups_alphabetically(self, tmp_path):
    db = _db(tmp_path)
    # Insert in mixed order; expect ascending profile then created_at asc.
    db.add_job("/m/r2.mkv", "/cfg.yml", [], request_profile="rq")
    db.add_job("/m/h1.mkv", "/cfg.yml", [], request_profile="hq")
    db.add_job("/m/l1.mkv", "/cfg.yml", [], request_profile="lq")
    db.add_job("/m/r1.mkv", "/cfg.yml", [], request_profile="rq")
    db.add_job("/m/null.mkv", "/cfg.yml", [], request_profile=None)
    sorted_jobs = db.get_jobs(sort="profile")
    profiles = [j["request_profile"] for j in sorted_jobs]
    # Non-null first (hq, lq, rq), NULL last.
    assert profiles == ["hq", "lq", "rq", "rq", None]
    db.close()

  def test_get_jobs_sort_unknown_falls_back_to_default(self, tmp_path):
    db = _db(tmp_path)
    db.add_job("/m/a.mkv", "/cfg.yml", [])
    db.add_job("/m/b.mkv", "/cfg.yml", [])
    typo = db.get_jobs(sort="newest")  # not in whitelist
    # Default behaviour = ORDER BY created_at DESC; b was inserted second.
    assert typo[0]["path"] == "/m/b.mkv"
    db.close()

  def test_priority_weight_zero_identity(self, tmp_path):
    """No non-zero weights → ORDER BY is the historical
    (priority DESC, created_at ASC); claim order is insertion order
    for default-priority rows."""
    db = _db(tmp_path)
    a = db.add_job("/m/a.mkv", "/cfg.yml", [], request_profile="hq")
    b = db.add_job("/m/b.mkv", "/cfg.yml", [], request_profile="rq")
    weights = {"hq": 0, "rq": 0, "lq": 0}
    first = db.claim_next_job(worker_id=1, node_id="n", profile_weights=weights)
    second = db.claim_next_job(worker_id=2, node_id="n", profile_weights=weights)
    assert [first["id"], second["id"]] == [a, b]
    db.close()

  def test_priority_weight_positive_pulls_profile_forward(self, tmp_path):
    """lq.weight=+5 with all rows at priority=0 → lq claims first."""
    db = _db(tmp_path)
    hq = db.add_job("/m/h.mkv", "/cfg.yml", [], request_profile="hq")
    rq = db.add_job("/m/r.mkv", "/cfg.yml", [], request_profile="rq")
    lq = db.add_job("/m/l.mkv", "/cfg.yml", [], request_profile="lq")
    weights = {"hq": -10, "rq": 0, "lq": 5}
    order = []
    for w in range(1, 4):
      job = db.claim_next_job(worker_id=w, node_id="n", profile_weights=weights)
      order.append(job["id"])
    assert order == [lq, rq, hq]
    db.close()

  def test_priority_weight_negative_pushes_profile_back(self, tmp_path):
    """hq.weight=-10 with other profiles unweighted → hq claims last."""
    db = _db(tmp_path)
    h = db.add_job("/m/h.mkv", "/cfg.yml", [], request_profile="hq")
    r = db.add_job("/m/r.mkv", "/cfg.yml", [], request_profile="rq")
    weights = {"hq": -10}
    first = db.claim_next_job(worker_id=1, node_id="n", profile_weights=weights)
    second = db.claim_next_job(worker_id=2, node_id="n", profile_weights=weights)
    assert first["id"] == r
    assert second["id"] == h
    db.close()

  def test_row_priority_overrides_profile_weight(self, tmp_path):
    """A row-priority bump beats a negative profile weight when the
    delta exceeds the weight magnitude."""
    db = _db(tmp_path)
    h = db.add_job("/m/h.mkv", "/cfg.yml", [], request_profile="hq")
    db.add_job("/m/l.mkv", "/cfg.yml", [], request_profile="lq")
    # Bump the hq row priority to +20 — effective hq = 20 + (-10) = 10
    # vs effective lq = 0 + 5 = 5. hq should claim first.
    with db._conn() as conn:
      conn.execute("UPDATE jobs SET priority = ? WHERE id = ?", (20, h))
    weights = {"hq": -10, "lq": 5}
    first = db.claim_next_job(worker_id=1, node_id="n", profile_weights=weights)
    assert first["id"] == h
    db.close()

  def test_priority_weight_legacy_null_profile_treated_as_zero(self, tmp_path):
    """Rows with request_profile=NULL get the CASE ... ELSE 0 path —
    they sort by their bare row priority, unaffected by other
    profiles' weights."""
    db = _db(tmp_path)
    legacy = db.add_job("/m/legacy.mkv", "/cfg.yml", [])  # NULL request_profile
    weighted = db.add_job("/m/h.mkv", "/cfg.yml", [], request_profile="hq")
    weights = {"hq": -10}
    # legacy (effective 0) > hq (effective -10), so legacy claims first.
    first = db.claim_next_job(worker_id=1, node_id="n", profile_weights=weights)
    second = db.claim_next_job(worker_id=2, node_id="n", profile_weights=weights)
    assert first["id"] == legacy
    assert second["id"] == weighted
    db.close()


class TestJobTelemetryPersistence:
  _TEL = {
    "source_video_codec": "hevc",
    "source_video_width": 3840,
    "source_video_height": 2160,
    "source_audio_codec": "eac3",
    "source_audio_channels": 6,
    "source_hdr": "hdr10",
    "dest_video_codec": "h264",
    "dest_video_width": 1920,
    "dest_video_height": 1080,
    "dest_audio_codec": "aac",
    "dest_audio_channels": 2,
    "dest_hdr": "sdr",
    "not_a_column": "ignored",
  }

  def test_complete_job_writes_every_telemetry_column(self, tmp_path):
    db = _db(tmp_path)
    jid = db.add_job("/m/a.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="n")
    assert db.complete_job(jid, 10, 5, 90.0, "qsv", "h265qsv", node_id="n", telemetry=self._TEL)
    row = db.get_job(jid)
    for col, val in self._TEL.items():
      if col != "not_a_column":
        assert row[col] == val
    assert row["encoder_backend"] == "qsv"
    assert row["encoder_name"] == "h265qsv"
    assert row["source_duration_seconds"] == 90.0
    db.close()

  def test_complete_job_without_telemetry_leaves_columns_null(self, tmp_path):
    db = _db(tmp_path)
    jid = db.add_job("/m/a.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="n")
    db.complete_job(jid, 10, 5)
    assert db.get_job(jid)["source_video_codec"] is None
    db.close()

  def test_fail_job_records_source_telemetry_on_terminal_failure_and_requeue(self, tmp_path):
    db = _db(tmp_path)
    jid = db.add_job("/m/a.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="n")
    with db._conn() as conn:
      conn.execute("UPDATE jobs SET max_retries = 0 WHERE id = ?", (jid,))
    assert db.fail_job(jid, "boom", node_id="n", telemetry=self._TEL, source_duration_seconds=90.0)
    row = db.get_job(jid)
    assert row["status"] == STATUS_FAILED
    assert row["source_video_codec"] == "hevc"
    assert row["source_hdr"] == "hdr10"
    assert row["source_duration_seconds"] == 90.0

    jid2 = db.add_job("/m/b.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="n")
    with db._conn() as conn:
      conn.execute("UPDATE jobs SET max_retries = 2 WHERE id = ?", (jid2,))
    assert db.fail_job(jid2, "boom", node_id="n", telemetry={"source_video_codec": "av1"})
    row2 = db.get_job(jid2)
    assert row2["status"] == STATUS_PENDING
    assert row2["source_video_codec"] == "av1"
    db.close()


class TestJobDedupe:
  def test_equivalent_paths_are_duplicates(self, tmp_path):
    db = _db(tmp_path)
    assert db.add_job("/mnt/Media/show/ep1.mkv", "/c.yml") == 1
    assert db.add_job("/mnt/Media//show/./ep1.mkv", "/c.yml") is None
    assert db.add_job("/mnt/Media/show/../show/ep1.mkv", "/c.yml") is None
    assert db.find_active_job("/mnt/Media//show/ep1.mkv")["id"] == 1
    assert db.get_job(1)["path"] == "/mnt/Media/show/ep1.mkv"
    db.close()

  def test_recently_completed_path_is_skipped_within_window(self, tmp_path):
    db = _db(tmp_path)
    job_id = db.add_job("/m/a.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="n")
    db.complete_job(job_id, input_size=1, output_size=1)
    assert db.add_job("/m/a.mkv", "/c.yml", dedupe_window_seconds=3600) is None
    assert db.add_job("/m//a.mkv", "/c.yml", dedupe_window_seconds=3600) is None
    db.close()

  def test_find_recent_completed_job(self, tmp_path):
    db = _db(tmp_path)
    job_id = db.add_job("/m/a.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="n")
    db.complete_job(job_id, input_size=1, output_size=1)
    assert db.find_recent_completed_job("/m//a.mkv", "convert", 3600)["id"] == job_id
    assert db.find_recent_completed_job("/m/a.mkv", "preview", 3600) is None
    assert db.find_recent_completed_job("/m/a.mkv", "convert", 0) is None
    db.close()

  def test_window_zero_disables_recent_completion_skip(self, tmp_path):
    db = _db(tmp_path)
    job_id = db.add_job("/m/a.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="n")
    db.complete_job(job_id, input_size=1, output_size=1)
    assert db.add_job("/m/a.mkv", "/c.yml", dedupe_window_seconds=0) is not None
    db.close()

  def test_completion_older_than_window_is_requeued(self, tmp_path):
    db = _db(tmp_path)
    job_id = db.add_job("/m/a.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="n")
    db.complete_job(job_id, input_size=1, output_size=1)
    with db._conn() as conn:
      conn.execute("UPDATE jobs SET completed_at = '2020-01-01T00:00:00+00:00' WHERE id = ?", (job_id,))
    assert db.add_job("/m/a.mkv", "/c.yml", dedupe_window_seconds=3600) is not None
    db.close()

  def test_failed_job_does_not_block_and_kind_is_separate(self, tmp_path):
    db = _db(tmp_path)
    job_id = db.add_job("/m/a.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="n")
    db.fail_job(job_id, "boom")
    assert db.add_job("/m/a.mkv", "/c.yml", dedupe_window_seconds=3600) is not None
    done = db.add_job("/m/b.mkv", "/c.yml")
    db.claim_next_job(worker_id=2, node_id="n")
    db.complete_job(done, input_size=1, output_size=1)
    assert db.add_job("/m/b.mkv", "/c.yml", kind="preview", dedupe_window_seconds=3600) is not None
    db.close()


class TestSQLiteStartupRequeue:
  def test_startup_requeues_running_rows_of_any_node_id(self, tmp_path):
    """A node id that was not persisted changes on restart; its old running rows must still be requeued."""
    db = _db(tmp_path)
    old = db.add_job("/m/old.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="previous-run-node")
    assert db.get_job(old)["status"] == STATUS_RUNNING
    db.close()

    db = _db(tmp_path)
    row = db.get_job(old)
    assert row["status"] == STATUS_PENDING
    assert row["node_id"] is None and row["worker_id"] is None and row["started_at"] is None
    # The path is free for dedupe again: no running duplicate blocks it.
    assert db.find_active_job("/m/old.mkv")["id"] == old
    db.close()

  def test_mark_node_offline_still_requeues_only_that_node(self, tmp_path):
    db = _db(tmp_path)
    a = db.add_job("/m/a.mkv", "/c.yml")
    db.claim_next_job(worker_id=1, node_id="node-a")
    b = db.add_job("/m/b.mkv", "/c.yml")
    db.claim_next_job(worker_id=2, node_id="node-b")
    assert db._requeue_running_jobs_for_node("node-a") == 1
    assert db.get_job(a)["status"] == STATUS_PENDING
    assert db.get_job(b)["status"] == STATUS_RUNNING
    db.close()


class TestSQLiteLargeInLists:
  """Large path/id lists are chunked under SQLite's bound-variable limit."""

  def _limited_db(self, tmp_path):
    db = _db(tmp_path)
    # Older SQLite builds cap bound variables at 999; force that here so the
    # test does not depend on the local build's (often much higher) limit.
    db._conn_obj.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
    return db

  def test_filter_unscanned_with_5000_paths(self, tmp_path):
    db = self._limited_db(tmp_path)
    paths = ["/m/file-%05d.mkv" % i for i in range(5000)]
    scanned = paths[::3]  # spread across every chunk boundary
    db.record_scanned(scanned)
    result = db.filter_unscanned(paths)
    assert result == [p for p in paths if p not in set(scanned)]
    db.close()

  def test_delete_jobs_with_many_ids(self, tmp_path):
    db = self._limited_db(tmp_path)
    ids = [db.add_job("/m/job-%05d.mkv" % i, "/c.yml") for i in range(1200)]
    keep = ids[-1]
    missing = [10_000_000 + i for i in range(1000)]
    deleted = db.delete_jobs(ids[:-1] + missing)
    assert sorted(deleted) == sorted(ids[:-1])
    assert db.get_job(keep) is not None
    assert db.get_job(ids[0]) is None
    db.close()


class TestSQLitePathStatusIndex:
  def test_existing_database_gains_path_status_index(self, tmp_path):
    db_path = tmp_path / "sma-ng.db"
    raw = sqlite3.connect(str(db_path))
    raw.execute(
      "CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, "
      "config TEXT NOT NULL, args TEXT, status TEXT, worker_id INTEGER, node_id TEXT, "
      "error TEXT, created_at TEXT, started_at TEXT, completed_at TEXT)"
    )
    raw.execute("INSERT INTO jobs (path, config, status) VALUES ('/m/a.mkv', '/c.yml', 'pending')")
    raw.commit()
    raw.close()

    db = SQLiteJobDatabase(f"sqlite:///{db_path}")
    with db._conn() as conn:
      indexes = {row["name"] for row in conn.execute("PRAGMA index_list(jobs)").fetchall()}
      assert "idx_jobs_path_status" in indexes
      cols = [row["name"] for row in conn.execute("PRAGMA index_info(idx_jobs_path_status)").fetchall()]
      assert cols == ["path", "status"]
      plan_sql = "EXPLAIN QUERY PLAN SELECT id FROM jobs WHERE path = ? AND status IN ('pending', 'running')"
      plan = " ".join(str(tuple(r)) for r in conn.execute(plan_sql, ("/m/a.mkv",)).fetchall())
      assert "idx_jobs_path_status" in plan
    # The pre-existing row is still found through the dedupe lookup.
    assert db.find_active_job("/m/a.mkv") is not None
    db.close()
