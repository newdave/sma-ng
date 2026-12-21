import ipaddress
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

from resources.version import get_commit, get_version

_VERSION = get_version()
_COMMIT = get_commit()

from resources.config_loader import ConfigLoader
from resources.config_schema import HWACCEL_ENCODERS
from resources.daemon import metrics_prom, storage
from resources.daemon.constants import resolve_node_id
from resources.daemon.handler import AuthSettings
from resources.daemon.hardware import NodeHardware, probe_argv, probe_targets
from resources.daemon.threads import (
  ConfigWatcherThread,
  HeartbeatThread,
  LibraryAuditThread,
  LibraryAuditWorkerThread,
  MediaRootMonitor,
  RecycleBinCleanerThread,
  ScannerThread,
  StorageJanitorThread,
)
from resources.daemon.worker import ABORT_CANCELLED, ABORT_SHUTDOWN, WorkerPool, kill_process_tree

# Shutdown/restart drain: wait for in-flight conversions for the job timeout
# plus this grace, or SHUTDOWN_MAX_DRAIN_SECONDS when no job timeout is set.
SHUTDOWN_DRAIN_GRACE_SECONDS = 300
SHUTDOWN_MAX_DRAIN_SECONDS = 24 * 3600
# After the drain deadline, conversions are killed; wait this long for the
# worker threads to notice before giving up on them.
SHUTDOWN_KILL_WAIT_SECONDS = 30
# How often serve_forever's service_actions() checks worker-thread liveness.
WORKER_LIVENESS_CHECK_SECONDS = 30
# Most HTTP connections handled at once; each holds one thread. Further
# connections get an immediate 503 instead of a thread, so a flood of idle or
# stalled clients cannot exhaust threads and memory.
MAX_CONCURRENT_CONNECTIONS = 64
# Minimum gap between "connection limit reached" warnings.
CONNECTION_LIMIT_LOG_SECONDS = 60
_BUSY_RESPONSE = (
  b'HTTP/1.0 503 Service Unavailable\r\nContent-Type: application/json\r\nRetry-After: 1\r\nConnection: close\r\nContent-Length: 47\r\n\r\n{"error": "Too many connections, retry later"}\n'
)


def _is_public_ip_address(value):
  """Return True when *value* is a concrete non-loopback IP address."""
  try:
    ip = ipaddress.ip_address(value)
  except ValueError:
    return False
  return not (ip.is_unspecified or ip.is_loopback)


def _resolve_advertised_host(bind_host, node_id, prefer_node_id=False):
  """Return the host value that should be advertised in cluster status.

  Prefer the configured bind host when it is already a concrete address.
  When the daemon binds to all interfaces (for example ``0.0.0.0`` inside
  Docker), resolve the node hostname to an address and fall back to the
  outbound interface address before ultimately falling back to the hostname.
  When ``prefer_node_id`` is True, return ``node_id`` directly. This is used
  when a stable daemon node ID is configured so cluster host identity remains stable
  and human-readable across restarts.
  """
  if prefer_node_id:
    return node_id

  bind_host = (bind_host or "").strip()
  if bind_host and _is_public_ip_address(bind_host):
    return bind_host

  try:
    resolved_host = socket.gethostbyname(node_id)
    if _is_public_ip_address(resolved_host):
      return resolved_host
  except OSError:
    pass

  try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
      sock.connect(("8.8.8.8", 80))
      outbound_host = sock.getsockname()[0]
    if _is_public_ip_address(outbound_host):
      return outbound_host
  except OSError:
    pass

  return node_id


class DaemonServer(ThreadingHTTPServer):
  """HTTP server with job queue and worker threads."""

  daemon_threads = True
  request_queue_size = 128

  def __init__(
    self,
    server_address,
    handler_class,
    job_db,
    path_config_manager,
    config_log_manager,
    config_lock_manager,
    logger,
    worker_count=2,
    api_key=None,
    basic_auth=None,
    heartbeat_interval=30,
    stale_seconds=120,
    ffmpeg_dir=None,
    cli_api_key=None,
    cli_ffmpeg_dir=None,
    cli_basic_auth=None,
    job_timeout_seconds=0,
    progress_log_interval=60,
  ):
    super().__init__(server_address, handler_class)
    self.max_connections = MAX_CONCURRENT_CONNECTIONS
    self._connection_slots = threading.BoundedSemaphore(self.max_connections)
    self._last_connection_limit_log = 0.0
    self.job_db = job_db
    self.path_config_manager = path_config_manager
    self.config_log_manager = config_log_manager
    self.config_lock_manager = config_lock_manager
    self.logger = logger
    self.worker_count = worker_count
    self.api_key = api_key
    self.basic_auth = basic_auth  # (username, password) tuple or None
    self.trusted_networks = list(getattr(path_config_manager, "trusted_networks", None) or [])
    self.allowed_hosts = list(getattr(path_config_manager, "allowed_hosts", None) or [])
    self.auth = AuthSettings(self.api_key, self.basic_auth, self.trusted_networks, self.allowed_hosts)
    self.stale_seconds = stale_seconds
    self.node_id = resolve_node_id()
    # What the startup hardware check found: unknown (None) until it finishes. The heartbeat and the
    # workers read it live, so a result that arrives after they started still reaches them.
    self.hardware = NodeHardware()
    self.started_at = datetime.now().astimezone()
    # Set by graceful_restart(); main() re-execs via exec_restart() once
    # serve_forever() returns on the main thread.
    self.restart_requested = False
    self.version = _VERSION
    self.commit = _COMMIT
    self._cli_api_key = cli_api_key
    self._cli_basic_auth = cli_basic_auth
    self._cli_ffmpeg_dir = cli_ffmpeg_dir
    self._job_processes = {}  # job_id -> Popen, for cancel support
    self._job_progress = {}  # job_id -> structured progress payload from FFmpeg output
    self._reload_lock = threading.Lock()  # serializes auto-watcher and POST /reload

    # Hardware capability snapshot — invoked once at startup. Result is
    # cached on disk (so the admin UI can read it even when the daemon
    # restarts) and surfaced on /health as `gpu_status` + `capabilities`.
    # Fail open — probe errors never block startup.
    self.hw_capabilities: dict = self._probe_hw_capabilities()
    self._fallback_counters_lock = threading.Lock()
    # key: (from_tier, to_tier, reason) -> count
    self.fallback_counters: dict[tuple[str, str, str], int] = {}

    # Optional start-up removal of leftover SMA temp files (*.sma, *.smatmp,
    # zero-byte *.mp4) from the output directory. Opt-in (default off), never
    # touches other files, and runs before the worker pool so no job of this
    # node can be writing there yet. Skipped under --smoke-test.
    clear_dir = path_config_manager.output_directory
    if clear_dir and path_config_manager.storage_clear_on_start and not path_config_manager.smoke_test:
      try:
        freed = storage.clear_output_directory(clear_dir, path_config_manager.temp_extension)
        logger.info(
          json.dumps(
            {"event": "storage.clear_on_start", "output_dir": clear_dir, "freed_bytes": freed},
            sort_keys=True,
          )
        )
      except Exception:
        logger.exception("storage.clear_on_start failed for %s" % clear_dir)

    # Checks media roots off the heartbeat and worker threads, which only read its cached answer.
    self.media_root_monitor = MediaRootMonitor(path_config_manager, logger)
    self.media_root_monitor.start()

    # Start worker threads via WorkerPool — each worker gets its own Event
    # so workers never race to clear a shared flag.
    self.worker_pool = WorkerPool(
      worker_count=worker_count,
      job_db=job_db,
      path_config_manager=path_config_manager,
      config_log_manager=config_log_manager,
      config_lock_manager=config_lock_manager,
      logger=logger,
      ffmpeg_dir=ffmpeg_dir,
      job_timeout_seconds=job_timeout_seconds,
      progress_log_interval=progress_log_interval,
      job_processes=self._job_processes,
      job_progress=self._job_progress,
      fallback_counter_callback=self.increment_fallback_counter,
      media_roots=self.media_root_monitor,
      stale_seconds=self.stale_seconds,
      hardware=self.hardware,
      recovery_on_hold=self.recovery_on_hold,
    )

    # Wake all workers if there are jobs waiting from a previous run.
    pending = job_db.pending_count()
    if pending > 0:
      logger.info("Found %d pending jobs from previous run" % pending)
      self.notify_workers()

    # Prometheus best-practice: expose build/version info and lazily-
    # evaluated saturation gauges. set_function() pulls fresh queue depth
    # at scrape time so we never need a separate poller.
    metrics_prom.set_build_info(_VERSION, self.node_id)
    metrics_prom.register_queue_depth_source(self.node_id, job_db.pending_count)

    # Register the output-directory capacity gauge source only when an
    # output_directory is configured — registering a perpetually-zero
    # callback would surface stale labels on the /metrics endpoint.
    output_dir = path_config_manager.output_directory
    if output_dir:
      metrics_prom.register_output_dir_source(
        self.node_id,
        lambda: storage.output_dir_usage(path_config_manager.output_directory),
      )

    # Start heartbeat thread (only does real work with PostgreSQL backend)
    self.heartbeat_thread = HeartbeatThread(
      job_db=job_db,
      node_id=self.node_id,
      host=_resolve_advertised_host(
        server_address[0],
        self.node_id,
        prefer_node_id=bool(self.node_id),
      ),
      worker_count=worker_count,
      server=self,
      interval=heartbeat_interval,
      stale_seconds=stale_seconds,
      logger=logger,
      started_at=self.started_at,
      version=_VERSION,
      log_ttl_days=self.path_config_manager.log_ttl_days,
      node_name=self.node_id,
      media_roots=self.media_root_monitor,
      hardware=self.hardware,
    )
    self.heartbeat_thread.start()
    logger.debug("Started heartbeat thread (interval: %ds, stale after: %ds)" % (heartbeat_interval, stale_seconds))

    # Start scanner thread if scan_paths are configured
    self.scanner_thread = ScannerThread(
      scan_paths=path_config_manager.scan_paths,
      job_db=job_db,
      server=self,
      path_config_manager=path_config_manager,
      logger=logger,
    )
    self.scanner_thread.start()

    # Start recycle-bin cleaner thread
    self.recycle_cleaner_thread = RecycleBinCleanerThread(
      path_config_manager=path_config_manager,
      max_age_days=path_config_manager.recycle_bin_max_age_days,
      min_free_gb=path_config_manager.recycle_bin_min_free_gb,
      interval_seconds=path_config_manager.recycle_bin_interval_seconds,
      logger=logger,
    )
    self.recycle_cleaner_thread.start()

    # Start the storage janitor (output_directory orphan sweeper).
    self.storage_janitor_thread = StorageJanitorThread(
      output_directory=path_config_manager.output_directory,
      temp_extension=path_config_manager.temp_extension,
      interval_seconds=path_config_manager.storage_janitor_interval_seconds,
      max_age_seconds=path_config_manager.storage_janitor_max_age_seconds,
      node_id=self.node_id,
      logger=logger,
      smoke_test=path_config_manager.smoke_test,
    )
    self.storage_janitor_thread.start()

    # Start library audit threads (enumerator + worker). Both no-op when
    # job_db is not distributed or when daemon.audit.enabled is false.
    self.library_audit_thread = LibraryAuditThread(
      job_db=job_db,
      path_config_manager=path_config_manager,
      server=self,
      node_id=self.node_id,
      logger=logger,
    )
    self.library_audit_thread.start()
    self.library_audit_worker_thread = LibraryAuditWorkerThread(
      job_db=job_db,
      path_config_manager=path_config_manager,
      server=self,
      node_id=self.node_id,
      logger=logger,
    )
    self.library_audit_worker_thread.start()

    # Start config watcher (auto-reload on sma-ng.yml change)
    self.config_watcher_thread = None
    try:
      cw = getattr(path_config_manager, "config_watch", None)
      enabled = bool(getattr(cw, "enabled", False)) if cw is not None else False
      interval = int(getattr(cw, "interval_seconds", 0)) if cw is not None else 0
      if enabled and interval > 0 and path_config_manager._config_file:
        self.config_watcher_thread = ConfigWatcherThread(
          server=self,
          path_config_manager=path_config_manager,
          settings=cw,
          logger=logger,
        )
        self.config_watcher_thread.start()
      else:
        logger.info("Config watcher disabled.")
    except Exception:
      logger.exception("Could not start config watcher; auto-reload disabled.")

  # ------------------------------------------------------------------
  # Hardware capability probe + fallback metrics
  # ------------------------------------------------------------------

  def _probe_hw_capabilities(self) -> dict:
    """Invoke scripts/probe-hw.py and return the resulting JSON snapshot.

    Fail open: any subprocess or parse error yields
    ``{"gpu_status": "unknown", "capabilities": {}, "errors": [...]}``
    so daemon startup never blocks on the probe. The snapshot is also
    cached to disk under ``<config_dir>/cache/hw_capabilities.json`` so
    consumers (admin UI, support diagnostics) can read it independently
    of daemon liveness.
    """
    repo_root = Path(__file__).resolve().parents[2]
    probe_script = repo_root / "scripts" / "probe-hw.py"

    config_file = getattr(self.path_config_manager, "_config_file", None) or getattr(self.path_config_manager, "default_config", None)
    # Defensive type check: MagicMock auto-specs __fspath__ to return a synthetic
    # "MagicMock/<name>/<id>" string AND satisfies os.PathLike, so Path(mock)
    # silently succeeds and creates literal MagicMock/ trees on disk during tests
    # that pass a bare MagicMock for path_config_manager. Require an actual str.
    if not isinstance(config_file, str):
      config_file = None
    config_dir = Path(config_file).parent if config_file else Path("/config")
    cache_path = config_dir / "cache" / "hw_capabilities.json"

    if not probe_script.exists():
      self.logger.warning("hw capability probe script missing at %s; gpu_status=unknown" % probe_script)
      return {
        "gpu_status": "unknown",
        "selected_backend": "software",
        "capabilities": {},
        "errors": ["probe_script_missing"],
      }

    try:
      result = subprocess.run(
        [
          sys.executable,
          str(probe_script),
          "--output",
          str(cache_path),
          "--image-version",
          _VERSION,
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
      )
      if result.returncode != 0:
        self.logger.warning(
          "hw capability probe exit=%d: %s" % (result.returncode, (result.stderr or "")[:200]),
        )
    except (subprocess.TimeoutExpired, OSError) as e:
      self.logger.warning("hw capability probe failed to launch: %s" % e)
      return {
        "gpu_status": "unknown",
        "selected_backend": "software",
        "capabilities": {},
        "errors": ["probe_launch_failed: %s" % e],
      }

    if not cache_path.exists():
      return {
        "gpu_status": "unknown",
        "selected_backend": "software",
        "capabilities": {},
        "errors": ["probe_produced_no_snapshot"],
      }
    try:
      return json.loads(cache_path.read_text())
    except (OSError, json.JSONDecodeError) as e:
      self.logger.warning("hw capability snapshot unreadable at %s: %s" % (cache_path, e))
      return {
        "gpu_status": "unknown",
        "selected_backend": "software",
        "capabilities": {},
        "errors": ["snapshot_unreadable: %s" % e],
      }

  def increment_fallback_counter(self, from_tier: str, to_tier: str, reason: str) -> None:
    """Increment the per-(from_tier, to_tier, reason) fallback counter.

    Called by ``MediaProcessor._attempt_ladder`` (wired up by ``WorkerPool``
    when constructing the per-job processor). Thread-safe.

    Dual-writes to the Prometheus ``sma_fallback_transitions_total`` counter
    so ``/metrics`` reflects ladder activity. The in-memory dict still
    backs the ``/health`` ``fallback`` block until the per-job schema
    columns land and the dashboard moves entirely onto Prometheus.
    """
    key = (from_tier, to_tier, reason)
    with self._fallback_counters_lock:
      self.fallback_counters[key] = self.fallback_counters.get(key, 0) + 1
    metrics_prom.record_fallback_transition(from_tier, to_tier, reason)

  def fallback_summary(self) -> list[dict]:
    """Snapshot of fallback counters for /health rendering."""
    with self._fallback_counters_lock:
      return [{"from": from_tier, "to": to_tier, "reason": reason, "count": count} for (from_tier, to_tier, reason), count in sorted(self.fallback_counters.items())]

  def process_request(self, request, client_address):
    """Start a handler thread only while a connection slot is free; refuse the rest with 503.

    Runs on the serve_forever thread, so it never blocks waiting for a slot.
    """
    if not self._connection_slots.acquire(blocking=False):
      self._refuse_busy(request)
      return
    try:
      super().process_request(request, client_address)
    except BaseException:
      self._connection_slots.release()
      raise

  def process_request_thread(self, request, client_address):
    try:
      super().process_request_thread(request, client_address)
    finally:
      self._connection_slots.release()

  def handle_error(self, request, client_address):
    """Log a request that raised as one line: client address and exception class, never request content.

    Replaces socketserver's default, which prints a multi-line traceback to stderr outside logging.
    """
    exc_type = sys.exc_info()[0]
    name = exc_type.__name__ if exc_type is not None else "unknown error"
    host = client_address[0] if isinstance(client_address, (tuple, list)) and client_address else "unknown"
    if exc_type is not None and issubclass(exc_type, (ConnectionError, TimeoutError)):
      self.logger.debug("HTTP connection from %s ended early: %s" % (host, name))
      return
    self.logger.error("HTTP request from %s failed: %s" % (host, name))

  def _refuse_busy(self, request):
    """Answer an over-limit connection with a best-effort 503 and close it at once."""
    now = time.monotonic()
    if now - self._last_connection_limit_log >= CONNECTION_LIMIT_LOG_SECONDS:
      self._last_connection_limit_log = now
      self.logger.warning("HTTP connection limit (%d) reached; refusing new connections with 503" % self.max_connections)
    try:
      request.setblocking(False)
      request.send(_BUSY_RESPONSE)
    except OSError:
      pass
    self.shutdown_request(request)

  def notify_workers(self):
    """Wake all worker threads by setting each worker's individual event."""
    self.worker_pool.notify()

  def cancel_job(self, job_id):
    """Cancel a job by updating the DB and killing its process tree (if running).

    Returns True if the job was cancelled (either by killing a running process
    or by marking a pending job as cancelled in the database).
    """
    # Mark the row first so the worker's guarded complete/fail is discarded.
    cancelled = self.job_db.cancel_job(job_id)
    return self._stop_job_process(job_id) or cancelled

  def cancel_jobs(self, job_ids):
    """Cancel many jobs with one set-based DB update, then stop the processes of those that were running.

    Returns the ids cancelled (rows updated, or running processes stopped).
    """
    ids = list(job_ids)
    cancelled = set(self.job_db.cancel_jobs(ids))
    for job_id in ids:
      if self._stop_job_process(job_id):
        cancelled.add(job_id)
    return [j for j in ids if j in cancelled]

  def _stop_job_process(self, job_id):
    """Kill the process tree of a running job. Returns True when a process was found."""
    process = self._job_processes.get(job_id)
    if process is None:
      return False
    # Hand the kill to the owning worker's watchdog (kills manual.py and its
    # ffmpeg child); fall back to a background tree-kill if no worker owns it.
    pool = getattr(self, "worker_pool", None)
    handed_off = False
    if pool is not None:
      try:
        handed_off = pool.abort_job(job_id, ABORT_CANCELLED) is True
      except Exception:
        handed_off = False
    if not handed_off:
      threading.Thread(target=kill_process_tree, args=(process,), kwargs={"own_group": os.name == "posix"}, daemon=True, name="cancel-kill-%s" % job_id).start()
    return True

  def service_actions(self):
    """Called by serve_forever() each poll; periodically respawns dead workers."""
    now = time.monotonic()
    if now - getattr(self, "_last_liveness_check", 0.0) < WORKER_LIVENESS_CHECK_SECONDS:
      return
    self._last_liveness_check = now
    try:
      self.worker_pool.ensure_workers_alive()
    except Exception:
      self.logger.exception("Worker liveness check failed")

  def reload_config(self):
    """Reload sma-ng.yml in-place without stopping workers or active conversions.

    Serialized via ``self._reload_lock`` so the auto-watcher
    (``ConfigWatcherThread``) and a manual ``POST /reload`` cannot
    race on ``scanner_thread`` / ``recycle_cleaner_thread``
    reassignment below.
    """
    with self._reload_lock:
      return self._reload_config_locked()

  def _reprobe_hardware(self):
    """Check the hardware again, off this thread, after a configuration reload.

    A backend that failed is tried again, a backend newly used by a profile is tested for the first time, and a
    backend that passed is tested again only when its binary, device or ffmpeg directory changed. The previous
    result stands until the new one arrives, and a backend never tested is not advertised, so its jobs stay
    pending rather than going to an untested node. The ffmpeg directory is read when the check runs.
    """
    self._hardware_thread = start_hardware_check(
      self,
      self.path_config_manager,
      lambda: self._cli_ffmpeg_dir or self.path_config_manager.ffmpeg_dir,
      self.logger,
      name="hardware-reprobe",
    )

  def _reload_config_locked(self):
    if not self.path_config_manager._config_file:
      self.logger.warning("No daemon config file to reload.")
      return False

    self.logger.info("Reloading configuration from %s..." % self.path_config_manager._config_file)
    try:
      self.path_config_manager.load_config(self.path_config_manager._config_file)
    except Exception:
      self.logger.error("Configuration reload failed; keeping previous runtime settings.")
      return False

    # Re-apply runtime settings from CLI/config only. The auth settings are
    # swapped together as one AuthSettings snapshot, which each request reads
    # once, so a request never pairs an old key with new trusted networks (or
    # the reverse). The individual attributes mirror it for other readers.
    auth = AuthSettings(
      self._cli_api_key or self.path_config_manager.api_key,
      self._cli_basic_auth or self.path_config_manager.basic_auth,
      list(self.path_config_manager.trusted_networks or []),
      list(getattr(self.path_config_manager, "allowed_hosts", None) or []),
    )
    self.auth = auth
    self.api_key, self.basic_auth, self.trusted_networks, self.allowed_hosts = auth
    new_ffmpeg_dir = self._cli_ffmpeg_dir or self.path_config_manager.ffmpeg_dir
    self._reprobe_hardware()
    for worker in self.worker_pool._workers:
      worker.ffmpeg_dir = new_ffmpeg_dir
      worker.job_timeout_seconds = self.path_config_manager.job_timeout_seconds
      worker.progress_log_interval = self.path_config_manager.progress_log_interval

    # Restart scanner thread with updated scan_paths
    self.scanner_thread.stop()
    self.scanner_thread.join(timeout=5)
    self.scanner_thread = ScannerThread(
      scan_paths=self.path_config_manager.scan_paths,
      job_db=self.job_db,
      server=self,
      path_config_manager=self.path_config_manager,
      logger=self.logger,
    )
    self.scanner_thread.start()

    # Restart recycle-bin cleaner with updated settings
    self.recycle_cleaner_thread.stop()
    self.recycle_cleaner_thread.join(timeout=5)
    self.recycle_cleaner_thread = RecycleBinCleanerThread(
      path_config_manager=self.path_config_manager,
      max_age_days=self.path_config_manager.recycle_bin_max_age_days,
      min_free_gb=self.path_config_manager.recycle_bin_min_free_gb,
      interval_seconds=self.path_config_manager.recycle_bin_interval_seconds,
      logger=self.logger,
    )
    self.recycle_cleaner_thread.start()

    # Restart the storage janitor with updated settings.
    self.storage_janitor_thread.stop()
    self.storage_janitor_thread.join(timeout=5)
    self.storage_janitor_thread = StorageJanitorThread(
      output_directory=self.path_config_manager.output_directory,
      temp_extension=self.path_config_manager.temp_extension,
      interval_seconds=self.path_config_manager.storage_janitor_interval_seconds,
      max_age_seconds=self.path_config_manager.storage_janitor_max_age_seconds,
      node_id=self.node_id,
      logger=self.logger,
      smoke_test=self.path_config_manager.smoke_test,
    )
    self.storage_janitor_thread.start()

    # Restart library audit threads so a new audit_settings (paths, intervals,
    # skip_dirs) takes effect without a process restart.
    self.library_audit_thread.stop()
    self.library_audit_thread.join(timeout=5)
    self.library_audit_thread = LibraryAuditThread(
      job_db=self.job_db,
      path_config_manager=self.path_config_manager,
      server=self,
      node_id=self.node_id,
      logger=self.logger,
    )
    self.library_audit_thread.start()
    self.library_audit_worker_thread.stop()
    self.library_audit_worker_thread.join(timeout=5)
    self.library_audit_worker_thread = LibraryAuditWorkerThread(
      job_db=self.job_db,
      path_config_manager=self.path_config_manager,
      server=self,
      node_id=self.node_id,
      logger=self.logger,
    )
    self.library_audit_worker_thread.start()

    self.logger.info("Configuration reloaded.")
    return True

  def _drain_deadline_seconds(self):
    """Upper bound on how long shutdown/restart waits for in-flight jobs."""
    grace = getattr(getattr(self, "path_config_manager", None), "shutdown_grace_seconds", 0)
    if isinstance(grace, int) and not isinstance(grace, bool) and grace > 0:
      # Operator cap, kept below the compose stop_grace_period so jobs are
      # requeued before Docker's SIGKILL.
      return grace
    timeouts = [getattr(w, "job_timeout_seconds", 0) for w in getattr(self.worker_pool, "_workers", [])]
    timeouts = [t for t in timeouts if isinstance(t, int) and t > 0]
    if timeouts:
      return max(timeouts) + SHUTDOWN_DRAIN_GRACE_SECONDS
    return SHUTDOWN_MAX_DRAIN_SECONDS

  def _drain_workers(self, deadline_seconds):
    """Join worker threads until they exit or *deadline_seconds* elapses.

    At the deadline, in-flight conversions are killed (their jobs are left
    'running' so they are requeued) and the workers get a short final
    window to exit. Returns the list of workers still alive afterwards.
    """
    end = time.monotonic() + deadline_seconds
    active = [w for w in self.worker_pool._workers if w.is_alive()]
    while active and time.monotonic() < end:
      names = [str(w.worker_id) for w in active if w.current_job_id]
      if names:
        self.logger.info("Waiting for worker(s) %s to finish..." % ", ".join(names))
      for w in active:
        w.join(timeout=max(0.0, min(10.0, end - time.monotonic())))
      active = [w for w in active if w.is_alive()]
    if not active:
      return []
    self.logger.warning("Drain deadline of %ds reached; killing %d in-flight conversion(s) so they are requeued" % (deadline_seconds, len(active)))
    try:
      self.worker_pool.abort_all(ABORT_SHUTDOWN)
    except Exception:
      self.logger.exception("Failed to abort in-flight conversions at drain deadline")
    kill_end = time.monotonic() + SHUTDOWN_KILL_WAIT_SECONDS
    for w in active:
      w.join(timeout=max(0.0, kill_end - time.monotonic()))
    active = [w for w in active if w.is_alive()]
    if active:
      self.logger.warning("Worker(s) %s did not exit after kill; continuing anyway" % ", ".join(str(w.worker_id) for w in active))
    return active

  def _stop_and_drain(self, action):
    """Shared shutdown/restart sequence: stop threads, drain workers, go offline."""
    self.worker_pool.stop()
    # The heartbeat keeps running through the drain: stopping it first let
    # other nodes declare this node stale and requeue jobs that were still
    # converting. It is stopped once the workers have exited.
    self.scanner_thread.stop()
    self.recycle_cleaner_thread.stop()
    self.storage_janitor_thread.stop()
    self.library_audit_thread.stop()
    self.library_audit_worker_thread.stop()
    self.media_root_monitor.stop()
    if self.config_watcher_thread:
      self.config_watcher_thread.stop()

    self._drain_workers(self._drain_deadline_seconds())
    self.logger.info("All workers finished, %s." % action)
    self.heartbeat_thread.stop()

    # Mark this node offline in the cluster table. Do NOT remove the row —
    # that drops approval_status and the operator would have to re-approve
    # after every redeploy. delete_node remains available via the admin API
    # for genuine decommissions. mark_node_offline also requeues any jobs
    # still 'running' on this node (e.g. killed at the drain deadline).
    if self.job_db.is_distributed:
      try:
        self.job_db.mark_node_offline(self.node_id)
      except Exception as e:
        self.logger.warning("Could not mark this node offline during %s: %s" % (action, type(e).__name__))

    self.heartbeat_thread.join(timeout=5)
    self.scanner_thread.join(timeout=5)
    self.library_audit_thread.join(timeout=5)
    self.library_audit_worker_thread.join(timeout=5)

  def recovery_on_hold(self):
    """Whether stale-node recovery is on hold; true until the heartbeat thread, which starts after the workers, exists."""
    thread = getattr(self, "heartbeat_thread", None)
    return thread is None or thread.recovery_on_hold()

  def graceful_restart(self):
    """Drain active conversions, then stop serve_forever() for a re-exec.

    Runs on a helper thread (SIGHUP, /restart, cluster restart command), so
    it must not call execv itself: once serve_forever() returns the main
    thread exits and interpreter shutdown can kill this daemon thread before
    execv runs, leaving the process stopped instead of restarted. It sets
    ``restart_requested`` and main() calls exec_restart() on the main thread.
    """
    self.hardware.cancel()
    self.logger.info("Graceful restart — waiting for active conversions to finish...")
    self.restart_requested = True
    self._stop_and_drain("restarting")
    super().shutdown()

  def exec_restart(self):
    """Replace this process with a fresh daemon. Call from the main thread."""
    self.logger.info("Re-executing daemon process.")
    try:
      self.server_close()
    except Exception:
      self.logger.warning("Could not close the listening socket before restart", exc_info=True)
    # Flush every handler (including the buffered database log handler)
    # before execv replaces the process image and drops their buffers.
    logging.shutdown()
    os.execv(sys.executable, [sys.executable] + sys.argv)

  def shutdown(self):
    self.hardware.cancel()
    self.logger.info("Shutting down — waiting for active conversions to finish...")
    self._stop_and_drain("shutting down")
    super().shutdown()


def _first_line(text, limit=200):
  """The first non-empty line of ffmpeg's error output on one line: control characters removed, length-limited.

  The first line is the specific failure; the lines after it are usually a generic "Error opening output".
  """
  lines = [" ".join("".join(ch if ch.isprintable() else " " for ch in line).split()) for line in (text or "").splitlines()]
  lines = [line for line in lines if line]
  if not lines:
    return "no error output"
  return lines[0][:limit]


def start_hardware_check(server, path_config_manager, ffmpeg_dir, log, name="hardware-check", validate=None):
  """Run the hardware check on a daemon thread so neither serving nor a reload waits for it.

  Until it ends the node's backends are unknown, so it claims nothing that requires hardware. When it ends the
  result is stored and the workers are woken to look for the jobs that were waiting on it. A crash is caught
  and logged once, leaving a known empty result. *ffmpeg_dir* may be a callable, resolved when the check runs.
  """
  validate = validate or _validate_hwaccel

  def run():
    try:
      validate(path_config_manager, ffmpeg_dir, log, hardware=server.hardware)
    except Exception as exc:
      log.warning("Hardware check failed unexpectedly (%s). This node advertises no hardware." % type(exc).__name__)
      server.hardware.complete()
    finally:
      server.notify_workers()

  thread = threading.Thread(target=run, name=name, daemon=True)
  thread.start()
  return thread


def _validate_hwaccel(path_config_manager, ffmpeg_dir, logger, hardware=None):
  """Test-encode every hardware backend the config uses that has not passed with its current binary and device.

  A backend is used by base or a profile (see ``probe_targets``). Each user's merged config gives its ffmpeg
  binary (``converter.ffmpeg``) and device (``converter.hwdevices``), as conversions do, and each distinct pair
  is probed once. The backend is advertised only if every pair passed; a failed pair logs one warning naming
  the backend, the profiles that use it and the first line of ffmpeg's error. Results go to *hardware* (a
  ``NodeHardware``). A passed backend is not probed again unless a binary, device or *ffmpeg_dir* changed; a
  failed one is tried again on the next call (a config reload). The config and *ffmpeg_dir* (a value or a
  callable) are read after the check holds the probe lock, so a check that waited behind a newer one sees the
  current config. Returns the display value (the passing backends, comma-joined). Never raises. Each probe has
  a 15 second timeout.
  """
  hardware = hardware if hardware is not None else NodeHardware()

  def _probe(keyword, ffmpeg, device, names, env):
    """True when one binary and device pass the backend's test encode. One warning on any failure."""
    encoder = HWACCEL_ENCODERS[keyword]
    where = "profile(s) %s" % ", ".join(names)
    try:
      result = subprocess.run(probe_argv(keyword, ffmpeg, device), capture_output=True, env=env, timeout=15, text=True)
      if result.returncode != 0:
        hint = " If running in Docker, ensure /dev/dri is mounted and verify VAAPI in-container with 'vainfo'." if keyword in ("qsv", "vaapi") else ""
        logger.warning(
          "Hardware encoder '%s' does not appear to be available for %s, so this node will not advertise %s. ffmpeg said: %s. Check the driver, the device and converter.hwdevices.%s"
          % (encoder, where, keyword, _first_line(result.stderr or result.stdout), hint)
        )
        return False
      logger.info("Hardware encoder '%s' validated OK for %s%s" % (encoder, where, " on device '%s'" % device if device else ""))
      return True
    except FileNotFoundError:
      logger.warning("ffmpeg not found (%s) — cannot validate hardware encoder '%s' for %s" % (ffmpeg, encoder, where))
    except subprocess.TimeoutExpired:
      logger.warning("Hardware encoder probe for '%s' timed out for %s" % (encoder, where))
    except Exception as exc:
      logger.warning("Hardware encoder probe for '%s' failed for %s: %s" % (encoder, where, type(exc).__name__))
    return False

  with hardware.probe_lock:
    directory = ffmpeg_dir() if callable(ffmpeg_dir) else ffmpeg_dir
    env = os.environ.copy()
    if directory:
      env["PATH"] = directory + os.pathsep + env.get("PATH", "")
    try:
      cfg = getattr(path_config_manager, "_cfg", None)
      if cfg is None:
        for config_path in path_config_manager.get_all_configs():
          if config_path and os.path.exists(config_path):
            cfg = ConfigLoader(logger=logger).load(config_path)
            break
      targets = probe_targets(cfg, ConfigLoader(logger=logger), logger) if cfg is not None else {}
    except Exception as exc:
      logger.warning("Hardware check skipped: the config could not be loaded (%s). This node advertises no hardware." % type(exc).__name__)
      targets = {}

    for keyword, pairs in targets.items():
      if hardware.cancelled():
        return hardware.display()
      signature = (directory or "", tuple(sorted((ffmpeg, device or "") for ffmpeg, device in pairs)))
      if hardware.needs_probe(keyword, signature):
        passed = bool(pairs)  # no pairs: a profile that requires it could not be merged
        for (ffmpeg, device), names in pairs.items():
          if hardware.cancelled():
            return hardware.display()
          passed = _probe(keyword, ffmpeg, device, names, env) and passed
        hardware.record(keyword, passed, signature)
    if not hardware.cancelled():
      hardware.complete()
    return hardware.display()
