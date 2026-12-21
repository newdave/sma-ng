#!/opt/sma/venv/bin/python3
"""
SMA-NG Daemon - HTTP webhook server for triggering media conversions.

Listens for HTTP POST requests containing absolute file/directory paths
and spawns conversion processes using manual.py.

Features:
- Path-based configuration selection via sma-ng.yml Daemon section
- Per-config logging to separate files in logs/ directory
- Only one process per config runs at a time (others queue)
- SQLite or PostgreSQL persistence for job queue (survives restarts)
- API key authentication for webhook endpoints

Usage:
    python daemon.py                    # Uses default settings
    python daemon.py --port 8585        # Override port
    python daemon.py --host 0.0.0.0     # Listen on all interfaces
    python daemon.py --api-key SECRET   # Require API key for requests
"""

import argparse
import logging
import os
import signal
import sys
import threading

from resources.daemon import (
  STATUS_COMPLETED,  # pyright: ignore[reportUnusedImport]  # re-exported for tests
  STATUS_FAILED,  # pyright: ignore[reportUnusedImport]
  STATUS_PENDING,  # pyright: ignore[reportUnusedImport]
  STATUS_RUNNING,  # pyright: ignore[reportUnusedImport]
  ConfigLockManager,
  ConfigLogManager,
  DaemonServer,
  PathConfigManager,
  PostgreSQLJobDatabase,
  SQLiteJobDatabase,
  WebhookHandler,
  _inline,  # pyright: ignore[reportUnusedImport]  # re-exported for tests
  _load_dashboard_html,  # pyright: ignore[reportUnusedImport]
  _render_markdown_to_html,  # pyright: ignore[reportUnusedImport]
)
from resources.daemon.constants import LOGS_DIR, SCRIPT_DIR
from resources.daemon.db import redact_db_url
from resources.daemon.server import _validate_hwaccel
from resources.log import getLogger
from resources.version import version_string

# Main daemon logger
log = getLogger("DAEMON")

_SMOKE_TEST_FIXTURE = os.path.join(SCRIPT_DIR, "tests", "fixtures", "test1.mkv")
DEFAULT_DAEMON_CONFIG = os.path.join(SCRIPT_DIR, "config", "sma-ng.yml")

# Fallbacks used only when neither the CLI nor sma-ng.yml supplies a value
# (e.g. a PathConfigManager without a loaded config tree).
_DEFAULT_HEARTBEAT_INTERVAL = 30
_DEFAULT_STALE_SECONDS = 120


def _resolve_setting(cli_value, path_config_manager, name, default):
  """Resolve a daemon setting: CLI flag > ``daemon.<name>`` in sma-ng.yml > *default*.

  ``cli_value`` is None when the flag was not given, so an explicit ``0``
  on the command line still overrides the config file.
  """
  if cli_value is not None:
    return cli_value
  cfg = getattr(path_config_manager, "_cfg", None)
  daemon_cfg = getattr(cfg, "daemon", None)
  value = getattr(daemon_cfg, name, None) if daemon_cfg is not None else None
  if isinstance(value, int) and not isinstance(value, bool):
    return value
  value = getattr(path_config_manager, name, None)
  if isinstance(value, int) and not isinstance(value, bool):
    return value
  return default


def _log_host_allow_list(log, allowed_hosts, keyless_possible):
  """Log the Host allow-list size, or warn once that keyless access is open to DNS rebinding."""
  if allowed_hosts:
    log.info("Host allow-list: %d name(s)" % len(allowed_hosts))
  elif keyless_possible:
    log.warning("Keyless access is open to DNS rebinding: set daemon.allowed-hosts to the host names clients use (see docs/daemon.md)")


def _create_job_database(db_url, logger, workers=4):
  """Create the configured job database backend.

  The PostgreSQL connection pool is sized from *workers* so every worker and
  daemon thread can hold a connection at once.
  """
  # Labels are logged: never include credentials from the URL.
  if db_url.startswith("sqlite:"):
    return SQLiteJobDatabase(db_url, logger=logger), "SQLite: %s" % redact_db_url(db_url)
  return PostgreSQLJobDatabase(db_url, logger=logger, workers=workers), "PostgreSQL: %s" % redact_db_url(db_url)


def run_smoke_test(path_config_manager, ffmpeg_dir, logger):
  """Run a dry-run option-generation check against every configured config.

  Uses MediaProcessor.jsonDump() which runs ffprobe on the fixture file and
  builds the full FFmpeg command string, but does not execute FFmpeg.  Exits
  with code 1 if any config fails so the container start aborts.

  Args:
      path_config_manager: PathConfigManager with the loaded daemon configuration.
      ffmpeg_dir: Optional directory to prepend to PATH for ffprobe.
      logger: Logger instance.
  """
  fixture = _SMOKE_TEST_FIXTURE
  if not os.path.exists(fixture):
    logger.warning("Smoke test fixture not found, skipping: %s" % fixture)
    return

  if ffmpeg_dir:
    os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")

  from resources.mediaprocessor import MediaProcessor
  from resources.readsettings import ReadSettings

  configs = path_config_manager.get_all_configs()
  failed = []

  logger.info("Running startup smoke test against %d config(s)..." % len(configs))
  for config_path in sorted(configs):
    label = os.path.basename(config_path)
    if not os.path.exists(config_path):
      logger.warning("  [SKIP] %s — config file not found" % label)
      continue
    try:
      settings = ReadSettings(configFile=config_path)
      mp = MediaProcessor(settings, logger=logger)
      dump = mp.jsonDump(fixture)
      import json as _json

      parsed = _json.loads(dump)
      output = parsed.get("output", {})
      video_codec = output.get("video", {}).get("codec", "") if isinstance(output, dict) else ""
      logger.info("  [OK]   %s  (video -> %s)" % (label, video_codec or "copy/bypass"))
    except Exception:
      logger.exception("  [FAIL] %s — smoke test raised an exception" % label)
      failed.append(label)

  if failed:
    logger.error("Smoke test FAILED for %d config(s): %s" % (len(failed), ", ".join(failed)))
    sys.exit(1)

  logger.info("Smoke test passed.")


def _start_hardware_check(server, path_config_manager, ffmpeg_dir, log):
  """Run the hardware check on a daemon thread so HTTP and the signal handlers do not wait for it.

  Until it ends the node's backends are unknown, so it claims nothing that requires hardware. When it ends the
  result is stored and the workers are woken to look for the jobs that were waiting on it.
  """

  def run():
    try:
      server.detected_hwaccel = _validate_hwaccel(path_config_manager, ffmpeg_dir, log, hardware=server.hardware)
    except Exception as exc:
      log.warning("Hardware check failed unexpectedly (%s). This node advertises no hardware." % type(exc).__name__)
      server.hardware.complete()
    finally:
      server.notify_workers()

  thread = threading.Thread(target=run, name="hardware-check", daemon=True)
  thread.start()
  return thread


def main():
  """Parse CLI arguments, configure the daemon, and start the HTTP server.

  Resolves runtime options as CLI flag > ``daemon:`` section of
  ``sma-ng.yml`` > built-in default. The job database URL is only loaded from
  ``daemon.db_url`` in ``sma-ng.yml``. Initialises the job database backend,
  sets up per-config logging and concurrency locks,
  and then serves requests until interrupted.
  """
  parser = argparse.ArgumentParser(description="SMA-NG Daemon - HTTP webhook server for media conversion")
  parser.add_argument("--version", action="version", version=version_string())
  parser.add_argument("--host", default="127.0.0.1", help="Host to bind to (default: 127.0.0.1)")
  parser.add_argument("--port", type=int, default=8585, help="Port to listen on (default: 8585)")
  parser.add_argument("--workers", type=int, default=None, help="Number of worker threads (default: daemon.workers in sma-ng.yml, or 4 if unset)")
  parser.add_argument("-d", "--daemon-config", help="Path to daemon config file (defaults to sma-ng.yml)")
  parser.add_argument("--logs-dir", default=LOGS_DIR, help="Directory for per-config log files (default: logs/)")
  parser.add_argument(
    "--ffmpeg-dir", help="Directory containing ffmpeg and ffprobe binaries. Prepended to PATH for each conversion subprocess. If omitted, relies on PATH already containing the binaries."
  )
  parser.add_argument(
    "--heartbeat-interval",
    type=int,
    default=None,
    help="Seconds between cluster heartbeat updates (default: daemon.heartbeat-interval in sma-ng.yml, or 30). Only used with PostgreSQL backend.",
  )
  parser.add_argument(
    "--stale-seconds",
    type=int,
    default=None,
    help="Seconds without a heartbeat before a node is declared stale and its running jobs are requeued (default: daemon.stale-seconds in sma-ng.yml, or 120). Only used with PostgreSQL backend.",
  )
  parser.add_argument("--api-key", help="API key for authentication")
  parser.add_argument("--smoke-test", action="store_true", help="Run a dry-run option-generation check against all configured config files at startup, then exit with 0 on success or 1 on failure")
  parser.add_argument(
    "--job-timeout",
    type=int,
    default=None,
    metavar="SECONDS",
    help="Maximum seconds a conversion job may run before its process tree is killed and the job failed (0 = no timeout; default: daemon.job-timeout-seconds in sma-ng.yml).",
  )

  args = parser.parse_args()

  log.info("SMA-NG Daemon starting...")
  log.debug("Python %s" % sys.version)

  # Initialize managers
  config_log_manager = ConfigLogManager(args.logs_dir)
  path_config_manager = PathConfigManager(args.daemon_config, logger=log)

  # Resolve worker count: CLI flag > daemon.workers in sma-ng.yml > schema default.
  workers = args.workers if args.workers is not None else path_config_manager.workers
  config_lock_manager = ConfigLockManager(max_per_config=workers, logger=log)

  # Determine API key (priority: CLI arg > config file)
  api_key = args.api_key or path_config_manager.api_key

  # Determine Basic Auth credentials from config file.
  basic_auth = path_config_manager.basic_auth

  # Determine FFmpeg directory (priority: CLI --ffmpeg-dir > config file)
  ffmpeg_dir = args.ffmpeg_dir or path_config_manager.ffmpeg_dir

  # Determine job timeout (priority: CLI --job-timeout > config; 0 means no timeout).
  # `is not None` so an explicit `--job-timeout 0` disables a configured timeout.
  job_timeout_seconds = args.job_timeout if args.job_timeout is not None else path_config_manager.job_timeout_seconds
  heartbeat_interval = _resolve_setting(args.heartbeat_interval, path_config_manager, "heartbeat_interval", _DEFAULT_HEARTBEAT_INTERVAL)
  stale_seconds = _resolve_setting(args.stale_seconds, path_config_manager, "stale_seconds", _DEFAULT_STALE_SECONDS)
  progress_log_interval = path_config_manager.progress_log_interval

  # Run smoke test if requested via CLI or config.
  # --smoke-test on CLI: run check and exit (no DB/server needed — safe pre-flight).
  # smoke_test in config: run check then continue startup; exit 1 on failure.
  if args.smoke_test or path_config_manager.smoke_test:
    run_smoke_test(path_config_manager, ffmpeg_dir, log)
    if args.smoke_test:
      sys.exit(0)

  # Determine database from sma-ng.yml only.
  db_url = path_config_manager.db_url
  if not db_url:
    log.error("No database URL configured. Set daemon.db_url in sma-ng.yml (sqlite:////data/sma-ng.db for single-node Docker, or PostgreSQL for cluster mode).")
    sys.exit(1)
  job_db, db_label = _create_job_database(db_url, log, workers=workers)

  if job_db.is_distributed:
    from resources.daemon.db_log_handler import PostgreSQLLogHandler

    _db_log_handler = PostgreSQLLogHandler(
      job_db,
      path_config_manager.node_id,
      batch_size=50,
    )
    _db_log_handler.setLevel(logging.DEBUG)
    logging.getLogger("DAEMON").addHandler(_db_log_handler)

  log.info("Database: %s" % db_label)
  if ffmpeg_dir:
    log.debug("FFmpeg/FFprobe directory: %s" % ffmpeg_dir)
  log.debug("Heartbeat interval: %ds (stale after %ds)" % (heartbeat_interval, stale_seconds))
  log.debug("Logs directory: %s" % config_log_manager.logs_dir)
  from resources.daemon.constants import FFMPEG_STDERR_DIR

  log.info("FFmpeg failure stderr sidecars: %s" % FFMPEG_STDERR_DIR)
  if job_timeout_seconds:
    log.debug("Job timeout: %ds" % job_timeout_seconds)
  else:
    log.debug("Job timeout: disabled")
  trusted = list(getattr(path_config_manager, "trusted_networks", None) or [])
  exempt = "; %d trusted network(s) exempt: %s" % (len(trusted), ", ".join(str(n) for n in trusted)) if trusted else ""
  if api_key:
    log.info("Authentication: ENABLED (API key required%s)" % exempt)
  elif basic_auth:
    log.info("Authentication: ENABLED (HTTP Basic Auth required%s)" % exempt)
  else:
    log.info("Authentication: DISABLED (no credentials configured — suitable for use behind a reverse proxy)")
  _log_host_allow_list(log, list(getattr(path_config_manager, "allowed_hosts", None) or []), bool(trusted) or not (api_key or basic_auth))

  # Show config mappings
  log.debug("Config to log file mappings:")
  for config_path in path_config_manager.get_all_configs():
    log_file = config_log_manager.get_log_file(config_path)
    exists = "OK" if os.path.exists(config_path) else "MISSING"
    log.debug("  %s [%s] -> %s" % (config_path, exists, log_file))

  server_address = (args.host, args.port)

  try:
    server = DaemonServer(
      server_address,
      WebhookHandler,
      job_db,
      path_config_manager,
      config_log_manager,
      config_lock_manager,
      log,
      worker_count=workers,
      api_key=api_key,
      basic_auth=basic_auth,
      heartbeat_interval=heartbeat_interval,
      stale_seconds=stale_seconds,
      ffmpeg_dir=ffmpeg_dir,
      cli_api_key=args.api_key,
      cli_basic_auth=None,  # basic_auth is env/config only — no CLI exposure
      cli_ffmpeg_dir=args.ffmpeg_dir,
      job_timeout_seconds=job_timeout_seconds,
      progress_log_interval=progress_log_interval,
    )

    log.info("Listening on http://%s:%d" % (args.host, args.port))
    log.debug("Worker threads: %d" % workers)
    if path_config_manager.scan_paths:
      log.debug("Scheduled scans: %d path(s)" % len(path_config_manager.scan_paths))
      for sp in path_config_manager.scan_paths:
        rw = (" -> " + sp["rewrite_to"]) if sp.get("rewrite_to") else ""
        log.debug("  %s (every %ds)%s" % (sp["path"], sp.get("interval", 3600), rw))
    else:
      log.debug("Scheduled scans: none configured")
    log.debug("Endpoints:")
    log.debug("  POST /webhook/generic - Submit conversion job")
    log.debug("  GET  /health       - Health check with job stats")
    log.debug("  GET  /jobs         - List jobs (?status=pending&limit=50)")
    log.debug("  GET  /jobs/<id>    - Get specific job (includes progress when running)")
    log.debug("  POST /jobs/<id>/cancel  - Cancel a pending or running job")
    log.debug("  GET  /configs      - Show config mappings and status")
    log.debug("  GET  /stats        - Job statistics")
    log.debug("  POST /cleanup      - Remove old jobs (?days=30)")
    log.debug("  GET  /scan         - Check unscanned paths (?path=... for small lists)")
    log.debug("  POST /scan/filter  - Check unscanned paths (JSON body for large lists)")
    log.debug("  POST /scan/record  - Record paths as scanned")
    log.debug("  POST /reload       - Reload daemon config without stopping workers")
    log.debug("  POST /shutdown     - Graceful shutdown (waits for active conversions)")
    log.debug("  POST /restart      - Graceful restart (drains workers, then re-execs)")
    log.info("Ready to accept connections.")

    def _shutdown(signum, frame):
      log.info("Received signal %d, shutting down..." % signum)
      # shutdown() is blocking — run in a thread so the signal handler returns
      threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    def _restart(signum, frame):
      log.info("Received SIGHUP, initiating graceful restart...")
      threading.Thread(target=server.graceful_restart, daemon=True).start()

    signal.signal(signal.SIGHUP, _restart)

    # After the signal handlers, so a stop request during the check is honoured; serving does not wait for it.
    _start_hardware_check(server, path_config_manager, ffmpeg_dir, log)

    server.serve_forever()

    # graceful_restart() runs on a helper thread and only stops the loop;
    # the re-exec happens here so interpreter shutdown cannot pre-empt it.
    if server.restart_requested is True:
      server.exec_restart()

  except Exception as e:
    log.exception("Server error: %s" % e)
    sys.exit(1)


if __name__ == "__main__":
  main()
