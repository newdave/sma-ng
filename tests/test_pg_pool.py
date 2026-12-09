"""PostgreSQL connection-pool behaviour, tested against a fake pool (no server needed)."""

import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from resources.daemon.db import (
  POOL_CONNECTIONS_PER_WORKER,
  POOL_FIXED_CONNECTIONS,
  PoolTimeoutError,
  PostgreSQLJobDatabase,
  pool_size_for_workers,
)


class _FakePoolError(Exception):
  pass


class _FakePsycopgPool:
  """Mimics psycopg_pool.ConnectionPool: fails at once when exhausted."""

  def __init__(self, conninfo, min_size, max_size, kwargs, open):
    self.max_size = max_size
    self.out = 0
    self.peak = 0
    self.closed = []
    self._lock = threading.Lock()

  def getconn(self, timeout=None):
    with self._lock:
      if self.out >= self.max_size:
        raise _FakePoolError("connection pool exhausted")
      self.out += 1
      self.peak = max(self.peak, self.out)
    return MagicMock()

  def putconn(self, conn):
    with self._lock:
      self.out -= 1
      # _putconn() closes a broken connection itself before handing it back.
      if conn.close.called:
        self.closed.append(conn)

  def close(self):
    pass


def _make_db(**kwargs):
  psycopg_pool_mock = MagicMock()
  psycopg_pool_mock.ConnectionPool = _FakePsycopgPool
  modules = {"psycopg": MagicMock(), "psycopg.rows": MagicMock(), "psycopg_pool": psycopg_pool_mock}
  with patch.dict("sys.modules", modules):
    with patch.object(PostgreSQLJobDatabase, "_init_db"):
      return PostgreSQLJobDatabase("postgresql://mock/test", **kwargs)


class TestPoolSizing:
  def test_pool_size_covers_workers_and_fixed_threads(self):
    assert pool_size_for_workers(4) == 4 * POOL_CONNECTIONS_PER_WORKER + POOL_FIXED_CONNECTIONS
    assert pool_size_for_workers(16) > pool_size_for_workers(4)

  def test_pool_size_never_below_one_worker(self):
    assert pool_size_for_workers(0) == pool_size_for_workers(1)
    assert pool_size_for_workers(None) == pool_size_for_workers(1)

  def test_constructor_sizes_pool_from_workers(self):
    db = _make_db(workers=6)
    assert db._pool.max_size == pool_size_for_workers(6)

  def test_explicit_max_connections_wins(self):
    db = _make_db(max_connections=3, workers=6)
    assert db._pool.max_size == 3


class TestPoolWaits:
  def test_more_callers_than_connections_wait_instead_of_failing(self):
    db = _make_db(max_connections=2, pool_timeout=10)
    errors = []
    done = []

    def caller():
      try:
        with db._conn():
          time.sleep(0.05)
        done.append(1)
      except Exception as exc:
        errors.append(exc)

    threads = [threading.Thread(target=caller) for _ in range(8)]
    for t in threads:
      t.start()
    for t in threads:
      t.join(timeout=10)

    assert errors == []
    assert len(done) == 8
    assert db._pool.peak == 2
    assert db._pool.out == 0

  def test_timeout_raises_clear_single_line_error(self):
    db = _make_db(max_connections=1, pool_timeout=0.05)
    held = db._getconn()
    try:
      with pytest.raises(PoolTimeoutError) as exc:
        with db._conn():
          pass
      message = str(exc.value)
      assert "\n" not in message
      assert "pool exhausted" in message and "pool size 1" in message
    finally:
      db._putconn(held)
    # The slot is free again once the holder returns it.
    with db._conn():
      pass

  def test_insert_logs_never_waits_for_a_full_pool(self):
    """The log handler flushes inside emit(); a full pool must not stall logging threads."""
    db = _make_db(max_connections=1, pool_timeout=30)
    held = db._getconn()
    try:
      started = time.monotonic()
      with pytest.raises(PoolTimeoutError):
        db.insert_logs([{"node_id": "n1", "level": "INFO", "message": "m"}])
      assert time.monotonic() - started < 1
    finally:
      db._putconn(held)

  def test_zero_slot_timeout_still_lets_the_pool_open_a_connection(self):
    """psycopg_pool fails at timeout=0 unless a connection is idle; give it the pool timeout once a slot is held."""
    db = _make_db(max_connections=1, pool_timeout=30)
    db._pool.getconn = MagicMock(return_value=MagicMock())
    conn = db._getconn(timeout=0)
    db._pool.getconn.assert_called_once_with(timeout=30)
    db._putconn(conn)

  def test_getconn_failure_frees_the_slot(self):
    db = _make_db(max_connections=1, pool_timeout=0.05)
    db._pool.getconn = MagicMock(side_effect=RuntimeError("server gone"))
    with pytest.raises(RuntimeError):
      db._getconn()
    assert db._pool_slots.acquire(timeout=0) is True


class TestRollbackGuard:
  def test_failed_rollback_keeps_original_error_and_discards_connection(self):
    db = _make_db(max_connections=2)
    conn = MagicMock()
    conn.rollback.side_effect = RuntimeError("connection already closed")
    db._pool.getconn = lambda timeout=None: conn

    with pytest.raises(ValueError, match="original"):
      with db._conn():
        raise ValueError("original")

    assert db._pool.closed == [conn]
    # Both slots are free again.
    assert db._pool_slots.acquire(timeout=0) and db._pool_slots.acquire(timeout=0)

  def test_successful_rollback_returns_connection_to_pool(self):
    db = _make_db(max_connections=2)
    with pytest.raises(ValueError):
      with db._conn():
        raise ValueError("boom")
    assert db._pool.closed == []
    assert db._pool.out == 0


class TestAdvisoryLockSlots:
  def _lock_db(self, ok=True):
    db = _make_db(max_connections=2)
    conn = MagicMock()
    cur = MagicMock()
    cur.fetchone.return_value = {"ok": ok}
    conn.cursor.return_value.__enter__ = lambda _s: cur
    conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    db._pool.getconn = lambda timeout=None: conn
    return db, conn, cur

  def test_held_lock_keeps_its_slot_until_released(self):
    db, conn, _cur = self._lock_db(ok=True)
    assert db.try_acquire_audit_enumerate_lock() is conn
    assert db._pool_slots.acquire(timeout=0) is True  # one of two slots still free
    db._pool_slots.release()
    db.release_audit_enumerate_lock(conn)
    assert db._pool_slots.acquire(timeout=0) and db._pool_slots.acquire(timeout=0)
    assert db._pool.closed == []

  def test_lock_not_acquired_frees_slot(self):
    db, _conn, _cur = self._lock_db(ok=False)
    assert db.try_acquire_audit_enumerate_lock() is None
    assert db._pool_slots.acquire(timeout=0) and db._pool_slots.acquire(timeout=0)

  def test_failed_unlock_discards_connection(self):
    db, conn, cur = self._lock_db(ok=True)
    assert db.try_acquire_audit_enumerate_lock() is conn
    cur.execute.side_effect = RuntimeError("gone")
    db.release_audit_enumerate_lock(conn)
    assert db._pool.closed == [conn]
    assert db._pool_slots.acquire(timeout=0) and db._pool_slots.acquire(timeout=0)


def test_real_pool_callers_wait_for_free_connection():
  """Against a live server (TEST_DB_URL): 8 callers share 2 connections without PoolError."""
  import os

  db_url = os.environ.get("TEST_DB_URL")
  if not db_url:
    pytest.skip("TEST_DB_URL not set")
  db = PostgreSQLJobDatabase(db_url, max_connections=2, pool_timeout=30)
  errors = []

  def caller():
    try:
      with db._conn() as conn:
        with conn.cursor() as cur:
          cur.execute("SELECT pg_sleep(0.05)")
    except Exception as exc:
      errors.append(exc)

  try:
    threads = [threading.Thread(target=caller) for _ in range(8)]
    for t in threads:
      t.start()
    for t in threads:
      t.join(timeout=30)
  finally:
    db.close()
  assert errors == []
