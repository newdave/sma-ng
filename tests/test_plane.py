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
import plane_event  # noqa: E402

PROJECT = "316f2033-6d02-4cee-baa1-6d12a6a9fb14"
ITEM = "00ccf260-6bc4-4618-9fdf-d6c61e90396b"
DONE = "7cdecd9b-0000-4000-8000-000000000000"
WRITE_ENV = {
  "PLANE_PROJECT": PROJECT,
  "PLANE_WORKITEM_ID": ITEM,
  "GITHUB_EVENT_NAME": "push",
  "GITHUB_REF": "refs/heads/main",
  "PLANE_DEFAULT_BRANCH": "main",
  "GITHUB_REPOSITORY": "acme/widgets",
  "GITHUB_RUN_ID": "12",
}
EVIDENCE = "https://github.com/acme/widgets/actions/runs/12"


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


class PlaneEventInputTests(unittest.TestCase):
  def test_check_needs_only_the_project(self):
    self.assertEqual(plane_event.inputs({"PLANE_PROJECT": PROJECT})[0], "check")

  def test_comment_builds_run_evidence(self):
    values = plane_event.inputs(dict(WRITE_ENV, PLANE_EVENT_ACTION="comment"))
    self.assertEqual(values, ("comment", PROJECT, ITEM, "", EVIDENCE))

  def test_writes_refuse_untrusted_event_and_branch(self):
    for change in ({"GITHUB_EVENT_NAME": "pull_request"}, {"GITHUB_REF": "refs/heads/x"}):
      with self.assertRaises(plane_event.PlaneError):
        plane_event.inputs(dict(WRITE_ENV, PLANE_EVENT_ACTION="comment", **change))

  def test_complete_requires_verified_deployment(self):
    env = dict(WRITE_ENV, PLANE_EVENT_ACTION="complete", PLANE_DONE_STATE_ID=DONE)
    with self.assertRaises(plane_event.PlaneError):
      plane_event.inputs(env)
    env["PLANE_DEPLOYMENT_VERIFIED"] = "true"
    self.assertEqual(plane_event.inputs(env)[3], DONE)

  def test_url_must_be_plain_https(self):
    for url in ("http://mcp.plane.so/x", "https://u:p@mcp.plane.so/x", "https://h/x?a=1"):
      with self.assertRaises(plane_event.PlaneError):
        plane_event.check_url(url)


class FakePlane:
  """Records tool calls and serves a work item, its comments and states."""

  def __init__(self, comments=(), state="backlog-id", done_group="completed"):
    self.calls = []
    self.comments = [{"id": f"c{i}", "comment_html": c} for i, c in enumerate(comments)]
    self.state = state
    self.done_group = done_group

  def __call__(self, tool, args):
    self.calls.append((tool, args.get("action")))
    if tool == "workitem" and args["action"] == "retrieve":
      return {"id": ITEM, "state": self.state}
    if tool == "workitem" and args["action"] == "update":
      self.state = args["state"]
      return {}
    if tool == "state":
      return {"id": args["state_id"], "group": self.done_group}
    if tool == "workitem_comment" and args["action"] == "list":
      return {"results": self.comments, "next_page_results": False}
    if tool == "workitem_comment" and args["action"] == "create":
      self.comments.append({"id": "new", "comment_html": args["comment_html"]})
      return {"id": "new"}
    if tool == "workitem_comment" and args["action"] == "retrieve":
      return next(c for c in self.comments if c["id"] == args["comment_id"])
    if tool == "project":
      return {"id": PROJECT}
    raise AssertionError((tool, args))


class PlaneEventPublishTests(unittest.TestCase):
  def test_comment_is_written_once_and_verified(self):
    fake = FakePlane()
    values = ("comment", PROJECT, ITEM, "", EVIDENCE)
    plane_event.publish(fake, values)
    plane_event.publish(fake, values)
    self.assertEqual(fake.calls.count(("workitem_comment", "create")), 1)
    self.assertNotIn(("workitem", "update"), fake.calls)

  def test_other_run_with_shared_prefix_does_not_count(self):
    fake = FakePlane(comments=[f'<a href="{EVIDENCE}3">run</a>'])
    self.assertFalse(plane_event.has_comment(fake, {}, EVIDENCE))

  def test_complete_moves_state_and_reads_it_back(self):
    fake = FakePlane()
    plane_event.publish(fake, ("complete", PROJECT, ITEM, DONE, EVIDENCE))
    self.assertEqual(fake.state, DONE)

  def test_complete_refuses_a_state_outside_the_completed_group(self):
    fake = FakePlane(done_group="started")
    with self.assertRaises(plane_event.PlaneError):
      plane_event.publish(fake, ("complete", PROJECT, ITEM, DONE, EVIDENCE))
    self.assertNotIn(("workitem_comment", "create"), fake.calls)


class FakeResponse:
  def __init__(self, body, content_type="text/event-stream", sid=None):
    self.body = body.encode()
    self.headers = {"Content-Type": content_type}
    if sid:
      self.headers["mcp-session-id"] = sid

  def read(self):
    return self.body

  def __enter__(self):
    return self

  def __exit__(self, *exc):
    return False


class PlaneEventSessionTests(unittest.TestCase):
  def test_session_handshake_and_structured_tool_result(self):
    sent = []

    def opener(request, timeout):
      payload = json.loads(request.data)
      sent.append((payload.get("method"), dict(request.header_items())))
      if payload.get("method") == "initialize":
        return FakeResponse('event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{}}\n\n', sid="s-1")
      if "id" not in payload:
        return FakeResponse("", content_type="application/json")
      result = {"structuredContent": {"result": {"id": PROJECT}}}
      return FakeResponse(json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result}), content_type="application/json")

    session = plane_event.Session("https://mcp.plane.so/http/api-key/mcp", "k", "ws", opener=opener).start()
    self.assertEqual(session.call("project", {"action": "retrieve"}), {"id": PROJECT})
    methods = [m for m, _ in sent]
    self.assertEqual(methods, ["initialize", "notifications/initialized", "tools/call"])
    headers = {k.lower(): v for k, v in sent[-1][1].items()}
    self.assertEqual(headers["authorization"], "Bearer k")
    self.assertEqual(headers["x-workspace-slug"], "ws")
    self.assertEqual(headers["mcp-session-id"], "s-1")

  def test_http_error_hides_the_body(self):
    def opener(request, timeout):
      raise urllib.error.HTTPError(request.full_url, 401, "secret body", Message(), None)

    session = plane_event.Session("https://mcp.plane.so/x", "k", "ws", opener=opener)
    with self.assertRaises(plane_event.PlaneError) as ctx:
      session.start()
    self.assertEqual(str(ctx.exception), "Plane MCP answered HTTP 401")

  def test_tool_error_is_raised(self):
    session = plane_event.Session("https://mcp.plane.so/x", "k", "ws")
    session.request = lambda method, params: {"isError": True}
    with self.assertRaises(plane_event.PlaneError):
      session.call("workitem", {})

  def test_main_refuses_when_disabled(self):
    self.assertEqual(plane_event.main({"PLANE_PROJECT": PROJECT}), 1)


if __name__ == "__main__":
  unittest.main()
