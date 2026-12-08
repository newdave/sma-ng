#!/usr/bin/env python3
"""Local Plane Cloud integration for agent sessions in this repository.

Usage: python3 scripts/plane.py session|status|enable|disable

session  Print the SessionStart hook message.
status   Print `enabled`, `disabled` or `invalid`.
enable, disable  Set PLANE_ENABLED in this checkout's config/local.env.

The integration is enabled unless PLANE_ENABLED=false; `disable` is the only opt-out. Agents
connect to Plane Cloud's hosted MCP server over OAuth (each user signs in once per client), so the
switch is the agents' instruction to skip Plane, not a lock on the connection. CI reads the same
switch from its repository variable (.github/workflows/plane-*.yml).

PLANE_ENABLED comes from the environment or the ignored config/local.env. A linked worktree reads
its main checkout's file when its own is absent.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _lib  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOCAL = "config/local.env"
LINE = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")


def main_checkout(root: Path) -> Path | None:
  """Return the main checkout of a linked worktree, or None."""
  try:
    out = subprocess.run(
      ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--absolute-git-dir", "--git-common-dir"],
      capture_output=True,
      text=True,
      check=True,
    ).stdout.split("\n")
  except (OSError, subprocess.CalledProcessError):
    return None
  if len(out) < 2 or out[0] == out[1] or Path(out[1]).name != ".git":
    return None
  return Path(out[1]).parent


def find(root: Path, rel: str) -> Path | None:
  """Return this checkout's file, else the main checkout's regular file, else None."""
  own = root / rel
  if own.is_file():
    return own
  main = main_checkout(root)
  if main is not None:
    shared = main / rel
    if shared.is_file() and not shared.is_symlink():
      return shared
  return None


def parse(text: str) -> dict[str, str]:
  """Parse KEY=value lines; drop a trailing ' # comment' and one pair of quotes."""
  values: dict[str, str] = {}
  for raw in text.splitlines():
    match = LINE.match(raw.strip())
    if not match:
      continue
    value = match.group(2).split(" #", 1)[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
      value = value[1:-1]
    values[match.group(1)] = value
  return values


def settings(root: Path, env: dict[str, str]) -> dict[str, str]:
  path = find(root, LOCAL)
  values = parse(path.read_text(encoding="utf-8")) if path else {}
  values.update({k: v for k, v in env.items() if k.startswith("PLANE_")})
  return values


def switch(values: dict[str, str]) -> str:
  return {"true": "enabled", "false": "disabled"}.get(values.get("PLANE_ENABLED", "true"), "invalid")


def set_switch(root: Path, enabled: bool) -> Path:
  """Write PLANE_ENABLED into this checkout's config/local.env, seeding it from the main one."""
  target = root / LOCAL
  source = find(root, LOCAL)
  lines = source.read_text(encoding="utf-8").splitlines() if source else []
  wanted = f"PLANE_ENABLED={'true' if enabled else 'false'}"
  for i, line in enumerate(lines):
    if line.startswith("PLANE_ENABLED="):
      lines[i] = wanted
      break
  else:
    lines.append(wanted)
  target.parent.mkdir(parents=True, exist_ok=True)
  _lib.atomic_write(target, "\n".join(lines) + "\n", 0o600)
  return target


def run(argv: list[str], root: Path, env: dict[str, str]) -> int:
  command = argv[0] if len(argv) == 1 else ""
  if command == "status":
    print(switch(settings(root, env)))
  elif command == "session":
    message = f"Plane: {switch(settings(root, env))} (checkout switch; live connection not checked)."
    print(
      json.dumps(
        {
          "systemMessage": message,
          "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": message},
        }
      )
    )
  elif command in ("enable", "disable"):
    path = set_switch(root, command == "enable")
    print(f"Plane: {command}d in {path}. Restart agent sessions to apply.")
  else:
    print("Usage: python3 scripts/plane.py session|status|enable|disable", file=sys.stderr)
    return 2
  return 0


if __name__ == "__main__":
  sys.exit(run(sys.argv[1:], ROOT, dict(os.environ)))
