"""Tests for scripts/plane_close_deployed.py: trailer parsing, range choice, skip rules, dry run, non-fatal failures."""

import importlib.util
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("plane_close_deployed", os.path.join(ROOT, "scripts", "plane_close_deployed.py"))
pcd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pcd)

OLD = "a" * 40
NEW = "b" * 40


class Fake:
  """Scripted stand-in for subprocess calls, keyed by argv."""

  def __init__(self, switch="enabled", trailers="", tasks=None, known=(OLD, NEW), tag="sma-ng-v3.2.80", fail_finish=0):
    self.switch, self.trailers, self.known, self.tag = switch, trailers, set(known), tag
    self.tasks = tasks or {}
    self.comments = {}
    self.calls = []
    self.fail_finish = fail_finish

  def __call__(self, cmd):
    cmd = list(cmd)
    self.calls.append(cmd)
    if cmd[0] == "git":
      return self.git(cmd)
    args = cmd[1:]
    if args == ["status"]:
      return self.switch + "\n"
    verb = args[1:3]
    ref = args[3] if len(args) > 3 else ""
    if verb == ["task", "show"] or args[:3] == ["cli", "task", "show"]:
      ref = args[3]
      if ref not in self.tasks:
        raise pcd.StepError("not found")
      return json.dumps(self.tasks[ref])
    if args[:3] == ["cli", "comment", "list"]:
      return "\n".join(self.comments.get(args[3], []))
    if args[:3] == ["cli", "comment", "add"]:
      self.comments.setdefault(args[3], []).append(args[5])
      return "ok"
    if args[:3] == ["cli", "task", "finish"]:
      if self.fail_finish:
        self.fail_finish -= 1
        raise pcd.StepError("plane failed: remote outcome must be checked")
      self.tasks[args[3]]["state"] = "Done"
      return "ok"
    raise AssertionError(cmd)

  def git(self, cmd):
    if cmd[1] == "rev-parse":
      sha = cmd[-1].split("^")[0]
      if sha in self.known:
        return sha + "\n"
      raise pcd.StepError("unknown")
    if cmd[1] == "merge-base":
      return sorted(cmd[3:])[0] + "\n"
    if cmd[1] == "describe":
      if not self.tag:
        raise pcd.StepError("no tags")
      return self.tag + "\n"
    if cmd[1] == "log":
      return self.trailers
    raise AssertionError(cmd)

  def writes(self):
    return [c for c in self.calls if c[0] != "git" and c[2:4] in (["comment", "add"], ["task", "finish"])]


def status(commit=NEW, version="3.2.82"):
  return {"h1": {"version": version, "commit": commit}}


def close(fake, before=None, after=None, dry_run=False):
  return pcd.close_deployed(status(OLD) if before is None else before, status() if after is None else after, dry_run=dry_run, cmd_run=fake, sleep=lambda _s: None)


def test_trailer_refs_parses_multiple_lists_and_dedupes():
  fake = Fake(trailers="SMANG-12\n\nSMANG-3, SMANG-12\nSMANG-7 SMANG-9\n")
  assert pcd.trailer_refs(fake, OLD, NEW) == ["SMANG-3", "SMANG-7", "SMANG-9", "SMANG-12"]


def test_range_uses_previous_deployed_commit():
  assert pcd.commit_range(Fake(), status(OLD), status()) == (OLD, NEW, "previous deployed commit")


def test_range_falls_back_to_release_tag_without_previous_commit():
  old, new, how = pcd.commit_range(Fake(), {}, status())
  assert (old, new) == ("sma-ng-v3.2.80", NEW)
  assert "release-please tag" in how


def test_range_falls_back_when_previous_commit_unknown_locally():
  old, _new, _how = pcd.commit_range(Fake(known=(NEW,)), status("c" * 40), status())
  assert old == "sma-ng-v3.2.80"


@pytest.mark.parametrize(
  "fake,after",
  [
    (Fake(tag=""), status()),  # nothing to fall back to
    (Fake(known=(OLD,)), status()),  # deployed commit not in checkout
    (Fake(), {"h1": {"commit": NEW}, "h2": {"commit": OLD}}),  # hosts disagree
    (Fake(), {"h1": {"version": "x"}}),  # no commit reported
  ],
)
def test_range_failures_close_nothing(fake, after, capsys):
  assert close(fake, before={}, after=after) == 0
  assert fake.writes() == []
  assert "WARNING" in capsys.readouterr().err


def test_unchanged_commit_closes_nothing(capsys):
  fake = Fake(trailers="SMANG-1")
  assert close(fake, before=status(NEW)) == 0
  assert "unchanged" in capsys.readouterr().err
  assert fake.writes() == []


def test_disabled_switch_is_silent(capsys):
  fake = Fake(switch="disabled", trailers="SMANG-1")
  assert close(fake) == 0
  out = capsys.readouterr()
  assert out.out == "" and out.err == ""
  assert not any(c[0] == "git" for c in fake.calls)


def test_invalid_switch_warns(capsys):
  assert close(Fake(switch="invalid")) == 0
  assert "WARNING" in capsys.readouterr().err


def test_closes_open_task_with_comment_then_finish_and_verifies():
  fake = Fake(trailers="SMANG-5", tasks={"SMANG-5": {"state": "In Progress", "labels": []}})
  assert close(fake) == 1
  note = fake.comments["SMANG-5"][0]
  assert "Deployed in 3.2.82 (" + NEW[:12] + ") to h1; health check passed. Closed by deploy:remote." == note
  assert fake.tasks["SMANG-5"]["state"] == "Done"
  assert [c[2:4] for c in fake.writes()] == [["comment", "add"], ["task", "finish"]]


@pytest.mark.parametrize(
  "task,reason",
  [
    ({"state": "Done"}, "already Done"),
    ({"state": "Cancelled"}, "already Cancelled"),
    ({"state": "In Progress", "labels": ["awaiting-decision"]}, "awaiting-decision"),
    ({"state": "Backlog", "labels": [{"name": "needs-infrastructure"}]}, "needs-infrastructure"),
  ],
)
def test_skip_rules(task, reason, capsys):
  fake = Fake(trailers="SMANG-5", tasks={"SMANG-5": task})
  assert close(fake) == 0
  assert reason in capsys.readouterr().out
  assert fake.writes() == []


def test_dry_run_writes_nothing(capsys):
  fake = Fake(trailers="SMANG-5", tasks={"SMANG-5": {"state": "In Progress"}})
  assert close(fake, dry_run=True) == 1
  assert "would close" in capsys.readouterr().out
  assert fake.writes() == []


def test_finish_retries_after_flaky_failure_without_duplicate_comment():
  fake = Fake(trailers="SMANG-5", tasks={"SMANG-5": {"state": "In Progress"}}, fail_finish=2)
  assert close(fake) == 1
  assert len(fake.comments["SMANG-5"]) == 1
  assert fake.tasks["SMANG-5"]["state"] == "Done"


def test_plane_failure_is_non_fatal_and_continues(capsys):
  fake = Fake(trailers="SMANG-1 SMANG-2", tasks={"SMANG-2": {"state": "In Progress"}}, fail_finish=0)
  assert close(fake) == 1  # SMANG-1 unreadable, SMANG-2 still closed
  assert "SMANG-1 not closed" in capsys.readouterr().err


def test_finish_exhausts_retries_warns(capsys):
  fake = Fake(trailers="SMANG-5", tasks={"SMANG-5": {"state": "In Progress"}}, fail_finish=9)
  assert close(fake) == 0
  assert "SMANG-5 not closed" in capsys.readouterr().err


def test_main_exits_zero_on_unexpected_error(tmp_path, monkeypatch, capsys):
  def boom(*_a, **_k):
    raise RuntimeError("x")

  monkeypatch.setattr(pcd, "close_deployed", boom)
  assert pcd.main(["--before", str(tmp_path), "--after", str(tmp_path)]) == 0
  assert "WARNING" in capsys.readouterr().err


def test_read_status_skips_bad_files(tmp_path):
  (tmp_path / "h1.json").write_text('{"commit": "abc1234"}')
  (tmp_path / "bad.json").write_text("not json")
  (tmp_path / "list.json").write_text("[]")
  assert pcd.read_status(tmp_path) == {"h1": {"commit": "abc1234"}}


def test_run_wraps_missing_binary_and_failure():
  with pytest.raises(pcd.StepError):
    pcd.run(["/nonexistent/binary"])
  with pytest.raises(pcd.StepError):
    pcd.run(["false"])
  assert pcd.run(["echo", "hi"]).strip() == "hi"
