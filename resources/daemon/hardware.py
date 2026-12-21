"""Which hardware backends this node has, and which backends the config needs probed (SMANG-140)."""

import threading

from resources.config_schema import HWACCEL_ENCODERS


class NodeHardware:
  """Result of the startup hardware check, shared by the heartbeat and the workers.

  ``backends()`` is None until the check has finished: unknown, which is not the same as no hardware. A
  backend is advertised only when its probe passed. Probe results are kept, so a later reload only
  probes the backends it has not tested yet.
  """

  def __init__(self):
    self._lock = threading.Lock()
    self._probed = {}  # backend -> True when its probe passed, in probe order
    self._complete = False

  def record(self, backend, passed):
    with self._lock:
      self._probed[backend] = bool(passed)

  def complete(self):
    with self._lock:
      self._complete = True

  def probed(self):
    with self._lock:
      return dict(self._probed)

  def backends(self):
    """The backends whose probe passed, or None while the first check is still running."""
    with self._lock:
      if not self._complete:
        return None
      return [b for b, ok in self._probed.items() if ok]

  def display(self):
    """The comma-joined passing backends, for the node's ``hwaccel`` display column."""
    return ",".join(self.backends() or [])


def hardware_to_probe(cfg):
  """Backends the loaded config mentions, in probe order: ``gpu`` of base and every profile, any
  hardware-specific codec name, and every backend a profile requires."""
  found = []

  def add(name):
    if name in HWACCEL_ENCODERS and name not in found:
      found.append(name)

  def scan(video):
    if video is None:
      return
    add((video.gpu or "").strip().lower())
    for codec in video.codec or ():
      for backend in HWACCEL_ENCODERS:
        if backend in str(codec).lower():
          add(backend)

  scan(cfg.base.video)
  for overlay in (cfg.profiles or {}).values():
    scan(overlay.video)
  for overlay in (cfg.profiles or {}).values():
    add(overlay.requires_gpu)
  return found


def profile_requirements(cfg):
  """``{profile: backend}`` for every profile that requires hardware; absent means any node."""
  return {name: overlay.requires_gpu for name, overlay in (cfg.profiles or {}).items() if overlay.requires_gpu}
