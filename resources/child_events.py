"""Structured child-to-daemon event channel.

A conversion child (``manual.py --job-id``) reports job facts to the daemon
worker as framed lines on its stdout::

  SMA_EVENT {"type":"ffmpeg.attempts", ...}

One frame is one line: the reserved prefix, then a compact JSON object whose
``type`` names the event. The worker reads frames with :func:`parse` and never
re-logs them, so they stay out of the per-config log and ``jobs.output``.

Frames bypass the log formatter on purpose: no width truncation, no redaction,
no level token. Payloads therefore must never carry secrets. The human log
lines the child already writes (the ``ffmpeg.attempts`` JSON record, the
``SMA_FINAL_OUTPUT:`` marker) are unchanged; the frame is a second, machine
copy. The kind is ``type``, not ``event``, so a daemon that still scans log
lines for ``{"event": ...}`` objects does not count a fact twice.

Version skew: the worker always runs its own install's ``manual.py``, so a
newer daemon never runs an older child. The reverse (an older, still-running
daemon with a newer child) only happens after an in-place non-Docker update
while the daemon runs. That daemon does not recognise ``ffmpeg.progress``
frames: it logs each one at INFO into its log and ``jobs.output`` and loses
the job's live progress until it is restarted. Restart the daemon after an
in-place update; Docker images ship daemon and child together.

The channel is off unless :func:`enable` is called (``manual.py`` does so
when the daemon passes ``--job-id``), so interactive and ``sma`` CLI runs
print exactly what they printed before.
"""

from __future__ import annotations

import json
import math
import re
import sys
import threading

EVENT_PREFIX = "SMA_EVENT "

# Event types. The first three keep the names of the log records they mirror.
FFMPEG_ATTEMPTS = "ffmpeg.attempts"
JOB_SUMMARY = "sma.job.summary"
OUTPUT_VERIFY = "output.verify"
FINAL_OUTPUT = "sma.final_output"
PROGRESS = "ffmpeg.progress"

_enabled = False
_write_lock = threading.Lock()

# FFmpeg's "frame= ... fps= ... time=HH:MM:SS.xx bitrate= ...kbits/s speed= ...x"
# stats line, parsed child-side so the daemon receives numbers, not text.
_TIME_RE = re.compile(r"\btime=(\d+):(\d+):(\d+(?:\.\d+)?)")
_FPS_RE = re.compile(r"\bfps=\s*([\d.]+)")
# FFmpeg prints very fast or very slow speeds in exponent form (speed=5.39e+03x, speed=1e-05x).
_SPEED_RE = re.compile(r"\bspeed=\s*([\d.]+(?:e[+-]?\d+)?)x")
_BITRATE_RE = re.compile(r"\bbitrate=\s*([\d.]+)\s*kbits/s")


def enable(enabled=True):
  """Turn the channel on or off for this process."""
  global _enabled
  _enabled = bool(enabled)


def enabled():
  return _enabled


def emit(event_type, payload=None):
  """Write one framed event to stdout when the channel is on.

  *payload* keys are copied into the frame; an ``event`` key is dropped (the
  kind is carried as ``type``). Never raises: a closed pipe or an
  unserialisable value must not fail a conversion.
  """
  if not _enabled:
    return
  try:
    body = {k: v for k, v in (payload or {}).items() if k != "event"}
    body["type"] = event_type
    line = EVENT_PREFIX + json.dumps(body, sort_keys=True, separators=(",", ":"), default=str) + "\n"
    with _write_lock:
      sys.stdout.write(line)
      sys.stdout.flush()
  except Exception:
    pass


def parse(line):
  """Return the event dict of a framed *line* (``type`` is a str), else None."""
  if not line.startswith(EVENT_PREFIX):
    return None
  try:
    event = json.loads(line[len(EVENT_PREFIX) :])
  except ValueError:
    return None
  if not isinstance(event, dict) or not isinstance(event.get("type"), str):
    return None
  return event


def _float(match, group=1):
  if not match:
    return None
  try:
    value = float(match.group(group))
  except ValueError:
    return None
  return value if math.isfinite(value) else None


def progress_payload(stats_line):
  """Numbers from an FFmpeg stats line: time_seconds, fps, speed, bitrate_kbps (None when absent)."""
  tm = _TIME_RE.search(stats_line)
  time_seconds = int(tm.group(1)) * 3600 + int(tm.group(2)) * 60 + float(tm.group(3)) if tm else None
  return {
    "time_seconds": time_seconds,
    "fps": _float(_FPS_RE.search(stats_line)),
    "speed": _float(_SPEED_RE.search(stats_line)),
    "bitrate_kbps": _float(_BITRATE_RE.search(stats_line)),
  }
