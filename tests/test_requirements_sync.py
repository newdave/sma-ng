"""Guard against drift between pyproject.toml (source of truth) and setup/requirements*.txt."""

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parent.parent


def _pyproject():
  with open(ROOT / "pyproject.toml", "rb") as f:
    return tomllib.load(f)["project"]


def _requirements(name):
  lines = (ROOT / "setup" / name).read_text().splitlines()
  return {ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")}


def test_requirements_txt_matches_core_plus_postgres():
  proj = _pyproject()
  expected = set(proj["dependencies"]) | set(proj["optional-dependencies"]["postgres"])
  assert _requirements("requirements.txt") == expected


def test_extra_requirement_files_match_extras():
  extras = _pyproject()["optional-dependencies"]
  for name, extra in [
    ("requirements-dev.txt", "dev"),
    ("requirements-openvino.txt", "openvino"),
  ]:
    assert _requirements(name) == set(extras[extra]), name


def test_docs_ui_dependency_declared_in_package_metadata():
  # resources/daemon/docs_ui.py imports mistune; `pip install .` must pull it in.
  assert any(d.startswith("mistune") for d in _pyproject()["dependencies"])


def _lock_pins(name):
  """Return {normalised name: (version, hash count)} for a pip-compile --generate-hashes lock."""
  text = (ROOT / "setup" / name).read_text().replace("\\\n", " ")
  pins = {}
  for line in text.splitlines():
    m = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;]+)", line)
    if m:
      pins[re.sub(r"[-_.]+", "-", m.group(1)).lower()] = (m.group(2), line.count("--hash=sha256:"))
  return pins


def test_image_lock_satisfies_requirements_and_is_hashed():
  # setup/requirements.lock feeds `pip install --require-hashes` in the Dockerfile; refresh it with
  # `mise run deps:lock` whenever requirements.txt changes.
  pins = _lock_pins("requirements.lock")
  assert pins
  for line in (ROOT / "setup" / "requirements.txt").read_text().splitlines():
    line = line.strip()
    if not line or line.startswith("#"):
      continue
    req = Requirement(line)
    name = re.sub(r"[-_.]+", "-", req.name).lower()
    assert name in pins, f"{req.name} missing from setup/requirements.lock (run: mise run deps:lock)"
    assert req.specifier.contains(Version(pins[name][0]), prereleases=True), f"{req.name} lock {pins[name][0]} violates {req.specifier}"
  assert all(hashes >= 1 for _, hashes in pins.values())


def test_build_lock_pins_pip_setuptools_wheel():
  pins = _lock_pins("requirements-build.lock")
  assert {"pip", "setuptools", "wheel"} <= set(pins)
  assert all(hashes >= 1 for _, hashes in pins.values())
