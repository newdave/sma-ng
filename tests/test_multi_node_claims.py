"""Per-node budget and per-node profile cap across a shared job queue (SMANG-138).

PostgreSQL cases skip without TEST_DB_URL. Claims from the two nodes are interleaved: claim_next_job
returns None for a node that is running a job while an online, approved peer has none.
"""

import os
import threading
from datetime import UTC, datetime
from unittest import mock

import pytest
import yaml

from resources.daemon.constants import STATUS_RUNNING
from resources.daemon.db import SQLiteJobDatabase, _budget_exhausted_profiles, _profiles_at_node_cap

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


def _register(db, node_id, workers=3):
  db.heartbeat(node_id, "localhost", workers, _STARTED_AT)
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
      t.join()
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
    cur.fetchone.side_effect = [{"my_running": 0, "idle_peer": False}, None]
    cur.fetchall.return_value = []
    db, _, _, _ = _make_db_with_mock_pool(mock_cursor=cur)
    db.claim_next_job(worker_id=1, node_id="node1", profile_node_caps={"hq": 1})
    statements = [str(c.args[0]) for c in cur.execute.call_args_list]
    lock = next(i for i, sql in enumerate(statements) if "pg_advisory_xact_lock" in sql)
    count = next(i for i, sql in enumerate(statements) if "SELECT request_profile, args FROM jobs" in sql)
    assert lock < count
