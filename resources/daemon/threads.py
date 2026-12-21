import json
import os
import threading
import time

from resources.daemon import job_kinds, metrics_prom, storage
from resources.daemon import media_roots as media_roots_mod
from resources.daemon.db import NO_CLAIM_TOKEN
from resources.daemon.log_archiver import LogArchiver
from resources.daemon.queueing import PROFILE_LOOKUP_FAILED, QUEUED, REFUSED, SKIP_RECENTLY_COMPLETED, SKIP_SAME_EXTENSION, SKIPPED, queue_media_path
from resources.library_audit.engine import AuditEngine
from resources.library_audit.enumerator import enumerate_paths
from resources.log import getLogger

log = getLogger("DAEMON")

# A running row on this node is only swept once it is this old, so a job that was
# just claimed (before the worker records it as current) is never touched.
ORPHAN_SWEEP_GRACE_SECONDS = 120
ORPHAN_SWEEP_REASON = "Running on this node with no live worker; requeued by orphan sweep"

_MEDIA_EXTENSIONS = frozenset([".mp4", ".mkv", ".avi", ".mov", ".ts", ".m4v", ".m2ts", ".wmv", ".flv", ".webm"])


class _StoppableThread(threading.Thread):
  """Base class for daemon threads that support a cooperative stop() method."""

  def __init__(self):
    super().__init__(daemon=True)
    self.running = True
    self._stop_event = threading.Event()

  def stop(self):
    self.running = False
    self._stop_event.set()


class MediaRootMonitor(_StoppableThread):
  """Checks, off every other thread, which media roots this node cannot see and caches the answer.

  A hung network mount can block os.path calls for minutes, so the heartbeat and the claim query only
  read missing_roots(); this thread alone touches the filesystem. A change is logged once, on one line.
  """

  def __init__(self, path_config_manager, logger, interval=30):
    super().__init__()
    self.path_config_manager = path_config_manager
    self.log = logger
    self.interval = interval
    self._missing = ()
    self._lock = threading.Lock()

  def run(self):
    while self.running:
      try:
        self.refresh()
      except Exception:
        self.log.exception("Media root check error")
      self._stop_event.wait(timeout=self.interval)

  def refresh(self):
    """Re-check every root now (blocks as long as the filesystem does) and log a change once."""
    missing = tuple(media_roots_mod.missing_media_roots(media_roots_mod.media_roots(self.path_config_manager)))
    with self._lock:
      changed = missing != self._missing
      self._missing = missing
    if not changed:
      return
    if missing:
      self.log.warning("Media roots missing on this node: %r" % (list(missing),))
    else:
      self.log.info("All media roots are visible on this node again")

  def missing_roots(self):
    """Return the cached missing roots as a tuple, without touching the filesystem."""
    with self._lock:
      return self._missing


def _suspend_aware_clock():
  """Monotonic seconds that also count the time the operating system was suspended, where the platform can.

  time.monotonic() stands still during a suspend on Linux and macOS. CLOCK_BOOTTIME (Linux) includes it, and
  so does CLOCK_MONOTONIC on macOS, but not on Linux. Without either, a suspend goes unnoticed.
  """
  for name in ("CLOCK_BOOTTIME", "CLOCK_MONOTONIC"):
    clock_id = getattr(time, name, None)
    if clock_id is not None:
      return time.clock_gettime(clock_id)
  return time.monotonic()


class HeartbeatThread(_StoppableThread):
  """Periodically updates this node's heartbeat in the cluster_nodes table
  and recovers jobs from nodes that have gone stale.

  Recovery waits until this node's own heartbeats have succeeded without a break for stale_seconds
  (SMANG-141). After a database outage every peer looks stale to the first node that reconnects, although
  its jobs are still running; the wait gives the peers time to report again. A break is a failed heartbeat,
  the thread's start, or too long between two successful heartbeats (_break_after): a blocked connection
  or a suspended host raises no error. _suspend_aware_clock says when a suspend shows as such a gap.

  On every backend it also sweeps this node's orphaned running rows (no local
  worker holds them, e.g. a lost terminal write) back to pending.
  """

  # Housekeeping (log TTL, offline-node expiry, log archival) cadence.
  MAINTENANCE_INTERVAL_SECONDS = 3600

  def __init__(
    self,
    job_db,
    node_id,
    host,
    worker_count,
    server,
    interval,
    stale_seconds,
    logger,
    started_at,
    version="",
    log_ttl_days=0,
    node_name=None,
    media_roots=None,
    hardware=None,
    clock=_suspend_aware_clock,
  ):
    super().__init__()
    self.job_db = job_db
    self.media_roots = media_roots  # MediaRootMonitor whose cached answer the heartbeat reports
    self.node_id = node_id
    self.host = host
    self.worker_count = worker_count
    self.server = server
    self.interval = interval
    self.stale_seconds = stale_seconds
    self.log = logger
    self.started_at = started_at
    self.version = version
    self.hardware = hardware  # NodeHardware filled by the startup check; read at every beat
    self.log_ttl_days = log_ttl_days
    self.node_name = node_name or None
    self._last_maintenance = None
    self._clock = clock  # monotonic seconds; tests move it by hand
    # Half the stale limit, but always more than the thread's own rhythm, so a long interval is not a break.
    self._break_after = max(stale_seconds / 2, 1.5 * interval)
    self._healthy_since = None  # first heartbeat of the current unbroken run; None after a failure
    self._last_beat = None  # last successful heartbeat
    self._recovery_held = False

  def run(self):
    # Heartbeat and stale-node recovery only mean something for the shared PG
    # backend; the SQLite backend still needs the orphan and housekeeping sweeps.
    distributed = self.job_db.is_distributed
    while self.running:
      if not distributed:
        self.sweep_orphaned_jobs()
        self._maybe_run_maintenance()
        self._stop_event.wait(timeout=self.interval)
        continue
      beat_ok = False
      try:
        self.job_db.heartbeat(
          self.node_id,
          self.host,
          self.worker_count,
          self.started_at,
          version=self.version,
          hwaccel=self.hardware.display() if self.hardware is not None else None,
          hwaccel_backends=self.hardware.backends() if self.hardware is not None else None,
          node_name=self.node_name,
          capabilities=job_kinds.CAPABILITY,
          missing_roots=list(self.media_roots.missing_roots()) if self.media_roots is not None else None,
        )
        beat_ok = True
        self._note_heartbeat()
        cmd = None
        if self.job_db.is_distributed:
          cmd = self.job_db.poll_node_command(self.node_id)
        if cmd:
          should_exit = self._execute_command(cmd)
          if should_exit:
            return
        recovered = self.job_db.recover_stale_nodes(self.stale_seconds) if self._may_recover_peers() else []
        recovered_jobs = sum(job_count for _, job_count in recovered)
        if recovered:
          self.log.warning("Recovered %d jobs from %d stale node(s)" % (recovered_jobs, len(recovered)))
        if recovered_jobs > 0:
          self.server.notify_workers()  # Wake workers to pick up requeued jobs
      except Exception:
        if not beat_ok:
          self._healthy_since = None
        self.log.exception("Heartbeat error")
      self.sweep_orphaned_jobs()
      self._maybe_run_maintenance()
      self._stop_event.wait(timeout=self.interval)

  def _note_heartbeat(self):
    """Record a successful heartbeat; it starts a new unbroken run after a break."""
    now = self._clock()
    if self._healthy_since is None or now - self._last_beat > self._break_after:
      self._healthy_since = now
    self._last_beat = now

  def recovery_on_hold(self):
    """True until this node's heartbeats have been unbroken for stale_seconds: its view of the peers may be old.

    The clock is read on every call, so a break shows before the next heartbeat. The workers call this from
    their own threads; _last_beat is read first because _note_heartbeat writes it last.
    """
    last_beat, healthy_since = self._last_beat, self._healthy_since
    if last_beat is None or healthy_since is None:
      return True
    now = self._clock()
    return now - healthy_since < self.stale_seconds or now - last_beat > self._break_after

  def _may_recover_peers(self):
    """The opposite of recovery_on_hold, logging each change once."""
    allowed = not self.recovery_on_hold()
    if allowed == self._recovery_held:
      self._recovery_held = not allowed
      if allowed:
        self.log.info("Stale-node recovery has resumed on this node")
      else:
        self.log.info("Stale-node recovery is on hold until this node's heartbeats have succeeded for %d seconds without a break" % self.stale_seconds)
    return allowed

  def sweep_orphaned_jobs(self):
    """Requeue this node's running rows that no live local worker holds; return the count.

    Only rows with node_id == this node, not held by any local worker, ffmpeg
    process or parked terminal write, and started more than
    ORPHAN_SWEEP_GRACE_SECONDS ago are touched. Each requeue is guarded by the
    row's claim token, so a row re-claimed after the select is left alone.
    """
    pool = getattr(self.server, "worker_pool", None)
    if pool is None:
      return 0
    swept = 0
    try:
      held = pool.held_job_ids()
      for row in self.job_db.find_orphaned_running_jobs(self.node_id, held, ORPHAN_SWEEP_GRACE_SECONDS):
        job_id = row["id"]
        token = row.get("claim_token") or NO_CLAIM_TOKEN
        if self.job_db.requeue_interrupted_job(job_id, ORPHAN_SWEEP_REASON, node_id=self.node_id, claim_token=token):
          swept += 1
          self.log.info("Job %d was running on this node with no live worker; orphan sweep requeued it" % job_id)
    except Exception:
      self.log.exception("Orphaned job sweep error")
    if swept:
      self.server.notify_workers()
    return swept

  def _maybe_run_maintenance(self):
    """Run job retention, log TTL cleanup, offline-node expiry and log archival at most hourly.

    These are housekeeping sweeps over whole tables; running them on every
    30s heartbeat on every node only adds DB load. The first heartbeat runs
    them immediately, then they are throttled to MAINTENANCE_INTERVAL_SECONDS.
    """
    now = time.monotonic()
    if self._last_maintenance is not None and now - self._last_maintenance < self.MAINTENANCE_INTERVAL_SECONDS:
      return
    # Stamp before running so a failing sweep is retried next hour, not every tick.
    self._last_maintenance = now
    try:
      archiving = False
      if self.job_db.is_distributed:
        expiry_days = self.server.path_config_manager.node_expiry_days
        if expiry_days > 0:
          # expire_offline_nodes logs the count itself.
          self.job_db.expire_offline_nodes(expiry_days)
        archive_dir = self.server.path_config_manager.log_archive_dir
        archive_after = self.server.path_config_manager.log_archive_after_days
        delete_after = self.server.path_config_manager.log_delete_after_days
        if archive_dir and archive_after > 0:
          archiving = True
          archiver = LogArchiver(archive_dir, archive_after, delete_after, self.log)
          archiver.run(self.job_db)
      # With archiving on, the archiver is the only thing that removes log rows:
      # a TTL delete could remove rows it has not written (or failed to write).
      if self.log_ttl_days > 0 and not archiving:
        self.job_db.cleanup_old_logs(self.log_ttl_days)
    except Exception:
      self.log.exception("Heartbeat maintenance error")
    try:
      pcm = self.server.path_config_manager
      if pcm.job_retention_days > 0:
        # cleanup_old_jobs never deletes a job younger than the dedupe window.
        self.job_db.cleanup_old_jobs(pcm.job_retention_days, protect_seconds=pcm.job_dedupe_window_seconds)
    except Exception:
      self.log.exception("Job retention error")

  def _execute_command(self, cmd: dict) -> bool:
    """Execute a cluster command. Returns True if the heartbeat loop should exit."""
    cmd_id = cmd["id"]
    command = cmd["command"]
    try:
      if command == "drain":
        self.server.worker_pool.set_drain_mode()
        self.job_db.set_node_status(self.node_id, "draining")
      elif command == "pause":
        self.server.worker_pool.set_paused()
        self.job_db.set_node_status(self.node_id, "paused")
      elif command == "resume":
        self.server.worker_pool.clear_paused()
        self.server.worker_pool.clear_drain_mode()
        self.job_db.set_node_status(self.node_id, "online")
      elif command == "restart":
        # Mark the row so the dashboard shows the transition; the new
        # process's heartbeat will flip the status back to 'online'.
        self.job_db.set_node_status(self.node_id, "restarting")
        self.job_db.ack_node_command(cmd_id, "done")
        threading.Thread(target=self.server.graceful_restart, daemon=True).start()
        return True
      elif command == "shutdown":
        # No subsequent heartbeats will run, so set 'offline' explicitly
        # rather than waiting for the stale-node recovery to flip it.
        self.job_db.set_node_status(self.node_id, "offline")
        self.job_db.ack_node_command(cmd_id, "done")
        threading.Thread(target=self.server.shutdown, daemon=True).start()
        return True
      else:
        self.log.warning("Unknown cluster command: %s", command)
      self.job_db.ack_node_command(cmd_id, "done")
    except Exception:
      self.log.exception("Failed to execute cluster command %s", command)
      try:
        self.job_db.ack_node_command(cmd_id, "failed")
      except Exception:
        pass
    return False


class ScannerThread(_StoppableThread):
  """Periodically scans configured directories for new media files and queues them.

  Each entry in scan_paths may specify:
    - path       (required) directory to scan
    - interval   seconds between scans (default: 3600)
    - rewrite_from / rewrite_to   path prefix substitution applied before
                 submitting jobs, e.g. scan /mnt/local/Media but submit
                 paths as /mnt/unionfs/Media so config matching works.
  """

  def __init__(self, scan_paths, job_db, server, path_config_manager, logger):
    super().__init__()
    self.scan_paths = scan_paths  # list of dicts from sma-ng.yml
    self.job_db = job_db
    self.server = server
    self.path_config_manager = path_config_manager
    self.log = logger
    # Per-entry next-run timestamps so each path has its own schedule.
    self._next_run = {}
    # Files skipped as already in the output extension, per scan dir. They are
    # deliberately not recorded as scanned (a config change may make them
    # eligible), so without this memory every scan of a converted library
    # re-evaluated every file. Valid only for the config object they were
    # judged against: a reload swaps path_config_manager._cfg and clears it.
    self._same_ext_skips: dict[str, set[str]] = {}
    self._same_ext_cfg = None

  def run(self):
    if not self.scan_paths:
      return
    self.log.info("Scanner started — %d path(s) configured" % len(self.scan_paths))
    while self.running:
      now = time.monotonic()
      next_wake = now + 60  # re-evaluate at least every minute
      for entry in self.scan_paths:
        path = entry.get("path", "")
        interval = int(entry.get("interval", 3600))
        due = self._next_run.get(path, 0)
        if now >= due:
          try:
            queued = self._scan(entry)
            if queued:
              self.server.notify_workers()
          except Exception:
            self.log.exception("Scanner error for path: %s" % path)
          self._next_run[path] = time.monotonic() + interval
        next_wake = min(next_wake, self._next_run[path])
      sleep_for = max(0, next_wake - time.monotonic())
      self._stop_event.wait(timeout=sleep_for)

  def _scan(self, entry):
    if not entry.get("enabled", True):
      self.log.debug("Scanner: skipping disabled path %s" % entry.get("path", ""))
      return 0

    scan_dir = entry.get("path", "")
    rewrite_from = entry.get("rewrite_from", "")
    rewrite_to = entry.get("rewrite_to", "")

    if not scan_dir or not os.path.isdir(scan_dir):
      self.log.warning("Scanner: path does not exist or is not a directory: %s" % scan_dir)
      return 0

    allowed = self.path_config_manager.media_extensions

    cfg = getattr(self.path_config_manager, "_cfg", None)
    if cfg is not self._same_ext_cfg:
      self._same_ext_skips = {}
      self._same_ext_cfg = cfg
    known_skips = self._same_ext_skips.get(scan_dir, set())
    # Rebuilt each scan so deleted files drop out of the memory.
    still_skipped = set()

    # Walk lazily via os.scandir; filter_unscanned is called in batches so
    # we never hold the entire tree in memory at once.
    _BATCH = 500
    total_seen = 0
    unscanned = []
    batch = []

    stack = [scan_dir]
    while stack:
      # Checked per directory so a reload or shutdown never waits on a full
      # walk of a large library (reload only joins the old scanner for 5s).
      if not self.running:
        return 0
      current = stack.pop()
      try:
        with os.scandir(current) as it:
          subdirs = []
          for entry in it:
            if entry.name.startswith("."):
              continue
            try:
              is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
              continue
            if is_dir:
              subdirs.append(entry.path)
            else:
              ext = os.path.splitext(entry.name)[1].lower()
              if ext in allowed:
                total_seen += 1
                if entry.path in known_skips:
                  still_skipped.add(entry.path)
                  continue
                batch.append(entry.path)
                if len(batch) >= _BATCH:
                  unscanned.extend(self.job_db.filter_unscanned(batch))
                  batch = []
          stack.extend(reversed(subdirs))
      except (PermissionError, OSError):
        pass

    if batch:
      unscanned.extend(self.job_db.filter_unscanned(batch))

    if total_seen == 0:
      self.log.debug("Scanner: no media files found in %s" % scan_dir)
      return 0

    if not unscanned:
      self._same_ext_skips[scan_dir] = still_skipped
      self.log.debug("Scanner: all %d file(s) in %s already scanned or in the output extension" % (total_seen, scan_dir))
      return 0

    self.log.info("Scanner: found %d new file(s) in %s" % (len(unscanned), scan_dir))
    queued = 0
    # Only files that were queued, or are already pending/running, are
    # recorded as scanned. Files skipped by strict-routing stay unrecorded
    # so they are picked up once a matching routing rule is added.
    handled = []
    for filepath in unscanned:
      if not self.running:
        break
      # Apply path rewrite before config resolution and job submission
      submit_path = filepath
      if rewrite_from and rewrite_to and filepath.startswith(rewrite_from):
        submit_path = rewrite_to + filepath[len(rewrite_from) :]

      result = queue_media_path(
        self.job_db,
        self.path_config_manager,
        submit_path,
        request_source="scan",
        routing_first=True,
        skip_on_profile_error=True,
      )
      if result.status == REFUSED:
        self.log.warning("Scanner skipped %s under strict-routing — no daemon.routing rule matched [routing-miss]." % result.path)
        continue
      if result.reason == PROFILE_LOOKUP_FAILED:
        # Unrecorded so the next scan retries once routing works again.
        self.log.warning("Profile lookup failed for %s; skipping until next scan [routing-miss]" % result.path)
        continue
      if result.status == SKIPPED and result.reason != SKIP_RECENTLY_COMPLETED:
        # Left unrecorded, like strict-routing skips, so a config change can pick the file up later.
        if result.reason == SKIP_SAME_EXTENSION:
          still_skipped.add(filepath)
        self.log.debug("Scanner skipped %s (%s)" % (result.path, result.reason))
        continue

      # A pending/running job for the path, or one completed within the dedupe
      # window (recently_completed), means the file is handled too, so record it either way.
      handled.append(filepath)
      if result.status == QUEUED:
        self.log.info("Scanner queued job %d: %s" % (result.job_id, result.path))
        queued += 1
      elif result.status == SKIPPED:
        self.log.info("Scanner skipped %s (%s, job %s)" % (result.path, result.reason, result.job_id))

    if handled:
      self.job_db.record_scanned(handled)
    if self.running:
      self._same_ext_skips[scan_dir] = still_skipped

    if queued:
      self.log.info("Scanner: queued %d new job(s) from %s" % (queued, scan_dir))
    return queued


class RecycleBinCleanerThread(_StoppableThread):
  """Periodically purges old media files from recycle-bin directories.

  Two eviction triggers (either condition removes a file):
    1. Age: files older than ``max_age_days`` days are deleted.
    2. Space pressure: when the free space on the recycle-bin mount point
       drops below ``min_free_gb`` GiB, the oldest files are deleted first
       until the threshold is satisfied or the directory is empty.

  Only files with recognised media extensions are touched; other files (e.g.
  NFO, artwork) are left in place so nothing important is silently removed.

  ``recycle_bins`` is a list of directory paths to clean.  It is re-read from
  ``path_config_manager`` on every wake cycle so hot-reloading sma-ng.yml
  picks up changes without a restart.
  """

  CHECK_INTERVAL = 300  # default seconds between sweeps (daemon.recycle-bin-interval-seconds)

  def __init__(self, path_config_manager, max_age_days, min_free_gb, logger, interval_seconds=None):
    super().__init__()
    self.interval_seconds = int(interval_seconds or self.CHECK_INTERVAL)
    self.path_config_manager = path_config_manager
    self.max_age_days = max_age_days
    self.min_free_gb = min_free_gb
    self.log = logger

  # ------------------------------------------------------------------
  # Internal helpers
  # ------------------------------------------------------------------

  def _free_gb(self, path):
    """Return free space in GiB for the mount point that contains *path*."""
    try:
      st = os.statvfs(path)
      return (st.f_bavail * st.f_frsize) / (1024**3)
    except OSError:
      return None

  def _list_media_files(self, directory):
    """Return a list of (mtime, path) tuples for media files in *directory*."""
    results = []
    try:
      for fname in os.listdir(directory):
        fpath = os.path.join(directory, fname)
        if not os.path.isfile(fpath):
          continue
        if os.path.splitext(fname)[1].lower() not in _MEDIA_EXTENSIONS:
          continue
        try:
          results.append((os.path.getmtime(fpath), fpath))
        except OSError:
          pass
    except OSError:
      self.log.warning("RecycleCleaner: cannot list directory %s" % directory)
    return results

  def _delete_file(self, path):
    try:
      os.remove(path)
      self.log.info("RecycleCleaner: deleted %s" % path)
      return True
    except OSError:
      self.log.warning("RecycleCleaner: failed to delete %s" % path)
      return False

  def _clean_directory(self, directory):
    """Run one eviction pass on *directory*. Returns count of deleted files."""
    if not os.path.isdir(directory):
      return 0

    files = sorted(self._list_media_files(directory))  # oldest first
    now = time.time()
    deleted = 0

    # Pass 1 — age eviction
    if self.max_age_days > 0:
      cutoff = now - self.max_age_days * 86400
      for mtime, path in files:
        if mtime < cutoff:
          if self._delete_file(path):
            deleted += 1

    # Re-build list after age pass before checking free space
    files = sorted(self._list_media_files(directory))  # oldest first

    # Pass 2 — space-pressure eviction
    if self.min_free_gb > 0:
      free = self._free_gb(directory)
      if free is None:
        self.log.warning("RecycleCleaner: could not determine free space for %s, skipping space check" % directory)
      else:
        for mtime, path in files:
          if free >= self.min_free_gb:
            break
          if self._delete_file(path):
            deleted += 1
            # Re-query free space so we stop as soon as we've freed enough
            free = self._free_gb(directory) or 0.0

    return deleted

  # ------------------------------------------------------------------
  # Thread entry point
  # ------------------------------------------------------------------

  def run(self):
    if not self.max_age_days and not self.min_free_gb:
      self.log.debug("RecycleCleaner: disabled (max_age_days=0, min_free_gb=0)")
      return
    self.log.info(
      "RecycleCleaner started (max_age_days=%s, min_free_gb=%s, interval=%ss)"
      % (self.max_age_days if self.max_age_days else "disabled", self.min_free_gb if self.min_free_gb else "disabled", self.interval_seconds)
    )
    while self.running:
      recycle_bins = [b for c in self.path_config_manager.get_all_configs() for b in self.path_config_manager.get_recycle_bins(c)]
      for directory in set(recycle_bins):
        try:
          deleted = self._clean_directory(directory)
          if deleted:
            self.log.info("RecycleCleaner: removed %d file(s) from %s" % (deleted, directory))
          else:
            self.log.debug("RecycleCleaner: nothing to remove in %s" % directory)
        except Exception:
          self.log.exception("RecycleCleaner: error cleaning %s" % directory)
      self._stop_event.wait(timeout=self.interval_seconds)


class ConfigWatcherThread(_StoppableThread):
  """Polls the active sma-ng.yml and triggers DaemonServer.reload_config() on detected changes.

  Watches ``path_config_manager._config_file`` for ``(mtime_ns, size)``
  changes and, after a debounce window with no further change, calls
  ``server.reload_config()`` (the same code path as ``POST /reload``).

  Failure modes are non-fatal: a missing file is logged once and
  polling continues; a failed reload logs a WARNING and does not
  retry until the file changes again.

  Tunable via ``daemon.config_watch.{enabled,interval_seconds,debounce_seconds}``.
  Disabled when the daemon is launched without a resolvable config
  file or when ``enabled: false`` / ``interval_seconds: 0``.
  """

  def __init__(self, server, path_config_manager, settings, logger):
    super().__init__()
    self.server = server
    self.pcm = path_config_manager
    self.interval = max(1, int(settings.interval_seconds))
    self.debounce = max(0, int(settings.debounce_seconds))
    self.log = logger
    self._missing_logged = False

  def _stat_tuple(self):
    path = self.pcm._config_file
    if not path:
      return None
    try:
      st = os.stat(path)
      return (st.st_mtime_ns or int(st.st_mtime), st.st_size)
    except FileNotFoundError:
      return None
    except OSError:
      return None

  def run(self):
    last = self._stat_tuple()
    path = self.pcm._config_file
    self.log.info("Config watcher started: file=%s interval=%ds debounce=%ds" % (path, self.interval, self.debounce))
    while self.running:
      self._stop_event.wait(timeout=self.interval)
      if not self.running:
        return
      current = self._stat_tuple()
      if current is None:
        if not self._missing_logged:
          self.log.debug("Config watcher: %s is currently unreadable; will retry." % self.pcm._config_file)
          self._missing_logged = True
        continue
      self._missing_logged = False
      if current == last:
        continue
      self.log.info("Config change detected at %s — reloading after %ds debounce." % (path, self.debounce))
      # Debounce: wait until the file stops changing for `debounce` seconds.
      stable = current
      settle_deadline = time.monotonic() + self.debounce
      while self.running and time.monotonic() < settle_deadline:
        self._stop_event.wait(timeout=min(0.5, max(0.05, self.debounce / 4 or 0.05)))
        if not self.running:
          return
        latest = self._stat_tuple()
        if latest is None:
          continue
        if latest != stable:
          stable = latest
          settle_deadline = time.monotonic() + self.debounce
      try:
        ok = self.server.reload_config()
        if ok is False:
          self.log.warning("Config reload failed; will retry on next change.")
      except Exception:
        self.log.exception("Config reload raised; will retry on next change.")
      # Record the post-reload tuple regardless of success so we don't
      # spin on the same change.
      last = self._stat_tuple() or stable


class LibraryAuditThread(_StoppableThread):
  """Schedules library-audit runs and acts as the cluster's enumerator.

  One node at a time holds the advisory enumeration lock; that node is
  responsible for (a) creating a new ``library_audit_runs`` row when no
  audit is in flight, (b) walking the configured ``audit_paths`` and
  inserting per-file work units, and (c) flipping completed runs to
  ``completed`` once every queue row is done. Probing itself is performed
  by every node's :class:`LibraryAuditWorkerThread` (workload distribution).

  The thread re-reads ``path_config_manager.audit_settings`` on every cycle
  so a config reload picks up new paths/intervals/skip-dirs without a
  daemon restart.
  """

  def __init__(self, job_db, path_config_manager, server, node_id, logger):
    super().__init__()
    self.job_db = job_db
    self.pcm = path_config_manager
    self.server = server
    self.node_id = node_id
    self.log = logger

  def _settings(self):
    return self.pcm.audit_settings

  def _next_interval(self):
    s = self._settings()
    return max(60, int(s.interval_seconds))

  def _scope_paths(self):
    return [a["path"] for a in self.pcm.audit_paths if a.get("enabled", True) and a.get("path")]

  def run(self):
    if not self.job_db.is_distributed:
      return
    self.log.info("Library audit thread started — interval %ds" % self._next_interval())
    while self.running:
      try:
        self._cycle()
      except Exception:
        self.log.exception("Library audit cycle failed")
      self._stop_event.wait(timeout=self._next_interval())

  def _cycle(self):
    settings = self._settings()
    if not settings.enabled:
      self.log.debug("Library audit disabled — skipping cycle")
      return
    self.job_db.release_stale_audit_claims(settings.claim_stale_seconds)
    completed = self.job_db.complete_finished_audit_runs()
    if completed:
      self.log.info("Library audit completed run(s): %s" % completed)
      self._rollup_completed(completed, settings)
    paths = self._scope_paths()
    if not paths:
      self.log.debug("Library audit has no enabled paths — skipping enumerate")
      return
    if self.job_db.list_active_audit_runs():
      return  # another run is still in progress; let workers drain it
    lock_conn = self.job_db.try_acquire_audit_enumerate_lock()
    if lock_conn is None:
      self.log.debug("Library audit: another node holds the enumerate lock")
      return
    try:
      audit_id = self.job_db.create_audit_run(paths, "scheduled:%s" % self.node_id)
      total = self._enumerate_into_queue(audit_id, paths, settings)
      self.log.info("Library audit run %d enumerated %d work unit(s)" % (audit_id, total))
      if total == 0:
        self.job_db.set_audit_run_status(audit_id, "completed")
    finally:
      self.job_db.release_audit_enumerate_lock(lock_conn)

  def _enumerate_into_queue(self, audit_id, paths, settings):
    is_recycle_bin_path = getattr(self.pcm, "is_recycle_bin_path", None)
    batch = []
    total = 0
    for path, hint in enumerate_paths(paths, skip_dirs=list(settings.skip_dirs), is_recycle_bin_path=is_recycle_bin_path, temp_extension=getattr(self.pcm, "temp_extension", None) or None):
      batch.append((path, hint))
      if len(batch) >= 500:
        self.job_db.enqueue_audit_units(audit_id, batch)
        total += len(batch)
        batch = []
        if not self.running:
          return total
    if batch:
      self.job_db.enqueue_audit_units(audit_id, batch)
      total += len(batch)
    return total

  def _rollup_completed(self, audit_ids, settings):
    """For each just-completed run, write DUPLICATE_ID findings then purge media-id scratch rows."""
    engine = AuditEngine(
      self.job_db,
      self.pcm,
      self.log,
      ffmpeg_dir=getattr(self.pcm, "ffmpeg_dir", None),
      dry_run=settings.dry_run,
      auto_fix=settings.auto_fix,
    )
    for audit_id in audit_ids:
      try:
        written = engine.rollup_duplicate_ids(audit_id)
        if written:
          self.log.info("Library audit run %d: wrote %d duplicate-id finding(s)" % (audit_id, written))
      except Exception:
        self.log.exception("Library audit duplicate-id rollup failed for run %d" % audit_id)


class LibraryAuditWorkerThread(_StoppableThread):
  """Per-node probe worker. Claims units and writes findings.

  Self-balancing across the cluster — uses ``FOR UPDATE SKIP LOCKED`` so
  whichever node is fastest claims more units. Concurrency-capped via a
  semaphore so the audit never spawns more ffprobe subprocesses than
  ``audit.concurrency`` per node.
  """

  IDLE_SLEEP_SECONDS = 5

  def __init__(self, job_db, path_config_manager, server, node_id, logger):
    super().__init__()
    self.job_db = job_db
    self.pcm = path_config_manager
    self.server = server
    self.node_id = node_id
    self.log = logger

  def _settings(self):
    return self.pcm.audit_settings

  def run(self):
    if not self.job_db.is_distributed:
      return
    try:
      self.job_db.requeue_audit_claims_for_node(self.node_id)
    except Exception:
      self.log.exception("Library audit worker: requeue-on-startup failed")
    self.log.info("Library audit worker started")
    while self.running:
      try:
        progressed = self._tick()
      except Exception:
        self.log.exception("Library audit worker tick failed")
        progressed = False
      if not progressed:
        self._stop_event.wait(timeout=self.IDLE_SLEEP_SECONDS)

  def _tick(self) -> bool:
    settings = self._settings()
    if not settings.enabled:
      return False
    runs = self.job_db.list_active_audit_runs()
    if not runs:
      return False
    engine = AuditEngine(
      self.job_db,
      self.pcm,
      self.log,
      ffmpeg_dir=getattr(self.pcm, "ffmpeg_dir", None),
      dry_run=settings.dry_run,
      auto_fix=settings.auto_fix,
    )
    sem = threading.Semaphore(max(1, int(settings.concurrency)))
    progressed = False
    for run in runs:
      if not self.running:
        break
      units = self.job_db.claim_audit_units(self.node_id, run["id"], batch=int(settings.batch_size))
      if not units:
        continue
      progressed = True
      threads = []
      for unit in units:
        if not self.running:
          break
        sem.acquire()
        t = threading.Thread(target=self._process_unit, args=(unit, run["id"], engine, sem), daemon=True)
        t.start()
        threads.append(t)
      for t in threads:
        t.join()
      # If a conversion was queued, wake conversion workers.
      try:
        self.server.notify_workers()
      except Exception:
        pass
    return progressed

  def _process_unit(self, unit, run_id, engine: AuditEngine, sem):
    try:
      finding = engine.probe_one(unit)
      if finding is not None:
        engine.upsert(finding, run_id)
        action = engine.maybe_auto_fix(finding)
        if action != "skipped" and action != "dry_run":
          self.log.info(
            "Library audit %s: %s (%s)" % (finding.kind.value, finding.path, action),
            extra={"audit_id": run_id, "kind": finding.kind.value, "action": action, "path": finding.path},
          )
      self.job_db.mark_audit_unit_done(unit["id"])
    except Exception as exc:
      try:
        self.job_db.mark_audit_unit_done(unit["id"], error=str(exc)[:512])
      except Exception:
        self.log.exception("Library audit: failed to mark unit %s as error" % unit["id"])
      self.log.exception("Library audit probe error for %s" % unit.get("path"))
    finally:
      sem.release()


class StorageJanitorThread(_StoppableThread):
  """Periodically sweeps orphaned transcode artefacts from the output directory.

  Removes leftover ``*<temp_extension>`` (default ``.sma``), ``*.smatmp``
  (atomic-copy partials), and zero-byte ``*.mp4`` files older than
  ``max_age_seconds``. Runs once at startup so a crash-on-restart cleans
  up immediately, then every ``interval_seconds``.

  Disabled when ``output_directory`` is empty, ``interval_seconds <= 0``,
  or ``max_age_seconds <= 0``. The ``smoke_test`` flag bypasses the actual
  sweep so ``daemon.py --smoke-test`` never deletes files.
  """

  def __init__(self, output_directory, temp_extension, interval_seconds, max_age_seconds, node_id, logger, smoke_test=False):
    super().__init__()
    self.output_directory = output_directory or ""
    self.temp_extension = temp_extension or ""
    self.interval_seconds = int(interval_seconds or 0)
    self.max_age_seconds = int(max_age_seconds or 0)
    self.node_id = node_id or "local"
    self.log = logger
    self.smoke_test = bool(smoke_test)

  def _disabled(self) -> bool:
    return not self.output_directory or self.interval_seconds <= 0 or self.max_age_seconds <= 0

  def _sweep_once(self) -> None:
    if self.smoke_test:
      self.log.info('{"event":"storage.janitor","mode":"smoke_test","action":"skip"}')
      return
    try:
      summary = storage.sweep_output_directory(
        self.output_directory,
        self.temp_extension,
        self.max_age_seconds,
      )
    except Exception:
      self.log.exception("StorageJanitor: sweep failed")
      return

    metrics_prom.record_orphan_sweep(self.node_id, "sma", summary.sma_count)
    metrics_prom.record_orphan_sweep(self.node_id, "smatmp", summary.smatmp_count)
    metrics_prom.record_orphan_sweep(self.node_id, "empty_mp4", summary.empty_mp4_count)

    payload = {
      "event": "storage.janitor",
      "swept_sma": summary.sma_count,
      "swept_smatmp": summary.smatmp_count,
      "swept_empty_mp4": summary.empty_mp4_count,
      "freed_bytes": summary.freed_bytes,
    }
    self.log.info(json.dumps(payload, separators=(",", ":")))

  def run(self):
    if self._disabled():
      self.log.info("StorageJanitor: disabled (output_directory=%r, interval=%ds, max_age=%ds)" % (self.output_directory, self.interval_seconds, self.max_age_seconds))
      return
    self.log.info("StorageJanitor started — output_dir=%s temp_ext=%s interval=%ds max_age=%ds" % (self.output_directory, self.temp_extension or ".sma", self.interval_seconds, self.max_age_seconds))
    # Sweep at startup so a crash-on-restart cleans up immediately.
    self._sweep_once()
    while self.running:
      self._stop_event.wait(timeout=self.interval_seconds)
      if not self.running:
        return
      self._sweep_once()
