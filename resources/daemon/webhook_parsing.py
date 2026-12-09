import json
import re as _re
import shlex

from resources.daemon.job_kinds import forbidden_arg

_ARR_TVDB_RE = _re.compile(r"\{tvdb-(\d+)\}", _re.IGNORECASE)
_ARR_TMDB_RE = _re.compile(r"\{tmdb-(\d+)\}", _re.IGNORECASE)
_ARR_PROFILE_TAG_PREFIX = "sma-profile-"
# Webhook max_retries is clamped to 0..MAX_WEBHOOK_RETRIES so a failing job cannot retry forever.
MAX_WEBHOOK_RETRIES = 10
# A legitimate multi-episode file (a double/triple-length episode, an anime OVA bundle) is
# rarely more than a handful of episodes. Sonarr's own release-name matching occasionally
# mismatches a single normal episode file against an entire season; past this count it is
# treated as a Sonarr-side match error rather than trusted, so SMA-NG never renames or tags
# one file as if it were the whole season.
MAX_PLAUSIBLE_EPISODES_PER_FILE = 4


def _extract_arr_tags(tags):
  """Return ``(tag_ids, tag_labels)`` from ARR payload tag values.

  Sonarr/Radarr webhook payloads may expose tags as integer IDs, label
  strings, or objects depending on version/plugin shape.
  """
  tag_ids = []
  tag_labels = []
  if not isinstance(tags, list):
    return tag_ids, tag_labels
  for tag in tags:
    if isinstance(tag, int):
      tag_ids.append(tag)
      continue
    if isinstance(tag, str):
      value = tag.strip()
      if not value:
        continue
      if value.isdigit():
        tag_ids.append(int(value))
      else:
        tag_labels.append(value)
      continue
    if isinstance(tag, dict):
      tag_id = tag.get("id")
      if isinstance(tag_id, int):
        tag_ids.append(tag_id)
      label = tag.get("label")
      if isinstance(label, str) and label.strip():
        tag_labels.append(label.strip())
  return tag_ids, tag_labels


def _extract_profile_from_tag_labels(tag_labels):
  """Return profile override from an ARR tag label, or ``None``.

  Matches labels like ``sma-profile-lq`` and returns ``lq``.
  """
  for label in tag_labels or []:
    normalized = str(label).strip()
    lowered = normalized.lower()
    if lowered.startswith(_ARR_PROFILE_TAG_PREFIX) and len(lowered) > len(_ARR_PROFILE_TAG_PREFIX):
      return normalized[len(_ARR_PROFILE_TAG_PREFIX) :].strip()
  return None


def _dict(value):
  """Return *value* when it is a dict, else an empty dict (malformed nested payload objects)."""
  return value if isinstance(value, dict) else {}


def _parse_max_retries(value):
  """Return *value* as an int clamped to 0..MAX_WEBHOOK_RETRIES, or None when it is not an integer.

  Accepts a JSON integer or a string of digits (optionally signed); rejects bools, floats, lists and other text.
  """
  if isinstance(value, bool):
    return None
  if isinstance(value, str):
    text = value.strip()
    if not _re.fullmatch(r"[+-]?[0-9]+", text):
      return None
    value = int(text)
  if not isinstance(value, int):
    return None
  return min(max(value, 0), MAX_WEBHOOK_RETRIES)


def parse_generic_webhook_body(body_text, content_type, send_json_response):
  """Parse generic webhook input into (path, extra_args, config_override, max_retries)."""
  if not body_text:
    send_json_response(400, {"error": "Empty request body"})
    return None, [], None, 0

  path = None
  extra_args = []
  config_override = None
  max_retries = 0

  if "application/json" in content_type:
    try:
      data = json.loads(body_text)
      if isinstance(data, dict):
        path = data.get("path") or data.get("file") or data.get("input")
        extra_args = data.get("args")
        if extra_args is None:
          extra_args = []
        config_override = data.get("config")
        max_retries = _parse_max_retries(data.get("max_retries", 0))
        if max_retries is None:
          send_json_response(400, {"error": "max_retries must be an integer"})
          return None, [], None, 0
        if isinstance(extra_args, str):
          extra_args = shlex.split(extra_args)
        if not isinstance(extra_args, list) or not all(isinstance(a, str) for a in extra_args):
          send_json_response(400, {"error": "args must be a list of strings"})
          return None, [], None, 0
        bad = forbidden_arg(extra_args)
        if bad:
          send_json_response(400, {"error": "Argument %s is set by the daemon and cannot be passed" % bad})
          return None, [], None, 0
        if config_override is not None and not isinstance(config_override, str):
          send_json_response(400, {"error": "config must be a string"})
          return None, [], None, 0
      elif isinstance(data, str):
        path = data
    except json.JSONDecodeError:
      path = body_text
    except (ValueError, TypeError) as exc:
      send_json_response(400, {"error": "Invalid webhook body", "message": str(exc)})
      return None, [], None, 0
  else:
    path = body_text

  if path and not isinstance(path, str):
    send_json_response(400, {"error": "path must be a string"})
    return None, [], None, 0
  if not path:
    send_json_response(400, {"error": "No path provided"})
    return None, [], None, 0

  return path, extra_args, config_override, max_retries


def parse_sonarr_body(body_text, send_json_response, forward_event=None):
  """Parse Sonarr webhook input into (path, extra_args, profile_override, tag_ids).

  Non-``Download`` events are handed to *forward_event(data)* when given
  (which must send the response); otherwise they are rejected with 400.
  """
  if not body_text:
    send_json_response(400, {"error": "Empty request body"})
    return None, [], None, []

  try:
    data = json.loads(body_text)
  except (json.JSONDecodeError, ValueError):
    send_json_response(400, {"error": "Invalid JSON"})
    return None, [], None, []
  if not isinstance(data, dict):
    send_json_response(400, {"error": "Body must be a JSON object"})
    return None, [], None, []

  event_type = data.get("eventType", "")
  if event_type == "Test":
    send_json_response(200, {"status": "ok", "message": "SMA-NG Sonarr webhook test successful"})
    return None, [], None, []
  if event_type != "Download":
    if forward_event is not None:
      forward_event(data)
    else:
      send_json_response(400, {"error": "Unsupported eventType '%s'; only 'Download' is handled" % event_type})
    return None, [], None, []

  path = _dict(data.get("episodeFile")).get("path")
  path = path.strip() if isinstance(path, str) else ""
  if not path:
    send_json_response(400, {"error": "episodeFile.path is missing or empty"})
    return None, [], None, []

  series = _dict(data.get("series"))
  episodes = data.get("episodes")
  episodes = [e for e in episodes if isinstance(e, dict)] if isinstance(episodes, list) else []
  if len(episodes) > MAX_PLAUSIBLE_EPISODES_PER_FILE:
    send_json_response(
      400,
      {
        "error": "episodeFile lists %d episodes for one file (cap %d); this looks like a Sonarr match error, not a real multi-episode file: %s" % (len(episodes), MAX_PLAUSIBLE_EPISODES_PER_FILE, path)
      },
    )
    return None, [], None, []
  tag_ids, tag_labels = _extract_arr_tags(series.get("tags") or [])
  profile_override = _extract_profile_from_tag_labels(tag_labels)
  args = ["--tv"]

  tvdb_id = series.get("tvdbId")
  if not tvdb_id:
    match = _ARR_TVDB_RE.search(path)
    if match:
      tvdb_id = int(match.group(1))
  if tvdb_id:
    args += ["-tvdb", str(tvdb_id)]
    if episodes:
      first = episodes[0]
      season = first.get("seasonNumber")
      if season is not None:
        args += ["-s", str(season)]
      for episode in episodes:
        episode_num = episode.get("episodeNumber")
        if episode_num is not None:
          args += ["-e", str(episode_num)]
  else:
    imdb_id = series.get("imdbId")
    if imdb_id:
      args += ["-imdb", str(imdb_id)]

  return path, args, profile_override, tag_ids


def parse_radarr_body(body_text, send_json_response, forward_event=None):
  """Parse Radarr webhook input into (path, extra_args, profile_override, tag_ids).

  Non-``Download`` events are handed to *forward_event(data)* when given
  (which must send the response); otherwise they are rejected with 400.
  """
  if not body_text:
    send_json_response(400, {"error": "Empty request body"})
    return None, [], None, []

  try:
    data = json.loads(body_text)
  except (json.JSONDecodeError, ValueError):
    send_json_response(400, {"error": "Invalid JSON"})
    return None, [], None, []
  if not isinstance(data, dict):
    send_json_response(400, {"error": "Body must be a JSON object"})
    return None, [], None, []

  event_type = data.get("eventType", "")
  if event_type == "Test":
    send_json_response(200, {"status": "ok", "message": "SMA-NG Radarr webhook test successful"})
    return None, [], None, []
  if event_type != "Download":
    if forward_event is not None:
      forward_event(data)
    else:
      send_json_response(400, {"error": "Unsupported eventType '%s'; only 'Download' is handled" % event_type})
    return None, [], None, []

  path = _dict(data.get("movieFile")).get("path")
  path = path.strip() if isinstance(path, str) else ""
  if not path:
    send_json_response(400, {"error": "movieFile.path is missing or empty"})
    return None, [], None, []

  movie = _dict(data.get("movie"))
  tag_ids, tag_labels = _extract_arr_tags(movie.get("tags") or [])
  profile_override = _extract_profile_from_tag_labels(tag_labels)
  args = ["--movie"]
  tmdb_id = movie.get("tmdbId")
  if not tmdb_id:
    match = _ARR_TMDB_RE.search(path)
    if match:
      tmdb_id = int(match.group(1))
  if tmdb_id:
    args += ["-tmdb", str(tmdb_id)]
  else:
    imdb_id = movie.get("imdbId")
    if imdb_id:
      args += ["-imdb", str(imdb_id)]

  return path, args, profile_override, tag_ids


def _append_path(paths, value):
  if isinstance(value, str) and value.strip():
    paths.append(value.strip())


def arr_payload_paths(data):
  """Return every filesystem path referenced by a Sonarr/Radarr payload.

  Covers the series/movie folder, the imported file, and the
  ``deletedFiles`` / ``renamed*Files`` lists carried by delete, upgrade,
  and rename events. Order is preserved; duplicates are dropped.
  """
  paths = []
  if not isinstance(data, dict):
    return paths
  series = data.get("series") or {}
  movie = data.get("movie") or {}
  if isinstance(series, dict):
    _append_path(paths, series.get("path"))
  if isinstance(movie, dict):
    _append_path(paths, movie.get("folderPath"))
    _append_path(paths, movie.get("path"))
  for key in ("episodeFile", "movieFile"):
    entry = data.get(key) or {}
    if isinstance(entry, dict):
      _append_path(paths, entry.get("path"))
  for key in ("deletedFiles", "renamedEpisodeFiles", "renamedMovieFiles"):
    for entry in data.get(key) or []:
      if isinstance(entry, dict):
        _append_path(paths, entry.get("path"))
        _append_path(paths, entry.get("previousPath"))
  return list(dict.fromkeys(paths))


def parse_jobs_body(body_text, send_json_response):
  """Parse a ``POST /jobs`` JSON body into a dict, or None with a 400 already sent.

  Fields: ``path`` (required), ``kind`` (default ``convert``), ``args`` (list
  of strings, or one string split like a shell), ``profile`` and ``priority``.
  """
  try:
    data = json.loads(body_text) if body_text else None
  except json.JSONDecodeError:
    data = None
  if not isinstance(data, dict):
    send_json_response(400, {"error": "Body must be a JSON object"})
    return None
  path = data.get("path")
  if not isinstance(path, str) or not path:
    send_json_response(400, {"error": "No path provided"})
    return None
  kind = data.get("kind") or "convert"
  args = data.get("args") or []
  if isinstance(args, str):
    args = shlex.split(args)
  if not isinstance(kind, str) or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
    send_json_response(400, {"error": "kind must be a string and args a list of strings"})
    return None
  profile = data.get("profile")
  if profile is not None and not isinstance(profile, str):
    send_json_response(400, {"error": "profile must be a string"})
    return None
  priority = data.get("priority")
  if priority is not None and (isinstance(priority, bool) or not isinstance(priority, int)):
    send_json_response(400, {"error": "priority must be an integer"})
    return None
  return {"path": path, "kind": kind, "args": args, "profile": profile or None, "priority": priority}
