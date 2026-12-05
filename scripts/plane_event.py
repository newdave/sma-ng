#!/usr/bin/env python3
"""Record GitHub Actions evidence on a Plane work item through the Plane MCP server.

Run by the plane-*.yml workflows. Standard library only: it speaks MCP's streamable HTTP
transport directly, with the same tool calls and verified readbacks as an MCP client would.

PLANE_EVENT_ACTION is one of:
  check     retrieve the project, proving the endpoint, key and workspace work.
  comment   link this workflow run on PLANE_WORKITEM_ID, once per run.
  complete  comment, then move the item to PLANE_DONE_STATE_ID (a completed-group state).
            Needs PLANE_DEPLOYMENT_VERIFIED=true.

Connection: PLANE_MCP_URL (default https://mcp.plane.so/http/api-key/mcp), PLANE_WORKSPACE,
PLANE_PROJECT and PLANE_API_KEY. Writes need a trusted event on the default branch.
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

DEFAULT_URL = "https://mcp.plane.so/http/api-key/mcp"
PROTOCOL = "2025-06-18"
MAX_PAGES = 50
TIMEOUT = 30
TRUSTED_EVENTS = {"workflow_dispatch", "push", "release", "schedule"}

Call = Callable[[str, dict], Any]


class PlaneError(Exception):
  """A failure whose message is safe to print: no keys, bodies or environment values."""


def inputs(env: Mapping[str, str]) -> tuple[str, str, str, str, str]:
  action = env.get("PLANE_EVENT_ACTION", "check")
  if action not in {"check", "comment", "complete"}:
    raise PlaneError("Unknown PLANE_EVENT_ACTION")
  project = str(UUID(env["PLANE_PROJECT"]))
  if action == "check":
    return action, project, "", "", ""
  # Never use task names or PR text to select a task.
  item = str(UUID(env["PLANE_WORKITEM_ID"]))
  if env.get("GITHUB_EVENT_NAME") not in TRUSTED_EVENTS:
    raise PlaneError("Writes require a trusted dispatch, push, release or schedule event")
  if env.get("GITHUB_REF") != "refs/heads/" + env["PLANE_DEFAULT_BRANCH"]:
    raise PlaneError("Writes require the default branch")
  repo = env["GITHUB_REPOSITORY"]
  run = env["GITHUB_RUN_ID"]
  if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or not run.isdigit():
    raise PlaneError("Invalid GitHub run identity")
  evidence = f"https://github.com/{repo}/actions/runs/{run}"
  state = ""
  if action == "complete":
    if env.get("PLANE_DEPLOYMENT_VERIFIED") != "true":
      raise PlaneError("Deployment and health verification required before completion")
    state = str(UUID(env["PLANE_DONE_STATE_ID"]))
  return action, project, item, state, evidence


def check_url(url: str) -> str:
  parts = urllib.parse.urlsplit(url)
  if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
    raise PlaneError("PLANE_MCP_URL requires HTTPS without credentials, query or fragment")
  return url


def messages(content_type: str, body: bytes) -> list[dict]:
  """Decode a JSON or server-sent-events MCP response into JSON-RPC messages."""
  text = body.decode("utf-8")
  if "text/event-stream" not in content_type:
    return [json.loads(text)] if text.strip() else []
  out, data = [], []
  for line in text.splitlines() + [""]:
    if line.startswith("data:"):
      data.append(line[5:].lstrip(" "))
    elif not line and data:
      out.append(json.loads("\n".join(data)))
      data = []
  return out


class Session:
  """Minimal MCP streamable-HTTP client: initialize once, then call tools."""

  def __init__(self, url: str, key: str, workspace: str, opener: Callable[..., Any] = urllib.request.urlopen):
    self.url = check_url(url)
    self.headers = {
      "Authorization": f"Bearer {key}",
      "x-workspace-slug": workspace,
      "Content-Type": "application/json",
      "Accept": "application/json, text/event-stream",
    }
    self.open = opener
    self.next_id = 0

  def post(self, payload: dict) -> list[dict]:
    request = urllib.request.Request(self.url, json.dumps(payload).encode(), self.headers, method="POST")
    try:
      with self.open(request, timeout=TIMEOUT) as response:
        sid = response.headers.get("mcp-session-id")
        if sid:
          self.headers["mcp-session-id"] = sid
        return messages(response.headers.get("Content-Type", ""), response.read())
    except urllib.error.HTTPError as exc:
      raise PlaneError(f"Plane MCP answered HTTP {exc.code}") from None
    except urllib.error.URLError:
      raise PlaneError("Plane MCP unreachable") from None

  def request(self, method: str, params: dict) -> Any:
    self.next_id += 1
    ident = self.next_id
    for message in self.post({"jsonrpc": "2.0", "id": ident, "method": method, "params": params}):
      if message.get("id") != ident:
        continue
      if "error" in message:
        raise PlaneError(f"Plane MCP {method} failed")
      return message.get("result")
    raise PlaneError(f"Plane MCP {method} returned no result")

  def start(self) -> Session:
    self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "sma-plane-event", "version": "1"}})
    self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
    self.headers["MCP-Protocol-Version"] = PROTOCOL
    return self

  def call(self, tool: str, arguments: dict) -> Any:
    result = self.request("tools/call", {"name": tool, "arguments": arguments}) or {}
    if result.get("isError"):
      raise PlaneError(f"Plane tool {tool} reported an error")
    if "structuredContent" in result:
      data = result["structuredContent"]
      # FastMCP wraps non-object results as {"result": ...}.
      return data["result"] if set(data) == {"result"} else data
    text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
    try:
      return json.loads(text)
    except ValueError:
      raise PlaneError(f"Plane tool {tool} returned non-JSON content") from None


def has_comment(call: Call, arguments: dict, evidence: str) -> bool:
  """Return True if a comment on the task already links this workflow run."""
  # "Not followed by a digit" so run 12 never matches run 123.
  needle = re.compile(re.escape(evidence) + r"(?!\d)")
  cursor = None
  for _ in range(MAX_PAGES):
    request = dict(arguments, action="list", per_page=100)
    if cursor:
      request["cursor"] = cursor
    listing = call("workitem_comment", request)
    rows = listing.get("results", []) if isinstance(listing, dict) else listing
    if any(needle.search(str(row.get("comment_html", ""))) for row in rows or [] if isinstance(row, dict)):
      return True
    if not (isinstance(listing, dict) and listing.get("next_page_results")):
      return False
    cursor = listing.get("next_cursor")
    if not cursor:
      return False
  return False


def publish(call: Call, values: tuple[str, str, str, str, str]) -> None:
  action, project, item, state, evidence = values
  if action == "check":
    call("project", {"action": "retrieve", "project_id": project})
    return
  arguments = {"project_id": project, "workitem_id": item}
  task = call("workitem", dict(arguments, action="retrieve"))
  if state:
    target = call("state", {"action": "retrieve", "project_id": project, "state_id": state})
    if (target or {}).get("group") != "completed":
      raise PlaneError("Configured state is not in the completed group")
  body = f'<p>GitHub {action} evidence: <a href="{html.escape(evidence)}">workflow run</a></p>'
  # Idempotent rerun: the same workflow run finds its own comment and state.
  if not has_comment(call, arguments, evidence):
    # No automatic retries: a timeout can mean the write succeeded remotely.
    comment = call("workitem_comment", dict(arguments, action="create", comment_html=body))
    saved = call("workitem_comment", dict(arguments, action="retrieve", comment_id=comment["id"]))
    if evidence not in (saved or {}).get("comment_html", ""):
      raise PlaneError("Comment readback did not confirm evidence; inspect Plane")
  if state and (task or {}).get("state") != state:
    call("workitem", dict(arguments, action="update", state=state))
    saved = call("workitem", dict(arguments, action="retrieve"))
    if (saved or {}).get("state") != state:
      raise PlaneError("Task state readback did not confirm completion; inspect Plane")


def main(env: Mapping[str, str] = os.environ) -> int:
  try:
    if env.get("PLANE_ENABLED") != "true":
      raise PlaneError("PLANE_ENABLED is not true")
    values = inputs(env)
    key = env.get("PLANE_API_KEY", "")
    if not key:
      raise PlaneError("PLANE_API_KEY is not set")
    session = Session(env.get("PLANE_MCP_URL") or DEFAULT_URL, key, env["PLANE_WORKSPACE"]).start()
    publish(session.call, values)
  except PlaneError as exc:
    print(f"plane_event: {exc}", file=sys.stderr)
    return 1
  except (KeyError, ValueError):
    # Never print server bodies, environment values or authentication.
    print("plane_event: missing or invalid input; inspect remote state before retrying", file=sys.stderr)
    return 1
  print("Plane event completed; remote results verified.")
  return 0


if __name__ == "__main__":
  sys.exit(main())
