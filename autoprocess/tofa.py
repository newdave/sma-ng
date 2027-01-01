#!/usr/bin/env python3
"""Tofa media server notification through its scan hook.

Tofa documents ``POST /api/v1/hooks/scan`` for tools that rewrite a file
after Sonarr/Radarr imported it: authenticate with the
``X-Tofa-Webhook-Secret`` header and send the finished file's path. See
https://docs.tofa.tv/scan-hook.html.
"""

from __future__ import annotations

import logging
import os

from autoprocess._media_server import apply_path_mapping, one_line, path_under, post_with_retry
from resources.log import getLogger


def triggerTofa(settings, path: str, logger: logging.Logger | None = None) -> None:
  """Tell each matching Tofa instance that the file at *path* is finished.

  Iterates ``settings.tofa_instances``; an instance matches when its
  routing-derived ``path`` is a prefix of the file's directory. Failures
  are logged and swallowed so a Tofa outage never fails the conversion job.
  """
  log = logger or getLogger(__name__)
  targetdir = os.path.dirname(path)
  notified: set[str] = set()

  for instance in getattr(settings, "tofa_instances", []) or []:
    section = instance.get("section", "main")
    if section in notified or not path_under(targetdir, instance.get("path") or ""):
      continue
    notified.add(section)

    mapped = apply_path_mapping(path, instance.get("path-mapping") or {})
    protocol = "https://" if instance.get("ssl") else "http://"
    url = protocol + instance["host"] + ":" + str(instance["port"]) + (instance.get("webroot") or "") + "/api/v1/hooks/scan"
    try:
      log.info("Triggering Tofa [%s] scan for %s" % (section, mapped))
      r = post_with_retry(
        url,
        json={"path": mapped},
        headers={"X-Tofa-Webhook-Secret": instance.get("webhook-secret") or ""},
        verify=not instance.get("ignore-certs", False),
        timeout=10,
      )
      if not 200 <= r.status_code < 300:
        log.warning("Tofa [%s] returned HTTP %s: %s" % (section, r.status_code, one_line(r.text)))
        continue
      body = r.json()
      if body.get("queued"):
        log.info("Tofa [%s] queued the scan (HTTP %s)" % (section, r.status_code))
      else:
        log.warning("Tofa [%s] did not queue %s: not_in_library=%s ignored=%s" % (section, mapped, body.get("not_in_library"), body.get("ignored")))
    except Exception:
      log.exception("Tofa [%s] request failed" % section)
