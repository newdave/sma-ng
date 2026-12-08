"""Container health probe used by the Dockerfile HEALTHCHECK.

Exits 0 when the daemon answers /health with a 2xx status, 1 otherwise.
Usage: docker_healthcheck.py [port]  (default 8585, the port the image CMD binds).
"""

import sys
import urllib.request


def main(argv):
  port = argv[1] if len(argv) > 1 else "8585"
  try:
    with urllib.request.urlopen(f"http://localhost:{port}/health", timeout=5) as response:
      return 0 if 200 <= response.status < 300 else 1
  except Exception:
    return 1


if __name__ == "__main__":
  sys.exit(main(sys.argv))
