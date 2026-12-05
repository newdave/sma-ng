"""Helpers shared by Plane helper scripts. Standard library only.

Importers put this directory on sys.path first:

    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    import _lib  # noqa: E402
"""

import os


def atomic_write(path, data, mode=None) -> None:
  """Write str `data` to `path` through a sibling .tmp file and os.replace.

  `mode` (for example 0o600) sets the permissions of the new file; None keeps the umask default.
  """
  path = os.fspath(path)
  tmp = path + ".tmp"
  # 0o666 is open()'s default; os.open's own default (0o777) would make every file executable.
  fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o666 if mode is None else mode)
  with os.fdopen(fd, "w", encoding="utf-8") as handle:
    handle.write(data)
  os.replace(tmp, path)


def read_env(path) -> dict:
  """Parse KEY=value lines of an env file; a missing file gives {}.

  Skips blank and `#` lines and lines without `=`; strips one pair of matching quotes.
  """
  out = {}
  if os.path.isfile(path):
    with open(path, encoding="utf-8") as f:
      for line in f:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
          continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
          v = v[1:-1]
        out[k] = v
  return out
