import io
import json
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import plane  # noqa: E402


class PlaneSwitchTests(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)
    (self.root / "config").mkdir()
    self.local = self.root / "config/local.env"
    self.local.write_text("# c\nPLANE_WORKSPACE=ws\nPLANE_ENABLED=true\n")
    patcher = mock.patch.object(plane, "main_checkout", return_value=None)
    patcher.start()
    self.addCleanup(patcher.stop)

  def out(self, *argv, env=None):
    buf = io.StringIO()
    with redirect_stdout(buf):
      code = plane.run(list(argv), self.root, env or {})
    return code, buf.getvalue()

  def test_status_and_session_report_the_switch(self):
    self.assertEqual(self.out("status"), (0, "enabled\n"))
    hook = json.loads(self.out("session")[1])
    self.assertIn("Plane: enabled", hook["systemMessage"])
    self.assertEqual(hook["hookSpecificOutput"]["hookEventName"], "SessionStart")

  def test_disable_keeps_other_lines(self):
    self.out("disable")
    self.assertIn("PLANE_ENABLED=false", self.local.read_text())
    self.assertIn("# c", self.local.read_text())
    self.assertEqual(self.out("status"), (0, "disabled\n"))

  def test_headers_is_gone_and_a_usage_error(self):
    self.assertEqual(self.out("headers", env={"PLANE_API_KEY": "k1"}), (2, ""))

  def test_switch_defaults_to_enabled_when_absent(self):
    self.local.write_text("PLANE_WORKSPACE=ws\n")
    self.assertEqual(self.out("status")[1], "enabled\n")
    self.local.unlink()
    self.assertEqual(self.out("status")[1], "enabled\n")

  def test_disable_then_enable_appends_switch_when_absent(self):
    self.local.write_text("PLANE_WORKSPACE=ws\n")
    self.out("disable")
    self.assertEqual(self.out("status")[1], "disabled\n")
    self.out("enable")
    self.assertIn("PLANE_ENABLED=true", self.local.read_text())
    self.assertEqual(self.out("status")[1], "enabled\n")

  def test_parse_strips_quotes_and_comments(self):
    self.assertEqual(plane.parse("A='x' # note\nb=lower\nB=\"y\""), {"A": "x", "B": "y"})

  def test_unknown_command_is_usage_error(self):
    self.assertEqual(self.out("bogus")[0], 2)


if __name__ == "__main__":
  unittest.main()
