import logging
import queue
import threading
import time

from resources.log import _NEWLINE_MARKER, SingleLineFormatter

# Records from this logger report the handler's own failures; the handler
# ignores them so a database outage cannot feed back into its own queue.
_SELF_LOGGER = "DAEMON.db_log_handler"
_FAILURE_LOG_INTERVAL = 60.0


class _FlushMarker:
  """Queue sentinel: the writer thread writes its batch, then sets ``done``."""

  __slots__ = ("done", "stop")

  def __init__(self, stop=False):
    self.done = threading.Event()
    self.stop = stop


class PostgreSQLLogHandler(logging.Handler):
  """Log handler that writes to the cluster logs table in the background.

  ``emit`` only formats the record and puts it on a bounded queue, so a slow
  or unavailable database never blocks a logging thread; when the queue is
  full the record is dropped and counted. A writer thread inserts a batch
  every ``batch_size`` records or ``flush_interval`` seconds, whichever comes
  first, so an idle node's last records still reach the database.
  ``flush()``/``close()`` (called by ``logging.shutdown()`` at exit and before
  a restart re-exec) write whatever is queued, bounded by ``flush_timeout``.
  """

  def __init__(self, db, node_id: str, batch_size: int = 50, flush_interval: float = 5.0, max_queue: int = 10000, flush_timeout: float = 5.0):
    super().__init__()
    self._db = db
    self._node_id = node_id
    self._batch_size = max(1, batch_size)
    self._flush_interval = flush_interval
    self._flush_timeout = flush_timeout
    self._queue: queue.Queue = queue.Queue(maxsize=max_queue)
    self._closed = False
    self.dropped_records = 0
    self.failed_batches = 0
    # None, not 0.0: time.monotonic() may be under the interval right after
    # boot, which would suppress the first failure warning.
    self._last_failure_log: float | None = None
    self.setFormatter(SingleLineFormatter("%(message)s"))
    # A filter runs before Handler.handle() takes the handler lock. Dropping
    # the handler's own failure warnings there (not in emit) keeps the writer
    # thread from blocking on that lock while logging.shutdown() holds it and
    # waits in flush() for the writer.
    self.addFilter(lambda record: record.name != _SELF_LOGGER)
    self._writer = threading.Thread(target=self._run, name="db-log-writer", daemon=True)
    self._writer.start()

  def emit(self, record: logging.LogRecord) -> None:
    if self._closed:
      return
    try:
      entry = {
        "node_id": self._node_id,
        "level": record.levelname,
        "logger": record.name,
        # SingleLineFormatter keeps the message on one line but appends
        # tracebacks as "  | " continuation lines; fold those too so each
        # row is a single line.
        "message": self.format(record).replace("\n", _NEWLINE_MARKER),
      }
      self._queue.put_nowait(entry)
    except queue.Full:
      self.dropped_records += 1
    except Exception:
      pass  # NEVER raise from emit()

  def _run(self) -> None:
    batch: list[dict] = []
    deadline = time.monotonic() + self._flush_interval
    while True:
      try:
        item = self._queue.get(timeout=max(0.0, deadline - time.monotonic()))
      except queue.Empty:
        item = None
      if isinstance(item, _FlushMarker):
        self._write(batch)
        batch = []
        deadline = time.monotonic() + self._flush_interval
        item.done.set()
        if item.stop:
          return
        continue
      if item is not None:
        batch.append(item)
      if len(batch) >= self._batch_size or time.monotonic() >= deadline:
        self._write(batch)
        batch = []
        deadline = time.monotonic() + self._flush_interval

  def _write(self, batch: list[dict]) -> None:
    if not batch:
      return
    try:
      self._db.insert_logs(batch)
    except Exception as e:
      self.failed_batches += 1
      now = time.monotonic()
      if self._last_failure_log is None or now - self._last_failure_log >= _FAILURE_LOG_INTERVAL:
        self._last_failure_log = now
        logging.getLogger(_SELF_LOGGER).warning("Could not store %d log record(s) in the database (%d failed batch(es) so far): %s" % (len(batch), self.failed_batches, type(e).__name__))

  def _request_flush(self, stop: bool) -> None:
    if not self._writer.is_alive():
      return
    marker = _FlushMarker(stop=stop)
    try:
      self._queue.put(marker, timeout=self._flush_timeout)
    except queue.Full:
      return
    marker.done.wait(timeout=self._flush_timeout)

  def flush(self) -> None:
    try:
      self._request_flush(stop=False)
    except Exception:
      pass

  def close(self) -> None:
    if not self._closed:
      self._closed = True
      try:
        self._request_flush(stop=True)
      except Exception:
        pass
    super().close()
