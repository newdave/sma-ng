#!/usr/bin/env python3
"""Close the Plane tasks named by SMANG-N in the subject or a `Plane:` trailer of commits merged to main.

    python3 scripts/plane_close_merged.py --toolchain .plane-toolchain --repo OWNER/NAME \
        --before OLD_SHA --sha NEW_SHA [--commit SHA]

Run by .github/workflows/plane-close-merged.yml. Only `SMANG-<n>` identifiers in the subject line or on lines that
start with `Plane:` are used; `Refs:` lines and other body text never select a task. Each task is
read, skipped when Done/Cancelled or labelled awaiting-decision or needs-infrastructure,
otherwise commented once ("Merged to main in <sha>") and finished as Done, then read back.
The Plane calls go through the pinned plane-toolchain CLI; connection settings and the API key
come from the environment (PLANE_ENABLED, PLANE_MCP_URL, PLANE_WORKSPACE, PLANE_PROJECT,
PLANE_API_KEY). Nothing is written to the output beyond identifiers and short messages.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

PREFIX = "SMANG"
TASK_ID = re.compile(rf"\b{PREFIX}-(\d+)\b")
# A trailer line, possibly indented or bulleted (squash merges nest the PR's commit messages).
TRAILER = re.compile(r"^[ \t>*-]*Plane:[ \t]*(.+)$", re.MULTILINE)
PR_REF = re.compile(r"\(#(\d+)\)\s*$")
HEX = re.compile(r"[0-9a-f]{7,40}")
ZEROS = re.compile(r"0{40}")
RELEASE_SUBJECT = "chore(main): release"
FINISHED_STATES = {"done", "completed", "complete", "cancelled", "canceled", "closed"}
SKIP_LABELS = {"awaiting-decision", "needs-infrastructure"}
ATTEMPTS = 3
BACKOFF = (2, 5)
CLI_TIMEOUT = 120
REC, FIELD = "\x1e", "\x1f"


class PlaneError(Exception):
  """A Plane CLI call failed."""


def git(*args):
  done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
  if done.returncode:
    raise RuntimeError(f"git {args[0]} failed")
  return done.stdout


def git_ok(*args):
  return subprocess.run(["git", *args], capture_output=True, check=False).returncode == 0


def revisions(before, sha, commit):
  """Return the `git log` revision arguments for the commits to scan."""
  if commit:
    if not HEX.fullmatch(commit) or not git_ok("cat-file", "-e", f"{commit}^{{commit}}"):
      raise ValueError("commit is not a known hex sha")
    if not git_ok("merge-base", "--is-ancestor", commit, sha):
      raise ValueError("commit is not reachable from the pushed sha")
    return ["-1", commit]
  if before and not ZEROS.fullmatch(before) and HEX.fullmatch(before):
    # A force-push can leave `before` unreachable or unfetched; only then fall back.
    if git_ok("cat-file", "-e", f"{before}^{{commit}}") and git_ok("merge-base", "--is-ancestor", before, sha):
      return [f"{before}..{sha}"]
  return ["-1", sha]


def read_commits(rev_args):
  fmt = f"%H{FIELD}%an{FIELD}%s{FIELD}%b{REC}"
  out = git("log", f"--format={fmt}", *rev_args)
  commits = []
  for record in out.split(REC):
    if record.strip():
      sha, author, subject, body = (record.lstrip("\n").split(FIELD) + ["", "", "", ""])[:4]
      commits.append((sha, author, subject, body))
  return commits


def is_release(author, subject):
  return author == "github-actions[bot]" or subject.startswith(RELEASE_SUBJECT)


def task_ids(body, subject=""):
  """Return SMANG ids from the subject line and `Plane:` trailer lines, deduplicated.

  Other body text, including `Refs:` lines, never selects a task.
  """
  found = []
  for text in [subject, *TRAILER.findall(body)]:
    for number in TASK_ID.findall(text):
      ident = f"{PREFIX}-{int(number)}"
      if ident not in found:
        found.append(ident)
  return found


def plan(commits):
  """Map each task id to the first merged commit naming it: {id: (sha, subject)}."""
  chosen = {}
  for sha, author, subject, body in reversed(commits):  # oldest first
    if is_release(author, subject):
      continue
    for ident in task_ids(body, subject):
      chosen.setdefault(ident, (sha, subject))
  return chosen


def comment_text(sha, subject, repo):
  short = sha[:9]
  match = PR_REF.search(subject)
  where = f" ([PR #{match.group(1)}](https://github.com/{repo}/pull/{match.group(1)}))" if match else ""
  return f"Merged to main in {short}{where}. Closed on merge by GitHub Actions."


class Plane:
  """Thin wrapper over the plane-toolchain CLI (one subprocess per call)."""

  def __init__(self, command, project="", env=None):
    self.command = command
    self.project = project
    self.env = env

  def run(self, *args):
    try:
      done = subprocess.run(
        [*self.command, *args, *(["--project", self.project] if self.project else [])],
        capture_output=True,
        text=True,
        timeout=CLI_TIMEOUT,
        env=self.env,
        check=False,
      )
    except subprocess.TimeoutExpired as error:
      raise PlaneError("plane call timed out") from error
    if done.returncode:
      lines = done.stderr.strip().splitlines()
      raise PlaneError(lines[-1][:200] if lines else f"plane exited {done.returncode}")
    return done.stdout

  def show(self, ident):
    raw = self.run("task", "show", ident, "--fields", "id,state,labels")
    try:
      return json.loads(raw)
    except ValueError as error:
      raise PlaneError("unreadable task") from error

  def comments(self, ident):
    try:
      rows = json.loads(self.run("comment", "list", ident, "--all"))
    except ValueError as error:
      raise PlaneError("unreadable comments") from error
    if isinstance(rows, dict):
      rows = rows.get("results", [])
    return [str(row.get("comment_html", "")) for row in rows if isinstance(row, dict)]

  def comment(self, ident, markdown):
    self.run("comment", "add", ident, "--md", markdown)

  def finish(self, ident):
    self.run("task", "finish", ident, "--done")


def finished(task):
  return str(task.get("state") or "").casefold() in FINISHED_STATES


def close_once(plane, ident, text, marker):
  """One attempt; returns 'closed', or a ('skipped', reason) tuple. Raises PlaneError."""
  task = plane.show(ident)
  if finished(task):
    return ("skipped", "already finished")
  held = SKIP_LABELS & {str(label).casefold() for label in task.get("labels") or []}
  if held:
    return ("skipped", f"labelled {sorted(held)[0]}")
  if not any(marker in html for html in plane.comments(ident)):
    plane.comment(ident, text)
  plane.finish(ident)
  if not finished(plane.show(ident)):
    raise PlaneError("state not Done after finish")
  return "closed"


def close_task(plane, ident, text, marker, sleep=time.sleep):
  """Retry close_once up to ATTEMPTS times; every attempt re-reads the task first."""
  last = None
  for attempt in range(ATTEMPTS):
    try:
      return close_once(plane, ident, text, marker)
    except PlaneError as error:
      last = error
      if attempt < ATTEMPTS - 1:
        sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
  raise PlaneError(str(last))


def toolchain_command(toolchain):
  root = Path(toolchain).resolve()
  uv = root / ".bootstrap" / "bin" / "uv"
  return [str(uv), "run", "--locked", "--no-dev", "--directory", str(root), "python", "-m", "plane_toolchain.cli"]


def run(plane, commits, repo, sleep=time.sleep, out=sys.stdout):
  """Close every planned task; return the number that failed."""
  failures = 0
  for ident, (sha, subject) in plan(commits).items():
    text = comment_text(sha, subject, repo)
    try:
      result = close_task(plane, ident, text, f"Merged to main in {sha[:9]}", sleep)
    except PlaneError as error:
      failures += 1
      print(f"::warning::{ident} not closed: {error}", file=out)
      continue
    if isinstance(result, tuple):
      print(f"::notice::{ident} left open: {result[1]}", file=out)
    else:
      print(f"{ident} closed by {sha[:9]}", file=out)
  return failures


def main(argv=None):
  parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
  parser.add_argument("--toolchain", required=True, help="fetched plane-toolchain directory")
  parser.add_argument("--repo", required=True, help="OWNER/NAME, used for the PR link")
  parser.add_argument("--sha", required=True, help="head commit of the push")
  parser.add_argument("--before", default="", help="previous head of the branch")
  parser.add_argument("--commit", default="", help="re-run for this one commit")
  args = parser.parse_args(argv)
  if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo) or not HEX.fullmatch(args.sha):
    print("::error::invalid --repo or --sha", file=sys.stderr)
    return 2
  try:
    commits = read_commits(revisions(args.before.strip(), args.sha, args.commit.strip()))
  except (ValueError, RuntimeError) as error:
    print(f"::error::{error}", file=sys.stderr)
    return 2
  failures = run(Plane(toolchain_command(args.toolchain), os.environ.get("PLANE_PROJECT", "")), commits, args.repo)
  if failures:
    print(f"::error::{failures} Plane task(s) not closed; see the warnings above", file=sys.stderr)
  return 1 if failures else 0


if __name__ == "__main__":
  sys.exit(main())
