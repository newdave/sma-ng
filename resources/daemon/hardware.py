"""Which hardware backends this node has, and which backends the config needs probed (SMANG-140)."""

import threading

from converter import avcodecs
from resources.config_loader import ConfigLoader
from resources.config_schema import HWACCEL_ENCODERS
from resources.log import getLogger
from resources.yamlconfig import cfg_getpath

log = getLogger("DAEMON")

_DEFAULT_QSV_DEVICE = "/dev/dri/renderD128"
# The device name conversions give `-init_hw_device`, so the probe takes the same code path.
_DEVICE_NAME = "sma"


class NodeHardware:
  """Result of the startup hardware check, shared by the heartbeat and the workers.

  ``backends()`` is None until the check has finished: unknown, which is not the same as no hardware. A
  backend is advertised only when every probe of it passed. Results are kept with the binaries and devices
  they ran with, so a later check (a config reload) tries failed backends again and re-tests a passed backend
  only when one of those changed.
  """

  def __init__(self):
    self._lock = threading.Lock()
    self._probed = {}  # backend -> (passed, signature), in probe order
    self._complete = False
    self._cancelled = False
    # Held while a check runs, so a reload cannot start a second one beside the startup check.
    self.probe_lock = threading.Lock()

  def record(self, backend, passed, signature=None):
    """Store a result. *signature* is every binary and device it ran with (see ``needs_probe``)."""
    with self._lock:
      self._probed[backend] = (bool(passed), signature)

  def needs_probe(self, backend, signature=None):
    """True when *backend* was never tested, failed last time (retry), or passed with other binaries or devices."""
    with self._lock:
      known = self._probed.get(backend)
    return known is None or not known[0] or known[1] != signature

  def cancel(self):
    """Stop a running check before its next probe (the daemon is shutting down)."""
    with self._lock:
      self._cancelled = True

  def cancelled(self):
    with self._lock:
      return self._cancelled

  def complete(self):
    with self._lock:
      self._complete = True

  def probed(self):
    with self._lock:
      return {backend: ok for backend, (ok, _) in self._probed.items()}

  def backends(self):
    """The backends whose probe passed, or None while the first check is still running."""
    with self._lock:
      if not self._complete:
        return None
      return [b for b, (ok, _) in self._probed.items() if ok]

  def display(self):
    """The comma-joined passing backends, for the node's ``hwaccel`` display column."""
    return ",".join(self.backends() or [])


def _backends_in(video):
  """The backends a ``video`` block names: its ``gpu`` and any hardware-specific codec name."""
  found = []
  if video is None:
    return found
  gpu = (video.gpu or "").strip().lower()
  if gpu in HWACCEL_ENCODERS:
    found.append(gpu)
  for codec in video.codec or ():
    for backend in HWACCEL_ENCODERS:
      if backend in str(codec).lower() and backend not in found:
        found.append(backend)
  return found


def probe_targets(cfg, loader=None, logger=None):
  """What to test, as ``{backend: {(ffmpeg, device): [names]}}`` in probe order.

  A backend is listed when base or a profile uses it: through ``gpu`` or a hardware codec name in its merged
  config, or through ``requires-gpu``. Each user gets the binary (``converter.ffmpeg``) and device
  (``converter.hwdevices``) of its own merged config, because conversions apply a profile's overrides. Users
  with the same pair share one probe; *names* lists them (``base`` and profile names) for the warning.

  A profile that cannot be merged logs one warning and is skipped. A backend it requires maps to no pairs:
  there is nothing to test it with, so the caller treats that backend as failed.
  """
  loader = loader or ConfigLoader()
  logger = logger or log
  targets = {}
  untestable = []

  def add(backend, config, name):
    ffmpeg = cfg_getpath(getattr(config.converter, "ffmpeg", None)) or "ffmpeg"
    device = probe_device(backend, getattr(config.converter, "hwdevices", None))
    names = targets.setdefault(backend, {}).setdefault((ffmpeg, device), [])
    if name not in names:
      names.append(name)

  for backend in _backends_in(cfg.base.video):
    add(backend, cfg.base, "base")
  for name, overlay in (cfg.profiles or {}).items():
    try:
      merged = loader.apply_profile(cfg, name)
    except Exception as exc:
      logger.warning("Hardware check: profile %r could not be merged (%s); its hardware is not tested" % (name, type(exc).__name__))
      if overlay.requires_gpu:
        untestable.append(overlay.requires_gpu)
      continue
    used = _backends_in(merged.video)
    if overlay.requires_gpu and overlay.requires_gpu not in used:
      used.append(overlay.requires_gpu)
    for backend in used:
      add(backend, merged, name)
  for backend in untestable:
    targets[backend] = {}
  return targets


def profile_requirements(cfg):
  """``{profile: backend}`` for every profile that requires hardware; absent means any node."""
  return {name: overlay.requires_gpu for name, overlay in (cfg.profiles or {}).items() if overlay.requires_gpu}


def probe_device(backend, hwdevices):
  """The device a conversion would use for *backend*: ``converter.hwdevices[backend]``, else the same default.

  NVENC and VideoToolbox have no default (None): conversions then pass no device either.
  """
  configured = str((hwdevices or {}).get(backend) or "").strip()
  if configured:
    return configured
  if backend == "qsv":
    return _DEFAULT_QSV_DEVICE
  if backend == "vaapi":
    return avcodecs._default_vaapi_render_node()
  if backend == "vulkan":
    return avcodecs._DEFAULT_VULKAN_DEVICE
  return None


def probe_argv(backend, ffmpeg, device):
  """The ffmpeg command that test-encodes *backend* the way a conversion drives it (SMANG-140).

  Device options match ``MediaProcessor`` (``-qsv_device`` for QSV, ``-init_hw_device <backend>=sma:<device>``
  plus ``-filter_hw_device sma`` for the others) and VAAPI and Vulkan upload software frames first, as their
  filter chains do.
  """
  if backend == "qsv":
    device_opts = ["-qsv_device", device]
  elif device:
    device_opts = ["-init_hw_device", "%s=%s:%s" % (backend, _DEVICE_NAME, device), "-filter_hw_device", _DEVICE_NAME]
  else:
    device_opts = []
  upload = ["-vf", "format=nv12,hwupload"] if backend in ("vaapi", "vulkan") else []
  return [ffmpeg, "-hide_banner", "-loglevel", "error", *device_opts, "-f", "lavfi", "-i", "nullsrc", "-t", "0.1", *upload, "-c:v", HWACCEL_ENCODERS[backend], "-f", "null", "-"]
