import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "plane_github_setup.py"
SECRET = "plane_api_SECRETVALUE_123"

GH = """#!/bin/sh
d="${0%/*}"
if [ "$1" = "repo" ]; then echo "acme/widgets"; exit 0; fi
{ for a in "$@"; do printf '%s\\n' "$a"; done; echo ---; } >> "$d/gh.argv"
if [ "$1" = "secret" ]; then IFS= read -r l; printf '%s\\n' "$l" > "$d/gh.stdin"; fi
exit 0
"""
SOPS = """#!/bin/sh
d="${0%/*}"
echo "$@" > "$d/sops.argv"
if [ -f "$d/sops.value" ]; then IFS= read -r l < "$d/sops.value"; printf '%s\\n' "$l"; exit 0; fi
echo "key not found" >&2; exit 1
"""


class PlaneGithubSetupTests(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)
    self.bin = self.root / "bin"
    self.proj = self.root / "proj"
    (self.proj / "config").mkdir(parents=True)
    self.bin.mkdir()
    for name, body in (("gh", GH), ("sops", SOPS)):
      p = self.bin / name
      p.write_text(body)
      p.chmod(p.stat().st_mode | stat.S_IEXEC)
    (self.proj / "config/local.env").write_text("PLANE_WORKSPACE=ws\nPLANE_PROJECT=proj-id\n# c\n")

  def run_script(self, *args, env=None):
    e = {"PATH": str(self.bin), "HOME": str(self.root)}
    e.update(env or {})
    return subprocess.run([sys.executable, str(SCRIPT), "--project", str(self.proj), *args], env=e, capture_output=True, text=True)

  def calls(self):
    f = self.bin / "gh.argv"
    return f.read_text() if f.exists() else ""

  def test_dry_run_mutates_nothing_and_hides_secret(self):
    r = self.run_script("--dry-run", "--repo", "o/r", env={"PLANE_BOT_API_KEY": SECRET})
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertEqual(self.calls(), "")
    self.assertNotIn(SECRET, r.stdout + r.stderr)
    self.assertIn("PLANE_API_KEY (from PLANE_BOT_API_KEY, value hidden)", r.stdout)
    self.assertIn("PLANE_WORKSPACE=ws", r.stdout)

  def test_default_run_sets_vars_and_secret_via_stdin(self):
    r = self.run_script(env={"PLANE_BOT_API_KEY": SECRET})
    self.assertEqual(r.returncode, 0, r.stderr)
    calls = self.calls()
    for want in ("PLANE_ENABLED\n--body\ntrue", "PLANE_WORKSPACE\n--body\nws", "PLANE_PROJECT\n--body\nproj-id", "secret\nset\nPLANE_API_KEY"):
      self.assertIn(want, calls)
    self.assertIn("acme/widgets", calls)
    self.assertNotIn("PLANE_DONE_STATE_ID", calls)
    self.assertIn("PLANE_TOOLCHAIN_REF\n--body\n4322884ae8ab186d98b1836a03a7678e62c9bdbe", calls)
    self.assertIn("PLANE_MCP_URL\n--body\nhttps://mcp.plane.so/http/api-key/mcp", calls)
    self.assertEqual((self.bin / "gh.stdin").read_text().strip(), SECRET)
    self.assertNotIn(SECRET, calls)
    self.assertNotIn(SECRET, r.stdout + r.stderr)

  def test_help_prints_usage_and_changes_nothing(self):
    for flag in ("-h", "--help"):
      r = self.run_script(flag)
      self.assertEqual(r.returncode, 0, r.stderr)
      self.assertIn("plane_github_setup.py", r.stdout)
    self.assertEqual(self.calls(), "")

  def test_apply_is_rejected_with_dry_run_hint(self):
    r = self.run_script("--apply", env={"PLANE_BOT_API_KEY": SECRET})
    self.assertNotEqual(r.returncode, 0)
    self.assertIn("--dry-run", r.stderr)
    self.assertEqual(self.calls(), "")

  def test_secret_from_sops_when_env_unset(self):
    (self.bin / "sops.value").write_text(SECRET)
    r = self.run_script()
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertIn('["PLANE_BOT_API_KEY"]', (self.bin / "sops.argv").read_text())
    self.assertEqual((self.bin / "gh.stdin").read_text().strip(), SECRET)

  def test_missing_bot_key_fails_without_setting_anything(self):
    r = self.run_script()
    self.assertNotEqual(r.returncode, 0)
    self.assertIn("PLANE_BOT_API_KEY", r.stderr)
    self.assertNotIn("secret\nset", self.calls())
    self.assertNotIn("variable\nset", self.calls())

  def test_owner_key_is_never_used(self):
    r = self.run_script(env={"PLANE_API_KEY": "owner-key"})
    self.assertNotEqual(r.returncode, 0)
    self.assertNotIn("owner-key", self.calls())

  def test_env_overrides_file(self):
    r = self.run_script(env={"PLANE_BOT_API_KEY": SECRET, "PLANE_WORKSPACE": "other", "PLANE_DONE_STATE_ID": "done-1"})
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertIn("PLANE_WORKSPACE\n--body\nother", self.calls())
    self.assertNotIn("--body\nws\n", self.calls())
    self.assertIn("PLANE_DONE_STATE_ID\n--body\ndone-1", self.calls())

  def test_toolchain_ref_can_be_overridden_but_must_be_a_full_sha(self):
    new = "a" * 40
    r = self.run_script(env={"PLANE_BOT_API_KEY": SECRET, "PLANE_TOOLCHAIN_REF": new})
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertIn(f"PLANE_TOOLCHAIN_REF\n--body\n{new}", self.calls())
    self.setUp()
    r = self.run_script(env={"PLANE_BOT_API_KEY": SECRET, "PLANE_TOOLCHAIN_REF": "v0.11.0"})
    self.assertNotEqual(r.returncode, 0)
    self.assertIn("PLANE_TOOLCHAIN_REF", r.stderr)
    self.assertEqual(self.calls(), "")

  def test_missing_workspace_is_required(self):
    (self.proj / "config/local.env").write_text("PLANE_PROJECT=p\n")
    r = self.run_script(env={"PLANE_BOT_API_KEY": SECRET})
    self.assertNotEqual(r.returncode, 0)
    self.assertIn("PLANE_WORKSPACE", r.stderr)
    self.assertEqual(self.calls(), "")


if __name__ == "__main__":
  unittest.main()
