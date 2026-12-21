#!/usr/bin/env python3
"""Schema-driven generator for ``setup/sma-ng.yml.sample``.

Default invocation rewrites ``setup/sma-ng.yml.sample`` from the pydantic
schema in ``resources/config_schema.py``, including illustrative entries
for ``profiles.rq`` / ``profiles.lq``, ``services.{sonarr,radarr,plex}``
instances, and ``daemon.routing`` rules.

``--check`` regenerates into memory and exits non-zero (printing a
unified diff) if the committed sample differs. CI uses this mode to
prevent hand-edits from drifting away from the schema.
"""

from __future__ import annotations

import argparse
import difflib
import io
import os
import sys
from enum import Enum
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from resources.config_schema import SmaConfig

SAMPLE_PATH = REPO_ROOT / "setup" / "sma-ng.yml.sample"


def _to_commented(obj):
  if isinstance(obj, dict):
    cm = CommentedMap()
    for k, v in obj.items():
      cm[k] = _to_commented(v)
    return cm
  if isinstance(obj, list):
    return [_to_commented(x) for x in obj]
  if isinstance(obj, Enum):
    # ruamel.yaml has no representer for IntEnum/StrEnum subclasses.
    # Convert to the underlying scalar so dumping just emits e.g. `aggressive`.
    return obj.value
  return obj


def _illustrative_profiles() -> dict:
  return {
    "rq": {
      "video": {"codec": ["h265"], "max-bitrate": 8000},
      "audio": {"codec": ["ac3", "aac"]},
    },
    "lq": {
      # Priority bias: claim lq ahead of rq/hq when all three have
      # claimable jobs queued. Composes additively with the per-row
      # `jobs.priority` column — a single rq job with the dashboard's
      # ▲ button still beats lq's profile bias.
      "priority-weight": 5,
      "video": {"codec": ["h264"], "max-bitrate": 3000, "preset": "fast"},
      "audio": {"codec": ["aac"], "max-channels": 2},
    },
    "hq": {
      # Cluster-wide cap: at most one 4K (hq) transcode runs at a time
      # so the GPU encoder and output filesystem aren't saturated.
      # Set to null / omit to disable.
      "max-concurrent": 1,
      # Weight against `daemon.concurrency-budget`. With cost=6 and a
      # budget of 6, one running hq saturates the node; the other
      # profiles' costs (rq=2, lq=1) then fail the budget check until
      # the hq completes. Set to 1 to opt out of weighting.
      "concurrency-cost": 6,
      # Push hq behind every other profile in the claim ORDER BY so
      # smaller jobs drain first. Negative weights are additive against
      # the per-row `jobs.priority` column; a single hq job whose
      # row-priority is bumped to +20 still beats every default-weight
      # peer.
      "priority-weight": -10,
      "video": {
        "codec": ["h265"],
        "max-bitrate": 18000,
        "preset": "slow",
        # extra-hw-frames must size the QSV surface pool to hold
        # lookahead + b-frames + ref-frames + async-depth + safety.
        # Base default (16) is rq-sized; 4K with lookahead=60 needs ~80.
        "look-ahead-depth": 60,
        "extra-hw-frames": 80,
      },
      "audio": {"codec": ["eac3", "ac3"], "max-channels": 8},
    },
  }


def _illustrative_services() -> dict:
  return {
    "sonarr": {
      "main": {
        "url": "http://localhost:8989",
        "apikey": "",
        "rescan": True,
        "force-rename": False,
        "in-progress-check": True,
        "block-reprocess": False,
      },
      "kids": {
        "url": "http://localhost:8990",
        "apikey": "",
      },
    },
    "radarr": {
      "main": {
        "url": "http://localhost:7878",
        "apikey": "",
        "rescan": True,
      },
    },
    "plex": {
      "main": {
        "url": "http://localhost:32400",
        "token": "",
        "refresh": True,
        "ignore-certs": False,
        "path-mapping": "",
        "plexmatch": True,
      },
    },
    "emby": {
      "main": {
        "url": "http://localhost:8096",
        "apikey": "",
        "refresh": True,
        "ignore-certs": False,
        "path-mapping": "",
        "enabled": True,
      },
    },
    "jellyfin": {
      "main": {
        "url": "http://localhost:8096",
        "apikey": "",
        "refresh": True,
        "ignore-certs": False,
        "path-mapping": "",
        "enabled": True,
      },
    },
    "autoscan": {
      "main": {
        "url": "http://localhost:3030",
        "username": "",
        "password": "",
        "path-mapping": "",
        "ignore-certs": False,
        "enabled": True,
        "sonarr-trigger": "sonarr",
        "radarr-trigger": "radarr",
      },
    },
  }


def _illustrative_routing() -> list[dict]:
  # recycle-bin overrides the global base.converter.recycle-bin for files
  # under `match`, so Movies and TV can each keep their own recycle-bin
  # directory even though they share the `rq` profile. Here the bin lives
  # on a separate NFS share rather than inside the unionfs/mergerfs pool.
  return [
    {"match": "/mnt/unionfs/Media/TV", "profile": "rq", "services": ["sonarr.main"], "recycle-bin": "/mnt/nfs/Media/TV/.recycle"},
    {"match": "/mnt/unionfs/Media/TV/Kids", "profile": "lq", "services": ["sonarr.kids"], "recycle-bin": "/mnt/nfs/Media/TV/.recycle"},
    {"match": "/mnt/unionfs/Media/Movies", "profile": "rq", "services": ["radarr.main"], "recycle-bin": "/mnt/nfs/Media/Movies/.recycle"},
  ]


_SECTION_COMMENTS: dict[str, str] = {
  "daemon": (
    "── Daemon settings ──────────────────────────────────────────────────\nOnly used when running daemon.py. manual.py ignores this section.\nPer-flag precedence: CLI > sma-ng.yml > default."
  ),
  "base": (
    "── Base media-conversion settings ───────────────────────────────────\nDefaults applied to every conversion. Profiles below deep-merge on top\nof these (nested blocks merge key by key; lists replace)."
  ),
  "profiles": (
    "── Profiles ─────────────────────────────────────────────────────────\n"
    "Named overlays referenced from daemon.routing[].profile or via\n"
    "`manual.py --profile <name>`. Only the sections/keys listed here\n"
    "override base; everything else passes through unchanged."
  ),
  "services": (
    "── Services ─────────────────────────────────────────────────────────\n"
    "Sonarr / Radarr / Plex instances. Reference each one from\n"
    "daemon.routing[].services as `<type>.<instance>` (e.g. `sonarr.kids`).\n"
    "Downloader integrations (SAB/Deluge/qBittorrent/uTorrent) are now\n"
    "shell-trigger-only and live in triggers/, not here."
  ),
}


def build_sample_yaml() -> bytes:
  """Render the committed sample bytes from the schema."""

  cfg = SmaConfig()
  data = cfg.model_dump(by_alias=True, mode="python")

  # ScanPath / PathRewrite / RoutingRule lists default to [] — drop them
  # from the daemon block so the sample only carries illustrative entries.
  data["daemon"]["routing"] = _illustrative_routing()
  # Match the illustrative hq.concurrency-cost=6 below so the sample
  # validates self-consistently. None/0 would resolve to workers (4) and
  # the schema validator would reject hq cost=6 > budget=4 at load time.
  data["daemon"]["concurrency-budget"] = 6
  data["profiles"] = _illustrative_profiles()
  data["services"] = _illustrative_services()

  # Force the canonical four-bucket order regardless of dict insertion.
  ordered = CommentedMap()
  for key in ("daemon", "base", "profiles", "services"):
    ordered[key] = _to_commented(data[key])
    ordered.yaml_set_comment_before_after_key(key, before=_SECTION_COMMENTS[key])

  # Commented-out, so no active value changes: the per-node counterpart of hq's cluster-wide max-concurrent,
  # and the optional hardware requirement. One call: a second one on the same key would replace the first.
  ordered["profiles"]["hq"].yaml_set_comment_before_after_key(
    "concurrency-cost",
    before=(
      "Per-node cap: at most this many hq jobs run on each node (uncomment to use; max-concurrent caps the cluster).\n"
      "max-concurrent-per-node: 1\n"
      "Run hq jobs only on nodes whose startup check of this backend passed (uncomment to use): nvenc, qsv, vaapi, vulkan\n"
      "or videotoolbox. Unset means any node. Jobs no online node can run stay pending and are counted in /status.\n"
      "requires-gpu: qsv"
    ),
    indent=4,
  )

  yaml = YAML(typ="rt")
  yaml.default_flow_style = False
  yaml.width = 120
  yaml.indent(mapping=2, sequence=4, offset=2)

  buf = io.BytesIO()
  yaml.dump(ordered, buf)
  return buf.getvalue()


def _read_committed() -> bytes:
  if not SAMPLE_PATH.exists():
    return b""
  return SAMPLE_PATH.read_bytes()


def _diff(expected: bytes, actual: bytes) -> str:
  return "".join(
    difflib.unified_diff(
      actual.decode("utf-8").splitlines(keepends=True),
      expected.decode("utf-8").splitlines(keepends=True),
      fromfile=str(SAMPLE_PATH.relative_to(REPO_ROOT)) + " (committed)",
      tofile=str(SAMPLE_PATH.relative_to(REPO_ROOT)) + " (generated)",
    )
  )


def main() -> int:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument(
    "--check",
    action="store_true",
    help="exit non-zero (printing a unified diff) if the committed sample differs from the schema-generated output",
  )
  args = parser.parse_args()

  generated = build_sample_yaml()

  if args.check:
    committed = _read_committed()
    if committed == generated:
      return 0
    sys.stdout.write(_diff(generated, committed))
    sys.stderr.write("\nsetup/sma-ng.yml.sample is out of sync with the schema. Run `mise run config:sample` to regenerate.\n")
    return 1

  os.makedirs(SAMPLE_PATH.parent, exist_ok=True)
  SAMPLE_PATH.write_bytes(generated)
  return 0


if __name__ == "__main__":
  sys.exit(main())
