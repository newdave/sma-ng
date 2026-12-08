import importlib.util
import io
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "plane_close_merged.py"
spec = importlib.util.spec_from_file_location("plane_close_merged", SCRIPT)
assert spec is not None and spec.loader is not None
pcm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pcm)

GIT_ENV = {
  "GIT_AUTHOR_NAME": "Dev",
  "GIT_AUTHOR_EMAIL": "d@example.com",
  "GIT_COMMITTER_NAME": "Dev",
  "GIT_COMMITTER_EMAIL": "d@example.com",
  "HOME": "/nonexistent",
  "GIT_CONFIG_NOSYSTEM": "1",
  "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
}


@pytest.fixture
def repo(tmp_path, monkeypatch):
  def git(*args):
    done = subprocess.run(["git", *args], cwd=tmp_path, env=GIT_ENV, capture_output=True, text=True, check=True)
    return done.stdout.strip()

  git("init", "-q", "-b", "main")
  git("config", "commit.gpgsign", "false")
  monkeypatch.chdir(tmp_path)

  def commit(message):
    git("commit", "-q", "--allow-empty", "-m", message)
    return git("rev-parse", "HEAD")

  return commit, git


class FakePlane:
  def __init__(self, tasks: dict[str, dict], fail=None):
    self.tasks = tasks  # id -> {state, labels, comments}
    self.fail = fail or {}
    self.calls = []

  def _maybe_fail(self, op, ident):
    if self.fail.get((op, ident), 0) > 0:
      self.fail[(op, ident)] -= 1
      raise pcm.PlaneError("boom")

  def show(self, ident):
    self.calls.append(("show", ident))
    self._maybe_fail("show", ident)
    if ident not in self.tasks:
      raise pcm.PlaneError("not found")
    task = self.tasks[ident]
    return {"state": task["state"], "labels": task.get("labels", [])}

  def comments(self, ident):
    return list(self.tasks[ident].setdefault("comments", []))

  def comment(self, ident, markdown):
    self.calls.append(("comment", ident))
    self._maybe_fail("comment", ident)
    self.tasks[ident].setdefault("comments", []).append(f"<p>{markdown}</p>")

  def finish(self, ident):
    self.calls.append(("finish", ident))
    self._maybe_fail("finish", ident)
    self.tasks[ident]["state"] = "Done"


def commit(sha, body, subject="fix: thing (#12)", author="Dev"):
  return (sha, author, subject, body)


def test_task_ids_accepts_lists_and_ignores_other_text():
  body = "Title mentions SMANG-9\n\nRefs: SMANG-8\nPlane: SMANG-1, SMANG-02 smang-3 FOO-4 SMANG-1\n"
  assert pcm.task_ids(body) == ["SMANG-1", "SMANG-2"]


def test_task_ids_reads_indented_squash_trailers():
  body = "* fix: a\n\n  Plane: SMANG-5\n\n* fix: b\n\nPlane: SMANG-6\n"
  assert pcm.task_ids(body) == ["SMANG-5", "SMANG-6"]


def test_plan_skips_release_commits_and_keeps_first_commit():
  commits = [
    commit("c3" * 20, "Plane: SMANG-2", "chore(main): release sma-ng 1.0 (#3)"),
    commit("c2" * 20, "Plane: SMANG-1", "fix: later (#2)"),
    commit("c1" * 20, "Plane: SMANG-1, SMANG-4", "fix: first (#1)"),
    commit("c0" * 20, "Plane: SMANG-7", "ci: bot", author="github-actions[bot]"),
  ]
  first = ("c1" * 20, "fix: first (#1)")
  assert pcm.plan(commits) == {"SMANG-1": first, "SMANG-4": first}


def test_comment_text_links_pr_only_when_subject_has_one():
  linked = pcm.comment_text("a" * 40, "fix: x (#12)", "o/r")
  assert linked == ("Merged to main in aaaaaaaaa ([PR #12](https://github.com/o/r/pull/12)). Closed on merge by GitHub Actions.")
  plain = pcm.comment_text("a" * 40, "fix: x", "o/r")
  assert plain == "Merged to main in aaaaaaaaa. Closed on merge by GitHub Actions."


def test_range_reads_push_commits_and_parses_trailers(repo):
  commit_, _ = repo
  base = commit_("chore: base\n\nPlane: SMANG-99")
  commit_("feat: one (#1)\n\nbody\n\nPlane: SMANG-1")
  head = commit_("fix: two (#2)\n\n* a\n\n  Plane: SMANG-2")
  commits = pcm.read_commits(pcm.revisions(base, head, ""))
  assert [pcm.task_ids(c[3]) for c in commits] == [["SMANG-2"], ["SMANG-1"]]


@pytest.mark.parametrize("before", ["", "0" * 40, "f" * 40, "not-hex"])
def test_range_falls_back_to_head_commit(repo, before):
  commit_, _ = repo
  commit_("chore: base\n\nPlane: SMANG-99")
  head = commit_("fix: two\n\nPlane: SMANG-2")
  assert [c[0] for c in pcm.read_commits(pcm.revisions(before, head, ""))] == [head]


def test_range_falls_back_when_before_is_not_an_ancestor(repo):
  commit_, git = repo
  base = commit_("chore: base")
  git("checkout", "-q", "-b", "other")
  other = commit_("feat: other")
  git("checkout", "-q", "main")
  head = commit_("fix: main")
  assert pcm.revisions(other, head, "") == ["-1", head]
  assert pcm.revisions(base, head, "") == [f"{base}..{head}"]


def test_commit_input_is_validated_and_must_be_reachable(repo):
  commit_, git = repo
  first = commit_("feat: one")
  head = commit_("feat: two")
  assert pcm.revisions("", head, first[:10]) == ["-1", first[:10]]
  with pytest.raises(ValueError):
    pcm.revisions("", head, "zz-not-hex")
  with pytest.raises(ValueError):
    pcm.revisions("", head, "a" * 40)
  git("checkout", "-q", "-b", "side", first)
  side = commit_("feat: side")
  with pytest.raises(ValueError):
    pcm.revisions("", head, side)


def test_closes_task_with_comment_then_finish():
  plane = FakePlane({"SMANG-1": {"state": "In Progress"}})
  out = io.StringIO()
  commits = [commit("a" * 40, "Plane: SMANG-1")]
  assert pcm.run(plane, commits, "o/r", sleep=lambda s: None, out=out) == 0
  assert plane.tasks["SMANG-1"]["state"] == "Done"
  writes = [c for c in plane.calls if c[0] != "show"]
  assert writes == [("comment", "SMANG-1"), ("finish", "SMANG-1")]
  assert "SMANG-1 closed" in out.getvalue()


@pytest.mark.parametrize("state", ["Done", "Cancelled", "cancelled", "Completed"])
def test_skips_finished_tasks(state):
  plane = FakePlane({"SMANG-1": {"state": state}})
  out = io.StringIO()
  assert pcm.run(plane, [commit("a" * 40, "Plane: SMANG-1")], "o/r", out=out) == 0
  assert ("finish", "SMANG-1") not in plane.calls
  assert ("comment", "SMANG-1") not in plane.calls
  assert "left open" in out.getvalue()


@pytest.mark.parametrize("label", ["awaiting-decision", "needs-infrastructure"])
def test_skips_held_labels_with_notice(label):
  plane = FakePlane({"SMANG-1": {"state": "In Progress", "labels": ["bug", label]}})
  out = io.StringIO()
  assert pcm.run(plane, [commit("a" * 40, "Plane: SMANG-1")], "o/r", out=out) == 0
  assert plane.tasks["SMANG-1"]["state"] == "In Progress"
  assert f"::notice::SMANG-1 left open: labelled {label}" in out.getvalue()


def test_existing_comment_is_not_duplicated_on_rerun():
  plane = FakePlane({"SMANG-1": {"state": "In Progress"}})
  plane.tasks["SMANG-1"]["comments"] = ["<p>Merged to main in aaaaaaaaa (<a>PR #12</a>). Closed on merge by GitHub Actions.</p>"]
  assert pcm.run(plane, [commit("a" * 40, "Plane: SMANG-1")], "o/r", sleep=lambda s: None) == 0
  assert ("comment", "SMANG-1") not in plane.calls
  assert plane.tasks["SMANG-1"]["state"] == "Done"


def test_retry_rereads_and_does_not_repeat_comment():
  plane = FakePlane({"SMANG-1": {"state": "In Progress"}}, fail={("finish", "SMANG-1"): 1})
  sleeps = []
  assert pcm.run(plane, [commit("a" * 40, "Plane: SMANG-1")], "o/r", sleep=sleeps.append) == 0
  assert sleeps == [2]
  assert plane.calls.count(("comment", "SMANG-1")) == 1
  assert plane.calls.count(("show", "SMANG-1")) == 3  # two attempts plus the verify read
  assert plane.tasks["SMANG-1"]["state"] == "Done"


def test_failure_warns_and_does_not_block_other_tasks():
  plane = FakePlane(
    {"SMANG-1": {"state": "In Progress"}, "SMANG-2": {"state": "In Progress"}},
    fail={("finish", "SMANG-1"): 99},
  )
  out = io.StringIO()
  body = "Plane: SMANG-1, SMANG-2, SMANG-404"
  assert pcm.run(plane, [commit("a" * 40, body)], "o/r", sleep=lambda s: None, out=out) == 2
  assert plane.tasks["SMANG-2"]["state"] == "Done"
  text = out.getvalue()
  assert "::warning::SMANG-1 not closed" in text
  assert "::warning::SMANG-404 not closed" in text


def test_unverified_finish_counts_as_failure():
  class Stuck(FakePlane):
    def finish(self, ident):
      self.calls.append(("finish", ident))

  plane = Stuck({"SMANG-1": {"state": "In Progress"}})
  assert pcm.run(plane, [commit("a" * 40, "Plane: SMANG-1")], "o/r", sleep=lambda s: None) == 1


def test_plane_wrapper_builds_cli_calls_and_maps_errors(monkeypatch):
  seen = []
  shown = json.dumps({"state": "Done", "labels": ["x"]})
  listed = json.dumps({"results": [{"comment_html": "hi"}]})

  def fake_run(argv, **kwargs):
    seen.append(argv)
    text = listed if "list" in argv else shown if "show" in argv else ""
    return subprocess.CompletedProcess(argv, 0, text, "")

  monkeypatch.setattr(pcm.subprocess, "run", fake_run)
  plane = pcm.Plane(["cli"], "proj")
  assert plane.show("SMANG-1") == {"state": "Done", "labels": ["x"]}
  assert plane.comments("SMANG-1") == ["hi"]
  plane.comment("SMANG-1", "text")
  plane.finish("SMANG-1")
  assert seen[0] == ["cli", "task", "show", "SMANG-1", "--fields", "id,state,labels", "--project", "proj"]
  assert seen[3] == ["cli", "task", "finish", "SMANG-1", "--done", "--project", "proj"]

  def failed(argv, **kwargs):
    return subprocess.CompletedProcess(argv, 4, "", "plane: Plane MCP request failed\n")

  monkeypatch.setattr(pcm.subprocess, "run", failed)
  with pytest.raises(pcm.PlaneError, match="request failed"):
    plane.finish("SMANG-1")

  def timeout(argv, **kwargs):
    raise subprocess.TimeoutExpired(argv, 1)

  monkeypatch.setattr(pcm.subprocess, "run", timeout)
  with pytest.raises(pcm.PlaneError, match="timed out"):
    plane.show("SMANG-1")

  def garbage(argv, **kwargs):
    return subprocess.CompletedProcess(argv, 0, "not json", "")

  monkeypatch.setattr(pcm.subprocess, "run", garbage)
  with pytest.raises(pcm.PlaneError):
    plane.show("SMANG-1")
  with pytest.raises(pcm.PlaneError):
    plane.comments("SMANG-1")


def test_main_exit_codes(repo, monkeypatch, capsys):
  commit_, _ = repo
  head = commit_("fix: x (#4)\n\nPlane: SMANG-1")
  made = []

  class Stub:
    def __init__(self, command, project=""):
      made.append((command, project))

  monkeypatch.setenv("PLANE_PROJECT", "proj")
  monkeypatch.setattr(pcm, "Plane", Stub)
  monkeypatch.setattr(pcm, "run", lambda plane, commits, repo, **k: 0)
  assert pcm.main(["--toolchain", "tc", "--repo", "o/r", "--sha", head]) == 0
  assert made[0][1] == "proj"
  assert made[0][0][-2:] == ["-m", "plane_toolchain.cli"]
  monkeypatch.setattr(pcm, "run", lambda plane, commits, repo, **k: 2)
  assert pcm.main(["--toolchain", "tc", "--repo", "o/r", "--sha", head]) == 1
  assert pcm.main(["--toolchain", "tc", "--repo", "bad repo", "--sha", head]) == 2
  assert pcm.main(["--toolchain", "tc", "--repo", "o/r", "--sha", head, "--commit", "zz"]) == 2
  assert "::error::" in capsys.readouterr().err


@pytest.mark.parametrize(
  ("subject", "expected"),
  [
    ("fix(arr): path mapping (SMANG-127) (#363)", ["SMANG-127"]),
    ("fix: SMANG-5 bare token", ["SMANG-5"]),
    ("fix: both (SMANG-1, SMANG-2) and SMANG-3 (#9)", ["SMANG-1", "SMANG-2", "SMANG-3"]),
    ("fix: other project ABC-4 and SMANG- nothing", []),
  ],
)
def test_subject_ids(subject, expected):
  assert pcm.task_ids("", subject) == expected


def test_refs_lines_and_body_text_are_ignored():
  body = "Mentions SMANG-8 in prose\n\nRefs: SMANG-9\nPlane: SMANG-1\n"
  assert pcm.task_ids(body, "fix: x (SMANG-2)") == ["SMANG-2", "SMANG-1"]


def test_plan_uses_subject_ids_and_still_skips_release_commits():
  commits = [
    commit("c2" * 20, "", "chore(main): release sma-ng 1.0 (SMANG-3) (#3)"),
    commit("c1" * 20, "Refs: SMANG-6", "fix: thing (SMANG-4) (#2)"),
  ]
  assert pcm.plan(commits) == {"SMANG-4": ("c1" * 20, "fix: thing (SMANG-4) (#2)")}
