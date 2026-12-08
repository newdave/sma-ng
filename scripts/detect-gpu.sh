#!/usr/bin/env bash
set -euo pipefail

if [ "$(uname)" = "Darwin" ]; then
  brand=$(sysctl -n machdep.cpu.brand_string 2>/dev/null || true)
  case "$brand" in
    *[Aa]pple*) echo videotoolbox ;;
    *) echo software ;;
  esac
  exit 0
fi

if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then
  echo nvenc
  exit 0
fi

# Intel QSV: vainfo must succeed and confirm an Intel driver is active.
# Checking /sys/module/i915 alone is unreliable on KVM hosts where i915 is
# loaded for management but only bochs virtual video is exposed to the guest.
# Capture the output first: `vainfo | grep -q` can return 141 (SIGPIPE) under pipefail.
if command -v vainfo >/dev/null 2>&1; then
  vainfo_out=$(vainfo 2>&1 || true)
  case "$vainfo_out" in
    *[Ii][Nn][Tt][Ee][Ll]*)
      echo qsv
      exit 0
      ;;
  esac
fi

# Generic VAAPI (AMD, older Intel i965): render node accessible and vainfo passes.
if [ -e /dev/dri/renderD128 ] && command -v vainfo >/dev/null 2>&1 && vainfo >/dev/null 2>&1; then
  echo vaapi
  exit 0
fi

echo software
