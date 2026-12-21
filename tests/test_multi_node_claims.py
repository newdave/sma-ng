"""Per-node budget and per-node profile cap across a shared job queue (SMANG-138).

PostgreSQL cases skip without TEST_DB_URL. Claims from the two nodes are interleaved: a node that is running
a job leaves a pending job that an idle, claiming peer could take.
"""

import json
import logging
import os
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
import yaml

from resources.daemon.constants import STATUS_RUNNING
from resources.daemon.db import HANDOVER_REASON, SQLiteJobDatabase, _budget_exhausted_profiles, _profiles_at_node_cap
from resources.daemon.threads import HeartbeatThread

from .conftest import reset_pg_database

_STARTED_AT = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def pg():
  """An open PostgreSQLJobDatabase with a pool big enough for the threaded claims."""
  db_url = os.environ.get("TEST_DB_URL")
  if not db_url:
    pytest.skip("TEST_DB_URL not set")
  reset_pg_database(db_url)
  from daemon import PostgreSQLJobDatabase

  db = PostgreSQLJobDatabase(db_url, workers=8)
  yield db
  db.close()


def _register(db, node_id, workers=3, **heartbeat_kwargs):
  db.heartbeat(node_id, "localhost", workers, _STARTED_AT, **heartbeat_kwargs)
  db.set_node_approval(node_id, True)


def _add(db, n, profile):
  return [db.add_job("/m/%s-%d.mkv" % (profile, i), "/c.yml", ["--profile", profile], request_profile=profile) for i in range(n)]


def _claim(db, worker, node, **kwargs):
  return db.claim_next_job(worker_id=worker, node_id=node, **kwargs)


def _interleave(db, nodes, rounds, **kwargs):
  """Claim once per node per round; return the claimed jobs per node."""
  claimed = {n: [] for n in nodes}
  worker = 0
  for _ in range(rounds):
    for n in nodes:
      worker += 1
      job = _claim(db, worker, n, **kwargs)
      if job:
        claimed[n].append(job)
  return claimed


class TestPostgresTwoNodes:
  def test_budget_is_per_node_not_cluster_wide(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    _add(pg, 8, "lq")
    claimed = _interleave(pg, ["node-a", "node-b"], 4, profile_costs={"lq": 1}, concurrency_budget=3)
    assert len(claimed["node-a"]) == 3 and len(claimed["node-b"]) == 3
    assert all(j["status"] == STATUS_RUNNING for j in claimed["node-a"] + claimed["node-b"])

  def test_cost_equal_to_budget_runs_one_job_on_each_node(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    _add(pg, 4, "hq")
    claimed = _interleave(pg, ["node-a", "node-b"], 2, profile_costs={"hq": 6}, concurrency_budget=6)
    assert len(claimed["node-a"]) == 1 and len(claimed["node-b"]) == 1

  def test_per_node_cap_allows_one_job_per_node(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    _add(pg, 4, "hq")
    claimed = _interleave(pg, ["node-a", "node-b"], 2, profile_node_caps={"hq": 1})
    assert len(claimed["node-a"]) == 1 and len(claimed["node-b"]) == 1

  def test_cluster_cap_still_allows_one_job_across_the_cluster(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    _add(pg, 4, "hq")
    claimed = _interleave(pg, ["node-a", "node-b"], 2, profile_caps={"hq": 1})
    assert len(claimed["node-a"]) + len(claimed["node-b"]) == 1

  def test_cluster_cap_binds_tighter_than_a_per_node_cap(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    _add(pg, 4, "hq")
    claimed = _interleave(pg, ["node-a", "node-b"], 2, profile_caps={"hq": 1}, profile_node_caps={"hq": 1})
    assert len(claimed["node-a"]) + len(claimed["node-b"]) == 1

  def test_per_node_cap_leaves_other_profiles_claimable(self, pg):
    _register(pg, "node-a", workers=1)
    _add(pg, 2, "hq")
    _add(pg, 1, "lq")
    first = _claim(pg, 1, "node-a", profile_node_caps={"hq": 1})
    assert first["request_profile"] == "hq"
    # An idle peer would block node-a, so the second claim runs with no peer registered.
    second = _claim(pg, 2, "node-a", profile_node_caps={"hq": 1})
    assert second["request_profile"] == "lq"

  def test_a_running_job_with_no_node_counts_against_every_node(self, pg):
    jid = _add(pg, 1, "lq")[0]
    with pg._conn() as conn, conn.cursor() as cur:
      cur.execute("UPDATE jobs SET status = 'running', node_id = NULL WHERE id = %s", (jid,))
      assert _budget_exhausted_profiles(conn, {"lq": 1}, 1, is_sqlite=False, node_id="node-a") == {"lq"}


class TestPostgresConcurrentClaims:
  def _race(self, db, node, threads, **kwargs):
    barrier = threading.Barrier(threads)
    results = []
    lock = threading.Lock()

    def claimer(worker):
      barrier.wait()
      job = _claim(db, worker, node, **kwargs)
      with lock:
        results.append(job)

    pool = [threading.Thread(target=claimer, args=(w,)) for w in range(1, threads + 1)]
    for t in pool:
      t.start()
    for t in pool:
      t.join(timeout=30)
    assert not any(t.is_alive() for t in pool), "a claiming thread is still running"
    assert len(results) == threads, "a claiming thread raised"
    return [r for r in results if r]

  def test_concurrent_claims_cannot_exceed_the_node_budget(self, pg):
    _register(pg, "node-a", workers=8)
    _add(pg, 8, "lq")
    claimed = self._race(pg, "node-a", 8, profile_costs={"lq": 1}, concurrency_budget=3)
    assert len(claimed) == 3

  def test_concurrent_claims_cannot_exceed_the_per_node_cap(self, pg):
    _register(pg, "node-a", workers=8)
    _add(pg, 8, "hq")
    claimed = self._race(pg, "node-a", 8, profile_node_caps={"hq": 2})
    assert len(claimed) == 2


class TestPostgresAdvisoryLock:
  def test_claim_with_only_node_caps_waits_for_the_advisory_lock(self, pg):
    import psycopg

    from resources.daemon.db import _CAP_ADVISORY_LOCK_KEY

    _register(pg, "node-a")
    _add(pg, 1, "hq")
    result = []
    holder = psycopg.connect(os.environ["TEST_DB_URL"])
    try:
      with holder.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (_CAP_ADVISORY_LOCK_KEY,))
      claimer = threading.Thread(target=lambda: result.append(_claim(pg, 1, "node-a", profile_node_caps={"hq": 1})))
      claimer.start()
      claimer.join(timeout=1.5)
      assert claimer.is_alive() and not result, "claim did not wait for the advisory lock"
      holder.rollback()  # releases the transaction-scoped lock
      claimer.join(timeout=10)
      assert not claimer.is_alive()
    finally:
      holder.close()
    assert result and result[0]["request_profile"] == "hq"


class TestSQLite:
  @pytest.fixture
  def db(self, tmp_path):
    db = SQLiteJobDatabase("sqlite:///%s" % (tmp_path / "x.db"))
    yield db
    db.close()

  def test_budget_counts_only_the_claiming_node(self, db):
    _add(db, 4, "lq")
    claimed = _interleave(db, ["n1", "n2"], 2, profile_costs={"lq": 1}, concurrency_budget=2)
    assert len(claimed["n1"]) == 2 and len(claimed["n2"]) == 2

  def test_single_node_budget_is_unchanged(self, db):
    _add(db, 4, "lq")
    claimed = _interleave(db, ["n1"], 4, profile_costs={"lq": 1}, concurrency_budget=3)
    assert len(claimed["n1"]) == 3

  def test_per_node_cap_counts_only_the_claiming_node(self, db):
    _add(db, 4, "hq")
    claimed = _interleave(db, ["n1", "n2"], 2, profile_node_caps={"hq": 1})
    assert len(claimed["n1"]) == 1 and len(claimed["n2"]) == 1

  def test_a_running_job_with_no_node_counts_for_every_node(self, db):
    with db._conn() as conn:
      conn.execute(
        "INSERT INTO jobs (path, config, args, status, worker_id) VALUES (?, ?, ?, ?, ?)",
        ("/m/legacy.mkv", "/c.yml", '["--profile", "hq"]', "running", 1),
      )
      assert _budget_exhausted_profiles(conn, {"hq": 6, "lq": 1}, 6, is_sqlite=True, node_id="n1") == {"hq", "lq"}
      assert _profiles_at_node_cap(conn, {"hq": 1}, "n1", is_sqlite=True) == {"hq"}

  def test_no_node_id_counts_every_running_job(self, db):
    _add(db, 2, "lq")
    _claim(db, 1, "n1")
    with db._conn() as conn:
      assert _budget_exhausted_profiles(conn, {"lq": 1}, 1, is_sqlite=True) == {"lq"}


class TestWiring:
  def test_config_exposes_profile_node_caps_apart_from_cluster_caps(self, tmp_path):
    from resources.daemon.config import PathConfigManager

    cfg = tmp_path / "sma-ng.yml"
    cfg.write_text(
      yaml.safe_dump(
        {
          "profiles": {
            "hq": {"max-concurrent": 1, "max-concurrent-per-node": 2},
            "rq": {"max-concurrent-per-node": 3},
            "lq": {"max-concurrent-per-node": 0},
            "plain": {},
          }
        }
      )
    )
    pcm = PathConfigManager(str(cfg))
    assert pcm.profile_concurrency_caps() == {"hq": 1}
    assert pcm.profile_node_concurrency_caps() == {"hq": 2, "rq": 3}

  def test_worker_passes_profile_node_caps_to_the_claim(self):
    from .test_worker import _make_worker

    db = mock.MagicMock()
    worker = _make_worker(job_db=db)
    worker.path_config_manager.profile_concurrency_caps.return_value = {"hq": 1}
    worker.path_config_manager.profile_node_concurrency_caps.return_value = {"rq": 2}
    db.claim_next_job.side_effect = lambda *a, **k: setattr(worker, "running", False)
    worker.job_event.set()
    worker.run()
    kwargs = db.claim_next_job.call_args.kwargs
    assert kwargs["profile_caps"] == {"hq": 1} and kwargs["profile_node_caps"] == {"rq": 2}

  def test_advisory_lock_is_taken_when_only_node_caps_are_set(self):
    from .test_daemon import _make_db_with_mock_pool

    cur = mock.MagicMock()
    cur.fetchone.side_effect = [{"my_running": 0, "idle_peers": []}, None]
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.claim_next_job(worker_id=1, node_id="node1", profile_node_caps={"hq": 1})
    statements = [str(c.args[0]) for c in cur.execute.call_args_list]
    lock = next(i for i, sql in enumerate(statements) if "pg_advisory_xact_lock" in sql)
    count = next(i for i, sql in enumerate(statements) if "SELECT request_profile, args FROM jobs" in sql)
    assert lock < count


# ---------------------------------------------------------------------------
# Hand a job to another node when its file is not visible here (SMANG-139)
# ---------------------------------------------------------------------------


def _row(db, job_id):
  return db.get_job(job_id)


def _mark_unavailable(db, job_id, *nodes):
  with db._conn() as conn, conn.cursor() as cur:
    cur.execute("UPDATE jobs SET unavailable_nodes = %s WHERE id = %s", (list(nodes), job_id))


def _set_node(db, node_id, **columns):
  if not columns:
    return
  assignments = ", ".join("%s = %%s" % c for c in columns)
  with db._conn() as conn, conn.cursor() as cur:
    cur.execute("UPDATE cluster_nodes SET " + assignments + " WHERE node_id = %s", (*columns.values(), node_id))


_GONE = 16 * 60  # seconds: past the 15 minutes a job waits for a node that stopped reporting


def _run_on(db, node_id, worker_no, visible, **claim_kwargs):
  """Claim a job as *node_id* and run the real worker with the file visible (or not) on that node."""
  from .test_worker import _make_worker

  job = _claim(db, worker_no, node_id, **claim_kwargs)
  assert job is not None, "%s claimed nothing" % node_id
  worker = _make_worker(job_db=db)
  worker.node_id = node_id
  worker._run_conversion = mock.MagicMock(return_value=(True, None, None))
  real_exists = os.path.exists
  with mock.patch("resources.daemon.worker.os.path.exists", side_effect=lambda p: visible if p == job["path"] else real_exists(p)):
    worker.process_job(job)
  return job, worker


class TestPostgresHandover:
  def test_a_file_only_node_b_sees_ends_up_on_b_and_is_not_failed_by_a(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    jid = _add(pg, 1, "lq")[0]
    _run_on(pg, "node-a", 1, visible=False)
    row = _row(pg, jid)
    assert row["status"] == "pending" and row["node_id"] is None and row["claim_token"] is None
    assert row["unavailable_nodes"] == ["node-a"]
    assert _claim(pg, 2, "node-a") is None, "A must not take back a job B can still run"
    _run_on(pg, "node-b", 3, visible=True)
    row = _row(pg, jid)
    assert row["status"] == "completed" and row["node_id"] == "node-b"
    assert row["error"] is None

  def test_the_handover_note_is_cleared_when_another_node_claims_the_job(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    jid = _add(pg, 1, "lq")[0]
    _run_on(pg, "node-a", 1, visible=False)
    assert _row(pg, jid)["error"] == HANDOVER_REASON
    claimed = _claim(pg, 2, "node-b")
    assert claimed["error"] is None and _row(pg, jid)["error"] is None
    assert _row(pg, jid)["status"] == "running"

  @pytest.mark.parametrize("text", ["Interrupted by SIGTERM (exit code -15); requeued", "Disk pressure"])
  def test_a_claim_keeps_every_other_error_text(self, pg, text):
    _register(pg, "node-a")
    jid = _add(pg, 1, "lq")[0]
    with pg._conn() as conn, conn.cursor() as cur:
      cur.execute("UPDATE jobs SET error = %s WHERE id = %s", (text, jid))
    assert _claim(pg, 1, "node-a")["error"] == text and _row(pg, jid)["error"] == text

  def test_a_node_is_not_listed_twice_when_it_hands_the_job_over_again(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    jid = _add(pg, 1, "lq")[0]
    _mark_unavailable(pg, jid, "node-a")
    _unseen_for(pg, "node-b", _GONE)
    job = _claim(pg, 1, "node-a")
    assert job["id"] == jid
    _register(pg, "node-b")
    assert pg.hand_over_job(jid, "node-a", node_id="node-a", claim_token=job["claim_token"]) == "handed_over"
    assert _row(pg, jid)["unavailable_nodes"] == ["node-a"]

  def test_a_handover_does_not_use_a_retry(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    jid = pg.add_job("/m/x.mkv", "/c.yml", [], max_retries=3, request_profile="lq")
    with pg._conn() as conn, conn.cursor() as cur:
      cur.execute("UPDATE jobs SET retry_count = 2 WHERE id = %s", (jid,))
    created = _row(pg, jid)["created_at"]
    _run_on(pg, "node-a", 1, visible=False)
    row = _row(pg, jid)
    assert row["retry_count"] == 2 and row["max_retries"] == 3 and row["created_at"] == created

  def test_a_file_missing_on_every_node_fails_once_without_looping(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    jid = _add(pg, 1, "lq")[0]
    _run_on(pg, "node-a", 1, visible=False)
    _run_on(pg, "node-b", 2, visible=False)
    row = _row(pg, jid)
    assert row["status"] == "failed" and row["error"] == "Path does not exist"
    assert row["unavailable_nodes"] == ["node-a"], "the node that fails the job writes nothing but the failure"
    assert _claim(pg, 3, "node-a") is None and _claim(pg, 4, "node-b") is None

  def test_three_nodes_each_try_the_job_once_before_it_fails(self, pg):
    for n in ("node-a", "node-b", "node-c"):
      _register(pg, n)
    jid = _add(pg, 1, "lq")[0]
    for i, n in enumerate(("node-a", "node-b", "node-c"), start=1):
      _run_on(pg, n, i, visible=False)
    row = _row(pg, jid)
    assert row["status"] == "failed" and row["error"] == "Path does not exist"
    assert row["unavailable_nodes"] == ["node-a", "node-b"]

  def test_a_single_node_fails_a_missing_file_at_once(self, pg):
    _register(pg, "node-a")
    jid = _add(pg, 1, "lq")[0]
    _run_on(pg, "node-a", 1, visible=False)
    row = _row(pg, jid)
    assert row["status"] == "failed" and row["error"] == "Path does not exist"
    assert row["unavailable_nodes"] is None

  def test_a_peer_gone_for_good_after_the_handover_lets_a_fail_the_job(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    jid = _add(pg, 1, "lq")[0]
    _run_on(pg, "node-a", 1, visible=False)
    pg.mark_node_offline("node-b")
    assert _claim(pg, 2, "node-a") is None
    _unseen_for(pg, "node-b", _GONE)
    _run_on(pg, "node-a", 3, visible=False)
    row = _row(pg, jid)
    assert row["status"] == "failed" and row["error"] == "Path does not exist"

  def test_a_peer_gone_for_good_after_the_handover_lets_a_run_a_file_that_appeared(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    jid = _add(pg, 1, "lq")[0]
    _run_on(pg, "node-a", 1, visible=False)
    _unseen_for(pg, "node-b", _GONE)
    _run_on(pg, "node-a", 2, visible=True)
    assert _row(pg, jid)["status"] == "completed"

  def test_the_handover_is_refused_when_the_guard_is_lost(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    jid = _add(pg, 1, "lq")[0]
    job = _claim(pg, 1, "node-a")
    assert pg.hand_over_job(jid, "node-a", node_id="node-a", claim_token="not-the-token") == "lost"
    assert pg.hand_over_job(jid, "node-a", node_id="node-b", claim_token=job["claim_token"]) == "lost"
    row = _row(pg, jid)
    assert row["status"] == "running" and row["node_id"] == "node-a" and row["unavailable_nodes"] is None
    pg.cancel_job(jid)
    assert pg.hand_over_job(jid, "node-a", node_id="node-a", claim_token=job["claim_token"]) == "lost"
    assert _row(pg, jid)["status"] == "cancelled"

  @pytest.mark.parametrize(
    "peer_change",
    [{"approval_status": "pending"}, {"workers": 0}, {"last_seen": datetime(2020, 1, 1, tzinfo=UTC)}, {"missing_roots": ["/m"]}],
    ids=["unapproved", "no-workers", "gone", "root-missing-there-too"],
  )
  def test_a_peer_that_could_not_take_the_job_gets_no_handover(self, pg, peer_change):
    _register(pg, "node-a")
    _register(pg, "node-b")
    _set_node(pg, "node-b", **peer_change)
    jid = _add(pg, 1, "lq")[0]
    job = _claim(pg, 1, "node-a")
    assert pg.hand_over_job(jid, "node-a", node_id="node-a", claim_token=job["claim_token"]) == "no_peer"
    row = _row(pg, jid)
    assert row["status"] == "running" and row["unavailable_nodes"] is None

  @pytest.mark.parametrize("peer_status", ["paused", "draining", "offline"])
  def test_a_paused_draining_or_restarting_peer_still_receives_the_handover(self, pg, peer_status):
    _register(pg, "node-a")
    _register(pg, "node-b")
    _set_node(pg, "node-b", status=peer_status)
    jid = _add(pg, 1, "lq")[0]
    _run_on(pg, "node-a", 1, visible=False)
    row = _row(pg, jid)
    assert row["status"] == "pending" and row["unavailable_nodes"] == ["node-a"]
    assert _claim(pg, 2, "node-a") is None, "the job waits for the peer instead of failing"

  def test_a_peer_that_already_tried_the_job_is_not_eligible(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    jid = _add(pg, 1, "lq")[0]
    _mark_unavailable(pg, jid, "node-b")
    job = _claim(pg, 1, "node-a")
    assert pg.hand_over_job(jid, "node-a", node_id="node-a", claim_token=job["claim_token"]) == "no_peer"

  @pytest.mark.parametrize(
    ("peer_change", "claimable"),
    [
      ({}, False),
      ({"status": "paused"}, False),
      ({"status": "draining"}, False),
      ({"status": "offline"}, False),
      ({"last_seen": datetime(2020, 1, 1, tzinfo=UTC)}, True),
      ({"approval_status": "pending"}, True),
      ({"workers": 0}, True),
    ],
    ids=["online", "paused", "draining", "offline", "gone", "unapproved", "no-workers"],
  )
  def test_a_node_that_tried_the_job_skips_it_only_while_an_eligible_peer_exists(self, pg, peer_change, claimable):
    _register(pg, "node-a")
    _register(pg, "node-b")
    _set_node(pg, "node-b", **peer_change)
    jid = _add(pg, 1, "lq")[0]
    _mark_unavailable(pg, jid, "node-a")
    job = _claim(pg, 1, "node-a")
    assert (job is not None and job["id"] == jid) is claimable

  @pytest.mark.parametrize(
    ("peer_change", "claimable"),
    [({"status": "paused"}, False), ({"status": "draining"}, False), ({"status": "offline"}, False), ({"last_seen": datetime(2020, 1, 1, tzinfo=UTC)}, True)],
    ids=["paused", "draining", "offline", "gone"],
  )
  def test_a_job_under_a_missing_root_waits_for_a_peer_that_has_it(self, pg, peer_change, claimable):
    _register(pg, "node-a", missing_roots=["/media"])
    _register(pg, "node-b", missing_roots=[])
    _set_node(pg, "node-b", **peer_change)
    jid = pg.add_job("/media/tv/a.mkv", "/c.yml", [], request_profile="lq")
    job = _claim(pg, 1, "node-a", missing_roots=["/media"])
    assert (job is not None and job["id"] == jid) is claimable

  def test_a_node_that_tried_the_job_still_claims_other_jobs(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    first, second = _add(pg, 2, "lq")
    _mark_unavailable(pg, first, "node-a")
    assert _claim(pg, 1, "node-a")["id"] == second

  def test_the_job_is_claimable_when_every_eligible_peer_also_tried_it(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    jid = _add(pg, 1, "lq")[0]
    _mark_unavailable(pg, jid, "node-a", "node-b")
    assert _claim(pg, 1, "node-a")["id"] == jid

  def test_all_three_operator_requeues_clear_the_nodes_that_tried_the_job(self, pg):
    ids = _add(pg, 3, "lq")
    for jid in ids:
      _mark_unavailable(pg, jid, "node-a")
      with pg._conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE jobs SET status = 'failed', error = 'Path does not exist' WHERE id = %s", (jid,))
    assert pg.requeue_job(ids[0])
    assert pg.requeue_jobs([ids[1]]) == [ids[1]]
    assert pg.requeue_failed_jobs() == 1
    assert all(_row(pg, jid)["unavailable_nodes"] is None for jid in ids)

  def test_retries_and_recovery_keep_the_nodes_that_tried_the_job(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    ids = _add(pg, 3, "lq")
    for jid in ids:
      _mark_unavailable(pg, jid, "node-b")
    one = _claim(pg, 1, "node-a")
    assert pg.defer_job(one["id"], 0, node_id="node-a", claim_token=one["claim_token"])
    two = _claim(pg, 2, "node-a")
    assert pg.requeue_interrupted_job(two["id"], "interrupted", node_id="node-a", claim_token=two["claim_token"])
    three = _claim(pg, 3, "node-a")
    _set_node(pg, "node-a", last_seen=datetime(2020, 1, 1, tzinfo=UTC))
    assert ("node-a", 1) in pg.recover_stale_nodes(60)
    for jid in (one["id"], two["id"], three["id"]):
      assert _row(pg, jid)["unavailable_nodes"] == ["node-b"]


class TestPostgresMissingRoots:
  def test_a_job_under_a_root_missing_here_goes_to_a_peer_that_has_it(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b", missing_roots=[])
    jid = pg.add_job("/media/tv/a.mkv", "/c.yml", [], request_profile="lq")
    assert _claim(pg, 1, "node-a", missing_roots=["/media"]) is None
    assert _claim(pg, 2, "node-b")["id"] == jid

  def test_a_root_missing_on_every_node_is_claimed_and_failed_as_today(self, pg):
    _register(pg, "node-a", missing_roots=["/media"])
    _register(pg, "node-b", missing_roots=["/media"])
    jid = pg.add_job("/media/tv/a.mkv", "/c.yml", [], request_profile="lq")
    assert _claim(pg, 1, "node-a", missing_roots=["/media"])["id"] == jid

  def test_a_peer_missing_a_different_root_still_counts_as_having_this_one(self, pg):
    _register(pg, "node-a", missing_roots=["/media"])
    _register(pg, "node-b", missing_roots=["/other"])
    pg.add_job("/media/tv/a.mkv", "/c.yml", [], request_profile="lq")
    assert _claim(pg, 1, "node-a", missing_roots=["/media"]) is None

  def test_a_peer_that_cannot_run_jobs_does_not_count_as_having_the_root(self, pg):
    _register(pg, "node-a", missing_roots=["/media"])
    _register(pg, "node-b", missing_roots=[])
    _set_node(pg, "node-b", approval_status="pending")
    jid = pg.add_job("/media/tv/a.mkv", "/c.yml", [], request_profile="lq")
    assert _claim(pg, 1, "node-a", missing_roots=["/media"])["id"] == jid

  def test_roots_match_on_path_boundaries(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b", missing_roots=[])
    sibling = pg.add_job("/media2/a.mkv", "/c.yml", [], request_profile="lq")
    assert _claim(pg, 1, "node-a", missing_roots=["/media"])["id"] == sibling
    pg.add_job("/media/b.mkv", "/c.yml", [], request_profile="lq")
    assert _claim(pg, 2, "node-a", missing_roots=["/media/"]) is None, "a trailing slash on the root must not matter"

  @pytest.mark.parametrize(
    ("root", "unrelated", "under"),
    [("/mnt/100%", "/mnt/100abc/a.mkv", "/mnt/100%/a.mkv"), ("/mnt/a_b", "/mnt/axb/a.mkv", "/mnt/a_b/a.mkv")],
  )
  def test_percent_and_underscore_in_a_root_are_literal(self, pg, root, unrelated, under):
    _register(pg, "node-a")
    _register(pg, "node-b", missing_roots=[])
    free = pg.add_job(unrelated, "/c.yml", [], request_profile="lq")
    held = pg.add_job(under, "/c.yml", [], request_profile="lq")
    assert _claim(pg, 1, "node-a", missing_roots=[root])["id"] == free
    assert _claim(pg, 2, "node-a", missing_roots=[root]) is None
    assert _claim(pg, 3, "node-b")["id"] == held

  def test_percent_in_a_peer_root_does_not_hide_an_unrelated_root(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b", missing_roots=["/mnt/100%"])
    pg.add_job("/mnt/100abc/a.mkv", "/c.yml", [], request_profile="lq")
    assert _claim(pg, 1, "node-a", missing_roots=["/mnt/100abc"]) is None, "node-b still has /mnt/100abc"

  def test_the_heartbeat_reports_the_missing_roots_and_clears_them(self, pg):
    _register(pg, "node-a", missing_roots=["/media", "/tv"])
    node = {n["node_id"]: n for n in pg.get_cluster_nodes()}["node-a"]
    assert node["missing_roots"] == ["/media", "/tv"]
    _register(pg, "node-a", missing_roots=[])
    assert {n["node_id"]: n for n in pg.get_cluster_nodes()}["node-a"]["missing_roots"] == []

  def test_a_heartbeat_without_roots_keeps_working(self, pg):
    _register(pg, "node-a")
    assert {n["node_id"]: n for n in pg.get_cluster_nodes()}["node-a"]["missing_roots"] is None


class TestPostgresSchema:
  def test_the_new_columns_are_added_twice_without_error_and_stay_nullable(self, pg):
    from daemon import PostgreSQLJobDatabase

    second = PostgreSQLJobDatabase(os.environ["TEST_DB_URL"], workers=2)
    try:
      with second._conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT column_name, is_nullable FROM information_schema.columns WHERE column_name IN ('unavailable_nodes', 'missing_roots')")
        assert {r["column_name"]: r["is_nullable"] for r in cur.fetchall()} == {"unavailable_nodes": "YES", "missing_roots": "YES"}
    finally:
      second.close()

  def test_a_previous_version_node_can_still_insert_jobs_and_heartbeat(self, pg):
    with pg._conn() as conn, conn.cursor() as cur:
      cur.execute("INSERT INTO jobs (path, config, args) VALUES ('/m/old.mkv', '/c.yml', '[]') RETURNING id")
      jid = cur.fetchone()["id"]
      cur.execute("INSERT INTO cluster_nodes (node_id, host, workers) VALUES ('old-node', 'h', 1)")
    assert _row(pg, jid)["unavailable_nodes"] is None


class TestSQLiteIgnoresHandover:
  @pytest.fixture
  def db(self, tmp_path):
    db = SQLiteJobDatabase("sqlite:///%s" % (tmp_path / "x.db"))
    yield db
    db.close()

  def test_claim_and_heartbeat_accept_the_new_arguments(self, db):
    db.heartbeat("node-a", "h", 1, _STARTED_AT, missing_roots=["/media"])
    db.add_job("/media/a.mkv", "/c.yml", [])
    assert db.claim_next_job(1, "node-a", missing_roots=["/media"], recovery_on_hold=True) is not None

  def test_a_single_node_fails_a_missing_file_at_once(self, db):
    from .test_worker import _make_worker

    jid = db.add_job("/nowhere/a.mkv", "/c.yml", [])
    job = db.claim_next_job(1, "node-a")
    worker = _make_worker(job_db=db)
    worker.node_id = "node-a"
    worker.process_job(job)
    row = db.get_job(jid)
    assert row["status"] == "failed" and row["error"] == "Path does not exist"
    assert db.hand_over_job(jid, "node-a", node_id="node-a", claim_token=None, recovery_on_hold=True) == "no_peer"


class TestWorkerWiring:
  def test_the_worker_passes_the_cached_missing_roots_to_the_claim(self):
    from .test_worker import _make_worker

    db = mock.MagicMock()
    worker = _make_worker(job_db=db)
    worker.media_roots = mock.MagicMock()
    worker.media_roots.missing_roots.return_value = ("/media",)
    db.claim_next_job.side_effect = lambda *a, **k: setattr(worker, "running", False)
    worker.job_event.set()
    worker.run()
    assert db.claim_next_job.call_args.kwargs["missing_roots"] == ["/media"]

  def test_the_configured_stale_limit_reaches_the_claim(self):
    from .test_worker import _make_worker

    db = mock.MagicMock()
    worker = _make_worker(job_db=db)
    worker.stale_seconds = 45
    db.claim_next_job.side_effect = lambda *a, **k: setattr(worker, "running", False)
    worker.job_event.set()
    worker.run()
    assert db.claim_next_job.call_args.kwargs["stale_seconds"] == 45

  @pytest.mark.parametrize("held", [True, False])
  def test_the_grace_period_state_is_read_live_for_the_claim_and_the_handover(self, tmp_path, held):
    from .test_worker import _make_worker

    db = mock.MagicMock()
    worker = _make_worker(job_db=db)
    worker.recovery_on_hold = lambda: held
    worker.process_job({"id": 1, "path": str(tmp_path / "gone.mkv"), "config": "/c.yml", "args": None})
    assert db.hand_over_job.call_args.kwargs["recovery_on_hold"] is held
    db.claim_next_job.side_effect = lambda *a, **k: setattr(worker, "running", False)
    worker.job_event.set()
    worker.run()
    assert db.claim_next_job.call_args.kwargs["recovery_on_hold"] is held

  def test_the_server_gives_its_workers_the_heartbeat_threads_state(self):
    from resources.daemon.server import DaemonServer

    server = object.__new__(DaemonServer)
    assert server.recovery_on_hold() is True, "the workers start before the heartbeat thread exists"
    server.heartbeat_thread = mock.MagicMock()
    for held in (True, False):
      server.heartbeat_thread.recovery_on_hold.return_value = held
      assert server.recovery_on_hold() is held

  def test_the_pool_passes_the_state_on_to_its_workers(self):
    from resources.daemon.worker import WorkerPool

    held = mock.MagicMock()
    with mock.patch.object(WorkerPool, "_start_workers"):
      pool = WorkerPool(1, mock.MagicMock(), mock.MagicMock(), mock.MagicMock(), mock.MagicMock(), mock.MagicMock(), recovery_on_hold=held)
    assert pool._make_worker(1).recovery_on_hold is held

  def test_a_database_error_during_the_handover_still_fails_the_job(self, tmp_path):
    from .test_worker import _make_worker

    db = mock.MagicMock()
    db.hand_over_job.side_effect = RuntimeError("db down")
    worker = _make_worker(job_db=db)
    worker.process_job({"id": 1, "path": str(tmp_path / "gone.mkv"), "config": "/c.yml", "args": None})
    db.fail_job.assert_called_once()
    assert db.fail_job.call_args.args[1] == "Path does not exist"

  def test_a_lost_guard_writes_nothing_more(self, tmp_path):
    from .test_worker import _make_worker

    db = mock.MagicMock()
    db.hand_over_job.return_value = "lost"
    worker = _make_worker(job_db=db)
    worker.process_job({"id": 1, "path": str(tmp_path / "gone.mkv"), "config": "/c.yml", "args": None})
    db.fail_job.assert_not_called()

  def test_the_handover_is_not_tried_on_a_database_that_is_not_distributed(self, tmp_path):
    from .test_worker import _make_worker

    db = mock.MagicMock()
    db.is_distributed = False
    worker = _make_worker(job_db=db)
    worker.process_job({"id": 1, "path": str(tmp_path / "gone.mkv"), "config": "/c.yml", "args": None})
    db.hand_over_job.assert_not_called()
    db.fail_job.assert_called_once()

  def test_the_jobs_api_hides_the_nodes_that_tried_the_job(self):
    from resources.daemon.handler import _public_job

    assert "unavailable_nodes" not in _public_job({"id": 1, "unavailable_nodes": ["node-a"], "status": "pending"})


class TestMediaRootMonitor:
  class _Config:
    def __init__(self, scan, routing):
      self.scan_paths = scan
      self._routing = routing

    def routing_match_paths(self):
      return self._routing

  def _monitor(self, tmp_path, scan, routing, log=None):
    from resources.daemon.threads import MediaRootMonitor

    return MediaRootMonitor(self._Config(scan, routing), log or mock.MagicMock())

  def test_roots_are_scan_paths_plus_routing_paths_never_the_rewrite_source(self, tmp_path):
    from resources.daemon.media_roots import media_roots

    cfg = self._Config(
      [{"path": "/a/", "enabled": True, "rewrite_from": "/remote", "rewrite_to": "/b"}, {"path": "/off", "enabled": False}],
      ["/r", "/a", "/glob/*/x"],
    )
    assert media_roots(cfg) == ["/a", "/r"]

  def test_a_missing_root_is_cached_and_logged_once_on_one_line(self, tmp_path):
    present = tmp_path / "present"
    present.mkdir()
    log = mock.MagicMock()
    monitor = self._monitor(tmp_path, [{"path": str(present), "enabled": True}, {"path": str(tmp_path / "gone"), "enabled": True}], [], log)
    assert monitor.missing_roots() == ()
    monitor.refresh()
    monitor.refresh()
    assert monitor.missing_roots() == (str(tmp_path / "gone"),)
    assert log.warning.call_count == 1
    message = log.warning.call_args.args[0]
    assert "\n" not in message and str(tmp_path / "gone") in message

  def test_recovery_is_logged_once(self, tmp_path):
    root = tmp_path / "mnt"
    log = mock.MagicMock()
    monitor = self._monitor(tmp_path, [{"path": str(root), "enabled": True}], [], log)
    monitor.refresh()
    root.mkdir()
    monitor.refresh()
    monitor.refresh()
    assert monitor.missing_roots() == ()
    assert log.info.call_count == 1

  def test_reading_the_cache_never_touches_the_filesystem(self, tmp_path):
    monitor = self._monitor(tmp_path, [{"path": str(tmp_path / "gone"), "enabled": True}], [])
    monitor.refresh()
    with mock.patch("resources.daemon.media_roots.os.path") as path:
      assert monitor.missing_roots() == (str(tmp_path / "gone"),)
    path.isdir.assert_not_called()

  def test_the_heartbeat_reports_the_cache(self):
    from .test_threads import _make_heartbeat

    db = mock.MagicMock()
    db.is_distributed = True
    db.recover_stale_nodes.return_value = []
    ht = _make_heartbeat(job_db=db)
    ht.media_roots = mock.MagicMock()
    ht.media_roots.missing_roots.return_value = ("/media",)
    ht._stop_event.wait = lambda timeout=None: setattr(ht, "running", False) or False
    ht.run()
    assert db.heartbeat.call_args.kwargs["missing_roots"] == ["/media"]


# ---------------------------------------------------------------------------
# GPU matching (SMANG-140)
# ---------------------------------------------------------------------------

_NEEDS_QSV = {"hq": "qsv"}


def _gpu_node(db, node_id, backends, **kwargs):
  """Register an approved node that advertises *backends* (None leaves the column NULL, as an older node does)."""
  _register(db, node_id, hwaccel_backends=backends, **kwargs)


def _claim_hw(db, worker, node, backends, requirements=None, **kwargs):
  return db.claim_next_job(worker_id=worker, node_id=node, profile_hardware=_NEEDS_QSV if requirements is None else requirements, hardware_backends=backends, **kwargs)


def _backends_of(db, node_id):
  with db._conn() as conn, conn.cursor() as cur:
    cur.execute("SELECT hwaccel_backends FROM cluster_nodes WHERE node_id = %s", (node_id,))
    return cur.fetchone()["hwaccel_backends"]


class TestPostgresGpuMatching:
  def test_a_qsv_job_goes_to_the_qsv_node_and_never_to_the_plain_node(self, pg):
    _gpu_node(pg, "node-q", ["qsv"])
    _gpu_node(pg, "node-p", [])
    jobs = _add(pg, 3, "hq")
    claimed = {"node-q": [], "node-p": []}
    worker = 0
    for _ in range(4):
      for node, backends in (("node-p", []), ("node-q", ["qsv"])):
        worker += 1
        job = _claim_hw(pg, worker, node, backends)
        if job:
          claimed[node].append(job["id"])
          pg.complete_job(job["id"], node_id=node, claim_token=job["claim_token"])
    assert claimed["node-p"] == []
    assert claimed["node-q"] == [j for j in jobs]

  def test_profiles_that_name_no_hardware_behave_as_before(self, pg):
    _gpu_node(pg, "node-q", ["qsv"])
    _gpu_node(pg, "node-p", [])
    _add(pg, 4, "lq")
    claimed = _interleave(pg, ["node-q", "node-p"], 2, profile_hardware=_NEEDS_QSV, hardware_backends=[])
    assert len(claimed["node-q"]) + len(claimed["node-p"]) >= 2
    assert claimed["node-p"], "a node with no GPU still takes software jobs"

  def test_a_node_whose_backends_are_unknown_never_takes_a_qsv_job(self, pg):
    _gpu_node(pg, "node-old", None)
    jid = _add(pg, 1, "hq")[0]
    assert _claim_hw(pg, 1, "node-old", None) is None
    assert _row(pg, jid)["status"] == "pending"

  def test_a_legacy_row_with_no_request_profile_and_profile_in_args_is_matched(self, pg):
    _gpu_node(pg, "node-q", ["qsv"])
    _gpu_node(pg, "node-p", [])
    with pg._conn() as conn, conn.cursor() as cur:
      cur.execute("INSERT INTO jobs (path, config, args) VALUES ('/m/legacy.mkv', '/c.yml', %s) RETURNING id", ('["-i", "x", "--profile", "hq"]',))
      jid = cur.fetchone()["id"]
    assert _claim_hw(pg, 1, "node-p", []) is None
    claimed = _claim_hw(pg, 2, "node-q", ["qsv"])
    assert claimed is not None and claimed["id"] == jid

  def test_a_row_with_malformed_args_does_not_break_the_claim(self, pg):
    _gpu_node(pg, "node-p", [])
    with pg._conn() as conn, conn.cursor() as cur:
      cur.execute("INSERT INTO jobs (path, config, args) VALUES ('/m/odd.mkv', '/c.yml', 'not json')")
    assert _claim_hw(pg, 1, "node-p", []) is not None

  def test_a_job_no_online_node_can_run_stays_pending_and_is_counted(self, pg):
    _gpu_node(pg, "node-p", [])
    jid = _add(pg, 1, "hq")[0]
    assert _claim_hw(pg, 1, "node-p", []) is None
    assert _row(pg, jid)["status"] == "pending"
    assert pg.count_pending_unrunnable(_NEEDS_QSV) == 1

  def test_the_count_is_zero_while_an_online_approved_capable_node_exists(self, pg):
    _gpu_node(pg, "node-q", ["qsv"])
    _add(pg, 2, "hq")
    assert pg.count_pending_unrunnable(_NEEDS_QSV) == 0

  @pytest.mark.parametrize("column", [{"status": "paused"}, {"status": "draining"}, {"status": "offline"}, {"approval_status": "pending"}, {"workers": 0}])
  def test_a_capable_node_that_is_not_online_and_approved_leaves_the_job_pending_and_counted(self, pg, column):
    _gpu_node(pg, "node-q", ["qsv"])
    _gpu_node(pg, "node-p", [])
    jid = _add(pg, 1, "hq")[0]
    _set_node(pg, "node-q", **column)
    assert _claim_hw(pg, 1, "node-p", []) is None
    assert _row(pg, jid)["status"] == "pending"
    assert pg.count_pending_unrunnable(_NEEDS_QSV) == 1

  def test_a_node_with_an_unknown_column_does_not_count_as_capable(self, pg):
    _gpu_node(pg, "node-old", None)
    _add(pg, 1, "hq")
    assert pg.count_pending_unrunnable(_NEEDS_QSV) == 1

  def test_the_count_resolves_a_legacy_row_by_its_args(self, pg):
    _gpu_node(pg, "node-p", [])
    with pg._conn() as conn, conn.cursor() as cur:
      cur.execute("INSERT INTO jobs (path, config, args) VALUES ('/m/l.mkv', '/c.yml', %s)", ('["--profile", "hq"]',))
    assert pg.count_pending_unrunnable(_NEEDS_QSV) == 1

  def test_no_requirements_means_nothing_is_unrunnable(self, pg):
    _gpu_node(pg, "node-p", [])
    _add(pg, 2, "hq")
    assert pg.count_pending_unrunnable({}) == 0

  def test_a_heartbeat_without_backends_keeps_the_last_report_and_one_with_an_empty_list_replaces_it(self, pg):
    _gpu_node(pg, "node-q", ["qsv", "vaapi"])
    assert sorted(_backends_of(pg, "node-q")) == ["qsv", "vaapi"]
    pg.heartbeat("node-q", "localhost", 3, _STARTED_AT)
    assert sorted(_backends_of(pg, "node-q")) == ["qsv", "vaapi"]
    pg.heartbeat("node-q", "localhost", 3, _STARTED_AT, hwaccel_backends=[])
    assert _backends_of(pg, "node-q") == []

  def test_a_node_that_never_reported_has_a_null_column(self, pg):
    pg.heartbeat("node-old", "localhost", 1, _STARTED_AT)
    assert _backends_of(pg, "node-old") is None

  def test_the_cluster_listing_shows_the_advertised_backends(self, pg):
    _gpu_node(pg, "node-q", ["qsv"])
    assert {n["node_id"]: n["hwaccel_backends"] for n in pg.get_cluster_nodes()} == {"node-q": ["qsv"]}


@pytest.mark.parametrize("backends", [[], None], ids=["no-backends", "unknown-backends"])
class TestPostgresOrdinaryJobNextToAGpuProfile:
  """A job that needs no backend is open to every peer, although another profile requires one."""

  def _nodes(self, pg, backends, **peer):
    _gpu_node(pg, "node-a", ["qsv"])
    _gpu_node(pg, "node-p", backends, **peer)

  def test_it_is_handed_over_to_the_peer(self, pg, backends):
    self._nodes(pg, backends)
    jid = _add(pg, 1, "lq")[0]
    job = _claim_hw(pg, 1, "node-a", ["qsv"])
    assert pg.hand_over_job(jid, "node-a", node_id="node-a", claim_token=job["claim_token"], profile_hardware=_NEEDS_QSV) == "handed_over"

  def test_a_node_missing_its_root_leaves_it_to_the_peer(self, pg, backends):
    self._nodes(pg, backends, missing_roots=[])
    jid = _add(pg, 1, "lq")[0]
    assert _claim_hw(pg, 1, "node-a", ["qsv"], missing_roots=["/m"]) is None
    assert _claim_hw(pg, 2, "node-p", backends)["id"] == jid

  def test_a_node_that_tried_it_leaves_it_to_the_peer(self, pg, backends):
    self._nodes(pg, backends)
    jid = _add(pg, 1, "lq")[0]
    _mark_unavailable(pg, jid, "node-a")
    assert _claim_hw(pg, 1, "node-a", ["qsv"]) is None
    assert _claim_hw(pg, 2, "node-p", backends)["id"] == jid

  def test_a_busy_node_leaves_it_to_the_idle_peer(self, pg, backends):
    self._nodes(pg, backends)
    _add(pg, 1, "running")
    assert _claim_hw(pg, 1, "node-a", ["qsv"])
    _claimed_ago(pg, "node-p", 1)
    jid = _add(pg, 1, "lq")[0]
    assert _claim_hw(pg, 2, "node-a", ["qsv"]) is None
    assert _claim_hw(pg, 3, "node-p", backends)["id"] == jid


class TestPostgresGpuHandover:
  def _handover(self, pg, node, jid):
    job = pg.get_job(jid)
    return pg.hand_over_job(jid, node, node_id=node, claim_token=job["claim_token"], profile_hardware=_NEEDS_QSV)

  def test_a_capable_node_hands_a_job_to_another_capable_node(self, pg):
    _gpu_node(pg, "node-a", ["qsv"])
    _gpu_node(pg, "node-c", ["qsv"])
    jid = _add(pg, 1, "hq")[0]
    assert _claim_hw(pg, 1, "node-a", ["qsv"]) is not None
    assert self._handover(pg, "node-a", jid) == "handed_over"
    assert _claim_hw(pg, 2, "node-a", ["qsv"]) is None
    assert _claim_hw(pg, 3, "node-c", ["qsv"])["id"] == jid

  def test_a_job_handed_over_by_a_capable_node_with_only_an_incapable_peer_is_not_stranded(self, pg):
    _gpu_node(pg, "node-a", ["qsv"])
    _gpu_node(pg, "node-p", [])
    jid = _add(pg, 1, "hq")[0]
    assert _claim_hw(pg, 1, "node-a", ["qsv"]) is not None
    assert self._handover(pg, "node-a", jid) == "no_peer"
    row = _row(pg, jid)
    assert row["status"] == "running" and row["unavailable_nodes"] is None

  def test_an_older_node_with_a_null_column_is_not_a_handover_target(self, pg):
    _gpu_node(pg, "node-a", ["qsv"])
    _gpu_node(pg, "node-old", None)
    jid = _add(pg, 1, "hq")[0]
    assert _claim_hw(pg, 1, "node-a", ["qsv"]) is not None
    assert self._handover(pg, "node-a", jid) == "no_peer"

  def test_a_legacy_row_is_resolved_by_its_args_for_the_handover(self, pg):
    _gpu_node(pg, "node-a", ["qsv"])
    _gpu_node(pg, "node-p", [])
    with pg._conn() as conn, conn.cursor() as cur:
      cur.execute("INSERT INTO jobs (path, config, args) VALUES ('/m/l.mkv', '/c.yml', %s) RETURNING id", ('["--profile", "hq"]',))
      jid = cur.fetchone()["id"]
    assert _claim_hw(pg, 1, "node-a", ["qsv"]) is not None
    assert self._handover(pg, "node-a", jid) == "no_peer"

  def test_the_listed_node_skip_waits_only_for_a_peer_that_can_run_the_job(self, pg):
    _gpu_node(pg, "node-a", ["qsv"])
    _gpu_node(pg, "node-p", [])
    jid = _add(pg, 1, "hq")[0]
    _mark_unavailable(pg, jid, "node-a")
    claimed = _claim_hw(pg, 1, "node-a", ["qsv"])
    assert claimed is not None and claimed["id"] == jid, "the incapable peer cannot take it, so A must not wait for it"

  def test_a_missing_root_skip_ignores_an_incapable_peer(self, pg):
    _gpu_node(pg, "node-a", ["qsv"])
    _gpu_node(pg, "node-p", [], missing_roots=[])
    jid = _add(pg, 1, "hq")[0]
    claimed = _claim_hw(pg, 1, "node-a", ["qsv"], missing_roots=["/m"])
    assert claimed is not None and claimed["id"] == jid


class TestPostgresGpuSchema:
  def test_the_new_column_is_added_twice_without_error_and_stays_nullable(self, pg):
    from daemon import PostgreSQLJobDatabase

    second = PostgreSQLJobDatabase(os.environ["TEST_DB_URL"], workers=2)
    try:
      with second._conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT is_nullable, data_type FROM information_schema.columns WHERE table_name = 'cluster_nodes' AND column_name = 'hwaccel_backends'")
        assert dict(cur.fetchone()) == {"is_nullable": "YES", "data_type": "ARRAY"}
    finally:
      second.close()

  def test_job_history_is_untouched_by_the_migration(self, pg):
    jid = _add(pg, 1, "hq")[0]
    job = _claim(pg, 1, "node-a")
    assert pg.complete_job(jid, node_id="node-a", claim_token=job["claim_token"])
    from daemon import PostgreSQLJobDatabase

    PostgreSQLJobDatabase(os.environ["TEST_DB_URL"], workers=2).close()
    assert _row(pg, jid)["status"] == "completed"


class TestSQLiteGpuMatching:
  @pytest.fixture
  def db(self, tmp_path):
    db = SQLiteJobDatabase("sqlite:///%s" % (tmp_path / "x.db"))
    yield db
    db.close()

  def test_a_node_without_the_backend_leaves_the_job_pending_and_it_is_counted(self, db):
    jid = db.add_job("/m/a.mkv", "/c.yml", ["--profile", "hq"], request_profile="hq")
    assert db.claim_next_job(1, "n", profile_hardware=_NEEDS_QSV, hardware_backends=[]) is None
    assert db.claim_next_job(1, "n", profile_hardware=_NEEDS_QSV, hardware_backends=None) is None
    assert db.count_pending_unrunnable(_NEEDS_QSV, hardware_backends=[]) == 1
    assert db.get_job(jid)["status"] == "pending"

  def test_a_node_with_the_backend_claims_it(self, db):
    jid = db.add_job("/m/a.mkv", "/c.yml", ["--profile", "hq"], request_profile="hq")
    assert db.count_pending_unrunnable(_NEEDS_QSV, hardware_backends=["qsv"]) == 0
    assert db.claim_next_job(1, "n", profile_hardware=_NEEDS_QSV, hardware_backends=["qsv"])["id"] == jid

  def test_a_legacy_row_is_resolved_by_its_args_and_other_jobs_are_not_blocked_behind_it(self, db):
    with db._conn() as conn:
      conn.execute("INSERT INTO jobs (path, config, args) VALUES ('/m/l.mkv', '/c.yml', ?)", ('["--profile", "hq"]',))
    other = db.add_job("/m/b.mkv", "/c.yml", [], request_profile="lq")
    assert db.claim_next_job(1, "n", profile_hardware=_NEEDS_QSV, hardware_backends=[])["id"] == other
    assert db.claim_next_job(2, "n", profile_hardware=_NEEDS_QSV, hardware_backends=[]) is None

  def test_no_requirements_leaves_the_claim_as_before(self, db):
    jid = db.add_job("/m/a.mkv", "/c.yml", ["--profile", "hq"], request_profile="hq")
    assert db.claim_next_job(1, "n")["id"] == jid

  def test_heartbeat_accepts_the_new_argument(self, db):
    db.heartbeat("n", "h", 1, _STARTED_AT, hwaccel_backends=["qsv"])


# ---------------------------------------------------------------------------
# Balancing towards idle peers and the outage grace (SMANG-141)
# ---------------------------------------------------------------------------


_NEVER = datetime(1970, 1, 1, tzinfo=UTC)  # an upgraded node that has not tried to claim yet


def _attempt_of(db, node_id):
  with db._conn() as conn, conn.cursor() as cur:
    cur.execute("SELECT last_claim_attempt FROM cluster_nodes WHERE node_id = %s", (node_id,))
    return cur.fetchone()["last_claim_attempt"]


def _claimed_ago(db, node_id, seconds):
  """Set the node's last claim attempt to *seconds* ago."""
  with db._conn() as conn, conn.cursor() as cur:
    cur.execute("UPDATE cluster_nodes SET last_claim_attempt = NOW() - make_interval(secs => %s) WHERE node_id = %s", (seconds, node_id))


def _unseen_for(db, node_id, seconds):
  with db._conn() as conn, conn.cursor() as cur:
    cur.execute("UPDATE cluster_nodes SET last_seen = NOW() - make_interval(secs => %s) WHERE node_id = %s", (seconds, node_id))


def _busy_a_and_claiming_b(db, **peer):
  """node-a runs one job; node-b is idle and tried to claim a moment ago."""
  _register(db, "node-a", hwaccel_backends=["qsv"])
  _add(db, 1, "running")
  assert _claim(db, 1, "node-a")
  _register(db, "node-b", **{"hwaccel_backends": ["qsv"], **peer})
  _claimed_ago(db, "node-b", 1)


class TestPostgresIdlePeer:
  def test_a_busy_node_leaves_the_job_to_a_claiming_peer(self, pg):
    _busy_a_and_claiming_b(pg)
    jid = _add(pg, 1, "lq")[0]
    assert _claim(pg, 2, "node-a") is None
    assert _claim(pg, 1, "node-b")["id"] == jid

  def test_a_busy_node_fills_its_workers_when_the_peer_stopped_claiming(self, pg):
    _busy_a_and_claiming_b(pg)
    _add(pg, 2, "lq")
    _claimed_ago(pg, "node-b", 25)
    assert _claim(pg, 2, "node-a") is None, "an attempt within 30 seconds is recent"
    _claimed_ago(pg, "node-b", 31)
    assert _claim(pg, 2, "node-a") and _claim(pg, 3, "node-a")

  def test_an_upgraded_peer_that_heartbeats_and_never_claims_holds_nothing_back(self, pg):
    _register(pg, "node-a")
    _add(pg, 3, "lq")
    _register(pg, "node-b")
    assert all(_claim(pg, w, "node-a") for w in (1, 2, 3))

  def test_a_node_on_the_previous_version_counts_as_claiming(self, pg):
    _busy_a_and_claiming_b(pg)
    _add(pg, 1, "lq")
    _set_node(pg, "node-b", last_claim_attempt=None)
    assert _claim(pg, 2, "node-a") is None
    assert _claim(pg, 1, "node-b")

  @pytest.mark.parametrize(
    "columns",
    [
      {"status": "paused"},
      {"status": "draining"},
      {"status": "offline"},
      {"approval_status": "pending"},
      {"workers": 0},
      {"missing_roots": ["/m"]},
      {"hwaccel_backends": ["nvenc"]},
      {"hwaccel_backends": None},
    ],
    ids=lambda c: "-".join("%s-%s" % kv for kv in c.items()),
  )
  def test_a_busy_node_claims_what_the_idle_peer_cannot_take(self, pg, columns):
    _busy_a_and_claiming_b(pg)
    _add(pg, 2, "hq")
    assert _claim_hw(pg, 2, "node-a", ["qsv"]) is None, "node-b can take it"
    _set_node(pg, "node-b", **columns)
    assert _claim_hw(pg, 2, "node-a", ["qsv"]) and _claim_hw(pg, 3, "node-a", ["qsv"])

  def test_a_job_that_lists_the_idle_peer_as_unavailable_is_claimed(self, pg):
    _busy_a_and_claiming_b(pg)
    jid = _add(pg, 1, "lq")[0]
    _mark_unavailable(pg, jid, "node-b")
    assert _claim(pg, 2, "node-a")["id"] == jid

  def test_a_stale_peer_is_not_an_idle_peer(self, pg):
    _busy_a_and_claiming_b(pg)
    _add(pg, 1, "lq")
    _unseen_for(pg, "node-b", 61)
    assert _claim(pg, 2, "node-a", stale_seconds=120) is None
    assert _claim(pg, 2, "node-a", stale_seconds=60)

  def test_the_decision_is_per_job_and_keeps_the_priority_order(self, pg):
    _busy_a_and_claiming_b(pg)
    ids = {}
    for name, priority in (("left-for-b", 9), ("a-low", 1), ("a-high", 5)):
      ids[name] = pg.add_job("/%s/x.mkv" % name, "/c.yml", [])
      pg.set_job_priority(ids[name], priority)
    for name in ("a-low", "a-high"):
      _mark_unavailable(pg, ids[name], "node-b")
    assert _claim(pg, 2, "node-a")["id"] == ids["a-high"]
    assert _claim(pg, 3, "node-a")["id"] == ids["a-low"]
    assert _claim(pg, 4, "node-a") is None
    assert _claim(pg, 1, "node-b")["id"] == ids["left-for-b"]

  def test_a_row_locked_by_another_claim_is_skipped_while_deferring(self, pg):
    _busy_a_and_claiming_b(pg)
    first, second = _add(pg, 2, "lq")
    for jid in (first, second):
      _mark_unavailable(pg, jid, "node-b")
    with pg._conn() as conn, conn.cursor() as cur:
      cur.execute("SELECT id FROM jobs WHERE id = %s FOR UPDATE", (first,))
      assert _claim(pg, 2, "node-a")["id"] == second

  def test_one_able_peer_among_several_is_enough(self, pg):
    _busy_a_and_claiming_b(pg, missing_roots=["/m"])
    _add(pg, 1, "lq")
    _register(pg, "node-c")
    _claimed_ago(pg, "node-c", 1)
    assert _claim(pg, 2, "node-a") is None
    assert _claim(pg, 1, "node-b", missing_roots=["/m"]) is None, "node-b misses the root and node-c has it"
    assert _claim(pg, 1, "node-c")

  def test_a_node_with_no_running_job_never_defers(self, pg):
    for node in ("node-a", "node-b"):
      _register(pg, node)
      _claimed_ago(pg, node, 1)
    _add(pg, 2, "lq")
    assert _claim(pg, 1, "node-a")
    assert _claim(pg, 1, "node-b")

  def test_a_single_node_fills_its_workers(self, pg):
    _register(pg, "node-a")
    _claimed_ago(pg, "node-a", 1)
    _add(pg, 3, "lq")
    assert all(_claim(pg, w, "node-a") for w in (1, 2, 3))

  def test_mixed_nodes_never_leave_a_job_that_someone_could_take(self, pg):
    """Every node polls in turn: each round claims something until the queue is empty."""
    _register(pg, "node-a", hwaccel_backends=["qsv"], missing_roots=["/m2"])
    _register(pg, "node-b", hwaccel_backends=[])
    _register(pg, "node-c", hwaccel_backends=["qsv"])
    roots = {"node-a": ["/m2"]}
    backends = {"node-a": ["qsv"], "node-b": [], "node-c": ["qsv"]}
    for i in range(12):
      profile = ("hq", "lq")[i % 2]
      jid = pg.add_job("/m%d/%d.mkv" % (i % 3, i), "/c.yml", [], request_profile=profile)
      if i % 4 == 0:
        _mark_unavailable(pg, jid, "node-c")
    left = 12
    for _ in range(12):
      claimed = 0
      for node in ("node-a", "node-b", "node-c"):
        _claimed_ago(pg, node, 0)
        claimed += bool(_claim_hw(pg, 1, node, backends[node], missing_roots=roots.get(node)))
      left -= claimed
      if not left:
        return
      assert claimed, "%d jobs are left and every node deferred" % left
    raise AssertionError("%d jobs were never claimed" % left)


class TestPostgresClaimAttempt:
  def test_the_column_is_nullable_and_adding_it_twice_is_harmless(self, pg):
    from daemon import PostgreSQLJobDatabase

    _register(pg, "node-a")
    pg.record_claim_attempt("node-a")
    attempt = _attempt_of(pg, "node-a")
    PostgreSQLJobDatabase(os.environ["TEST_DB_URL"], workers=2).close()
    assert _attempt_of(pg, "node-a") == attempt
    with pg._conn() as conn, conn.cursor() as cur:
      cur.execute("SELECT is_nullable, data_type FROM information_schema.columns WHERE table_name = 'cluster_nodes' AND column_name = 'last_claim_attempt'")
      assert dict(cur.fetchone()) == {"is_nullable": "YES", "data_type": "timestamp with time zone"}

  def test_a_heartbeat_replaces_null_with_never_and_keeps_a_real_attempt(self, pg):
    _register(pg, "node-a")
    assert _attempt_of(pg, "node-a") == _NEVER, "a new row"
    _set_node(pg, "node-a", last_claim_attempt=None)  # the row of a node that was just upgraded
    pg.heartbeat("node-a", "localhost", 3, _STARTED_AT)
    assert _attempt_of(pg, "node-a") == _NEVER
    pg.record_claim_attempt("node-a")
    attempt = _attempt_of(pg, "node-a")
    assert attempt > _NEVER
    pg.heartbeat("node-a", "localhost", 3, _STARTED_AT)
    assert _attempt_of(pg, "node-a") == attempt

  def test_the_attempt_is_written_at_most_every_five_seconds_per_node(self, pg):
    _register(pg, "node-a")
    _register(pg, "node-b")
    with mock.patch("resources.daemon.db.time") as clock:
      clock.monotonic.return_value = 1000.0
      pg.record_claim_attempt("node-a")
      first = _attempt_of(pg, "node-a")
      assert first > _NEVER
      clock.monotonic.return_value = 1004.9
      pg.record_claim_attempt("node-a")
      pg.record_claim_attempt("node-b")
      assert _attempt_of(pg, "node-a") == first and _attempt_of(pg, "node-b") > _NEVER
      clock.monotonic.return_value = 1005.0
      pg.record_claim_attempt("node-a")
      assert _attempt_of(pg, "node-a") > first

  def _worker(self, db):
    from .test_worker import _make_worker

    worker = _make_worker(job_db=db)
    worker.node_id = "node-a"
    pcm = worker.path_config_manager
    pcm.profile_hardware_requirements.return_value = {}
    pcm.profile_concurrency_caps.return_value = {"lq": 5}
    pcm.profile_node_concurrency_caps.return_value = {}
    pcm.profile_concurrency_costs.return_value = {}
    pcm.profile_priority_weights.return_value = {}
    pcm.concurrency_budget = 0
    worker.process_job = mock.MagicMock(side_effect=lambda job: setattr(worker, "running", False))
    worker.job_event.set()
    return worker

  def test_a_worker_records_its_attempt_outside_the_advisory_lock(self, pg):
    import psycopg

    from resources.daemon.db import _CAP_ADVISORY_LOCK_KEY

    _register(pg, "node-a")
    _add(pg, 1, "lq")
    worker = self._worker(pg)
    with psycopg.connect(os.environ["TEST_DB_URL"]) as holder:
      holder.execute("SELECT pg_advisory_xact_lock(%s)", (_CAP_ADVISORY_LOCK_KEY,))
      claimer = threading.Thread(target=worker._run_once)
      claimer.start()
      claimer.join(timeout=1.5)
      assert claimer.is_alive(), "the claim did not wait for the lock"
      assert _attempt_of(pg, "node-a") > _NEVER
      holder.rollback()
      claimer.join(timeout=10)
    worker.process_job.assert_called_once()

  @pytest.mark.parametrize("gate", ["approval", "pause", "drain"])
  def test_a_gated_worker_records_nothing(self, pg, gate):
    _register(pg, "node-a")
    pg.set_node_approval("node-a", gate != "approval")
    _add(pg, 1, "lq")
    worker = self._worker(pg)
    worker.pool = SimpleNamespace(_pause_mode=threading.Event(), _drain_mode=threading.Event(), notify_one=lambda: None)
    if gate != "approval":
      getattr(worker.pool, "_%s_mode" % gate).set()
    worker._run_once()
    assert _attempt_of(pg, "node-a") == _NEVER
    worker.process_job.assert_not_called()

  def test_a_failed_write_does_not_stop_the_claim(self, pg, caplog):
    _register(pg, "node-a")
    _add(pg, 1, "lq")
    worker = self._worker(pg)
    with mock.patch.object(pg, "record_claim_attempt", side_effect=RuntimeError("host=db.example")), caplog.at_level(logging.WARNING):
      worker._run_once()
    worker.process_job.assert_called_once()
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "claim attempt" in text and "db.example" not in text and "node-a" not in text

  def test_status_can_serialise_the_new_field(self, pg):
    from resources.daemon.handler import _json_default

    _register(pg, "node-a")
    pg.record_claim_attempt("node-a")
    assert json.loads(json.dumps(pg.get_cluster_nodes(), default=_json_default))[0]["last_claim_attempt"]

  def test_sqlite_accepts_the_call_and_does_nothing(self, tmp_path):
    db = SQLiteJobDatabase("sqlite:///%s" % (tmp_path / "x.db"))
    assert db.record_claim_attempt("n1") is None
    db.close()


class _Outage:
  """The real job database behind a switch: while ``down`` every call fails, as in a PostgreSQL outage."""

  def __init__(self, db):
    self._db = db
    self.down = False

  def __getattr__(self, name):
    attr = getattr(self._db, name)

    def call(*args, **kwargs):
      if self.down:
        raise ConnectionError("database unreachable")
      return attr(*args, **kwargs)

    return call if callable(attr) else attr


class _Cluster:
  """One HeartbeatThread run by its real loop on a clock the test moves.

  ``advance`` moves the clock and ages every node's last_seen by the same amount, so the database and the
  thread agree on how much time has passed without anyone sleeping.
  """

  INTERVAL = 30
  STALE = 120

  def __init__(self, db, node_id="node-a", interval=INTERVAL):
    self.pg = db
    self.db = _Outage(db)
    self.now = 5000.0
    self.log = mock.MagicMock()
    pcm = SimpleNamespace(node_expiry_days=0, log_archive_dir=None, log_archive_after_days=0, log_delete_after_days=0, job_retention_days=0)
    self.server = mock.MagicMock(path_config_manager=pcm, worker_pool=None)
    self.thread = HeartbeatThread(
      job_db=self.db,
      node_id=node_id,
      host="localhost",
      worker_count=3,
      server=self.server,
      interval=interval,
      stale_seconds=self.STALE,
      logger=self.log,
      started_at=_STARTED_AT,
      clock=lambda: self.now,
    )

  def advance(self, seconds):
    self.now += seconds
    with self.pg._conn() as conn, conn.cursor() as cur:
      cur.execute("UPDATE cluster_nodes SET last_seen = last_seen - make_interval(secs => %s)", (seconds,))

  def beat(self, count=1, peers=(), gap=INTERVAL):
    """Run *count* turns of the loop, *gap* seconds apart; each node in *peers* heartbeats just before."""
    for _ in range(count):
      self.advance(gap)
      for peer in peers:
        self.pg.heartbeat(peer, "localhost", 3, _STARTED_AT)
      self.thread.running = True
      self.thread._stop_event.wait = lambda timeout=None: setattr(self.thread, "running", False)
      self.thread.run()

  def lines(self, level, text):
    return [c.args[0] for c in getattr(self.log, level).call_args_list if text in c.args[0]]


_MISSING = {"missing_roots": ["/m"]}


class TestPostgresRestartingPeer:
  """node-a does not see /m, node-b does. The job waits for node-b while it may come back."""

  @pytest.fixture
  def job(self, pg):
    _register(pg, "node-a", missing_roots=["/m"])
    _register(pg, "node-b", missing_roots=[])
    return _add(pg, 1, "lq")[0]

  def test_a_restarting_peer_comes_back_and_runs_the_job(self, pg, job):
    pg.mark_node_offline("node-b")
    assert _claim(pg, 1, "node-a", **_MISSING) is None
    pg.heartbeat("node-b", "localhost", 3, _STARTED_AT, missing_roots=[])
    _run_on(pg, "node-b", 2, visible=True)
    assert _row(pg, job)["status"] == "completed"

  def test_the_worker_hands_the_job_to_a_peer_that_is_offline_for_a_restart(self, pg, job):
    pg.mark_node_offline("node-b")
    _run_on(pg, "node-a", 1, visible=False)  # node-a has not noticed yet that the root is missing
    row = _row(pg, job)
    assert row["status"] == "pending" and row["unavailable_nodes"] == ["node-a"] and row["error"] == HANDOVER_REASON
    assert _claim(pg, 2, "node-a") is None
    pg.heartbeat("node-b", "localhost", 3, _STARTED_AT, missing_roots=[])
    assert _claim(pg, 3, "node-b")["id"] == job

  @pytest.mark.parametrize("status", ["offline", "online", "paused"])
  @pytest.mark.parametrize("listed", [False, True], ids=["missing-root", "listed-node"])
  def test_the_wait_ends_after_fifteen_minutes(self, pg, job, status, listed):
    _set_node(pg, "node-b", status=status)
    roots = {} if listed else _MISSING
    if listed:
      _mark_unavailable(pg, job, "node-a")
    _unseen_for(pg, "node-b", 14 * 60)
    assert _claim(pg, 1, "node-a", **roots) is None
    _unseen_for(pg, "node-b", _GONE)
    _run_on(pg, "node-a", 2, visible=False, **roots)
    row = _row(pg, job)
    assert row["status"] == "failed" and row["error"] == "Path does not exist"

  @pytest.mark.parametrize("held", [False, True])
  def test_removing_the_node_ends_the_wait(self, pg, job, held):
    pg.mark_node_offline("node-b")
    assert _claim(pg, 1, "node-a", recovery_on_hold=held, **_MISSING) is None
    assert pg.delete_node("node-b")
    assert _claim(pg, 2, "node-a", recovery_on_hold=held, **_MISSING)["id"] == job

  @pytest.mark.parametrize("held", [False, True])
  @pytest.mark.parametrize(
    "peer",
    [{"missing_roots": ["/m"]}, {"approval_status": "rejected"}, {"workers": 0}],
    ids=["root-missing-there-too", "rejected", "no-workers"],
  )
  def test_a_peer_that_could_not_take_the_job_is_not_waited_for(self, pg, job, peer, held):
    _set_node(pg, "node-b", status="offline", **peer)
    _run_on(pg, "node-a", 1, visible=False, recovery_on_hold=held, **_MISSING)
    assert _row(pg, job)["status"] == "failed"

  @pytest.mark.parametrize(("backends", "waits"), [(["qsv"], True), ([], False), (None, False)])
  def test_only_a_peer_with_the_required_backend_is_waited_for(self, pg, backends, waits):
    _gpu_node(pg, "node-a", ["qsv"])
    _gpu_node(pg, "node-b", backends, missing_roots=[])
    _add(pg, 1, "hq")
    pg.mark_node_offline("node-b")
    assert (_claim_hw(pg, 1, "node-a", ["qsv"], recovery_on_hold=True, **_MISSING) is None) is waits

  @pytest.mark.parametrize("held", [False, True])
  def test_a_single_node_fails_the_job_at_once(self, pg, held):
    _register(pg, "node-a", missing_roots=["/m"])
    jid = _add(pg, 1, "lq")[0]
    _run_on(pg, "node-a", 1, visible=False, recovery_on_hold=held, **_MISSING)
    row = _row(pg, jid)
    assert row["status"] == "failed" and row["error"] == "Path does not exist"

  @pytest.mark.parametrize("held", [False, True])
  def test_a_file_that_every_node_tried_fails_although_a_peer_is_offline(self, pg, job, held):
    _mark_unavailable(pg, job, "node-b")
    pg.mark_node_offline("node-b")
    _run_on(pg, "node-a", 1, visible=False, recovery_on_hold=held)
    assert _row(pg, job)["status"] == "failed"

  def test_a_busy_node_does_not_leave_ordinary_jobs_to_an_offline_peer(self, pg):
    _busy_a_and_claiming_b(pg)
    pg.mark_node_offline("node-b")
    _add(pg, 1, "lq")
    assert _claim(pg, 2, "node-a", recovery_on_hold=True)


class TestPostgresMissingRootAfterAnOutage:
  @pytest.fixture
  def cluster(self, pg):
    """Both nodes healthy; node-a runs the heartbeat loop and does not see /m."""
    cluster = _Cluster(pg)
    _register(pg, "node-a")
    _register(pg, "node-b", missing_roots=[])
    cluster.beat(5, peers=["node-b"])
    assert not cluster.thread.recovery_on_hold()
    cluster.job = _add(pg, 1, "lq")[0]
    return cluster

  def _claim_on_a(self, cluster):
    return _claim(cluster.pg, 1, "node-a", recovery_on_hold=cluster.thread.recovery_on_hold(), **_MISSING)

  def _outage(self, cluster, seconds):
    cluster.db.down = True
    cluster.beat(seconds // 30)
    cluster.db.down = False

  @pytest.mark.parametrize("seconds", [180, 1200])
  def test_the_first_node_back_leaves_the_job_to_the_peer_that_has_the_file(self, cluster, seconds):
    self._outage(cluster, seconds)
    assert self._claim_on_a(cluster) is None, "before node-a's own heartbeat succeeds again"
    cluster.beat(1)
    assert self._claim_on_a(cluster) is None, "node-b has not reported yet"
    cluster.beat(1, peers=["node-b"])
    assert self._claim_on_a(cluster) is None
    assert _claim(cluster.pg, 2, "node-b")["id"] == cluster.job

  def test_a_peer_that_stays_away_after_a_long_outage_ends_the_wait_with_the_grace_period(self, cluster):
    self._outage(cluster, 1200)
    cluster.beat(4)
    assert self._claim_on_a(cluster) is None
    cluster.beat(1)
    assert self._claim_on_a(cluster)["id"] == cluster.job

  def test_a_suspended_host_waits_before_its_heartbeat_thread_has_run_again(self, cluster):
    cluster.advance(1200)
    assert self._claim_on_a(cluster) is None

  def test_a_thread_that_has_not_beaten_yet_is_on_hold(self, pg):
    assert _Cluster(pg).thread.recovery_on_hold()


class TestPostgresOutageGrace:
  @pytest.fixture
  def cluster(self, pg):
    """node-a runs the loop; node-b is alive and runs one job. node-a has been healthy for a full window."""
    cluster = _Cluster(pg)
    _register(pg, "node-a")
    _register(pg, "node-b")
    cluster.job = _add(pg, 1, "lq")[0]
    assert _claim(pg, 1, "node-b")["id"] == cluster.job
    cluster.beat(5, peers=["node-b"])
    return cluster

  def _status(self, cluster):
    return _row(cluster.pg, cluster.job)["status"]

  def _outage(self, cluster, beats=10):
    cluster.db.down = True
    cluster.beat(beats)
    cluster.db.down = False

  def test_the_first_node_back_does_not_requeue_a_peer_that_returns_within_the_grace(self, cluster):
    before = _row(cluster.pg, cluster.job)
    self._outage(cluster)
    cluster.beat(4)  # node-b is still reconnecting: silent for more than six minutes by now
    cluster.beat(6, peers=["node-b"])
    after = _row(cluster.pg, cluster.job)
    assert (after["status"], after["node_id"], after["claim_token"]) == (STATUS_RUNNING, "node-b", before["claim_token"])
    assert not cluster.lines("warning", "Recovered")

  def test_a_peer_that_stays_away_is_recovered_once_after_the_grace(self, cluster):
    self._outage(cluster)
    cluster.beat(4)  # the first beat back starts the window: 90 seconds so far
    assert self._status(cluster) == STATUS_RUNNING
    cluster.beat(1)  # 120 seconds
    assert self._status(cluster) == "pending"
    cluster.beat(5)
    assert len(cluster.lines("warning", "Recovered 1 jobs from 1 stale node(s)")) == 1

  def test_without_an_outage_a_dead_node_is_recovered_after_stale_seconds(self, cluster):
    cluster.beat(3)  # node-b has been silent for 90 seconds
    assert self._status(cluster) == STATUS_RUNNING
    cluster.beat(1)
    assert self._status(cluster) == "pending"

  def test_a_node_that_just_started_waits_one_window(self, cluster):
    restarted = _Cluster(cluster.pg)
    _unseen_for(cluster.pg, "node-b", 600)
    restarted.beat(4)
    assert self._status(cluster) == STATUS_RUNNING
    restarted.beat(1)
    assert self._status(cluster) == "pending"

  def test_a_silent_gap_of_more_than_half_the_limit_is_a_break(self, cluster):
    cluster.beat(1, gap=61)
    cluster.beat(3)
    assert self._status(cluster) == STATUS_RUNNING
    cluster.beat(1)
    assert self._status(cluster) == "pending"

  def test_a_gap_of_half_the_limit_is_not_a_break(self, cluster):
    cluster.beat(2, gap=60)
    assert self._status(cluster) == "pending"

  def test_a_long_heartbeat_interval_still_recovers_a_dead_peer(self, cluster):
    """60/120 is valid: the 60 second rhythm itself, late by up to half an interval, is not a break."""
    slow = _Cluster(cluster.pg, interval=60)
    _unseen_for(cluster.pg, "node-b", 600)
    slow.beat(1, gap=60)
    slow.beat(1, gap=61)
    assert self._status(cluster) == STATUS_RUNNING
    slow.beat(1, gap=90)
    assert self._status(cluster) == "pending"

  def test_a_long_heartbeat_interval_restarts_the_grace_after_a_gap_above_its_limit(self, cluster):
    slow = _Cluster(cluster.pg, interval=60)
    slow.beat(4, peers=["node-b"], gap=60)
    _unseen_for(cluster.pg, "node-b", 600)
    slow.beat(1, gap=91)
    slow.beat(1, gap=60)
    assert self._status(cluster) == STATUS_RUNNING
    slow.beat(1, gap=60)
    assert self._status(cluster) == "pending"

  def test_a_block_after_the_heartbeat_holds_recovery_on_that_same_beat(self, cluster):
    poll = cluster.pg.poll_node_command

    def blocked(node_id):
      cluster.advance(300)
      return poll(node_id)

    with mock.patch.object(cluster.pg, "poll_node_command", side_effect=blocked):
      cluster.beat(1)
    assert self._status(cluster) == STATUS_RUNNING
    cluster.beat(4)
    assert self._status(cluster) == STATUS_RUNNING

  def test_only_peer_recovery_waits(self, cluster):
    self._outage(cluster)
    cluster.pg.send_node_command("node-a", "pause")
    cluster.thread.sweep_orphaned_jobs = mock.MagicMock()
    cluster.thread._maybe_run_maintenance = mock.MagicMock()
    cluster.beat(1)
    assert self._status(cluster) == STATUS_RUNNING
    cluster.thread.sweep_orphaned_jobs.assert_called_once()
    cluster.thread._maybe_run_maintenance.assert_called_once()
    with cluster.pg._conn() as conn, conn.cursor() as cur:
      cur.execute("SELECT status FROM node_commands")
      assert cur.fetchone()["status"] != "pending", "the command was not picked up"
      cur.execute("SELECT last_seen > NOW() - interval '10 seconds' AS fresh FROM cluster_nodes WHERE node_id = 'node-a'")
      assert cur.fetchone()["fresh"]

  def test_holding_and_resuming_are_each_logged_once(self, cluster):
    cluster.log.reset_mock()
    cluster.beat(3, peers=["node-b"])
    assert not cluster.lines("info", "recovery")
    self._outage(cluster)
    cluster.beat(4, peers=["node-b"])
    assert len(cluster.lines("info", "recovery is on hold")) == 1 and not cluster.lines("info", "recovery has resumed")
    cluster.beat(4, peers=["node-b"])
    lines = cluster.lines("info", "recovery")
    assert len(lines) == 2 and not any("\n" in line or "node-a" in line or "node-b" in line for line in lines)
