"""Per-file probes invoked by the audit worker."""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Any

from converter.ffmpeg import FFMpeg
from resources.library_audit.kinds import (
  IN_TRANSIT_EXTS,
  IN_TRANSIT_MIN_AGE_SECONDS,
  MEDIA_CONTAINER_EXTS,
  NON_MP4_CONTAINERS,
  SIDECAR_EXTS,
  TMP_EXTS,
  FindingKind,
)
from resources.media_repair import HYBRID_DIMS_TABLE, REPAIRABLE_EXTS, diagnose

_ffmpeg_instances: dict[tuple, FFMpeg] = {}
_probe_local = threading.local()


def _ffmpeg(ffmpeg_dir: str | None) -> FFMpeg:
  """One FFMpeg per ``ffmpeg_dir`` (building one re-scans PATH and stats both binaries)."""
  key = (ffmpeg_dir, FFMpeg)
  inst = _ffmpeg_instances.get(key)
  if inst is None:
    if ffmpeg_dir:
      inst = FFMpeg(ffmpeg_path=os.path.join(ffmpeg_dir, "ffmpeg"), ffprobe_path=os.path.join(ffmpeg_dir, "ffprobe"))
    else:
      inst = FFMpeg()
    _ffmpeg_instances[key] = inst
  return inst


def _probe_once(path: str, ffmpeg_dir: str | None):
  """Probe *path* with ffprobe, reusing this thread's previous result for the same
  unchanged file so the media and repair checks cost one ffprobe call per file.

  Returns ``(info, error)``: ``info`` is ``None`` when ffprobe produced nothing,
  ``error`` is the exception ffprobe raised (or ``None``).
  """
  ffmpeg = _ffmpeg(ffmpeg_dir)
  try:
    st = os.stat(path)
    key = (path, st.st_mtime_ns, st.st_size, id(ffmpeg))
  except OSError:
    key = None
  cached = getattr(_probe_local, "last", None)
  if key is not None and cached is not None and cached[0] == key:
    return cached[1], cached[2]
  try:
    info, error = ffmpeg.probe(path, posters_as_video=False, framedata=False), None
  except Exception as exc:
    info, error = None, exc
  if key is not None:
    _probe_local.last = (key, info, error)
  return info, error


def ffprobe_check(path: str, ffmpeg_dir: str | None = None) -> dict[str, Any] | None:
  """Run FFprobe on *path*. Return ``None`` when readable, finding-details otherwise."""
  if not os.path.isfile(path):
    return {"reason": "missing", "size_bytes": 0}
  try:
    size = os.path.getsize(path)
  except OSError:
    size = 0
  if size == 0:
    return {"reason": "empty", "size_bytes": 0}
  ext = os.path.splitext(path)[1].lower()
  if ext not in MEDIA_CONTAINER_EXTS:
    return None  # not a media file — skip
  info, error = _probe_once(path, ffmpeg_dir)
  if error is not None:
    return {"reason": "probe_exception", "error": str(error)[:512], "size_bytes": size}
  if info is None:
    return {"reason": "probe_returned_none", "size_bytes": size}
  return None


def media_duration(path: str, ffmpeg_dir: str | None = None) -> float | None:
  """Container duration of *path* in seconds, or ``None`` when unknown or unprobeable."""
  info, error = _probe_once(path, ffmpeg_dir)
  if error is not None or info is None:
    return None
  duration = getattr(getattr(info, "format", None), "duration", None)
  if not isinstance(duration, (int, float)) or duration <= 0:
    return None
  return float(duration)


def repair_check(path: str, ffmpeg_dir: str | None = None) -> tuple[FindingKind, dict[str, Any]] | None:
  """Stream damage that :class:`resources.media_repair.RepairProcessor` fixes
  by stream copy. Returns ``(kind, details)`` or ``None`` when the file is
  normal, not a repairable container, or unprobeable (``ffprobe_check``
  reports those).

  - ``hybrid_aspect``: the primary picture matches the stretched-output
    signature table (see ``resources.media_repair.HYBRID_DIMS_TABLE``).
    Reason ``stretched_dims`` when it still has square pixels;
    ``demoted_poster`` when an older repair already corrected the aspect but
    turned the cover art into a real video track.
  - ``stream_damage``: anything else the repair drops — data streams,
    unknown streams and artwork (see :func:`resources.media_repair.diagnose`).
  """
  if os.path.splitext(path)[1].lower() not in REPAIRABLE_EXTS or not os.path.isfile(path):
    return None
  info, error = _probe_once(path, ffmpeg_dir)
  if error is not None or info is None or not info.streams:
    return None
  plan = diagnose(info)
  if not plan.needs_repair:
    return None
  video = info.video
  true_height = HYBRID_DIMS_TABLE.get((video.video_width, video.video_height)) if video is not None else None
  # Only a poster demoted to a real video track (no attached_pic flag) marks
  # the old hybrid remux; an intact cover is ordinary stream damage.
  demoted = any(s.type == "video" and not s.attached_pic for s in info.cover_art)
  if video is not None and true_height and (plan.dar or demoted):
    return FindingKind.HYBRID_ASPECT, {
      "reason": "stretched_dims" if plan.dar else "demoted_poster",
      "width": video.video_width,
      "height": video.video_height,
      "true_height": true_height,
      "dar": "%d:%d" % (video.video_width, true_height),
      "repair": plan.describe(),
    }
  return FindingKind.STREAM_DAMAGE, {
    "reason": "stream_damage",
    "repair": plan.describe(),
    "data_streams": plan.drop_data,
    "unknown_streams": plan.drop_unknown,
    "artwork_streams": plan.drop_artwork,
  }


def hybrid_aspect_check(path: str, ffmpeg_dir: str | None = None) -> dict[str, Any] | None:
  """Details of a ``hybrid_aspect`` finding for *path* (see :func:`repair_check`), or ``None``."""
  result = repair_check(path, ffmpeg_dir=ffmpeg_dir)
  if result is None or result[0] != FindingKind.HYBRID_ASPECT:
    return None
  return result[1]


def is_sidecar(path: str) -> bool:
  return os.path.splitext(path)[1].lower() in SIDECAR_EXTS


def _in_transit_exts(temp_extension: str | None) -> set[str]:
  exts = set(IN_TRANSIT_EXTS)
  if temp_extension:
    ext = "." + temp_extension.lstrip(".").lower()
    # A temp-extension equal to a media container would flag the library itself.
    if ext not in MEDIA_CONTAINER_EXTS:
      exts.add(ext)
  return exts


def is_in_transit(path: str, temp_extension: str | None = None) -> bool:
  """True for SMA in-transit output: the configured temp-extension, ``.sma`` or a ``.smatmp`` partial."""
  return os.path.splitext(path)[1].lower() in _in_transit_exts(temp_extension)


def is_tmp_artifact(path: str, temp_extension: str | None = None) -> bool:
  ext = os.path.splitext(path)[1].lower()
  return ext in TMP_EXTS or is_in_transit(path, temp_extension)


# Artwork/nfo names that belong to a folder (show, season, movie) rather than
# to one media file: Plex, Jellyfin and Kodi all read these.
_FOLDER_ART = re.compile(
  r"^(poster|fanart|folder|banner|logo|clearart|clearlogo|landscape|thumb|backdrop|background|cover|disc|discart|art|keyart)"
  r"(-?\d+)?$"
)
_SEASON_ART = re.compile(r"^season(\d+|-all|-specials)?(-(poster|banner|fanart|landscape|thumb|backdrop|clearlogo|clearart))?$")
_FOLDER_NFO = frozenset({"movie", "tvshow", "season", "artist", "album"})


def _is_folder_level_sidecar(stem: str, ext: str) -> bool:
  stem = stem.lower()
  if ext == ".nfo":
    return stem in _FOLDER_NFO
  if ext in (".jpg", ".jpeg", ".png"):
    return bool(_FOLDER_ART.match(stem) or _SEASON_ART.match(stem))
  return False


def sidecar_orphan_check(path: str) -> dict[str, Any] | None:
  """Sidecar with no matching parent media file in the same directory.

  A sidecar belongs to a media file when its stem equals the media stem or
  starts with it followed by ``.`` or ``-``: ``Movie.en.forced.srt``,
  ``Movie.eng.sdh.srt``, ``Movie-poster.jpg``, ``S01E01-thumb.jpg`` and
  ``Movie.nfo`` all match ``Movie.mkv``/``Movie.mp4``. Folder-level artwork and
  nfo names (``poster.jpg``, ``fanart.jpg``, ``tvshow.nfo``, ...) never count
  as orphans. Returns finding-details when orphaned; ``None`` when a matching
  parent is found (or when *path* is not actually a sidecar).
  """
  if not is_sidecar(path):
    return None
  if not os.path.isfile(path):
    return None
  directory = os.path.dirname(path)
  base = os.path.basename(path)
  stem, ext = os.path.splitext(base)
  if _is_folder_level_sidecar(stem, ext.lower()):
    return None
  try:
    siblings = os.listdir(directory)
  except OSError:
    return None
  folded = stem.lower()
  for sibling in siblings:
    media_stem, media_ext = os.path.splitext(sibling)
    if media_ext.lower() not in MEDIA_CONTAINER_EXTS or not media_stem:
      continue
    media_stem = media_stem.lower()
    if folded == media_stem or folded.startswith((media_stem + ".", media_stem + "-")):
      return None
  return {"reason": "no_parent_media", "directory": directory, "stem": stem}


def tmp_artifact_check(path: str, temp_extension: str | None = None, min_age_seconds: int | None = None) -> dict[str, Any] | None:
  """Leftover transcoder artifact. Every temporary kind (``.tag``, ``.partial``,
  ``.tmp`` and in-transit output, see :func:`is_in_transit`) is only reported
  once its mtime is older than *min_age_seconds* (default
  ``IN_TRANSIT_MIN_AGE_SECONDS``), so a file still being written or tagged is
  skipped."""
  if not is_tmp_artifact(path, temp_extension):
    return None
  if not os.path.isfile(path):
    return None
  try:
    age = os.path.getmtime(path)
  except OSError:
    age = None
  min_age = min_age_seconds or IN_TRANSIT_MIN_AGE_SECONDS
  if age is None or time.time() - age < min_age:
    return None
  if is_in_transit(path, temp_extension):
    return {"reason": "in_transit_leftover", "mtime": age}
  return {"reason": "leftover_artifact", "mtime": age}


def preconv_original_check(path: str) -> dict[str, Any] | None:
  """Non-MP4 file that has a same-stem MP4 sibling in the same directory.

  Caller (engine) must verify the MP4 sibling actually probes cleanly before
  promoting this to a finding. We only return the candidate match here.
  """
  if not os.path.isfile(path):
    return None
  ext = os.path.splitext(path)[1].lower()
  if ext not in NON_MP4_CONTAINERS:
    return None
  directory = os.path.dirname(path)
  stem = os.path.splitext(os.path.basename(path))[0]
  mp4_sibling = os.path.join(directory, stem + ".mp4")
  if os.path.isfile(mp4_sibling):
    return {"reason": "preconv_original", "mp4_sibling": mp4_sibling}
  return None


__all__ = [
  "HYBRID_DIMS_TABLE",
  "ffprobe_check",
  "hybrid_aspect_check",
  "is_in_transit",
  "is_sidecar",
  "is_tmp_artifact",
  "media_duration",
  "preconv_original_check",
  "repair_check",
  "sidecar_orphan_check",
  "tmp_artifact_check",
]
