import hmac
import ipaddress
import json
import os
import re as _re
import threading
import time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import unquote, urlsplit

import requests

from autoprocess import autoscan
from resources.daemon import metrics_prom
from resources.daemon.config import _strip_secrets
from resources.daemon.constants import MAX_REQUEST_BODY_BYTES, SCRIPT_DIR
from resources.daemon.context import clear_job_id, set_job_id
from resources.daemon.db import STATUS_RUNNING, SQLiteJobDatabase, validate_archive_counts
from resources.daemon.docs_ui import (
  GENERATED_SLUGS,
  _inline,
  _load_admin_html,
  _load_dashboard_html,
  _load_docs_template,
  _load_metrics_html,
  _read_text_cached,
  _render_markdown_to_html,
  doc_file_for_slug,
  generated_doc_markdown,
)
from resources.daemon.queueing import (
  DUPLICATE,
  NO_ROUTING_MATCH,
  QUEUED,
  REFUSED,
  SKIP_RECENTLY_COMPLETED,
  SKIP_RECYCLE_BIN,
  SKIP_SAME_EXTENSION,
  SKIPPED,
  known_config,
  merge_default_args,
  merge_profile_arg,
  queue_media_path,
  resolve_config,
  resolve_media_path,
  resolve_profile,
)
from resources.log import LOG_BACKUP_COUNT

__all__ = ["AuthSettings", "WebhookHandler", "_inline"]
from resources.daemon import job_kinds
from resources.daemon.db import JOB_OUTPUT_COLUMNS
from resources.daemon.routes import dispatch_get, dispatch_post, dispatch_post_job_action
from resources.daemon.webhook_parsing import arr_payload_paths, parse_generic_webhook_body, parse_jobs_body, parse_radarr_body, parse_sonarr_body

if TYPE_CHECKING:
  from resources.daemon.server import DaemonServer

# Most bytes one /logs/<name>/tail (or ?offset=) poll reads; a larger backlog is returned over several polls.
LOG_POLL_MAX_BYTES = 2 * 1024 * 1024

# /browse pages its listing: entries per response (dirs first, then files) when ?limit is omitted, and the ceiling.
BROWSE_DEFAULT_LIMIT = 5000
BROWSE_MAX_LIMIT = 20000

# A directory submission returns at most this many `skipped` entries; `skipped_count` stays exact.
DIRECTORY_SKIPPED_LIST_LIMIT = 1000

# ARR tag lists change rarely but were fetched (10 s timeout) on every webhook.
_ARR_TAG_TTL_SECONDS = 60.0
_ARR_TAG_FAILURE_TTL_SECONDS = 15.0
_arr_tag_cache = {}
_arr_tag_cache_lock = threading.Lock()


def _arr_tag_labels(base_url, api_key):
  """Return ``{tag_id: label}`` for an ARR instance, cached ~60 s; ``None`` when the lookup failed.

  Failures are cached briefly so a down instance does not stall every webhook for the request timeout.
  """
  key = (base_url, api_key)
  now = time.monotonic()
  with _arr_tag_cache_lock:
    hit = _arr_tag_cache.get(key)
  if hit is not None and hit[0] > now:
    return hit[1]
  try:
    response = requests.get(base_url + "/api/v3/tag", headers={"X-Api-Key": api_key}, timeout=10)
    response.raise_for_status()
    payload = response.json()
  except Exception:
    with _arr_tag_cache_lock:
      _arr_tag_cache[key] = (now + _ARR_TAG_FAILURE_TTL_SECONDS, None)
    return None
  labels_by_id = {}
  if isinstance(payload, list):
    for row in payload:
      if isinstance(row, dict) and isinstance(row.get("id"), int) and isinstance(row.get("label"), str):
        labels_by_id[row["id"]] = row["label"]
  with _arr_tag_cache_lock:
    _arr_tag_cache[key] = (now + _ARR_TAG_TTL_SECONDS, labels_by_id)
  return labels_by_id


_LOCAL_TIMEZONE = datetime.now().astimezone().tzinfo


def _local_now():
  return datetime.now(_LOCAL_TIMEZONE)


def _json_default(value):
  """Serialize datetimes in the daemon host's local timezone."""
  if isinstance(value, datetime):
    if value.tzinfo is None:
      return value.isoformat(timespec="seconds")
    return value.astimezone(_LOCAL_TIMEZONE).isoformat(timespec="seconds")
  raise TypeError("Object of type %s is not JSON serializable" % type(value).__name__)


class AuthSettings(NamedTuple):
  """Authentication settings, swapped as one object on reload so a request never sees a mix of old and new."""

  api_key: str | None
  basic_auth: tuple | None
  trusted_networks: list
  allowed_hosts: list


class _BadRequest(Exception):
  """Raised by request-parsing helpers; do_GET/do_POST turn it into a JSON error response."""

  def __init__(self, status, message):
    super().__init__(message)
    self.status = status
    self.message = message


# Injected into the dashboard/admin/metrics HTML. The API key is never rendered
# into the page: the user enters it once in an in-page dialog, the browser keeps
# it in localStorage, and this shim adds it as X-API-Key to every fetch.
_AUTH_SHIM = """<script>
(function () {
  // SMA-NG API key handling for the dashboard, admin and metrics pages.
  // One in-page dialog at a time (never window.prompt: it blocks, stacks one
  // dialog per failed request, and browsers let users suppress it for good).
  var STORE = 'sma_api_key';
  var origFetch = window.fetch.bind(window);
  var asking = null;
  var dismissed = false;

  function load() {
    try { return localStorage.getItem(STORE) || sessionStorage.getItem(STORE) || ''; } catch (e) { return ''; }
  }
  function save(key) {
    try {
      if (key) { localStorage.setItem(STORE, key); } else { localStorage.removeItem(STORE); }
      sessionStorage.removeItem(STORE);
    } catch (e) { /* storage disabled: keep the key for this page only */ }
    window.SMA_API_KEY = key || '';
  }
  window.SMA_API_KEY = load();

  function el(tag, style, text) {
    var node = document.createElement(tag);
    if (style) { node.setAttribute('style', style); }
    if (text) { node.textContent = text; }
    return node;
  }
  function ready(fn) {
    if (document.body) { fn(); } else { document.addEventListener('DOMContentLoaded', fn); }
  }

  var banner = null;
  function showBanner() {
    ready(function () {
      if (banner) { return; }
      banner = el('button', 'position:fixed;right:16px;bottom:16px;z-index:2147483646;padding:8px 14px;' +
        'border-radius:8px;border:1px solid #f59e0b;background:#1f2937;color:#fbbf24;font:14px sans-serif;cursor:pointer',
        'API key required: enter key');
      banner.id = 'sma-api-key-banner';
      banner.type = 'button';
      banner.onclick = function () {
        dismissed = false;
        ask(false).then(function (key) { if (key) { window.location.reload(); } });
      };
      document.body.appendChild(banner);
    });
  }
  function hideBanner() {
    if (banner) { banner.remove(); banner = null; }
  }

  function showDialog(rejected, done) {
    ready(function () {
      hideBanner();
      var overlay = el('div', 'position:fixed;inset:0;z-index:2147483647;background:rgba(0,0,0,.6);' +
        'display:flex;align-items:center;justify-content:center;font:14px sans-serif');
      overlay.id = 'sma-api-key-dialog';
      var form = el('form', 'background:#111827;color:#e5e7eb;padding:20px;border-radius:10px;width:min(360px,90vw);' +
        'box-shadow:0 10px 30px rgba(0,0,0,.5)');
      var title = el('div', 'font-size:16px;font-weight:600;margin-bottom:8px', 'API key');
      var note = el('div', 'margin-bottom:12px;color:' + (rejected ? '#f87171' : '#9ca3af'),
        rejected ? 'That key was rejected. Enter the daemon.api-key from sma-ng.yml.'
                 : 'This SMA-NG daemon requires an API key (daemon.api-key in sma-ng.yml).');
      var input = el('input', 'width:100%;box-sizing:border-box;padding:8px;border-radius:6px;border:1px solid #374151;' +
        'background:#030712;color:#e5e7eb;margin-bottom:12px');
      input.type = 'password';
      input.name = 'api-key';
      input.autocomplete = 'current-password';
      input.setAttribute('aria-label', 'API key');
      var buttons = el('div', 'display:flex;gap:8px;justify-content:flex-end');
      var cancel = el('button', 'padding:6px 12px;border-radius:6px;border:1px solid #374151;background:transparent;' +
        'color:#e5e7eb;cursor:pointer', 'Cancel');
      cancel.type = 'button';
      var ok = el('button', 'padding:6px 12px;border-radius:6px;border:0;background:#2563eb;color:white;cursor:pointer',
        'Save');
      ok.type = 'submit';
      buttons.appendChild(cancel);
      buttons.appendChild(ok);
      form.appendChild(title);
      form.appendChild(note);
      form.appendChild(input);
      form.appendChild(buttons);
      overlay.appendChild(form);
      function finish(key) {
        overlay.remove();
        done(key);
      }
      form.onsubmit = function (event) {
        event.preventDefault();
        var key = input.value.trim();
        if (!key) { input.focus(); return; }
        save(key);
        finish(key);
      };
      cancel.onclick = function () {
        dismissed = true;
        showBanner();
        finish('');
      };
      overlay.addEventListener('keydown', function (event) {
        if (event.key === 'Escape') { cancel.onclick(); }
      });
      document.body.appendChild(overlay);
      input.focus();
    });
  }

  // Every request that fails while the dialog is open waits for the same answer.
  function ask(rejected) {
    if (!asking) {
      asking = new Promise(function (resolve) { showDialog(rejected, resolve); })
        .then(function (key) { asking = null; return key; });
    }
    return asking;
  }

  function withKey(input, init, key) {
    var headers = new Headers((init && init.headers) || (input instanceof Request ? input.headers : undefined));
    if (key) { headers.set('X-API-Key', key); } else { headers.delete('X-API-Key'); }
    return Object.assign({}, init || {}, { headers: headers });
  }

  window.fetch = function (input, init) {
    var used = window.SMA_API_KEY;
    return origFetch(input, withKey(input, init, used)).then(function (resp) {
      if (resp.status !== 401) { return resp; }
      // A key was entered while this request was in flight, or saved by another tab or page: retry with it
      // instead of asking again (and never wipe a key another page has just saved).
      var current = window.SMA_API_KEY;
      var stored = load();
      if (stored && stored !== used) { current = stored; }
      if (current && current !== used) {
        window.SMA_API_KEY = current;
        return origFetch(input, withKey(input, init, current));
      }
      if (dismissed) { return resp; }
      if (used) { save(''); }  // the stored key is wrong: forget it
      return ask(!!used).then(function (key) {
        return key ? origFetch(input, withKey(input, init, key)) : resp;
      });
    });
  };
})();
</script>"""


def _with_auth_shim(html):
  return html.replace("</head>", _AUTH_SHIM + "</head>", 1)


def _is_explicitly_local_db(job_db):
  return isinstance(job_db, SQLiteJobDatabase)


def _is_not_distributed(job_db):
  return getattr(job_db, "is_distributed", None) is False


class _NullWriter:
  def write(self, _data):
    return 0

  def flush(self):
    pass


# Queue priority for preview jobs submitted without one: a plan is quick and someone is waiting for it.
PREVIEW_PRIORITY = 100

_SKIP_MESSAGES = {
  SKIP_SAME_EXTENSION: "process-same-extensions is false and force-convert is false; file already matches output extension",
  SKIP_RECYCLE_BIN: "path is inside a configured recycle-bin directory",
  SKIP_RECENTLY_COMPLETED: "path was converted within job-dedupe-window-seconds; not queued again",
}


# Upper bound for GET /jobs `limit`.
MAX_JOBS_LIMIT = 500


def _public_job(job):
  """Shape a job row for API responses: always a kind, never the stored output."""
  job.setdefault("kind", job_kinds.DEFAULT_KIND)
  if not job.get("kind"):
    job["kind"] = job_kinds.DEFAULT_KIND
  for column in (*JOB_OUTPUT_COLUMNS, "ffmpeg_stderr"):
    job.pop(column, None)
  job.pop("claim_token", None)  # internal ownership state
  _add_size_change(job)
  return job


def _add_size_change(job):
  """Add size_delta_bytes (output minus input) and size_change (shrunk/grew/unchanged).

  Both are None until the job has a source and an output size, so failed,
  pending and non-convert jobs report no change rather than a guess.
  """
  src = job.get("input_size_bytes")
  dest = job.get("output_size_bytes")
  if src is None or dest is None:
    job["size_delta_bytes"] = None
    job["size_change"] = None
    return
  delta = int(dest) - int(src)
  job["size_delta_bytes"] = delta
  job["size_change"] = "shrunk" if delta < 0 else "grew" if delta > 0 else "unchanged"


class WebhookHandler(BaseHTTPRequestHandler):
  """HTTP request handler for webhook endpoints."""

  if TYPE_CHECKING:
    server: "DaemonServer"

  # Endpoints that don't require authentication (prefix-matched for /docs/*). HTML shells fetch their data from
  # authenticated APIs (/dashboard/metrics reads /api/metrics).
  PUBLIC_ENDPOINTS = ["/", "/dashboard", "/dashboard/metrics", "/admin", "/health", "/status", "/docs", "/favicon.png"]

  # Socket timeout (seconds) for each read or write on the connection. A client that sends nothing for this
  # long (idle, a stalled header or a stalled body) is dropped; a slow client that keeps sending is not.
  timeout = 30

  def log_message(self, format, *args):
    self.server.logger.debug("%s - %s" % (self.address_string(), format % args))

  def send_json_response(self, status_code, data):
    self.send_response(status_code)
    self.send_header("Content-Type", "application/json")
    self.end_headers()
    self.wfile.write(json.dumps(data, default=_json_default).encode("utf-8"))

  def send_html_response(self, status_code, html):
    self.send_response(status_code)
    self.send_header("Content-Type", "text/html; charset=utf-8")
    # HTML is rendered from disk on every request; tell browsers not to cache
    # so dashboard/admin/docs UI updates after a deploy show on next load.
    self.send_header("Cache-Control", "no-store, must-revalidate")
    self.end_headers()
    self.wfile.write(html.encode("utf-8"))

  def wants_html(self):
    """Check if client prefers HTML (browser) over JSON (API)."""
    accept = self.headers.get("Accept", "")
    return "text/html" in accept and "application/json" not in accept

  def check_auth(self):
    """
    Check if request is authenticated.
    Returns True if authenticated or no API key is configured.
    Returns False and sends 401 response if authentication fails.
    """
    auth = self._auth()
    api_key = auth.api_key
    basic_auth = auth.basic_auth  # (username, password) tuple or None

    if not api_key and not basic_auth:
      # No authentication configured: allow the request unless a browser was
      # steered here by another site (cross-site POST or DNS rebinding).
      return self._keyless_request_allowed()

    # Check X-API-Key header
    request_key = self.headers.get("X-API-Key")

    if self._client_is_trusted() and not request_key and not self.headers.get("Authorization"):
      # Trusted by network only: a browser on that network could be driven by a
      # hostile page, so state-changing requests must come from this origin.
      return self._keyless_request_allowed()

    # Also check Authorization header (Bearer token or Basic auth)
    if not request_key:
      auth_header = self.headers.get("Authorization", "")
      if auth_header.startswith("Bearer "):
        request_key = auth_header[7:]
      elif auth_header.startswith("Basic ") and basic_auth:
        import base64

        try:
          decoded = base64.b64decode(auth_header[6:]).decode("utf-8", errors="replace")
          colon = decoded.index(":")
          req_user = decoded[:colon]
          req_pass = decoded[colon + 1 :]
          user_ok = hmac.compare_digest(req_user.encode("utf-8"), basic_auth[0].encode("utf-8"))
          pass_ok = hmac.compare_digest(req_pass.encode("utf-8"), basic_auth[1].encode("utf-8"))
          if user_ok and pass_ok:
            return True
        except Exception:
          pass

    if api_key and request_key and hmac.compare_digest(request_key.encode("utf-8"), api_key.encode("utf-8")):
      return True

    # Authentication failed
    self.server.logger.warning("Unauthorized request from %s" % self.address_string())
    self.send_response(401)
    self.send_header("Content-Type", "application/json")
    self.send_header("WWW-Authenticate", "Bearer")
    self.end_headers()
    self.wfile.write(json.dumps({"error": "Unauthorized", "message": "Valid API key required"}).encode("utf-8"))
    return False

  def _auth(self):
    """Return this request's AuthSettings, read once from the server so a concurrent reload cannot mix them."""
    snapshot = self.__dict__.get("_auth_snapshot")
    if snapshot is None:
      snapshot = getattr(self.server, "auth", None)
      if not isinstance(snapshot, AuthSettings):
        # Servers built without a snapshot (tests, embedders): read the individual attributes.
        snapshot = AuthSettings(
          getattr(self.server, "api_key", None),
          getattr(self.server, "basic_auth", None),
          getattr(self.server, "trusted_networks", None),
          getattr(self.server, "allowed_hosts", None),
        )
      self._auth_snapshot = snapshot
    return snapshot

  def _client_is_trusted(self):
    """Return True when the client address lies inside ``daemon.trusted-networks``.

    Uses the TCP peer address only; forwarded-for headers are never consulted, so a
    reverse proxy inside a trusted network makes every client it forwards trusted.
    """
    networks = [n for n in (self._auth().trusted_networks or []) if isinstance(n, (ipaddress.IPv4Network, ipaddress.IPv6Network))]
    if not networks:
      return False
    try:
      raw = self.client_address[0].split("%", 1)[0]  # drop IPv6 zone id
      addr = ipaddress.ip_address(raw)
    except (ValueError, IndexError, AttributeError, TypeError):
      return False
    candidates = [addr]
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
      candidates.append(mapped)
    return any(c.version == n.version and c in n for c in candidates for n in networks)

  def _send_forbidden(self, message):
    self.send_response(403)
    self.send_header("Content-Type", "application/json")
    self.end_headers()
    self.wfile.write(json.dumps({"error": "Forbidden", "message": message}).encode("utf-8"))

  def _keyless_request_allowed(self):
    """Gate a request that carries no credentials but needs none (auth off or trusted network).

    Rejects with 403 a ``Host`` outside ``daemon.allowed-hosts`` (when that list is set) and a
    state-changing request that a browser sent on behalf of another site. Non-browser clients
    (curl, ``sma``, Sonarr/Radarr, triggers) send no ``Origin`` and pass.
    """
    auth = self._auth()
    hint = "" if not (auth.api_key or auth.basic_auth) else "; send the API key instead"
    if not self._host_allowed():
      self.server.logger.warning("%s from %s rejected: Host header not in daemon.allowed-hosts" % (self.command, self.address_string()))
      self._send_forbidden("Host not allowed%s" % hint)
      return False
    if self.command in ("GET", "HEAD", "OPTIONS") or self._same_origin_request():
      return True
    self.server.logger.warning("Cross-origin %s from %s rejected" % (self.command, self.address_string()))
    self._send_forbidden("Cross-origin request rejected%s" % hint)
    return False

  def _same_origin_request(self):
    """Return True unless a browser marked the request as coming from another site.

    ``Sec-Fetch-Site`` is set by the browser and cannot be forged by page script, so ``same-origin`` (or ``none``,
    typed by the user) is trusted even behind a proxy that rewrites ``Host``. Without it, ``Origin`` must name the
    ``Host``.
    """
    site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site in ("same-origin", "none"):
      return True
    if site == "cross-site":
      return False
    return self._origin_matches_host()

  def _host_allowed(self):
    """Return True when ``daemon.allowed-hosts`` is empty, or the ``Host`` header names an allowed host.

    IP literals and ``localhost`` are always allowed: DNS rebinding needs a host name the attacker controls. A request
    without ``Host`` (HTTP/1.0 clients) is allowed.
    """
    allowed = self._auth().allowed_hosts
    if not isinstance(allowed, (list, tuple)) or not allowed:
      return True
    host = (self.headers.get("Host") or "").strip().lower()
    if not host:
      return True
    if host.startswith("["):
      name = host[1 : host.find("]")] if "]" in host else host[1:]
    elif host.count(":") == 1:
      name = host.rsplit(":", 1)[0]
    else:
      name = host
    name = name.rstrip(".")
    try:
      ipaddress.ip_address(name.split("%", 1)[0])
      return True
    except ValueError:
      pass
    return name == "localhost" or name in allowed

  def _origin_matches_host(self):
    """Return True when the request has no ``Origin`` header (non-browser client) or it names this daemon's ``Host``.

    ``X-Forwarded-Host`` also counts: a reverse proxy that rewrites ``Host`` sets it, and a cross-site page cannot,
    because it is not a CORS-safelisted header and the daemon answers no CORS preflight.
    """
    origin = self.headers.get("Origin")
    if not origin:
      return True
    try:
      netloc = urlsplit(origin.strip()).netloc.lower()
    except ValueError:
      return False
    if not netloc:
      return False
    hosts = {(self.headers.get("Host") or "").strip().lower()}
    hosts.update(h.strip().lower() for h in (self.headers.get("X-Forwarded-Host") or "").split(","))
    return netloc in hosts

  def _is_authenticated(self):
    """Return True if the request carries valid credentials (or none are required). Sends no response."""
    auth = self._auth()
    if not auth.api_key and not auth.basic_auth:
      return self._host_allowed()
    if self._client_is_trusted() and self._host_allowed():
      return True
    if not self.headers.get("X-API-Key") and not self.headers.get("Authorization"):
      return False  # keyless probe (Docker HEALTHCHECK): minimal view, no Unauthorized warning
    saved = (self.send_response, self.send_header, self.end_headers, self.wfile)
    try:
      self.send_response = lambda *a, **k: None
      self.send_header = lambda *a, **k: None
      self.end_headers = lambda *a, **k: None
      self.wfile = _NullWriter()
      return self.check_auth()
    finally:
      self.send_response, self.send_header, self.end_headers, self.wfile = saved

  def _content_length(self):
    """Return the validated Content-Length (0 if absent); raise _BadRequest on bad or oversized values."""
    raw = self.headers.get("Content-Length", 0)
    try:
      length = int(raw)
    except (TypeError, ValueError):
      raise _BadRequest(400, "Invalid Content-Length header")
    if length < 0:
      raise _BadRequest(400, "Invalid Content-Length header")
    if length > MAX_REQUEST_BODY_BYTES:
      raise _BadRequest(413, "Request body too large (limit %d bytes)" % MAX_REQUEST_BODY_BYTES)
    return length

  @staticmethod
  def _query_int(query, name, default, minimum=0):
    """Parse an integer query parameter; raise _BadRequest(400) if invalid or below *minimum*."""
    raw = query.get(name, [default])[0]
    try:
      value = int(raw)
    except (TypeError, ValueError):
      raise _BadRequest(400, "Invalid '%s' parameter: must be an integer" % name)
    if minimum is not None and value < minimum:
      raise _BadRequest(400, "Invalid '%s' parameter: must be >= %d" % (name, minimum))
    return value

  def _read_body_text(self):
    """Read the request body as stripped UTF-8 text; raise _BadRequest(400) when it is not valid UTF-8."""
    raw = self.rfile.read(self._content_length())
    try:
      return raw.decode("utf-8").strip()
    except UnicodeDecodeError:
      raise _BadRequest(400, "Request body is not valid UTF-8")

  def _guarded(self, func):
    try:
      func(self)
    except _BadRequest as exc:
      self.send_json_response(exc.status, {"error": exc.message})

  def is_public_endpoint(self, path):
    """Check if the endpoint is public (doesn't require auth)."""
    return path in self.PUBLIC_ENDPOINTS or path.startswith("/docs/")

  def _read_json_paths(self):
    """Read a JSON body of the form {"paths": [...]} and return the list.

    Returns the paths list on success.  On parse failure, sends a 400
    response and returns None — callers must check for None and return.
    """
    content_length = self._content_length()
    body = self.rfile.read(content_length) if content_length else b"{}"
    try:
      data = json.loads(body)
      if not isinstance(data, dict):
        raise ValueError("body must be a JSON object")
      paths = data.get("paths", [])
      if not isinstance(paths, list):
        raise ValueError("paths must be a list")
      if not all(isinstance(p, str) for p in paths):
        raise ValueError("paths must be a list of strings")
      return paths
    except (json.JSONDecodeError, ValueError) as e:
      self.send_json_response(400, {"error": str(e)})
      return None

  # ------------------------------------------------------------------
  # GET route handlers
  # ------------------------------------------------------------------

  def _get_health(self):
    if not self._is_authenticated():
      # Unauthenticated callers get a minimal liveness view only: no node id,
      # job ids or media paths (those live in the active/waiting lists).
      now = _local_now()
      self.send_json_response(
        200,
        {
          "status": "ok",
          "version": self.server.version,
          "uptime_seconds": int((now - self.server.started_at).total_seconds()),
          "jobs": self.server.job_db.get_stats(),
        },
      )
      return
    lock_status = self.server.config_lock_manager.get_status()
    stats = self.server.job_db.get_stats()
    now = _local_now()
    uptime = int((now - self.server.started_at).total_seconds())
    hw_caps = getattr(self.server, "hw_capabilities", None)
    if not isinstance(hw_caps, dict):
      hw_caps = {}
    fallback_summary_fn = getattr(self.server, "fallback_summary", None)
    fallback = fallback_summary_fn() if callable(fallback_summary_fn) else []
    if not isinstance(fallback, list):
      fallback = []
    payload = {
      "status": "ok",
      "node": self.server.node_id,
      "version": self.server.version,
      "commit": self.server.commit,
      "started_at": self.server.started_at,
      "uptime_seconds": uptime,
      "workers": self.server.worker_count,
      "jobs": stats,
      "active": lock_status["active"],
      "waiting": lock_status["waiting"],
      # New top-level fields (additive — consumers MUST ignore unknown keys
      # per docs/daemon.md). Operators query these for GPU health and
      # per-tier fallback counters without grepping logs.
      "gpu_status": hw_caps.get("gpu_status", "unknown"),
      "selected_backend": hw_caps.get("selected_backend", "software"),
      "capabilities": hw_caps.get("capabilities", {}) if isinstance(hw_caps.get("capabilities"), dict) else {},
      "fallback": fallback,
    }
    self.send_json_response(200, payload)

  def _get_status(self):
    if not self._is_authenticated():
      # Unauthenticated callers get a minimal liveness view only: no node ids,
      # hosts, or job paths.
      stats = self.server.job_db.get_stats()
      self.send_json_response(200, {"status": "ok", "version": self.server.version, "jobs": stats})
      return
    nodes = self.server.job_db.get_cluster_nodes()
    display_host = None
    try:
      display_host = self.connection.getsockname()[0]
    except Exception:
      display_host = None

    if display_host:
      normalized_nodes = []
      for node in nodes:
        normalized = dict(node)
        if normalized.get("host") in {"0.0.0.0", "::", ""}:
          normalized["host"] = display_host
        normalized_nodes.append(normalized)
      nodes = normalized_nodes

    stats = self.server.job_db.get_stats()
    # Top-level version/commit describe the local node answering this request;
    # per-node build info for other cluster members is carried in each
    # `cluster[]` entry via the heartbeat.
    self.send_json_response(
      200,
      {"version": self.server.version, "commit": self.server.commit, "cluster": nodes, "jobs": stats},
    )

  def _get_jobs(self, query):
    status = query.get("status", [None])[0]
    config = query.get("config", [None])[0]
    search = query.get("search", [None])[0]
    # `library` is a UX alias for `profile` — every entry under
    # `daemon.routing[]` carries exactly one `profile`, so an operator
    # who thinks of their content shelves as "the 4K library" can pass
    # ?library=hq with the same effect as ?profile=hq.
    profile = query.get("profile", [None])[0] or query.get("library", [None])[0]
    sort = query.get("sort", [None])[0]
    limit = self._query_int(query, "limit", 100)
    offset = self._query_int(query, "offset", 0)
    if search:
      offset = 0
      limit = max(limit, 200)
    limit = min(limit, MAX_JOBS_LIMIT)
    jobs = self.server.job_db.get_jobs(
      status=status,
      config=config,
      path=search,
      profile=profile,
      sort=sort,
      limit=limit,
      offset=offset,
    )
    for job in jobs:
      _public_job(job)
      if job.get("config"):
        job["log_name"] = os.path.splitext(os.path.basename(job["config"]))[0]
    self.send_json_response(200, {"jobs": jobs, "count": len(jobs), "limit": limit, "offset": offset})

  def _get_job(self, path):
    try:
      job_id = int(path.split("/")[-1])
      job = self.server.job_db.get_job(job_id)
      if job:
        _public_job(job)
        if job.get("status") == STATUS_RUNNING:
          job["progress"] = self.server._job_progress.get(job_id)
        self.send_json_response(200, job)
      else:
        self.send_json_response(404, {"error": "Job not found"})
    except ValueError:
      self.send_json_response(400, {"error": "Invalid job ID"})

  def _get_job_ffmpeg_stderr(self, path):
    """Return the stored ffmpeg stderr blob for a job as plain text.

    Path: /jobs/<id>/ffmpeg-stderr. 404 if the job doesn't exist or has
    no stored stderr; the daemon worker ingests sidecars on failure, so
    a successful or in-progress job will normally return 404.
    """
    parts = path.strip("/").split("/")
    # Expect ["jobs", "<id>", "ffmpeg-stderr"]
    if len(parts) != 3 or parts[0] != "jobs" or parts[2] != "ffmpeg-stderr":
      self.send_json_response(404, {"error": "Not found"})
      return
    try:
      job_id = int(parts[1])
    except ValueError:
      self.send_json_response(400, {"error": "Invalid job ID"})
      return
    job = self.server.job_db.get_job(job_id)
    if not job:
      self.send_json_response(404, {"error": "Job not found"})
      return
    stderr = job.get("ffmpeg_stderr")
    if not stderr:
      self.send_json_response(404, {"error": "No ffmpeg stderr stored for this job", "job_id": job_id})
      return
    body = stderr.encode("utf-8")
    self.send_response(200)
    self.send_header("Content-Type", "text/plain; charset=utf-8")
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def _get_job_output(self, path, query):
    """Return a job's captured tool output from a byte offset, as plain text.

    Path: /jobs/<id>/output?offset=N. Offsets count bytes of the job's whole
    output stream; the daemon keeps only the newest 1 MiB, so an offset older
    than X-Output-Dropped starts at the oldest byte still stored. Poll with
    the returned X-Next-Offset to follow a running job.
    """
    parts = path.strip("/").split("/")
    if len(parts) != 3 or parts[0] != "jobs" or parts[2] != "output":
      self.send_json_response(404, {"error": "Not found"})
      return
    try:
      job_id = int(parts[1])
    except ValueError:
      self.send_json_response(400, {"error": "Invalid job ID"})
      return
    try:
      offset = int(query.get("offset", ["0"])[0])
    except ValueError:
      offset = -1
    if offset < 0:
      self.send_json_response(400, {"error": "offset must be a non-negative integer"})
      return
    stored = self.server.job_db.get_job_output_since(job_id, offset)
    if stored is None:
      self.send_json_response(404, {"error": "Job not found"})
      return
    text, start, dropped = stored
    data = text.encode("utf-8")
    body = data[max(offset - start, 0) :]
    self.send_response(200)
    self.send_header("Content-Type", "text/plain; charset=utf-8")
    self.send_header("Content-Length", str(len(body)))
    self.send_header("X-Next-Offset", str(start + len(data)))
    self.send_header("X-Output-Dropped", str(dropped))
    self.end_headers()
    self.wfile.write(body)

  def _get_paths(self):
    """Path roots this daemon serves, so clients can reject paths it cannot see."""
    pcm = self.server.path_config_manager
    roots = set()
    getter = getattr(pcm, "routing_match_paths", None)
    if callable(getter):
      roots.update(p for p in getter() if isinstance(p, str))
    for entries, key in ((getattr(pcm, "scan_paths", None), "path"), (getattr(pcm, "audit_paths", None), "path"), (getattr(pcm, "path_rewrites", None), "from")):
      for entry in entries or []:
        value = entry.get(key) if isinstance(entry, dict) else None
        if isinstance(value, str) and value:
          roots.add(value)
    cleaned = sorted({r.rstrip("/") or "/" for r in roots if r.startswith("/")})
    self.send_json_response(200, {"roots": cleaned})

  def _get_browse(self, query):
    """List directories and media files under a path, constrained to configured roots."""
    path = query.get("path", [""])[0].strip()
    limit = min(max(self._query_int(query, "limit", BROWSE_DEFAULT_LIMIT, minimum=1), 1), BROWSE_MAX_LIMIT)
    offset = self._query_int(query, "offset", 0)
    pcm = self.server.path_config_manager

    # Sources of valid roots: routing-rule match paths and scan-path entries.
    # A real root allows its whole subtree. Ancestors of a root may only be
    # listed as exact paths (to navigate down), and then only the children on
    # the way to a root are shown.
    base_roots = list(pcm.routing_match_paths())
    base_roots.extend(sp["path"] for sp in pcm.scan_paths if sp.get("path"))

    roots = {os.path.realpath(r) for r in base_roots}
    ancestors = set()
    for root in roots:
      parent = os.path.dirname(root)
      while parent != root:
        ancestors.add(parent)
        root, parent = parent, os.path.dirname(parent)

    def in_root(check_path):
      return any(check_path == r or check_path.startswith(r.rstrip(os.sep) + os.sep) for r in roots)

    def toward_root(check_path):
      """True if check_path is a root, inside one, or an ancestor leading to one."""
      return in_root(check_path) or any(r.startswith(check_path.rstrip(os.sep) + os.sep) for r in roots)

    if not path:
      # Return the top-level configured path prefixes as starting points
      dirs = sorted({os.path.normpath(r) for r in base_roots if os.path.isdir(r)})
      return self.send_json_response(200, {"dirs": dirs, "files": []})

    path = os.path.realpath(path)

    if not (in_root(path) or path in ancestors):
      return self.send_json_response(403, {"error": "Path is outside configured media roots"})

    if not os.path.isdir(path):
      return self.send_json_response(404, {"error": "Directory not found"})

    try:
      dirs, files = [], []
      with os.scandir(path) as it:
        for entry in sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower())):
          if entry.name.startswith("."):
            continue
          if entry.is_dir(follow_symlinks=False):
            child = os.path.join(path, entry.name)
            if in_root(path) or toward_root(os.path.realpath(child)):
              dirs.append(child)
          elif in_root(path) and entry.is_file(follow_symlinks=False):
            ext = os.path.splitext(entry.name)[1].lower()
            if ext in pcm.media_extensions:
              files.append(os.path.join(path, entry.name))
      # Page the (dirs first, then files) listing so a huge directory cannot produce an unbounded response.
      total = len(dirs) + len(files)
      page_dirs = dirs[offset : offset + limit]
      file_start = max(offset - len(dirs), 0)
      page_files = files[file_start : file_start + (limit - len(page_dirs))] if len(page_dirs) < limit else []
      self.send_json_response(
        200,
        {"dirs": page_dirs, "files": page_files, "total": total, "offset": offset, "limit": limit, "has_more": offset + len(page_dirs) + len(page_files) < total},
      )
    except PermissionError:
      self.send_json_response(403, {"error": "Permission denied"})

  def _get_configs(self):
    """Admin endpoint surfacing daemon-side routing + per-config status.

    Under the four-bucket schema there is exactly one config file per
    daemon. The dashboard receives the loaded config's status (active /
    pending jobs, log file) once, plus the full ``daemon.routing`` rule
    list with each rule's match / profile / services fields.
    """
    pcm = self.server.path_config_manager
    default_config = pcm.default_config
    self.send_json_response(
      200,
      {
        "default_config": default_config,
        "default_args": pcm.default_args,
        "default_log": self.server.config_log_manager.get_log_file(default_config),
        "default_log_name": os.path.splitext(os.path.basename(default_config))[0],
        "default_active_jobs": self.server.config_lock_manager.get_active_jobs(default_config),
        "default_pending_jobs": self.server.job_db.pending_count_for_config(default_config),
        "routing": pcm.routing_rules_admin(),
        "logs_directory": self.server.config_log_manager.logs_dir,
      },
    )

  def _get_logs(self):
    """List all known log files with metadata."""
    log_files = self.server.config_log_manager.get_all_log_files()
    result = []
    for entry in log_files:
      info = {"name": entry["name"], "file": entry["path"]}
      try:
        st = os.stat(entry["path"])
        info["size"] = st.st_size
        info["mtime"] = datetime.fromtimestamp(st.st_mtime, tz=_LOCAL_TIMEZONE).isoformat(timespec="seconds")
      except OSError:
        info["size"] = 0
        info["mtime"] = None
      result.append(info)
    self.send_json_response(200, result)

  def _get_log_content(self, path, query):
    """Fetch log content for a specific log file.

    URL patterns:
      GET /logs/<logname>           — last N lines, with optional filters
      GET /logs/<logname>/tail      — lines after byte offset (for polling)

    Query params:
      job_id=<int>    filter to this job only
      level=INFO|...  minimum level filter (ERROR > WARNING > INFO > DEBUG)
      lines=<n>       last N lines (default 500, max 2000; ignored if offset given)
      offset=<bytes>  return content starting at this byte offset
    """
    _LEVEL_ORDER = {"DEBUG": 0, "INFO": 1, "WARNING": 2, "ERROR": 3, "CRITICAL": 4}

    # Parse the logname from path, handling /logs/<name> and /logs/<name>/tail
    # path starts with "/logs/"
    remainder = path[len("/logs/") :]
    is_tail = remainder.endswith("/tail")
    if is_tail:
      remainder = remainder[: -len("/tail")]
    logname = remainder.strip("/")

    # Validate against whitelist — prevent path traversal
    known = {e["name"]: e["path"] for e in self.server.config_log_manager.get_all_log_files()}
    if not logname or logname not in known:
      self.send_json_response(404, {"error": "Log not found"})
      return

    logs_dir = os.path.realpath(self.server.config_log_manager.logs_dir)
    log_path = os.path.realpath(known[logname])
    if not log_path.startswith(logs_dir + os.sep):
      self.send_json_response(404, {"error": "Log not found"})
      return

    # Parse query params
    job_id_filter = query.get("job_id", [None])[0]
    level_filter = (query.get("level", [None])[0] or "").upper() or None
    lines_param = self._query_int(query, "lines", 500)
    lines_param = min(lines_param, 2000)
    offset_param = query.get("offset", [None])[0]
    if offset_param is not None:
      try:
        offset_param = int(offset_param)
      except ValueError:
        raise _BadRequest(400, "Invalid 'offset' parameter")

    next_offset = None
    # Get current file size for tail polling
    try:
      file_size = os.path.getsize(log_path)
    except OSError:
      self.send_json_response(200, {"entries": [], "file_size": 0})
      return

    if is_tail:
      if offset_param is None:
        self.send_json_response(400, {"error": "offset param required for /tail"})
        return
      # Handle log rotation: if offset > file_size, reset to 0
      if offset_param > file_size:
        offset_param = 0
      raw_lines, next_offset = self._read_capped(log_path, offset_param, LOG_POLL_MAX_BYTES, logs_dir)
    elif offset_param is not None:
      raw_lines, next_offset = self._read_capped(log_path, offset_param, LOG_POLL_MAX_BYTES, logs_dir)
    elif job_id_filter is not None:
      raw_lines = self._iter_job_lines(log_path, job_id_filter)
    else:
      raw_lines = self._tail_lines(log_path, lines_param)

    # Bound memory: with a job_id the whole file set is streamed, keep only the newest N matches
    entries = deque(maxlen=lines_param) if job_id_filter is not None and not is_tail and offset_param is None else []
    for line in raw_lines:
      line = line.strip()
      if not line:
        continue
      try:
        entry = json.loads(line)
      except (ValueError, KeyError):
        continue
      # Apply job_id filter
      if job_id_filter is not None and str(entry.get("job_id", "")) != str(job_id_filter):
        continue
      # Apply level filter
      if level_filter:
        entry_level = (entry.get("level") or "").upper()
        if _LEVEL_ORDER.get(entry_level, 0) < _LEVEL_ORDER.get(level_filter, 0):
          continue
      entries.append(entry)

    payload = {"entries": list(entries), "file_size": file_size}
    if next_offset is not None:
      # Where to resume: equals file_size unless the per-poll byte cap cut the read short.
      payload["next_offset"] = next_offset
    self.send_json_response(200, payload)

  @staticmethod
  def _iter_job_lines(log_path, job_id):
    """Yield raw lines mentioning job_id from the rotated backups (oldest first) then the live file.

    Streams line by line; the work is bounded by RotatingFileHandler limits (LOG_BACKUP_COUNT + 1 files of at most
    LOG_MAX_BYTES). A cheap substring test skips most JSON parsing.
    """
    needle = str(job_id)
    paths = [f"{log_path}.{i}" for i in range(LOG_BACKUP_COUNT, 0, -1)] + [log_path]
    for candidate in paths:
      if candidate != log_path and not os.path.isfile(candidate):
        continue
      try:
        with open(candidate, "r", encoding="utf-8", errors="replace") as f:
          for line in f:
            if needle in line:
              yield line
      except OSError:
        continue

  @staticmethod
  def _tail_lines(filepath, n):
    """Read last n lines from a file without loading the whole file."""
    try:
      with open(filepath, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        if size == 0:
          return []
        block = min(size, max(n * 250, 65536))
        f.seek(-block, 2)
        data = f.read()
    except OSError:
      return []
    return data.decode("utf-8", errors="replace").splitlines()[-n:]

  @staticmethod
  def _read_capped(filepath, offset, max_bytes, root):
    """Read lines from byte *offset*, at most *max_bytes* bytes.

    The resolved path must lie inside *root*, else nothing is read (defence in depth for the
    log whitelist in ``_get_log_content``).

    Returns ``(lines, next_offset)``. When the cap cuts the read short, the cut is moved back to the last newline
    so no line is split, and ``next_offset`` is where the next poll must resume.
    """
    resolved = os.path.realpath(filepath)
    real_root = os.path.realpath(root)
    if not resolved.startswith(real_root.rstrip(os.sep) + os.sep):
      return [], offset
    try:
      with open(resolved, "rb") as f:
        f.seek(offset)
        data = f.read(max_bytes + 1)
    except OSError:
      return [], offset
    if len(data) > max_bytes:
      data = data[:max_bytes]
      cut = data.rfind(b"\n")
      if cut >= 0:
        data = data[: cut + 1]
    return data.decode("utf-8", errors="replace").splitlines(), offset + len(data)

  @staticmethod
  def _read_from_offset(filepath, offset):
    """Read lines from a file starting at byte offset (capped at LOG_POLL_MAX_BYTES)."""
    return WebhookHandler._read_capped(filepath, offset, LOG_POLL_MAX_BYTES, os.path.dirname(os.path.realpath(filepath)))[0]

  def _get_scan(self, query):
    # Filter a list of paths to those not yet recorded as scanned.
    # Usage: GET /scan?path=/a/b.mkv&path=/c/d.mkv
    # For large path lists use POST /scan/filter instead.
    paths = query.get("path", [])
    unscanned = self.server.job_db.filter_unscanned(paths)
    self.send_json_response(200, {"unscanned": unscanned, "total": len(paths), "already_scanned": len(paths) - len(unscanned)})

  def _get_cluster_logs(self, _path, query):
    """Return cluster log entries from the database.

    Query params:
      node_id=<str>   filter to a specific node (optional)
      level=<str>     filter to a specific log level (optional)
      limit=<int>     max entries to return (default 100, max 500)
      offset=<int>    pagination offset (default 0)
    """
    if _is_not_distributed(self.server.job_db):
      self.send_json_response(503, {"error": "Cluster logs are only available in distributed (PostgreSQL) mode"})
      return

    node_id = query.get("node_id", [None])[0] or None
    level = query.get("level", [None])[0] or None
    limit = min(self._query_int(query, "limit", 100), 500)
    offset = self._query_int(query, "offset", 0)

    logs = self.server.job_db.get_logs(node_id=node_id, level=level, limit=limit, offset=offset)

    serialized = []
    for entry in logs:
      row = dict(entry)
      ts = row.get("timestamp")
      if ts is not None and hasattr(ts, "isoformat"):
        row["timestamp"] = ts.isoformat()
      serialized.append(row)

    self.send_json_response(200, {"logs": serialized, "total": len(serialized)})

  def _get_admin_config(self, _path, _query):
    """Return the cluster-wide base config from the database."""
    if _is_not_distributed(self.server.job_db):
      self.send_json_response(503, {"error": "Cluster config is only available in distributed (PostgreSQL) mode"})
      return
    raw = self.server.job_db.get_cluster_config()
    self.send_json_response(200, {"config": raw or {}})

  def _post_admin_config(self, _path, _query):
    """Store a cluster-wide base config into the database (secrets are stripped)."""
    if _is_not_distributed(self.server.job_db):
      self.send_json_response(503, {"error": "Cluster config is only available in distributed (PostgreSQL) mode"})
      return
    actor = self.headers.get("X-Actor", "admin-ui")
    content_length = self._content_length()
    try:
      body = json.loads(self.rfile.read(content_length) if content_length else b"{}")
    except (json.JSONDecodeError, ValueError):
      self.send_json_response(400, {"error": "Invalid JSON body"})
      return
    if not isinstance(body, dict):
      self.send_json_response(400, {"error": "Body must be a JSON object"})
      return
    config_dict = body.get("config", body)
    if not isinstance(config_dict, dict):
      self.send_json_response(400, {"error": "'config' must be a JSON object"})
      return
    clean = _strip_secrets(config_dict)
    self.server.job_db.set_cluster_config(clean, updated_by=actor)
    self.send_json_response(200, {"status": "saved"})

  def do_HEAD(self):
    """Respond to HEAD requests (used by browsers and health-check tools)."""
    self.send_response(200)
    self.send_header("Content-Type", "application/json")
    self.end_headers()

  def _get_root(self, _path, _query):
    self.send_response(301)
    self.send_header("Location", "/dashboard")
    self.end_headers()

  def _get_dashboard(self, _path, _query):
    self.send_html_response(200, _with_auth_shim(_load_dashboard_html()))

  def _get_admin(self, _path, _query):
    self.send_html_response(200, _with_auth_shim(_load_admin_html()))

  def _get_docs(self, path, _query):
    # Resolve slug: /docs → index, /docs/daemon → daemon
    # Sanitise to word chars and hyphens only to prevent path traversal
    raw_slug = path[len("/docs") :].lstrip("/") or "index"
    slug = _re.sub(r"[^\w\-]", "", raw_slug) or "index"
    if slug in GENERATED_SLUGS:
      self.send_html_response(200, _load_docs_template(slug, version=self.server.version) % _render_markdown_to_html(generated_doc_markdown(slug)))
      return
    md_file = doc_file_for_slug(slug)
    if not os.path.abspath(md_file).startswith(os.path.abspath(SCRIPT_DIR) + os.sep):
      self.send_json_response(404, {"error": "Not found"})
      return
    try:
      md_content = _read_text_cached(md_file)
      self.send_html_response(200, _load_docs_template(slug, version=self.server.version) % _render_markdown_to_html(md_content))
    except FileNotFoundError:
      self.send_html_response(404, "<h1>Page not found</h1>")

  def _get_stats(self, _path, _query):
    self.send_json_response(200, self.server.job_db.get_stats())

  def _get_metrics_api(self, _path, query):
    if _is_not_distributed(self.server.job_db):
      self.send_json_response(
        503,
        {
          "available": False,
          "reason": "Cluster metrics are only available in distributed (PostgreSQL) mode. Set daemon.db_url in sma-ng.yml to enable.",
          "docs_url": "/docs/daemon",
        },
      )
      return
    window = query.get("window", ["24h"])[0]
    if window not in {"24h", "7d", "30d", "all"}:
      window = "24h"
    self.send_json_response(200, self.server.job_db.get_metrics(window=window))

  def _get_metrics_page(self, _path, _query):
    self.send_html_response(200, _with_auth_shim(_load_metrics_html()))

  def _get_metrics_prom(self, _path, _query):
    """Prometheus text exposition. Industry-convention path; the HTML
    dashboard previously served here moved to ``/dashboard/metrics``."""
    body = metrics_prom.render_exposition()
    self.send_response(200)
    self.send_header("Content-Type", metrics_prom.PROM_CONTENT_TYPE)
    self.end_headers()
    self.wfile.write(body)

  def _get_favicon(self, _path, _query):
    favicon = os.path.join(SCRIPT_DIR, "logo.png")
    try:
      with open(favicon, "rb") as f:
        data = f.read()
      self.send_response(200)
      self.send_header("Content-Type", "image/png")
      self.send_header("Content-Length", str(len(data)))
      self.send_header("Cache-Control", "public, max-age=86400")
      self.end_headers()
      self.wfile.write(data)
    except FileNotFoundError:
      self.send_json_response(404, {"error": "favicon not found"})

  def do_GET(self):
    self._guarded(dispatch_get)

  # ------------------------------------------------------------------
  # POST route handlers
  # ------------------------------------------------------------------

  def _post_cleanup(self, query):
    # No default: an on-demand prune must name its age, so it can never delete history by accident.
    if "days" not in query:
      raise _BadRequest(400, "Missing 'days' parameter: POST /cleanup?days=N deletes finished jobs older than N days")
    days = self._query_int(query, "days", None)
    # Never prune a finished job that still blocks re-queueing its path.
    protect = self.server.path_config_manager.job_dedupe_window_seconds
    deleted = self.server.job_db.cleanup_old_jobs(days, protect_seconds=protect)
    self.send_json_response(200, {"deleted": deleted, "days": days})

  def _post_stats_archive(self):
    """POST /stats/archive: add a baseline to the lifetime job totals.

    Body: {"completed": N, "failed": M, "cancelled": K}, each optional, non-negative integers.
    """
    content_length = self._content_length()
    try:
      body = json.loads(self.rfile.read(content_length) if content_length else b"")
    except (json.JSONDecodeError, ValueError):
      self.send_json_response(400, {"error": "Invalid JSON body"})
      return
    try:
      counts = validate_archive_counts(body)
    except ValueError as exc:
      self.send_json_response(400, {"error": str(exc)})
      return
    added = self.server.job_db.add_archived_counts(counts)
    self.send_json_response(200, {"added": added, "stats": self.server.job_db.get_stats()})

  def _parse_job_id(self, path, segment=-2):
    """Extract an integer job ID from a URL path segment.

    Returns the job ID on success, or sends a 400 response and returns None.
    segment=-2 extracts the ID from /jobs/<id>/action; segment=-1 from /jobs/<id>.
    """
    try:
      return int(path.split("/")[segment])
    except (ValueError, IndexError):
      self.send_json_response(400, {"error": "Invalid job ID"})
      return None

  def _post_admin_delete_failed(self):
    deleted = self.server.job_db.delete_failed_jobs()
    self.send_json_response(200, {"deleted": deleted})

  def _post_admin_delete_offline_nodes(self):
    deleted = self.server.job_db.delete_offline_nodes()
    self.send_json_response(200, {"deleted": deleted})

  def _post_admin_delete_all_jobs(self):
    # Cancel running jobs first, as bulk delete does, so their conversions stop
    # now instead of running on until the watchdog notices the missing row.
    for job in self.server.job_db.get_running_jobs() or []:
      try:
        self.server.cancel_job(job["id"])
      except Exception as e:
        self.server.logger.error("Delete all jobs: failed to cancel running job %s before delete: %s" % (job.get("id"), type(e).__name__))
    deleted = self.server.job_db.delete_all_jobs()
    self.send_json_response(200, {"deleted": deleted})

  def _post_admin_node_action(self, path):
    """Handle POST /admin/nodes/<node_id>/<action>.

    Supported actions: approve, reject, restart, shutdown, delete
    """
    parts = path.strip("/").split("/")
    if len(parts) != 4 or parts[0] != "admin" or parts[1] != "nodes":
      self.send_json_response(404, {"error": "Not found"})
      return

    node_id = unquote(parts[2])
    action = parts[3]
    actor = self.headers.get("X-Actor", "admin-ui")

    if action in {"approve", "reject"}:
      content_length = self._content_length()
      note = None
      if content_length:
        try:
          body = json.loads(self.rfile.read(content_length))
        except (json.JSONDecodeError, ValueError):
          self.send_json_response(400, {"error": "Invalid JSON body"})
          return
        if not isinstance(body, dict):
          self.send_json_response(400, {"error": "Body must be a JSON object"})
          return
        note = body.get("note")
        if note is not None and not isinstance(note, str):
          self.send_json_response(400, {"error": "'note' must be a string"})
          return

      updated = self.server.job_db.set_node_approval(
        node_id=node_id,
        approved=(action == "approve"),
        actor=actor,
        note=note,
      )
      if not updated:
        self.send_json_response(404, {"error": "Node not found", "node": node_id})
        return

      self.send_json_response(
        200,
        {
          "status": "approved" if action == "approve" else "rejected",
          "node": updated,
        },
      )
      return

    if action == "push-config":
      from resources.yamlconfig import load as _yaml_load

      cfg_file = self.server.path_config_manager._config_file
      if not cfg_file:
        self.send_json_response(503, {"error": "No config file loaded on this node"})
        return
      data = _yaml_load(cfg_file) or {}
      clean = _strip_secrets(data)
      self.server.job_db.set_cluster_config(clean, updated_by=actor)
      self.send_json_response(200, {"status": "pushed", "node": node_id})
      return

    if action in {"restart", "shutdown", "drain", "pause", "resume"}:
      targeted = self.server.job_db.send_node_command(node_id, action, requested_by=actor)
      if not targeted:
        self.send_json_response(404, {"error": "Node not found", "node": node_id})
        return
      self.send_json_response(202, {"status": f"{action}_requested", "nodes": targeted})
      return

    if action == "delete":
      deleted = self.server.job_db.delete_node(node_id)
      if not deleted:
        self.send_json_response(404, {"error": "Node not found", "node": node_id})
        return
      self.send_json_response(200, {"deleted": True, "node": node_id})
      return

    self.send_json_response(404, {"error": "Unknown node action"})

  def _post_jobs_requeue_bulk(self, query):
    config = query.get("config", [None])[0]
    count = self.server.job_db.requeue_failed_jobs(config=config)
    if count > 0:
      self.server.notify_workers()
    self.send_json_response(200, {"requeued": count})

  _BULK_ACTIONS = ("requeue", "cancel", "delete")

  def _post_jobs_bulk(self):
    """Apply *action* to every job id listed in the request body.

    Body schema::

        {"action": "requeue|cancel|delete", "ids": [1, 2, 3]}

    Returns a per-id breakdown so the UI can flag partial failures
    (e.g. attempting to cancel a completed job)::

        {"action": "...", "succeeded": [...], "skipped": [...], "not_found": [...]}
    """
    content_length = self._content_length()
    try:
      body = json.loads(self.rfile.read(content_length) if content_length else b"{}")
    except (json.JSONDecodeError, ValueError):
      self.send_json_response(400, {"error": "Invalid JSON body"})
      return
    action = body.get("action") if isinstance(body, dict) else None
    raw_ids = body.get("ids") if isinstance(body, dict) else None
    if action not in self._BULK_ACTIONS:
      self.send_json_response(400, {"error": "action must be one of %s" % ", ".join(self._BULK_ACTIONS)})
      return
    if not isinstance(raw_ids, list) or not raw_ids:
      self.send_json_response(400, {"error": "ids must be a non-empty list of integers"})
      return
    try:
      ids = [int(j) for j in raw_ids]
    except (TypeError, ValueError):
      self.send_json_response(400, {"error": "ids must be integers"})
      return

    # One query for every id instead of a read per id.
    statuses = self.server.job_db.get_job_statuses(ids)

    if action == "delete":
      # Cancel any running subprocesses first so we don't orphan ffmpeg
      # children when their job rows disappear.
      for jid in ids:
        current = statuses.get(jid)
        if current and current.get("status") == "running":
          try:
            self.server.cancel_job(jid)
          except Exception:
            self.server.logger.exception("Bulk delete: failed to cancel running job %d before delete" % jid)
      deleted = self.server.job_db.delete_jobs(ids)
      not_found = [j for j in ids if j not in deleted]
      self.server.logger.info("Bulk delete: %d/%d jobs deleted" % (len(deleted), len(ids)))
      self.send_json_response(200, {"action": action, "succeeded": deleted, "skipped": [], "not_found": not_found})
      return

    found = [j for j in dict.fromkeys(ids) if j in statuses]
    not_found = [j for j in ids if j not in statuses]
    if action == "requeue":
      done = set(self.server.job_db.requeue_jobs(found))
      reason = "not_failed"
    else:  # cancel
      done = set(self.server.cancel_jobs(found))
      reason = "not_cancellable"
    succeeded = [j for j in found if j in done]
    skipped = [{"id": j, "reason": reason, "status": statuses[j].get("status")} for j in found if j not in done]

    if action == "requeue" and succeeded:
      self.server.notify_workers()
    self.server.logger.info("Bulk %s: %d succeeded, %d skipped, %d not found" % (action, len(succeeded), len(skipped), len(not_found)))
    self.send_json_response(200, {"action": action, "succeeded": succeeded, "skipped": skipped, "not_found": not_found})

  def _post_job_requeue(self, path):
    job_id = self._parse_job_id(path)
    if job_id is None:
      return
    requeued = self.server.job_db.requeue_job(job_id)
    if requeued:
      self.server.notify_workers()
      self.send_json_response(200, {"requeued": True, "job_id": job_id})
    else:
      job = self.server.job_db.get_job(job_id)
      if job is None:
        self.send_json_response(404, {"error": "Job not found"})
      else:
        self.send_json_response(409, {"error": "Job cannot be requeued", "status": job["status"], "note": "Only failed jobs can be requeued"})

  def _post_job_cancel(self, path):
    job_id = self._parse_job_id(path)
    if job_id is None:
      return
    cancelled = self.server.cancel_job(job_id)
    if cancelled:
      self.send_json_response(200, {"cancelled": True, "job_id": job_id})
    else:
      job = self.server.job_db.get_job(job_id)
      if job is None:
        self.send_json_response(404, {"error": "Job not found"})
      else:
        self.send_json_response(409, {"error": "Job cannot be cancelled", "status": job["status"], "note": "Only pending or running jobs can be cancelled"})

  def _post_job_priority(self, path):
    job_id = self._parse_job_id(path)
    if job_id is None:
      return
    content_length = self._content_length()
    try:
      body = json.loads(self.rfile.read(content_length) if content_length else b"{}")
    except (json.JSONDecodeError, ValueError):
      self.send_json_response(400, {"error": "Invalid JSON body"})
      return
    if not isinstance(body, dict):
      self.send_json_response(400, {"error": "Body must be a JSON object"})
      return
    if "priority" not in body:
      self.send_json_response(400, {"error": "Missing 'priority' field"})
      return
    try:
      priority = int(body["priority"])
    except (TypeError, ValueError):
      self.send_json_response(400, {"error": "'priority' must be an integer"})
      return
    updated = self.server.job_db.set_job_priority(job_id, priority)
    if updated:
      self.send_json_response(200, {"job_id": job_id, "priority": priority})
    else:
      job = self.server.job_db.get_job(job_id)
      if job is None:
        self.send_json_response(404, {"error": "Job not found"})
      else:
        self.send_json_response(409, {"error": "Priority can only be set on pending jobs", "status": job["status"]})

  def _post_scan_filter(self):
    paths = self._read_json_paths()
    if paths is None:
      return
    unscanned = self.server.job_db.filter_unscanned(paths)
    self.send_json_response(200, {"unscanned": unscanned, "total": len(paths), "already_scanned": len(paths) - len(unscanned)})

  def _post_scan_record(self):
    paths = self._read_json_paths()
    if paths is None:
      return
    self.server.job_db.record_scanned(paths)
    self.send_json_response(200, {"recorded": len(paths)})

  def _post_shutdown(self, _path, query):
    node_id = query.get("node", [None])[0]
    actor = self.headers.get("X-Actor", "api")
    if node_id and self.server.job_db.is_distributed:
      # Remote: write command to DB; target node acts on next heartbeat
      targeted = self.server.job_db.send_node_command(node_id, "shutdown", requested_by=actor)
      self.send_json_response(202, {"status": "shutdown_requested", "nodes": targeted})
      return
    if not node_id and self.server.job_db.is_distributed:
      # Broadcast to all online nodes (including self)
      targeted = self.server.job_db.send_node_command(None, "shutdown", requested_by=actor)
      self.send_json_response(202, {"status": "shutdown_requested", "nodes": targeted})
      return
    # Local shutdown
    active = self.server.config_lock_manager.get_status()["active"]
    count = sum(len(v) for v in active.values())
    self.send_json_response(202, {"status": "shutting_down", "active_jobs": count})
    self.wfile.flush()
    threading.Thread(target=self.server.shutdown, daemon=True).start()

  def _post_restart(self, _path, query):
    node_id = query.get("node", [None])[0]
    actor = self.headers.get("X-Actor", "api")
    if node_id and self.server.job_db.is_distributed:
      # Remote: write command to DB; target node acts on next heartbeat
      targeted = self.server.job_db.send_node_command(node_id, "restart", requested_by=actor)
      self.send_json_response(202, {"status": "restart_requested", "nodes": targeted})
      return
    if not node_id and self.server.job_db.is_distributed:
      # Broadcast to all online nodes (including self)
      targeted = self.server.job_db.send_node_command(None, "restart", requested_by=actor)
      self.send_json_response(202, {"status": "restart_requested", "nodes": targeted})
      return
    # Local restart
    active = self.server.config_lock_manager.get_status()["active"]
    count = sum(len(v) for v in active.values())
    self.send_json_response(202, {"status": "restarting", "active_jobs": count})
    self.wfile.flush()
    threading.Thread(target=self.server.graceful_restart, daemon=True).start()

  def _post_reload(self, _path, _query):
    threading.Thread(target=self.server.reload_config, daemon=True).start()
    self.send_json_response(200, {"status": "reloading"})

  def _post_job_action(self, path):
    dispatch_post_job_action(self, path)

  # ------------------------------------------------------------------
  # Library audit
  # ------------------------------------------------------------------

  def _get_library_audit(self, query):
    if _is_explicitly_local_db(self.server.job_db):
      self.send_json_response(
        200,
        {
          "runs": [],
          "count": 0,
          "limit": self._query_int(query, "limit", 50),
          "offset": self._query_int(query, "offset", 0),
          "available": False,
          "reason": "Library audit requires PostgreSQL cluster mode.",
        },
      )
      return
    limit = self._query_int(query, "limit", 50)
    offset = self._query_int(query, "offset", 0)
    runs = self.server.job_db.list_audit_runs(limit=limit, offset=offset)
    self.send_json_response(200, {"runs": runs, "count": len(runs), "limit": limit, "offset": offset})

  def _get_library_audit_run(self, path):
    audit_id = self._parse_audit_id(path)
    if audit_id is None:
      return
    run = self.server.job_db.get_audit_run(audit_id)
    if run is None:
      self.send_json_response(404, {"error": "Audit run not found"})
      return
    self.send_json_response(200, run)

  def _get_library_findings(self, query):
    if _is_explicitly_local_db(self.server.job_db):
      self.send_json_response(
        200,
        {
          "findings": [],
          "count": 0,
          "limit": self._query_int(query, "limit", 50),
          "offset": self._query_int(query, "offset", 0),
          "available": False,
          "reason": "Library audit requires PostgreSQL cluster mode.",
        },
      )
      return
    status = query.get("status", [None])[0]
    kind = query.get("kind", [None])[0]
    path_q = query.get("path", [None])[0]
    limit = self._query_int(query, "limit", 50)
    offset = self._query_int(query, "offset", 0)
    findings = self.server.job_db.get_findings(status=status, kind=kind, path=path_q, limit=limit, offset=offset)
    self.send_json_response(200, {"findings": findings, "count": len(findings), "limit": limit, "offset": offset})

  def _get_library_finding(self, path):
    finding_id = self._parse_finding_id(path)
    if finding_id is None:
      return
    finding = self.server.job_db.get_finding(finding_id)
    if finding is None:
      self.send_json_response(404, {"error": "Finding not found"})
      return
    self.send_json_response(200, finding)

  def _post_library_audit(self):
    """Trigger an on-demand audit run (202 + detached enumerator thread).

    Body: {"paths": [...], "dry_run": bool} — both optional. Defaults to
    daemon.audit.paths and daemon.audit.dry_run.
    """
    if _is_explicitly_local_db(self.server.job_db):
      self.send_json_response(409, {"error": "Library audit requires PostgreSQL cluster mode."})
      return
    body = {}
    content_length = self._content_length()
    if content_length:
      try:
        body = json.loads(self.rfile.read(content_length))
      except (json.JSONDecodeError, ValueError) as exc:
        self.send_json_response(400, {"error": str(exc)})
        return
    pcm = self.server.path_config_manager
    paths = body.get("paths") if isinstance(body, dict) else None
    if not paths:
      paths = [a["path"] for a in pcm.audit_paths if a.get("enabled", True) and a.get("path")]
    if not paths:
      self.send_json_response(400, {"error": "No audit paths configured (daemon.audit.paths is empty)"})
      return
    audit_id = self.server.job_db.create_audit_run(paths, "api:%s" % self.server.node_id)
    self.send_json_response(202, {"status": "queued", "audit_id": audit_id, "paths": paths})
    try:
      self.wfile.flush()
    except Exception:
      pass
    threading.Thread(
      target=self._run_audit_enumerate,
      args=(audit_id, paths),
      daemon=True,
    ).start()

  def _run_audit_enumerate(self, audit_id, paths):
    """Enumerate paths into the audit queue. Runs detached so the HTTP request returns immediately."""
    from resources.library_audit.enumerator import enumerate_paths

    pcm = self.server.path_config_manager
    settings = pcm.audit_settings
    is_recycle_bin_path = getattr(pcm, "is_recycle_bin_path", None)
    try:
      batch = []
      total = 0
      for p, hint in enumerate_paths(paths, skip_dirs=list(settings.skip_dirs), is_recycle_bin_path=is_recycle_bin_path):
        batch.append((p, hint))
        if len(batch) >= 500:
          self.server.job_db.enqueue_audit_units(audit_id, batch)
          total += len(batch)
          batch = []
      if batch:
        self.server.job_db.enqueue_audit_units(audit_id, batch)
        total += len(batch)
      self.server.logger.info("Library audit run %d enumerated %d unit(s) (api trigger)" % (audit_id, total))
      if total == 0:
        self.server.job_db.set_audit_run_status(audit_id, "completed")
    except Exception:
      self.server.logger.exception("Library audit enumerate failed for run %d" % audit_id)
      try:
        self.server.job_db.set_audit_run_status(audit_id, "failed", error="enumerate raised")
      except Exception:
        pass

  def _post_library_finding_action(self, path, target_status):
    if _is_explicitly_local_db(self.server.job_db):
      self.send_json_response(409, {"error": "Library audit requires PostgreSQL cluster mode."})
      return
    finding_id = self._parse_finding_id(path)
    if finding_id is None:
      return
    rows = self.server.job_db.set_finding_status(finding_id, target_status)
    if rows == 0:
      self.send_json_response(404, {"error": "Finding not found"})
      return
    self.send_json_response(200, {"status": target_status, "finding_id": finding_id})

  def _parse_audit_id(self, path):
    """Extract integer audit id from /library/audit/<id>."""
    try:
      return int(path.rstrip("/").split("/")[-1])
    except (ValueError, IndexError):
      self.send_json_response(400, {"error": "Invalid audit id"})
      return None

  def _parse_finding_id(self, path):
    """Extract integer finding id from /library/findings/<id>[/action]."""
    parts = path.rstrip("/").split("/")
    # /library/findings/<id> → last segment is id
    # /library/findings/<id>/ack → second-to-last segment is id
    candidate = parts[-1] if parts[-1].isdigit() else (parts[-2] if len(parts) >= 2 else "")
    try:
      return int(candidate)
    except (ValueError, IndexError):
      self.send_json_response(400, {"error": "Invalid finding id"})
      return None

  def do_POST(self):
    self._guarded(dispatch_post)

  def _walk_media_files(self, directory):
    """Yield media file paths lazily using os.scandir.

    Uses an explicit stack instead of os.walk so files are emitted one at
    a time without buffering the entire tree.  This keeps startup latency
    and peak memory low on large or slow (e.g. unionfs/NFS) mounts.
    Hidden directories and dotfiles (names starting with '.') are skipped.
    """
    pcm = self.server.path_config_manager
    allowed = pcm.media_extensions
    directory = resolve_media_path(pcm, directory)
    if directory is None:
      return
    stack = [directory]
    while stack:
      current = stack.pop()
      try:
        with os.scandir(current) as it:
          subdirs = []
          for entry in it:
            if entry.name.startswith("."):
              continue
            try:
              is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
              continue
            if is_dir:
              subdirs.append(entry.path)
            elif os.path.splitext(entry.name)[1].lower() in allowed:
              yield entry.path
          # Extend in reverse so leftmost subdirectory is visited first
          stack.extend(reversed(subdirs))
      except (PermissionError, OSError):
        pass

  def _parse_webhook_body(self):
    """Parse request body into (path, extra_args, config_override, max_retries).

    Returns (None, [], None, 0) with an error response already sent on failure.
    """
    body = self._read_body_text()
    path, extra_args, config_override, max_retries = parse_generic_webhook_body(body, self.headers.get("Content-Type", ""), self.send_json_response)
    if path is not None and config_override and not self._is_known_config(config_override):
      self.server.logger.warning("Rejected webhook config override: not a configured daemon config")
      self.send_json_response(400, {"error": "config must be the daemon's configured config file"})
      return None, [], None, 0
    return path, extra_args, config_override, max_retries

  def _is_known_config(self, config_override):
    """True when *config_override* is the daemon's loaded config (compared by resolved path)."""
    return known_config(self.server.path_config_manager, config_override) is not None

  def _merge_args(self, path, extra_args):
    """Merge per-path default_args with request args (see ``queueing.merge_default_args``)."""
    return merge_default_args(self.server.path_config_manager, path, extra_args)

  def _merge_profile_arg(self, args, profile):
    """Append a path profile unless the caller already supplied one."""
    return merge_profile_arg(args, profile)

  @staticmethod
  def _extract_profile_from_tag_labels(tag_labels):
    """Return ``sma-profile-<name>`` override from tag labels, or ``None``."""
    prefix = "sma-profile-"
    for label in tag_labels or []:
      raw = str(label).strip()
      lowered = raw.lower()
      if lowered.startswith(prefix) and len(lowered) > len(prefix):
        profile = raw[len(prefix) :].strip()
        if profile:
          return profile
    return None

  def _resolve_arr_tag_profile(self, arr_type, path, tag_ids):
    """Resolve profile override from ARR tag IDs via service API lookup.

    Returns profile name (without ``sma-profile-`` prefix) or ``None``.
    """
    if not tag_ids:
      return None
    pcm = self.server.path_config_manager
    get_services = getattr(pcm, "get_services_for_path", None)
    if not callable(get_services):
      return None

    service_refs = get_services(path)
    if not isinstance(service_refs, (list, tuple)):
      service_refs = []
    get_service_instance = getattr(pcm, "get_service_instance", None)
    if not callable(get_service_instance):
      return None

    for ref in service_refs:
      if isinstance(ref, str):
        if "." not in ref:
          continue
        service_type, instance_name = ref.split(".", 1)
      elif isinstance(ref, (list, tuple)) and len(ref) == 2:
        service_type, instance_name = ref
      else:
        continue

      if service_type != arr_type:
        continue

      service = get_service_instance(service_type, instance_name)
      if not isinstance(service, dict):
        continue
      base_url = (service.get("url") or "").strip().rstrip("/")
      api_key = (service.get("apikey") or "").strip()
      if not base_url or not api_key:
        continue

      labels_by_id = _arr_tag_labels(base_url, api_key)
      if labels_by_id is None:
        self.server.logger.warning("Unable to fetch %s tag labels for profile override; using routing profile." % arr_type)
        continue
      labels = [labels_by_id[x] for x in tag_ids if x in labels_by_id]
      profile = self._extract_profile_from_tag_labels(labels)
      if profile:
        self.server.logger.info("Applying %s profile override from ARR tag: %s" % (arr_type, profile))
        return profile
    return None

  def _queue_directory(self, path, extra_args, config_override, max_retries=0, *, request_source=None):
    """Expand directory to media files, queue each, respond.

    Files are discovered and queued lazily via _walk_media_files so the
    first job is submitted as soon as the first file is found — no full
    tree buffering before work begins.

    The directory is walked at its original (submitted) path; path rewrites
    are applied to each discovered file individually so jobs are created
    with the rewritten (e.g. union-mount) paths.

    Files whose extension already matches the resolved profile's
    ``output-extension`` are skipped at queue time when neither
    ``process-same-extensions`` nor ``force-convert`` is enabled — this
    matches the runtime no-op detection in MediaProcessor.process() so
    we don't pollute the queue with jobs the worker would immediately
    discard.
    """
    pcm = self.server.path_config_manager
    queued, duplicates, skipped = [], [], []
    for filepath in self._walk_media_files(path):
      result = queue_media_path(
        self.server.job_db,
        pcm,
        pcm.rewrite_path(filepath),
        extra_args=extra_args,
        config_override=config_override,
        max_retries=max_retries,
        request_source=request_source,
      )
      if result.status == QUEUED:
        queued.append({"job_id": result.job_id, "path": result.path, "config": result.config, "profile": result.profile})
      elif result.status == DUPLICATE:
        duplicates.append({"path": result.path, "job_id": result.job_id})
      elif result.reason == SKIP_RECENTLY_COMPLETED:
        self.server.logger.info("Skipped queue: %s (%s, job %s)" % (result.path, result.reason, result.job_id))
        skipped.append({"path": result.path, "reason": result.reason, "job_id": result.job_id})
      else:
        skipped.append({"path": result.path, "reason": result.reason})

    if not queued and not duplicates and not skipped:
      self.send_json_response(200, {"status": "empty", "path": path, "message": "No media files found in directory"})
      return

    if queued:
      self.server.notify_workers()
    self.server.logger.info(
      "Directory %s: queued %d, duplicates %d, skipped %d" % (path, len(queued), len(duplicates), len(skipped)),
    )

    self.send_json_response(
      202,
      {
        "status": "queued",
        "directory": path,
        "queued": queued,
        "duplicates": duplicates,
        "skipped": skipped[:DIRECTORY_SKIPPED_LIST_LIMIT],
        "queued_count": len(queued),
        "duplicate_count": len(duplicates),
        "skipped_count": len(skipped),
        "skipped_truncated": len(skipped) > DIRECTORY_SKIPPED_LIST_LIMIT,
      },
    )

  def _queue_file(self, path, extra_args, config_override, max_retries=0, *, request_source=None):
    """Queue a single file job and respond."""
    pcm = self.server.path_config_manager
    result = queue_media_path(
      self.server.job_db,
      pcm,
      pcm.rewrite_path(path),
      extra_args=extra_args,
      config_override=config_override,
      max_retries=max_retries,
      request_source=request_source,
    )
    job_path = result.path
    if result.status == REFUSED:
      self.server.logger.warning("Refused queue under strict-routing: %s did not match any daemon.routing rule [routing-miss]." % job_path)
      self.send_json_response(
        400,
        {
          "status": "refused",
          "path": job_path,
          "reason": NO_ROUTING_MATCH,
          "message": "daemon.strict-routing=true and no daemon.routing rule matched this path. Add a rule or set strict-routing=false.",
        },
      )
      return
    if result.status == SKIPPED:
      if result.reason == SKIP_RECENTLY_COMPLETED:
        self.server.logger.info("Skipped queue: %s (%s, job %s)" % (job_path, result.reason, result.job_id))
        body = {"status": "skipped", "path": job_path, "reason": result.reason, "job_id": result.job_id, "message": _SKIP_MESSAGES[result.reason]}
      else:
        self.server.logger.info("Skipped queue: %s (%s)" % (job_path, result.reason))
        body = {"status": "skipped", "path": job_path, "reason": result.reason, "message": _SKIP_MESSAGES[result.reason]}
      self.send_json_response(200, body)
      return
    resolved_config = result.config
    profile = result.profile
    if result.status == DUPLICATE:
      self.server.logger.info("Duplicate job submission for: %s" % job_path)
      self.send_json_response(200, {"status": "duplicate", "job_id": result.job_id, "path": job_path, "config": resolved_config})
      return

    job_id = result.job_id
    self.server.notify_workers()
    log_file = self.server.config_log_manager.get_log_file(resolved_config)
    config_busy = self.server.config_lock_manager.is_locked(resolved_config)
    pending = self.server.job_db.pending_count_for_config(resolved_config)
    token = set_job_id(job_id)
    try:
      self.server.logger.info(
        "Queued job %d: %s (config: %s)" % (job_id, job_path, resolved_config),
        extra={"job_id": job_id, "path": job_path, "config": os.path.basename(resolved_config)},
      )
    finally:
      clear_job_id(token)
    self.send_json_response(
      202,
      {"status": "queued", "job_id": job_id, "path": job_path, "config": resolved_config, "profile": profile, "log_file": log_file, "config_busy": config_busy, "pending_jobs": pending},
    )

  def _parse_sonarr_body(self):
    """Parse a Sonarr-native webhook payload.

    Returns (path, extra_args, profile_override, tag_ids) on success, or (None, [], None, []) with an error
    response already sent on failure.  Test events return (None, []) with
    a 200 response already sent.  Every other non-Download event is
    forwarded to Autoscan via ``_forward_arr_event``.

    Expected payload shape (Sonarr Connection → Webhook, On Download/Upgrade):
    {
      "eventType": "Download",
      "series":      { "tvdbId": 73871, "imdbId": "tt0472308" },
      "episodes":    [ { "seasonNumber": 3, "episodeNumber": 10 } ],
      "episodeFile": { "path": "/mnt/unionfs/Media/TV/Show/S03E10.mkv" }
    }
    """
    body = self._read_body_text()
    return parse_sonarr_body(body, self.send_json_response, forward_event=lambda data: self._forward_arr_event("sonarr", data))

  def _parse_radarr_body(self):
    """Parse a Radarr-native webhook payload.

    Returns (path, extra_args, profile_override, tag_ids) on success, or (None, [], None, []) with an error
    response already sent on failure.  Test events return (None, []) with
    a 200 response already sent.  Every other non-Download event is
    forwarded to Autoscan via ``_forward_arr_event``.

    Expected payload shape (Radarr Connection → Webhook, On Download/Upgrade):
    {
      "eventType": "Download",
      "movie":     { "tmdbId": 603, "imdbId": "tt0133093" },
      "movieFile": { "path": "/mnt/unionfs/Media/Movies/The Matrix.mkv" }
    }
    """
    body = self._read_body_text()
    return parse_radarr_body(body, self.send_json_response, forward_event=lambda data: self._forward_arr_event("radarr", data))

  def _autoscan_targets_for_paths(self, paths):
    """Return the ``services.autoscan`` instance names to forward an ARR event to.

    Each payload path is rewritten and routed like a conversion job; any
    ``autoscan.<name>`` ref on a matching rule is a target. Payloads that
    carry no path (Health, ApplicationUpdate, ...) go to every instance.
    """
    pcm = self.server.path_config_manager
    if not paths:
      return list(pcm.get_service_instance_names("autoscan"))
    targets = []
    for path in paths:
      for ref in pcm.get_services_for_path(pcm.rewrite_path(path)):
        if isinstance(ref, str):
          service_type, _, instance_name = ref.partition(".")
        elif isinstance(ref, (list, tuple)) and len(ref) == 2:
          service_type, instance_name = ref
        else:
          continue
        if service_type == "autoscan" and instance_name and instance_name not in targets:
          targets.append(instance_name)
    return targets

  def _forward_arr_event(self, arr_type, data):
    """Forward a non-Download Sonarr/Radarr event to Autoscan's native trigger.

    Responds 200 with per-instance results, or 502 when every forward
    attempt failed so the failure surfaces in the ARR connection health.
    """
    event_type = data.get("eventType", "")
    pcm = self.server.path_config_manager
    forwarded = []
    for name in self._autoscan_targets_for_paths(arr_payload_paths(data)):
      instance = pcm.get_service_instance("autoscan", name)
      if not isinstance(instance, dict) or not instance.get("enabled", True) or not instance.get("url"):
        continue
      status = autoscan.forwardArrWebhook(name, instance, arr_type, data, self.server.logger)
      forwarded.append({"instance": name, "status": status})

    if not forwarded:
      self.server.logger.info("No Autoscan target for %s %s event; ignored" % (arr_type, event_type))
      self.send_json_response(200, {"status": "ignored", "eventType": event_type, "forwarded": []})
      return
    ok = any(isinstance(f["status"], int) and 200 <= f["status"] < 300 for f in forwarded)
    self.send_json_response(200 if ok else 502, {"status": "forwarded" if ok else "forward_failed", "eventType": event_type, "forwarded": forwarded})

  def _dispatch_path(self, path, extra_args, config_override=None, max_retries=0, *, request_source=None):
    """Shared tail: validate path, queue file or directory.

    Path rewrites are deferred to job-creation time so that a directory
    submission walks the original (local) path while each discovered file
    is queued under its rewritten (e.g. union-mount) path.
    """
    path = resolve_media_path(self.server.path_config_manager, path)
    if path is None:
      self.server.logger.warning("Rejected path outside configured media roots")
      self.send_json_response(403, {"error": "Path is outside configured media roots"})
      return
    if not os.path.exists(path):
      self.send_json_response(400, {"error": "Path does not exist", "path": path})
      return
    # Recycle-bin check uses the rewritten path because recycle dirs are
    # configured using the canonical (post-rewrite) filesystem view.
    if self.server.path_config_manager.is_recycle_bin_path(self.server.path_config_manager.rewrite_path(path)):
      self.server.logger.warning("Rejected recycle-bin path: %s" % path)
      self.send_json_response(400, {"error": "Path is inside a recycle-bin directory", "path": path})
      return
    if os.path.isdir(path):
      self._queue_directory(path, extra_args, config_override, max_retries, request_source=request_source)
    else:
      self._queue_file(path, extra_args, config_override, max_retries, request_source=request_source)

  def _handle_sonarr_webhook(self):
    try:
      path, extra_args, profile_override, tag_ids = self._parse_sonarr_body()
      if path is None:
        return
      if not profile_override:
        profile_override = self._resolve_arr_tag_profile("sonarr", path, tag_ids)
      if profile_override:
        extra_args = self._merge_profile_arg(extra_args, profile_override)
      self._dispatch_path(path, extra_args, request_source="sonarr")
    except (_BadRequest, TimeoutError, ConnectionError):
      raise
    except Exception as e:
      self.server.logger.error("Error handling Sonarr webhook: %s" % type(e).__name__)
      self.send_json_response(500, {"error": "Internal error"})

  def _handle_radarr_webhook(self):
    try:
      path, extra_args, profile_override, tag_ids = self._parse_radarr_body()
      if path is None:
        return
      if not profile_override:
        profile_override = self._resolve_arr_tag_profile("radarr", path, tag_ids)
      if profile_override:
        extra_args = self._merge_profile_arg(extra_args, profile_override)
      self._dispatch_path(path, extra_args, request_source="radarr")
    except (_BadRequest, TimeoutError, ConnectionError):
      raise
    except Exception as e:
      self.server.logger.error("Error handling Radarr webhook: %s" % type(e).__name__)
      self.send_json_response(500, {"error": "Internal error"})

  def _post_jobs(self):
    """Queue a job of any kind: POST /jobs {"kind", "path", "args", "profile", "priority"}.

    ``convert`` behaves exactly like POST /convert (directories expand per
    file). Other kinds queue one job for the path as given, without the
    convert-only default args or same-extension skip.

    An unexpected error (e.g. a failing routing-profile lookup) answers 500
    so the caller retries, rather than queueing a job without its profile.
    """
    try:
      self._queue_jobs_request()
    except (_BadRequest, TimeoutError, ConnectionError):
      raise
    except Exception as e:
      self.server.logger.error("Job submit failed: %s", type(e).__name__)
      self.send_json_response(500, {"error": "Internal error"})

  def _queue_jobs_request(self):
    """Body of POST /jobs; see ``_post_jobs``."""
    body = self._read_body_text()
    req = parse_jobs_body(body, self.send_json_response)
    if req is None:
      return
    try:
      kind = job_kinds.get(req["kind"])
    except KeyError:
      self.send_json_response(400, {"error": "Unknown job kind %r" % req["kind"], "kinds": list(job_kinds.SUPPORTED_KINDS)})
      return
    bad = job_kinds.forbidden_arg(req["args"], kind)
    if bad:
      self.send_json_response(400, {"error": "Argument %s is set by the daemon and cannot be passed" % bad})
      return
    if req["profile"]:
      # Same rule as ConfigLoader.apply_profile, which the job would fail on later.
      # None (no config loaded yet) leaves the check to the job.
      known = self.server.path_config_manager.known_profiles()
      if isinstance(known, (set, frozenset, list, tuple)) and req["profile"] not in known:
        self.send_json_response(400, {"error": "Unknown profile: not defined under profiles: in sma-ng.yml", "profiles": sorted(known)})
        return
    override = (self.headers.get("X-SMA-Request-Source") or "").strip().lower()
    request_source = override if override in metrics_prom.REQUEST_SOURCES else "cli"
    args = list(req["args"])
    if kind.name == job_kinds.DEFAULT_KIND:
      if req["profile"]:
        args = self._merge_profile_arg(args, req["profile"])
      self._dispatch_path(req["path"], args, None, 0, request_source=request_source)
      return

    if getattr(self.server.job_db, "is_distributed", False):
      missing = self.server.job_db.nodes_missing_capability(job_kinds.CAPABILITY)
      if missing:
        self.send_json_response(
          409,
          {"error": "cluster node %s does not support %s jobs; upgrade all nodes" % (missing[0], kind.name), "node": missing[0], "nodes": missing},
        )
        return
    pcm = self.server.path_config_manager
    path = resolve_media_path(pcm, req["path"])
    if path is None:
      self.server.logger.warning("Rejected path outside configured media roots")
      self.send_json_response(403, {"error": "Path is outside configured media roots"})
      return
    if not os.path.exists(path):
      self.send_json_response(400, {"error": "Path does not exist", "path": path})
      return
    job_path = pcm.rewrite_path(path)
    if pcm.is_recycle_bin_path(job_path):
      self.send_json_response(400, {"error": "Path is inside a recycle-bin directory", "path": path})
      return
    if os.path.isdir(path) and not kind.directory_ok:
      self.send_json_response(400, {"error": "%s needs a file, not a directory" % kind.name, "path": path})
      return
    config = resolve_config(pcm, job_path)
    profile = req["profile"] or resolve_profile(pcm, job_path)
    if kind.uses_profile:
      args = self._merge_profile_arg(args, profile)
    priority = req["priority"] if req["priority"] is not None else (PREVIEW_PRIORITY if kind.name == "preview" else 0)
    job_id = self.server.job_db.add_job(
      job_path,
      config,
      args,
      request_source=request_source,
      request_profile=profile,
      kind=kind.name,
      priority=priority,
    )
    if job_id is None:
      existing = self.server.job_db.find_active_job(job_path, kind=kind.name)
      self.send_json_response(200, {"status": "duplicate", "job_id": existing["id"] if existing else None, "kind": kind.name, "path": job_path})
      return
    self.server.notify_workers()
    metrics_prom.record_job_enqueued(request_source, profile)
    token = set_job_id(job_id)
    try:
      self.server.logger.info(
        "Queued %s job %d: %s (config: %s)" % (kind.name, job_id, job_path, config),
        extra={"job_id": job_id, "path": job_path, "config": os.path.basename(config)},
      )
    finally:
      clear_job_id(token)
    self.send_json_response(202, {"status": "queued", "job_id": job_id, "kind": kind.name, "path": job_path, "config": config, "profile": profile})

  def _handle_webhook(self):
    try:
      path, extra_args, config_override, max_retries = self._parse_webhook_body()
      if path is None:
        return
      # X-SMA-Request-Source lets external automation (CI, custom scripts)
      # label themselves; default to "webhook" for generic /webhook/* POSTs.
      override = self.headers.get("X-SMA-Request-Source") or ""
      override = override.strip().lower()
      request_source = override if override in metrics_prom.REQUEST_SOURCES else "webhook"
      self._dispatch_path(path, extra_args, config_override, max_retries, request_source=request_source)
    except (_BadRequest, TimeoutError, ConnectionError):
      raise
    except Exception as e:
      self.server.logger.error("Error handling webhook: %s" % type(e).__name__)
      self.send_json_response(500, {"error": "Internal error"})
