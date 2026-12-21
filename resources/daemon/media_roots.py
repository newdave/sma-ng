"""Media roots this node can serve: which directories jobs live under, and which of them are missing here.

A root is a scan path or a routing match path as this node sees it. The ``from`` side of a path
rewrite is never a root: it is the remote spelling of a path and often does not exist locally.
"""

import os

_GLOB_CHARS = frozenset("*?[")


def media_roots(path_config_manager):
  """Return the sorted, de-duplicated roots from the enabled scan paths and the routing match paths."""
  roots = set()
  candidates = [entry.get("path") for entry in (path_config_manager.scan_paths or ()) if entry.get("enabled", True)]
  candidates.extend(path_config_manager.routing_match_paths() or ())
  for candidate in candidates:
    if not candidate:
      continue
    root = os.path.normpath(str(candidate)).rstrip("/")
    # A pattern in the middle of a match cannot be checked as a directory; "/" always exists.
    if root and not _GLOB_CHARS & set(root):
      roots.add(root)
  return sorted(roots)


def missing_media_roots(roots):
  """Return the *roots* that are not directories here. Blocks on a hung mount: never call it on a shared thread."""
  return [root for root in roots if not os.path.isdir(root)]
