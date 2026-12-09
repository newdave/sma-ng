#!/usr/bin/env python3
"""Close Plane tasks named by ``Plane: SMANG-N`` trailers in the commits a deploy shipped.

Run by ``mise run deploy:remote`` only after every host deployed and answered its health check.
Never fails the deploy: any problem prints one ``WARNING`` line and the exit status stays 0.

Inputs are two directories of ``<host>.json`` files holding each host's ``/status`` reply, taken before
(``--before``) and after (``--after``) the deploy. The commit range is the oldest pre-deploy commit to the
commit every host runs now. When no pre-deploy commit is usable, it falls back to the release-please range:
the latest ``sma-ng-v*`` tag before the deployed commit up to that commit.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLANE = ROOT / ".plane" / "plane.sh"
REF_RE = re.compile(r"\b[A-Z][A-Z0-9]*-\d+\b")
SHA_RE = re.compile(r"[0-9a-f]{7,40}")
FINAL_STATES = {"done", "cancelled", "canceled"}
HOLD_LABELS = {"awaiting-decision", "needs-infrastructure"}
TAG_GLOB = "sma-ng-v*"
TRIES = 3
BACKOFF = 2.0
TIMEOUT = 90

Run = Callable[[Sequence[str]], str]


class StepError(Exception):
  """A git or Plane step failed; the message is one safe line."""


def run(cmd: Sequence[str]) -> str:
  try:
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=TIMEOUT, check=False)
  except (OSError, subprocess.SubprocessError) as exc:
    raise StepError(f"{Path(cmd[0]).name} could not run ({type(exc).__name__})") from None
  if done.returncode != 0:
    # Plane reports "remote outcome must be checked" on flaky writes; callers re-read before retrying.
    detail = (done.stderr or done.stdout).strip().splitlines()
    raise StepError(f"{Path(cmd[0]).name} failed: {detail[-1][:160] if detail else done.returncode}")
  return done.stdout


def read_status(directory: Path) -> dict[str, dict]:
  out = {}
  for path in sorted(directory.glob("*.json")):
    try:
      data = json.loads(path.read_text())
    except (OSError, ValueError):
      continue
    if isinstance(data, dict):
      out[path.stem] = data
  return out


def resolve(git: Run, ref: str) -> str | None:
  """Full SHA of ``ref`` if the local repository knows that commit, else None."""
  if not SHA_RE.fullmatch(ref):
    return None
  try:
    return git(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"]).strip() or None
  except StepError:
    return None


def commit_range(git: Run, before: dict[str, dict], after: dict[str, dict]) -> tuple[str, str, str]:
  """Return (old, new, how). Raises StepError when no range can be determined."""
  news = {str(s.get("commit", "")) for s in after.values()}
  if len(news) != 1:
    raise StepError("hosts report different or missing commits after deploy; closing nothing")
  new = resolve(git, news.pop())
  if not new:
    raise StepError("deployed commit unknown to this checkout (git fetch?); closing nothing")
  olds = {resolve(git, str(s.get("commit", ""))) for s in before.values()}
  olds.discard(None)
  if olds:
    try:
      old = git(["git", "merge-base", "--octopus", *sorted(olds)]).strip()
    except StepError:
      old = ""
    if old:
      if old == new:
        raise StepError("deployed commit unchanged; closing nothing")
      return old, new, "previous deployed commit"
  try:
    tag = git(["git", "describe", "--tags", "--abbrev=0", f"--match={TAG_GLOB}", f"{new}^"]).strip()
  except StepError:
    raise StepError("no previous deployed commit or release tag; closing nothing") from None
  return tag, new, f"release-please tag {tag}"


def trailer_refs(git: Run, old: str, new: str) -> list[str]:
  text = git(["git", "log", "--format=%(trailers:key=Plane,valueonly)", f"{old}..{new}"])
  return sorted({ref for line in text.splitlines() for ref in REF_RE.findall(line)}, key=lambda r: (r.split("-")[0], int(r.rsplit("-", 1)[1])))


def plane(cmd_run: Run, *args: str) -> str:
  return cmd_run([str(PLANE), "cli", *args])


def show(cmd_run: Run, ref: str) -> dict:
  try:
    data = json.loads(plane(cmd_run, "task", "show", ref, "--fields", "id,name,state,labels"))
  except ValueError:
    raise StepError(f"{ref}: unreadable task") from None
  if not isinstance(data, dict):
    raise StepError(f"{ref}: unreadable task")
  return data


def label_names(task: dict) -> set[str]:
  return {str(x.get("name", "") if isinstance(x, dict) else x).lower() for x in task.get("labels") or []}


def retry(action: Callable[[], None], applied: Callable[[], bool], sleep: Callable[[float], None]) -> None:
  """Run a Plane write; after a failure re-read first and retry only if it did not land."""
  for attempt in range(TRIES):
    try:
      action()
    except StepError as exc:
      if applied():
        return
      if attempt == TRIES - 1:
        raise StepError(str(exc)) from None
      sleep(BACKOFF * 2**attempt)
      continue
    if applied():
      return
    if attempt == TRIES - 1:
      raise StepError("readback did not confirm the write")
    sleep(BACKOFF * 2**attempt)


def close_task(cmd_run: Run, ref: str, note: str, sleep: Callable[[float], None], dry_run: bool) -> str:
  """Return a one-line outcome for ``ref``."""
  task = show(cmd_run, ref)
  state = str(task.get("state", "")).lower()
  if state in FINAL_STATES:
    return f"{ref} skipped: already {task.get('state')}"
  held = sorted(label_names(task) & HOLD_LABELS)
  if held:
    return f"{ref} skipped: labelled {','.join(held)}"
  if dry_run:
    return f"{ref} would close (state {task.get('state')})"

  def commented() -> bool:
    return note in plane(cmd_run, "comment", "list", ref, "--all")

  def finished() -> bool:
    return str(show(cmd_run, ref).get("state", "")).lower() == "done"

  if not commented():
    retry(lambda: plane(cmd_run, "comment", "add", ref, "--md", note), commented, sleep)
  retry(lambda: plane(cmd_run, "task", "finish", ref, "--done"), finished, sleep)
  return f"{ref} closed"


def close_deployed(
  before: dict[str, dict],
  after: dict[str, dict],
  *,
  dry_run: bool = False,
  cmd_run: Run = run,
  sleep: Callable[[float], None] = time.sleep,
) -> int:
  """Never raises; returns the number of tasks closed (or that a dry run would close)."""
  try:
    switch = cmd_run([str(PLANE), "status"]).strip()
  except StepError as exc:
    print(f"deploy:plane WARNING: Plane status unavailable ({exc}); closing nothing", file=sys.stderr)
    return 0
  if switch == "disabled":
    return 0
  if switch != "enabled":
    print(f"deploy:plane WARNING: Plane switch is {switch or 'unknown'}; closing nothing", file=sys.stderr)
    return 0
  try:
    old, new, how = commit_range(cmd_run, before, after)
    refs = trailer_refs(cmd_run, old, new)
  except StepError as exc:
    print(f"deploy:plane WARNING: {exc}", file=sys.stderr)
    return 0
  version = next((str(s["version"]) for s in after.values() if s.get("version")), "unknown")
  hosts = ", ".join(sorted(after))
  print(f"deploy:plane range {old[:12] if SHA_RE.fullmatch(old) else old}..{new[:12]} ({how}); {len(refs)} task(s) named")
  note = f"Deployed in {version} ({new[:12]}) to {hosts}; health check passed. Closed by deploy:remote."
  closed = 0
  for ref in refs:
    try:
      outcome = close_task(cmd_run, ref, note, sleep, dry_run)
    except StepError as exc:
      print(f"deploy:plane WARNING: {ref} not closed: {exc}", file=sys.stderr)
      continue
    print(f"deploy:plane {outcome}")
    closed += outcome.endswith(" closed") or " would close " in outcome
  return closed


def main(argv: Sequence[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument("--before", type=Path, required=True, help="directory of pre-deploy <host>.json /status replies")
  parser.add_argument("--after", type=Path, required=True, help="directory of post-deploy <host>.json /status replies")
  parser.add_argument("--dry-run", action="store_true", help="read Plane and report; write nothing")
  args = parser.parse_args(argv)
  try:
    close_deployed(read_status(args.before), read_status(args.after), dry_run=args.dry_run)
  except Exception as exc:  # the deploy already succeeded; never fail it from here
    print(f"deploy:plane WARNING: unexpected {type(exc).__name__}; closing nothing further", file=sys.stderr)
  return 0


if __name__ == "__main__":
  sys.exit(main())
