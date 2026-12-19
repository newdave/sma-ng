"""Standalone recycle-bin helper for the auditor's auto-clean path.

Mirrors :py:meth:`resources.mediaprocessor.MediaProcessor._recycle_to_bin` so
sidecars/leftovers are moved rather than ``os.unlink``ed outright: a rename on
the same filesystem, a plain copy + unlink across filesystems. The auditor never holds a ``MediaProcessor`` instance, so the logic
is duplicated here in standalone form.
"""

from __future__ import annotations

import errno
import os
import shutil


def _next_collision_dst(directory: str, basename: str) -> str:
  base, ext = os.path.splitext(basename)
  candidate = os.path.join(directory, basename)
  i = 2
  while os.path.exists(candidate):
    candidate = os.path.join(directory, "%s.%d%s" % (base, i, ext))
    i += 1
  return candidate


def move_to_recycle_bin(path: str, recycle_bin: str | None) -> str | None:
  """Move *path* into *recycle_bin* and return the destination path.

  On the same filesystem the file is renamed (no data copied, however large).
  Only when the bin is on another filesystem (``EXDEV`` — e.g. the bin is an
  NFS share and the source is on a unionfs/mergerfs pool) is it copied
  directly to *dst* (no temp-file rename — not every filesystem/mount
  reliably supports that pattern) and the source unlinked. Name collisions
  in the bin are numbered (``.2``, ``.3``, ...), never overwritten.

  The recycled file is dated now, not with its original mtime: SMA-NG, Radarr
  and Sonarr all expire recycle-bin files by mtime. The touch comes before the
  rename so a purge can never see the old date inside the bin.

  Returns ``None`` when no recycle-bin is configured (caller should treat
  that as dry-run) or when *path* does not exist.

  Raises :class:`OSError` on move failure so the caller can mark the finding
  as un-auto-fixable.
  """
  if not recycle_bin:
    return None
  if not os.path.isfile(path):
    return None
  os.makedirs(recycle_bin, exist_ok=True)
  dst = _next_collision_dst(recycle_bin, os.path.basename(path))
  os.utime(path)
  try:
    os.rename(path, dst)
    return dst
  except OSError as exc:
    if exc.errno != errno.EXDEV:
      raise
  shutil.copy(path, dst)
  os.remove(path)
  return dst


__all__ = ["move_to_recycle_bin"]
