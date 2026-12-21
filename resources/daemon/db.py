import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote, urlparse

from resources.daemon.constants import (
  AUDIT_RUN_COMPLETED,
  AUDIT_RUN_ENUMERATING,
  AUDIT_RUN_PROBING,
  AUDIT_RUN_QUEUED,
  AUDIT_UNIT_CLAIMED,
  AUDIT_UNIT_DONE,
  AUDIT_UNIT_ERROR,
  AUDIT_UNIT_PENDING,
  STATUS_CANCELLED,
  STATUS_COMPLETED,
  STATUS_FAILED,
  STATUS_OPEN,
  STATUS_PENDING,
  STATUS_RUNNING,
  resolve_node_id,
)
from resources.daemon.queueing import normalise_job_path
from resources.log import getLogger

log = getLogger("DAEMON")

# PostgreSQL pool sizing. Each worker can hold two connections at once (its own
# queries plus the job watchdog's status polls); the fixed share covers the
# heartbeat, scanner, both library-audit threads, the audit enumerate lock and
# HTTP request threads.
POOL_CONNECTIONS_PER_WORKER = 2
POOL_FIXED_CONNECTIONS = 8
# How long a caller waits for a free pooled connection before giving up.
POOL_WAIT_SECONDS = 30.0


class PoolTimeoutError(RuntimeError):
  """No pooled PostgreSQL connection became free within the wait limit."""


def pool_size_for_workers(workers):
  """PostgreSQL connections one daemon needs for *workers* worker threads."""
  return POOL_CONNECTIONS_PER_WORKER * max(int(workers or 0), 1) + POOL_FIXED_CONNECTIONS


def redact_db_url(db_url):
  """Return *db_url* without credentials, safe for logging.

  Keeps the scheme, host, port and database name; drops the username,
  password and query string (which may carry ``password=``/``sslkey=``).
  SQLite URLs carry no credentials and are returned as-is.
  """
  if not db_url:
    return ""
  text = str(db_url)
  if text.startswith("sqlite:"):
    return text
  try:
    parsed = urlparse(text)
  except ValueError:
    return "<unparseable database URL>"
  if not parsed.scheme or not parsed.netloc:
    # libpq key=value DSN or something else we can't safely trim.
    return "<redacted DSN>"
  try:
    host = parsed.hostname or ""
    port = parsed.port
  except ValueError:
    host, port = "", None
  if host and ":" in host:
    host = "[%s]" % host
  netloc = host + (":%d" % port if port else "")
  return "%s://%s%s" % (parsed.scheme, netloc, parsed.path or "")


# Cap stored ffmpeg stderr per job at 1 MiB. ffmpeg can emit unbounded
# stderr (e.g. on a tight retry loop or with -loglevel debug). Storing
# the raw blob would bloat the jobs row to the point of slowing
# unrelated queries; 1 MiB is enough to keep the encoder banner, the
# offending option line, and several hundred lines of context.
_FFMPEG_STDERR_MAX_BYTES = 1024 * 1024

_METRICS_WINDOW_MAP = {
  "24h": {"trunc": "hour", "filter": "24 hours", "series_offset": "23 hours", "step": "1 hour", "throughput_hours": 24.0},
  "7d": {"trunc": "day", "filter": "7 days", "series_offset": "6 days", "step": "1 day", "throughput_hours": 168.0},
  "30d": {"trunc": "day", "filter": "30 days", "series_offset": "29 days", "step": "1 day", "throughput_hours": 720.0},
}

# Additive `jobs` columns introduced by the metrics-expansion PRP. Both
# backends migrate idempotently using their backend-specific helpers; the
# Postgres type column accepts any text the backend understands.
# See docs/metrics.md for the operator-facing metrics reference.
_METRICS_EXPANSION_COLUMNS: tuple[tuple[str, str, str], ...] = (
  # (name,                        sqlite_type, postgres_type)
  ("encoder_backend", "TEXT", "TEXT"),
  ("encoder_name", "TEXT", "TEXT"),
  ("source_duration_seconds", "REAL", "DOUBLE PRECISION"),
  ("failure_category", "TEXT", "TEXT"),
  ("failure_cause", "TEXT", "TEXT"),
  ("source_video_codec", "TEXT", "TEXT"),
  ("source_video_width", "INTEGER", "INTEGER"),
  ("source_video_height", "INTEGER", "INTEGER"),
  ("source_audio_codec", "TEXT", "TEXT"),
  ("source_audio_channels", "INTEGER", "INTEGER"),
  ("source_hdr", "TEXT", "TEXT"),
  ("dest_video_codec", "TEXT", "TEXT"),
  ("dest_video_width", "INTEGER", "INTEGER"),
  ("dest_video_height", "INTEGER", "INTEGER"),
  ("dest_audio_codec", "TEXT", "TEXT"),
  ("dest_audio_channels", "INTEGER", "INTEGER"),
  ("dest_hdr", "TEXT", "TEXT"),
  ("request_source", "TEXT", "TEXT"),
  ("request_profile", "TEXT", "TEXT"),
)

# Per-job media telemetry columns written by complete_job/fail_job from the
# worker's parsed ``sma.job.summary`` event. Whitelisted: names are spliced
# into SQL, so only these may ever be assigned.
TELEMETRY_COLUMNS: tuple[str, ...] = (
  "source_video_codec",
  "source_video_width",
  "source_video_height",
  "source_audio_codec",
  "source_audio_channels",
  "source_hdr",
  "dest_video_codec",
  "dest_video_width",
  "dest_video_height",
  "dest_audio_codec",
  "dest_audio_channels",
  "dest_hdr",
)


def _telemetry_sets(telemetry, placeholder):
  """Return ``(sql_fragment, params)`` assigning the non-None telemetry values.

  The fragment is empty or starts with ``", "`` so it can be appended to an
  existing ``SET`` list. Unknown keys are ignored.
  """
  cols = [c for c in TELEMETRY_COLUMNS if telemetry and telemetry.get(c) is not None]
  return "".join(", %s = %s" % (c, placeholder) for c in cols), [telemetry[c] for c in cols]


# Job kinds and captured tool output for the sma CLI container runtime.
# Kept apart from _METRICS_EXPANSION_COLUMNS, whose tests pin its exact list.
_JOB_KIND_COLUMNS: tuple[tuple[str, str, str], ...] = (
  # (name,           sqlite_type,              postgres_type)
  ("kind", "TEXT DEFAULT 'convert'", "TEXT DEFAULT 'convert'"),
  ("output", "TEXT", "TEXT"),
  ("output_dropped", "INTEGER DEFAULT 0", "BIGINT DEFAULT 0"),
  # Random token set on every claim; a stale run of a requeued job cannot finalise a later claim.
  ("claim_token", "TEXT", "TEXT"),
)

# Keep the newest 1 MiB of a job's stdout (same budget as ffmpeg_stderr).
_JOB_OUTPUT_MAX_BYTES = 1024 * 1024

# Never returned by job list/detail responses; read through GET /jobs/{id}/output.
JOB_OUTPUT_COLUMNS = ("output", "output_dropped")

# Columns returned by job list responses. Explicit so the large text blobs
# (ffmpeg_stderr, output; up to 1 MiB each) never travel with a list query;
# read them through GET /jobs/{id}/ffmpeg-stderr and /jobs/{id}/output.
JOB_LIST_COLUMNS = (
  "id",
  "path",
  "config",
  "args",
  "status",
  "worker_id",
  "node_id",
  "error",
  "created_at",
  "started_at",
  "completed_at",
  "retry_count",
  "max_retries",
  "next_attempt_at",
  "priority",
  "input_size_bytes",
  "output_size_bytes",
  "kind",
  *(name for name, _sqlite, _pg in _METRICS_EXPANSION_COLUMNS),
)
_JOB_LIST_SELECT = ", ".join(JOB_LIST_COLUMNS)

# Columns the worker's status polls read; avoids SELECT * dragging the
# large text blobs (ffmpeg_stderr, output) over the wire every few seconds.
_JOB_STATUS_SELECT = "id, status, node_id, claim_token"


def _append_output_tail(old, text, dropped):
  """Return (kept_text, dropped_bytes) after appending *text*.

  Offsets are UTF-8 byte positions in the full output stream; when the
  stored text exceeds _JOB_OUTPUT_MAX_BYTES the head is cut on a character
  boundary and the cut bytes are added to *dropped*.
  """
  data = ((old or "") + text).encode("utf-8", errors="replace")
  dropped = int(dropped or 0)
  if len(data) <= _JOB_OUTPUT_MAX_BYTES:
    return data.decode("utf-8"), dropped
  kept = data[-_JOB_OUTPUT_MAX_BYTES:].decode("utf-8", errors="ignore")
  return kept, dropped + len(data) - len(kept.encode("utf-8"))


# Output is appended as rows in job_output_chunks rather than rewriting one
# growing blob on every flush; readers join the chunks and apply the cap.
# Chunks are trimmed (whole rows, oldest first) only once they exceed twice
# the cap, so the common append is a single small INSERT.
_JOB_OUTPUT_TRIM_FACTOR = 2


def _output_from_chunks(legacy, chunks, dropped):
  """Return (output, dropped_bytes) for a legacy blob plus chunk texts."""
  return _append_output_tail("".join([legacy or "", *chunks]), "", dropped)


def _escape_like(text):
  """Escape LIKE wildcards so a search term matches literally (use with ESCAPE '\\')."""
  return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_ID_BATCH = 500


def _id_batches(ids):
  """Split *ids* (or any list, e.g. paths) into batches far below SQLite's bound-variable limit."""
  return [ids[i : i + _ID_BATCH] for i in range(0, len(ids), _ID_BATCH)]


def _plan_output_read(dropped, legacy_len, chunk_sizes, offset):
  """Plan an incremental read of a job's output stream from byte *offset*.

  *chunk_sizes* are the stored chunk byte sizes oldest first. Returns ``(eff_dropped, total, need_from, first_chunk,
  use_legacy, piece_start)``: ``eff_dropped`` is what get_job_output reports as dropped (the stored tail is capped at
  _JOB_OUTPUT_MAX_BYTES), ``total`` the stream length, ``need_from`` the first byte to return, ``first_chunk`` the
  index of the first chunk to fetch and ``piece_start`` the stream position where the fetched data begins.
  """
  dropped = int(dropped or 0)
  full_len = legacy_len + sum(chunk_sizes)
  eff_dropped = dropped + max(0, full_len - _JOB_OUTPUT_MAX_BYTES)
  total = dropped + full_len
  need_from = max(offset, eff_dropped)
  if need_from >= total:
    return eff_dropped, total, total, len(chunk_sizes), False, total
  pos = dropped
  use_legacy = need_from < pos + legacy_len
  if use_legacy:
    return eff_dropped, total, need_from, 0, True, pos
  pos += legacy_len
  for index, size in enumerate(chunk_sizes):
    if need_from < pos + size:
      return eff_dropped, total, need_from, index, False, pos
    pos += size
  return eff_dropped, total, total, len(chunk_sizes), False, total


def _slice_output(text, piece_start, need_from):
  """Cut *text* (which begins at stream byte *piece_start*) to start at *need_from*; return (text, start)."""
  sliced = text.encode("utf-8", errors="replace")[max(need_from - piece_start, 0) :]
  kept = sliced.decode("utf-8", errors="ignore")
  return kept, need_from + len(sliced) - len(kept.encode("utf-8"))


def _chunks_to_trim(sizes):
  """Return how many leading chunk sizes can go while >= the cap remains."""
  remaining = sum(sizes)
  count = 0
  for size in sizes:
    if remaining - size < _JOB_OUTPUT_MAX_BYTES:
      break
    remaining -= size
    count += 1
  return count


def _chunk_size(text):
  return len(text.encode("utf-8", errors="replace"))


_SQLITE_OUTPUT_CHUNKS_DDL = """
  CREATE TABLE IF NOT EXISTS job_output_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    size INTEGER NOT NULL,
    text TEXT NOT NULL
  )
"""
_PG_OUTPUT_CHUNKS_DDL = """
  CREATE TABLE IF NOT EXISTS job_output_chunks (
    id BIGSERIAL PRIMARY KEY,
    job_id BIGINT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    size BIGINT NOT NULL,
    text TEXT NOT NULL
  )
"""
_OUTPUT_CHUNKS_INDEX_DDL = "CREATE INDEX IF NOT EXISTS idx_job_output_chunks_job ON job_output_chunks(job_id, id)"
# add_job, find_active_job and find_recent_completed_job look jobs up by path
# and status on every enqueue; without this each lookup scans the whole table.
_JOBS_PATH_STATUS_INDEX_DDL = "CREATE INDEX IF NOT EXISTS idx_jobs_path_status ON jobs(path, status)"


def _utc_now():
  return datetime.now(UTC).replace(microsecond=0).isoformat()


def _sqlite_path_from_url(db_url):
  parsed = urlparse(db_url)
  if parsed.scheme != "sqlite":
    raise ValueError("SQLite database URL must use sqlite:///path or sqlite:////absolute/path")
  if parsed.netloc and parsed.netloc != "localhost":
    raise ValueError("SQLite database URL must be local, got host: %s" % parsed.netloc)
  path = unquote(parsed.path or "")
  if not path:
    raise ValueError("SQLite database URL must include a file path")
  if parsed.netloc == "localhost":
    return path
  return path


# Stable 64-bit key for the per-claim advisory lock in Postgres. Chosen
# at random; any constant works as long as no other claim path picks the
# same value. Value: low 63 bits of sha1("sma-ng/profile-cap").
_CAP_ADVISORY_LOCK_KEY = 0x53_4D_41_43_41_50_4C_4B  # "SMACAPLK"


# Whitelisted ORDER BY clauses for the GET /jobs endpoint's ?sort= param.
# Mapping done via lookup table rather than string interpolation so the
# value can never reach the SQL planner unsanitised. Both backends share
# the same clauses since both schemas have the same columns.
_JOBS_SORT_CLAUSES: dict[str, str] = {
  "created": "ORDER BY created_at DESC",
  "created_asc": "ORDER BY created_at ASC",
  "priority": "ORDER BY priority DESC, created_at ASC",
  "profile": "ORDER BY request_profile IS NULL, request_profile ASC, created_at ASC",
  "library": "ORDER BY request_profile IS NULL, request_profile ASC, created_at ASC",
  "status": "ORDER BY status ASC, created_at DESC",
}


def _resolve_sort_clause(sort_key):
  """Return a safe ORDER BY clause for the GET /jobs endpoint.

  Unknown / None keys fall back to the historical default
  ``ORDER BY created_at DESC`` so an operator typoing ``sort=newest``
  doesn't see an error — they just get the same view as before. The
  set of accepted keys is :data:`_JOBS_SORT_CLAUSES`.
  """
  if not sort_key:
    return _JOBS_SORT_CLAUSES["created"]
  return _JOBS_SORT_CLAUSES.get(str(sort_key).lower(), _JOBS_SORT_CLAUSES["created"])


def _profile_from_args(args_payload):
  """Extract ``--profile <name>`` (or ``-p <name>``) from a job's ``args``.

  Accepts the DB-stored JSON string, a parsed list, or None. Returns the
  profile name or None when no profile flag is present. This is the
  bridge between legacy jobs queued before the ``request_profile`` column
  existed (or by the scanner thread, which does not set it) and the
  per-profile concurrency cap — without it the cap query never matches
  any running row, because every row's ``request_profile`` is NULL.
  """
  if not args_payload:
    return None
  try:
    args = json.loads(args_payload) if isinstance(args_payload, str) else args_payload
  except (json.JSONDecodeError, TypeError, ValueError):
    return None
  if not isinstance(args, list):
    return None
  for idx, val in enumerate(args):
    if val in ("--profile", "-p") and idx + 1 < len(args):
      candidate = args[idx + 1]
      if isinstance(candidate, str) and candidate:
        return candidate
  return None


def _row_get(row, key):
  """Tolerant accessor that works for sqlite3.Row and plain dicts (psycopg's dict_row rows)."""
  try:
    return row[key]
  except (KeyError, IndexError):
    return None


def _effective_profile(row):
  """Resolve a job row's effective profile: ``request_profile`` column,
  falling back to whatever ``--profile`` lives inside its ``args``."""
  rp = _row_get(row, "request_profile")
  if rp:
    return rp
  return _profile_from_args(_row_get(row, "args"))


def _profiles_at_cap(conn, profile_caps, *, is_sqlite):
  """Return the set of profile names whose running-job count already meets
  or exceeds the configured ``max_concurrent`` cap. The per-node
  ``max_concurrent_per_node`` cap is :func:`_profiles_at_node_cap`.

  ``profile_caps`` is the ``{profile: cap}`` dict produced by
  ``PathConfigManager.profile_concurrency_caps``. Empty/None → no caps,
  no work performed. The count is cluster-wide (we don't filter by
  ``node_id``) so the cap behaves the same on a single node and on a
  Postgres-backed multi-worker pool. Each running row's profile is
  resolved via :func:`_effective_profile` so jobs that pre-date the
  ``request_profile`` column still count — every ``status=running`` job
  on sma-master at the time this fix landed had ``request_profile=NULL``
  and the cap was silently a no-op for them.
  """
  if not profile_caps:
    return set()
  param_q = "?" if is_sqlite else "%s"
  sql = "SELECT request_profile, args FROM jobs WHERE status = " + param_q
  params = [STATUS_RUNNING]
  if is_sqlite:
    rows = conn.execute(sql, params).fetchall()
  else:
    with conn.cursor() as cur:
      cur.execute(sql, params)
      rows = cur.fetchall()
  running: dict[str, int] = {}
  for r in rows:
    prof = _effective_profile(r)
    if prof in profile_caps:
      running[prof] = running.get(prof, 0) + 1
  return {name for name, cap in profile_caps.items() if running.get(name, 0) >= cap}


def _running_profile_rows(conn, node_id, *, is_sqlite):
  """Return ``(request_profile, args)`` for running jobs on *node_id*.

  Rows with a NULL ``node_id`` have no known owner, so they count for every
  node (the old cluster-wide behaviour for them). ``node_id=None`` counts
  every running job.
  """
  param_q = "?" if is_sqlite else "%s"
  sql = "SELECT request_profile, args FROM jobs WHERE status = " + param_q
  params = [STATUS_RUNNING]
  if node_id is not None:
    sql += " AND (node_id = " + param_q + " OR node_id IS NULL)"
    params.append(node_id)
  if is_sqlite:
    return conn.execute(sql, params).fetchall()
  with conn.cursor() as cur:
    cur.execute(sql, params)
    return cur.fetchall()


def _profiles_at_node_cap(conn, node_caps, node_id, *, is_sqlite):
  """Return the set of profile names whose running-job count on *node_id*
  already meets or exceeds the configured ``max_concurrent_per_node`` cap.

  ``node_caps`` is the ``{profile: cap}`` dict produced by
  ``PathConfigManager.profile_node_concurrency_caps``. Empty/None → no
  work performed. Only this node's running jobs count (see
  :func:`_running_profile_rows`); the cluster-wide ``max_concurrent`` cap
  is :func:`_profiles_at_cap`.
  """
  if not node_caps:
    return set()
  running: dict[str, int] = {}
  for r in _running_profile_rows(conn, node_id, is_sqlite=is_sqlite):
    prof = _effective_profile(r)
    if prof in node_caps:
      running[prof] = running.get(prof, 0) + 1
  return {name for name, cap in node_caps.items() if running.get(name, 0) >= cap}


def _budget_exhausted_profiles(conn, profile_costs, budget, *, is_sqlite, node_id=None):
  """Return the set of profile names whose ``concurrency-cost`` would
  push the running cost-sum on *node_id* over ``budget`` if claimed now.

  ``profile_costs`` is the ``{profile: cost}`` dict produced by
  :meth:`resources.daemon.config.PathConfigManager.profile_concurrency_costs`.
  ``budget`` is the per-node integer ceiling, so only jobs running on the
  claiming node count; ``node_id=None`` counts every running job. Empty/None
  costs or non-positive budget → no work performed; returns an empty set so
  the caller can union with ``_profiles_at_cap`` and skip the filter when
  neither cap mechanism applies.

  Counts every running row's cost using :func:`_effective_profile` so
  legacy NULL-``request_profile`` rows contribute. Rows whose effective
  profile isn't in ``profile_costs`` count as cost=1 — same as the schema
  default; matches the operator mental model that "an unweighted job still
  occupies a slot". Rows with a NULL ``node_id`` count for every node.
  """
  if not profile_costs or not budget or budget <= 0:
    return set()
  running_total = 0
  for r in _running_profile_rows(conn, node_id, is_sqlite=is_sqlite):
    prof = _effective_profile(r)
    running_total += int(profile_costs.get(prof, 1))
  remaining = int(budget) - running_total
  return {name for name, cost in profile_costs.items() if int(cost) > remaining}


def _with_claim_token(job, claim_token):
  """Stamp the token this claim wrote onto the re-read row.

  The re-read happens after the claim commits, so a requeue plus re-claim in
  between would hand this worker the other claim's token.
  """
  if job is not None:
    job["claim_token"] = claim_token
  return job


def _priority_weight_sql_clause(profile_weights, *, is_sqlite):
  """Return ``(sql_expression, [bound_params])`` for the additive
  priority-weight expression used in the ``claim_next_job`` ORDER BY.

  When no non-zero weights are configured, returns ``("priority", [])``
  so the emitted SQL is byte-identical to today's pre-weighted claim
  ordering (just ``ORDER BY priority DESC, created_at ASC``).

  Otherwise emits ``(priority + CASE request_profile WHEN ? THEN ?
  ... ELSE 0 END)``. Profile names + weights are passed as bound
  parameters — never string-interpolated — so operator-controlled
  config can't leak into the SQL planner.
  """
  if not profile_weights:
    return "priority", []
  non_zero = {k: int(v) for k, v in profile_weights.items() if v}
  if not non_zero:
    return "priority", []
  qmark = "?" if is_sqlite else "%s"
  whens = " ".join("WHEN " + qmark + " THEN " + qmark for _ in non_zero)
  expr = "(priority + CASE request_profile " + whens + " ELSE 0 END)"
  params: list = []
  for name, weight in non_zero.items():
    params.append(name)
    params.append(int(weight))
  return expr, params


def _backfill_one_request_profile(conn, job_id, *, is_sqlite):
  """Backfill ``request_profile`` for a single job from its ``args``.

  Idempotent: only updates rows whose ``request_profile`` is currently
  NULL and whose args parse to a profile string. Called from every
  requeue / retry path so a row that came in legacy-style (no
  request_profile, profile only in args) gets healed the moment it
  re-enters the pending queue — without this the per-profile cap will
  silently no-op against requeued failures forever.
  """
  param_q = "?" if is_sqlite else "%s"
  select_sql = "SELECT args FROM jobs WHERE id = " + param_q + " AND request_profile IS NULL"
  update_sql = "UPDATE jobs SET request_profile = " + param_q + " WHERE id = " + param_q + " AND request_profile IS NULL"
  if is_sqlite:
    row = conn.execute(select_sql, (job_id,)).fetchone()
    if not row:
      return False
    prof = _profile_from_args(_row_get(row, "args"))
    if not prof:
      return False
    conn.execute(update_sql, (prof, job_id))
    return True
  with conn.cursor() as cur:
    cur.execute(select_sql, (job_id,))
    row = cur.fetchone()
    if not row:
      return False
    prof = _profile_from_args(_row_get(row, "args"))
    if not prof:
      return False
    cur.execute(update_sql, (prof, job_id))
    return True


def _backfill_request_profile(conn, *, is_sqlite, logger=None):
  """Populate ``request_profile`` for rows where it is NULL but the
  ``args`` column carries a ``--profile <name>`` flag.

  Runs once at daemon startup as part of ``_init_db``. Idempotent — only
  touches rows that are currently NULL and whose args parse to a profile
  string. Without this backfill the per-profile concurrency cap silently
  no-ops against every job queued before the metrics-expansion landed.
  """
  param_q = "?" if is_sqlite else "%s"
  sql = "SELECT id, args FROM jobs WHERE request_profile IS NULL AND args IS NOT NULL AND args <> ''"
  if is_sqlite:
    rows = conn.execute(sql).fetchall()
  else:
    with conn.cursor() as cur:
      cur.execute(sql)
      rows = cur.fetchall()
  updates: list[tuple[str, int]] = []
  for r in rows:
    prof = _profile_from_args(r["args"])
    if prof:
      updates.append((prof, int(r["id"])))
  if not updates:
    return 0
  update_sql = "UPDATE jobs SET request_profile = " + param_q + " WHERE id = " + param_q + " AND request_profile IS NULL"
  if is_sqlite:
    for prof, job_id in updates:
      conn.execute(update_sql, (prof, job_id))
  else:
    with conn.cursor() as cur:
      for prof, job_id in updates:
        cur.execute(update_sql, (prof, job_id))
  if logger is not None:
    logger.info("Backfilled request_profile for %d legacy jobs from --profile args" % len(updates))
  return len(updates)


# claim_token value meaning "this run holds no token": the row must carry none either.
# None (the default) means the caller does not check the token at all (admin cancel, node recovery).
NO_CLAIM_TOKEN = ""  # nosec B105 - sentinel, not a credential


def _owner_guard(node_id, placeholder, claim_token=None):
  """SQL fragment restricting an UPDATE to rows still claimed by *node_id*.

  Rows with a NULL node_id (legacy start_job path) are accepted. When
  *claim_token* is given the row must also carry exactly that token, so a
  stale run cannot finalise a job another worker on the same node re-claimed
  after a requeue. NO_CLAIM_TOKEN requires the row to carry no token; None
  skips the token check.
  """
  sql = ""
  params = ()
  if node_id:
    sql += " AND (node_id IS NULL OR node_id = %s)" % placeholder
    params += (node_id,)
  if claim_token is None:
    pass
  elif claim_token == NO_CLAIM_TOKEN:
    sql += " AND claim_token IS NULL"
  else:
    sql += " AND claim_token = %s" % placeholder
    params += (claim_token,)
  return sql, params


# Outcomes of hand_over_job: the job went back to pending for another node, no other node can
# take it (the caller fails it as before), or the row is no longer this run's (write nothing).
HANDOVER_DONE = "handed_over"
HANDOVER_NO_PEER = "no_peer"
HANDOVER_LOST = "lost"
HANDOVER_REASON = "Path not visible on a node; handed to another node"

# An approved peer with workers. Parameter: this node's id.
_PEER_SQL = "cn.node_id <> %s AND cn.approval_status = 'approved' AND cn.workers > 0"
# A peer that is not listed on the job (jobs.unavailable_nodes); no parameters.
_PEER_NOT_LISTED_SQL = " AND cn.node_id <> ALL(COALESCE(jobs.unavailable_nodes, ARRAY[]::text[]))"
# A peer that is up now, for the idle-peer skip: heard from within the stale limit and online, paused or draining.
# Parameters, in order: this node's id, the stale seconds.
DEFAULT_STALE_SECONDS = 120
_LIVE_PEER_SQL = _PEER_SQL + " AND cn.last_seen >= NOW() - make_interval(secs => %s)"
_ELIGIBLE_PEER_SQL = _LIVE_PEER_SQL + " AND cn.status IN ('online', 'paused', 'draining')" + _PEER_NOT_LISTED_SQL
# How long a job whose file this node cannot see waits for a peer that stopped reporting (a restart, an outage)
# but could run it, before any node may claim it and fail it (SMANG-139).
PEER_RETURN_SECONDS = 15 * 60
# A node records at most one claim attempt per WRITE seconds. An idle peer holds jobs back from busy nodes only
# while its last attempt is at most RECENT seconds old; workers poll about every 5 seconds (SMANG-141).
CLAIM_ATTEMPT_WRITE_SECONDS = 5
CLAIM_ATTEMPT_RECENT_SECONDS = 30
# True when jobs.path is a root or lies below it, compared on path boundaries with no LIKE, so
# a root named /media never covers /media2 and % or _ in a path are ordinary characters.
_PATH_UNDER_ROOT_SQL = "(jobs.path = r OR left(jobs.path, length(r) + 1) = r || '/')"
# A peer that does not report the job's root missing. Appended to the eligible-peer test; no parameters.
_PEER_SEES_PATH_SQL = " AND NOT EXISTS (SELECT 1 FROM unnest(COALESCE(cn.missing_roots, ARRAY[]::text[])) AS r WHERE " + _PATH_UNDER_ROOT_SQL + ")"

# The profile a jobs row runs under (SMANG-140): request_profile, else the --profile / -p value inside its args,
# the same fallback as _effective_profile. A text pattern, not a JSON cast, so a malformed args value gives NULL
# instead of an error that would stall every claim.
_JOB_PROFILE_SQL = r"""COALESCE(NULLIF(jobs.request_profile, ''), substring(jobs.args from '"(?:--profile|-p)"\s*,\s*"([^"]+)"'))"""
# The hardware backend a job needs, from a JSON {profile: backend} parameter; NULL when its profile needs none.
_JOB_REQUIRED_BACKEND_SQL = "(%s::jsonb ->> " + _JOB_PROFILE_SQL + ")"
# A peer that can run the job's required backend: it advertises it. A NULL column (an older node) is unknown
# and does not count; a job that needs nothing is open to every peer. That needs its own test, because
# NULL = ANY('{}') is FALSE, not NULL. Appended to a peer test only when some profile requires hardware, with
# the JSON as the last parameter.
_PEER_CAN_RUN_SQL = " AND (SELECT q.b IS NULL OR q.b = ANY(COALESCE(cn.hwaccel_backends, ARRAY[]::text[])) FROM (SELECT " + _JOB_REQUIRED_BACKEND_SQL + " AS b) q)"


def _eligible_peer(node_id, stale_seconds, profile_hardware):
  """Return ``(sql, params)`` for the eligible-peer test: _ELIGIBLE_PEER_SQL plus, when some profile requires
  hardware, a peer that cannot run the job's required backend does not count (SMANG-140)."""
  if not profile_hardware:
    return _ELIGIBLE_PEER_SQL, (node_id, _stale_or_default(stale_seconds))
  return _ELIGIBLE_PEER_SQL + _PEER_CAN_RUN_SQL, (node_id, _stale_or_default(stale_seconds), json.dumps(profile_hardware, sort_keys=True))


def _returning_peer(node_id, recovery_on_hold, profile_hardware):
  """Return ``(sql, params)`` for a peer worth waiting for when this node cannot see a job's file (SMANG-139).

  It is approved, has workers, is not listed on the job, last reported the job's root as present, can run the
  required backend and was heard from within PEER_RETURN_SECONDS, whatever its status: a restarting node is
  offline for a while. While *recovery_on_hold* is true this node's own view of the cluster is not settled
  (HeartbeatThread.recovery_on_hold), so a peer counts however old its last heartbeat is.
  """
  sql, params = _PEER_SQL + _PEER_NOT_LISTED_SQL + _PEER_SEES_PATH_SQL, (node_id,)
  if not recovery_on_hold:
    sql, params = sql + " AND cn.last_seen >= NOW() - make_interval(secs => %s)", (*params, PEER_RETURN_SECONDS)
  if profile_hardware:
    sql, params = sql + _PEER_CAN_RUN_SQL, (*params, json.dumps(profile_hardware, sort_keys=True))
  return sql, params


def _profiles_without_backend(profile_hardware, hardware_backends):
  """Profiles whose required backend this node does not advertise. Unknown backends (None) advertise nothing."""
  have = set(hardware_backends or ())
  return sorted(name for name, backend in (profile_hardware or {}).items() if backend not in have)


def _stale_or_default(stale_seconds):
  return DEFAULT_STALE_SECONDS if stale_seconds is None else stale_seconds


def _normalise_roots(roots):
  """Return *roots* as a sorted list of unique paths with no trailing slash; empty entries are dropped."""
  return sorted({str(r).rstrip("/") for r in (roots or ()) if r and str(r).rstrip("/")})


# Lifetime job totals (SMANG-45). Every path that deletes finished jobs adds the
# deleted rows, per status, to job_stats_archive in the same transaction, so
# /stats, /health and /api/metrics?window=all never go down when history is pruned.
# Pending and running rows are never archived: they did not finish.
ARCHIVED_STATUSES = (STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED)
_ARCHIVED_STATUS_SQL = "(%s)" % ", ".join("'%s'" % s for s in ARCHIVED_STATUSES)

_JOB_STATS_ARCHIVE_DDL = """
  CREATE TABLE IF NOT EXISTS job_stats_archive (
    status TEXT PRIMARY KEY,
    count BIGINT NOT NULL DEFAULT 0
  )
"""

_ARCHIVE_UPSERT_SQL = "INSERT INTO job_stats_archive (status, count) VALUES ({p}, {p}) ON CONFLICT (status) DO UPDATE SET count = job_stats_archive.count + excluded.count"

# Live counts plus archived counts per status, and the combined total.
_STATS_BY_STATUS_SQL = """
  SELECT status, CAST(SUM(count) AS BIGINT) AS count FROM (
    SELECT status, COUNT(*) AS count FROM jobs GROUP BY status
    UNION ALL
    SELECT status, count FROM job_stats_archive
  ) combined
  GROUP BY status
"""
_STATS_TOTAL_SQL = """
  SELECT CAST((SELECT COUNT(*) FROM jobs)
    + COALESCE((SELECT SUM(count) FROM job_stats_archive), 0) AS BIGINT) AS total
"""


def _sqlite_archiving_delete(conn, where_sql, params=()):
  """Archive the finished rows matching *where_sql*, then delete every matching row.

  Both statements run inside the caller's transaction (and the database lock),
  so the archive and the DELETE commit or roll back together. Returns the
  number of rows deleted.
  """
  where = " WHERE %s" % where_sql if where_sql else ""
  conn.execute(
    "INSERT INTO job_stats_archive (status, count) "
    "SELECT status, COUNT(*) FROM jobs%s%s status IN %s GROUP BY status "
    "ON CONFLICT (status) DO UPDATE SET count = job_stats_archive.count + excluded.count" % (where, " AND" if where else " WHERE", _ARCHIVED_STATUS_SQL),
    params,
  )
  return conn.execute("DELETE FROM jobs%s" % where, params).rowcount


def _pg_archiving_delete_sql(where_sql):
  """One PostgreSQL statement that deletes jobs and archives the finished ones.

  The archive INSERT reads the DELETE's RETURNING rows, so it counts exactly
  the rows this statement removed, atomically. The statement returns one row
  per deleted job (column ``id``), so ``cursor.rowcount`` is the delete count.
  """
  where = " WHERE %s" % where_sql if where_sql else ""
  return (
    "WITH deleted AS (DELETE FROM jobs%s RETURNING id, status), "
    "archived AS (INSERT INTO job_stats_archive (status, count) "
    "SELECT status, COUNT(*) FROM deleted WHERE status IN %s GROUP BY status "
    "ON CONFLICT (status) DO UPDATE SET count = job_stats_archive.count + EXCLUDED.count) "
    "SELECT id FROM deleted" % (where, _ARCHIVED_STATUS_SQL)
  )


def validate_archive_counts(counts):
  """Return *counts* as {status: int} or raise ValueError.

  Accepts only a non-empty dict whose keys are finished statuses and whose
  values are non-negative integers (bools rejected).
  """
  if not isinstance(counts, dict) or not counts:
    raise ValueError('body must be a non-empty JSON object such as {"completed": 100}')
  clean = {}
  for status, value in counts.items():
    if status not in ARCHIVED_STATUSES:
      raise ValueError("unknown status %r: allowed keys are %s" % (status, ", ".join(ARCHIVED_STATUSES)))
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
      raise ValueError("%s must be a non-negative integer" % status)
    clean[status] = value
  return clean


class SQLiteJobDatabase:
  """SQLite-backed job queue for single-node deployments.

  This backend is intentionally local-only: it supports persistent jobs,
  scanner de-duplication, and local job controls, but does not expose
  distributed cluster coordination, cluster logs, or metrics.
  """

  is_distributed: bool = False

  def __init__(self, db_url, logger=None):
    self.db_url = db_url
    self.path = _sqlite_path_from_url(db_url)
    self.log = logger or log
    self._node_id = resolve_node_id()
    self._lock = threading.RLock()
    os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
    self._conn_obj = sqlite3.connect(self.path, check_same_thread=False)
    self._conn_obj.row_factory = sqlite3.Row
    self._conn_obj.execute("PRAGMA journal_mode=WAL")
    self._conn_obj.execute("PRAGMA foreign_keys=ON")
    self._init_db()

  @contextmanager
  def _conn(self):
    with self._lock:
      try:
        yield self._conn_obj
        self._conn_obj.commit()
      except Exception:
        self._conn_obj.rollback()
        raise

  def close(self):
    self._conn_obj.close()

  def _init_db(self):
    with self._conn() as conn:
      conn.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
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
          output_size_bytes INTEGER,
          ffmpeg_stderr TEXT,
          encoder_backend TEXT,
          encoder_name TEXT,
          source_duration_seconds REAL,
          failure_category TEXT,
          failure_cause TEXT,
          source_video_codec TEXT,
          source_video_width INTEGER,
          source_video_height INTEGER,
          source_audio_codec TEXT,
          source_audio_channels INTEGER,
          source_hdr TEXT,
          dest_video_codec TEXT,
          dest_video_width INTEGER,
          dest_video_height INTEGER,
          dest_audio_codec TEXT,
          dest_audio_channels INTEGER,
          dest_hdr TEXT,
          request_source TEXT,
          request_profile TEXT
        )
      """)
      # Idempotent migration: older deployments may already have a `jobs`
      # table created before ffmpeg_stderr existed. PRAGMA table_info is
      # the SQLite-portable way to introspect schema without an ALTER race.
      existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
      if "ffmpeg_stderr" not in existing_cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN ffmpeg_stderr TEXT")
      for col_name, sqlite_type, _pg_type in _METRICS_EXPANSION_COLUMNS + _JOB_KIND_COLUMNS:
        if col_name not in existing_cols:
          conn.execute("ALTER TABLE jobs ADD COLUMN %s %s" % (col_name, sqlite_type))
      conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)")
      conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_config ON jobs(config)")
      conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at)")
      conn.execute(_JOBS_PATH_STATUS_INDEX_DDL)
      conn.execute("""
        CREATE TABLE IF NOT EXISTS scanned_files (
          path TEXT PRIMARY KEY,
          scanned_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
      """)
      conn.execute("""
        CREATE TABLE IF NOT EXISTS cluster_nodes (
          node_id TEXT PRIMARY KEY,
          host TEXT NOT NULL,
          workers INTEGER NOT NULL DEFAULT 0,
          last_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          status TEXT NOT NULL DEFAULT 'online',
          running_jobs INTEGER NOT NULL DEFAULT 0,
          pending_jobs INTEGER NOT NULL DEFAULT 0,
          version TEXT,
          hwaccel TEXT,
          node_name TEXT
        )
      """)
      node_cols = {row["name"] for row in conn.execute("PRAGMA table_info(cluster_nodes)").fetchall()}
      if "capabilities" not in node_cols:
        conn.execute("ALTER TABLE cluster_nodes ADD COLUMN capabilities TEXT")
      conn.execute(_JOB_STATS_ARCHIVE_DDL)
      conn.execute(_SQLITE_OUTPUT_CHUNKS_DDL)
      conn.execute(_OUTPUT_CHUNKS_INDEX_DDL)
      _backfill_request_profile(conn, is_sqlite=True, logger=self.log)
    self._reset_running_jobs()

  def _reset_running_jobs(self):
    """Requeue every running row at startup, whatever node_id claimed it.

    SQLite serves a single daemon, so no other node can own a running row.
    When the node id is not persisted (for example a read-only config mount),
    each restart gets a new id; filtering by it would leave the old rows
    running forever and block dedupe for their paths.
    """
    with self._conn() as conn:
      count = conn.execute(
        """
        UPDATE jobs
        SET status = ?, worker_id = NULL, node_id = NULL, started_at = NULL
        WHERE status = ?
        """,
        (STATUS_PENDING, STATUS_RUNNING),
      ).rowcount
      if count > 0:
        _backfill_request_profile(conn, is_sqlite=True)
    if count > 0:
      self.log.info("Reset %d interrupted jobs to pending" % count)

  def _requeue_running_jobs_for_node(self, node_id):
    with self._conn() as conn:
      cur = conn.execute(
        """
        UPDATE jobs
        SET status = ?, worker_id = NULL, node_id = NULL, started_at = NULL
        WHERE status = ? AND node_id = ?
        """,
        (STATUS_PENDING, STATUS_RUNNING, node_id),
      )
      # Heal NULL request_profile so the cap sees newly-pending rows.
      _backfill_request_profile(conn, is_sqlite=True)
      return cur.rowcount

  def add_job(self, path, config, args=None, max_retries=0, *, request_source=None, request_profile=None, kind="convert", priority=None, dedupe_window_seconds=0):
    args_json = json.dumps(args or [])
    kind = kind or "convert"
    path = normalise_job_path(path)
    with self._conn() as conn:
      row = conn.execute(
        "SELECT id FROM jobs WHERE path = ? AND COALESCE(kind, 'convert') = ? AND status IN (?, ?) LIMIT 1",
        (path, kind, STATUS_PENDING, STATUS_RUNNING),
      ).fetchone()
      if row:
        self.log.debug("Duplicate %s job for path: %s (existing job %d)" % (kind, path, row["id"]))
        return None
      if dedupe_window_seconds and dedupe_window_seconds > 0:
        cutoff = (datetime.now(UTC) - timedelta(seconds=dedupe_window_seconds)).replace(microsecond=0).isoformat()
        row = conn.execute(
          "SELECT id FROM jobs WHERE path = ? AND COALESCE(kind, 'convert') = ? AND status = ? AND completed_at >= ? LIMIT 1",
          (path, kind, STATUS_COMPLETED, cutoff),
        ).fetchone()
        if row:
          self.log.debug("Skipping %s job for recently completed path: %s (job %d)" % (kind, path, row["id"]))
          return None
      cur = conn.execute(
        "INSERT INTO jobs (path, config, args, status, max_retries, request_source, request_profile, kind, priority) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (path, config, args_json, STATUS_PENDING, max_retries, request_source, request_profile, kind, priority or 0),
      )
      job_id = cur.lastrowid
    self.log.debug("Added %s job %d: %s" % (kind, job_id, path))
    return job_id

  def find_active_job(self, path, kind="convert"):
    with self._conn() as conn:
      row = conn.execute(
        "SELECT * FROM jobs WHERE path = ? AND COALESCE(kind, 'convert') = ? AND status IN (?, ?) LIMIT 1",
        (normalise_job_path(path), kind or "convert", STATUS_PENDING, STATUS_RUNNING),
      ).fetchone()
      return dict(row) if row else None

  def find_recent_completed_job(self, path, kind="convert", window_seconds=0):
    """Find a job of *kind* for the path completed within *window_seconds*, if any."""
    if not window_seconds or window_seconds <= 0:
      return None
    cutoff = (datetime.now(UTC) - timedelta(seconds=window_seconds)).replace(microsecond=0).isoformat()
    with self._conn() as conn:
      row = conn.execute(
        "SELECT * FROM jobs WHERE path = ? AND COALESCE(kind, 'convert') = ? AND status = ? AND completed_at >= ? ORDER BY completed_at DESC LIMIT 1",
        (normalise_job_path(path), kind or "convert", STATUS_COMPLETED, cutoff),
      ).fetchone()
      return dict(row) if row else None

  def claim_next_job(
    self,
    worker_id,
    node_id,
    profile_caps=None,
    profile_costs=None,
    profile_weights=None,
    concurrency_budget=None,
    kinds=None,
    profile_node_caps=None,
    missing_roots=None,
    stale_seconds=None,
    profile_hardware=None,
    hardware_backends=None,
    recovery_on_hold=False,
  ):
    now = _utc_now()
    claim_token = uuid.uuid4().hex
    with self._conn() as conn:
      over_capped = _profiles_at_cap(conn, profile_caps, is_sqlite=True)
      over_node_cap = _profiles_at_node_cap(conn, profile_node_caps, node_id, is_sqlite=True)
      over_budget = _budget_exhausted_profiles(conn, profile_costs, concurrency_budget, is_sqlite=True, node_id=node_id)
      skip_profiles = over_capped | over_node_cap | over_budget
      priority_expr, priority_params = _priority_weight_sql_clause(profile_weights, is_sqlite=True)
      # A profile whose required backend this node lacks is skipped (SMANG-140). The profile comes from
      # request_profile or the --profile in args, which only Python can read, so then the candidates are
      # walked in order; with no such profile the first row is taken as before.
      lacking = set(_profiles_without_backend(profile_hardware, hardware_backends))
      params = [STATUS_PENDING, now]
      sql = """
        SELECT %s FROM jobs
        WHERE status = ? AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
      """ % ("id, request_profile, args" if lacking else "id")
      if skip_profiles:
        placeholders = ", ".join("?" for _ in skip_profiles)
        sql += " AND (request_profile IS NULL OR request_profile NOT IN (%s))" % placeholders
        params.extend(list(skip_profiles))
      if kinds:
        sql += " AND COALESCE(kind, 'convert') IN (%s)" % ", ".join("?" for _ in kinds)
        params.extend(list(kinds))
      sql += " ORDER BY " + priority_expr + " DESC, created_at ASC"
      params.extend(priority_params)
      if not lacking:
        sql += " LIMIT 1"
      row = next((r for r in conn.execute(sql, params) if _effective_profile(r) not in lacking), None)
      if row is None:
        return None
      job_id = row["id"]
      # Conditional claim: only a still-pending row is taken, and the rowcount proves it.
      cur = conn.execute(
        "UPDATE jobs SET status = ?, worker_id = ?, node_id = ?, started_at = ?, claim_token = ? WHERE id = ? AND status = ?",
        (STATUS_RUNNING, worker_id, node_id, now, claim_token, job_id, STATUS_PENDING),
      )
      if cur.rowcount == 0:
        return None
    return _with_claim_token(self.get_job(job_id), claim_token)

  def get_pending_jobs(self):
    with self._conn() as conn:
      return [dict(r) for r in conn.execute("SELECT * FROM jobs WHERE status = ? ORDER BY created_at ASC", (STATUS_PENDING,)).fetchall()]

  def get_next_pending_job(self):
    with self._conn() as conn:
      row = conn.execute("SELECT * FROM jobs WHERE status = ? ORDER BY created_at ASC LIMIT 1", (STATUS_PENDING,)).fetchone()
      return dict(row) if row else None

  def start_job(self, job_id, worker_id):
    with self._conn() as conn:
      conn.execute("UPDATE jobs SET status = ?, worker_id = ?, started_at = ? WHERE id = ?", (STATUS_RUNNING, worker_id, _utc_now(), job_id))
    self.log.debug("Job %d started by worker %d" % (job_id, worker_id))

  def complete_job(
    self,
    job_id,
    input_size=None,
    output_size=None,
    source_duration_seconds=None,
    encoder_backend=None,
    encoder_name=None,
    node_id=None,
    telemetry=None,
    claim_token=None,
  ):
    """Mark a running job completed. Returns False if the row was no longer
    running (cancelled/requeued) or, when *node_id* is given, is now owned
    by a different node — the caller's result is then discarded."""
    owner_sql, owner_params = _owner_guard(node_id, "?", claim_token)
    tel_sql, tel_params = _telemetry_sets(telemetry, "?")
    with self._conn() as conn:
      cur = conn.execute(
        """UPDATE jobs
              SET status = ?,
                  completed_at = ?,
                  input_size_bytes = ?,
                  output_size_bytes = ?,
                  source_duration_seconds = ?,
                  encoder_backend = ?,
                  encoder_name = ?"""
        + tel_sql
        + """
            WHERE id = ? AND status = ?"""
        + owner_sql,
        (
          STATUS_COMPLETED,
          _utc_now(),
          input_size,
          output_size,
          source_duration_seconds,
          encoder_backend,
          encoder_name,
          *tel_params,
          job_id,
          STATUS_RUNNING,
          *owner_params,
        ),
      )
      updated = cur.rowcount != 0
    if updated:
      self.log.debug("Job %d completed" % job_id)
    return updated

  def update_job_ffmpeg_stderr(self, job_id: int, stderr: str | None) -> None:
    """Store the full ffmpeg stderr blob for *job_id*.

    Truncates to ``_FFMPEG_STDERR_MAX_BYTES`` (keeping the tail, since
    the meaningful error is usually at the end of an ffmpeg run) so a
    runaway stderr doesn't blow up the row.
    """
    if stderr is None:
      return
    payload = stderr if isinstance(stderr, str) else str(stderr)
    encoded = payload.encode("utf-8", errors="replace")
    if len(encoded) > _FFMPEG_STDERR_MAX_BYTES:
      payload = encoded[-_FFMPEG_STDERR_MAX_BYTES:].decode("utf-8", errors="replace")
    with self._conn() as conn:
      conn.execute("UPDATE jobs SET ffmpeg_stderr = ? WHERE id = ?", (payload, job_id))

  def append_job_output(self, job_id, text):
    """Append tool stdout for *job_id* as one chunk row; readers keep the newest _JOB_OUTPUT_MAX_BYTES."""
    if not text:
      return
    size = _chunk_size(text)
    with self._conn() as conn:
      cur = conn.execute(
        "INSERT INTO job_output_chunks (job_id, size, text) SELECT id, ?, ? FROM jobs WHERE id = ?",
        (size, text, job_id),
      )
      if cur.rowcount < 1:
        return
      total = conn.execute("SELECT COALESCE(SUM(size), 0) FROM job_output_chunks WHERE job_id = ?", (job_id,)).fetchone()[0]
      if total <= _JOB_OUTPUT_MAX_BYTES * _JOB_OUTPUT_TRIM_FACTOR:
        return
      rows = conn.execute("SELECT id, size FROM job_output_chunks WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
      count = _chunks_to_trim([r["size"] for r in rows])
      if count:
        cut = rows[:count]
        conn.execute("DELETE FROM job_output_chunks WHERE job_id = ? AND id <= ?", (job_id, cut[-1]["id"]))
        conn.execute("UPDATE jobs SET output_dropped = COALESCE(output_dropped, 0) + ? WHERE id = ?", (sum(r["size"] for r in cut), job_id))

  def get_job_output_since(self, job_id, offset):
    """Return ``(text, start, dropped)`` for output at/after byte *offset*, or None when the job is missing.

    Only the chunks that cover the requested range are read, so polling a running job does not re-join the
    whole stored tail. *start* is the stream byte offset where *text* begins.
    """
    with self._conn() as conn:
      row = conn.execute("SELECT output_dropped, LENGTH(CAST(COALESCE(output, '') AS BLOB)) AS legacy_len, output FROM jobs WHERE id = ?", (job_id,)).fetchone()
      if row is None:
        return None
      metas = conn.execute("SELECT id, size FROM job_output_chunks WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
      eff_dropped, total, need_from, first, use_legacy, piece_start = _plan_output_read(row["output_dropped"], row["legacy_len"], [m["size"] for m in metas], offset)
      if need_from >= total:
        return "", total, eff_dropped
      parts = [row["output"] or ""] if use_legacy else []
      if first < len(metas):
        parts.extend(r["text"] for r in conn.execute("SELECT text FROM job_output_chunks WHERE job_id = ? AND id >= ? ORDER BY id", (job_id, metas[first]["id"])))
      text, start = _slice_output("".join(parts), piece_start, need_from)
      return text, start, eff_dropped

  def get_job_output(self, job_id):
    """Return (output, dropped_bytes) for *job_id*, or None when the job does not exist."""
    with self._conn() as conn:
      row = conn.execute("SELECT output, output_dropped FROM jobs WHERE id = ?", (job_id,)).fetchone()
      if row is None:
        return None
      chunks = [r["text"] for r in conn.execute("SELECT text FROM job_output_chunks WHERE job_id = ? ORDER BY id", (job_id,))]
      return _output_from_chunks(row["output"], chunks, row["output_dropped"])

  def nodes_missing_capability(self, capability, online_within_seconds=120):
    """Single-node SQLite deployments have no peers to gate on."""
    return []

  def count_pending_unrunnable(self, profile_hardware, hardware_backends=None, stale_seconds=None):
    """Count pending jobs whose required backend this single node does not advertise (*hardware_backends*)."""
    lacking = set(_profiles_without_backend(profile_hardware, hardware_backends))
    if not lacking:
      return 0
    with self._conn() as conn:
      rows = conn.execute("SELECT request_profile, args FROM jobs WHERE status = ?", (STATUS_PENDING,)).fetchall()
    return sum(1 for r in rows if _effective_profile(r) in lacking)

  def hand_over_job(self, job_id, unavailable_node, node_id=None, claim_token=None, recovery_on_hold=False, profile_hardware=None):
    """Single-node backend: there is no peer to hand a job to, so the caller fails it."""
    return HANDOVER_NO_PEER

  def defer_job(self, job_id, delay_seconds, reason=None, node_id=None, claim_token=None):
    """Push a running job back to pending with a delay, without bumping retry_count.

    Used by the worker's pre-ffmpeg gates (e.g. output-filesystem pressure)
    that want to defer the job instead of consuming a retry slot. Returns
    False without writing when the row is no longer running under the given
    node/claim token (a stale run must not reset a re-claimed row).
    """
    now = datetime.now(UTC).replace(microsecond=0)
    next_attempt = (now + timedelta(seconds=max(int(delay_seconds), 0))).isoformat()
    owner_sql, owner_params = _owner_guard(node_id, "?", claim_token)
    with self._conn() as conn:
      cur = conn.execute(
        """
        UPDATE jobs
        SET status = ?, next_attempt_at = ?, error = ?,
            started_at = NULL, completed_at = NULL, worker_id = NULL, node_id = NULL, claim_token = NULL
        WHERE id = ? AND status = ?
        """
        + owner_sql,
        (STATUS_PENDING, next_attempt, reason, job_id, STATUS_RUNNING, *owner_params),
      )
      deferred = cur.rowcount > 0
    if deferred:
      self.log.debug("Job %d deferred for %ds (%s)" % (job_id, delay_seconds, reason or ""))
    return deferred

  def requeue_interrupted_job(self, job_id, reason, node_id=None, claim_token=None):
    """Return a running job to pending after the daemon (or a signal) killed its conversion.

    Does not bump retry_count and applies no delay: the job did not fail, it was
    interrupted. *reason* (the exit code / signal) is kept in jobs.error for the
    operator. Returns False without writing when the row is no longer running on
    this node (cancelled, or already requeued by node recovery).
    """
    owner_sql, owner_params = _owner_guard(node_id, "?", claim_token)
    with self._conn() as conn:
      cur = conn.execute(
        """
        UPDATE jobs
        SET status = ?, error = ?, started_at = NULL, completed_at = NULL, worker_id = NULL, node_id = NULL,
            claim_token = NULL
        WHERE id = ? AND status = ?
        """
        + owner_sql,
        (STATUS_PENDING, reason, job_id, STATUS_RUNNING, *owner_params),
      )
      requeued = cur.rowcount > 0
      if requeued:
        _backfill_one_request_profile(conn, job_id, is_sqlite=True)
    if requeued:
      self.log.info("Job %d requeued after interruption: %s" % (job_id, reason))
    return requeued

  def find_orphaned_running_jobs(self, node_id, exclude_ids, older_than_seconds):
    """Running rows claimed by *node_id* that no local worker holds, started over *older_than_seconds* ago.

    Returns ``[{"id", "claim_token"}]``. Rows of other nodes, rows in *exclude_ids*
    and rows with no started_at are never returned.
    """
    cutoff = (datetime.now(UTC) - timedelta(seconds=older_than_seconds)).replace(microsecond=0).isoformat()
    sql = "SELECT id, claim_token FROM jobs WHERE status = ? AND node_id = ? AND started_at IS NOT NULL AND started_at < ?"
    params = [STATUS_RUNNING, node_id, cutoff]
    exclude = sorted(exclude_ids or ())
    if exclude:
      sql += " AND id NOT IN (%s)" % ", ".join("?" for _ in exclude)
      params.extend(exclude)
    with self._conn() as conn:
      rows = conn.execute(sql, params).fetchall()
    return [{"id": r["id"], "claim_token": r["claim_token"]} for r in rows]

  def fail_job(
    self,
    job_id,
    error=None,
    failure_category=None,
    failure_cause=None,
    node_id=None,
    telemetry=None,
    source_duration_seconds=None,
    claim_token=None,
    input_size=None,
  ):
    """Fail (or requeue with backoff) a running job.

    Returns False without touching the row when it is no longer running
    (cancelled/requeued) or, when *node_id* is given, owned by another node.
    """
    now = datetime.now(UTC).replace(microsecond=0)
    owner_sql, owner_params = _owner_guard(node_id, "?", claim_token)
    with self._conn() as conn:
      row = conn.execute(
        "SELECT retry_count, max_retries FROM jobs WHERE id = ? AND status = ?" + owner_sql,
        (job_id, STATUS_RUNNING, *owner_params),
      ).fetchone()
      if row is None:
        return False
      if row["retry_count"] < row["max_retries"]:
        retry_count = row["retry_count"] + 1
        delay = 2**retry_count * 60
        next_attempt = (now + timedelta(seconds=delay)).isoformat()
        conn.execute(
          """
          UPDATE jobs
          SET status = ?, retry_count = ?, error = ?, next_attempt_at = ?,
              failure_category = ?, failure_cause = ?,
              started_at = NULL, completed_at = NULL, worker_id = NULL, node_id = NULL
          WHERE id = ?
          """,
          (STATUS_PENDING, retry_count, error, next_attempt, failure_category, failure_cause, job_id),
        )
        _backfill_one_request_profile(conn, job_id, is_sqlite=True)
        self.log.debug("Job %d failed (attempt %d/%d), retrying in %ds" % (job_id, retry_count, row["max_retries"], delay))
      else:
        conn.execute(
          """UPDATE jobs SET status = ?, error = ?, completed_at = ?,
                                failure_category = ?, failure_cause = ?
                          WHERE id = ?""",
          (STATUS_FAILED, error, now.isoformat(), failure_category, failure_cause, job_id),
        )
        self.log.debug("Job %d failed: %s" % (job_id, error))
      # Keep what is known about the source even though the job failed.
      tel_sql, tel_params = _telemetry_sets(telemetry, "?")
      if source_duration_seconds is not None:
        tel_sql += ", source_duration_seconds = ?"
        tel_params.append(source_duration_seconds)
      if input_size is not None:
        tel_sql += ", input_size_bytes = ?"
        tel_params.append(input_size)
      if tel_sql:
        conn.execute("UPDATE jobs SET " + tel_sql[2:] + " WHERE id = ?", (*tel_params, job_id))
    return True

  def get_job(self, job_id):
    with self._conn() as conn:
      row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
      return dict(row) if row else None

  def get_job_status(self, job_id):
    """Return only the polling columns (id, status, node_id, claim_token), or None."""
    with self._conn() as conn:
      row = conn.execute("SELECT " + _JOB_STATUS_SELECT + " FROM jobs WHERE id = ?", (job_id,)).fetchone()
      return dict(row) if row else None

  def get_jobs(self, status=None, config=None, path=None, profile=None, sort=None, limit=100, offset=0):
    query = "SELECT " + _JOB_LIST_SELECT + " FROM jobs WHERE 1=1"
    params = []
    if status:
      query += " AND status = ?"
      params.append(status)
    if config:
      query += " AND config = ?"
      params.append(config)
    if path:
      query += " AND LOWER(path) LIKE LOWER(?) ESCAPE '\\'"
      params.append("%" + _escape_like(path) + "%")
    if profile:
      query += " AND request_profile = ?"
      params.append(profile)
    query += " " + _resolve_sort_clause(sort) + " LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with self._conn() as conn:
      return [dict(r) for r in conn.execute(query, params).fetchall()]

  def get_stats(self):
    """Job counts per status and in total: live rows plus job_stats_archive."""
    with self._conn() as conn:
      stats = {r["status"]: r["count"] for r in conn.execute(_STATS_BY_STATUS_SQL).fetchall()}
      stats["total"] = conn.execute(_STATS_TOTAL_SQL).fetchone()["total"]
    return stats

  def add_archived_counts(self, counts):
    """Add operator-supplied counts to job_stats_archive (baseline seeding)."""
    counts = validate_archive_counts(counts)
    with self._conn() as conn:
      for status, value in counts.items():
        conn.execute(_ARCHIVE_UPSERT_SQL.format(p="?"), (status, value))
    self.log.info("Added archived job counts: %s" % ", ".join("%s=%d" % kv for kv in counts.items()))
    return counts

  def get_metrics(self, window: str = "24h") -> dict:
    return {"available": False, "reason": "Metrics require PostgreSQL cluster mode.", "window": window}

  def get_running_jobs(self):
    with self._conn() as conn:
      return [dict(r) for r in conn.execute("SELECT * FROM jobs WHERE status = ?", (STATUS_RUNNING,)).fetchall()]

  def cleanup_old_jobs(self, days=30, protect_seconds=0):
    """Delete completed, failed and cancelled jobs older than *days*.

    scanned_files is deliberately left alone: it records every path the scanner
    has handled, and pruning it would make the next scan re-queue the library.

    *protect_seconds* is a floor on the age cutoff (the dedupe window), so a
    finished job that still blocks re-queueing is never removed. Returns the
    number of jobs deleted.
    """
    age = timedelta(seconds=max(days * 86400, protect_seconds))
    cutoff = (datetime.now(UTC) - age).replace(microsecond=0).isoformat()
    with self._conn() as conn:
      deleted = _sqlite_archiving_delete(
        conn,
        "status IN (?, ?, ?) AND completed_at < ?",
        (STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED, cutoff),
      )
    if deleted > 0:
      self.log.info("Cleaned up %d old jobs" % deleted)
    return deleted

  def pending_count(self):
    with self._conn() as conn:
      return conn.execute("SELECT COUNT(*) AS count FROM jobs WHERE status = ?", (STATUS_PENDING,)).fetchone()["count"]

  def pending_count_for_config(self, config):
    with self._conn() as conn:
      return conn.execute("SELECT COUNT(*) AS count FROM jobs WHERE status = ? AND config = ?", (STATUS_PENDING, config)).fetchone()["count"]

  def heartbeat(self, node_id, host, workers, started_at, version=None, hwaccel=None, node_name=None, capabilities=None, missing_roots=None, hwaccel_backends=None):
    now = _utc_now()
    started = started_at.isoformat() if hasattr(started_at, "isoformat") else str(started_at)
    with self._conn() as conn:
      conn.execute(
        """
        INSERT INTO cluster_nodes (node_id, host, workers, last_seen, started_at, status, running_jobs, pending_jobs, version, hwaccel, node_name, capabilities)
        VALUES (?, ?, ?, ?, ?, 'online',
          (SELECT COUNT(*) FROM jobs WHERE status = 'running' AND node_id = ?),
          (SELECT COUNT(*) FROM jobs WHERE status = 'pending'),
          ?, ?, ?, ?)
        ON CONFLICT(node_id) DO UPDATE SET
          host = excluded.host,
          workers = excluded.workers,
          last_seen = excluded.last_seen,
          status = excluded.status,
          running_jobs = excluded.running_jobs,
          pending_jobs = excluded.pending_jobs,
          version = COALESCE(excluded.version, cluster_nodes.version),
          hwaccel = COALESCE(excluded.hwaccel, cluster_nodes.hwaccel),
          node_name = COALESCE(excluded.node_name, cluster_nodes.node_name),
          capabilities = COALESCE(excluded.capabilities, cluster_nodes.capabilities)
        """,
        (node_id, host, workers, now, started, node_id, version, hwaccel, node_name or None, capabilities),
      )
    return

  def is_node_approved(self, node_id):
    return True

  def set_node_approval(self, node_id, approved=True, actor=None, note=None):
    return None

  def delete_node(self, node_id):
    with self._conn() as conn:
      cur = conn.execute("DELETE FROM cluster_nodes WHERE node_id = ?", (node_id,))
      return cur.rowcount > 0

  def set_node_status(self, node_id, status):
    with self._conn() as conn:
      cur = conn.execute("UPDATE cluster_nodes SET status = ? WHERE node_id = ?", (status, node_id))
      return cur.rowcount > 0

  def get_cluster_nodes(self):
    self.heartbeat(self._node_id, self._node_id, 0, _utc_now())
    with self._conn() as conn:
      nodes = [dict(r) for r in conn.execute("SELECT * FROM cluster_nodes ORDER BY last_seen DESC").fetchall()]
      active = [dict(r) for r in conn.execute("SELECT node_id, id AS job_id, path, config FROM jobs WHERE status = ?", (STATUS_RUNNING,)).fetchall()]
    jobs_by_node = {}
    for row in active:
      jobs_by_node.setdefault(row["node_id"], []).append({"job_id": row["job_id"], "path": row["path"], "config": row["config"]})
    for node in nodes:
      node["uptime_seconds"] = 0
      node["approval_status"] = "approved"
      node["active_jobs"] = jobs_by_node.get(node["node_id"], [])
    return nodes

  def record_claim_attempt(self, node_id):
    """No-op: a single node has no peers that wait for it."""
    return None

  def recover_stale_nodes(self, stale_seconds=120):
    return []

  def mark_node_offline(self, node_id, remove=False):
    requeued = self._requeue_running_jobs_for_node(node_id)
    with self._conn() as conn:
      if remove:
        conn.execute("DELETE FROM cluster_nodes WHERE node_id = ?", (node_id,))
      else:
        conn.execute("UPDATE cluster_nodes SET status = 'offline' WHERE node_id = ?", (node_id,))
    if requeued:
      self.log.info("Requeued %d running jobs on shutdown" % requeued)

  def send_node_command(self, node_id, command, requested_by=None):
    return []

  def poll_node_command(self, node_id):
    return None

  def ack_node_command(self, cmd_id, status):
    return None

  def insert_logs(self, records):
    return None

  def cleanup_old_logs(self, days):
    return 0

  def get_logs(self, node_id=None, level=None, limit=100, offset=0):
    return []

  def expire_offline_nodes(self, expiry_days):
    return []

  def cleanup_orphaned_commands(self, node_ids):
    return 0

  def archive_logs(self, before_days, write_batch):
    return 0

  def requeue_job(self, job_id):
    with self._conn() as conn:
      cur = conn.execute(
        """
        UPDATE jobs
        SET status = ?, worker_id = NULL, node_id = NULL, error = NULL, started_at = NULL, completed_at = NULL
        WHERE id = ? AND status = ?
        """,
        (STATUS_PENDING, job_id, STATUS_FAILED),
      )
      requeued = cur.rowcount > 0
      if requeued:
        _backfill_one_request_profile(conn, job_id, is_sqlite=True)
    if requeued:
      self.log.info("Requeued failed job %d" % job_id)
    return requeued

  def requeue_failed_jobs(self, config=None):
    sql = """
      UPDATE jobs
      SET status = ?, worker_id = NULL, node_id = NULL, error = NULL, started_at = NULL, completed_at = NULL
      WHERE status = ?
    """
    params = [STATUS_PENDING, STATUS_FAILED]
    if config:
      sql += " AND config = ?"
      params.append(config)
    with self._conn() as conn:
      cur = conn.execute(sql, params)
      count = cur.rowcount
      if count > 0:
        _backfill_request_profile(conn, is_sqlite=True)
    if count > 0:
      self.log.info("Requeued %d failed jobs" % count)
    return count

  def cancel_job(self, job_id):
    with self._conn() as conn:
      cur = conn.execute(
        "UPDATE jobs SET status = 'cancelled', error = 'Cancelled by user', completed_at = ? WHERE id = ? AND status IN (?, ?)",
        (_utc_now(), job_id, STATUS_PENDING, STATUS_RUNNING),
      )
      cancelled = cur.rowcount > 0
    if cancelled:
      self.log.info("Cancelled job %d" % job_id)
    return cancelled

  def get_job_statuses(self, job_ids):
    """Return ``{id: polling-columns dict}`` for the ids that exist, in one query per 500 ids."""
    ids = [int(j) for j in (job_ids or [])]
    found = {}
    with self._conn() as conn:
      for part in _id_batches(ids):
        marks = ", ".join("?" for _ in part)
        for row in conn.execute("SELECT " + _JOB_STATUS_SELECT + " FROM jobs WHERE id IN (" + marks + ")", part):
          found[row["id"]] = dict(row)
    return found

  def requeue_jobs(self, job_ids):
    """Requeue the failed jobs among *job_ids* with set-based SQL. Returns the ids requeued."""
    ids = [int(j) for j in (job_ids or [])]
    requeued = []
    with self._conn() as conn:
      for part in _id_batches(ids):
        marks = ", ".join("?" for _ in part)
        failed = [r["id"] for r in conn.execute("SELECT id FROM jobs WHERE status = ? AND id IN (" + marks + ")", [STATUS_FAILED, *part]).fetchall()]
        if not failed:
          continue
        fmarks = ", ".join("?" for _ in failed)
        conn.execute(
          "UPDATE jobs SET status = ?, worker_id = NULL, node_id = NULL, error = NULL, started_at = NULL, completed_at = NULL WHERE status = ? AND id IN (" + fmarks + ")",
          [STATUS_PENDING, STATUS_FAILED, *failed],
        )
        requeued.extend(failed)
      if requeued:
        _backfill_request_profile(conn, is_sqlite=True)
    if requeued:
      self.log.info("Requeued %d failed jobs by id" % len(requeued))
    return requeued

  def cancel_jobs(self, job_ids):
    """Cancel the pending or running jobs among *job_ids* with set-based SQL. Returns the ids cancelled."""
    ids = [int(j) for j in (job_ids or [])]
    cancelled = []
    with self._conn() as conn:
      for part in _id_batches(ids):
        marks = ", ".join("?" for _ in part)
        live = [r["id"] for r in conn.execute("SELECT id FROM jobs WHERE status IN (?, ?) AND id IN (" + marks + ")", [STATUS_PENDING, STATUS_RUNNING, *part]).fetchall()]
        if not live:
          continue
        lmarks = ", ".join("?" for _ in live)
        conn.execute(
          "UPDATE jobs SET status = 'cancelled', error = 'Cancelled by user', completed_at = ? WHERE status IN (?, ?) AND id IN (" + lmarks + ")",
          [_utc_now(), STATUS_PENDING, STATUS_RUNNING, *live],
        )
        cancelled.extend(live)
    if cancelled:
      self.log.info("Cancelled %d jobs by id" % len(cancelled))
    return cancelled

  def set_job_priority(self, job_id, priority):
    with self._conn() as conn:
      cur = conn.execute("UPDATE jobs SET priority = ? WHERE id = ? AND status = ?", (priority, job_id, STATUS_PENDING))
      updated = cur.rowcount > 0
    if updated:
      self.log.info("Set priority %d for job %d" % (priority, job_id))
    return updated

  def delete_failed_jobs(self):
    with self._conn() as conn:
      deleted = _sqlite_archiving_delete(conn, "status = ?", (STATUS_FAILED,))
    if deleted > 0:
      self.log.info("Deleted %d failed jobs" % deleted)
    return deleted

  def delete_jobs(self, job_ids):
    ids = [int(j) for j in (job_ids or [])]
    if not ids:
      return []
    existing = []
    # One transaction; chunked so a large id list stays under SQLite's bound-variable limit.
    with self._conn() as conn:
      for chunk in _id_batches(ids):
        placeholders = ", ".join("?" for _ in chunk)
        found = [row["id"] for row in conn.execute("SELECT id FROM jobs WHERE id IN (%s)" % placeholders, chunk).fetchall()]
        if found:
          _sqlite_archiving_delete(conn, "id IN (%s)" % placeholders, chunk)
          existing.extend(found)
    if existing:
      self.log.info("Deleted %d jobs by id" % len(existing))
    return existing

  def delete_offline_nodes(self):
    with self._conn() as conn:
      cur = conn.execute("DELETE FROM cluster_nodes WHERE status != 'online'")
      deleted = cur.rowcount
    if deleted > 0:
      self.log.info("Deleted %d offline nodes" % deleted)
    return deleted

  def delete_all_jobs(self):
    with self._conn() as conn:
      deleted = _sqlite_archiving_delete(conn, "")
    self.log.info("Deleted all jobs (%d rows)" % deleted)
    return deleted

  def filter_unscanned(self, paths):
    if not paths:
      return []
    already = set()
    # Chunked so a large path list stays under SQLite's bound-variable limit.
    with self._conn() as conn:
      for chunk in _id_batches(list(paths)):
        placeholders = ", ".join("?" for _ in chunk)
        already.update(row["path"] for row in conn.execute("SELECT path FROM scanned_files WHERE path IN (%s)" % placeholders, chunk).fetchall())
    return [p for p in paths if p not in already]

  def record_scanned(self, paths):
    if not paths:
      return
    with self._conn() as conn:
      conn.executemany("INSERT OR IGNORE INTO scanned_files (path) VALUES (?)", [(p,) for p in paths])

  def list_audit_runs(self, limit=50, offset=0):
    return []

  def get_audit_run(self, audit_id):
    return None

  def get_findings(self, status=None, kind=None, path=None, limit=50, offset=0):
    return []

  def get_finding(self, finding_id):
    return None

  def set_finding_status(self, finding_id, status):
    return None


class PostgreSQLJobDatabase:
  """PostgreSQL-backed job queue for distributed multi-node operation.

  Uses SELECT FOR UPDATE SKIP LOCKED to atomically claim jobs, ensuring
  no two nodes ever process the same file. Requires psycopg[binary,pool].

  Usage:
      db = PostgreSQLJobDatabase("postgresql://user:pass@host/sma")
      Set daemon.db_url in sma-ng.yml before starting daemon.py.
  """

  is_distributed: bool = True

  def __init__(self, db_url, logger=None, max_connections=None, workers=4, pool_timeout=POOL_WAIT_SECONDS):
    try:
      import psycopg_pool
      from psycopg.rows import dict_row
    except ImportError:
      raise ImportError("psycopg is required for PostgreSQL support. Install with: pip install 'psycopg[binary,pool]'")
    self.db_url = db_url
    self.log = logger or log
    self._node_id = resolve_node_id()
    if max_connections is None:
      max_connections = pool_size_for_workers(workers)
    self._pool_size = max_connections
    self._pool_timeout = pool_timeout
    # ConnectionPool queues getconn() callers itself, but the semaphore keeps
    # the two pool_timeout waits (ours, the pool's) from stacking on exhaustion.
    self._pool_slots = threading.BoundedSemaphore(max_connections)
    self._claim_attempts = {}  # node id -> time.monotonic() of its last claim-attempt write
    self._claim_attempts_lock = threading.Lock()
    self._pool = psycopg_pool.ConnectionPool(
      conninfo=db_url,
      min_size=1,
      max_size=max_connections,
      kwargs={"row_factory": dict_row},
      open=True,
    )
    self._init_db()

  def _getconn(self, timeout=None):
    """Wait up to *timeout* (default: the pool timeout) for a free slot, then check out a connection."""
    if timeout is None:
      timeout = self._pool_timeout
    if not self._pool_slots.acquire(timeout=timeout):
      raise PoolTimeoutError("PostgreSQL connection pool exhausted: no connection free after %gs (pool size %d)" % (timeout, self._pool_size))
    try:
      # A held slot guarantees a free or openable connection, so this wait is only
      # connection setup: psycopg_pool fails at timeout=0 unless one is already idle.
      return self._pool.getconn(timeout=self._pool_timeout)
    except Exception:
      self._pool_slots.release()
      raise

  def _putconn(self, conn, close=False):
    """Return *conn* to the pool (closing it when broken, so the pool discards and replaces it instead of reusing it) and free its slot."""
    try:
      if close:
        try:
          conn.close()
        except Exception:
          pass
      self._pool.putconn(conn)
    finally:
      self._pool_slots.release()

  @contextmanager
  def _conn(self, timeout=None):
    """Check out a connection from the pool, auto-commit or rollback."""
    conn = self._getconn(timeout)
    broken = False
    try:
      yield conn
      conn.commit()
    except Exception:
      # A rollback on a dead connection raises too; keep the original error
      # and drop the connection instead of returning it to the pool.
      try:
        conn.rollback()
      except Exception as rollback_error:
        broken = True
        self.log.warning("PostgreSQL rollback failed, discarding the connection: %s" % type(rollback_error).__name__)
      raise
    finally:
      self._putconn(conn, close=broken)

  def close(self):
    """Close all connections in the pool."""
    self._pool.close()

  def _init_db(self):
    """Create schema if it does not exist, then recover this node's interrupted jobs."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("""
                    CREATE TABLE IF NOT EXISTS jobs (
                        id           SERIAL PRIMARY KEY,
                        path         TEXT NOT NULL,
                        config       TEXT NOT NULL,
                        args         TEXT DEFAULT '[]',
                        status       TEXT DEFAULT 'pending',
                        worker_id    INTEGER,
                        node_id      TEXT,
                        error        TEXT,
                        ffmpeg_stderr TEXT,
                        created_at   TIMESTAMPTZ DEFAULT NOW(),
                        started_at   TIMESTAMPTZ,
                        completed_at TIMESTAMPTZ
                    )
                """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status  ON jobs(status)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_config  ON jobs(config)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at)")
        cur.execute(_JOBS_PATH_STATUS_INDEX_DDL)
        cur.execute("""
                    CREATE TABLE IF NOT EXISTS cluster_nodes (
                        node_id      TEXT PRIMARY KEY,
                        host         TEXT NOT NULL,
                        workers      INTEGER NOT NULL DEFAULT 0,
                        last_seen    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        started_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        status       TEXT NOT NULL DEFAULT 'online',
                approval_status TEXT NOT NULL DEFAULT 'pending',
                approved_by  TEXT,
                approved_at  TIMESTAMPTZ,
                approval_note TEXT,
                        running_jobs INTEGER NOT NULL DEFAULT 0,
                pending_jobs INTEGER NOT NULL DEFAULT 0,
                command_requested_at TIMESTAMPTZ,
                command_requested_by TEXT,
                last_command TEXT,
                last_command_at TIMESTAMPTZ
                    )
                """)
        # Migrations: add columns to existing tables
        cur.execute("""
                    ALTER TABLE cluster_nodes
                    ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                """)
        cur.execute("""
                    ALTER TABLE cluster_nodes
                    ADD COLUMN IF NOT EXISTS pending_command TEXT
                """)
        cur.execute("""
              ALTER TABLE cluster_nodes
              ADD COLUMN IF NOT EXISTS approval_status TEXT
            """)
        cur.execute("""
              ALTER TABLE cluster_nodes
              ADD COLUMN IF NOT EXISTS approved_by TEXT
            """)
        cur.execute("""
              ALTER TABLE cluster_nodes
              ADD COLUMN IF NOT EXISTS approved_at TIMESTAMPTZ
            """)
        cur.execute("""
              ALTER TABLE cluster_nodes
              ADD COLUMN IF NOT EXISTS approval_note TEXT
            """)
        cur.execute("""
              ALTER TABLE cluster_nodes
              ADD COLUMN IF NOT EXISTS command_requested_at TIMESTAMPTZ
            """)
        cur.execute("""
              ALTER TABLE cluster_nodes
              ADD COLUMN IF NOT EXISTS command_requested_by TEXT
            """)
        cur.execute("""
              ALTER TABLE cluster_nodes
              ADD COLUMN IF NOT EXISTS last_command TEXT
            """)
        cur.execute("""
              ALTER TABLE cluster_nodes
              ADD COLUMN IF NOT EXISTS last_command_at TIMESTAMPTZ
            """)
        # Existing clusters should continue to run after upgrade; only newly inserted
        # nodes default to pending approval.
        cur.execute("UPDATE cluster_nodes SET approval_status = 'approved' WHERE approval_status IS NULL")
        cur.execute("ALTER TABLE cluster_nodes ALTER COLUMN approval_status SET DEFAULT 'pending'")
        cur.execute("ALTER TABLE cluster_nodes ALTER COLUMN approval_status SET NOT NULL")
        for col_sql in [
          "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS retry_count INTEGER DEFAULT 0",
          "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS max_retries INTEGER DEFAULT 0",
          "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ",
          "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS priority INTEGER DEFAULT 0",
          "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS ffmpeg_stderr TEXT",
          # Nodes that could not see the file (SMANG-139); NULL until a handover records one.
          "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS unavailable_nodes TEXT[]",
          # Media roots this node cannot see, written by its heartbeat; NULL from older nodes.
          "ALTER TABLE cluster_nodes ADD COLUMN IF NOT EXISTS missing_roots TEXT[]",
          # Hardware backends whose startup check passed (SMANG-140); NULL from older nodes means unknown.
          "ALTER TABLE cluster_nodes ADD COLUMN IF NOT EXISTS hwaccel_backends TEXT[]",
          # When a worker of the node last tried to claim (SMANG-141); NULL, as older nodes leave it, counts as claiming.
          "ALTER TABLE cluster_nodes ADD COLUMN IF NOT EXISTS last_claim_attempt TIMESTAMPTZ",
        ]:
          cur.execute(col_sql)
        cur.execute("""
                    CREATE TABLE IF NOT EXISTS scanned_files (
                        path       TEXT PRIMARY KEY,
                        scanned_at TIMESTAMPTZ DEFAULT NOW()
                    )
                """)
        cur.execute("""
                    ALTER TABLE cluster_nodes ADD COLUMN IF NOT EXISTS version TEXT
                """)
        cur.execute("""
                    ALTER TABLE cluster_nodes ADD COLUMN IF NOT EXISTS hwaccel TEXT
                """)
        cur.execute("""
                    ALTER TABLE cluster_nodes ADD COLUMN IF NOT EXISTS node_name TEXT
                """)
        cur.execute("""
                    CREATE TABLE IF NOT EXISTS node_commands (
                        id         SERIAL PRIMARY KEY,
                        node_id    TEXT NOT NULL,
                        command    TEXT NOT NULL,
                        issued_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        status     TEXT NOT NULL DEFAULT 'pending',
                        issued_by  TEXT
                    )
                """)
        cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_node_commands_node_pending
                        ON node_commands (node_id, status)
                        WHERE status = 'pending'
                """)
        cur.execute("""
                    CREATE TABLE IF NOT EXISTS logs (
                        id        BIGSERIAL PRIMARY KEY,
                        node_id   TEXT NOT NULL,
                        level     TEXT NOT NULL,
                        logger    TEXT,
                        message   TEXT NOT NULL,
                        timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                """)
        cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_logs_node_ts ON logs (node_id, timestamp DESC)
                """)
        cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_logs_ts ON logs (timestamp DESC)
                """)
        cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS input_size_bytes BIGINT")
        cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS output_size_bytes BIGINT")
        # Metrics-expansion columns (additive, all nullable, all backends).
        for col_name, _sqlite_type, pg_type in _METRICS_EXPANSION_COLUMNS + _JOB_KIND_COLUMNS:
          cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS %s %s" % (col_name, pg_type))
        cur.execute("ALTER TABLE cluster_nodes ADD COLUMN IF NOT EXISTS capabilities TEXT")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status_completed ON jobs(status, completed_at)")
        cur.execute(_JOB_STATS_ARCHIVE_DDL)
        cur.execute(_PG_OUTPUT_CHUNKS_DDL)
        cur.execute(_OUTPUT_CHUNKS_INDEX_DDL)
        # ---- library audit ---------------------------------------------------
        cur.execute("""
                    CREATE TABLE IF NOT EXISTS library_audit_runs (
                        id           BIGSERIAL PRIMARY KEY,
                        status       TEXT NOT NULL DEFAULT 'queued',
                        triggered_by TEXT,
                        scope_paths  TEXT[] NOT NULL,
                        started_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        completed_at TIMESTAMPTZ,
                        total_units  INTEGER NOT NULL DEFAULT 0,
                        done_units   INTEGER NOT NULL DEFAULT 0,
                        error        TEXT
                    )
                """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_audit_runs_status ON library_audit_runs(status)")
        cur.execute("""
                    CREATE TABLE IF NOT EXISTS library_audit_queue (
                        id          BIGSERIAL PRIMARY KEY,
                        audit_id    BIGINT NOT NULL REFERENCES library_audit_runs(id) ON DELETE CASCADE,
                        path        TEXT NOT NULL,
                        kind_hint   TEXT NOT NULL,
                        status      TEXT NOT NULL DEFAULT 'pending',
                        claimed_by  TEXT,
                        claimed_at  TIMESTAMPTZ,
                        finished_at TIMESTAMPTZ,
                        error       TEXT
                    )
                """)
        cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_audit_queue_pending
                        ON library_audit_queue (audit_id, status)
                        WHERE status = 'pending'
                """)
        cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_audit_queue_claimed
                        ON library_audit_queue (status, claimed_at)
                        WHERE status = 'claimed'
                """)
        cur.execute("""
                    CREATE TABLE IF NOT EXISTS library_findings (
                        id            BIGSERIAL PRIMARY KEY,
                        kind          TEXT NOT NULL,
                        path          TEXT NOT NULL,
                        details       JSONB NOT NULL DEFAULT '{}'::jsonb,
                        status        TEXT NOT NULL DEFAULT 'open',
                        first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        acked_at      TIMESTAMPTZ,
                        resolved_at   TIMESTAMPTZ,
                        audit_id      BIGINT REFERENCES library_audit_runs(id) ON DELETE SET NULL,
                        UNIQUE (kind, path)
                    )
                """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_findings_status ON library_findings (status, kind)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_findings_path ON library_findings (path)")
        cur.execute("""
                    CREATE TABLE IF NOT EXISTS library_audit_media_ids (
                        audit_id BIGINT NOT NULL REFERENCES library_audit_runs(id) ON DELETE CASCADE,
                        path     TEXT NOT NULL,
                        media_id TEXT NOT NULL,
                        PRIMARY KEY (audit_id, path)
                    )
                """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_audit_media_ids_run_mid ON library_audit_media_ids (audit_id, media_id)")
    self.log.info("PostgreSQL database initialized: %s" % redact_db_url(self.db_url))
    with self._conn() as conn:
      _backfill_request_profile(conn, is_sqlite=False, logger=self.log)
    self._reset_running_jobs()

  def _reset_running_jobs(self):
    """Reset only this node's interrupted running jobs back to pending on startup."""
    count = self._requeue_running_jobs_for_node(self._node_id)
    if count > 0:
      self.log.info("Reset %d interrupted jobs to pending on this node" % count)

  def _requeue_running_jobs_for_node(self, node_id):
    """Reset all running jobs for *node_id* to pending. Returns the number of rows updated."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE jobs
                    SET status = %s, worker_id = NULL, node_id = NULL, started_at = NULL
                    WHERE status = %s AND node_id = %s
                    """,
          (STATUS_PENDING, STATUS_RUNNING, node_id),
        )
        rowcount = cur.rowcount
      _backfill_request_profile(conn, is_sqlite=False)
      return rowcount

  def _lock_job_path(self, cur, path):
    """Serialize add_job decisions for the same media path within a transaction.

    Multiple nodes can discover the same file at nearly the same time via
    scanners or duplicate webhook deliveries. A transaction-scoped advisory
    lock closes that race so only one transaction can decide whether a
    pending/running row already exists for a given path.
    """
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (path,))

  def add_job(self, path, config, args=None, max_retries=0, *, request_source=None, request_profile=None, kind="convert", priority=None, dedupe_window_seconds=0):
    """Add a job to the queue. Returns job ID, or None if the same kind is already pending/running for the path."""
    args_json = json.dumps(args or [])
    kind = kind or "convert"
    path = normalise_job_path(path)
    with self._conn() as conn:
      with conn.cursor() as cur:
        self._lock_job_path(cur, path)
        cur.execute(
          "SELECT id FROM jobs WHERE path = %s AND COALESCE(kind, 'convert') = %s AND status IN (%s, %s) LIMIT 1",
          (path, kind, STATUS_PENDING, STATUS_RUNNING),
        )
        existing = cur.fetchone()
        if existing:
          self.log.debug("Duplicate %s job for path: %s (existing job %d)" % (kind, path, existing["id"]))
          return None
        if dedupe_window_seconds and dedupe_window_seconds > 0:
          cur.execute(
            "SELECT id FROM jobs WHERE path = %s AND COALESCE(kind, 'convert') = %s AND status = %s AND completed_at >= NOW() - make_interval(secs => %s) LIMIT 1",
            (path, kind, STATUS_COMPLETED, dedupe_window_seconds),
          )
          recent = cur.fetchone()
          if recent:
            self.log.debug("Skipping %s job for recently completed path: %s (job %d)" % (kind, path, recent["id"]))
            return None
        cur.execute(
          "INSERT INTO jobs (path, config, args, status, max_retries, request_source, request_profile, kind, priority) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
          (path, config, args_json, STATUS_PENDING, max_retries, request_source, request_profile, kind, priority or 0),
        )
        job_id = cur.fetchone()["id"]
    self.log.debug("Added %s job %d: %s" % (kind, job_id, path))
    return job_id

  def find_active_job(self, path, kind="convert"):
    """Find a pending or running job of *kind* for the given path, if any."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "SELECT * FROM jobs WHERE path = %s AND COALESCE(kind, 'convert') = %s AND status IN (%s, %s) LIMIT 1",
          (normalise_job_path(path), kind or "convert", STATUS_PENDING, STATUS_RUNNING),
        )
        row = cur.fetchone()
        return dict(row) if row else None

  def find_recent_completed_job(self, path, kind="convert", window_seconds=0):
    """Find a job of *kind* for the path completed within *window_seconds*, if any."""
    if not window_seconds or window_seconds <= 0:
      return None
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "SELECT * FROM jobs WHERE path = %s AND COALESCE(kind, 'convert') = %s AND status = %s AND completed_at >= NOW() - make_interval(secs => %s) ORDER BY completed_at DESC LIMIT 1",
          (normalise_job_path(path), kind or "convert", STATUS_COMPLETED, window_seconds),
        )
        row = cur.fetchone()
        return dict(row) if row else None

  def claim_next_job(
    self,
    worker_id,
    node_id,
    profile_caps=None,
    profile_costs=None,
    profile_weights=None,
    concurrency_budget=None,
    kinds=None,
    profile_node_caps=None,
    missing_roots=None,
    stale_seconds=None,
    profile_hardware=None,
    hardware_backends=None,
    recovery_on_hold=False,
  ):
    """Atomically claim the next pending job using SELECT FOR UPDATE SKIP LOCKED.

    profile_hardware + hardware_backends (SMANG-140): ``{profile: backend}`` for the profiles that require
    hardware, and the backends this node advertises (None = unknown, which advertises nothing). A pending job
    of a profile whose backend this node lacks is never claimed, whatever else is pending, and the skips
    below count only peers that can run the job's backend. A job's profile is its ``request_profile``, else
    the ``--profile`` in its args. With no requirements the claim is unchanged.

    missing_roots: media roots this node cannot see. A pending job under one, and a job that
    lists this node in ``unavailable_nodes``, is skipped while a peer that could take it exists
    or may come back (_returning_peer). *recovery_on_hold*: this node's own heartbeats have not
    been unbroken for long enough, so the peers' age is not held against them. Once no such peer
    is left, any node may claim the job. *stale_seconds* limits only the idle peers. Claiming clears
    ``error`` when it holds the handover note (HANDOVER_REASON) and leaves any
    other text alone.

    profile_caps: optional ``{profile_name: max_concurrent}`` map. Pending
    jobs whose ``request_profile`` already has cap-many running peers
    (cluster-wide) are skipped.

    profile_node_caps: optional ``{profile_name: max_concurrent_per_node}``
    map. Same as profile_caps but counting only the jobs running on this
    node, so each node may run cap-many.

    profile_costs + concurrency_budget: optional weighted-capacity gate.
    Each job running on this node has its ``concurrency-cost`` summed (the
    budget is per node); a candidate is skipped when sum + this_job.cost
    would exceed ``concurrency_budget``. Independent from profile_caps and
    profile_node_caps — the filters compose (tightest wins).

    profile_weights: optional ``{profile_name: priority_weight}`` map.
    Adds the weight to each row's ``priority`` column at ORDER BY time,
    biasing claim order without affecting eligibility. Independent from
    caps/costs — a profile at-cap is still skipped regardless of weight.

    Load balancing (SMANG-141): a node with a running job skips a pending job while an idle peer could take
    it, and may claim any other job. An idle peer is an eligible peer (as above, able to see the path and to
    run the backend) that is 'online', has no running job and tried to claim within
    CLAIM_ATTEMPT_RECENT_SECONDS; a peer on the previous version reports no attempts and counts as claiming.
    A node with no running job never skips a job for this, so a single node sees no change.

    This is the key distributed-safe operation: the SELECT and UPDATE happen in
    a single transaction. Any other node/worker that tries to claim the same row
    will skip it instantly due to SKIP LOCKED, preventing duplicate processing.
    """
    claim_token = uuid.uuid4().hex
    with self._conn() as conn:
      with conn.cursor() as cur:
        # Load balancing: a node that already runs a job leaves a pending job to an idle peer that
        # could take it (the idle-peer clause of the claim query). What does not depend on the job is
        # read once here; whether a peer can take a job is decided per job. A node with no running job
        # never defers, so two nodes never leave a job for each other.
        cur.execute(
          """
          SELECT
            (SELECT COUNT(*) FROM jobs WHERE status = 'running' AND node_id = %s) AS my_running,
            ARRAY(
              SELECT cn.node_id FROM cluster_nodes cn
              WHERE """
          + _LIVE_PEER_SQL
          + """
                AND cn.status = 'online'
                AND (cn.last_claim_attempt IS NULL OR cn.last_claim_attempt >= NOW() - make_interval(secs => %s))
                AND NOT EXISTS (
                  SELECT 1 FROM jobs WHERE status = 'running' AND node_id = cn.node_id
                )
            ) AS idle_peers
          """,
          (node_id, node_id, _stale_or_default(stale_seconds), CLAIM_ATTEMPT_RECENT_SECONDS),
        )
        balance = cur.fetchone()
        idle_peers = balance.get("idle_peers") if balance and balance.get("my_running", 0) > 0 else None

        # When any profile cap is in play, serialise the per-profile
        # count + claim across all workers via a Postgres transaction-
        # scoped advisory lock. Without this, two workers concurrently
        # executing claim_next_job both read "0 running hq" and both
        # claim an hq job — exactly the race we hit on sma-master.
        # The lock is released on COMMIT (advisory_xact_lock).
        if profile_caps or profile_node_caps or profile_costs or profile_weights:
          cur.execute("SELECT pg_advisory_xact_lock(%s)", (_CAP_ADVISORY_LOCK_KEY,))
        over_capped = _profiles_at_cap(conn, profile_caps, is_sqlite=False)
        over_node_cap = _profiles_at_node_cap(conn, profile_node_caps, node_id, is_sqlite=False)
        over_budget = _budget_exhausted_profiles(conn, profile_costs, concurrency_budget, is_sqlite=False, node_id=node_id)
        skip_profiles = over_capped | over_node_cap | over_budget
        priority_expr, priority_params = _priority_weight_sql_clause(profile_weights, is_sqlite=False)
        clauses = ["status = %s", "(next_attempt_at IS NULL OR next_attempt_at <= NOW())"]
        params: list = [STATUS_PENDING]
        if skip_profiles:
          clauses.append("(request_profile IS NULL OR request_profile != ALL(%s))")
          params.append(list(skip_profiles))
        lacking = _profiles_without_backend(profile_hardware, hardware_backends)
        if lacking:
          clauses.append("(" + _JOB_PROFILE_SQL + " IS NULL OR " + _JOB_PROFILE_SQL + " <> ALL(%s))")
          params.append(lacking)
        if kinds:
          clauses.append("COALESCE(kind, 'convert') = ANY(%s)")
          params.append(list(kinds))
        # Rows another node should run first (SMANG-139): decided inside the claim query, with the
        # peers read in the same statement, so a peer that is gone for good never strands a job.
        peer_sql, peer_params = _returning_peer(node_id, recovery_on_hold, profile_hardware)
        clauses.append("(NOT (%s = ANY(COALESCE(unavailable_nodes, ARRAY[]::text[]))) OR NOT EXISTS (SELECT 1 FROM cluster_nodes cn WHERE " + peer_sql + "))")
        params.extend([node_id, *peer_params])
        roots = _normalise_roots(missing_roots)
        if roots:
          clauses.append("(NOT EXISTS (SELECT 1 FROM unnest(%s::text[]) AS r WHERE " + _PATH_UNDER_ROOT_SQL + ") OR NOT EXISTS (SELECT 1 FROM cluster_nodes cn WHERE " + peer_sql + "))")
          params.extend([roots, *peer_params])
        if idle_peers:
          peer_sql, peer_params = _eligible_peer(node_id, stale_seconds, profile_hardware)
          clauses.append("NOT EXISTS (SELECT 1 FROM cluster_nodes cn WHERE cn.node_id = ANY(%s) AND " + peer_sql + _PEER_SEES_PATH_SQL + ")")
          params.extend([idle_peers, *peer_params])
        sql = "SELECT id, path, config, args FROM jobs WHERE " + " AND ".join(clauses) + " ORDER BY " + priority_expr + " DESC, created_at ASC LIMIT 1 FOR UPDATE SKIP LOCKED"
        params.extend(priority_params)
        cur.execute(sql, tuple(params))
        row = cur.fetchone()
        if row is None:
          return None
        job_id = row["id"]
        # The row is locked by FOR UPDATE; the status guard and rowcount make the claim conditional anyway.
        cur.execute(
          """
                    UPDATE jobs
                    SET status = %s, worker_id = %s, node_id = %s, started_at = NOW(), claim_token = %s,
                        error = CASE WHEN error = %s THEN NULL ELSE error END
                    WHERE id = %s AND status = %s
                """,
          (STATUS_RUNNING, worker_id, node_id, claim_token, HANDOVER_REASON, job_id, STATUS_PENDING),
        )
        if cur.rowcount == 0:
          return None
    # Fetch the full job row outside the transaction for the caller
    return _with_claim_token(self.get_job(job_id), claim_token)

  def get_pending_jobs(self):
    """Get all pending jobs ordered by creation time."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT * FROM jobs WHERE status = %s ORDER BY created_at ASC", (STATUS_PENDING,))
        return [dict(r) for r in cur.fetchall()]

  def get_next_pending_job(self):
    """Get the next pending job without claiming it (read-only)."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT * FROM jobs WHERE status = %s ORDER BY created_at ASC LIMIT 1", (STATUS_PENDING,))
        row = cur.fetchone()
        return dict(row) if row else None

  def start_job(self, job_id, worker_id):
    """Mark a job as running (not used by workers — they use claim_next_job)."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE jobs SET status = %s, worker_id = %s, started_at = NOW() WHERE id = %s
                """,
          (STATUS_RUNNING, worker_id, job_id),
        )
    self.log.debug("Job %d started by worker %d" % (job_id, worker_id))

  def complete_job(
    self,
    job_id,
    input_size=None,
    output_size=None,
    source_duration_seconds=None,
    encoder_backend=None,
    encoder_name=None,
    node_id=None,
    telemetry=None,
    claim_token=None,
  ):
    """Mark a running job completed, optionally recording size + duration + encoder.

    Returns False when the row is no longer running (cancelled or requeued)
    or, when *node_id* is given, now belongs to another node.
    """
    owner_sql, owner_params = _owner_guard(node_id, "%s", claim_token)
    tel_sql, tel_params = _telemetry_sets(telemetry, "%s")
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """UPDATE jobs
                SET status = %s,
                    completed_at = NOW(),
                    input_size_bytes = %s,
                    output_size_bytes = %s,
                    source_duration_seconds = %s,
                    encoder_backend = %s,
                    encoder_name = %s"""
          + tel_sql
          + """
              WHERE id = %s AND status = %s"""
          + owner_sql,
          (
            STATUS_COMPLETED,
            input_size,
            output_size,
            source_duration_seconds,
            encoder_backend,
            encoder_name,
            *tel_params,
            job_id,
            STATUS_RUNNING,
            *owner_params,
          ),
        )
        updated = cur.rowcount != 0
    if updated:
      self.log.debug("Job %d completed" % job_id)
    return updated

  def update_job_ffmpeg_stderr(self, job_id: int, stderr: str | None) -> None:
    """Store the full ffmpeg stderr blob for *job_id*.

    Truncates to ``_FFMPEG_STDERR_MAX_BYTES`` (tail-preserving) so a
    runaway stderr doesn't blow up the row. PostgreSQL TEXT is unbounded
    but multi-MB blobs slow detoasting on queries that return the row.
    """
    if stderr is None:
      return
    payload = stderr if isinstance(stderr, str) else str(stderr)
    encoded = payload.encode("utf-8", errors="replace")
    if len(encoded) > _FFMPEG_STDERR_MAX_BYTES:
      payload = encoded[-_FFMPEG_STDERR_MAX_BYTES:].decode("utf-8", errors="replace")
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("UPDATE jobs SET ffmpeg_stderr = %s WHERE id = %s", (payload, job_id))

  def append_job_output(self, job_id, text):
    """Append tool stdout for *job_id* as one chunk row; readers keep the newest _JOB_OUTPUT_MAX_BYTES."""
    if not text:
      return
    size = _chunk_size(text)
    with self._conn() as conn:
      with conn.cursor() as cur:
        # Lock the job row so concurrent appends for one job serialise: chunk ids
        # commit in order and only one trim counts the dropped bytes.
        cur.execute("SELECT id FROM jobs WHERE id = %s FOR UPDATE", (job_id,))
        if cur.fetchone() is None:
          return
        cur.execute("INSERT INTO job_output_chunks (job_id, size, text) VALUES (%s, %s, %s)", (job_id, size, text))
        cur.execute("SELECT COALESCE(SUM(size), 0) AS total FROM job_output_chunks WHERE job_id = %s", (job_id,))
        if int(cur.fetchone()["total"]) <= _JOB_OUTPUT_MAX_BYTES * _JOB_OUTPUT_TRIM_FACTOR:
          return
        cur.execute("SELECT id, size FROM job_output_chunks WHERE job_id = %s ORDER BY id", (job_id,))
        rows = cur.fetchall()
        count = _chunks_to_trim([r["size"] for r in rows])
        if count:
          cut = rows[:count]
          cur.execute("DELETE FROM job_output_chunks WHERE job_id = %s AND id <= %s", (job_id, cut[-1]["id"]))
          cur.execute("UPDATE jobs SET output_dropped = COALESCE(output_dropped, 0) + %s WHERE id = %s", (sum(r["size"] for r in cut), job_id))

  def get_job_output_since(self, job_id, offset):
    """Return ``(text, start, dropped)`` for output at/after byte *offset*, or None when the job is missing."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT output_dropped, octet_length(COALESCE(output, '')) AS legacy_len, output FROM jobs WHERE id = %s", (job_id,))
        row = cur.fetchone()
        if row is None:
          return None
        cur.execute("SELECT id, size FROM job_output_chunks WHERE job_id = %s ORDER BY id", (job_id,))
        metas = cur.fetchall()
        eff_dropped, total, need_from, first, use_legacy, piece_start = _plan_output_read(row["output_dropped"], row["legacy_len"], [m["size"] for m in metas], offset)
        if need_from >= total:
          return "", total, eff_dropped
        parts = [row["output"] or ""] if use_legacy else []
        if first < len(metas):
          cur.execute("SELECT text FROM job_output_chunks WHERE job_id = %s AND id >= %s ORDER BY id", (job_id, metas[first]["id"]))
          parts.extend(r["text"] for r in cur.fetchall())
        text, start = _slice_output("".join(parts), piece_start, need_from)
        return text, start, eff_dropped

  def get_job_output(self, job_id):
    """Return (output, dropped_bytes) for *job_id*, or None when the job does not exist."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT output, output_dropped FROM jobs WHERE id = %s", (job_id,))
        row = cur.fetchone()
        if row is None:
          return None
        cur.execute("SELECT text FROM job_output_chunks WHERE job_id = %s ORDER BY id", (job_id,))
        chunks = [r["text"] for r in cur.fetchall()]
        return _output_from_chunks(row["output"], chunks, row["output_dropped"])

  def nodes_missing_capability(self, capability, online_within_seconds=120):
    """Names of nodes seen recently whose heartbeat does not advertise *capability*."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    SELECT COALESCE(node_name, node_id) AS name FROM cluster_nodes
                    WHERE last_seen >= NOW() - make_interval(secs => %s)
                      AND NOT (%s = ANY(string_to_array(COALESCE(capabilities, ''), ',')))
                    ORDER BY name
                """,
          (online_within_seconds, capability),
        )
        return [row["name"] for row in cur.fetchall()]

  def count_pending_unrunnable(self, profile_hardware, hardware_backends=None, stale_seconds=None):
    """Count pending jobs whose required backend no online, approved node with workers advertises.

    *profile_hardware* is ``{profile: backend}``; a job's profile is its ``request_profile``, else the
    ``--profile`` in its args. Such jobs stay pending: nothing fails or moves. A capable node that is offline,
    paused or draining does not count as able to run them, and neither does a node whose column is NULL.
    *hardware_backends* is used only by the single-node SQLite backend. Returns 0 with no requirements.
    """
    if not profile_hardware:
      return 0
    hw = json.dumps(profile_hardware, sort_keys=True)
    sql = (
      "SELECT COUNT(*) AS n FROM jobs WHERE status = %s AND "
      + _JOB_REQUIRED_BACKEND_SQL
      + " IS NOT NULL AND NOT EXISTS (SELECT 1 FROM cluster_nodes cn WHERE cn.approval_status = 'approved' AND cn.workers > 0"
      + " AND cn.status = 'online' AND cn.last_seen >= NOW() - make_interval(secs => %s) AND "
      + _JOB_REQUIRED_BACKEND_SQL
      + " = ANY(COALESCE(cn.hwaccel_backends, ARRAY[]::text[])))"
    )
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(sql, (STATUS_PENDING, hw, _stale_or_default(stale_seconds), hw))
        return int(cur.fetchone()["n"])

  def hand_over_job(self, job_id, unavailable_node, node_id=None, claim_token=None, recovery_on_hold=False, profile_hardware=None):
    """Return a running job to pending for another node because *unavailable_node* cannot see its file.

    One transaction locks the row under the owner and claim-token guard and looks
    for a peer that could take it, also one that is restarting (_returning_peer; *recovery_on_hold*
    and *profile_hardware* as in claim_next_job). Only if one exists
    does it record *unavailable_node* in ``unavailable_nodes`` (once, even if it is
    already listed) and release the claim, with HANDOVER_REASON in ``error``; the
    next claim clears that text. retry_count is not touched: the job did not fail.
    Returns HANDOVER_DONE, HANDOVER_NO_PEER (nothing written; the caller fails the
    job as before) or HANDOVER_LOST (the row is no longer this run's; nothing
    written).
    """
    owner_sql, owner_params = _owner_guard(node_id, "%s", claim_token)
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "SELECT id FROM jobs WHERE id = %s AND status = %s" + owner_sql + " FOR UPDATE",
          (job_id, STATUS_RUNNING, *owner_params),
        )
        if cur.fetchone() is None:
          return HANDOVER_LOST
        peer_sql, peer_params = _returning_peer(unavailable_node, recovery_on_hold, profile_hardware)
        cur.execute(
          "SELECT EXISTS (SELECT 1 FROM cluster_nodes cn WHERE " + peer_sql + ") AS has_peer FROM jobs WHERE id = %s",
          (*peer_params, job_id),
        )
        if not cur.fetchone()["has_peer"]:
          return HANDOVER_NO_PEER
        cur.execute(
          """
          UPDATE jobs
          SET status = %s, error = %s, started_at = NULL, completed_at = NULL, worker_id = NULL, node_id = NULL,
              claim_token = NULL,
              unavailable_nodes = CASE
                WHEN %s = ANY(COALESCE(unavailable_nodes, ARRAY[]::text[])) THEN unavailable_nodes
                ELSE array_append(COALESCE(unavailable_nodes, ARRAY[]::text[]), %s)
              END
          WHERE id = %s
          """,
          (STATUS_PENDING, HANDOVER_REASON, unavailable_node, unavailable_node, job_id),
        )
    self.log.info("Job %d handed to another node: its file is not visible on this one" % job_id)
    return HANDOVER_DONE

  def defer_job(self, job_id, delay_seconds, reason=None, node_id=None, claim_token=None):
    """Push a running job back to pending with a delay, without bumping retry_count.

    Used by the worker's pre-ffmpeg gates (e.g. output-filesystem pressure)
    that want to defer the job instead of consuming a retry slot. Returns
    False without writing when the row is no longer running under the given
    node/claim token (a stale run must not reset a re-claimed row).
    """
    delay = max(int(delay_seconds), 0)
    owner_sql, owner_params = _owner_guard(node_id, "%s", claim_token)
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          UPDATE jobs
          SET status = %s, error = %s,
              next_attempt_at = NOW() + interval '%s seconds',
              started_at = NULL, completed_at = NULL, worker_id = NULL, node_id = NULL, claim_token = NULL
          WHERE id = %s AND status = %s
          """
          + owner_sql,
          (STATUS_PENDING, reason, delay, job_id, STATUS_RUNNING, *owner_params),
        )
        deferred = cur.rowcount > 0
    if deferred:
      self.log.debug("Job %d deferred for %ds (%s)" % (job_id, delay, reason or ""))
    return deferred

  def requeue_interrupted_job(self, job_id, reason, node_id=None, claim_token=None):
    """Return a running job to pending after the daemon (or a signal) killed its conversion.

    Does not bump retry_count and applies no delay: the job did not fail, it was
    interrupted. *reason* (the exit code / signal) is kept in jobs.error for the
    operator. Returns False without writing when the row is no longer running on
    this node (cancelled, or already requeued by node recovery).
    """
    owner_sql, owner_params = _owner_guard(node_id, "%s", claim_token)
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          UPDATE jobs
          SET status = %s, error = %s, started_at = NULL, completed_at = NULL, worker_id = NULL, node_id = NULL,
              claim_token = NULL
          WHERE id = %s AND status = %s
          """
          + owner_sql,
          (STATUS_PENDING, reason, job_id, STATUS_RUNNING, *owner_params),
        )
        requeued = cur.rowcount > 0
      if requeued:
        _backfill_one_request_profile(conn, job_id, is_sqlite=False)
    if requeued:
      self.log.info("Job %d requeued after interruption: %s" % (job_id, reason))
    return requeued

  def find_orphaned_running_jobs(self, node_id, exclude_ids, older_than_seconds):
    """Running rows claimed by *node_id* that no local worker holds, started over *older_than_seconds* ago.

    Returns ``[{"id", "claim_token"}]``. Rows of other nodes, rows in *exclude_ids*
    and rows with no started_at are never returned.
    """
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          SELECT id, claim_token FROM jobs
          WHERE status = %s AND node_id = %s
            AND started_at IS NOT NULL AND started_at < NOW() - make_interval(secs => %s)
            AND id != ALL(%s)
          """,
          (STATUS_RUNNING, node_id, older_than_seconds, sorted(exclude_ids or ())),
        )
        rows = cur.fetchall()
    return [{"id": r["id"], "claim_token": r["claim_token"]} for r in rows]

  def fail_job(
    self,
    job_id,
    error=None,
    failure_category=None,
    failure_cause=None,
    node_id=None,
    telemetry=None,
    source_duration_seconds=None,
    claim_token=None,
    input_size=None,
  ):
    """Mark a running job as failed, or requeue with exponential backoff if retries remain.

    The row is locked and must still be running (and owned by *node_id*
    when given); otherwise nothing is written and False is returned.
    """
    owner_sql, owner_params = _owner_guard(node_id, "%s", claim_token)
    with self._conn() as conn:
      requeued = False
      with conn.cursor() as cur:
        cur.execute(
          "SELECT retry_count, max_retries FROM jobs WHERE id = %s AND status = %s" + owner_sql + " FOR UPDATE",
          (job_id, STATUS_RUNNING, *owner_params),
        )
        row = cur.fetchone()
        if row is None:
          return False
        if row["retry_count"] < row["max_retries"]:
          retry_count = row["retry_count"] + 1
          delay = 2**retry_count * 60
          cur.execute(
            """
                        UPDATE jobs
                        SET status = %s, retry_count = %s, error = %s,
                            next_attempt_at = NOW() + interval '%s seconds',
                            failure_category = %s, failure_cause = %s,
                            started_at = NULL, completed_at = NULL, worker_id = NULL, node_id = NULL
                        WHERE id = %s
                    """,
            (STATUS_PENDING, retry_count, error, delay, failure_category, failure_cause, job_id),
          )
          requeued = True
          self.log.debug("Job %d failed (attempt %d/%d), retrying in %ds" % (job_id, retry_count, row["max_retries"], delay))
        else:
          cur.execute(
            """UPDATE jobs SET status = %s, error = %s, completed_at = NOW(),
                                  failure_category = %s, failure_cause = %s
                            WHERE id = %s""",
            (STATUS_FAILED, error, failure_category, failure_cause, job_id),
          )
          self.log.debug("Job %d failed: %s" % (job_id, error))
        # Keep what is known about the source even though the job failed.
        tel_sql, tel_params = _telemetry_sets(telemetry, "%s")
        if source_duration_seconds is not None:
          tel_sql += ", source_duration_seconds = %s"
          tel_params.append(source_duration_seconds)
        if input_size is not None:
          tel_sql += ", input_size_bytes = %s"
          tel_params.append(input_size)
        if tel_sql:
          cur.execute("UPDATE jobs SET " + tel_sql[2:] + " WHERE id = %s", (*tel_params, job_id))
      if requeued:
        _backfill_one_request_profile(conn, job_id, is_sqlite=False)
    return True

  def get_job(self, job_id):
    """Get a specific job by ID."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT * FROM jobs WHERE id = %s", (job_id,))
        row = cur.fetchone()
        return dict(row) if row else None

  def get_job_status(self, job_id):
    """Return only the polling columns (id, status, node_id, claim_token), or None."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT " + _JOB_STATUS_SELECT + " FROM jobs WHERE id = %s", (job_id,))
        row = cur.fetchone()
        return dict(row) if row else None

  def get_jobs(self, status=None, config=None, path=None, profile=None, sort=None, limit=100, offset=0):
    """Get jobs with optional filtering and sort order."""
    query = "SELECT " + _JOB_LIST_SELECT + " FROM jobs WHERE 1=1"
    params = []
    if status:
      query += " AND status = %s"
      params.append(status)
    if config:
      query += " AND config = %s"
      params.append(config)
    if path:
      query += " AND path ILIKE %s ESCAPE '\\'"
      params.append("%" + _escape_like(path) + "%")
    if profile:
      query += " AND request_profile = %s"
      params.append(profile)
    query += " " + _resolve_sort_clause(sort) + " LIMIT %s OFFSET %s"
    params.extend([limit, offset])
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(query, params)
        return [dict(r) for r in cur.fetchall()]

  def get_stats(self):
    """Job counts per status and in total: live rows plus job_stats_archive."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(_STATS_BY_STATUS_SQL)
        stats = {r["status"]: r["count"] for r in cur.fetchall()}
        cur.execute(_STATS_TOTAL_SQL)
        stats["total"] = cur.fetchone()["total"]
    return stats

  def add_archived_counts(self, counts):
    """Add operator-supplied counts to job_stats_archive (baseline seeding)."""
    counts = validate_archive_counts(counts)
    with self._conn() as conn:
      with conn.cursor() as cur:
        for status, value in counts.items():
          cur.execute(_ARCHIVE_UPSERT_SQL.format(p="%s"), (status, value))
    self.log.info("Added archived job counts: %s" % ", ".join("%s=%d" % kv for kv in counts.items()))
    return counts

  def get_metrics(self, window: str = "24h") -> dict:
    """Return cluster-wide job metrics for the requested time window.

    window: "24h" | "7d" | "30d" | "all"
    Returns a dict with keys: available, window, kpis, timeseries, nodes.
    """
    wdef = _METRICS_WINDOW_MAP.get(window)
    filter_clause = f"AND completed_at >= NOW() - INTERVAL '{wdef['filter']}'" if wdef else ""

    with self._conn() as conn:
      with conn.cursor() as cur:
        # Snapshot: real-time pending/running/total (no time filter)
        cur.execute("""
                    SELECT
                        COUNT(*) FILTER (WHERE status = 'pending')  AS pending,
                        COUNT(*) FILTER (WHERE status = 'running')  AS running,
                        COUNT(*)                                     AS total,
                        (SELECT COALESCE(SUM(count), 0) FROM job_stats_archive WHERE status = 'completed')::BIGINT
                                                                     AS archived_completed,
                        (SELECT COALESCE(SUM(count), 0) FROM job_stats_archive WHERE status = 'failed')::BIGINT
                                                                     AS archived_failed,
                        (SELECT COALESCE(SUM(count), 0) FROM job_stats_archive WHERE status = 'cancelled')::BIGINT
                                                                     AS archived_cancelled
                    FROM jobs
                """)
        snap = cur.fetchone()

        # Windowed KPI: completed/failed within the selected window (or all-time)
        cur.execute(f"""
                    SELECT
                        COUNT(*) FILTER (WHERE status = 'completed')                            AS completed,
                        COUNT(*) FILTER (WHERE status = 'failed')                               AS failed,
                        COUNT(*) FILTER (WHERE status = 'cancelled')                            AS cancelled,
                        ROUND(
                            COUNT(*) FILTER (WHERE status = 'failed')::NUMERIC
                            / NULLIF(COUNT(*) FILTER (WHERE status IN ('completed', 'failed')), 0) * 100,
                            2
                        )                                                                        AS failure_rate_pct,
                        AVG(
                            CASE WHEN status = 'completed'
                                      AND started_at IS NOT NULL
                                      AND completed_at IS NOT NULL
                            THEN EXTRACT(EPOCH FROM (completed_at - started_at)) END
                        )                                                                        AS avg_duration_seconds,
                        PERCENTILE_CONT(0.95) WITHIN GROUP (
                            ORDER BY CASE WHEN status = 'completed'
                                               AND started_at IS NOT NULL
                                               AND completed_at IS NOT NULL
                                     THEN EXTRACT(EPOCH FROM (completed_at - started_at)) END
                        )                                                                        AS p95_duration_seconds,
                        AVG(
                            CASE WHEN status = 'completed'
                                      AND input_size_bytes > 0
                                      AND output_size_bytes IS NOT NULL
                            THEN (1.0 - output_size_bytes::FLOAT / input_size_bytes) * 100 END
                        )                                                                        AS avg_compression_pct,
                        COALESCE(SUM(
                          CASE WHEN status = 'completed'
                                    AND input_size_bytes IS NOT NULL
                                    AND output_size_bytes IS NOT NULL
                                    AND input_size_bytes > output_size_bytes
                          THEN input_size_bytes - output_size_bytes END
                        ), 0)                                                                    AS bytes_saved_total,
                        COALESCE(SUM(
                          CASE WHEN status = 'completed'
                                    AND input_size_bytes IS NOT NULL
                                    AND output_size_bytes IS NOT NULL
                                    AND output_size_bytes > input_size_bytes
                          THEN output_size_bytes - input_size_bytes END
                        ), 0)                                                                    AS bytes_grown_total,
                        COALESCE(SUM(
                          CASE WHEN status = 'completed'
                                    AND source_duration_seconds IS NOT NULL
                                    AND source_duration_seconds > 0
                          THEN source_duration_seconds END
                        ), 0) / 60.0                                                             AS minutes_transcoded_total
                    FROM jobs
                    WHERE 1=1 {filter_clause}
                """)
        kpi_row = cur.fetchone()

        # Per-encoder-backend breakdown over the same window.
        cur.execute(f"""
                    SELECT
                        COALESCE(encoder_backend, 'unknown')                                    AS encoder_backend,
                        COUNT(*) FILTER (WHERE status = 'completed')                            AS count,
                        COALESCE(SUM(
                          CASE WHEN status = 'completed'
                                    AND input_size_bytes IS NOT NULL
                                    AND output_size_bytes IS NOT NULL
                                    AND input_size_bytes > output_size_bytes
                          THEN input_size_bytes - output_size_bytes END
                        ), 0)                                                                    AS bytes_saved,
                        COALESCE(SUM(
                          CASE WHEN status = 'completed'
                                    AND source_duration_seconds IS NOT NULL
                                    AND source_duration_seconds > 0
                          THEN source_duration_seconds END
                        ), 0) / 60.0                                                             AS minutes
                    FROM jobs
                    WHERE status = 'completed' {filter_clause}
                    GROUP BY COALESCE(encoder_backend, 'unknown')
                    ORDER BY count DESC
                """)
        encoders = {
          row["encoder_backend"]: {
            "count": int(row["count"] or 0),
            "bytes_saved": int(row["bytes_saved"] or 0),
            "minutes": round(float(row["minutes"] or 0), 2),
          }
          for row in cur.fetchall()
        }

        # Per-failure-category breakdown over the same window.
        cur.execute(f"""
                    SELECT
                        COALESCE(failure_category, 'unknown')                                   AS failure_category,
                        COUNT(*)                                                                AS count
                    FROM jobs
                    WHERE status = 'failed' {filter_clause}
                    GROUP BY COALESCE(failure_category, 'unknown')
                    ORDER BY count DESC
                """)
        failures = {row["failure_category"]: {"count": int(row["count"] or 0)} for row in cur.fetchall()}

        # Time-series: zero-filled buckets per hour (24h) or per day (7d/30d)
        if wdef:
          trunc = wdef["trunc"]
          cur.execute(f"""
                        WITH ts AS (
                            SELECT generate_series(
                                date_trunc('{trunc}', NOW()) - INTERVAL '{wdef["series_offset"]}',
                                date_trunc('{trunc}', NOW()),
                                INTERVAL '{wdef["step"]}'
                            ) AS bucket
                        )
                        SELECT
                            ts.bucket,
                            COALESCE(COUNT(j.id) FILTER (WHERE j.status = 'completed'), 0) AS completed,
                            COALESCE(COUNT(j.id) FILTER (WHERE j.status = 'failed'),    0) AS failed
                        FROM ts
                        LEFT JOIN jobs j
                            ON  date_trunc('{trunc}', j.completed_at) = ts.bucket
                            AND j.status IN ('completed', 'failed')
                        GROUP BY ts.bucket
                        ORDER BY ts.bucket
                    """)
          timeseries = [
            {
              "bucket": row["bucket"].isoformat(),
              "completed": int(row["completed"]),
              "failed": int(row["failed"]),
            }
            for row in cur.fetchall()
          ]
        else:
          timeseries = []

        # Per-node breakdown
        cur.execute(f"""
                    SELECT
                        j.node_id,
                        COALESCE(n.node_name, j.node_id)                                AS node_name,
                        COUNT(*) FILTER (WHERE j.status = 'completed')                  AS completed,
                        COUNT(*) FILTER (WHERE j.status = 'failed')                     AS failed,
                        AVG(
                            CASE WHEN j.status = 'completed'
                                      AND j.started_at IS NOT NULL
                                      AND j.completed_at IS NOT NULL
                            THEN EXTRACT(EPOCH FROM (j.completed_at - j.started_at)) END
                        )                                                                AS avg_duration_seconds
                    FROM jobs j
                    LEFT JOIN cluster_nodes n ON n.node_id = j.node_id
                    WHERE j.node_id IS NOT NULL {filter_clause}
                    GROUP BY j.node_id, n.node_name
                    ORDER BY completed DESC
                """)
        nodes = [
          {
            "node_id": row["node_id"],
            "node_name": row["node_name"],
            "completed": int(row["completed"]),
            "failed": int(row["failed"]),
            "avg_duration_seconds": float(row["avg_duration_seconds"]) if row["avg_duration_seconds"] is not None else None,
          }
          for row in cur.fetchall()
        ]

    completed = int(kpi_row["completed"] or 0)
    failed = int(kpi_row["failed"] or 0)
    cancelled = int(kpi_row["cancelled"] or 0)
    total = int(snap["total"] or 0)
    failure_rate_pct = float(kpi_row["failure_rate_pct"]) if kpi_row["failure_rate_pct"] is not None else None
    if not wdef:
      # All-time totals include jobs whose rows were deleted (job_stats_archive);
      # windowed figures stay live-only because archived rows carry no timestamps.
      archived = {s: int(snap.get("archived_%s" % s) or 0) for s in ARCHIVED_STATUSES}
      if any(archived.values()):
        completed += archived[STATUS_COMPLETED]
        failed += archived[STATUS_FAILED]
        cancelled += archived[STATUS_CANCELLED]
        total += sum(archived.values())
        finished = completed + failed
        failure_rate_pct = round(failed / finished * 100, 2) if finished else None
    th_hours = wdef["throughput_hours"] if wdef else None
    kpis = {
      "completed": completed,
      "failed": failed,
      "cancelled": cancelled,
      "pending": int(snap["pending"] or 0),
      "running": int(snap["running"] or 0),
      "total": total,
      "failure_rate_pct": failure_rate_pct,
      "avg_duration_seconds": float(kpi_row["avg_duration_seconds"]) if kpi_row["avg_duration_seconds"] is not None else None,
      "p95_duration_seconds": float(kpi_row["p95_duration_seconds"]) if kpi_row["p95_duration_seconds"] is not None else None,
      "avg_compression_pct": float(kpi_row["avg_compression_pct"]) if kpi_row["avg_compression_pct"] is not None else None,
      "bytes_saved_total": int(kpi_row["bytes_saved_total"] or 0),
      "bytes_grown_total": int(kpi_row["bytes_grown_total"] or 0),
      "minutes_transcoded_total": round(float(kpi_row["minutes_transcoded_total"] or 0), 2),
      "throughput_per_hour": round(completed / th_hours, 2) if th_hours else None,
    }
    return {
      "available": True,
      "window": window,
      "kpis": kpis,
      "timeseries": timeseries,
      "nodes": nodes,
      "encoders": encoders,
      "failures": failures,
    }

  def get_running_jobs(self):
    """Get all currently running jobs."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT * FROM jobs WHERE status = %s", (STATUS_RUNNING,))
        return [dict(r) for r in cur.fetchall()]

  def cleanup_old_jobs(self, days=30, protect_seconds=0):
    """Delete completed, failed and cancelled jobs older than *days*.

    scanned_files is deliberately left alone: it records every path the scanner
    has handled, and pruning it would make the next scan re-queue the library.

    *protect_seconds* is a floor on the age cutoff (the dedupe window), so a
    finished job that still blocks re-queueing is never removed. Returns the
    number of jobs deleted.
    """
    seconds = max(days * 86400, protect_seconds)
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          _pg_archiving_delete_sql("status IN (%s, %s, %s) AND completed_at < NOW() - make_interval(secs => %s)"),
          (STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED, seconds),
        )
        deleted = cur.rowcount
    if deleted > 0:
      self.log.info("Cleaned up %d old jobs" % deleted)
    return deleted

  def pending_count(self):
    """Get count of pending jobs."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS count FROM jobs WHERE status = %s", (STATUS_PENDING,))
        return cur.fetchone()["count"]

  def pending_count_for_config(self, config):
    """Get count of pending jobs for a specific config."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS count FROM jobs WHERE status = %s AND config = %s", (STATUS_PENDING, config))
        return cur.fetchone()["count"]

  def heartbeat(self, node_id, host, workers, started_at, version=None, hwaccel=None, node_name=None, capabilities=None, missing_roots=None, hwaccel_backends=None):
    """Upsert this node's heartbeat row in cluster_nodes.

    missing_roots is the list of media roots this node cannot see (an empty list
    clears an earlier report; None stores NULL, as a node that cannot check does).

    hwaccel_backends is the list of hardware backends whose startup check passed
    (SMANG-140). An empty list means checked and none; None means not known yet and
    keeps the last report, which is NULL for a node that never sent one (an older
    node), and a NULL column never counts as capable.

    last_claim_attempt becomes the Unix epoch ("never") when it is NULL, and a real attempt is kept: NULL
    then only ever means a node on a previous version, which claim_next_job counts as claiming (SMANG-141).

    started_at is set on INSERT and never overwritten on UPDATE, so it
    always reflects when this daemon process started. A change in
    started_at between heartbeats indicates the node was restarted.

    Preserves 'draining' and 'paused' status on conflict — only resets to
    'online' if the node was in a neutral state.

    Returns None. Commands are now dispatched via the node_commands table.
    """
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    INSERT INTO cluster_nodes (node_id, host, workers, last_seen, started_at,
                        status, running_jobs, pending_jobs, version, hwaccel, node_name, capabilities, missing_roots, hwaccel_backends,
                        last_claim_attempt)
                    VALUES (
                        %s, %s, %s, NOW(), %s, 'online',
                        (SELECT COUNT(*) FROM jobs WHERE status = 'running' AND node_id = %s),
                        (SELECT COUNT(*) FROM jobs WHERE status = 'pending'),
                        %s, %s, %s, %s, %s, %s, 'epoch'
                    )
                    ON CONFLICT (node_id) DO UPDATE SET
                        host         = EXCLUDED.host,
                        workers      = EXCLUDED.workers,
                        last_seen    = NOW(),
                        status       = CASE
                            WHEN cluster_nodes.status IN ('draining', 'paused') THEN cluster_nodes.status
                            ELSE 'online'
                        END,
                        running_jobs = EXCLUDED.running_jobs,
                        pending_jobs = EXCLUDED.pending_jobs,
                        version      = COALESCE(EXCLUDED.version, cluster_nodes.version),
                        hwaccel      = COALESCE(EXCLUDED.hwaccel, cluster_nodes.hwaccel),
                        node_name    = COALESCE(EXCLUDED.node_name, cluster_nodes.node_name),
                        capabilities = COALESCE(EXCLUDED.capabilities, cluster_nodes.capabilities),
                        missing_roots = EXCLUDED.missing_roots,
                        hwaccel_backends = COALESCE(EXCLUDED.hwaccel_backends, cluster_nodes.hwaccel_backends),
                        last_claim_attempt = COALESCE(cluster_nodes.last_claim_attempt, EXCLUDED.last_claim_attempt)
                """,
          (
            node_id,
            host,
            workers,
            started_at,
            node_id,
            version,
            hwaccel,
            node_name or None,
            capabilities,
            None if missing_roots is None else _normalise_roots(missing_roots),
            None if hwaccel_backends is None else sorted(set(hwaccel_backends)),
          ),
        )
    return

  def record_claim_attempt(self, node_id):
    """Note that a worker of *node_id* is trying to claim, at most one write per CLAIM_ATTEMPT_WRITE_SECONDS.

    Busy peers leave jobs only to idle nodes with a recent attempt (see claim_next_job). Call it before the
    claim, never inside it: it commits on its own, so it never waits for or holds the claim's advisory lock.
    A failed write also counts for the limit, so the node's other workers do not repeat it at once.
    """
    now = time.monotonic()
    with self._claim_attempts_lock:
      last = self._claim_attempts.get(node_id)
      if last is not None and now - last < CLAIM_ATTEMPT_WRITE_SECONDS:
        return
      self._claim_attempts[node_id] = now
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("UPDATE cluster_nodes SET last_claim_attempt = NOW() WHERE node_id = %s", (node_id,))

  def is_node_approved(self, node_id):
    """Return True when node approval_status is approved."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT approval_status FROM cluster_nodes WHERE node_id = %s", (node_id,))
        row = cur.fetchone()
        return bool(row and row.get("approval_status") == "approved")

  def set_node_approval(self, node_id, approved=True, actor=None, note=None):
    """Set node approval state and return the updated node row."""
    status = "approved" if approved else "rejected"
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          UPDATE cluster_nodes
          SET approval_status = %s,
              approved_by = %s,
              approved_at = NOW(),
              approval_note = %s
          WHERE node_id = %s
          RETURNING *
          """,
          (status, actor, note, node_id),
        )
        row = cur.fetchone()
        return dict(row) if row else None

  def delete_node(self, node_id):
    """Delete a cluster node row by id. Returns True if deleted."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("DELETE FROM cluster_nodes WHERE node_id = %s", (node_id,))
        return cur.rowcount > 0

  def set_node_status(self, node_id, status):
    """Set cluster_nodes.status for a node. Returns True if a row was updated.

    Used by drain/pause/resume command execution so the DB reflects the
    in-memory worker-pool gate. The heartbeat upsert preserves
    'draining'/'paused' on conflict, so once set here the status persists
    across heartbeats until explicitly cleared (by a 'resume' command).
    """
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("UPDATE cluster_nodes SET status = %s WHERE node_id = %s", (status, node_id))
        return cur.rowcount > 0

  def get_cluster_nodes(self):
    """Return all rows from cluster_nodes ordered by last_seen descending.

    Includes uptime_seconds (seconds since daemon start) derived from started_at,
    and an active_jobs list of {job_id, path, config} for each running job on the node.
    """
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("""
                    SELECT *,
                           EXTRACT(EPOCH FROM (NOW() - started_at))::INT AS uptime_seconds
                    FROM cluster_nodes
                    ORDER BY last_seen DESC
                """)
        nodes = [dict(r) for r in cur.fetchall()]
        if not nodes:
          return nodes
        node_ids = [n["node_id"] for n in nodes]
        cur.execute(
          """
                    SELECT node_id, id AS job_id, path, config
                    FROM jobs
                    WHERE status = 'running' AND node_id = ANY(%s)
                    ORDER BY started_at
                    """,
          (node_ids,),
        )
        jobs_by_node = {}
        for row in cur.fetchall():
          jobs_by_node.setdefault(row["node_id"], []).append({"job_id": row["job_id"], "path": row["path"], "config": row["config"]})
        for node in nodes:
          node["active_jobs"] = jobs_by_node.get(node["node_id"], [])
        return nodes

  def recover_stale_nodes(self, stale_seconds=120):
    """Mark nodes that haven't sent a heartbeat as offline and requeue their jobs.

    Returns a list of (node_id, recovered_job_count) tuples for any nodes cleaned up.
    """
    recovered = []
    # One transaction: lock the stale node rows (SKIP LOCKED so a peer that
    # is already recovering them is not blocked or duplicated), requeue
    # their running jobs and mark them offline, then commit together.
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    SELECT node_id FROM cluster_nodes
                    WHERE status = 'online'
                    AND last_seen < NOW() - make_interval(secs => %s)
                    FOR UPDATE SKIP LOCKED
                """,
          (stale_seconds,),
        )
        stale_nodes = [r["node_id"] for r in cur.fetchall()]

        for stale_node_id in stale_nodes:
          cur.execute(
            """
            UPDATE jobs
            SET status = %s, worker_id = NULL, node_id = NULL, started_at = NULL
            WHERE status = %s AND node_id = %s
            """,
            (STATUS_PENDING, STATUS_RUNNING, stale_node_id),
          )
          job_count = cur.rowcount if isinstance(cur.rowcount, int) and cur.rowcount > 0 else 0
          cur.execute("UPDATE cluster_nodes SET status = 'offline' WHERE node_id = %s", (stale_node_id,))
          recovered.append((stale_node_id, job_count))
      if any(count for _, count in recovered):
        _backfill_request_profile(conn, is_sqlite=False)

    for _stale_node_id, job_count in recovered:
      self.log.warning("Stale cluster node declared offline; requeued %d running jobs" % job_count)
    return recovered

  def mark_node_offline(self, node_id, remove=False):
    """Mark this node offline or remove it from cluster_nodes.

    When remove=True, the node row is deleted entirely. This is intended for
    clean daemon shutdown/restart so the node disappears from cluster status
    immediately instead of lingering as offline.
    """
    requeued = self._requeue_running_jobs_for_node(node_id)
    with self._conn() as conn:
      with conn.cursor() as cur:
        if remove:
          cur.execute("DELETE FROM cluster_nodes WHERE node_id = %s", (node_id,))
        else:
          cur.execute("UPDATE cluster_nodes SET status = 'offline' WHERE node_id = %s", (node_id,))
    if requeued:
      self.log.info("Requeued %d running jobs on shutdown" % requeued)
    if remove:
      self.log.info("Removed this node from cluster registry")

  def send_node_command(self, node_id, command, requested_by=None):
    """Insert a command into node_commands for one or all online nodes.

    node_id may be a specific node ID string, or None to broadcast to all
    online nodes. command should be 'restart', 'shutdown', 'drain', 'pause',
    or 'resume'.
    Returns the list of node_ids that were targeted.
    """
    with self._conn() as conn:
      with conn.cursor() as cur:
        if node_id:
          cur.execute(
            """
            INSERT INTO node_commands (node_id, command, issued_by)
            VALUES (%s, %s, %s)
            """,
            (node_id, command, requested_by),
          )
          return [node_id]
        else:
          cur.execute(
            "SELECT node_id FROM cluster_nodes WHERE status = 'online'",
          )
          targets = [r["node_id"] for r in cur.fetchall()]
          if targets:
            cur.executemany(
              "INSERT INTO node_commands (node_id, command, issued_by) VALUES (%s, %s, %s)",
              [(nid, command, requested_by) for nid in targets],
            )
          return targets

  def poll_node_command(self, node_id):
    """Claim the oldest pending command for node_id, marking it 'executing'.

    Uses SELECT FOR UPDATE SKIP LOCKED so concurrent callers cannot claim
    the same row. Returns the claimed row as a dict, or None if no pending
    command exists.
    """
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          SELECT * FROM node_commands
          WHERE node_id = %s AND status = 'pending'
          ORDER BY issued_at ASC
          LIMIT 1
          FOR UPDATE SKIP LOCKED
          """,
          (node_id,),
        )
        row = cur.fetchone()
        if row is None:
          return None
        cur.execute(
          "UPDATE node_commands SET status = 'executing' WHERE id = %s",
          (row["id"],),
        )
        return dict(row)

  def ack_node_command(self, cmd_id, status):
    """Update the status of a node_commands row by id."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "UPDATE node_commands SET status = %s WHERE id = %s",
          (status, cmd_id),
        )

  def insert_logs(self, records):
    """Bulk insert log records into the logs table.

    Each record is a dict with keys: node_id, level, logger, message.
    """
    if not records:
      return
    # Called from the log handler's background writer thread. Never wait for
    # a slot: a full pool would otherwise hold up the bounded shutdown and
    # restart flush. The handler counts and reports a batch that fails.
    with self._conn(timeout=0) as conn:
      with conn.cursor() as cur:
        cur.executemany(
          "INSERT INTO logs (node_id, level, logger, message) VALUES (%s, %s, %s, %s)",
          [(r["node_id"], r["level"], r.get("logger"), r["message"]) for r in records],
        )

  def cleanup_old_logs(self, days):
    """Delete log entries older than *days* days. Returns count deleted."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "DELETE FROM logs WHERE timestamp < NOW() - make_interval(days => %s)",
          (days,),
        )
        return cur.rowcount

  def get_logs(self, node_id=None, level=None, limit=100, offset=0):
    """Return log entries with optional node_id and level filters.

    Results are ordered newest-first. limit and offset support pagination.
    """
    query = "SELECT id, node_id, level, logger, message, timestamp FROM logs WHERE 1=1"
    params = []
    if node_id:
      query += " AND node_id = %s"
      params.append(node_id)
    if level:
      query += " AND level = %s"
      params.append(level)
    query += " ORDER BY timestamp DESC LIMIT %s OFFSET %s"
    params.extend([limit, offset])
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(query, params)
        return [dict(r) for r in cur.fetchall()]

  def expire_offline_nodes(self, expiry_days):
    """Hard-delete offline nodes whose last_seen is older than expiry_days.

    One statement re-checks ``status = 'offline'`` and ``last_seen`` as it
    deletes, so a node that reconnects meanwhile keeps its row and approval.
    The deleted nodes' node_commands rows go in the same statement.
    Returns list of deleted node_ids.
    """
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          WITH expired AS (
            DELETE FROM cluster_nodes
            WHERE status = 'offline'
            AND last_seen < NOW() - make_interval(days => %s)
            RETURNING node_id
          ), commands AS (
            DELETE FROM node_commands WHERE node_id IN (SELECT node_id FROM expired)
          )
          SELECT node_id FROM expired
          """,
          (expiry_days,),
        )
        expired = [r["node_id"] for r in cur.fetchall()]
    if expired:
      self.log.info("Expired %d offline node(s)" % len(expired))
    return expired

  def cleanup_orphaned_commands(self, node_ids):
    """Delete node_commands rows for node_ids that no longer exist in cluster_nodes."""
    if not node_ids:
      return 0
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("DELETE FROM node_commands WHERE node_id = ANY(%s)", (node_ids,))
        return cur.rowcount

  def archive_logs(self, before_days, write_batch):
    """Move log rows older than *before_days* out of the DB through *write_batch*.

    In one transaction: lock the aged rows (``FOR UPDATE SKIP LOCKED``, so
    nodes archiving at the same time never write the same row twice), pass
    them to ``write_batch(rows)``, then delete exactly the ids it returns,
    i.e. the rows it wrote to an archive. Rows that cross the cutoff while
    this runs are not selected, so they are never deleted unarchived.
    Returns the number of rows deleted.
    """
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          SELECT id, node_id, level, logger, message, timestamp
          FROM logs
          WHERE timestamp < NOW() - make_interval(days => %s)
          ORDER BY node_id, timestamp
          FOR UPDATE SKIP LOCKED
          """,
          (before_days,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        if not rows:
          return 0
        archived_ids = sorted(set(write_batch(rows) or ()))
        if not archived_ids:
          return 0
        cur.execute("DELETE FROM logs WHERE id = ANY(%s)", (archived_ids,))
        return cur.rowcount

  def requeue_job(self, job_id):
    """Reset a failed job back to pending. Returns True if the job was requeued."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE jobs
                    SET status = %s, worker_id = NULL, node_id = NULL,
                        error = NULL, unavailable_nodes = NULL, started_at = NULL, completed_at = NULL
                    WHERE id = %s AND status = %s
                """,
          (STATUS_PENDING, job_id, STATUS_FAILED),
        )
        requeued = cur.rowcount > 0
      if requeued:
        _backfill_one_request_profile(conn, job_id, is_sqlite=False)
    if requeued:
      self.log.info("Requeued failed job %d" % job_id)
    return requeued

  def requeue_failed_jobs(self, config=None):
    """Reset all failed jobs (optionally filtered by config) back to pending."""
    sql = """
            UPDATE jobs
            SET status = %s, worker_id = NULL, node_id = NULL,
                error = NULL, unavailable_nodes = NULL, started_at = NULL, completed_at = NULL
            WHERE status = %s
        """
    params = [STATUS_PENDING, STATUS_FAILED]
    if config:
      sql += " AND config = %s"
      params.append(config)
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(sql, params)
        count = cur.rowcount
      if count > 0:
        _backfill_request_profile(conn, is_sqlite=False)
    if count > 0:
      self.log.info("Requeued %d failed jobs" % count)
    return count

  def cancel_job(self, job_id):
    """Cancel a pending or running job. Returns True if the job was updated."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE jobs
                    SET status = 'cancelled', error = 'Cancelled by user',
                        completed_at = NOW()
                    WHERE id = %s AND status IN (%s, %s)
                    RETURNING id
                """,
          (job_id, STATUS_PENDING, STATUS_RUNNING),
        )
        cancelled = cur.fetchone() is not None
    if cancelled:
      self.log.info("Cancelled job %d" % job_id)
    return cancelled

  def get_job_statuses(self, job_ids):
    """Return ``{id: polling-columns dict}`` for the ids that exist, in one query."""
    ids = [int(j) for j in (job_ids or [])]
    if not ids:
      return {}
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT " + _JOB_STATUS_SELECT + " FROM jobs WHERE id = ANY(%s)", (ids,))
        return {row["id"]: dict(row) for row in cur.fetchall()}

  def requeue_jobs(self, job_ids):
    """Requeue the failed jobs among *job_ids* in one UPDATE. Returns the ids requeued."""
    ids = [int(j) for j in (job_ids or [])]
    if not ids:
      return []
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE jobs
                    SET status = %s, worker_id = NULL, node_id = NULL,
                        error = NULL, unavailable_nodes = NULL, started_at = NULL, completed_at = NULL
                    WHERE status = %s AND id = ANY(%s)
                    RETURNING id
                """,
          (STATUS_PENDING, STATUS_FAILED, ids),
        )
        requeued = [row["id"] for row in cur.fetchall()]
      if requeued:
        _backfill_request_profile(conn, is_sqlite=False)
    if requeued:
      self.log.info("Requeued %d failed jobs by id" % len(requeued))
    return requeued

  def cancel_jobs(self, job_ids):
    """Cancel the pending or running jobs among *job_ids* in one UPDATE. Returns the ids cancelled."""
    ids = [int(j) for j in (job_ids or [])]
    if not ids:
      return []
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE jobs
                    SET status = 'cancelled', error = 'Cancelled by user',
                        completed_at = NOW()
                    WHERE id = ANY(%s) AND status IN (%s, %s)
                    RETURNING id
                """,
          (ids, STATUS_PENDING, STATUS_RUNNING),
        )
        cancelled = [row["id"] for row in cur.fetchall()]
    if cancelled:
      self.log.info("Cancelled %d jobs by id" % len(cancelled))
    return cancelled

  def set_job_priority(self, job_id, priority):
    """Set the priority of a pending job. Returns True if the job was updated."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "UPDATE jobs SET priority = %s WHERE id = %s AND status = %s RETURNING id",
          (priority, job_id, STATUS_PENDING),
        )
        updated = cur.fetchone() is not None
    if updated:
      self.log.info("Set priority %d for job %d" % (priority, job_id))
    return updated

  def delete_failed_jobs(self):
    """Delete all jobs with status 'failed'. Returns count deleted."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(_pg_archiving_delete_sql("status = %s"), (STATUS_FAILED,))
        deleted = cur.rowcount
    if deleted > 0:
      self.log.info("Deleted %d failed jobs" % deleted)
    return deleted

  def delete_jobs(self, job_ids):
    """Delete a specific set of jobs by id. Returns the list of ids actually deleted.

    The caller is responsible for cancelling any running subprocesses
    before calling this — this method only removes the row.
    """
    ids = [int(j) for j in (job_ids or [])]
    if not ids:
      return []
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(_pg_archiving_delete_sql("id = ANY(%s)"), (ids,))
        deleted = [row["id"] for row in cur.fetchall()]
    if deleted:
      self.log.info("Deleted %d jobs by id" % len(deleted))
    return deleted

  def delete_offline_nodes(self):
    """Delete cluster_nodes rows where status is not 'online'. Returns count deleted."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("DELETE FROM cluster_nodes WHERE status != 'online'")
        deleted = cur.rowcount
    if deleted > 0:
      self.log.info("Deleted %d offline nodes" % deleted)
    return deleted

  def delete_all_jobs(self):
    """Delete every row from the jobs table. Returns count deleted."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(_pg_archiving_delete_sql(""))
        deleted = cur.rowcount
    self.log.info("Deleted all jobs (%d rows)" % deleted)
    return deleted

  def filter_unscanned(self, paths):
    """Return the subset of paths not yet recorded in scanned_files."""
    if not paths:
      return []
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "SELECT path FROM scanned_files WHERE path = ANY(%s)",
          (paths,),
        )
        already = {row["path"] for row in cur.fetchall()}
    return [p for p in paths if p not in already]

  def record_scanned(self, paths):
    """Record paths as scanned. Ignores duplicates."""
    if not paths:
      return
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.executemany(
          "INSERT INTO scanned_files (path) VALUES (%s) ON CONFLICT DO NOTHING",
          [(p,) for p in paths],
        )

  # ------------------------------------------------------------------
  # Library audit (distributed scanner)
  # ------------------------------------------------------------------

  _AUDIT_ENUMERATE_LOCK_KEY = 4242000001  # arbitrary stable bigint for pg_advisory lock

  def create_audit_run(self, scope_paths, triggered_by):
    """Create a new audit run; returns its id."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "INSERT INTO library_audit_runs (status, triggered_by, scope_paths) VALUES (%s, %s, %s) RETURNING id",
          (AUDIT_RUN_ENUMERATING, triggered_by, list(scope_paths)),
        )
        return cur.fetchone()["id"]

  def set_audit_run_status(self, audit_id, status, error=None):
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "UPDATE library_audit_runs SET status = %s, error = COALESCE(%s, error) WHERE id = %s",
          (status, error, audit_id),
        )

  def enqueue_audit_units(self, audit_id, units):
    """``units`` is iterable of (path, kind_hint). Returns row count inserted."""
    rows = list(units)
    if not rows:
      return 0
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.executemany(
          "INSERT INTO library_audit_queue (audit_id, path, kind_hint) VALUES (%s, %s, %s)",
          [(audit_id, p, k) for (p, k) in rows],
        )
        cur.execute(
          "UPDATE library_audit_runs SET total_units = total_units + %s, status = %s WHERE id = %s",
          (len(rows), AUDIT_RUN_PROBING, audit_id),
        )
    return len(rows)

  def claim_audit_units(self, node_id, audit_id, batch=50):
    """Atomic batch claim. Mirrors claim_next_job's FOR UPDATE SKIP LOCKED pattern."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE library_audit_queue q
                       SET status = %s, claimed_by = %s, claimed_at = NOW()
                      FROM (
                            SELECT id FROM library_audit_queue
                             WHERE audit_id = %s AND status = %s
                             ORDER BY id LIMIT %s
                             FOR UPDATE SKIP LOCKED
                           ) sub
                     WHERE q.id = sub.id
                    RETURNING q.id, q.audit_id, q.path, q.kind_hint
                    """,
          (AUDIT_UNIT_CLAIMED, node_id, audit_id, AUDIT_UNIT_PENDING, batch),
        )
        return [dict(r) for r in cur.fetchall()]

  def mark_audit_unit_done(self, unit_id, error=None):
    status = AUDIT_UNIT_ERROR if error else AUDIT_UNIT_DONE
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE library_audit_queue
                       SET status = %s, finished_at = NOW(), error = %s
                     WHERE id = %s
                    RETURNING audit_id
                    """,
          (status, error, unit_id),
        )
        row = cur.fetchone()
        if row:
          cur.execute(
            "UPDATE library_audit_runs SET done_units = done_units + 1 WHERE id = %s",
            (row["audit_id"],),
          )

  def release_stale_audit_claims(self, stale_seconds):
    """Reset claimed-but-orphaned units back to pending. Returns row count."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE library_audit_queue
                       SET status = %s, claimed_by = NULL, claimed_at = NULL
                     WHERE status = %s
                       AND claimed_at < NOW() - make_interval(secs => %s)
                    """,
          (AUDIT_UNIT_PENDING, AUDIT_UNIT_CLAIMED, int(stale_seconds)),
        )
        return cur.rowcount

  def requeue_audit_claims_for_node(self, node_id):
    """On worker startup, undo any claims this node still owns from a prior run."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE library_audit_queue
                       SET status = %s, claimed_by = NULL, claimed_at = NULL
                     WHERE status = %s AND claimed_by = %s
                    """,
          (AUDIT_UNIT_PENDING, AUDIT_UNIT_CLAIMED, node_id),
        )
        return cur.rowcount

  def list_active_audit_runs(self):
    """Runs that still have pending or claimed units to probe."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    SELECT id, scope_paths, total_units, done_units
                      FROM library_audit_runs
                     WHERE status IN (%s, %s, %s)
                     ORDER BY id
                    """,
          (AUDIT_RUN_QUEUED, AUDIT_RUN_ENUMERATING, AUDIT_RUN_PROBING),
        )
        return [dict(r) for r in cur.fetchall()]

  def complete_finished_audit_runs(self):
    """Flip any probing run with zero pending+claimed units to completed.

    Only the enumerator (holding the advisory lock) should call this.
    """
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    UPDATE library_audit_runs r
                       SET status = %s, completed_at = NOW()
                     WHERE r.status = %s
                       AND NOT EXISTS (
                           SELECT 1 FROM library_audit_queue q
                            WHERE q.audit_id = r.id
                              AND q.status IN (%s, %s)
                       )
                    RETURNING r.id
                    """,
          (AUDIT_RUN_COMPLETED, AUDIT_RUN_PROBING, AUDIT_UNIT_PENDING, AUDIT_UNIT_CLAIMED),
        )
        return [r["id"] for r in cur.fetchall()]

  def get_audit_run(self, audit_id):
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT * FROM library_audit_runs WHERE id = %s", (audit_id,))
        row = cur.fetchone()
        if not row:
          return None
        cur.execute(
          """
                    SELECT claimed_by, COUNT(*) AS units
                      FROM library_audit_queue
                     WHERE audit_id = %s AND status IN (%s, %s)
                     GROUP BY claimed_by
                    """,
          (audit_id, AUDIT_UNIT_CLAIMED, AUDIT_UNIT_DONE),
        )
        per_node = [dict(r) for r in cur.fetchall()]
        out = dict(row)
        out["per_node_progress"] = per_node
        return out

  def list_audit_runs(self, limit=50, offset=0):
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "SELECT * FROM library_audit_runs ORDER BY id DESC LIMIT %s OFFSET %s",
          (limit, offset),
        )
        return [dict(r) for r in cur.fetchall()]

  def try_acquire_audit_enumerate_lock(self):
    """Best-effort exclusive lock so only one node enumerates. Session-scoped.

    Returns the open connection on success (caller must release); None when
    another node already holds it.
    """
    conn = self._getconn()
    try:
      with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s) AS ok", (self._AUDIT_ENUMERATE_LOCK_KEY,))
        ok = cur.fetchone()["ok"]
      if not ok:
        self._putconn(conn)
        return None
      return conn
    except Exception:
      self._putconn(conn)
      raise

  def release_audit_enumerate_lock(self, conn):
    if conn is None:
      return
    unlocked = False
    try:
      with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_unlock(%s)", (self._AUDIT_ENUMERATE_LOCK_KEY,))
      conn.commit()
      unlocked = True
    except Exception:
      try:
        conn.rollback()
      except Exception:
        pass
    finally:
      # A session lock that failed to unlock must not go back into the pool,
      # or it stays held for as long as that connection lives.
      self._putconn(conn, close=not unlocked)

  def upsert_finding(self, kind, path, details, audit_id=None):
    """Insert or refresh a finding; reopens dismissed/resolved findings if they recur.

    Returns the finding id.
    """
    payload = json.dumps(details or {})
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    INSERT INTO library_findings (kind, path, details, status, audit_id)
                    VALUES (%s, %s, %s::jsonb, %s, %s)
                    ON CONFLICT (kind, path) DO UPDATE
                       SET last_seen_at = NOW(),
                           details      = EXCLUDED.details,
                           audit_id     = EXCLUDED.audit_id,
                           status       = CASE
                                            WHEN library_findings.status IN ('dismissed', 'resolved')
                                              THEN %s
                                            ELSE library_findings.status
                                          END
                    RETURNING id
                    """,
          (kind, path, payload, STATUS_OPEN, audit_id, STATUS_OPEN),
        )
        return cur.fetchone()["id"]

  def get_findings(self, status=None, kind=None, path=None, limit=50, offset=0):
    where = []
    params = []
    if status:
      where.append("status = %s")
      params.append(status)
    if kind:
      where.append("kind = %s")
      params.append(kind)
    if path:
      where.append("path = %s")
      params.append(path)
    sql = "SELECT * FROM library_findings"
    if where:
      sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY last_seen_at DESC LIMIT %s OFFSET %s"
    params.extend([limit, offset])
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]

  def get_finding(self, finding_id):
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("SELECT * FROM library_findings WHERE id = %s", (finding_id,))
        row = cur.fetchone()
        return dict(row) if row else None

  def set_finding_status(self, finding_id, status):
    """Transition a finding through the open → acked/dismissed/resolved lifecycle."""
    ts_field = {
      "acked": "acked_at",
      "resolved": "resolved_at",
    }.get(status)
    sql = "UPDATE library_findings SET status = %s"
    params = [status]
    if ts_field:
      sql += ", %s = NOW()" % ts_field
    sql += " WHERE id = %s"
    params.append(finding_id)
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount

  def record_media_id(self, audit_id, path, media_id):
    """Upsert an observed (audit_id, path) → media_id for later duplicate-ID rollup."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    INSERT INTO library_audit_media_ids (audit_id, path, media_id)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (audit_id, path) DO UPDATE SET media_id = EXCLUDED.media_id
                    """,
          (audit_id, path, media_id),
        )

  def find_duplicate_media_ids(self, audit_id):
    """Return {media_id: [paths]} for ids observed at ≥2 paths in the run."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
                    SELECT media_id, ARRAY_AGG(path ORDER BY path) AS paths
                      FROM library_audit_media_ids
                     WHERE audit_id = %s
                     GROUP BY media_id
                    HAVING COUNT(*) > 1
                    """,
          (audit_id,),
        )
        return {r["media_id"]: r["paths"] for r in cur.fetchall()}

  def purge_audit_media_ids(self, audit_id):
    """Drop the scratch media-id rows once duplicate rollup has finished."""
    with self._conn() as conn:
      with conn.cursor() as cur:
        cur.execute("DELETE FROM library_audit_media_ids WHERE audit_id = %s", (audit_id,))
        return cur.rowcount
