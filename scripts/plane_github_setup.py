#!/usr/bin/env python3
"""Set the GitHub Actions variables and secret the plane-*.yml workflows read.

    python3 scripts/plane_github_setup.py                 create or update them with `gh`
    python3 scripts/plane_github_setup.py --dry-run       show the plan; change nothing
    python3 scripts/plane_github_setup.py --repo OWNER/NAME --project DIR

Variables: PLANE_ENABLED (default true), PLANE_TOOLCHAIN_REF (default: the reviewed
plane-toolchain pin below), PLANE_MCP_URL (default: Plane Cloud), PLANE_WORKSPACE,
PLANE_PROJECT, optional PLANE_DONE_STATE_ID. Values come from the environment, else from
config/local.env in the project. The workflows fetch that exact plane-toolchain revision into
.plane-toolchain and run its plane_event.py against the MCP server. To move the pin, set
PLANE_TOOLCHAIN_REF to the `Pin:` sha in a plane-toolchain release's notes and re-run this script.

Secret: PLANE_API_KEY is the Plane Bot user's key, read from PLANE_BOT_API_KEY in the
environment, else from `sops -d` of config/plane.enc.env. It is never taken from an existing
PLANE_API_KEY (the owner's key), never printed, and reaches `gh secret set` on stdin only.
"""

import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _lib  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
REQUIRED = ("PLANE_WORKSPACE", "PLANE_PROJECT")
OPTIONAL = ("PLANE_DONE_STATE_ID",)
# plane-toolchain v0.11.0: the commit the workflows fetch. A bare tag is not accepted.
DEFAULT_TOOLCHAIN_REF = "4322884ae8ab186d98b1836a03a7678e62c9bdbe"
DEFAULT_MCP_URL = "https://mcp.plane.so/http/api-key/mcp"
BOT_KEY = "PLANE_BOT_API_KEY"
APPLY_REMOVED = "--apply was removed: this script now acts by default. Drop --apply to run it, or pass --dry-run to print the plan and change nothing."


class Fail(Exception):
  pass


def parse(argv):
  opts = {"dry_run": False, "repo": None, "project": ROOT}
  it = iter(argv)
  for a in it:
    if a in ("-h", "--help"):
      print((__doc__ or "").strip())
      sys.exit(0)
    if a == "--dry-run":
      opts["dry_run"] = True
    elif a == "--apply":
      raise Fail(APPLY_REMOVED)
    elif a in ("--repo", "--project"):
      try:
        opts[a[2:]] = next(it)
      except StopIteration:
        raise Fail(f"{a} needs a value")
    elif a.startswith(("--repo=", "--project=")):
      k, v = a[2:].split("=", 1)
      opts[k] = v
    else:
      raise Fail(f"unknown argument {a}; see the header of this file")
  return opts


def values(project):
  file_vals = _lib.read_env(os.path.join(project, "config", "local.env"))
  vals = {}
  for k in ("PLANE_ENABLED", "PLANE_TOOLCHAIN_REF", "PLANE_MCP_URL") + REQUIRED + OPTIONAL:
    v = os.environ.get(k) or file_vals.get(k)
    if v:
      vals[k] = v
  vals.setdefault("PLANE_ENABLED", "true")
  vals.setdefault("PLANE_TOOLCHAIN_REF", DEFAULT_TOOLCHAIN_REF)
  vals.setdefault("PLANE_MCP_URL", DEFAULT_MCP_URL)
  if not re.fullmatch(r"[0-9a-f]{40}", vals["PLANE_TOOLCHAIN_REF"]):
    raise Fail("PLANE_TOOLCHAIN_REF must be a full 40-character lowercase commit sha")
  missing = [k for k in REQUIRED if k not in vals]
  if missing:
    raise Fail("missing " + ", ".join(missing) + ": set in the environment or config/local.env")
  return vals


def bot_key(project):
  key = os.environ.get(BOT_KEY)
  if not key:
    try:
      r = subprocess.run(
        ["sops", "-d", "--extract", f'["{BOT_KEY}"]', os.path.join(project, "config", "plane.enc.env")],
        capture_output=True,
        text=True,
      )
      key = r.stdout.strip() if r.returncode == 0 else ""
    except OSError:
      key = ""
  if not key:
    raise Fail(f"{BOT_KEY} not found (env or config/plane.enc.env). Add the Plane Bot user's API key with `sops config/plane.enc.env`, or export {BOT_KEY}.")
  return key


def repo_name(opts):
  if opts["repo"]:
    return opts["repo"]
  r = subprocess.run(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"], capture_output=True, text=True)
  name = r.stdout.strip()
  if r.returncode != 0 or not name:
    raise Fail("cannot detect the repository; pass --repo OWNER/NAME")
  return name


def main(argv):
  opts = parse(argv)
  vals = values(opts["project"])
  key = bot_key(opts["project"])
  repo = repo_name(opts)
  print(f"{'Plan (dry run) for' if opts['dry_run'] else 'Applying to'} {repo}:")
  for k, v in vals.items():
    print(f"  variable {k}={v}")
  print(f"  secret   PLANE_API_KEY (from {BOT_KEY}, value hidden)")
  if opts["dry_run"]:
    print("Dry run: nothing changed. Re-run without --dry-run to apply.")
    return 0
  for k, v in vals.items():
    r = subprocess.run(["gh", "variable", "set", k, "--body", v, "--repo", repo], capture_output=True, text=True)
    if r.returncode != 0:
      raise Fail(f"gh variable set {k} failed: {r.stderr.strip()}")
  r = subprocess.run(["gh", "secret", "set", "PLANE_API_KEY", "--repo", repo], input=key, capture_output=True, text=True)
  if r.returncode != 0:
    raise Fail("gh secret set PLANE_API_KEY failed")
  print("Done.")
  return 0


if __name__ == "__main__":
  try:
    sys.exit(main(sys.argv[1:]))
  except Fail as e:
    print(f"error: {e}", file=sys.stderr)
    sys.exit(1)
