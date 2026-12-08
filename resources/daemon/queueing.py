"""Shared queue-admission helpers for the scanner and the webhook/queue handlers.

Every path that creates a job goes through these helpers so a file is judged
the same way no matter how it was discovered: paths are normalised before the
duplicate check, same-extension and recycle-bin files are skipped, and files
completed within the configured window are not queued again.
"""

import os
from dataclasses import dataclass

from resources.daemon import metrics_prom

SKIP_SAME_EXTENSION = "same_as_output_extension"
SKIP_RECYCLE_BIN = "recycle_bin"
SKIP_RECENTLY_COMPLETED = "recently_completed"
NO_ROUTING_MATCH = "no_routing_match"
PROFILE_LOOKUP_FAILED = "profile_lookup_failed"
DUPLICATE = "duplicate"

# queue_media_path outcome statuses (DUPLICATE doubles as one).
QUEUED = "queued"
SKIPPED = "skipped"
REFUSED = "refused"


def normalise_job_path(path):
  """Collapse duplicate separators, ``.`` and ``..`` segments and trailing slashes."""
  if not path or not isinstance(path, str):
    return path
  return os.path.normpath(path)


def dedupe_window_seconds(path_config_manager):
  """Seconds a completed job blocks re-queueing its path (0 disables)."""
  value = getattr(path_config_manager, "job_dedupe_window_seconds", 0)
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return 0
  return max(0, int(value))


def skip_reason(path_config_manager, path):
  """Return why *path* must not be queued, or None. Only a real ``True`` counts as a hit."""
  skip_same_ext = getattr(path_config_manager, "should_skip_same_extension", None)
  if callable(skip_same_ext) and skip_same_ext(path) is True:
    return SKIP_SAME_EXTENSION
  is_recycle = getattr(path_config_manager, "is_recycle_bin_path", None)
  if callable(is_recycle) and is_recycle(path) is True:
    return SKIP_RECYCLE_BIN
  return None


def queue_job(job_db, path_config_manager, path, config, args=None, **kwargs):
  """Add a job with the shared dedupe rules. Returns the job id, or None when it was a duplicate."""
  return job_db.add_job(
    normalise_job_path(path),
    config,
    args,
    dedupe_window_seconds=dedupe_window_seconds(path_config_manager),
    **kwargs,
  )


def duplicate_outcome(job_db, path_config_manager, path, kind="convert"):
  """Explain why ``queue_job`` returned None: ``(DUPLICATE | SKIP_RECENTLY_COMPLETED, job_id or None)``."""
  path = normalise_job_path(path)
  existing = job_db.find_active_job(path, kind=kind) if kind != "convert" else job_db.find_active_job(path)
  if existing:
    return DUPLICATE, existing["id"]
  window = dedupe_window_seconds(path_config_manager)
  if window > 0:
    recent = job_db.find_recent_completed_job(path, kind, window)
    if recent:
      return SKIP_RECENTLY_COMPLETED, recent["id"]
  return DUPLICATE, None


def known_config(path_config_manager, config_override):
  """The daemon's own config path when *config_override* resolves to it, else None.

  Both sides go through ``os.path.realpath`` so ``..`` segments and symlinks cannot
  smuggle in another file. The trusted configured value is returned, never the request string.
  """
  known = getattr(path_config_manager, "default_config", None)
  if not config_override or not isinstance(config_override, str) or not isinstance(known, str) or not known:
    return None
  if os.path.realpath(config_override) == os.path.realpath(known):
    return known
  return None


def configured_roots(path_config_manager):
  """Real paths of every configured media root: scan paths, routing matches and path-rewrite endpoints.

  With none configured the filesystem root is returned, so a daemon without routing keeps accepting any path.
  """
  raw = []
  try:
    raw.extend(path_config_manager.routing_match_paths())
    raw.extend(sp.get("path") for sp in path_config_manager.scan_paths if isinstance(sp, dict))
    for rw in path_config_manager.path_rewrites:
      if isinstance(rw, dict):
        raw.extend((rw.get("from"), rw.get("to")))
  except (AttributeError, TypeError):
    pass
  roots = {os.path.realpath(r) for r in raw if isinstance(r, str) and r}
  return sorted(roots) or [os.sep]


def resolve_media_path(path_config_manager, path):
  """Real path of *path* when it lies inside a configured media root, else None.

  ``..`` traversal and symlinks leading outside every root are rejected because
  containment is checked on the ``os.path.realpath`` result.
  """
  if not path or not isinstance(path, str):
    return None
  real = os.path.realpath(path)
  for root in configured_roots(path_config_manager):
    if real == root:
      return root  # the configured root itself, not the request value
    # Normalise first, then require the allow-listed root prefix (with a trailing
    # separator, so /media2 never matches /media) before the path is returned.
    prefix = root if root.endswith(os.sep) else root + os.sep
    if real.startswith(prefix):
      return real
  return None


def resolve_config(path_config_manager, path, config_override=None):
  """Config file for *path*: the daemon's own config when named as *config_override*, otherwise the routing match."""
  trusted = known_config(path_config_manager, config_override)
  if trusted and os.path.exists(trusted):
    return trusted
  return path_config_manager.get_config_for_path(path)


def resolve_profile(path_config_manager, path):
  """Routing profile for *path*, or None. A failing lookup raises; callers decide how to fail."""
  getter = getattr(path_config_manager, "get_profile_for_path", None)
  if not callable(getter):
    return None
  profile = getter(path)
  return profile if isinstance(profile, str) and profile else None


def merge_default_args(path_config_manager, path, extra_args):
  """Prepend ``daemon.default-args`` to *extra_args*; a flag the caller passes drops the default."""
  getter = getattr(path_config_manager, "get_args_for_path", None)
  default_args = getter(path) if callable(getter) else None
  if not isinstance(default_args, (list, tuple)) or not default_args:
    return list(extra_args)
  caller_flags = {a.lstrip("-") for a in extra_args if a.startswith("-")}
  filtered_defaults = [a for a in default_args if not a.startswith("-") or a.lstrip("-") not in caller_flags]
  return filtered_defaults + list(extra_args)


def merge_profile_arg(args, profile):
  """Append ``--profile <profile>`` unless the caller already supplied one."""
  merged = list(args)
  if profile and "--profile" not in merged and "-p" not in merged:
    merged.extend(["--profile", profile])
  return merged


@dataclass(frozen=True)
class QueueOutcome:
  """Result of ``queue_media_path``: ``status`` is QUEUED, SKIPPED, REFUSED or DUPLICATE."""

  status: str
  path: str
  reason: str | None = None
  job_id: int | None = None
  config: str | None = None
  profile: str | None = None


def _routing_miss(pcm, path, config_override):
  if not getattr(pcm, "strict_routing", False) or config_override:
    return False
  has_match = getattr(pcm, "has_routing_match", None)
  return callable(has_match) and not has_match(path)


def queue_media_path(
  job_db,
  path_config_manager,
  path,
  *,
  extra_args=(),
  config_override=None,
  max_retries=0,
  request_source=None,
  routing_first=False,
  skip_on_profile_error=False,
):
  """Admit one media file: normalise, skip/strict-routing checks, resolve config/profile/args, dedupe, add the job.

  Shared by the scanner and the webhook/queue handlers; callers keep their own
  logging, responses and bookkeeping. Strict routing is waived when an explicit
  *config_override* is given, which also suppresses the routing profile.

  *routing_first* checks strict routing before the skip rules, so a file failing
  both reports the routing miss (the scanner warns on it). A failing profile
  lookup raises unless *skip_on_profile_error*, which returns SKIPPED with
  ``PROFILE_LOOKUP_FAILED`` instead.
  """
  pcm = path_config_manager
  path = normalise_job_path(path)
  if routing_first and _routing_miss(pcm, path, config_override):
    return QueueOutcome(REFUSED, path, NO_ROUTING_MATCH)
  reason = skip_reason(pcm, path)
  if reason:
    return QueueOutcome(SKIPPED, path, reason)
  if not routing_first and _routing_miss(pcm, path, config_override):
    return QueueOutcome(REFUSED, path, NO_ROUTING_MATCH)
  config = resolve_config(pcm, path, config_override)
  if config_override:
    profile = None
  elif skip_on_profile_error:
    try:
      profile = resolve_profile(pcm, path)
    except Exception:
      return QueueOutcome(SKIPPED, path, PROFILE_LOOKUP_FAILED, config=config)
  else:
    profile = resolve_profile(pcm, path)
  args = merge_profile_arg(merge_default_args(pcm, path, extra_args), profile)
  job_id = queue_job(job_db, pcm, path, config, args, max_retries=max_retries, request_source=request_source, request_profile=profile)
  if job_id is None:
    outcome, existing_id = duplicate_outcome(job_db, pcm, path)
    if outcome == SKIP_RECENTLY_COMPLETED:
      return QueueOutcome(SKIPPED, path, outcome, existing_id, config, profile)
    return QueueOutcome(DUPLICATE, path, None, existing_id, config, profile)
  metrics_prom.record_job_enqueued(request_source, profile)
  return QueueOutcome(QUEUED, path, None, job_id, config, profile)
