#!/bin/sh
# Read changed file paths (one per line) on stdin; exit 0 when any of them
# changes what the Docker image ships or how it is built, 1 otherwise.
#
# Image-affecting: the application (top-level *.py entrypoints and the converter,
# resources, autoprocess and triggers packages with their assets), docker/, the
# webhook script, pyproject.toml, mise.toml (image Python version), .dockerignore
# and the image workflow itself. Only the runtime part of setup/ and scripts/ counts:
#   setup/   requirements.txt, requirements-openvino.txt and the requirements*.lock files, the three seeded samples, sma-host.sh, sma-healthcheck.sh, post_process/
#   scripts/ detect-gpu.sh (entrypoint), probe-hw.py (daemon), local-config.py (webhook),
#            prepare_models.py (OpenVINO models; kept when unsure)
# Repo tooling (plane*, wiki_sync, _lib, ci-*, setup/local.yml.sample, ...) never
# reaches a running container, so it does not rebuild the image. Tests, docs,
# planning files and agent tooling never change the image either.
# When unsure whether a path is used at runtime, list it above (include).
#
# With two arguments (BASE HEAD), diff those commits instead of reading stdin.
# A pyproject.toml change that only edits its `version = ` line is a
# release-please bump: release.yml already builds that release's image, so the
# bump alone does not rebuild the main image.
set -eu

if [ $# -eq 2 ]; then
  files=$(git diff --name-only "$1" "$2")
  if ! git diff -U0 "$1" "$2" -- pyproject.toml |
    grep -E '^[-+]' | grep -vE '^(\+\+\+|---) ' | grep -qvE '^[-+]version = '; then
    files=$(printf '%s\n' "$files" | grep -vx 'pyproject.toml' || true)
  fi
  printf '%s\n' "$files" | "$0"
  exit
fi

grep -vE '^(tests|docs|\.claude|\.agents|\.codex|\.omnigent|\.windsurf)/' |
  grep -qE '^[^/]+\.py$|^(converter|resources|autoprocess|triggers|docker)/|^setup/(requirements(-openvino)?\.txt|requirements(-build)?\.lock|sma-ng\.yml\.sample|daemon\.env\.sample|custom\.py\.sample|sma-host\.sh|sma-healthcheck\.sh|post_process/)|^scripts/(detect-gpu\.sh|probe-hw\.py|local-config\.py|prepare_models\.py)$|^(sma-webhook\.sh|pyproject\.toml|mise\.toml|\.dockerignore|\.github/workflows/docker\.yml)$'
