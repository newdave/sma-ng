"""Where a command runs: a daemon target over HTTP, or a throwaway container."""

from __future__ import annotations

import posixpath
import urllib.parse
from dataclasses import dataclass, replace

from resources.cli import mounts
from resources.cli.clientconfig import DEFAULT_PORT, LOCAL_TARGET, LOCAL_URL, Target
from resources.cli.errors import Unreachable, UsageError
from resources.cli.http import DaemonClient

DOCKER_DESKTOP_HOST = "host.docker.internal"
# How long to wait for /health from a daemon container known to be running on this host.
RUNNING_DAEMON_TIMEOUT = 10.0


@dataclass(frozen=True)
class Resolved:
  target: Target
  explicit: bool  # chosen with --target, SMA_DAEMON, SMA_TARGET or default-target


def host_url(url, facts):
  """Docker Desktop has no host network: loopback URLs go through host.docker.internal."""
  if facts.os != "Darwin":
    return url
  parts = urllib.parse.urlsplit(url)
  if parts.hostname in ("127.0.0.1", "localhost", "::1"):
    netloc = DOCKER_DESKTOP_HOST + (":%d" % parts.port if parts.port else "")
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc))
  return url


def _local_url(cfg):
  """The local daemon's URL, on the port `sma daemon up --port` saved (default 8585)."""
  port = (getattr(cfg, "daemon", None) or {}).get("port")
  return "http://127.0.0.1:%d" % int(port) if port else LOCAL_URL


def _with_local_key(target):
  """The local daemon shares this host's sma-ng.yml, so its api-key is authoritative for the local
  target: it wins over a saved key, which goes stale when the daemon's key changes. A saved key is
  only used when sma-ng.yml sets none or cannot be read."""
  if target.name != LOCAL_TARGET:
    return target
  key = mounts.daemon_api_key()
  return replace(target, api_key=key) if key else target


def _daemon_url(value):
  """The URL for an SMA_DAEMON value: HOST, HOST:PORT or an http(s) URL."""
  bare = "://" not in value
  try:
    parts = urllib.parse.urlsplit("http://" + value if bare else value)
    port = parts.port
  except ValueError:
    parts = port = None
  if parts is None or parts.scheme not in ("http", "https") or not parts.hostname or parts.path.strip("/") or parts.query or parts.fragment or "@" in parts.netloc or any(c.isspace() for c in value):
    raise UsageError("sma: SMA_DAEMON must be HOST[:PORT] or an http(s) URL without a path or credentials")
  netloc = "%s:%d" % (parts.netloc, DEFAULT_PORT) if bare and port is None else parts.netloc
  return "%s://%s" % (parts.scheme, netloc)


def _daemon_target(cfg, value):
  """The target at SMA_DAEMON's address; a saved target with that URL lends its key and mappings."""
  url = _daemon_url(value)
  for target in cfg.targets.values():
    if target.url == url:
      return _with_local_key(target)
  if url == _local_url(cfg):
    return _with_local_key(Target(LOCAL_TARGET, url))
  return Target("SMA_DAEMON", url)


def resolve_target(cfg, flag=None, env_target=None, env_daemon=None):
  if env_daemon and not flag:
    return Resolved(_daemon_target(cfg, env_daemon), explicit=True)
  name = flag or env_target or cfg.default_target
  if not name:
    return Resolved(_with_local_key(cfg.targets.get(LOCAL_TARGET) or Target(LOCAL_TARGET, _local_url(cfg))), explicit=False)
  if name in cfg.targets:
    return Resolved(_with_local_key(cfg.targets[name]), explicit=True)
  if name == LOCAL_TARGET:
    return Resolved(_with_local_key(Target(LOCAL_TARGET, _local_url(cfg))), explicit=True)
  raise UsageError("sma: unknown target %r (sma target list)" % name)


def client_for(target, facts, timeout=10.0):
  return DaemonClient(host_url(target.url, facts), target.api_key, timeout=timeout)


def map_path(path, mappings):
  """Rewrite *path* through the longest matching local prefix; unchanged when none match."""
  best = None
  for local, remote in mappings:
    local_n = posixpath.normpath(local)
    if path == local_n or path.startswith(local_n.rstrip("/") + "/"):
      if best is None or len(local_n) > len(best[0]):
        best = (local_n, posixpath.normpath(remote))
  if best is None:
    return path
  local_n, remote = best
  rest = path[len(local_n) :].lstrip("/")
  return posixpath.join(remote, rest) if rest else remote


def under_roots(path, roots):
  """True when *path* is a root or below one; an empty list means the daemon did not say."""
  if not roots:
    return True
  for root in roots:
    base = root.rstrip("/")
    if not base or path == base or path.startswith(base + "/"):
      return True
  return False


def _container_running(facts):
  """True when `docker inspect` of this host's daemon container reports it running."""
  state = ((facts.daemon_container or {}).get("State")) or {}
  return bool(state.get("Running")) or state.get("Status") == "running"


def decide(resolved, facts, local=False, warn=None, client=None):
  """Return a DaemonClient to submit to, or None to run in a throwaway container.

  A daemon container running on this host owns the queue: when its /health is
  slow (busy workers) sma waits longer for it, and if it still does not answer
  the command fails rather than running beside the queue in a throwaway
  container. Only --local, or no daemon at all, runs a throwaway container.
  """
  client = client or client_for(resolved.target, facts)
  if local:
    if warn is not None and client.healthy():
      warn("sma: a daemon is running at %s; --local runs alongside it and competes for the GPU and files" % resolved.target.url)
    return None
  if client.healthy():
    return client
  if resolved.explicit:
    raise Unreachable("sma: target %s (%s) is not reachable" % (resolved.target.name, resolved.target.url))
  if _container_running(facts):
    if client.healthy(timeout=RUNNING_DAEMON_TIMEOUT):
      return client
    raise Unreachable(
      "sma: the daemon container is running but does not answer at %s, so nothing was queued; check sma daemon status, or pass --local to run in a throwaway container" % resolved.target.url
    )
  return None
