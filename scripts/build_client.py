#!/usr/bin/env python3
"""Build the client-only `sma`: one executable file that needs only Python 3.11+.

It holds resources/cli and the pure-Python ruamel.yaml of the running
interpreter. Releases attach it as `sma-client` (see release.yml), and
`install-smang.sh --client-only` installs it.
"""

import argparse
import importlib.metadata
import shutil
import sys
import tempfile
import tomllib
import zipapp
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MAIN = """\
import os
import sys

if sys.version_info < (3, 11):
  sys.exit("sma: Python 3.11 or newer is required")
os.environ["SMA_CLIENT_ONLY"] = "1"
os.environ["SMA_GIT_SHA"] = %r

from resources.cli.commands import main

sys.exit(main())
"""


def build(out, commit):
  with open(ROOT / "pyproject.toml", "rb") as f:
    version = tomllib.load(f)["project"]["version"]
  yaml = importlib.metadata.distribution("ruamel.yaml")
  with tempfile.TemporaryDirectory() as tmp:
    stage = Path(tmp)
    for source in [*(ROOT / "resources" / "cli").glob("*.py"), ROOT / "resources" / "version.py"]:
      target = stage / source.relative_to(ROOT)
      target.parent.mkdir(parents=True, exist_ok=True)
      shutil.copyfile(source, target)
    for entry in yaml.files or []:
      if ".." in entry.parts or not (entry.suffix == ".py" or "LICENSE" in entry.name or entry.name == "METADATA"):
        continue
      target = stage / entry
      target.parent.mkdir(parents=True, exist_ok=True)
      shutil.copyfile(yaml.locate_file(entry), target)
    # resources.version reads the version from installed package metadata.
    info = stage / ("sma_ng-%s.dist-info" % version)
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: sma-ng\nVersion: %s\n" % version)
    (stage / "__main__.py").write_text(MAIN % commit)
    out.parent.mkdir(parents=True, exist_ok=True)
    zipapp.create_archive(stage, out, interpreter="/usr/bin/env python3", compressed=True)
  out.chmod(0o755)


def main(argv=None):
  parser = argparse.ArgumentParser(description="Build the client-only sma command")
  parser.add_argument("--out", type=Path, required=True, help="file to write")
  parser.add_argument("--commit", default="unknown", help="commit reported by `sma version`")
  args = parser.parse_args(argv)
  build(args.out, args.commit)
  return 0


if __name__ == "__main__":
  sys.exit(main())
