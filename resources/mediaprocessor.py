"""
Core media processing pipeline for SMA-NG.

Provides the MediaProcessor class which orchestrates the full conversion
workflow: source validation, FFmpeg option generation, conversion, metadata
tagging, file placement, and post-processing notifications.
"""

import copy
import json
import logging
import os
import re
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import NamedTuple

from autoprocess import autoscan, plex
from autoprocess import emby as emby_refresh
from autoprocess import jellyfin as jellyfin_refresh


class _VideoPlan(NamedTuple):
  """Video stream decisions threaded through the ``_select_video_codec`` stages.

  Each stage returns a copy with its own fields filled in via ``_replace``;
  fields a later stage owns stay ``None`` until then.
  """

  vcodec: str
  vdebug: str
  vbitrate_estimate: object
  vbitrate_unknown: bool
  vbitrate: object
  analyzer_max_bitrate: object
  effective_vmaxbitrate: object
  vwidth: object
  vheight: object
  dims_override: object
  vlevel: object
  vprofile: object
  vmaxrate: object = None
  vbufsize: object = None
  profile_match: object = None
  vfilter: object = None
  vpreset: object = None
  vparams: object = None
  vlook_ahead_depth: object = None
  vglobal_quality: object = None
  vb_frames: object = None
  vref_frames: object = None
  vpix_fmt: object = None
  source_bit_depth: int = 0
  bit_depth: int = 0
  vfps: object = None
  dv_p5_copy: bool = False


class _AudioPlan(NamedTuple):
  """Audio stream decisions threaded through the ``_process_audio_stream`` stages."""

  acodec: str
  audio_channels: int
  abitrate: object
  avbr: object
  aprofile: object
  adebug: str
  afilter: object
  asample: object
  adisposition: object = None
  absf: object = None
  atmos_extra_copy: bool = False


class InsufficientOutputSpace(Exception):
  """Raised by ``MediaProcessor.process`` when the configured ``output_dir``
  doesn't have enough free space to hold ``input_size * output_dir_ratio``.

  Surfaces a loud, distinct failure for CLI users instead of the legacy
  behavior of silently routing the output next to the source. The daemon
  worker pre-flights the same gate before invoking the subprocess, so it
  should never see this raise in practice.
  """

  def __init__(self, output_dir, needed_bytes=None, free_bytes=None):
    self.output_dir = output_dir
    self.needed_bytes = needed_bytes
    self.free_bytes = free_bytes
    super().__init__("Insufficient free space in output_dir=%s (needed=%s, free=%s)" % (output_dir, needed_bytes, free_bytes))


def _recorded_duration(stream):
  """Return the seconds in a stream's Matroska DURATION tag (HH:MM:SS.fraction), or None."""
  match = re.fullmatch(r"(\d+):(\d\d):(\d\d(?:\.\d+)?)", str((getattr(stream, "metadata", None) or {}).get("duration", "")))
  return int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3]) if match else None


def _matches_recorded_duration(source_info, out_info, out_video):
  """True when the output is as long as the source's audio and video streams, whose container overstates them.

  Only the durations the muxer recorded when it wrote the source count. Reading where the source's packets
  end would also accept a damaged source, whose truncated output must never replace it.
  """
  video = [d for s in source_info.streams if s.type == "video" and s not in source_info.cover_art and (d := _recorded_duration(s))]
  audio = [d for s in source_info.streams if s.type == "audio" and (d := _recorded_duration(s))]
  if not video or not out_video.duration or out_info.format.duration > source_info.format.duration:
    return False
  pairs = ((out_video.duration, video[0]), (out_info.format.duration, max(video + audio)))
  return all(abs(out - src) <= max(src * OUTPUT_DURATION_TOLERANCE, OUTPUT_DURATION_MIN_SLACK) for out, src in pairs)


def _strip_hw_decoder_from_preopts(preopts):
  """Return *preopts* with any `-vcodec <name>` (or `-c:v <name>`) pair
  removed, or ``None`` if no such pair was present.

  Used to retry a failed conversion with software input decoding when
  the hardware decoder ffmpeg lists in its build (e.g. ``av1_qsv``)
  isn't actually supported by the GPU at runtime. Only strips the FIRST
  occurrence — preopts is the input-side option block, so multiple
  ``-vcodec`` entries shouldn't appear there.
  """
  if not preopts:
    return None
  out = list(preopts)
  for i, tok in enumerate(out):
    if tok in ("-vcodec", "-c:v") and i + 1 < len(out):
      del out[i : i + 2]
      return out
  return None


_QSV_INPUT_PIPELINE_FLAGS = (
  "-hwaccel",
  "-hwaccel_output_format",
  "-extra_hw_frames",
  "-init_hw_device",
  "-filter_hw_device",
  "-hwaccel_device",
  "-hwaccel_flags",
  "-qsv_device",
  "-vaapi_device",
)


def _strip_qsv_input_pipeline_from_preopts(preopts):
  """Return *preopts* with QSV input-pipeline flags removed, or ``None``
  if nothing was stripped.

  Removes ``-hwaccel``, ``-hwaccel_output_format``, ``-extra_hw_frames``,
  ``-init_hw_device``, ``-filter_hw_device``, ``-hwaccel_device``, and
  ``-qsv_device`` flag/value pairs. Also strips a leading
  ``-vcodec``/``-c:v`` pair so the input is fully decoded in software.
  Used as the second retry tier when even software decode + QSV encoder
  is unstable on the GPU (e.g. 4K HDR10+ HEVC on weaker iGPUs). Stripping
  ``-qsv_device`` matters even when the encoder swap is the proximate
  fix: ffmpeg parses globals before opening any input, so a stale
  ``-qsv_device /dev/dri/renderD128`` makes the software fallback abort
  with "Error parsing global options: Input/output error" whenever the
  render device init itself is failing — masking the real host issue.
  """
  if not preopts:
    return None
  out = list(preopts)
  changed = False
  i = 0
  while i < len(out):
    if out[i] in _QSV_INPUT_PIPELINE_FLAGS and i + 1 < len(out):
      del out[i : i + 2]
      changed = True
      continue
    if out[i] in ("-vcodec", "-c:v") and i + 1 < len(out):
      del out[i : i + 2]
      changed = True
      continue
    i += 1
  return out if changed else None


# FFmpeg 9.1 fftools options that take NO argument: the OPT_TYPE_BOOL options
# and the argument-less OPT_TYPE_FUNC options in fftools/ffmpeg_opt.c and
# opt_common.h. Booleans also accept a ``no`` prefix (``-nostdin``). Every
# other option, including codec/format AVOptions, takes exactly one value.
# Limitation: an option added after 9.1 with no argument is treated as
# value-taking, so a -vsync right after it is left alone (fails safe).
_FFMPEG_NOARG_OPTIONS = frozenset(
  {
    "L", "accurate_seek", "an", "auto_conversion_filters", "autorotate", "autoscale", "benchmark", "benchmark_all",
    "bitexact", "bsfs", "buildconf", "codecs", "colors", "copy_unknown", "copyinkf", "copyts", "debug_ts", "decoders",
    "demuxers", "devices", "display_hflip", "display_vflip", "dispositions", "dn", "dump", "encoders", "filters",
    "find_stream_info", "fix_sub_duration", "fix_sub_duration_heartbeat", "force_fps", "formats", "h", "help", "hex",
    "hide_banner", "hwaccels", "ignore_unknown", "layouts", "license", "muxers", "n", "pix_fmts", "print_graphs",
    "protocols", "psnr", "re", "recast_media", "report", "sample_fmts", "seek_timestamp", "shortest", "sinks", "sn", "sources", "start_at_zero",
    "stats", "stdin", "version", "vn", "vstats", "xerror", "y",
  }
)  # fmt: skip


def _fps_mode_flag_indices(tokens):
  """Indices of real ``-vsync`` / ``-fps_mode[:spec]`` flags in *tokens* that have an operand.

  Walks *tokens* in option position, so the operand of a value-taking option
  (e.g. the filename after ``-dump_attachment:t``) is never read as a flag."""
  found = []
  i, n = 0, len(tokens)
  while i < n:
    tok = str(tokens[i])
    if tok in ("-vsync", "-fps_mode") or tok.startswith("-fps_mode:"):
      if i + 1 < n:
        found.append(i)
      i += 2
    elif tok.startswith("-") and len(tok) > 1:
      name = tok[1:].split(":", 1)[0]
      noarg = name in _FFMPEG_NOARG_OPTIONS or (name.startswith("no") and name[2:] in _FFMPEG_NOARG_OPTIONS)
      i += 1 if noarg else 2
    else:
      i += 1
  return found


# Hardware encoder (SMA codec name) -> software encoder of the same family,
# used by the last-resort ``full_sw`` tier. Covers every hardware encoder
# family SMA-NG can emit (QSV, VAAPI, NVENC, VideoToolbox, V4L2 M2M).
# ``h264_omx`` is absent on purpose: FFmpeg 9 removed OpenMAX, so it is a
# libx264 alias (``OMXH264Codec``) and already runs as a software encode.
# AV1 maps to SVT-AV1: libaom (``av1``) is an order of magnitude slower and
# would turn a rescued 4K job into a multi-day encode.
_HW_CODEC_TO_SW = {
  # Intel QSV
  "h264qsv": "h264",
  "h265qsv": "h265",
  "hevc_qsv": "h265",
  "hevcqsvpatched": "h265",
  "av1qsv": "svtav1",
  "vp9qsv": "vp9",
  "vp9_qsv": "vp9",
  # VAAPI
  "h264vaapi": "h264",
  "h264_vaapi": "h264",
  "h265vaapi": "h265",
  "hevc_vaapi": "h265",
  "av1vaapi": "svtav1",
  "av1_vaapi": "svtav1",
  # Vulkan Video
  "h264vulkan": "h264",
  "h264_vulkan": "h264",
  "h265vulkan": "h265",
  "hevc_vulkan": "h265",
  "av1vulkan": "svtav1",
  "av1_vulkan": "svtav1",
  # NVENC
  "h264_nvenc": "h264",
  "h264_nvenc_cuda": "h264",
  "h265_nvenc": "h265",
  "hevc_nvenc": "h265",
  "h265_nvenc_cuda": "h265",
  "hevc_nvenc_cuda": "h265",
  "hevc_nvenc_patched": "h265",
  "av1nvenc": "svtav1",
  "av1_nvenc": "svtav1",
  # VideoToolbox
  "h264_videotoolbox": "h264",
  "h265_videotoolbox": "h265",
  "hevc_videotoolbox": "h265",
  # V4L2 M2M
  "h264_v4l2m2m": "h264",
  "hevc_v4l2m2m": "h265",
}

# Video option keys that only mean something to a hardware encoder. The
# software codecs ignore unknown keys, but ``device``/``decode_device`` make
# a VAAPI/NVENC codec emit ``-filter_hw_device``/``hwupload`` and
# ``global_quality`` would otherwise be dropped silently anyway.
_HW_ONLY_VIDEO_KEYS = ("qsv_pix_fmt", "vaapi_pix_fmt", "device", "decode_device", "global_quality", "look_ahead_depth")

_X26X_PRESETS = frozenset({"ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow", "placebo"})

# Hardware surface pixel formats -> CPU planar equivalent for software encode.
_HW_SURFACE_TO_SW_PIX_FMT = {
  "nv12": "yuv420p",
  "p010le": "yuv420p10le",
  "p010": "yuv420p10le",
  "p016le": "yuv420p10le",
}

# Pseudo pixel formats that only name a hardware frame pool.
_HW_FRAME_FORMATS = frozenset({"vaapi", "qsv", "cuda", "videotoolbox", "vulkan", "drm_prime", "opencl", "d3d11", "dxva2_vld"})

# Hardware filter-name suffixes. Any segment with one of these suffixes (or a
# bridge filter below) cannot run without a device context.
_HW_FILTER_SUFFIXES = ("_qsv", "_vaapi", "_cuda", "_npp", "_opencl", "_vulkan", "_videotoolbox", "_vt")
_HW_BRIDGE_FILTERS = frozenset({"hwmap", "hwupload", "hwupload_cuda", "hwdownload"})
_HW_DEINTERLACE_TO_SW = {
  "deinterlace_qsv": "yadif",
  "deinterlace_vaapi": "yadif",
  "yadif_cuda": "yadif",
  "yadif_videotoolbox": "yadif",
  "bwdif_cuda": "bwdif",
  "bwdif_vulkan": "bwdif",
}


def _first_attempt_tier(preopts, options):
  """Label the first ladder attempt for the ``ffmpeg.attempts`` event.

  ``copy`` for a stream-copy video remux, ``sw`` for a software video encoder
  with no hardware decode in *preopts*, otherwise ``hw``.
  """
  video = (options or {}).get("video")
  codec = video.get("codec") if isinstance(video, dict) else None
  if isinstance(codec, (list, tuple)):
    codec = codec[0] if codec else None
  if codec == "copy":
    return "copy"
  if codec and codec not in _HW_CODEC_TO_SW and "-hwaccel" not in (preopts or []):
    return "sw"
  return "hw"


_ENCODER_BACKEND_MARKERS = ("qsv", "vaapi", "nvenc", "vulkan", "videotoolbox", "amf")


def _resolve_encoder(options):
  """Return ``(encoder_name, encoder_backend)`` for a convert *options* dict.

  The name is the configured video codec (head of a fallback chain); the
  backend is one of the ``metrics_prom.ENCODER_BACKENDS`` labels. Both are
  ``None`` when *options* carries no video codec.
  """
  video = options.get("video") if isinstance(options, dict) else None
  codec = video.get("codec") if isinstance(video, dict) else None
  if isinstance(codec, list):
    codec = codec[0] if codec else None
  if not codec or not isinstance(codec, str):
    return None, None
  if codec == "copy":
    return codec, "copy"
  lowered = codec.lower()
  for backend in _ENCODER_BACKEND_MARKERS:
    if backend in lowered:
      return codec, backend
  return codec, "software"


def _swap_hw_codec_to_sw(options):
  """Swap a hardware video encoder in *options* to its software equivalent.

  Returns the original codec name on success (so the caller can log the
  swap), or ``None`` if the options dict didn't carry a known hardware
  encoder. Mutates *options* in place by replacing
  ``options['video']['codec']`` (list head only for fallback chains) and
  removing hardware-only keys (surface pix_fmt aliases, device bindings,
  ICQ ``global_quality``).
  """
  if not options or not isinstance(options.get("video"), dict):
    return None
  video = options["video"]
  codec = video.get("codec")
  if not codec:
    return None
  if isinstance(codec, list):
    # codec list is a fallback chain; rewrite first entry only
    head = codec[0] if codec else None
    if head is None:
      return None
    sw = _HW_CODEC_TO_SW.get(head)
    if not sw:
      return None
    video["codec"] = [sw] + list(codec[1:])
    original = head
  else:
    sw = _HW_CODEC_TO_SW.get(codec)
    if not sw:
      return None
    video["codec"] = sw
    original = codec
  for key in _HW_ONLY_VIDEO_KEYS:
    video.pop(key, None)
  return original


def _sw_pix_fmt(fmt):
  """Map a hardware surface format to its CPU equivalent; ``None`` for frame-pool pseudo formats."""
  if not fmt:
    return None
  if fmt in _HW_FRAME_FORMATS:
    return None
  return _HW_SURFACE_TO_SW_PIX_FMT.get(fmt, fmt)


def _rewrite_options_for_full_sw(options):
  """Strip every hardware-only element from *options* for the ``full_sw`` tier.

  Must run after :func:`_swap_hw_codec_to_sw`. Mutates ``options['video']``:

  - Hardware scale filters (``vpp_qsv``, ``scale_qsv``, ``scale_vaapi``,
    ``scale_cuda``, ``scale_npp``, ``scale_vt``) become a software
    ``scale=W:H`` when they carried dimensions; their ``format=`` pin becomes
    a CPU ``format=`` (``nv12`` -> ``yuv420p``, ``p010le`` -> ``yuv420p10le``).
  - Bridge filters (``hwmap``, ``hwupload``, ``hwdownload``) are dropped, as
    are ``format=`` tokens naming a hardware frame pool (``vaapi``, ``cuda``).
  - Hardware deinterlacers map to ``yadif``/``bwdif``; any other hardware-only
    filter (``tonemap_vaapi`` etc.) is dropped.
  - Hardware-encoder ``params`` (``-flag value`` tokens such as ``-low_power``)
    are dropped: the software encoders take ``x26x-params`` ``key=value``
    strings and would reject them. An x26x-style string is kept.
  - Non-x26x presets (``p1``..``p7``) and tunes (``hq``/``ll``) are dropped.
  - A hardware surface ``pix_fmt`` is mapped to its CPU name.

  Returns a list of human-readable notes describing what was dropped or
  rewritten (empty when nothing changed) for the caller's log line.
  """
  notes: list[str] = []
  if not options or not isinstance(options.get("video"), dict):
    return notes
  video = options["video"]

  segments: list[str] = []
  for name, args, raw in parse_filter_segments(video.get("filter")):
    if name in _HW_BRIDGE_FILTERS:
      notes.append("dropped %s" % raw)
      continue
    if name == "format":
      _, _, argstr = raw.partition("=")
      fmts = [f for f in (_sw_pix_fmt(x.strip()) for x in argstr.replace("pix_fmts=", "").split("|")) if f]
      if fmts:
        new = "format=%s" % "|".join(dict.fromkeys(fmts))
        if new != raw:
          notes.append("%s -> %s" % (raw, new))
        segments.append(new)
      else:
        notes.append("dropped %s" % raw)
      continue
    if name in _HW_DEINTERLACE_TO_SW:
      segments.append(_HW_DEINTERLACE_TO_SW[name])
      notes.append("%s -> %s" % (raw, _HW_DEINTERLACE_TO_SW[name]))
      continue
    if name in ("vpp_qsv", "scale_qsv", "scale_vaapi", "scale_cuda", "scale_npp", "scale_vt"):
      w, h = args.get("w") or args.get("width"), args.get("h") or args.get("height")
      positional = [p for p in raw.partition("=")[2].split(":") if p and "=" not in p]
      if not (w and h) and len(positional) >= 2:
        w, h = positional[0], positional[1]
      replacement = []
      if w and h:
        replacement.append("scale=%s:%s" % (w, h))
      sw_fmt = _sw_pix_fmt(args.get("format"))
      if sw_fmt:
        replacement.append("format=%s" % sw_fmt)
      segments.extend(replacement)
      notes.append("%s -> %s" % (raw, ",".join(replacement) or "(dropped)"))
      continue
    if name.endswith(_HW_FILTER_SUFFIXES):
      notes.append("dropped %s" % raw)
      continue
    segments.append(raw)
  if video.get("filter"):
    video["filter"] = ",".join(segments) or None

  params = video.get("params")
  if params and str(params).lstrip().startswith("-"):
    notes.append("dropped hw codec-parameters")
    video["params"] = None

  preset = video.get("preset")
  if preset and str(preset) not in _X26X_PRESETS:
    notes.append("dropped preset %s" % preset)
    video.pop("preset", None)
  tune = video.get("tune")
  if tune and str(tune) in ("hq", "ll", "ull", "lossless"):
    notes.append("dropped tune %s" % tune)
    video.pop("tune", None)

  pix = video.get("pix_fmt")
  if pix:
    sw_pix = _sw_pix_fmt(pix)
    if sw_pix != pix:
      notes.append("pix_fmt %s -> %s" % (pix, sw_pix))
      if sw_pix:
        video["pix_fmt"] = sw_pix
      else:
        video.pop("pix_fmt", None)
  return notes


_QSV_TO_VAAPI_CODEC_MAP = {
  "h264qsv": "h264_vaapi",
  "hevc_qsv": "hevc_vaapi",
  "h265qsv": "hevc_vaapi",
  "av1qsv": "av1_vaapi",
  "hevcqsvpatched": "hevc_vaapi",
}


# QSV-only flags stripped from the parent params before the hw_alt VAAPI swap:
# ``_QSV_ONLY_CODEC_FLAGS`` is ``converter.avcodecs.QSV_ONLY_HW_FLAGS`` plus
# ``-global_quality``, ``-low_power`` and ``-async_depth``, assigned below the
# converter import. Those three are valid on VAAPI, but the parent values were
# tuned for QSV: the swap re-maps the ICQ value itself and lets only the
# explicit ``vaapi.*`` overlay set ``-low_power`` / ``-async_depth`` (hw_alt has
# no fallback after it, so an unsupported flag would fail the transcode).


# Name of the VAAPI hardware device context shared between the hw_alt tier's
# preopts (``-init_hw_device vaapi=<name>:<node>``) and the swapped VAAPI
# encoder (``-filter_hw_device <name>``). Both sides MUST agree: the encoder
# references this already-initialised device instead of re-initialising it,
# otherwise ffmpeg aborts with "named device already exists".
_VAAPI_HWMAP_DEVICE_NAME = "vaapi0"


def _strip_qsv_only_flags(params_str):
  """Return *params_str* with QSV-only encoder flags (and their values) removed.

  The hevc_vaapi / h264_vaapi encoders reject several flags that are only
  valid for, or tuned for, the QSV encoder family (e.g. ``-extbrc``,
  ``-global_quality``, ``-low_power``, ``-look_ahead_depth``). Strip them before passing the parent
  ``codec-parameters`` string through to a VAAPI encoder in the hw_alt tier.

  Returns the cleaned string (whitespace-collapsed). Empty input returns ``""``.
  """
  if not params_str:
    return ""
  tokens = params_str.split()
  out: list[str] = []
  i = 0
  while i < len(tokens):
    tok = tokens[i]
    if tok in _QSV_ONLY_CODEC_FLAGS:
      # Skip this flag and its value, but only when the next token is a
      # value: a following flag (``-extbrc -preset slow``) must survive.
      i += 2 if i + 1 < len(tokens) and not tokens[i + 1].startswith("-") else 1
      continue
    out.append(tok)
    i += 1
  return " ".join(out)


def _swap_qsv_codec_to_vaapi(options, vaapi_overlay):
  """Swap a QSV video encoder in *options* to its VAAPI equivalent.

  Mirrors :func:`_swap_hw_codec_to_sw`. Returns the original codec name on
  success (so the caller can log the swap), or ``None`` if the options dict
  didn't carry a known QSV encoder. Mutates *options* in place:

  - ``options['video']['codec']`` is rewritten (list head only for fallback chains).
  - ``qsv_pix_fmt`` is popped (only meaningful for ``scale_qsv``).
  - ``params`` has QSV-only flags stripped and the operator's overlay
    ``codec_parameters`` appended.
  - Scalar overlay fields (``preset``, ``b_frames``, ``ref_frames``,
    ``look_ahead_depth``) win when they're non-sentinel.
  - ``global_quality`` from source or overlay maps to ``-rc_mode CQP -qp N``
    on the VAAPI params line (QSV ICQ has no direct VAAPI equivalent); for
    av1_vaapi it stays ``global_quality`` and the encoder emits
    ``-rc_mode CQP -global_quality <qindex>``.
  """
  if not options or not isinstance(options.get("video"), dict):
    return None
  video = options["video"]
  codec = video.get("codec")
  if not codec:
    return None
  if isinstance(codec, list):
    head = codec[0] if codec else None
    if head is None:
      return None
    vaapi_codec = _QSV_TO_VAAPI_CODEC_MAP.get(head)
    if not vaapi_codec:
      return None
    video["codec"] = [vaapi_codec] + list(codec[1:])
    original = head
  else:
    vaapi_codec = _QSV_TO_VAAPI_CODEC_MAP.get(codec)
    if not vaapi_codec:
      return None
    video["codec"] = vaapi_codec
    original = codec

  video.pop("qsv_pix_fmt", None)

  # The hw_alt preopts init the VAAPI device via
  # ``_rewrite_qsv_preopts_for_vaapi_encode`` (name ``vaapi0``). Point the
  # encoder at that existing device so it emits ``-filter_hw_device vaapi0``
  # rather than a second ``-init_hw_device vaapi=vaapi0:...`` (which ffmpeg
  # rejects as "named device already exists").
  video["device"] = _VAAPI_HWMAP_DEVICE_NAME

  overlay = vaapi_overlay or {}

  # Strip QSV-only flags from parent params, then append overlay params.
  parent_params = video.get("params") or ""
  cleaned = _strip_qsv_only_flags(parent_params)
  overlay_params = overlay.get("codec_parameters", "") or ""
  if overlay_params:
    # The overlay wins: drop parent flags it re-sets so none is emitted twice.
    overlay_flags = frozenset(t for t in overlay_params.split() if t.startswith("-") and not t[1:2].isdigit())
    cleaned = " ".join(_drop_flag_pairs(cleaned.split(), overlay_flags))
    cleaned = ((cleaned.rstrip() + " " + overlay_params.lstrip()).strip()) if cleaned else overlay_params.strip()

  # global_quality (QSV ICQ) → -rc_mode CQP -qp N on VAAPI (if not already overridden).
  # av1_vaapi has no -qp: hand the value to the encoder, which emits
  # -rc_mode CQP -global_quality <qindex>.
  ov_gq = overlay.get("global_quality", 0) or 0
  src_gq = video.pop("global_quality", 0) or 0
  effective_q = ov_gq if ov_gq > 0 else src_gq
  if effective_q > 0 and not video.get("bitrate") and "-rc_mode" not in cleaned:
    if vaapi_codec == "av1_vaapi":
      video["global_quality"] = effective_q
    else:
      cleaned = ((cleaned.rstrip() + " ") if cleaned else "") + "-rc_mode CQP -qp %d" % effective_q

  video["params"] = cleaned or None

  # Scalar overlay (sentinel-fallback).
  for field, sentinel in (("preset", ""), ("b_frames", -1), ("ref_frames", -1), ("look_ahead_depth", 0)):
    ov_val = overlay.get(field, sentinel)
    if ov_val != sentinel:
      video[field] = ov_val

  return original


def _rewrite_qsv_preopts_for_vaapi_encode(preopts):
  """Return *preopts* extended with VAAPI device init for the hw_alt tier.

  Preserves every QSV decode preopt (``-hwaccel qsv``,
  ``-hwaccel_output_format qsv``, ``-qsv_device``, ``-vcodec hevc_qsv``)
  so the QSV decoder keeps working in the hybrid pipeline. Appends only
  ``-init_hw_device vaapi=vaapi0:<device>`` so the VAAPI encoder has its
  device context after the QSV decode is set up.

  Deliberately does NOT emit ``-filter_hw_device``: that is a single global
  slot and the swapped VAAPI encoder already emits ``-filter_hw_device
  vaapi0`` (its ``device`` is pinned to ``vaapi0`` by
  :func:`_swap_qsv_codec_to_vaapi`). Emitting it here too makes ffmpeg abort
  with "Only one filter device can be used".

  Idempotent: if ``-init_hw_device vaapi=...`` is already present, returns
  the input unchanged. The render-node path is sourced from the existing
  ``-qsv_device`` token, falling back to the first available render node
  (``/dev/dri/renderD128`` when present).
  """
  if not preopts:
    return preopts
  out = list(preopts)
  device = _default_vaapi_render_node()
  for i, tok in enumerate(out):
    if tok == "-qsv_device" and i + 1 < len(out):
      device = out[i + 1]
      break
  # Idempotency check: any existing vaapi init_hw_device pair?
  for i, tok in enumerate(out):
    if tok == "-init_hw_device" and i + 1 < len(out) and "vaapi" in out[i + 1]:
      return out
  out.extend(
    [
      "-init_hw_device",
      "vaapi=%s:%s" % (_VAAPI_HWMAP_DEVICE_NAME, device),
    ]
  )
  return out


def _rewrite_qsv_filter_for_vaapi_encode(options):
  """Rewrite the video filter chain for the hw_alt hybrid tier (QSV decode,
  VAAPI encode).

  The QSV decoder's output frames are mapped onto the VAAPI device with
  ``hwmap=derive_device=vaapi``. A QSV-only filter (``vpp_qsv`` /
  ``scale_qsv``) CANNOT run downstream of that bridge — it would receive
  VAAPI frames and abort graph init (ffmpeg 8.x: ``Task finished with
  error code: -17 (File exists)`` followed by "Could not open encoder
  before EOF"; job 22893). Each QSV segment is therefore translated into
  an equivalent ``scale_vaapi`` placed after the bridge, preserving any
  folded downscale (``w``/``h``) and the surface-format pin (``format=``).

  Also pops ``pix_fmt`` so the swapped VAAPI codec doesn't emit its
  software upload chain (``format=...,hwupload``) for frames that are
  already hardware surfaces; when the QSV filter carried no format pin
  the popped pix_fmt is folded into ``scale_vaapi=format=...`` instead
  (CPU planar names map to surface names, e.g. yuv420p10le -> p010le).
  Operator-configured downscale (``width``/``height`` on the stream) is
  likewise popped and folded into the ``scale_vaapi`` target — the VAAPI
  codec's own scale path is suppressed by the hwmap bridge, so leaving it
  on the stream would silently ship the output at source resolution.

  Mutates *options* in place. Creates the filter chain if absent.
  Idempotent: a second call with the same options is a no-op.
  """
  if not options or not isinstance(options.get("video"), dict):
    return
  video = options["video"]
  existing = video.get("filter") or ""
  bridge = "hwmap=derive_device=vaapi"
  if bridge in existing:
    # Already rewritten (or an operator-supplied bridge): leave pix_fmt
    # and width/height untouched so nothing is consumed without being
    # folded into the chain.
    return
  pix = video.pop("pix_fmt", None)
  target_w = video.pop("width", None)
  target_h = video.pop("height", None)
  scale_kv: dict[str, str] = {}
  passthrough: list[str] = []
  for name, args, raw in parse_filter_segments(existing):
    if name in ("vpp_qsv", "scale_qsv"):
      scale_kv.update({key: val for key, val in args.items() if key in ("w", "h", "format")})
      continue
    passthrough.append(raw)
  # Operator downscale wins over any harvested vpp_qsv dims (those carry
  # the same folded downscale target).
  if target_w and target_h:
    scale_kv["w"], scale_kv["h"] = str(target_w), str(target_h)
  elif target_w:
    scale_kv["w"], scale_kv["h"] = str(target_w), "trunc(ow/a/2)*2"
  elif target_h:
    scale_kv["w"], scale_kv["h"] = "trunc((oh*a)/2)*2", str(target_h)
  if "format" not in scale_kv and isinstance(pix, str) and pix:
    scale_kv["format"] = _QSV_SURFACE_FMT_MAP.get(pix, pix)
  segments = [bridge]
  if scale_kv:
    segments.append("scale_vaapi=" + ":".join("%s=%s" % (key, scale_kv[key]) for key in ("w", "h", "format") if key in scale_kv))
  segments.extend(passthrough)
  video["filter"] = ",".join(segments)


# Decode-side QSV flags that must be dropped to fall back to software
# decoding while keeping a hardware *encoder*. Deliberately excludes
# ``-qsv_device`` / ``-init_hw_device`` / ``-filter_hw_device``: the QSV
# encoder still needs its device context after the decode moves to the CPU.
_QSV_DECODE_FLAGS = (
  "-hwaccel",
  "-hwaccel_output_format",
  "-extra_hw_frames",
)


def _strip_qsv_decode_keep_encoder(preopts):
  """Return *preopts* with the QSV *decode* pipeline removed but the QSV
  *encoder* device preserved, or ``None`` if nothing was stripped.

  Removes ``-hwaccel``, ``-hwaccel_output_format``, ``-extra_hw_frames``
  flag/value pairs and a leading ``-vcodec``/``-c:v`` decoder pair, so the
  source is decoded in software (system-memory frames). Crucially it keeps
  ``-qsv_device`` (and any ``-init_hw_device`` / ``-filter_hw_device``)
  intact so the ``hevc_qsv`` encoder still has a device to upload to — the
  "software decode + hardware encode" recovery pipeline used when the QSV
  decoder can't handle the source codec (e.g. MPEG-4 ASP / XviD) but the
  encoder is healthy.

  Pair with :func:`_rewrite_qsv_filter_for_sw_decode`, which rewrites the
  ``vpp_qsv`` output filter (it needs QSV surfaces that no longer exist
  once decode is on the CPU) into a system-memory ``scale``/``format``
  chain the encoder can auto-upload.
  """
  if not preopts:
    return None
  out = list(preopts)
  changed = False
  i = 0
  while i < len(out):
    if out[i] in _QSV_DECODE_FLAGS and i + 1 < len(out):
      del out[i : i + 2]
      changed = True
      continue
    if out[i] in ("-vcodec", "-c:v") and i + 1 < len(out):
      del out[i : i + 2]
      changed = True
      continue
    i += 1
  return out if changed else None


# CPU planar pixel formats → QSV surface name: single source of truth lives
# in ``converter.avcodecs.QSV_SURFACE_FMT_MAP``. The local alias
# ``_QSV_SURFACE_FMT_MAP`` is assigned below the converter import (this
# module's import block sits mid-file); the helpers above resolve it at
# call time.


def _rewrite_qsv_filter_for_sw_decode(options):
  """Rewrite the QSV hardware video pipeline into a software-memory equivalent.

  Mutates ``options['video']`` in place. ``vpp_qsv`` requires QSV hardware
  surfaces on its input; once decoding moves to the CPU those surfaces no
  longer exist. This replaces the GPU filter with a software ``scale``/
  ``format`` chain the ``hevc_qsv`` encoder can auto-upload via its
  ``-qsv_device`` context, and — crucially — strips every option that would
  otherwise make the codec re-emit a hardware ``scale_qsv`` filter
  (``pix_fmt``/``qsv_pix_fmt`` are turned into ``-vf scale_qsv=format=…`` by
  the encoder, and ``width``/``height`` into ``-vf scale_qsv=w:h``). Without
  this the final filtergraph would be ``format=nv12,scale_qsv=…``, which has
  no bound QSV device and aborts at init.

  Scaling the GPU filter performed (a folded vpp_qsv ``w``/``h`` downscale,
  or an explicit encoder ``width``/``height``) is preserved as a software
  ``scale=W:H``. Any ``hwmap=derive_device=vaapi`` bridge segment is dropped.
  The surface format is taken from the filter's ``format=`` token, then the
  encoder ``pix_fmt`` mapping, defaulting to ``nv12``.
  """
  if not options or not isinstance(options.get("video"), dict):
    return
  video = options["video"]

  scale_dims: tuple[str, str] | None = None
  surface_fmt: str | None = None
  passthrough: list[str] = []

  for name, args, raw in parse_filter_segments(video.get("filter")):
    if name == "hwmap":
      # A GPU-to-GPU bridge is meaningless in system memory.
      continue
    if name in ("vpp_qsv", "scale_qsv", "scale_vaapi"):
      if "w" in args and "h" in args:
        scale_dims = (args["w"], args["h"])
      if "format" in args:
        surface_fmt = args["format"]
      continue
    passthrough.append(raw)

  # Explicit encoder-side scaling (width/wscale) becomes a software scale.
  if scale_dims is None:
    for wkey, hkey in (("width", "height"), ("wscale", "hscale")):
      if video.get(wkey):
        scale_dims = (str(video[wkey]), str(video[hkey]) if video.get(hkey) else "-2")
        break

  if surface_fmt is None:
    pix = video.get("qsv_pix_fmt") or video.get("pix_fmt")
    surface_fmt = _QSV_SURFACE_FMT_MAP.get(pix, pix) if pix else None
  surface_fmt = surface_fmt or "nv12"

  # Drop every key the QSV encoder would turn back into a hardware filter.
  for key in ("pix_fmt", "qsv_pix_fmt", "width", "height", "wscale", "hscale"):
    video.pop(key, None)

  segments: list[str] = []
  if scale_dims is not None:
    segments.append("scale=%s:%s" % scale_dims)
  segments.append("format=%s" % surface_fmt)
  segments.extend(passthrough)
  video["filter"] = ",".join(segments)


def _resolve_hdr_color_tags(hdr_input, hdr_output, hdr_settings):
  """Return (primaries, transfer, space) tags to stamp on the output stream.

  HDR color tags are only applied when the source was HDR. `isHDROutput`
  alone is true for any 10-bit pix_fmt (e.g. yuv420p10le SDR), and tagging
  bt709 SDR content as HDR10 (bt2020 / smpte2084 / bt2020nc) causes players
  to tone-map it incorrectly.
  """
  if not (hdr_input and hdr_output):
    return None, None, None
  primaries = (hdr_settings.get("primaries") or [None])[0]
  transfer = (hdr_settings.get("transfer") or [None])[0]
  space = (hdr_settings.get("space") or [None])[0]
  return primaries, transfer, space


from mutagen.mp4 import MP4

from converter import Converter, FFMpegConvertError
from converter.avcodecs import QSV_ONLY_HW_FLAGS, QSV_SURFACE_FMT_MAP, BaseCodec, _default_vaapi_render_node, _drop_flag_pairs, parse_filter_segments, video_codec_list
from converter.ffmpeg import FFMpeg, TerminatedBySignal, is_unknown_stream

_QSV_SURFACE_FMT_MAP = QSV_SURFACE_FMT_MAP
_QSV_ONLY_CODEC_FLAGS = QSV_ONLY_HW_FLAGS | {"-global_quality", "-low_power", "-async_depth"}

# Post-conversion output verification (see MediaProcessor._verify_output): the output duration may
# differ from the source by 2% (never less than 1 second), and conversion writes one video stream.
OUTPUT_DURATION_TOLERANCE = 0.02
OUTPUT_DURATION_MIN_SLACK = 1.0
# Conversion maps exactly one video stream (the single options["video"] dict) and isValidSource
# rejects sources without a video stream, so a good output always has exactly one.
OUTPUT_EXPECTED_VIDEO_STREAMS = 1
from resources import child_events
from resources.analyzer import AnalyzerRecommendations, build_recommendations
from resources.config_schema import FallbackPolicy
from resources.extensions import bad_sub_extensions, subtitle_codec_extensions
from resources.file_ops import FileOpsMixin
from resources.lang import getAlpha3TCode
from resources.metadata import MediaType, Metadata
from resources.openvino_analyzer import OpenVINOAnalyzerBackend, OpenVINOAnalyzerError
from resources.postprocess import PostProcessor
from resources.processor.failures import OUTPUT_VERIFY_FAILED, TAIL_BYTES, AttemptRecord, FfmpegFailureClass, diagnose_ffmpeg_failure, ladder_stop_reason, parse_ffmpeg_failure
from resources.subtitles import SubtitleProcessor

# VBV peak allowed above max-bitrate when the cap is what forced the re-encode
# (max-bitrate is then the average target, maxrate = target x this).
VBV_PEAK_RATIO = 1.5

# Conservative H.264-class targets (kbps) by output height, used only when the
# source bitrate is unknown and the encoder has no constant-quality mode
# (V4L2 M2M, legacy encoders); without a target FFmpeg would fall to its 200 kb/s default.
UNKNOWN_BITRATE_FALLBACK_KBPS = ((2160, 20000), (1440, 10000), (1080, 6000), (720, 3000), (0, 1500))

# Exact rationals for the NTSC frame rates a max-fps setting names approximately.
NTSC_FPS = {23.976: 24000 / 1001, 29.97: 30000 / 1001, 59.94: 60000 / 1001}

# Standard output rates a max-fps cap may pick from, slowest first.
FILM_FPS = 24000 / 1001
STANDARD_FPS = (FILM_FPS, 24.0, 25.0, 30000 / 1001, 30.0, 50.0, 60000 / 1001, 60.0)

# Debug tag of the Atmos stream copied beside its MP4-playable conversion.
ATMOS_EXTRA_COPY_DEBUG = "audio-atmos-extra-copy"

try:
  import cleanit
except ImportError:
  cleanit = None
try:
  from ffsubsync import ffsubsync  # type: ignore[import-not-found]
except ImportError:
  ffsubsync = None
# Custom Functions
from resources.custom import *


class MediaProcessor(FileOpsMixin):
  default_channel_bitrate = 128

  # Maps title keywords to disposition flags, used by titleDispositionCheck
  _TITLE_DISPO_MAP = {
    "comment": "comment",
    "hearing": "hearing_impaired",
    "sdh": "hearing_impaired",
    "visual": "visual_impaired",
    "forced": "forced",
  }

  def __init__(self, settings, logger=None):
    """
    Initialize a MediaProcessor with the given settings.

    Sets up the FFmpeg converter and prepares internal state. Does not
    begin processing until process() or fullprocess() is called.
    """
    self.log = logger or logging.getLogger(__name__)
    self.settings = settings
    self.converter = Converter(settings.ffmpeg, settings.ffprobe)
    self.deletesubs = set()
    self.subtitles = SubtitleProcessor(self)

  def fullprocess(self, inputfile, mediatype, reportProgress=False, original=None, info=None, tmdbid=None, tvdbid=None, imdbid=None, season=None, episode=None, language=None, tagdata=None, post=True):
    """
    Run the complete processing pipeline for a single input file.

    Validates the source, fetches TMDB metadata, runs conversion, tags the
    output, relocates the moov atom, renames the file, copies/moves to
    destination directories, and triggers post-processing notifications.

    Returns a list of output file paths on success, or False on failure.
    """
    try:
      info = self.isValidSource(inputfile, tagdata=tagdata)
      if info:
        self.log.info("Processing %s." % inputfile)
        self._logSourceSummary(info)

        try:
          tagdata = tagdata or Metadata(mediatype, tvdbid=tvdbid, tmdbid=tmdbid, imdbid=imdbid, season=season, episode=episode, original=original or inputfile, language=language)
          tmdbid = tagdata.tmdbid
        except KeyboardInterrupt:
          raise
        except Exception:
          self.log.exception("Unable to get metadata.")
          tagdata = None

        output = self.process(inputfile, original=original, info=info, tagdata=tagdata, reportProgress=reportProgress)

        if output:
          if not language:
            language = self.settings.taglanguage or self.getDefaultAudioLanguage(output["options"]) or None
          self.log.debug("Tag language setting is %s, using language %s for tagging." % (self.settings.taglanguage or None, language))
          # Tag with metadata
          tagfailed = False
          if self.settings.tagfile and tagdata:
            try:
              self.log.info("Tagging %s with TMDB ID %s." % (inputfile, tagdata.tmdbid))
              tagdata.writeTags(output["output"], inputfile, self.converter, output["x"], output["y"], cues_to_front=output["cues_to_front"])
            except KeyboardInterrupt:
              raise
            except Exception:
              self.log.exception("Unable to tag file")
              tagfailed = True

          # QTFS
          if self.settings.relocate_moov and not tagfailed:
            self.QTFS(output["output"])

          # File renaming
          if self.settings.naming_enabled and tagdata:
            try:
              from resources.naming import generate_name, rename_file, video_is_copy

              # Re-probe the converted output so codec/quality tokens reflect
              # the encoded file, not the source (e.g. x265 instead of x264).
              output_info = self.converter.probe(output["output"], posters_as_video=False) or info
              import guessit as _guessit

              try:
                guess_data = _guessit.guessit(original or os.path.basename(inputfile))
              except Exception as e:
                self.log.warning("guessit failed for rename, continuing without it: %s", " ".join(str(e).split()) or type(e).__name__)
                guess_data = None
              new_name = generate_name(
                output["output"],
                output_info,
                tagdata,
                self.settings,
                guess_data=guess_data,
                log=self.log,
                lookup_path=inputfile,
                video_copied=video_is_copy(output.get("options")),
                original=original,
              )
              if new_name:
                output["output"] = rename_file(output["output"], new_name, log=self.log)
            except Exception:
              self.log.exception("Error during file rename")

          # Reverse Ouput
          output["output"] = self.restoreFromOutput(inputfile, output["output"], tagdata=tagdata)
          for i, sub in enumerate(output["external_subs"]):
            output["external_subs"][i] = self.restoreFromOutput(inputfile, sub)

          # Copy to additional locations
          output_files = self.replicate(output["output"])
          for sub in [x for x in output["external_subs"] if os.path.exists(x)]:
            output_files.extend(self.replicate(sub))

          for file in output_files:
            self.setPermissions(file)

          # Plex .plexmatch file (after file is in final destination)
          if self.settings.plexmatch_enabled and tagdata:
            try:
              from resources.metadata import update_plexmatch

              update_plexmatch(output["output"], tagdata, self.settings, log=self.log)
            except Exception:
              self.log.exception("Error updating .plexmatch")

          if post:
            self.post(output_files, mediatype, tmdbid=tmdbid, tvdbid=tvdbid, imdbid=imdbid, season=season, episode=episode, input_path=inputfile)

          return output_files
      else:
        self.log.info("File %s is not valid" % inputfile)
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.exception("Error processing")
    return False

  def post(self, output_files, mediatype, tvdbid=None, tmdbid=None, imdbid=None, season=None, episode=None, input_path=None):
    """
    Run post-processing steps after a successful conversion.

    Executes any configured post-process scripts and triggers a Plex
    library refresh if enabled in settings.

    *input_path* is the original source. When it was a different file that
    no longer exists (e.g. mkv -> mp4 with the original deleted), Emby and
    Jellyfin are told it was deleted so the stale library entry is removed.
    """
    deleted_path = None
    if input_path and output_files and os.path.abspath(input_path) != os.path.abspath(output_files[0]) and not os.path.exists(input_path):
      deleted_path = input_path
    if self.settings.postprocess:
      # Run any post process scripts
      postprocessor = PostProcessor(output_files, self.log, wait=self.settings.waitpostprocess)
      postprocessor.setEnv(mediatype, tmdbid, season, episode)
      postprocessor.run_scripts()

    # Refresh Plex. Failures are caught and logged but never fail the
    # transcode job — a media-server outage is not a transcode error,
    # and the verbose tracebacks log.exception() emits made transient
    # outages look catastrophic in operator dashboards.
    if self.settings.Plex.get("refresh", False):
      try:
        plex.refreshPlex(self.settings, output_files[0], self.log)
      except KeyboardInterrupt:
        raise
      except Exception as err:
        self.log.warning("Plex refresh skipped (server unreachable or auth failed): %s", err)

    # Trigger Autoscan
    if getattr(self.settings, "autoscan_instances", None):
      try:
        autoscan.triggerAutoscan(self.settings, output_files[0], self.log)
      except KeyboardInterrupt:
        raise
      except Exception as err:
        self.log.warning("Autoscan trigger skipped (server unreachable or auth failed): %s", err)

    # Refresh Emby
    if getattr(self.settings, "emby_instances", None):
      try:
        emby_refresh.refreshEmby(self.settings, output_files[0], self.log, deleted_path=deleted_path)
      except KeyboardInterrupt:
        raise
      except Exception as err:
        self.log.warning("Emby refresh skipped (server unreachable or auth failed): %s", err)

    # Refresh Jellyfin
    if getattr(self.settings, "jellyfin_instances", None):
      try:
        jellyfin_refresh.refreshJellyfin(self.settings, output_files[0], self.log, deleted_path=deleted_path)
      except KeyboardInterrupt:
        raise
      except Exception as err:
        self.log.warning("Jellyfin refresh skipped (server unreachable or auth failed): %s", err)

  # Process a file from start to finish, with checking to make sure formats are compatible with selected settings
  def process(self, inputfile, reportProgress=False, original=None, info=None, progressOutput=None, tagdata=None):
    """
    Build FFmpeg options for the input file and run the conversion.

    Generates stream options via generateOptions(), invokes FFmpeg, and
    returns a dict containing input/output paths, stream options, external
    subtitle paths, and video dimensions. Returns None on failure.

    The original input file is NOT recycled or deleted here. The caller is
    responsible for calling _cleanup_input (or _recycle_to_bin for the
    no-moveto case) after the output has been safely placed at its final
    destination. Both report success as a boolean: when the recycle copy
    fails (``_recycle_to_bin`` returns False) the caller must keep the
    original rather than delete or replace it. The returned dict includes a ``"delete"`` flag indicating
    whether the caller should perform cleanup.
    """
    self.log.debug("Process started.")

    delete = self.settings.delete
    ripped_subs = []
    downloaded_subs = []

    info = info or self.isValidSource(inputfile, tagdata=tagdata)
    # Output filesystem capacity gate. Previously this silently set
    # output_dir=None on shortfall, which redirected output next to the
    # source (read-only union mounts in production) and surfaced as a
    # different, more confusing error. Raise loudly instead — the daemon
    # worker pre-flights this check, so only CLI callers should see it.
    if self.settings.output_dir and self.settings.output_dir_ratio and not self.outputDirHasFreeSpace(inputfile):
      needed = None
      free = None
      try:
        needed = int(os.path.getsize(inputfile) * self.settings.output_dir_ratio)
        free = shutil.disk_usage(self.settings.output_dir).free
      except Exception:
        pass
      raise InsufficientOutputSpace(self.settings.output_dir, needed_bytes=needed, free_bytes=free)

    if not info:
      return None

    try:
      options, preopts, postopts, ripsubopts, downloaded_subs = self.generateOptions(inputfile, info=info, original=original, tagdata=tagdata)
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.exception("Unable to generate options, unexpected exception occurred.")
      return None

    if options and tagdata and getattr(tagdata, "title", None):
      options["title"] = tagdata.title

    bypassed = False
    verified_info = None
    if self.canBypassConvert(inputfile, info, options):
      bypassed = True
      outputfile = inputfile
      self.log.info("Bypassing conversion and setting outputfile to inputfile.")
    else:
      if not options:
        self.log.error("Error converting, inputfile %s had a valid extension but returned no data. Either the file does not exist, was unreadable, or was an incorrect format." % inputfile)
        return None
      source_path = inputfile
      outputfile, inputfile, ripped_subs = self._run_ffmpeg(inputfile, options, preopts, postopts, ripsubopts, downloaded_subs, reportProgress, progressOutput, info=info, tagdata=tagdata)
      if outputfile is None:
        return None
      # ffmpeg exit 0 is not proof of a complete file: refuse to hand a truncated or
      # stream-less output to the caller, which would then delete or recycle the source.
      problem, verified_info = self._verify_output(info, outputfile)
      if problem:
        failed = self._quarantine_failed_output(outputfile)
        # A same-name conversion renamed the source to name.original: put it back.
        inputfile = self._restore_source_name(inputfile, source_path)
        # Subtitle files this job ripped have no output to go with: remove them.
        for rs in ripped_subs:
          self.removeFile(rs)
        self.log.warning("Output verification failed (%s), keeping source %s, moved the output to %s [output-verify]." % (problem, inputfile, failed))
        # One structured line so the daemon worker records the failure class and reason.
        verify_event = {"event": "output.verify", "failure_class": OUTPUT_VERIFY_FAILED, "reason": problem}
        self.log.info(json.dumps(verify_event, sort_keys=True))
        child_events.emit(child_events.OUTPUT_VERIFY, verify_event)
        return None
      # Only a verified re-encode may be swapped for a smaller stream copy; the
      # fallback verifies the copy itself before it replaces the re-encode.
      outputfile, inputfile, ripped_subs, verified_info = self._fallback_to_copy_if_larger(
        outputfile, inputfile, ripped_subs, info, options, preopts, postopts, downloaded_subs, reportProgress, progressOutput, verified_info
      )

    self.log.debug("%s created from %s successfully." % (outputfile, inputfile))

    if outputfile == inputfile:
      if self.settings.output_dir:
        try:
          # Never overwrite a file already in output_dir: number the copy instead
          # (name.2.ext), keeping the input's own extension and its case
          # (parseFile lowercases it, so Movie.MKV would target Movie.mkv).
          _dir, bypass_name, _ext = self.parseFile(inputfile)
          bypass_ext = os.path.splitext(inputfile)[1][1:]
          target, _ = self.getOutputFile(os.path.dirname(inputfile), bypass_name, bypass_ext, temp_extension=bypass_ext)
          if target is None:
            raise OSError("Unable to determine output path in %s" % self.settings.output_dir)
          if Path(target).exists() and Path(target).samefile(inputfile):
            # Input already sits in output_dir: nothing to copy, keep it as the output.
            delete = False
          else:
            preferred = os.path.join(self.settings.output_dir, os.path.split(inputfile)[1])
            i = 2
            while os.path.exists(target):
              target, _ = self.getOutputFile(os.path.dirname(inputfile), bypass_name, bypass_ext, temp_extension=bypass_ext, number=i)
              i += 1
            if target != preferred:
              self.log.warning("%s already exists in the output directory; copying the bypassed file to %s instead of replacing it [output-collision]." % (preferred, target))
            outputfile = target
            self.log.debug("Outputfile set to %s." % outputfile)
            self._atomic_copy(inputfile, outputfile)
        except KeyboardInterrupt:
          raise
        except Exception:
          self.log.exception("Error moving file to output directory.")
          delete = False
      else:
        delete = False

    dim = self.getDimensions(outputfile)
    input_extension = self.parseFile(inputfile)[2]
    output_extension = self.parseFile(outputfile)[2]

    return {
      "input": inputfile,
      "input_extension": input_extension,
      "input_deleted": False,
      "delete": delete,
      "output": outputfile,
      "output_extension": output_extension,
      "options": options,
      "bypassed": bypassed,
      "preopts": preopts,
      "postopts": postopts,
      "external_subs": (downloaded_subs or []) + ripped_subs,
      "x": dim["x"],
      "y": dim["y"],
      "cues_to_front": self.settings.output_format in ["mkv"] and self.settings.relocate_moov,
      # The output was already probed for verification; callers that report on it
      # (the job summary) reuse this instead of probing again. None when bypassed:
      # there was no new output to verify.
      "output_info": verified_info,
    }

  # video.debug markers for re-encodes that only chase a lower or capped
  # bitrate. Any other marker (filter, scale, fps, profile, level, pix-fmt,
  # burn-in, operator force) means a copy would ignore the configuration.
  _OPTIONAL_REENCODE_REASONS = frozenset({"video", "hdrInput", "max-bitrate", "crf-profile", "icq", "min-bitrate", "analyzer-preset", "bitrate-unknown"})
  # Video codecs that stream-copy cleanly into MP4.
  _MP4_COPYABLE_VIDEO_CODECS = frozenset({"h264", "hevc", "av1", "vp9"})

  def _fallback_to_copy_if_larger(self, outputfile, inputfile, ripped_subs, info, options, preopts, postopts, downloaded_subs, reportProgress, progressOutput, verified_info=None):
    """Re-run as a video stream copy when an optional video re-encode came out larger than its source.

    Audio and subtitle plans are kept. The larger output is moved aside (never
    overwritten) while the copy runs; the smaller of copy and re-encode is
    kept under the re-encode's name, so a usable output always exists.
    Returns (outputfile, inputfile, ripped_subs, out_info). ``out_info`` is the
    caller's already-probed ``verified_info`` for the re-encode when the copy
    fallback does not run or does not replace it, otherwise the copy's own
    probe from its own verification.
    """
    video = options.get("video") or {}
    if video.get("codec") in (None, "copy") or video.get("map") is None:
      return outputfile, inputfile, ripped_subs, verified_info
    try:
      if os.path.abspath(outputfile) == os.path.abspath(inputfile):
        return outputfile, inputfile, ripped_subs, verified_info
      out_size = os.path.getsize(outputfile)
      in_size = os.path.getsize(inputfile)
    except OSError:
      return outputfile, inputfile, ripped_subs, verified_info
    if out_size <= in_size:
      return outputfile, inputfile, ripped_subs, verified_info

    blocker = self._copy_fallback_blocker(info, video, options.get("format"))
    if blocker:
      self.log.warning("Re-encoded output %d bytes is larger than input %d bytes; keeping it because %s [output-larger-than-input]." % (out_size, in_size, blocker))
      return outputfile, inputfile, ripped_subs, verified_info
    self.log.warning("Re-encoded output %d bytes is larger than input %d bytes; falling back to video stream copy [output-larger-than-input]." % (out_size, in_size))
    aside = self._move_aside(outputfile)
    if not aside:
      return outputfile, inputfile, ripped_subs, verified_info

    copy_options, copy_preopts, copy_postopts = self._copy_fallback_options(info, options, postopts, inputfile)
    copy_output = None
    restored = outputfile
    interrupted = False
    copy_input = inputfile
    t0 = time.time()
    self._last_stderr_sidecar = None
    self._copy_fallback_active = True
    try:
      copy_output, inputfile, _ = self._run_ffmpeg(inputfile, copy_options, copy_preopts, copy_postopts, [], downloaded_subs, reportProgress, progressOutput, info=info)
    except Exception:
      self.log.exception("Video copy fallback failed [output-larger-than-input].")
    except BaseException:  # KeyboardInterrupt, or SIGTERM raised as a BaseException
      interrupted = True
      raise
    finally:
      self._copy_fallback_active = False
      if not copy_output:  # also on interrupt: never leave the result at <out>.larger
        if interrupted and not self.settings.temp_extension:
          self._remove_interrupted_copy_partial(copy_input, outputfile, t0)
        restored = self._restore_aside(aside, outputfile)
        if not interrupted:
          self._remove_copy_fallback_sidecar()
    if not copy_output:
      self.log.warning("Video copy fallback produced no output; keeping the larger re-encode [output-larger-than-input].")
      return restored, inputfile, ripped_subs, verified_info

    # The re-encode was verified before this fallback ran; the copy must pass the
    # same check before it may replace it. A bad copy is quarantined, never kept.
    problem, copy_info = self._verify_output(info, copy_output)
    if problem:
      failed = self._quarantine_failed_output(copy_output)
      self.log.warning("Video copy fallback output failed verification (%s), moved it to %s; keeping the larger re-encode [output-larger-than-input]." % (problem, failed))
      return self._restore_aside(aside, outputfile), inputfile, ripped_subs, verified_info

    try:
      copy_size = os.path.getsize(copy_output)
    except OSError:
      copy_size = out_size + 1
    if copy_size > out_size and self.removeFile(copy_output):
      self.log.warning("Video copy %d bytes and re-encode %d bytes are both larger than input %d bytes; keeping the smaller re-encode [output-larger-than-input]." % (copy_size, out_size, in_size))
      return self._restore_aside(aside, outputfile), inputfile, ripped_subs, verified_info
    if copy_size > out_size:
      self.log.warning("Unable to remove the larger video copy %s (%d bytes, re-encode %d bytes, input %d bytes); keeping it [output-larger-than-input]." % (copy_output, copy_size, out_size, in_size))
    elif copy_size > in_size:
      self.log.warning("Video copy %d bytes and re-encode %d bytes are both larger than input %d bytes; keeping the smaller video copy [output-larger-than-input]." % (copy_size, out_size, in_size))
    if not self.removeFile(aside):
      self.log.warning("Unable to remove the larger re-encode %s [output-larger-than-input]." % aside)
    # The copy run reads the renamed input (x.mp4.original for an in-place
    # mp4) and so names its output differently; give it the re-encode's name.
    if os.path.abspath(copy_output) != os.path.abspath(outputfile) and not os.path.exists(outputfile):
      try:
        os.rename(copy_output, outputfile)
        copy_output = outputfile
        copy_options["filename"] = os.path.basename(outputfile)
      except OSError:
        self.log.warning("Unable to rename video copy %s to %s; keeping its name [output-larger-than-input]." % (copy_output, outputfile))
    options.clear()
    options.update(copy_options)
    preopts[:] = copy_preopts
    postopts[:] = copy_postopts
    return copy_output, inputfile, ripped_subs, copy_info

  def _copy_fallback_blocker(self, info, video, output_format):
    """Why the video must stay re-encoded, or None when a stream copy honours the configuration."""
    required = [r for r in (video.get("debug") or "").split(".") if r and r not in self._OPTIONAL_REENCODE_REASONS]
    if required:
      return "the re-encode is required (%s)" % ", ".join(required)
    source = info.video.codec
    if source not in self._video_codec_pool(self.isHDRInput(info.video)):
      return "source codec %s is not in video-codec" % source
    container = (getattr(info.format, "format", None) or "").split(",")
    if output_format == "mp4" and (source not in self._MP4_COPYABLE_VIDEO_CODECS or "avi" in container):
      return "source codec %s from %s cannot be stream-copied into mp4" % (source, ",".join(container))
    depths = self.converter.ffmpeg.pix_fmts
    if video.get("pix_fmt") and depths.get(video["pix_fmt"]) != depths.get(info.video.pix_fmt):
      return "the re-encode changes bit depth"
    return None

  def _copy_fallback_options(self, info, options, postopts, inputfile):
    """(options, preopts, postopts) re-running ``options`` with the video copied, as the copy path builds them."""
    copy_video = {"codec": "copy", "map": options["video"]["map"]}
    bsf = self._video_bsf(info.video, info.video.codec)  # source family; HDR SEI is kept on a copy
    bsf = self._copy_video_bsf(info.video, options.get("format"), bsf)
    if bsf:
      copy_video["bsf"] = bsf
    if options["video"].get("title"):
      copy_video["title"] = options["video"]["title"]
    copy_options = copy.deepcopy(options)
    copy_options["source"][0] = inputfile
    copy_options["video"] = copy_video
    # Encode preopts carry hwaccel decode and device setup; a copy needs only the operator's.
    # fps-mode pairs were already moved from preopts into ``postopts``.
    copy_preopts, _moved = self._split_preopts_fps_mode(list(self.settings.preopts))
    copy_postopts = list(postopts)
    tag = self._copy_video_tag(info.video)
    if tag and not any(str(o).startswith("-tag:v") or o == "-vtag" for o in copy_postopts):
      copy_postopts.extend(["-tag:v", tag])
    return copy_options, copy_preopts, copy_postopts

  def _remove_copy_fallback_sidecar(self):
    """Delete the stderr sidecar a failed copy run wrote; the job keeps the re-encode and succeeds."""
    sidecar = getattr(self, "_last_stderr_sidecar", None)
    self._last_stderr_sidecar = None
    if not sidecar:
      return
    try:
      os.remove(sidecar)
    except OSError:
      self.log.debug("Unable to remove the video copy stderr sidecar [output-larger-than-input].")

  def _remove_interrupted_copy_partial(self, copy_input, outputfile, t0):
    """Remove the partial an interrupted copy run (no temp-extension) left behind.

    Only files written since the copy run started (``t0``) are touched, so a
    file another worker wrote earlier survives. The copy run's own target can
    differ from outputfile (in-place mp4 reads x.mp4.original and writes
    x.mp4.mp4); then only that target is checked, because a file at
    outputfile was written by someone else.
    """
    candidates = [outputfile]
    try:
      input_dir, filename, input_extension = self.parseFile(copy_input)
      target, _ = self.getOutputFile(input_dir, filename, input_extension)
      if target and os.path.abspath(target) != os.path.abspath(outputfile):
        candidates = [target]
    except Exception:
      self.log.debug("Unable to determine the video copy output path [output-larger-than-input].")
    for path in candidates:
      try:
        # 1 s slack: coarse filesystem clocks can stamp a just-written file
        # slightly before time.time().
        if os.stat(path).st_mtime < t0 - 1:
          continue
      except OSError:
        continue
      if not self.removeFile(path, retries=0, delay=0):
        self.log.warning("Unable to remove the partial video copy %s [output-larger-than-input]." % path)

  def _move_aside(self, path):
    """Rename path to a free <path>.larger[.N]; return the new path, or None on failure."""
    aside = path + ".larger"
    if os.path.exists(aside):
      aside = self._first_free_numbered_path(aside, exists=os.path.exists)
    try:
      os.rename(path, aside)
    except OSError:
      self.log.warning("Unable to move aside the larger output %s; keeping it [output-larger-than-input]." % path)
      return None
    return aside

  def _restore_aside(self, aside, outputfile):
    """Move the larger re-encode back to outputfile, or a free numbered name, never overwriting; return where it now lives."""
    target = outputfile
    if os.path.exists(target):
      output_dir, name = os.path.split(outputfile)
      filename, ext = os.path.splitext(name)
      i = 2
      while target and os.path.exists(target):
        target, _ = self.getOutputFile(output_dir, filename, ext, temp_extension=ext[1:], ignore_output_dir=True, number=i)
        i += 1
      if not target:
        self.log.warning("Cannot restore the larger re-encode: %s exists; it stays at %s [output-larger-than-input]." % (outputfile, aside))
        return aside
      self.log.warning("Cannot restore the larger re-encode to %s: it exists; restoring it as %s instead [output-larger-than-input]." % (outputfile, target))
    try:
      os.rename(aside, target)
    except OSError:
      self.log.warning("Unable to restore the larger re-encode %s to %s [output-larger-than-input]." % (aside, target))
      return aside
    return target

  def _restore_source_name(self, inputfile, source_path):
    """Rename the source back to *source_path* after a failed conversion.

    convert() renames the source to ``name.original`` when the output has the
    same name. Never overwrites: when *source_path* is taken the source stays
    at its current name and one warning says where. Returns the source path.
    """
    if not source_path or inputfile == source_path:
      return inputfile
    if os.path.lexists(source_path):
      self.log.warning("Cannot restore source name %s, the path is taken; the source stays at %s [output-verify]." % (source_path, inputfile))
      return inputfile
    try:
      os.rename(inputfile, source_path)
    except OSError as e:
      self.log.warning("Could not restore source %s to %s: %s [output-verify]." % (inputfile, source_path, " ".join(str(e).split())))
      return inputfile
    return source_path

  @staticmethod
  def _first_free_numbered_path(base, ext="", exists=None):
    """Return ``<base>.N<ext>`` for the lowest N >= 2 that *exists* reports free.

    The single numbering scheme behind the restore-collision, replicate
    (copy-to / move-to), ``.failed`` quarantine, ``.larger`` move-aside and
    recycle-bin paths. Numbering always starts at 2. Callers decide whether
    the unnumbered name is taken; *exists* keeps each caller's own probe
    (default ``os.path.lexists``, which treats a broken symlink as taken;
    ``os.path.exists`` follows symlinks and does not).
    """
    exists = exists or os.path.lexists
    n = 2
    candidate = "%s.%d%s" % (base, n, ext)
    while exists(candidate):
      n += 1
      candidate = "%s.%d%s" % (base, n, ext)
    return candidate

  def _quarantine_failed_output(self, outputfile):
    """Rename a bad output to ``<name>.failed`` (``.failed.2``, ... when taken).

    Never deletes or overwrites: the file is kept for inspection under a name
    media scanners ignore. Returns the new path, or the original one if the
    rename failed.
    """
    target = outputfile + ".failed"
    if os.path.lexists(target):
      target = self._first_free_numbered_path(target)
    try:
      os.rename(outputfile, target)
    except OSError as e:
      self.log.warning("Could not rename failed output %s: %s" % (outputfile, " ".join(str(e).split())))
      return outputfile
    return target

  def _verify_output(self, source_info, outputfile):
    """Probe a converted output and compare it with the source.

    Returns ``(problem, out_info)``. ``problem`` is None when the output looks
    complete, otherwise a single-line description of the mismatch. ``out_info``
    is the probed MediaInfo (callers that need to report on the output, such as
    the job summary, reuse it instead of probing again), or None when the
    output could not be probed at all. The checks are the output duration
    (within OUTPUT_DURATION_TOLERANCE, at least OUTPUT_DURATION_MIN_SLACK
    seconds) and the number of picture video streams. Conversion maps exactly
    one video stream and drops cover art and unknown/data streams on purpose,
    so the expected count is 1 and only real video streams are counted. A
    duration is only compared when both the source and the output report a
    numeric one. An output shorter than the source container still passes when
    it matches the durations recorded on the source's own streams (see
    _matches_recorded_duration).
    """
    try:
      out_info = self.converter.probe(outputfile, posters_as_video=False)
    except KeyboardInterrupt:
      raise
    except Exception:
      return "output could not be probed", None
    if not out_info:
      return "output could not be probed", None

    out_videos = [s for s in out_info.streams if s.type == "video" and not is_unknown_stream(s) and s not in out_info.cover_art and not s.attached_pic]
    if len(out_videos) != OUTPUT_EXPECTED_VIDEO_STREAMS:
      return "video streams %d vs %d" % (len(out_videos), OUTPUT_EXPECTED_VIDEO_STREAMS), out_info

    src_duration = getattr(getattr(source_info, "format", None), "duration", None)
    out_duration = getattr(getattr(out_info, "format", None), "duration", None)
    if isinstance(src_duration, (int, float)) and src_duration > 0:
      if not isinstance(out_duration, (int, float)) or out_duration <= 0:
        return "no output duration vs %.0fs" % src_duration, out_info
      slack = max(src_duration * OUTPUT_DURATION_TOLERANCE, OUTPUT_DURATION_MIN_SLACK)
      if abs(out_duration - src_duration) > slack and not _matches_recorded_duration(source_info, out_info, out_videos[0]):
        return "duration %.0fs vs %.0fs" % (out_duration, src_duration), out_info
    return None, out_info

  def _run_ffmpeg(self, inputfile, options, preopts, postopts, ripsubopts, downloaded_subs, reportProgress, progressOutput, info=None, tagdata=None):
    """Log options, rip external subs, run FFmpeg conversion.

    Returns (outputfile, inputfile, ripped_subs) on success, or (None, inputfile, []) on failure.
    Note: inputfile may change after convert() if FFmpeg renames it.
    """
    try:
      input_dir, filename, input_extension = self.parseFile(inputfile)
      finaloutputfile, _ = self.getOutputFile(input_dir, filename, input_extension)
      if finaloutputfile:
        options["filename"] = os.path.basename(finaloutputfile)
      self.log.info("Output Data: %s" % json.dumps(options, sort_keys=False))
      self.log.debug("Preopts: %s" % json.dumps(preopts, sort_keys=False))
      self.log.debug("Postopts: %s" % json.dumps(postopts, sort_keys=False))
      if not self.settings.embedsubs:
        self.log.debug("Subtitle Extracts: %s" % json.dumps(ripsubopts, sort_keys=False))
      if self.settings.downloadsubs:
        self.log.debug("Downloaded Subtitles: %s" % json.dumps(downloaded_subs, sort_keys=False))
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.exception("Unable to log options.")

    ripped_subs = self.subtitles.ripSubs(inputfile, ripsubopts)
    for rs in ripped_subs:
      self.cleanExternalSub(rs)

    try:
      outputfile, inputfile = self.convert(options, preopts, postopts, reportProgress, progressOutput, info=info, tagdata=tagdata)
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.exception("Unexpected exception encountered during conversion")
      return None, inputfile, []

    if not outputfile:
      self.log.debug("Error converting, no outputfile generated for inputfile %s." % inputfile)
      return None, inputfile, ripped_subs

    return outputfile, inputfile, ripped_subs

  def _recycle_to_bin(self, inputfile):
    """Copy inputfile to the recycle bin without deleting it.

    No-op (returns True) when recycle_bin is not configured or the file does
    not exist. Returns False when the copy fails, so callers must keep the
    original. Call this before any operation that will overwrite the input
    path so the original bytes are preserved before the path is replaced.

    Uses a plain (non-atomic) copy: nothing reads recycle_dst concurrently,
    and the recycle bin is often a different mount than the source (e.g. an
    NFS share) where the temp-file-then-rename pattern _atomic_copy relies
    on isn't reliably supported.
    """
    if not self.settings.recycle_bin or not os.path.isfile(inputfile):
      return True
    try:
      os.makedirs(self.settings.recycle_bin, exist_ok=True)
      recycle_dst = os.path.join(self.settings.recycle_bin, os.path.basename(inputfile))
      if os.path.exists(recycle_dst):
        base, ext = os.path.splitext(os.path.basename(inputfile))
        recycle_dst = self._first_free_numbered_path(os.path.join(self.settings.recycle_bin, base), ext, exists=os.path.exists)
      self._plain_copy(inputfile, recycle_dst)
      self.log.info("Original file recycled to %s." % recycle_dst)
      return True
    except KeyboardInterrupt:
      raise
    except Exception as e:
      self.log.warning("Failed to copy original to recycle bin %s, keeping original: %s" % (self.settings.recycle_bin, " ".join(str(e).split())))
      return False

  def _cleanup_input(self, inputfile, delete):
    """Copy inputfile to the recycle bin then unlink it and any staged subtitle files.

    Returns True if the input file was deleted. The original, and its staged
    subtitle sidecars, are kept when a recycle bin is configured and copying
    to it failed, or when the original could not be deleted.
    Call this only after the output file has been successfully placed at its
    final destination so the original is never removed before the output is safe.
    """
    recycled = self._recycle_to_bin(inputfile) if delete else True

    deleted = False
    if delete:
      if not recycled:
        self.log.warning("Not deleting %s: recycle bin copy failed." % inputfile)
      else:
        self.log.debug("Attempting to remove %s." % inputfile)
        if self.removeFile(inputfile):
          self.log.debug("%s deleted." % inputfile)
          deleted = True
        else:
          self.log.error("Couldn't delete %s." % inputfile)

      # The source's subtitle sidecars go only with the source: when the
      # original is kept (recycle copy failed, delete failed) keep them too.
      if deleted:
        for subfile in self.deletesubs:
          self.log.debug("Attempting to remove subtitle %s." % subfile)
          if self.removeFile(subfile):
            self.log.debug("Subtitle %s deleted." % subfile)
          else:
            self.log.debug("Unable to delete subtitle %s." % subfile)
      self.deletesubs = set()

    return deleted

  # Wipe disposition data based on settings
  def cleanDispositions(self, info):
    """Remove dispositions listed in sanitize-disposition settings from all streams."""
    for stream in info.streams:
      for dispo in self.settings.sanitize_disposition:
        self.log.debug("Setting %s to False for stream %d [sanitize-disposition]." % (dispo, stream.index))
        stream.disposition[dispo] = False

  # Get title for video stream based on disposition
  def videoStreamTitle(self, stream, options, hdr=False, tagdata=None):
    """
    Return a human-readable title for a video stream.

    Derives a label such as "4K HDR", "FHD", "HD", or "SD" from the
    stream's resolution. Calls the custom streamTitle hook first if
    defined, or preserves the original title if keep-titles is enabled.
    """
    width = options.get("width") or 0
    height = options.get("height") or 0
    if not width and not height:
      width = stream.video_width or 0
      height = stream.video_height or 0

    if streamTitle:
      try:
        customTitle = streamTitle(self, stream, options, hdr=hdr, tagdata=tagdata)
        if customTitle is not None:
          return customTitle
      except Exception:
        self.log.exception("Custom streamTitle exception")

    if self.settings.keep_titles and stream.metadata.get("title"):
      return stream.metadata.get("title")

    output = "Video"

    if width >= 7600 or height >= 4300:
      output = "8K"
    elif width >= 3800 or height >= 2100:
      output = "4K"
    elif width >= 1900 or height >= 1060:
      output = "FHD"
    elif width >= 1260 or height >= 700:
      output = "HD"
    else:
      output = "SD"

    if hdr:
      output += " HDR"
    return output.strip() if output else None

  # Get title for audio stream based on disposition
  def audioStreamTitle(self, stream, options, tagdata=None):
    """
    Return a human-readable title for an audio stream.

    Derives a label such as "Stereo", "5.1 Channel Atmos", or "Mono" from
    channel count and disposition. Calls the custom streamTitle hook first
    if defined, or preserves the original title if keep-titles is enabled.
    """
    if streamTitle:
      try:
        customTitle = streamTitle(self, stream, options, tagdata=tagdata)
        if customTitle is not None:
          return customTitle
      except Exception:
        self.log.exception("Custom streamTitle exception")

    if self.settings.keep_titles and stream.metadata.get("title"):
      return stream.metadata.get("title")

    channels = options.get("channels", 0)
    output = "Audio"
    if channels == 1:
      output = "Mono"
    elif channels == 2:
      output = "Stereo"
    elif channels > 2:
      output = "%d.1 Channel" % (channels - 1)

    if options.get("codec") == "copy":
      if self.isAudioStreamAtmos(stream):
        output += " Atmos"

    disposition = stream.disposition
    for dispo in BaseCodec.DISPO_STRINGS:
      if disposition.get(dispo):
        output += " (%s)" % BaseCodec.DISPO_STRINGS[dispo]
    return output.strip() if output else None

  # Get title for subtitle stream based on disposition
  def subtitleStreamTitle(self, stream, options, imageBased=False, path=None, tagdata=None):
    """
    Return a human-readable title for a subtitle stream.

    Builds a label from the stream's disposition flags (e.g. "Forced",
    "SDH", "Hearing Impaired") or falls back to "Full". Calls the custom
    streamTitle hook first if defined, or preserves the original title if
    keep-titles is enabled.
    """
    if streamTitle:
      try:
        customTitle = streamTitle(self, stream, options, imageBased=imageBased, path=path, tagdata=None)
        if customTitle is not None:
          return customTitle
      except Exception:
        self.log.exception("Custom streamTitle exception")

    if self.settings.keep_titles and stream.metadata.get("title"):
      return stream.metadata.get("title")

    output = ""
    disposition = stream.disposition
    for dispo in BaseCodec.DISPO_STRINGS:
      if disposition.get(dispo):
        output += "%s " % BaseCodec.DISPO_STRINGS[dispo]
    if not output.strip():
      output = "Full"
    return output.strip()

  # Determine if a file can be read by FFPROBE
  def isValidSource(self, inputfile, tagdata=None):
    """
    Check whether the input file is a valid media source FFprobe can read.

    Rejects files with blacklisted extensions, files below the minimum size
    threshold, files with no video or audio streams, and files that fail the
    custom validation hook. Returns a MediaInfo object on success, or None
    on failure.
    """
    try:
      extension = self.parseFile(inputfile)[2]
      if extension in self.settings.ignored_extensions:
        self.log.debug("Invalid source, extension is blacklisted [ignored-extensions].")
        return None
      if self.settings.minimum_size > 0 and os.path.getsize(inputfile) < (self.settings.minimum_size * 1000000):
        self.log.debug("Invalid source, below minimum size threshold [minimum-size].")
        return None
      info = self.converter.probe(inputfile, posters_as_video=False)
      if not info:
        self.log.debug("Invalid source, no data returned.")
        return None
      for s in info.unknown:
        self.log.info("Dropping unknown %s stream %s (codec %s); it is never copied to the output [unknown-stream]." % (s.type, s.index, s.codec or "none"))
      if not info.video:
        self.log.debug("Invalid source, no video stream detected.")
        return None
      if not info.audio or len(info.audio) < 1:
        if any(s.type == "audio" for s in info.unknown):
          self.log.warning("Invalid source, its only audio streams are unknown to FFprobe and cannot be converted [unknown-stream].")
        else:
          self.log.debug("Invalid source, no audio stream detected.")
        return None
      if validation:
        try:
          if not validation(self, info, inputfile, tagdata):
            self.log.debug("Failed custom validation check, file is not valid.")
            return None
        except KeyboardInterrupt:
          raise
        except Exception:
          self.log.exception("Custom validation check error.")
      return info
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.exception("isValidSource unexpectedly threw an exception, returning None.")
      return None

  # Determine if a sub is an Atmos track
  def isAudioStreamAtmos(self, stream):
    """Return True if the audio stream profile indicates Dolby Atmos."""
    return stream.profile and "atmos" in stream.profile.lower()

  # Determine if a file can be read by FFPROBE and is a subtitle only
  def isValidSubtitleSource(self, inputfile):
    """
    Check whether the input file is a valid standalone subtitle source.

    Rejects files with bad subtitle extensions or ignored extensions, files
    that contain video or audio, and files with no subtitle streams. Returns
    a MediaInfo object on success, or None on failure.
    """
    _, _, extension = self.parseFile(inputfile)
    if extension in bad_sub_extensions or extension in self.settings.ignored_extensions:
      return None
    try:
      info = self.converter.probe(inputfile, posters_as_video=False)
      if info:
        if len(info.subtitle) < 1 or info.video or len(info.audio) > 0:
          return None
      return info
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.exception("isValidSubtitleSource unexpectedly threw an exception, returning None.")
      return None

  # Parse filename of external subtitle file and set appropriate disposition and language information
  def processExternalSub(self, valid_external_sub, inputfile):
    """Delegate to SubtitleProcessor.processExternalSub."""
    return self.subtitles.processExternalSub(valid_external_sub, inputfile)

  # Default audio language based on encoder options
  def getDefaultAudioLanguage(self, options):
    """
    Return the language code of the default audio stream from the options dict.

    Accepts either a dict (output of generateOptions) or a list of
    MediaStreamInfo objects. Returns None if no default stream is found.
    """
    if isinstance(options, dict):
      for a in options.get("audio", []):
        if "+default" in a.get("disposition", "").lower():
          self.log.debug("Default audio language is %s." % a.get("language"))
          return a.get("language")
    else:
      for a in options.audio:
        if a.disposition.get("default"):
          self.log.debug("Default audio language is %s." % a.metadata.get("language"))
          return a.metadata.get("language")
    return None

  # Get values for width and height to be passed to the tagging classes for proper HD tags
  def getDimensions(self, inputfile):
    """
    Return the pixel width and height of the first video stream in the file.

    Returns a dict with keys 'x' (width) and 'y' (height), defaulting to 0
    if the file cannot be probed.
    """
    info = self.converter.probe(inputfile, posters_as_video=False)

    if info and info.video:
      self.log.debug("Height: %s" % info.video.video_height)
      self.log.debug("Width: %s" % info.video.video_width)

      return {"y": info.video.video_height, "x": info.video.video_width}

    return {"y": 0, "x": 0}

  def _logSourceSummary(self, info):
    """Emit a one-line INFO summary of the source media.

    Surfaces the source video bitrate (kbps), resolution, codec, pixel
    format, container bitrate, and duration so the operator does not have
    to enable DEBUG to see what the encoder is being asked to ingest.
    """
    try:
      v = getattr(info, "video", None)
      fmt = getattr(info, "format", None)
      v_kbps = int(v.bitrate / 1000) if v and v.bitrate else None
      total_kbps = int(fmt.bitrate / 1000) if fmt and getattr(fmt, "bitrate", None) else None
      duration = int(fmt.duration) if fmt and getattr(fmt, "duration", None) else None
      audio_count = len(getattr(info, "audio", []) or [])
      sub_count = len(getattr(info, "subtitle", []) or [])
      parts = []
      if v:
        parts.append("video=%s" % (v.codec or "?"))
        if v.video_width and v.video_height:
          parts.append("%dx%d" % (v.video_width, v.video_height))
        if v.pix_fmt:
          parts.append("pix=%s" % v.pix_fmt)
        if v.fps:
          parts.append("%.3gfps" % v.fps)
        parts.append("vbitrate=%s" % (("%dkbps" % v_kbps) if v_kbps else "unknown"))
      parts.append("container-bitrate=%s" % (("%dkbps" % total_kbps) if total_kbps else "unknown"))
      if duration is not None:
        parts.append("duration=%ds" % duration)
      parts.append("audio-streams=%d" % audio_count)
      parts.append("subtitle-streams=%d" % sub_count)
      policy = getattr(self.settings, "fallback_policy", None)
      if policy is not None:
        parts.append("fallback-policy=%s" % getattr(policy, "value", policy))
      self.log.info("Source media: %s." % ", ".join(parts))
    except Exception:
      self.log.debug("Source media summary unavailable.", exc_info=True)

  # Estimate the video bitrate
  def estimateVideoBitrate(self, info, baserate=64000, tolerance=0.95):
    """
    Estimate the video bitrate in kbps by subtracting audio from total bitrate.

    Falls back to the detected video stream bitrate if arithmetic fails.
    Returns None if no bitrate data is available.
    """
    # attempt to return the detected video bitrate, if applicable
    min_video_bitrate = (info.video.bitrate / 1000) if info.video and info.video.bitrate else None

    try:
      total_bitrate = info.format.bitrate
      audio_bitrate = 0
      min_audio_bitrate = 0
      for a in info.audio:
        audio_bitrate += a.bitrate if a.bitrate else (baserate * (a.audio_channels or 2))

      self.log.debug("Total bitrate is %s." % info.format.bitrate)
      self.log.debug("Total audio bitrate is %s." % audio_bitrate)
      audio_bitrate += min_audio_bitrate
      calculated_bitrate = (total_bitrate - audio_bitrate) / 1000
      self.log.debug("Estimated video bitrate is %s." % (calculated_bitrate * 1000))
      return min_video_bitrate if min_video_bitrate and min_video_bitrate < (calculated_bitrate * tolerance) else (calculated_bitrate * tolerance)
    except Exception:
      if info.format.bitrate:
        return min_video_bitrate if min_video_bitrate and min_video_bitrate < (info.format.bitrate / 1000) else (info.format.bitrate / 1000)
    return min_video_bitrate

  def _match_bitrate_profile(self, source_kbps, hd=False, uhd=False):
    """Return the best-matching crf-profile for *source_kbps*, or ``None``.

    Resolution tier selects the profile list:

    * ``uhd=True`` → ``crf-profiles-uhd`` only. When no UHD profiles are
      configured the function returns ``None`` rather than silently
      clamping a 2160p source to an HD bitrate cap — applying a 1080p
      bitrate ceiling (e.g. 2500 kbps) to a 4K HEVC source can starve
      QSV's encoder mid-stream and crash the job.
    * ``hd=True`` → ``crf-profiles-hd`` if configured, otherwise
      ``crf-profiles``.
    * neither → ``crf-profiles``.

    Profiles are sorted by ``source_kbps`` ascending.  The matched profile
    is the one with the highest ``source_kbps`` threshold that is still
    less than or equal to the source bitrate — i.e. the last profile whose
    floor the source meets or exceeds.  Returns ``None`` when no profiles
    are configured or the source bitrate is unknown/zero.
    """
    if uhd:
      profiles = self.settings.vbitrate_profiles_uhd
    elif hd:
      profiles = self.settings.vbitrate_profiles_hd or self.settings.vbitrate_profiles
    else:
      profiles = self.settings.vbitrate_profiles
    if not profiles or not source_kbps:
      return None
    match = None
    for p in profiles:
      if source_kbps >= p["source_kbps"]:
        match = p
    return match

  # Generate a JSON formatter dataset with the input and output information and ffmpeg command for a theoretical conversion
  def jsonDump(self, inputfile, original=None, tagdata=None):
    """
    Return a JSON string describing what a conversion would produce without running it.

    Includes input stream data, generated FFmpeg options, and the full
    FFmpeg command line. Used by the -oo (output-options) CLI flag.
    """
    dump = {}
    dump["input"], info = self.generateSourceDict(inputfile, tagdata)
    analyzer_recommendations = self._get_analyzer_recommendations(inputfile, info) if info else AnalyzerRecommendations()
    dump["analyzer"] = self._serialize_analyzer_recommendations(analyzer_recommendations)
    dump["output"], dump["preopts"], dump["postopts"], dump["ripsubopts"], dump["downloadedsubs"] = self.generateOptions(
      inputfile, info=info, original=original, tagdata=tagdata, analyzer_recommendations=analyzer_recommendations
    )
    if self.canBypassConvert(inputfile, info, dump["output"]):
      dump["output"] = dump["input"]
      dump["output"]["bypassConvert"] = True
      dump["preopts"] = None
      dump["postopts"] = None
      dump["ripsubopts"] = None
      dump["downloadedsubs"] = None
    else:
      parsed = self.converter.parse_options(dump["output"])
      input_dir, filename, input_extension = self.parseFile(inputfile)
      outputfile, _ = self.getOutputFile(input_dir, filename, input_extension)
      cmds = self.converter.ffmpeg.generateCommands(outputfile, parsed, dump["preopts"], dump["postopts"])
      dump["ffmpeg_commands"] = []
      dump["ffmpeg_commands"].append(self.printableFFMPEGCommand(cmds))
      for suboptions in dump["ripsubopts"] or []:
        subparsed = self.converter.parse_options(suboptions)
        extension = self.getSubExtensionFromCodec(suboptions["format"])
        suboutputfile = self.getSubOutputFileFromOptions(inputfile, suboptions, extension)
        subcmds = self.converter.ffmpeg.generateCommands(suboutputfile, subparsed)
        dump["ffmpeg_commands"].append(self.printableFFMPEGCommand(subcmds))
      for sub in dump["downloadedsubs"] or []:
        self.log.debug("Cleaning up downloaded sub %s which was only used to simulate options." % (sub))
        self.removeFile(sub)

    return json.dumps(dump, sort_keys=False, indent=4).replace("\\\\", "\\").replace('\\"', '"')

  # Generate a dict of data about a source file
  def generateSourceDict(self, inputfile, tagdata=None):
    """
    Build a serializable dict describing the source file's streams and format.

    Calls isValidSource() and returns a tuple of (source_dict, MediaInfo).
    Used by jsonDump() to populate the input section of the options preview.
    """
    output = {}
    _, _, input_extension = self.parseFile(inputfile)
    output["extension"] = input_extension
    probe = self.isValidSource(inputfile, tagdata)
    self.titleDispositionCheck(probe)
    if probe:
      output.update(probe.json)
    else:
      output["error"] = "Invalid input, unable to read"
    return output, probe

  # Pass over audio and subtitle streams to ensure the language properties are safe, return any adjustments made to SWL/AWL
  def safeLanguage(self, info, tagdata=None):
    """
    Normalize stream language codes and expand allowed language lists as needed.

    Standardizes undefined language tags, optionally appends the original
    content language from TMDB metadata, and relaxes audio/subtitle language
    whitelists if no streams match. Returns the (possibly modified) awl and
    swl lists.
    """
    # Per-job isolation: the original-language expansion below must not leak
    # into the next file of a batch (walkDir reuses one MediaProcessor).
    # Restore the configured default audio/subtitle languages captured on
    # the first call, and work on copies of the allow-lists.
    baseline = getattr(self, "_language_baseline", None)
    if baseline is None or baseline[0] is not self.settings:
      self._language_baseline = (self.settings, self.settings.adl, self.settings.sdl)
    else:
      self.settings.adl, self.settings.sdl = baseline[1], baseline[2]

    awl = list(self.settings.awl or [])
    original_language = None
    if self.settings.audio_original_language and tagdata:
      try:
        original_language = tagdata.original_language
        if awl and original_language not in awl:
          self.log.debug("Appending %s to allowed audio languages [include-original-language]." % (original_language))
          awl.append(original_language)
          self.settings.adl = self.settings.adl or original_language
      except KeyboardInterrupt:
        raise
      except Exception:
        self.log.exception("Exception while trying to determine original language [include-original-language].")

    swl = list(self.settings.swl or [])
    if self.settings.subtitle_original_language and tagdata:
      try:
        original_language = tagdata.original_language
        if swl and original_language not in swl:
          self.log.debug("Appending %s to allowed subtitle languages [include-original-language]." % (original_language))
          swl.append(original_language)
          self.settings.sdl = self.settings.sdl or original_language
      except KeyboardInterrupt:
        raise
      except Exception:
        self.log.exception("Exception while trying to determine original language [include-original-language].")

    # Loop through audio streams and clean up language metadata by standardizing undefined languages and applying the ADL setting
    for a in info.audio:
      a.metadata["language"] = getAlpha3TCode(a.metadata.get("language"), self.settings.adl)

    if len(awl) > 0 and not any(a.metadata.get("language") in awl and self.validDisposition(a, self.settings.ignored_audio_dispositions) for a in info.audio):
      self.log.debug("No valid audio tracks found, relaxing audio language restrictions.")
      awl = []

    # Prep subtitle streams by cleaning up languages and setting SDL
    for s in info.subtitle:
      s.metadata["language"] = getAlpha3TCode(s.metadata.get("language"), self.settings.sdl)

    # An SDH-only track still means the language is present: it is kept when no
    # plain track of that language exists, so it must not relax the whitelist.
    # A whitelisted external sidecar (e.g. movie.en.srt) also counts: it is
    # embedded later, and relaxing here would keep every foreign track ahead of it.
    if (
      len(swl) > 0
      and not any(s.metadata.get("language") in swl and self.validDisposition(s, self._ignored_subtitle_dispositions_except_hi()) for s in info.subtitle)
      and not self._has_whitelisted_external_sub(info, swl)
    ):
      self.log.debug("No valid subtitle tracks found, relaxing subtitle language restrictions.")
      swl = []

    return awl, swl

  # Check and see if clues about the disposition are in the title
  def titleDispositionCheck(self, info):
    """
    Set disposition flags on streams whose title metadata contains known keywords.

    Maps title keywords like 'comment', 'hearing', 'sdh', and 'forced' to
    their corresponding FFmpeg disposition flags on each stream.

    No-op when ``info`` is ``None`` — callers such as ``generateSourceDict``
    invoke this before checking whether the probe succeeded, so we have
    to tolerate an unreadable source rather than blowing up.
    """
    if info is None:
      return
    for stream in info.streams:
      title = stream.metadata.get("title", "").lower()
      for k, flag in self._TITLE_DISPO_MAP.items():
        if k in title:
          stream.disposition[flag] = True
          self.log.debug("Found %s in stream title, setting %s disposition to True." % (k, flag))

  # Get source audio tracks that meet criteria for being the same based on codec combination, language, and dispostion
  def mapStreamCombinations(self, audiostreams):
    """
    Identify groups of audio streams that are likely duplicates.

    Checks stream-codec-combinations settings to find sequences of streams
    with the same codec pattern, language, and dispositions. Returns a list
    of index groups, where each group is a list of stream indexes that are
    considered copies.
    """
    combinations = []
    for combo in self.settings.stream_codec_combinations:
      indexes = self.sublistIndexes([x.codec for x in audiostreams], combo)
      self.log.debug("Found indexes %s where codec parameters matched combination %s" % (indexes, combo))
      for index in indexes:
        stream_sublist = audiostreams[index : index + len(combo)]
        language_sublist = [x.metadata["language"] for x in stream_sublist]
        dispo_sublist = [dict(x.disposition) for x in stream_sublist]
        for x in dispo_sublist:
          x["default"] = False
        same_language = all(x == language_sublist[0] for x in language_sublist)
        same_dispo = all(x == dispo_sublist[0] for x in dispo_sublist)
        if same_language and same_dispo:
          combinations.append([x.index for x in stream_sublist])
    self.log.debug("The following stream indexes have been identified as being copies: %s [stream-codec-combinations]." % combinations)
    return combinations

  # Iterate through generated options and remove potential duplicate streams based on mapped combinations
  def purgeDuplicateStreams(self, combinations, options, info, acodecs, uacodecs):
    """
    Remove duplicate audio streams from the options list.

    For each stream combination identified by mapStreamCombinations(),
    keeps the best stream (preferring copy, then highest bitrate, then
    default) and removes the rest. Returns True if any streams were purged.
    """
    purge = []
    for combo in combinations:
      filtered_options = [x for x in options if x["map"] in combo]
      channels = sorted(list(set([x["channels"] for x in filtered_options])), reverse=True)
      for c in channels:
        same_channel_options = [x for x in filtered_options if x["channels"] == c]
        if len(same_channel_options) > 1:
          allowed_codecs = uacodecs if c <= 2 and uacodecs else acodecs
          if any(x for x in same_channel_options if x["codec"] == "copy" and self.getSourceStream(x["map"], info).codec in allowed_codecs):
            # Remuxable stream found but other audio streams of same channel quantity present
            self.duplicateStreamSort(same_channel_options, info)
            purge.extend(same_channel_options[1:])
          else:
            codecs = [self.getSourceStream(x["map"], info).codec if x["codec"] == "copy" else x["codec"] for x in same_channel_options]
            for codec in set(codecs):
              same_codec_options = [
                x for x in same_channel_options if Converter.codec_name_to_ffprobe_codec_name(x["codec"]) == codec or (x["codec"] == "copy" and self.getSourceStream(x["map"], info).codec == codec)
              ]
              if len(same_codec_options) > 1:
                # No remuxable streams but 2 streams of the output codec are being created
                self.duplicateStreamSort(same_codec_options, info)
                purge.extend(same_codec_options[1:])
    self.log.debug("Purging the following streams: %s" % json.dumps(purge))
    self.log.info("Found %d streams that can be removed from the output file since they will be duplicates [stream-codec-combinations]." % len(purge))
    for p in purge:
      try:
        options.remove(p)
      except Exception:
        self.log.debug("Unable to purge stream, may already have been removed.")
    return len(purge) > 0

  # Sorter used by purgeDuplicateStreams
  def duplicateStreamSort(self, options, info):
    """Sort stream options in-place: copy first, then by default, then by bitrate descending."""
    # A copied stream from a source without a bitrate tag carries bitrate=None;
    # sort those last instead of raising TypeError and failing the job.
    options.sort(key=lambda x: x.get("bitrate") or 0, reverse=True)
    options.sort(key=lambda x: self.getSourceStream(x["map"], info).disposition["default"], reverse=True)
    options.sort(key=lambda x: x["codec"] == "copy", reverse=True)

  # Get indexes for sublists
  def sublistIndexes(self, x, y):
    """Return all starting indexes at which sublist y appears within list x."""
    indexes = []
    occ = [i for i, a in enumerate(x) if a == y[0]]
    for b in occ:
      if x[b : b + len(y)] == y:
        indexes.append(b)
    return indexes

  # Ensure ffprobe variant of codec is present
  def ffprobeSafeCodecs(self, codecs):
    """
    Ensure the FFprobe codec name is included alongside the FFmpeg encoder name.

    Some codecs have different names in ffprobe vs ffmpeg (e.g. 'h264' vs
    'libx264'). This adds the ffprobe name to the list so remux detection
    works correctly. Returns the (possibly extended) codec list.
    """
    if codecs:
      ffpcodec = Converter.codec_name_to_ffprobe_codec_name(codecs[0])
      if ffpcodec and ffpcodec not in codecs:
        self.log.debug("Codec pool is missing the FFPROBE value of the primary conversion codec %s which will prevent remuxing, adding %s to the list." % (codecs[0], ffpcodec))
        codecs.append(ffpcodec)
    return codecs

  def _get_analyzer_recommendations(self, inputfile, info):
    """Return bounded per-job analyzer recommendations for the current input."""
    analyzer_config = getattr(self.settings, "analyzer", None) or {}
    if not analyzer_config.get("enabled"):
      return AnalyzerRecommendations()

    backend = (analyzer_config.get("backend") or "").strip().lower()
    try:
      if backend == "openvino":
        observations = OpenVINOAnalyzerBackend(analyzer_config).analyze(inputfile=inputfile, info=info)
      else:
        self.log.warning("Analyzer backend '%s' is not supported, skipping analyzer recommendations." % backend)
        return AnalyzerRecommendations()
    except OpenVINOAnalyzerError as exc:
      self.log.warning("Analyzer backend unavailable, continuing without analyzer recommendations: %s" % exc)
      return AnalyzerRecommendations()
    except Exception:
      self.log.exception("Analyzer backend failed unexpectedly, continuing without analyzer recommendations.")
      return AnalyzerRecommendations()

    return build_recommendations(observations, analyzer_config)

  @staticmethod
  def _codec_family(codec):
    """Return a normalized codec family name for analyzer-driven reordering."""
    if not codec:
      return codec

    normalized = codec.lower()
    aliases = {
      "hevc": "h265",
      "x265": "h265",
      "x264": "h264",
    }
    for prefix in ["h265", "hevc", "x265", "h264", "x264", "av1", "vp9"]:
      if normalized.startswith(prefix):
        return aliases.get(prefix, prefix)
    return aliases.get(normalized, normalized)

  @classmethod
  def _reorder_codec_pool(cls, codec_pool, preferred_order):
    """Return codec_pool reordered by preferred_order while preserving mapped encoder priority within a family."""
    if not preferred_order:
      return codec_pool

    reordered = []
    seen = set()
    preferred_families = [cls._codec_family(codec) for codec in preferred_order]

    for family in preferred_families:
      for codec in codec_pool:
        if cls._codec_family(codec) == family and codec not in seen:
          reordered.append(codec)
          seen.add(codec)

    for codec in codec_pool:
      if codec not in seen:
        reordered.append(codec)
        seen.add(codec)
    return reordered or codec_pool

  @staticmethod
  def _merge_video_filters(current_filter, additional_filters):
    """Merge new video filters into an existing comma-separated filter string."""
    filters = [f for f in (current_filter or "").split(",") if f]
    for new_filter in additional_filters or []:
      if new_filter and new_filter not in filters:
        filters.append(new_filter)
    return ",".join(filters) if filters else None

  @staticmethod
  def _serialize_analyzer_recommendations(recommendations):
    """Convert analyzer recommendations into a compact serializable dict."""
    payload = {
      "codec_order": recommendations.codec_order,
      "bitrate_ratio_multiplier": recommendations.bitrate_ratio_multiplier,
      "max_bitrate_ceiling": recommendations.max_bitrate_ceiling,
      "preset": recommendations.preset,
      "filters": recommendations.filters,
      "force_reencode": recommendations.force_reencode,
      "reasons": recommendations.reasons,
    }
    return {key: value for key, value in payload.items() if value not in (None, [], False, "")}

  def _log_analyzer_recommendations(self, recommendations):
    """Emit a structured log line when analyzer recommendations are present."""
    payload = self._serialize_analyzer_recommendations(recommendations)
    if payload:
      self.log.info("Analyzer recommendations: %s" % json.dumps(payload, sort_keys=True))

  # Generate a dict of options to be passed to FFMPEG based on selected settings and the source file parameters and streams
  def generateOptions(self, inputfile, info=None, original=None, tagdata=None, analyzer_recommendations=None):
    """
    Build the full FFmpeg options dict for converting the input file.

    Analyses all video, audio, and subtitle streams against configured
    settings (codecs, languages, bitrates, dispositions, HDR, hardware
    acceleration) and returns a 5-tuple of:
    (options, preopts, postopts, ripsubopts, downloaded_subs)

    Returns (None, None, None, None, None) if the file cannot be probed.
    """
    sources = [inputfile]
    ripsubopts = []

    codecs = self.converter.ffmpeg.codecs
    pix_fmts = self.converter.ffmpeg.pix_fmts

    info = info or self.converter.probe(inputfile, posters_as_video=False)

    if not info:
      self.log.error("FFPROBE returned no value for inputfile %s (exists: %s), either the file does not exist or is not a format FFPROBE can read." % (inputfile, os.path.exists(inputfile)))
      return None, None, None, None, None

    self.titleDispositionCheck(info)
    self.cleanDispositions(info)

    awl, swl = self.safeLanguage(info, tagdata)
    analyzer_recommendations = analyzer_recommendations or self._get_analyzer_recommendations(inputfile, info)
    self._log_analyzer_recommendations(analyzer_recommendations)

    try:
      self.log.info("Input Data: %s" % json.dumps(info.json, sort_keys=False))
    except Exception:
      self.log.exception("Unable to print input file data")

    ###############################################################
    # Video stream
    ###############################################################
    video_settings, vcodecs, vcodec, _hdrOutput = self._select_video_codec(inputfile, info, codecs, pix_fmts, tagdata, analyzer_recommendations=analyzer_recommendations)

    ###############################################################
    # Audio streams
    ###############################################################
    self.log.debug("Reading audio streams.")
    audio_settings = self._build_audio_settings(inputfile, info, awl, tagdata)

    ###############################################################
    # Subtitle streams
    ###############################################################
    self.log.debug("Reading subtitle streams.")
    subtitle_settings, downloaded_subs = self._build_subtitle_settings(inputfile, info, swl, original, tagdata, sources, ripsubopts, video_settings, vcodecs)

    ###############################################################
    # Attachments
    ###############################################################
    attachments = []
    cover_art = info.cover_art
    for f in info.attachment:
      if f in cover_art:
        self.log.debug("Dropping cover art attachment stream %d [strip-cover-art]." % f.index)
        continue
      if f.codec in self.settings.attachmentcodec and "mimetype" in f.metadata and "filename" in f.metadata:
        attachment = {"map": f.index, "codec": "copy", "filename": f.metadata["filename"], "mimetype": f.metadata["mimetype"]}
        attachments.append(attachment)

    ###############################################################
    # Chapters / external metadata
    ###############################################################
    metadata_map = []
    keep_metadata = False
    metadata_file = self.scanForExternalMetadata(inputfile)
    if metadata_file:
      self.log.info("Adding metadata file %s to sources and mapping metadata." % (metadata_file))
      sources.append(metadata_file)
      metadata_map = ["-map_chapters", str(sources.index(metadata_file)), "-map_metadata", str(sources.index(metadata_file))]
      if self.settings.strip_metadata:
        # Per-job override carried on the options dict; never mutate settings
        # (that would leak into later files of a batch).
        self.log.debug("Disabling strip-metadata for this file since metadata will be coming from external metadata file [strip-metadata].")
        keep_metadata = True

    ###############################################################
    # Assemble options and build FFmpeg flags
    ###############################################################
    options = {"source": sources, "format": self.settings.output_format, "video": video_settings, "audio": audio_settings, "subtitle": subtitle_settings, "attachment": attachments}
    if keep_metadata:
      options["_keep_metadata"] = True

    # Annotate action (copy vs transcode) for display in the log viewer
    if video_settings and video_settings.get("codec"):
      video_settings["action"] = "copy" if video_settings["codec"] == "copy" else "transcode"
    for a in audio_settings:
      if a.get("codec"):
        a["action"] = "copy" if a["codec"] == "copy" else "transcode"
    for s in subtitle_settings:
      if s.get("codec"):
        s["action"] = "copy" if s["codec"] == "copy" else "transcode"

    if self.settings.subencoding:
      options["sub-encoding"] = self.settings.subencoding

    # Carry the resolved VAAPI overlay through to the runtime fallback ladder.
    # The hw tier never reads this — tier 1 ffmpeg invocation stays byte-identical
    # with or without `video.vaapi` set. Only the hw_alt retry copy applies it.
    try:
      _hdr_input = bool(self.isHDRInput(info.video)) if info and getattr(info, "video", None) else False
    except Exception:
      _hdr_input = False
    hdr_settings = getattr(self.settings, "hdr", None) or {}
    if _hdr_input and isinstance(hdr_settings, dict) and hdr_settings.get("vaapi"):
      options["_vaapi_overlay"] = hdr_settings.get("vaapi") or {}
    else:
      options["_vaapi_overlay"] = getattr(self.settings, "vaapi", None) or {}

    preopts, postopts = self._build_preopts_postopts(vcodec, vcodecs, info, codecs, pix_fmts, options, metadata_map)

    self._warn_unsupported_encoders(codecs, [video_settings] + audio_settings + subtitle_settings + attachments)

    return options, preopts, postopts, ripsubopts, downloaded_subs

  def _build_audio_settings(self, inputfile, info, awl, tagdata):
    """Process all audio streams and return the audio_settings list."""
    audio_settings = []
    blocked_audio_languages = []
    blocked_audio_dispositions = []
    acombinations = self.mapStreamCombinations(info.audio)
    allowua = self.settings.ua_enabled and any(self.settings.ua)

    ua_codecs = self.ffprobeSafeCodecs(self.settings.ua)
    self.log.debug("Pool universal audio codecs is %s." % (ua_codecs))

    acodecs = self.ffprobeSafeCodecs(self.settings.acodec)
    self.log.debug("Pool of audio codecs is %s." % (acodecs))

    for a in info.audio:
      self.log.info("Audio detected for stream %s - %s %s %d channel." % (a.index, a.codec, a.metadata["language"], a.audio_channels))
      allowua = self._process_audio_stream(a, inputfile, info, awl, allowua, blocked_audio_languages, blocked_audio_dispositions, audio_settings, tagdata, acodecs=acodecs, ua_codecs=ua_codecs)

    # Defensive fallback: if every audio stream got filtered out (typically
    # because the source was mistagged with `hearing_impaired` or another
    # ignored disposition on its primary track), retry without language /
    # disposition filtering rather than fail the conversion. The user gets
    # at least one audio stream and a clear warning instead of a hard
    # "Conversion has no audio streams, aborting" abort.
    if info.audio and not audio_settings:
      self.log.warning(
        "All %d source audio stream(s) were filtered out by language / disposition rules — relaxing filters and accepting them as a fallback so the conversion can proceed." % len(info.audio)
      )
      relaxed_awl: list[str] = []  # accept any language
      relaxed_blocked_dispos: set[str] = set()  # ignore disposition exclusions
      relaxed_blocked_lang: set[str] = set()
      for a in info.audio:
        self._process_audio_stream(a, inputfile, info, relaxed_awl, allowua, relaxed_blocked_lang, relaxed_blocked_dispos, audio_settings, tagdata, acodecs=acodecs, ua_codecs=ua_codecs)

    self.purgeDuplicateStreams(acombinations, audio_settings, info, acodecs, ua_codecs)

    try:
      self.log.debug("Triggering audio track sort [audio.sorting-sorting].")
      audio_settings = self.sortStreams(audio_settings, self.settings.audio_sorting, awl, self.settings.audio_sorting_codecs or acodecs, info, acombinations, tagdata)
    except Exception:
      self.log.exception("Error sorting output stream options [audio.sorting-default-sorting].")
    audio_settings = self._place_atmos_extra_copies(audio_settings)

    try:
      default_candidates = [x for x in audio_settings if x.get("debug") != ATMOS_EXTRA_COPY_DEBUG]
      self.setDefaultAudioStream(self.sortStreams(default_candidates, self.settings.audio_sorting_default, awl, self.settings.audio_sorting_codecs or acodecs, info, acombinations, tagdata))
    except Exception:
      self.log.exception("Unable to set the default audio stream.")

    return audio_settings

  def _build_subtitle_settings(self, inputfile, info, swl, original, tagdata, sources, ripsubopts, video_settings, vcodecs):
    """Process all subtitle streams and return (subtitle_settings, downloaded_subs).

    Mutates sources (external metadata), ripsubopts (rip opts), and video_settings (burn filter).
    """
    subtitle_settings = []
    blocked_subtitle_languages = []
    blocked_subtitle_dispositions = []
    valid_external_subs = []

    scodecs = self.ffprobeSafeCodecs(self.settings.scodec)
    self.log.debug("Pool of subtitle text based codecs is %s." % (scodecs))

    scodecs_image = self.ffprobeSafeCodecs(self.settings.scodec_image)
    self.log.debug("Pool of subtitle image based codecs is %s." % (scodecs_image))

    prefer_non_hi_subs = "hearing_impaired" in [BaseCodec.DISPO_ALTS.get(x, x) for x in self.settings.ignored_subtitle_dispositions] and len(info.subtitle) > 1
    # Drop an SDH track only when its own language has a plain track that will be kept.
    non_hi_languages = self._non_hi_subtitle_languages(info) if prefer_non_hi_subs else set()

    if not self.settings.ignore_embedded_subs:
      for s in info.subtitle:
        self.log.info("Subtitle detected for stream %s - %s %s." % (s.index, s.codec, s.metadata["language"]))
        self._process_subtitle_stream(
          s,
          inputfile,
          info,
          swl,
          blocked_subtitle_languages,
          blocked_subtitle_dispositions,
          subtitle_settings,
          valid_external_subs,
          ripsubopts,
          tagdata,
          prefer_non_hi_subs=prefer_non_hi_subs and s.metadata.get("language") in non_hi_languages,
          scodecs=scodecs,
          scodecs_image=scodecs_image,
        )

    downloaded_subs = []
    try:
      downloaded_subs = self.subtitles.downloadSubtitles(inputfile, info.subtitle, swl, original, tagdata)
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.exception("Unable to download subitltes [download-subs].")

    if not self.settings.embedonlyinternalsubs:
      valid_external_subs = self.subtitles.scanForExternalSubs(inputfile, swl, valid_external_subs)

    prefer_non_hi_external_subs = prefer_non_hi_subs or (
      "hearing_impaired" in [BaseCodec.DISPO_ALTS.get(x, x) for x in self.settings.ignored_subtitle_dispositions] and (len(info.subtitle) + len(valid_external_subs)) > 1
    )
    if prefer_non_hi_external_subs:
      external_streams = [x.subtitle[0] for x in valid_external_subs if x.subtitle]
      non_hi_languages = non_hi_languages | self._non_hi_subtitle_languages(info, extra_streams=external_streams)

    for external_sub in valid_external_subs:
      external_language = external_sub.subtitle[0].metadata.get("language") if external_sub.subtitle else None
      self._process_external_sub(
        external_sub,
        inputfile,
        swl,
        blocked_subtitle_languages,
        blocked_subtitle_dispositions,
        subtitle_settings,
        sources,
        tagdata,
        prefer_non_hi_subs=prefer_non_hi_external_subs and external_language in non_hi_languages,
      )

    try:
      self.setDefaultSubtitleStream(subtitle_settings)
    except Exception:
      self.log.exception("Unable to set the default subtitle stream.")

    try:
      burnfilter = self.subtitles.burnSubtitleFilter(inputfile, info, swl, valid_external_subs, tagdata)
    except Exception:
      burnfilter = None
      self.log.exception("Encountered an error while trying to determine which subtitle stream for subtitle burn [burn-subtitle].")
    if burnfilter and self.isDolbyVisionProfile5(info.video):
      self.log.warning("Not burning subtitles into Dolby Vision profile 5 video: burning needs a re-encode, which would ruin its colours [dolby-vision-p5].")
      burnfilter = None
    if burnfilter:
      self.log.debug("Found valid subtitle stream to burn into video, video cannot be copied [burn-subtitles].")
      video_settings["codec"] = vcodecs[0]
      video_settings["filter"] = video_settings["filter"] + "," + burnfilter if video_settings.get("filter") else burnfilter
      self.log.debug("Setting video filter to burn subtitle filter %s." % video_settings["filter"])
      video_settings["debug"] += ".burn-subtitles"

    try:
      subtitle_settings = self.sortStreams(subtitle_settings, self.settings.sub_sorting, swl, self.settings.sub_sorting_codecs or (scodecs + scodecs_image), info, tagdata=tagdata)
    except Exception:
      self.log.exception("Error sorting output stream options [subtitle.sorting-sorting].")

    return subtitle_settings, downloaded_subs

  def _build_preopts_postopts(self, vcodec, vcodecs, info, codecs, pix_fmts, options, metadata_map):
    """Build FFmpeg preopts and postopts lists, including hardware acceleration setup."""
    preopts = []
    postopts = ["-threads", str(self.settings.threads), "-metadata:g", "encoding_tool=SMA-NG"] + metadata_map

    if options.get("format") in ["mp4"]:
      strict_codecs = {"truehd", "opus", "dts"}
      flagged_codecs = sorted({c for a in options["audio"] if (c := self.getCodecFromOptions(a, info)) in strict_codecs})
      if flagged_codecs:
        self.log.info("Adding -strict experimental for mp4 muxing of %s [adaptive-strict-experimental]." % ", ".join(flagged_codecs))
        postopts.extend(["-strict", "experimental"])

    # -strict unofficial lets the MP4 muxer write the Dolby Vision
    # configuration box (dvcC/dvvC); detected from the first frame's RPU or
    # the container's DOVI configuration record.
    # Not needed when strip-dolby-vision removes the record, which only happens
    # for HEVC/AV1 output (see _video_bsf).
    dv_out_family = self._codec_family(info.video.codec if vcodec == "copy" else vcodec)
    dv_stripped = dv_out_family in ("h265", "av1") and self.stripsDolbyVision(info.video)
    if (self.isDolbyVision(info.video.framedata) or isinstance(getattr(info.video, "dv_profile", None), int)) and not dv_stripped:
      postopts.extend(["-strict", "unofficial"])

    skips_hw_input = vcodec != "copy" and getattr(Converter.encoder(vcodec), "skips_hw_input", False)
    if skips_hw_input:
      self.log.info("Skipping hardware input setup: %s is a software encoder alias [omx-removed]." % vcodec)
    if vcodec != "copy" and not skips_hw_input:
      try:
        opts, device = self.setAcceleration(info.video.codec, info.video.pix_fmt, codecs, pix_fmts)
        preopts.extend(opts)
        # FFmpeg 8.x inserts an implicit auto_scale between the decoder and a
        # QSV encoder when -hwaccel_output_format=qsv is in effect and no -vf
        # is supplied. auto_scale cannot pass qsv surfaces through, so filter
        # negotiation fails ("Impossible to convert between ... 'auto_scale_0'").
        # Inject a vpp_qsv passthrough so the GPU pipeline stays intact.
        if "qsv" in vcodec and "-hwaccel_output_format" in opts and opts[opts.index("-hwaccel_output_format") + 1] == "qsv" and not (options.get("video") or {}).get("filter"):
          # Fold any operator-configured downscale into the single vpp_qsv:
          # letting the codec append its own scale_qsv afterwards chains two
          # QSV VPP sessions, which aborts graph init on ffmpeg 8.x/iHD
          # (same failure shape as job 22893's redundant format-only pass).
          # Pop width/height ONLY when the fold actually consumed them —
          # an unresolvable single-dimension target (source dims
          # unprobeable) stays on the stream so the codec's expression-
          # based scale path still fires instead of silently shipping at
          # source resolution.
          video_opts = options["video"]
          target_w = video_opts.get("width")
          target_h = video_opts.get("height")
          video_opts["filter"] = self._qsv_passthrough_filter(info, video_opts.get("pix_fmt"), target_width=target_w, target_height=target_h)
          if (target_w or target_h) and "w=" in video_opts["filter"]:
            video_opts.pop("width", None)
            video_opts.pop("height", None)
          self.log.debug("Injected %s to preserve QSV GPU pipeline [hwaccel-output-format]." % video_opts["filter"])
        elif "qsv" in vcodec:
          self._fold_scale_into_explicit_qsv_filter(info, options.get("video") or {})
        for k in self.settings.hwdevices:
          if k in vcodec:
            match = self.settings.hwdevices[k]
            self.log.debug("Found a matching device %s for encoder %s [hwdevices]." % (match, vcodec))
            if not device:
              self.log.debug("No device was set by the decoder, setting device to %s for encoder %s [hwdevices]." % (match, vcodec))
              preopts.extend(self._init_hw_device_opts(k, "sma", match))
              if k != "qsv":
                options["video"]["device"] = "sma"
            elif device == match:
              self.log.debug("Device was already set by the decoder, using same device %s for encoder %s [hwdevices]." % (device, vcodec))
              if k != "qsv":
                options["video"]["device"] = "sma"
            else:
              self.log.debug("Device was already set by the decoder but does not match encoder, using secondary device %s for encoder %s [hwdevices]." % (match, vcodec))
              preopts.extend(self._init_hw_device_opts(k, "sma2", match))
              if k != "qsv":
                options["video"]["device"] = "sma2"
                options["video"]["decode_device"] = "sma"
            break
      except KeyboardInterrupt:
        raise
      except Exception:
        self.log.exception("Error when trying to determine hardware acceleration support.")

    # Streams are mapped by explicit whitelist, but make the exclusions
    # explicit so only video/audio/subtitle streams can reach the mux.
    # Data streams (timecode, bin_data, dvb data) are never wanted in the
    # output. Attachment streams (embedded fonts, cover art) are dropped
    # unless the operator opted in via attachment-codec on a container that
    # supports them — MP4 cannot carry them at all and fails the mux with
    # "Attachment stream not supported".
    postopts.extend(["-map", "-0:d"])
    if options.get("format") == "mp4":
      postopts.extend(["-map", "-0:t"])
      self.log.info("Dropping attachment streams for mp4 output [adaptive-strip-attachments].")
    elif not options.get("attachment"):
      postopts.extend(["-map", "-0:t"])
      self.log.info("Dropping attachment streams, none selected by attachment-codec [adaptive-strip-attachments].")

    # VFR-source preservation: when remuxing a Matroska variable-frame-rate
    # source into mp4, ffmpeg's default vsync can produce non-monotonic DTS
    # and the mux fails. Pass -fps_mode passthrough so original timestamps
    # are preserved. We do this only for mp4 outputs, and only when the
    # source looks like it might be VFR (unknown field order, or an unusual
    # non-integer fps).
    # A max-fps cap needs ffmpeg to drop frames (-r:v); passthrough would keep them all.
    if options.get("format") == "mp4" and self._source_likely_vfr(info) and not options["video"].get("fps"):
      if "-fps_mode" not in postopts and "-vsync" not in postopts:
        self.log.info("Source looks VFR; passing -fps_mode passthrough to preserve PTS/DTS [adaptive-vfr-passthrough].")
        postopts.extend(["-fps_mode", "passthrough"])

    user_preopts, user_postopts = self._user_ffmpeg_opts()
    preopts.extend(user_preopts)
    postopts.extend(user_postopts)
    if options["video"].get("fps"):
      postopts = self._drop_non_cfr_fps_mode(postopts)

    tag = self._copy_video_tag(info.video) if vcodec == "copy" else None
    if tag:
      postopts.extend(["-tag:v", tag])
      self.log.info("Tagging copied video stream as %s" % tag)

    return preopts, postopts

  def _copy_video_tag(self, video):
    """Container tag for a copied HEVC stream, or None for other codecs."""
    if video.codec not in ["x265", "h265", "hevc"]:
      return None
    # Profile 5 has no HEVC-compatible base layer, so it must be signalled
    # as dvh1; players (Apple in particular) only engage Dolby Vision then.
    return "dvh1" if self.isDolbyVisionProfile5(video) else "hvc1"

  # An hvcC record is 23 bytes before its VPS/SPS/PPS arrays.
  _HVCC_HEADER_SIZE = 23

  def _copy_video_bsf(self, video, output_format, bsf):
    """``bsf`` for a copied video stream, with hevc_mp4toannexb first when the MP4 needs it.

    An HEVC source whose hvcC holds no parameter sets (they are only in-band)
    would be copied into an MP4 sample entry that cannot be initialised, and
    the output fails to probe. hevc_mp4toannexb lets the MP4 muxer rebuild the
    hvcC from the in-band parameter sets. A normal hvcC is left alone: the
    filter would add parameter sets in-band at every keyframe. A size of 0 or
    None is left alone too: an HEVC Matroska stream with no CodecPrivate does
    not probe or decode, and the filter does not repair it.
    """
    size = video.extradata_size
    if output_format != "mp4" or video.codec not in ["x265", "h265", "hevc"] or not size or size > self._HVCC_HEADER_SIZE:
      return bsf
    self.log.info("Copied HEVC stream has no parameter sets in its hvcC (extradata %d bytes); adding hevc_mp4toannexb so the MP4 hvcC is rebuilt [hevc-copy-empty-hvcc]." % size)
    return "hevc_mp4toannexb,%s" % bsf if bsf else "hevc_mp4toannexb"

  @staticmethod
  def _force_reencode(vcodec, fallback, vdebug, reason, only_if_copy=False):
    """Mark the video stream for re-encoding: return ``(vcodec, vdebug)``.

    *reason* is the ``.tag`` appended to the debug string. With *only_if_copy*
    *fallback* (the first pool codec) replaces *vcodec* only while it is still ``copy``
    (the tag is appended either way).
    """
    if not only_if_copy or vcodec == "copy":
      vcodec = fallback
    return vcodec, vdebug + reason

  def _video_codec_pool(self, hdr_input):
    """Allowed video codecs (video-codec, or hdr.codec for HDR input), with ffprobe names added."""
    vcodecs = self.settings.hdr.get("codec", []) if hdr_input and len(self.settings.hdr.get("codec", [])) > 0 else self.settings.vcodec
    return self.ffprobeSafeCodecs(vcodecs)

  def _video_bsf(self, video, output_codec, strip_hdr_sei=False):
    """filter_units bsf for the bitstream that lands in the output, or None.

    NAL types are codec-specific: SEI is type 6 in H.264 but 39/40
    (prefix/suffix SEI) in HEVC, where type 6 is RADL_R, so pass the codec
    that is actually written (the source codec when copying).
    """
    bsf_family = self._codec_family(output_codec)
    sei_types = {"h264": ["6"], "h265": ["39", "40"]}.get(bsf_family or "")
    remove_types: list[str] = []
    if self.settings.removebvs and self.hasBitstreamVideoSubs(video.framedata):
      if sei_types:
        self.log.debug("Found side data type with closed captioning [remove-bitstream-subs]")
        remove_types.extend(sei_types)
      else:
        self.log.debug("Closed captioning side data found but output codec %s has no SEI NAL filter; leaving bitstream untouched [remove-bitstream-subs]." % bsf_family)
    if strip_hdr_sei and bsf_family == "h265":
      # Drop HDR SEI (mastering display / content light) from an HEVC stream
      # that is no longer HDR. Prefix SEI only, as before.
      remove_types.append("39")
    filters = []
    if bsf_family in ("h265", "av1") and self.stripsDolbyVision(video):
      # dovi_rpu strip drops the RPU and the DOVI configuration record (so no
      # dvcC/dvvC or Matroska block addition mapping is written); NAL 63 is the
      # HEVC profile 7 enhancement layer, useless without the RPU.
      filters.append("dovi_rpu=strip=1")
      if bsf_family == "h265":
        remove_types.append("63")
    if remove_types:
      filters.append("filter_units=remove_types=%s" % "|".join(dict.fromkeys(remove_types)))
    return ",".join(filters) or None

  def stripsDolbyVision(self, video):
    """True when strip-dolby-vision is on and ``video`` carries Dolby Vision
    that can safely be removed: the container's DOVI record names a profile
    other than 5 (profile 5 has no base layer; frame side data alone does not
    say which profile it is) and FFmpeg has the dovi_rpu bitstream filter."""
    if not getattr(self.settings, "strip_dolby_vision", False) or video is None:
      return False
    profile = getattr(video, "dv_profile", None)
    if not isinstance(profile, int) or profile == 5:
      return False
    try:
      return "dovi_rpu" in self.converter.ffmpeg.bsfs
    except Exception:
      return False

  def _log_dolby_vision_strip(self, video, output_codec, copying=False):
    """One log line saying what strip-dolby-vision did for this job, or why it kept Dolby Vision.

    Returns False when nothing was logged, leaving a re-encode to the generic
    ``[dolby-vision]`` warning (the encoder drops Dolby Vision anyway)."""
    if not getattr(self.settings, "strip_dolby_vision", False) or video is None:
      return False
    has_dv = isinstance(getattr(video, "dv_profile", None), int) or self.isDolbyVision(video.framedata)
    if not has_dv:
      return False
    family = self._codec_family(output_codec)
    if self.stripsDolbyVision(video):
      if family in ("h265", "av1"):
        self.log.info("Stripping Dolby Vision (profile %s) from the video stream; the output keeps the HDR10/HLG/SDR base layer [strip-dolby-vision]." % video.dv_profile)
        return True
      if not copying:
        return False
      self.log.warning(
        "strip-dolby-vision is on but the copied video is %s, which dovi_rpu cannot strip (HEVC and AV1 only); leaving Dolby Vision in place [strip-dolby-vision]." % (family or output_codec)
      )
      return True
    if self.isDolbyVisionProfile5(video):
      self.log.warning("strip-dolby-vision is on but the source is Dolby Vision profile 5, which has no base layer to keep; leaving Dolby Vision in place [dolby-vision-p5].")
    elif not isinstance(getattr(video, "dv_profile", None), int):
      self.log.warning(
        "strip-dolby-vision is on but the source has Dolby Vision frame metadata without a DOVI configuration record, so its profile is unknown; leaving Dolby Vision in place [strip-dolby-vision]."
      )
    else:
      self.log.warning("strip-dolby-vision is on but this FFmpeg has no dovi_rpu bitstream filter (FFmpeg 7.1 or newer); leaving Dolby Vision in place [strip-dolby-vision].")
    return True

  def _select_video_codec(self, inputfile, info, codecs, pix_fmts, tagdata, analyzer_recommendations=None):
    """
    Analyse the video stream and determine encoding parameters.

    Returns a 4-tuple: (video_settings dict, vcodecs list, vcodec str, hdrOutput bool).
    """
    self.log.debug("Reading video stream.")
    self.log.debug("Video codec detected: %s." % info.video.codec)
    self.log.debug("Pix Fmt: %s." % info.video.pix_fmt)
    self.log.debug("Profile: %s." % info.video.profile)

    vdebug = "video"
    hdrInput = self.isHDRInput(info.video)
    if hdrInput:
      vdebug = vdebug + ".hdrInput"

    vcodecs = self._video_codec_pool(hdrInput)
    analyzer_recommendations = analyzer_recommendations or AnalyzerRecommendations()
    vcodecs = self._reorder_codec_pool(vcodecs, analyzer_recommendations.codec_order)
    self.log.debug("Pool of video codecs is %s." % (vcodecs))
    plan = self._video_copy_gates(inputfile, info, hdrInput, vcodecs, analyzer_recommendations, vdebug)

    vfieldorder = info.video.field_order

    plan = self._video_rate_targets(info, vcodecs, plan)
    plan = self._video_hdr_overlay(hdrInput, vcodecs, plan)
    plan = self._video_pix_fmt(info, pix_fmts, hdrInput, vcodecs, plan)
    plan = self._video_analyzer_fps_dv(info, vcodecs, analyzer_recommendations, plan)

    vframedata = self.normalizeFramedata(info.video.framedata, hdrInput) if self.settings.dynamic_params else None
    if plan.vpix_fmt and vframedata and "pix_fmt" in vframedata and vframedata["pix_fmt"] != plan.vpix_fmt:
      self.log.debug("Pix_fmt is changing, will not preserve framedata")
      vframedata = None
      # range_filter = "scale=in_range=full:out_range=limited"
      # vfilter = vfilter + "," + range_filter if vfilter else range_filter

    # SDR-in -> SDR-out: hdrOutput resolution below already requires
    # hdrInput, and _resolve_hdr_color_tags only emits HDR colour
    # signalling when hdrOutput is True, so an SDR source can never be
    # mislabelled as HDR regardless of bit-depth. Preserve the source
    # bit-depth and Main10/High10 profile so 10-bit SDR releases
    # (common for x265 SDR content) stay 10-bit through the encode
    # and avoid the banding caused by an unnecessary 10->8 downsample.
    hdrOutput = self.isHDROutput(plan.vpix_fmt, plan.bit_depth) and hdrInput
    if plan.dv_p5_copy:
      # The copied stream is the source's, not the abandoned re-encode's: keep
      # its HDR SEI (mastering display / content light) and HDR stream title.
      hdrOutput = hdrInput

    vcolor_primaries, vcolor_transfer, vcolor_space = _resolve_hdr_color_tags(hdrInput, hdrOutput, self.settings.hdr)

    # filter_units NAL types are codec-specific: SEI is type 6 in H.264 but
    # 39/40 (prefix/suffix SEI) in HEVC, where type 6 is RADL_R — removing
    # it would delete real pictures. Pick SEI types for the codec that
    # actually lands in the output bitstream (source codec when copying).
    vbsf = self._video_bsf(info.video, info.video.codec if plan.vcodec == "copy" else plan.vcodec, strip_hdr_sei=hdrInput and not hdrOutput)
    if plan.vcodec == "copy":
      vbsf = self._copy_video_bsf(info.video, self.settings.output_format, vbsf)

    dv_strip_logged = self._log_dolby_vision_strip(info.video, info.video.codec if plan.vcodec == "copy" else plan.vcodec, copying=plan.vcodec == "copy")
    if not dv_strip_logged and plan.vcodec != "copy" and self.isDolbyVision(info.video.framedata):
      self.log.warning(
        "Source has Dolby Vision metadata but the video stream is being re-encoded with %s; the Dolby Vision RPU will be dropped and the output will play as the HDR10/SDR base layer [dolby-vision]."
        % plan.vcodec
      )

    self.log.debug("Video codec: %s." % plan.vcodec)
    self.log.debug("Video bitrate: %s." % plan.vbitrate)
    self.log.debug("Video maxrate: %s." % plan.vmaxrate)
    self.log.debug("Video bufsize: %s." % plan.vbufsize)
    self.log.debug("Video level: %s." % plan.vlevel)
    self.log.debug("Video profile: %s." % plan.vprofile)
    self.log.debug("Video preset: %s." % plan.vpreset)
    self.log.debug("Video pix_fmt: %s." % plan.vpix_fmt)
    self.log.debug("Video field order: %s." % vfieldorder)
    self.log.debug("Video width: %s." % plan.vwidth)
    self.log.debug("Video debug %s." % plan.vdebug)
    self.log.debug("Video framedata: %s." % vframedata)
    self.log.debug("Video filter: %s." % plan.vfilter)
    self.log.debug("Video bit depth: %d." % plan.bit_depth)
    self.log.debug("Video bsf: %s." % vbsf)
    self.log.debug("Video codec parameters %s." % plan.vparams)

    # Reconcile the encoder profile with the final output bit-depth before
    # capping frames (so the cap sees the corrected profile). The output
    # depth follows the chosen pix_fmt, falling back to the source depth when
    # pix_fmt is unset (the surface format then tracks the source). This
    # repairs the main10-on-8-bit mismatch that otherwise aborts hevc_qsv /
    # hevc_vaapi at init with encoder_init_failed.
    final_output_bit_depth = pix_fmts.get(plan.vpix_fmt, 0) or plan.source_bit_depth
    plan = plan._replace(vprofile=self._reconcile_profile_to_bit_depth(plan.vcodec, plan.vprofile, final_output_bit_depth))

    # Cap b-frames / ref-frames to profile limits so HEVC main / H.264 baseline
    # don't crash the encoder with "too many reference frames" or "B-frames not
    # allowed". Adaptive pre-flight per the golden rule: degrade settings
    # rather than fail.
    vb_frames, vref_frames = self._cap_frames_to_profile(plan.vcodec, plan.vprofile, plan.vb_frames, plan.vref_frames)
    plan = plan._replace(vb_frames=vb_frames, vref_frames=vref_frames)

    plan = self._video_same_family_clamp(info, plan)

    plan = self._video_rate_control(info, plan)

    vmaxrate, vbufsize = self._clamp_vbv_to_level(plan.vcodec, plan.vlevel, plan.vbitrate, plan.vmaxrate, plan.vbufsize)
    plan = plan._replace(vmaxrate=vmaxrate, vbufsize=vbufsize)

    self.log.info("Creating %s video stream from source stream %d." % (plan.vcodec, info.video.index))

    video_settings = {
      "codec": plan.vcodec,
      "map": info.video.index,
      "bitrate": plan.vbitrate,
      "maxrate": plan.vmaxrate,
      "bufsize": plan.vbufsize,
      "level": plan.vlevel,
      "profile": plan.vprofile,
      "preset": plan.vpreset,
      "pix_fmt": plan.vpix_fmt,
      "field_order": vfieldorder,
      "width": plan.vwidth,
      "height": plan.vheight,
      "filter": plan.vfilter,
      "params": plan.vparams,
      "framedata": vframedata,
      "bsf": vbsf,
      "debug": plan.vdebug,
      "look_ahead_depth": plan.vlook_ahead_depth,
      "b_frames": plan.vb_frames,
      "ref_frames": plan.vref_frames,
      "color_primaries": vcolor_primaries,
      "color_transfer": vcolor_transfer,
      "color_space": vcolor_space,
    }
    if plan.vfps:
      video_settings["fps"] = plan.vfps
    if plan.dims_override:
      # The override dims ARE the corrected geometry (e.g. undoing a hybrid
      # 1920x1088 stretch): scale exactly to them. The default pad mode
      # would emit pad=W:H smaller than the scaled picture and abort.
      video_settings["mode"] = "stretch"
    if plan.vglobal_quality and plan.vglobal_quality > 0:
      if plan.vbitrate:
        self.log.debug("global_quality=%d configured but bitrate target is set; ICQ will be ignored in favor of VBR." % plan.vglobal_quality)
      else:
        video_settings["global_quality"] = plan.vglobal_quality
    video_settings["title"] = self.videoStreamTitle(info.video, video_settings, hdr=hdrOutput, tagdata=tagdata)

    return video_settings, vcodecs, plan.vcodec, hdrOutput

  def _video_copy_gates(self, inputfile, info, hdrInput, vcodecs, analyzer_recommendations, vdebug):
    """Decide whether the source video stream can be copied.

    Applies the custom/force-reencode/bitrate/width/dims/level/profile gates and
    returns the resulting codec and debug tag plus the sizing inputs they set.
    """
    vcodec = "copy" if info.video.codec in vcodecs else vcodecs[0]

    # Custom
    try:
      if blockVideoCopy and blockVideoCopy(self, info.video, inputfile):
        self.log.info("Custom video stream copy check is preventing copying the stream.")
        vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".custom")
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.exception("Custom video stream copy check error.")

    # force-reencode: operator explicitly wants the video stream rebuilt (e.g.
    # to fix a broken GOP/keyframe grid) even though its codec is already in the
    # accepted pool and would otherwise be copied. Copying can't apply
    # codec-parameters like -g, so honour the request by re-encoding.
    if self.settings.force_reencode and vcodec == "copy":
      self.log.info("Force-reencode is enabled; video stream will be re-encoded rather than copied [force-reencode].")
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".force-reencode")

    vbitrate_estimate = self.estimateVideoBitrate(info)
    vbitrate_ratio = self.settings.vbitrateratio.get(info.video.codec, self.settings.vbitrateratio.get("*", 1.0))
    # Unknown source bitrate (estimate None, or negative when assumed audio
    # exceeds the container bitrate): no ratio/max-bitrate/clamp maths is
    # possible, so leave the target unset and let ICQ/CRF drive the encode.
    vbitrate_unknown = not vbitrate_estimate or vbitrate_estimate <= 0
    vbitrate = None if vbitrate_unknown else vbitrate_estimate * vbitrate_ratio
    if vbitrate and analyzer_recommendations.bitrate_ratio_multiplier:
      vbitrate = vbitrate * analyzer_recommendations.bitrate_ratio_multiplier
    analyzer_max_bitrate = analyzer_recommendations.max_bitrate_ceiling
    effective_vmaxbitrate = self.settings.vmaxbitrate
    hdr_unlimited = False
    if hdrInput:
      hdr_max_bitrate = self.settings.hdr.get("max_bitrate", -1)
      if hdr_max_bitrate >= 0:
        effective_vmaxbitrate = hdr_max_bitrate
        hdr_unlimited = hdr_max_bitrate == 0
    if analyzer_max_bitrate and not hdr_unlimited:
      effective_vmaxbitrate = min(effective_vmaxbitrate, analyzer_max_bitrate) if effective_vmaxbitrate else analyzer_max_bitrate
    if vbitrate_unknown:
      self.log.debug("Source video bitrate is unknown; skipping bitrate ratio and max-bitrate checks [video-bitrate-unknown].")
    else:
      self.log.debug("Using video bitrate ratio of %f, which results in %f changing to %f." % (vbitrate_ratio, vbitrate_estimate, vbitrate))
    if effective_vmaxbitrate and vbitrate and vbitrate > effective_vmaxbitrate:
      self.log.debug("Overriding video bitrate. Codec cannot be copied because video bitrate is too high [video-max-bitrate].")
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".max-bitrate")
      vbitrate = effective_vmaxbitrate

    vwidth = None
    if self.settings.vwidth and self.settings.vwidth < info.video.video_width:
      self.log.debug("Video width is over the max width, it will be downsampled. Video stream can no longer be copied [video-max-width].")
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".max-width")
      vwidth = self.settings.vwidth

    # Runtime-only explicit output dimensions (manual.py --repair-hybrid
    # reencode). Both axes are forced so the encoder applies a corrective
    # scale — this intentionally resamples the picture (undoing a prior
    # stretch), so it always implies a re-encode.
    vheight = None
    dims_override = getattr(self.settings, "video_dims_override", None)
    if dims_override:
      vwidth, vheight = int(dims_override[0]), int(dims_override[1])
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".dims-override", only_if_copy=True)
      self.log.info("Explicit output dimensions %dx%d requested; video stream will be re-encoded with a corrective scale [video-dims-override]." % (vwidth, vheight))

    vlevel = self.settings.video_level
    if self.settings.video_level and info.video.video_level and (info.video.video_level > self.settings.video_level):
      self.log.debug("Video level %0.1f. Codec cannot be copied because video level is too high [video-max-level]." % (info.video.video_level))
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".max-level")

    vprofile = None
    if hdrInput and len(self.settings.hdr.get("profile")) > 0:
      if info.video.profile in self.settings.hdr.get("profile"):
        vprofile = info.video.profile
      else:
        vprofile = self.settings.hdr.get("profile")[0]
        self.log.debug("Overriding video profile. Codec cannot be copied because profile is not approved [hdr-profile].")
        vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".hdr-profile-fmt")
    else:
      if len(self.settings.vprofile) > 0:
        target_family = self._codec_family(info.video.codec if vcodec == "copy" else vcodec)
        if info.video.profile in self.settings.vprofile and self._codec_family(info.video.codec) == target_family:
          vprofile = info.video.profile
        elif info.video.profile in self.settings.vprofile:
          # Same profile name, different codec family (H.264 "Main" is not HEVC "main"): the stream is being
          # re-encoded anyway, so take the first listed profile the target encoder accepts (none fits: no
          # profile) and let the bit-depth step pick the depth match.
          vprofile = self._first_listed_profile(target_family)
        else:
          self.log.debug("Video profile is not supported. Video stream can no longer be copied [video-profile].")
          vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".profile")
          vprofile = self._first_listed_profile(self._codec_family(vcodec))
    return _VideoPlan(
      vcodec=vcodec,
      vdebug=vdebug,
      vbitrate_estimate=vbitrate_estimate,
      vbitrate_unknown=vbitrate_unknown,
      vbitrate=vbitrate,
      analyzer_max_bitrate=analyzer_max_bitrate,
      effective_vmaxbitrate=effective_vmaxbitrate,
      vwidth=vwidth,
      vheight=vheight,
      dims_override=dims_override,
      vlevel=vlevel,
      vprofile=vprofile,
    )

  def _video_rate_targets(self, info, vcodecs, plan):
    """Pick bitrate/maxrate/bufsize from the CRF profile ladder, max-bitrate and analyzer ceiling."""
    vcodec, vdebug, vbitrate, vbitrate_estimate, vbitrate_unknown, effective_vmaxbitrate, analyzer_max_bitrate = (
      plan.vcodec,
      plan.vdebug,
      plan.vbitrate,
      plan.vbitrate_estimate,
      plan.vbitrate_unknown,
      plan.effective_vmaxbitrate,
      plan.analyzer_max_bitrate,
    )
    vmaxrate = None
    vbufsize = None
    src_height = info.video.video_height
    is_uhd = src_height is not None and src_height > 1080
    is_hd = src_height is not None and 720 <= src_height <= 1080
    profile_match = None if vbitrate_unknown else self._match_bitrate_profile(vbitrate_estimate, hd=is_hd, uhd=is_uhd)
    if profile_match and profile_match["target"] >= vbitrate_estimate:
      self.log.debug("Bitrate profile target %dkbps is not below source %dkbps; not forcing a re-encode [crf-profiles]." % (profile_match["target"], vbitrate_estimate))
      profile_match = None
    if profile_match:
      vbitrate = profile_match["target"]
      vmaxrate = "%dk" % profile_match["maxrate"]
      vbufsize = "%dk" % (profile_match["maxrate"] * 2)
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".crf-profile")
      self.log.debug("Bitrate profile matched at source %dkbps: target=%dkbps maxrate=%s bufsize=%s [crf-profiles]." % (vbitrate_estimate, vbitrate, vmaxrate, vbufsize))
    elif effective_vmaxbitrate > 0:
      # When the cap forced the re-encode, max-bitrate is the average target;
      # give the VBV room to peak above it so complex scenes (grain, motion,
      # dark gradients) are not starved. Otherwise max-bitrate is the ceiling.
      peak = VBV_PEAK_RATIO if ".max-bitrate" in vdebug else 1.0
      vmaxrate = "%dk" % int(effective_vmaxbitrate * peak)
      vbufsize = "%dk" % int(effective_vmaxbitrate * peak * 2)
      self.log.debug("Setting VBV maxrate=%s bufsize=%s from max-bitrate [video-max-bitrate]." % (vmaxrate, vbufsize))

    if analyzer_max_bitrate:
      if vbitrate and vbitrate > analyzer_max_bitrate:
        vbitrate = analyzer_max_bitrate
      if vmaxrate:
        vmaxrate = "%dk" % min(int(vmaxrate[:-1]), analyzer_max_bitrate)
        vbufsize = "%dk" % (int(vmaxrate[:-1]) * 2)
      elif analyzer_max_bitrate > 0:
        vmaxrate = "%dk" % analyzer_max_bitrate
        vbufsize = "%dk" % (analyzer_max_bitrate * 2)
    return plan._replace(vcodec=vcodec, vdebug=vdebug, vbitrate=vbitrate, vmaxrate=vmaxrate, vbufsize=vbufsize, profile_match=profile_match)

  def _video_hdr_overlay(self, hdrInput, vcodecs, plan):
    """Overlay HDR-specific filter/preset/params/scalars onto the video settings."""
    vcodec, vdebug = plan.vcodec, plan.vdebug
    # HDR settings overlay onto video settings: for each scalar field the
    # `hdr.<field>` value wins only when the operator has explicitly set
    # it (i.e. it differs from the schema's "unset" sentinel). Otherwise
    # the corresponding `video.<field>` value carries through. This lets
    # the YAML hdr block hold only HDR-specific deltas (e.g. colour-tag
    # codec-parameters) instead of repeating every video tuning verbatim.
    vfilter = self.settings.vfilter or None
    if hdrInput and self.settings.hdr.get("filter"):
      vfilter = self.settings.hdr.get("filter")
    if hdrInput and self.settings.hdr.get("filter") and self.settings.hdr.get("forcefilter"):
      self.log.debug("Video HDR force filter is enabled. Video stream can no longer be copied [hdr-force-filter].")
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".hdr-force-filter")
    elif not hdrInput and vfilter and self.settings.vforcefilter:
      self.log.debug("Video force filter is enabled. Video stream can no longer be copied [video-force-filter].")
      vfilter = self.settings.vfilter
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".force-filter")

    vpreset = self.settings.preset or None
    if hdrInput and self.settings.hdr.get("preset"):
      vpreset = self.settings.hdr.get("preset")

    # codec_params: HDR contribution is appended to (not replacing) the
    # video codec_params so operators only need to write HDR-specific
    # additions (e.g. colour metadata) in the hdr block.
    vparams = self.settings.codec_params or ""
    if hdrInput and self.settings.hdr.get("codec_params"):
      hdr_params = self.settings.hdr.get("codec_params")
      vparams = ((vparams.rstrip() + " " + hdr_params.lstrip()).strip()) if vparams else hdr_params
    vparams = vparams or None

    # Scalar overlay: hdr value wins only when it's non-sentinel.
    hdr_look_ahead = self.settings.hdr.get("look_ahead_depth", 0)
    vlook_ahead_depth = hdr_look_ahead if (hdrInput and hdr_look_ahead > 0) else self.settings.look_ahead_depth
    hdr_global_quality = self.settings.hdr.get("global_quality", 0)
    vglobal_quality = hdr_global_quality if (hdrInput and hdr_global_quality > 0) else self.settings.global_quality
    hdr_b_frames = self.settings.hdr.get("b_frames", -1)
    vb_frames = hdr_b_frames if (hdrInput and hdr_b_frames >= 0) else self.settings.b_frames
    hdr_ref_frames = self.settings.hdr.get("ref_frames", -1)
    vref_frames = hdr_ref_frames if (hdrInput and hdr_ref_frames >= 0) else self.settings.ref_frames
    return plan._replace(
      vcodec=vcodec,
      vdebug=vdebug,
      vfilter=vfilter,
      vpreset=vpreset,
      vparams=vparams,
      vlook_ahead_depth=vlook_ahead_depth,
      vglobal_quality=vglobal_quality,
      vb_frames=vb_frames,
      vref_frames=vref_frames,
    )

  def _video_pix_fmt(self, info, pix_fmts, hdrInput, vcodecs, plan):
    """Resolve the output pix_fmt and keep it compatible with the encoder's bit depth."""
    vcodec, vdebug = plan.vcodec, plan.vdebug
    vpix_fmt = None
    if hdrInput and len(self.settings.hdr.get("pix_fmt")) > 0:
      if info.video.pix_fmt in self.settings.hdr.get("pix_fmt"):
        vpix_fmt = info.video.pix_fmt if self.settings.keep_source_pix_fmt else self.settings.hdr.get("pix_fmt")[0]
      else:
        vpix_fmt = self.settings.hdr.get("pix_fmt")[0]
        self.log.debug("Overriding video pix_fmt. Codec cannot be copied because pix_fmt is not approved [hdr-pix-fmt].")
        vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".hdr-pix_fmt")
    elif not hdrInput and len(self.settings.pix_fmt):
      if info.video.pix_fmt in self.settings.pix_fmt:
        vpix_fmt = info.video.pix_fmt if self.settings.keep_source_pix_fmt else self.settings.pix_fmt[0]
      else:
        vpix_fmt = self.settings.pix_fmt[0]
        self.log.debug("Overriding video pix_fmt. Codec cannot be copied because pix_fmt is not approved [pix-fmt].")
        vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".pix_fmt")

    # Bit depth pix-fmt safety check
    source_bit_depth = pix_fmts.get(info.video.pix_fmt, 0)
    output_bit_depth = pix_fmts.get(vpix_fmt, 0)
    bit_depth = output_bit_depth or source_bit_depth
    self.log.debug("Source bit-depth %d, output %d, using depth %d." % (source_bit_depth, output_bit_depth, bit_depth))

    if vcodec != "copy":
      vencoder = Converter.encoder(vcodec)
      if vencoder and not vencoder.supportsBitDepth(bit_depth):
        self.log.debug("Selected video encoder %s does not support bit depth %d." % (vcodec, bit_depth))
        vpix_fmt = None
        viable_formats = sorted([x for x in pix_fmts if pix_fmts[x] <= vencoder.max_depth], key=lambda x: pix_fmts[x], reverse=True)
        match = re.search(r"yuv[a-z]?[0-9]{3}", info.video.pix_fmt)
        if match:
          vpix_fmt = next((x for x in viable_formats if match.group(0) in x), None)
        if vpix_fmt:
          self.log.info("Pix-fmt adjusted to %s in order to maintain compatible bit-depth <=%d." % (vpix_fmt, vencoder.max_depth))
        else:
          self.log.debug("No viable pix-fmt option found for bit-depth %d, leave as %s." % (vencoder.max_depth, vpix_fmt))
    return plan._replace(vcodec=vcodec, vdebug=vdebug, vpix_fmt=vpix_fmt, source_bit_depth=source_bit_depth, bit_depth=bit_depth)

  def _video_analyzer_fps_dv(self, info, vcodecs, analyzer_recommendations, plan):
    """Apply analyzer recommendations, the frame-rate cap and the Dolby Vision profile 5 copy rule."""
    vcodec, vdebug, vfilter, vpreset = plan.vcodec, plan.vdebug, plan.vfilter, plan.vpreset
    if analyzer_recommendations.force_reencode and vcodec == "copy":
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".analyzer-force-reencode")

    if analyzer_recommendations.filters:
      vfilter = self._merge_video_filters(vfilter, analyzer_recommendations.filters)
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".analyzer-filter", only_if_copy=True)

    if analyzer_recommendations.preset and vcodec != "copy":
      vpreset = analyzer_recommendations.preset
      vdebug = vdebug + ".analyzer-preset"

    # Frame-rate cap: a source faster than video.max-fps is re-encoded at
    # that rate (-r:v drops frames evenly). 0.2 % slack so rounding and true
    # 24p (24.000 vs 23.976) never cost a re-encode to drop 1 frame in 1000.
    vfps = None
    max_fps = self.settings.video_max_fps
    if max_fps and info.video.fps and info.video.fps > max_fps * 1.002:
      vfps = self._capped_fps(info.video.fps, max_fps)
      vcodec, vdebug = self._force_reencode(vcodec, vcodecs[0], vdebug, ".max-fps", only_if_copy=True)
      self.log.info("Source frame rate %.3f fps exceeds max-fps %s; re-encoding at %.3f fps [video-max-fps]." % (info.video.fps, max_fps, vfps))

    # Dolby Vision profile 5 has no HDR10/SDR base layer: the picture is
    # IPTPQc2 and only looks right once a player applies the RPU. A plain
    # re-encode drops the RPU and bakes in a green/purple picture, so copy
    # the stream instead, whatever asked for the re-encode.
    dv_p5_copy = vcodec != "copy" and self.isDolbyVisionProfile5(info.video)
    if dv_p5_copy:
      self.log.warning(
        "Source is Dolby Vision profile 5, which has no HDR10/SDR fallback layer; copying the video stream instead of re-encoding (%s) so its colours stay correct [dolby-vision-p5]."
        % vdebug.lstrip(".")
      )
      vcodec = "copy"
      vfilter = None
      vfps = None
      vdebug = vdebug + ".dv-p5-copy"
    return plan._replace(vcodec=vcodec, vdebug=vdebug, vfilter=vfilter, vpreset=vpreset, vfps=vfps, dv_p5_copy=dv_p5_copy)

  def _video_same_family_clamp(self, info, plan):
    """Cap a same-family re-encode's bitrate at the source estimate."""
    vcodec, vbitrate, vbitrate_estimate, vmaxrate, vbufsize = plan.vcodec, plan.vbitrate, plan.vbitrate_estimate, plan.vmaxrate, plan.vbufsize
    # Same-family re-encode (e.g. hevc -> hevc_qsv) at a bitrate above the
    # source's effective bitrate just bloats the output without quality gain
    # (hevc -> hevc_qsv outputs came out 9-14% larger), so cap the target at
    # the source estimate.
    if vcodec != "copy" and isinstance(vbitrate, (int, float)) and vbitrate_estimate:
      source_family = self._codec_family(info.video.codec)
      output_family = self._codec_family(vcodec)
      if source_family and source_family == output_family:
        soft_cap = vbitrate_estimate
        if vbitrate > soft_cap:
          self.log.warning(
            "Output video bitrate %.0fk exceeds source bitrate %.0fk for same-family %s -> %s re-encode; clamping to %.0fk [video-same-family-bitrate-clamp]."
            % (vbitrate, vbitrate_estimate, info.video.codec, vcodec, soft_cap)
          )
          vbitrate = soft_cap
          if vmaxrate and isinstance(vmaxrate, str) and vmaxrate.endswith("k"):
            try:
              if int(vmaxrate[:-1]) > soft_cap * 1.5:
                vmaxrate = "%dk" % int(soft_cap * 1.5)
                vbufsize = "%dk" % int(soft_cap * 3.0)
            except ValueError:
              pass
    return plan._replace(vbitrate=vbitrate, vmaxrate=vmaxrate, vbufsize=vbufsize)

  def _video_rate_control(self, info, plan):
    """Choose ICQ vs VBR rate control, the unknown-bitrate fallback and the minimum-bitrate floor."""
    vcodec, vdebug, vbitrate, vmaxrate, vbufsize, vbitrate_unknown, vglobal_quality, vwidth, vheight, effective_vmaxbitrate, profile_match, analyzer_max_bitrate = (
      plan.vcodec,
      plan.vdebug,
      plan.vbitrate,
      plan.vmaxrate,
      plan.vbufsize,
      plan.vbitrate_unknown,
      plan.vglobal_quality,
      plan.vwidth,
      plan.vheight,
      plan.effective_vmaxbitrate,
      plan.profile_match,
      plan.analyzer_max_bitrate,
    )
    # Rate-control selection for forced re-encodes. When the re-encode was
    # not requested for bitrate reasons (profile/pix-fmt/filter/custom/
    # force-reencode), a ratio-derived VBR target just re-inflicts the
    # source's starvation on a second generation (e.g. a 450k HEVC source
    # re-encoded at 450k x ratio). Prefer quality-governed rate control:
    # drop the bitrate target so the operator's global-quality (ICQ)
    # takes over below. maxrate/bufsize must also be cleared: QSV picks
    # QVBR (not ICQ) when global_quality and maxrate are both set, and
    # QVBR with a zero bitrate target fails encoder init. Bitrate-driven
    # re-encodes (max-bitrate exceeded, crf-profile ladder match, analyzer
    # bitrate ceiling — the ceiling implies a VBV cap the analyzer asked
    # for, so ICQ without VBV would discard it) keep explicit VBR targets.
    bitrate_driven = ".max-bitrate" in vdebug or profile_match is not None or bool(analyzer_max_bitrate)
    if vcodec != "copy" and vbitrate and not bitrate_driven and vglobal_quality and vglobal_quality > 0:
      self.log.info("Re-encode is not bitrate-driven (%s); dropping %dk bitrate target in favor of global-quality %d [icq-rate-control]." % (vdebug, vbitrate, vglobal_quality))
      vbitrate = None
      vmaxrate = None
      vbufsize = None
      vdebug = vdebug + ".icq"
    elif vcodec != "copy" and vbitrate_unknown and not vbitrate:
      vdebug = vdebug + ".bitrate-unknown"
      encoder = next((c for c in video_codec_list if c.codec_name == vcodec), None)
      if encoder is not None and encoder.requires_bitrate_target():
        # No usable constant-quality mode: a conservative resolution-based
        # target beats FFmpeg's silent 200 kb/s default.
        vbitrate = self._unknown_bitrate_fallback_kbps(info.video, vwidth, vheight, effective_vmaxbitrate)
        self.log.info("Source bitrate is unknown and %s has no constant-quality mode; using fallback bitrate %dk [video-bitrate-fallback]." % (vcodec, vbitrate))
      elif encoder is not None and encoder.keeps_vbv_without_target():
        # libx264/libx265 CRF and Apple Silicon VideoToolbox -q:v honour VBV,
        # so the max-bitrate / HDR / analyzer ceiling stays as a capped CRF.
        if vmaxrate:
          self.log.info("Source bitrate is unknown; encoding at constant quality capped by maxrate %s bufsize %s [icq-rate-control]." % (vmaxrate, vbufsize))
      elif vmaxrate or vbufsize:
        # No capped CRF: libvpx-vp9 / libaom-av1 reject VBV without a bitrate
        # (EINVAL), QSV ICQ picks QVBR with a zero target and fails init, and
        # NVENC/VAAPI CQP and SVT-AV1 ignore it.
        self.log.info("Source bitrate is unknown; encoding at constant quality and dropping VBV maxrate/bufsize [icq-rate-control].")
        vmaxrate = None
        vbufsize = None
    # Separate step so the [video-bitrate-fallback] target gets the floor too.
    if vcodec != "copy" and vbitrate and self.settings.vminbitrate and vbitrate < self.settings.vminbitrate:
      self.log.info("Video bitrate target %dk is below the configured floor; raising to %dk [video-min-bitrate]." % (vbitrate, self.settings.vminbitrate))
      vbitrate = self.settings.vminbitrate
      vdebug = vdebug + ".min-bitrate"
      # Keep the VBV ceiling above the raised target; QSV/VAAPI refuse
      # bitrate > maxrate at encoder init.
      if vmaxrate and isinstance(vmaxrate, str) and vmaxrate.endswith("k"):
        try:
          if int(vmaxrate[:-1]) < vbitrate:
            vmaxrate = "%dk" % int(vbitrate)
            vbufsize = "%dk" % int(vbitrate * 2)
        except ValueError:
          pass
    return plan._replace(vbitrate=vbitrate, vmaxrate=vmaxrate, vbufsize=vbufsize, vdebug=vdebug)

  def _process_audio_stream(self, a, inputfile, info, awl, allowua, blocked_audio_languages, blocked_audio_dispositions, audio_settings, tagdata, acodecs=None, ua_codecs=None):
    """
    Evaluate a single audio stream and append settings entries to audio_settings.

    Handles language/disposition filtering, universal-audio downmix creation,
    codec selection, bitrate calculations, and copy-original logic.

    acodecs/ua_codecs: ffprobe-filtered codec pools from generateOptions(); when None
    the method falls back to self.settings.acodec / self.settings.ua.

    Returns the (possibly updated) allowua flag.
    """
    if acodecs is None:
      acodecs = self.settings.acodec
    if ua_codecs is None:
      ua_codecs = self.settings.ua
    if not self._audio_stream_allowed(a, inputfile, info, awl, blocked_audio_languages, blocked_audio_dispositions, tagdata):
      return allowua

    ua, uadata = self._audio_universal_data(a, inputfile, info, allowua, ua_codecs, tagdata)

    plan = self._audio_codec_selection(a, inputfile, ua, acodecs, ua_codecs)
    plan = self._audio_bitrate_limits(a, plan, acodecs)
    plan = self._audio_atmos_policy(a, plan)

    self.log.debug("Audio codec: %s." % plan.acodec)
    self.log.debug("Channels: %s." % plan.audio_channels)
    self.log.debug("Bitrate: %s." % plan.abitrate)
    self.log.debug("VBR: %s." % plan.avbr)
    self.log.debug("Audio Profile: %s." % plan.aprofile)
    self.log.debug("Language: %s." % a.metadata["language"])
    self.log.debug("Filter: %s." % plan.afilter)
    self.log.debug("Disposition: %s." % plan.adisposition)
    self.log.debug("Debug: %s." % plan.adebug)

    # If the ua_first_only option is enabled, disable the ua option after the first audio stream is processed
    if ua and self.settings.ua_first_only:
      self.log.debug("Not creating any additional universal audio streams [universal-audio-first-stream-only].")
      allowua = False

    # Downmix 7.1 → 5.1 when the target encoder can't handle >6 channels
    # (native ac3/eac3/dca). A no-op for copy and higher-capacity encoders.
    plan = plan._replace(audio_channels=self._cap_audio_channels(plan.acodec, plan.audio_channels))

    absf = "aac_adtstoasc" if plan.acodec == "copy" and a.codec == "aac" and self.settings.aac_adtstoasc else None

    # Auto-resample for encoders with a native max sample rate. libfdk_aac
    # and the AAC encoders top out at 48 kHz; opus is 48 kHz native. If
    # source is higher (96 kHz / 192 kHz studio captures) the encoder
    # refuses to initialise. Force a downsample so the transcode succeeds.
    plan = plan._replace(absf=absf, asample=self._cap_audio_samplerate(plan.acodec, a.audio_samplerate, plan.asample))
    self._append_audio_settings(a, tagdata, audio_settings, blocked_audio_languages, uadata, plan)

    return allowua

  def _audio_stream_allowed(self, a, inputfile, info, awl, blocked_audio_languages, blocked_audio_dispositions, tagdata):
    """Return False when the custom skip hook or the language/disposition filters reject stream *a*."""
    # Custom skip
    try:
      if skipStream and skipStream(self, a, info, inputfile, tagdata):
        self.log.info("Audio stream %s will be skipped, custom skipStream function returned True." % (a.index))
        return False
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.exception("Custom audio stream skip check error for stream %s." % (a.index))

    if self.settings.force_audio_defaults and a.disposition.get("default"):
      self.log.debug("Audio stream %s is flagged as default, forcing inclusion [Audio.force-default]." % (a.index))
    else:
      if not self.validLanguage(a.metadata["language"], awl, blocked_audio_languages):
        return False
      if not self.validDisposition(a, self.settings.ignored_audio_dispositions, self.settings.unique_audio_dispositions, a.metadata["language"], blocked_audio_dispositions):
        return False
    return True

  def _audio_universal_data(self, a, inputfile, info, allowua, ua_codecs, tagdata):
    """Decide whether a universal-audio stream applies and build its settings (``None`` when not needed)."""
    try:
      ua = allowua and not (skipUA and skipUA(self, a, info, inputfile, tagdata))
    except KeyboardInterrupt:
      raise
    except Exception:
      ua = allowua
      self.log.exception("Custom skipUA method threw an exception.")

    # Create friendly audio stream if the default audio stream has too many channels
    uadata = None
    if ua and a.audio_channels > 2:
      if self.settings.ua_bitrate == 0:
        self.log.warning("Universal audio channel bitrate must be greater than 0, defaulting to %d [universal-audio-channel-bitrate]." % self.default_channel_bitrate)
        self.settings.ua_bitrate = self.default_channel_bitrate
      ua_bitrate = (self.default_channel_bitrate * 2) if (self.settings.ua_bitrate * 2) > (self.default_channel_bitrate * 2) else (self.settings.ua_bitrate * 2)
      ua_disposition = a.dispostr
      ua_filter = self.settings.ua_filter or None
      ua_profile = self.settings.ua_profile or None

      # Custom channel based filters
      ua_afilterchannel = self.settings.afilterchannels.get(a.audio_channels, {}).get(2)
      if ua_afilterchannel:
        ua_filter = "%s,%s" % (ua_filter, ua_afilterchannel) if ua_filter else ua_afilterchannel
        self.log.debug("Found an audio filter for converting from %d channels to %d channels. Applying filter %s to UA." % ((a.audio_channels, 2, ua_afilterchannel)))

      self.log.debug("Audio codec: %s." % ua_codecs[0])
      self.log.debug("Channels: 2.")
      self.log.debug("Filter: %s." % ua_filter)
      self.log.debug("Bitrate: %s." % ua_bitrate)
      self.log.debug("VBR: %s." % self.settings.ua_vbr)
      self.log.debug("Profile: %s." % ua_profile)
      self.log.debug("Language: %s." % a.metadata["language"])
      self.log.debug("Disposition: %s." % ua_disposition)

      uadata = {
        "map": a.index,
        "codec": ua_codecs[0],
        "channels": 2,
        "bitrate": ua_bitrate,
        "quality": self.settings.ua_vbr,
        "profile": ua_profile,
        "samplerate": self.settings.audio_samplerates[0] if len(self.settings.audio_samplerates) > 0 else None,
        "sampleformat": self.settings.audio_sampleformat,
        "filter": ua_filter,
        "language": a.metadata["language"],
        "disposition": ua_disposition,
        "debug": "universal-audio",
      }
      uadata["title"] = self.audioStreamTitle(a, uadata, tagdata=tagdata)
    return ua, uadata

  def _audio_codec_selection(self, a, inputfile, ua, acodecs, ua_codecs):
    """Pick codec, channels, bitrate, filter and sample rate for the main audio stream."""
    adebug = "audio"
    # If the universal audio option is enabled and the source audio channel is only stereo, the additional universal stream will be skipped and a single channel will be made regardless of codec preference to avoid multiple stereo channels
    afilter = None
    asample = None
    avbr = None
    aprofile = None
    if ua and a.audio_channels <= 2:
      self.log.debug("Overriding default channel settings because universal audio is enabled but the source is stereo [universal-audio].")
      acodec = "copy" if a.codec in ua_codecs else ua_codecs[0]
      audio_channels = a.audio_channels
      abitrate = (
        (a.audio_channels * self.default_channel_bitrate)
        if (a.audio_channels * self.settings.ua_bitrate) > (a.audio_channels * self.default_channel_bitrate)
        else (a.audio_channels * self.settings.ua_bitrate)
      )
      avbr = self.settings.ua_vbr
      aprofile = self.settings.ua_profile or None
      adebug = "universal-audio"

      # Custom
      try:
        if blockAudioCopy and blockAudioCopy(self, a, inputfile):
          self.log.info("Custom audio stream copy check is preventing copying the stream.")
          adebug = adebug + ".custom"
          acodec = ua_codecs[0]
      except KeyboardInterrupt:
        raise
      except Exception:
        self.log.exception("Custom audio stream copy check error.")

      # UA Filters
      afilter = self.settings.ua_filter or None
      if afilter and self.settings.ua_forcefilter:
        self.log.debug("Unable to copy codec because an universal audio filter is set [universal-audio-force-filter].")
        acodec = ua_codecs[0]
        adebug = adebug + ".force-filter"

      # Sample rates
      if len(self.settings.audio_samplerates) > 0 and a.audio_samplerate not in self.settings.audio_samplerates:
        self.log.debug("Unable to copy codec because audio sample rate %d is not approved [audio-sample-rates]." % (a.audio_samplerate))
        asample = self.settings.audio_samplerates[0]
        acodec = ua_codecs[0]
        adebug = adebug + ".audio-sample-rates"
    else:
      # If desired codec is the same as the source codec, copy to avoid quality loss
      acodec = "copy" if a.codec in acodecs else acodecs[0]
      avbr = self.settings.avbr
      aprofile = self.settings.aprofile or None
      # Audio channel adjustments
      if self.settings.maxchannels and a.audio_channels > self.settings.maxchannels:
        self.log.debug("Audio source exceeds maximum channels, can not be copied. Settings channels to %d [audio-max-channels]." % self.settings.maxchannels)
        adebug = adebug + ".max-channels"
        audio_channels = self.settings.maxchannels
        acodec = acodecs[0]
        abitrate = self.settings.maxchannels * self.settings.abitrate
      else:
        audio_channels = a.audio_channels
        abitrate = a.audio_channels * self.settings.abitrate

      # Custom
      try:
        if blockAudioCopy and blockAudioCopy(self, a, inputfile):
          self.log.debug("Custom audio stream copy check is preventing copying the stream.")
          adebug = adebug + ".custom"
          acodec = acodecs[0]
      except KeyboardInterrupt:
        raise
      except Exception:
        self.log.exception("Custom audio stream copy check error.")

      # Filters
      afilter = self.settings.afilter or None
      if afilter and self.settings.aforcefilter:
        self.log.debug("Unable to copy codec because an audio filter is set [audio-force-filter].")
        acodec = acodecs[0]
        adebug = adebug + ".audio-force-filter"

      # Custom channel based filters
      afilterchannel = self.settings.afilterchannels.get(a.audio_channels, {}).get(audio_channels)
      if afilterchannel:
        afilter = "%s,%s" % (afilter, afilterchannel) if afilter else afilterchannel
        self.log.debug("Found an audio filter for converting from %d channels to %d channels. Applying filter %s." % (a.audio_channels, audio_channels, afilterchannel))

      # Sample rates
      if len(self.settings.audio_samplerates) > 0 and a.audio_samplerate not in self.settings.audio_samplerates:
        self.log.info("Unable to copy codec because audio sample rate %d is not approved [audio-sample-rates]." % (a.audio_samplerate))
        asample = self.settings.audio_samplerates[0]
        acodec = acodecs[0]
        adebug = adebug + ".audio-sample-rates"
    return _AudioPlan(acodec=acodec, audio_channels=audio_channels, abitrate=abitrate, avbr=avbr, aprofile=aprofile, adebug=adebug, afilter=afilter, asample=asample, adisposition=a.dispostr)

  def _audio_bitrate_limits(self, a, plan, acodecs):
    """Apply the source-derived bitrate, max-bitrate override and same-codec clamp."""
    acodec, abitrate, audio_channels = plan.acodec, plan.abitrate, plan.audio_channels
    # Bitrate calculations/overrides
    if self.settings.abitrate == 0:
      self.log.debug("Attempting to set bitrate based on source stream bitrate.")
      try:
        if not a.bitrate:
          raise ValueError("source stream reports no bitrate")
        abitrate = ((a.bitrate / 1000) / a.audio_channels) * audio_channels
      except Exception:
        self.log.warning("Unable to determine audio bitrate from source stream %s, defaulting to %d per channel." % (a.index, self.default_channel_bitrate))
        abitrate = audio_channels * self.default_channel_bitrate
    if self.settings.amaxbitrate and abitrate > self.settings.amaxbitrate:
      self.log.debug("Calculated bitrate of %d exceeds maximum bitrate %d, setting to max value [audio-max-bitrate]." % (abitrate, self.settings.amaxbitrate))
      abitrate = self.settings.amaxbitrate
      acodec = acodecs[0]

    # Same-codec re-encode never benefits from a higher target bitrate than
    # the source — it just bloats the file with no quality gain. Clamp the
    # chosen bitrate down to the source bitrate when we're re-encoding into
    # the same codec we read.
    if acodec != "copy" and acodec == a.codec and a.bitrate:
      source_kbps = int(a.bitrate / 1000)
      if source_kbps > 0 and abitrate > source_kbps:
        self.log.warning("Output audio bitrate %dk exceeds source bitrate %dk for same-codec %s re-encode; clamping to source [audio-same-codec-bitrate-clamp]." % (abitrate, source_kbps, acodec))
        abitrate = source_kbps
    return plan._replace(abitrate=abitrate, acodec=acodec)

  def _audio_atmos_policy(self, a, plan):
    """Force copy (or an extra copy for MP4) for Atmos streams."""
    acodec = plan.acodec
    # Force copy if Atmos. TrueHD in MP4 is unplayable on most clients (Plex
    # transcodes it), so in MP4 output a TrueHD Atmos stream keeps its
    # converted stream first and the TrueHD Atmos is copied alongside it.
    atmos_extra_copy = False
    if self.settings.audio_atmos_force_copy and self.isAudioStreamAtmos(a):
      if acodec != "copy" and self.settings.output_format == "mp4" and a.codec in self._MP4_UNPLAYABLE_ATMOS_CODECS:
        self.log.info("Source audio stream %d is %s Atmos; converting it to %s for MP4 playback and copying the Atmos stream alongside [audio-atmos-force-copy]." % (a.index, a.codec, acodec))
        atmos_extra_copy = True
      else:
        self.log.debug("Source audio stream contains Atmos data, forcing codec copy to preserve [audio-atmos-force-copy].")
        acodec = "copy"
    return plan._replace(acodec=acodec, atmos_extra_copy=atmos_extra_copy)

  def _append_audio_settings(self, a, tagdata, audio_settings, blocked_audio_languages, uadata, plan):
    """Append the converted, universal-audio and copy-original entries for stream *a*."""
    acodec, audio_channels, abitrate, aprofile, avbr, afilter, asample, adisposition, absf, adebug, atmos_extra_copy = (
      plan.acodec,
      plan.audio_channels,
      plan.abitrate,
      plan.aprofile,
      plan.avbr,
      plan.afilter,
      plan.asample,
      plan.adisposition,
      plan.absf,
      plan.adebug,
      plan.atmos_extra_copy,
    )
    self.log.info("Creating %s audio stream from source stream %d." % (acodec, a.index))
    audio_setting = {
      "map": a.index,
      "codec": acodec,
      "channels": audio_channels,
      "bitrate": abitrate,
      "profile": aprofile,
      "quality": avbr,
      "filter": afilter,
      "samplerate": asample,
      "sampleformat": self.settings.audio_sampleformat,
      "language": a.metadata["language"],
      "disposition": adisposition,
      "bsf": absf,
      "debug": adebug,
    }
    audio_setting["title"] = self.audioStreamTitle(a, audio_setting, tagdata=tagdata)
    audio_settings.append(audio_setting)

    # Add the universal audio stream
    if uadata:
      self.log.info("Creating %s audio stream from source audio stream %d [universal-audio]." % (uadata.get("codec"), a.index))
      audio_settings.append(uadata)

    # Copy the original stream (also the Atmos stream kept beside its MP4-playable conversion)
    if (self.settings.audio_copyoriginal or atmos_extra_copy) and acodec != "copy":
      self.log.info("Copying audio stream from source stream %d format %s [audio-copy-original]." % (a.index, a.codec))
      audio_setting = {
        "map": a.index,
        "codec": "copy",
        "bitrate": (a.bitrate / 1000) if a.bitrate else None,
        "channels": a.audio_channels,
        "language": a.metadata["language"],
        "disposition": adisposition,
        "debug": "audio-copy-original",
      }
      if atmos_extra_copy:
        # Never the default track: its MP4-playable conversion is.
        audio_setting["debug"] = ATMOS_EXTRA_COPY_DEBUG
        if adisposition:
          audio_setting["disposition"] = adisposition.replace("+default", "-default")
      audio_setting["title"] = self.audioStreamTitle(a, audio_setting, tagdata=tagdata)
      audio_settings.append(audio_setting)

    # Remove the language if we only want the first stream from a given language
    if self.settings.audio_first_language_stream and a.metadata["language"] != BaseCodec.UNDEFINED:
      blocked_audio_languages.append(a.metadata["language"])
      self.log.debug("Blocking further %s audio streams to prevent multiple streams of the same language [audio-first-stream-of-language]." % a.metadata["language"])

  # Atmos carriers that MP4 can hold but most players cannot decode there
  # (EAC3 Atmos, i.e. JOC, plays fine and is copied as-is).
  _MP4_UNPLAYABLE_ATMOS_CODECS = frozenset({"truehd"})

  @staticmethod
  def _place_atmos_extra_copies(audio_settings):
    """Move each Atmos copy kept beside its MP4-playable conversion directly
    after that conversion, whatever the configured sort keys did (a channel
    sort would otherwise put the 8-channel TrueHD ahead of the 6-channel
    EAC3 and make it the first and default track)."""
    extras = [x for x in audio_settings if x.get("debug") == ATMOS_EXTRA_COPY_DEBUG]
    if not extras:
      return audio_settings
    ordered = [x for x in audio_settings if x.get("debug") != ATMOS_EXTRA_COPY_DEBUG]
    for extra in extras:
      siblings = [i for i, x in enumerate(ordered) if x.get("map") == extra.get("map")]
      ordered.insert(siblings[-1] + 1 if siblings else len(ordered), extra)
    return ordered

  # Subtitle codecs that only carry text. Pairing one of these as the output
  # of an image-based source (PGS, VOBSUB, DVB) is impossible without OCR —
  # the adaptive pre-flight skips the stream with a WARNING.
  _TEXT_ONLY_SUBTITLE_CODECS = frozenset({"mov_text", "srt", "subrip", "ass", "ssa", "webvtt", "text"})

  def _select_subtitle_codec(self, source_codec, image_based, embed, scodecs=None, scodecs_image=None):
    """Return the output codec string for a subtitle stream, or None if it should be skipped.

    Args:
        source_codec: The source stream's codec name (e.g. "mov_text", "hdmv_pgs_subtitle").
        image_based: True if the stream contains image-based subtitles.
        embed: True if we are selecting for embedding (use embed* settings),
               False if we are selecting for ripping to an external file.
        scodecs: Filtered text-subtitle codec pool (defaults to self.settings.scodec).
        scodecs_image: Filtered image-subtitle codec pool (defaults to self.settings.scodec_image).
    """
    if image_based:
      pool = scodecs_image if scodecs_image is not None else self.settings.scodec_image
      enabled = self.settings.embedimgsubs if embed else not self.settings.embedimgsubs
    else:
      pool = scodecs if scodecs is not None else self.settings.scodec
      enabled = self.settings.embedsubs if embed else not self.settings.embedsubs
    if not (enabled and pool):
      return None
    chosen = "copy" if source_codec in pool else pool[0]
    if embed and str(self.settings.output_format or "").lower() == "mp4":
      return self._mp4_safe_subtitle_codec(source_codec, image_based, chosen, pool)
    if image_based and chosen != "copy" and chosen in self._TEXT_ONLY_SUBTITLE_CODECS:
      self.log.warning("Skipping image-based subtitle (source codec %s): cannot convert directly to text-only codec %s without OCR [adaptive-image-sub-skip]." % (source_codec, chosen))
      return None
    return chosen

  # Subtitle codecs (ffprobe names) the mp4 muxer can actually carry.
  # SubRip/ASS/PGS/DVB are rejected at mux time ("codec not currently
  # supported in container"), and so is WebVTT despite being text.
  _MP4_SUBTITLE_CODECS = frozenset({"mov_text", "dvd_subtitle"})

  def _mp4_safe_subtitle_codec(self, source_codec, image_based, chosen, pool):
    """Return the first pool codec an mp4 output can hold, or ``None``.

    Walks the pool starting with the default choice. ``copy`` resolves to
    the source codec. Text subtitles with no mp4-capable pool entry fall back
    to ``mov_text`` (always convertible from text); image subtitles with no
    mp4-capable entry are skipped (they can't be converted to text without
    OCR). Each rejected candidate is logged at debug.
    """
    candidates = [chosen] + [p for p in pool if p != chosen]
    for cand in candidates:
      effective = source_codec if cand == "copy" else (Converter.codec_name_to_ffprobe_codec_name(cand) or cand)
      if image_based and cand != "copy" and cand in self._TEXT_ONLY_SUBTITLE_CODECS:
        self.log.debug("Subtitle pool entry %s skipped for image-based source %s: needs OCR [adaptive-subtitle-container]." % (cand, source_codec))
        continue
      if effective not in self._MP4_SUBTITLE_CODECS:
        self.log.debug("Subtitle pool entry %s (%s) cannot be muxed into mp4; trying next pool entry [adaptive-subtitle-container]." % (cand, effective))
        continue
      return cand
    if not image_based:
      self.log.info("No subtitle pool entry is mp4-compatible for %s source; converting to mov_text [adaptive-subtitle-container]." % source_codec)
      return "mov_text"
    self.log.warning("Skipping image-based subtitle (source codec %s): no mp4-compatible codec in the pool %s [adaptive-subtitle-container]." % (source_codec, pool))
    return None

  # ffprobe names of bitmap subtitle codecs; these are only kept when embed-image-subs is on.
  _IMAGE_SUBTITLE_CODECS = frozenset({"hdmv_pgs_subtitle", "pgssub", "dvd_subtitle", "dvdsub", "dvb_subtitle", "dvbsub", "xsub"})

  def _ignored_subtitle_dispositions_except_hi(self):
    """Return ignored subtitle dispositions without hearing_impaired."""
    return [x for x in self.settings.ignored_subtitle_dispositions if BaseCodec.DISPO_ALTS.get(x, x) != "hearing_impaired"]

  def _has_whitelisted_external_sub(self, info, swl):
    """Return True if a sidecar subtitle in a whitelisted language sits next to the input.

    Only sidecars that will actually be embedded count, so this honours
    embed-only-internal-subs.
    """
    if self.settings.embedonlyinternalsubs or not getattr(info, "path", None):
      return False
    try:
      subs = self.subtitles.scanForExternalSubs(info.path, swl)
      return any(x.subtitle[0].metadata.get("language") in swl for x in subs)
    except Exception:
      self.log.debug("External subtitle scan failed during language relax check.", exc_info=True)
      return False

  def _non_hi_subtitle_languages(self, info, extra_streams=()):
    """Return languages that have a non-SDH subtitle track the output can keep.

    An SDH track is dropped in favour of a plain one only when that plain
    track exists in the same language; image tracks count only when
    embed-image-subs keeps them. extra_streams adds external sidecar streams.
    """
    ignored = self._ignored_subtitle_dispositions_except_hi()
    languages = set()
    for s in list(info.subtitle) + list(extra_streams):
      if any(BaseCodec.DISPO_ALTS.get(d, d) == "hearing_impaired" for d, on in s.disposition.items() if on):
        continue
      if s.codec in self._IMAGE_SUBTITLE_CODECS and not self.settings.embedimgsubs:
        continue
      if self.validDisposition(s, ignored):
        languages.add(s.metadata.get("language"))
    return languages

  def _subtitle_passes_filter(self, stream, swl, blocked_subtitle_languages, blocked_subtitle_dispositions, prefer_non_hi_subs=True):
    """Return True if a subtitle stream passes language and disposition filters.

    Works with both embedded stream objects (MediaStreamInfo) and external
    subtitle stream objects — caller passes the stream object directly (not
    the outer MediaInfo wrapper).
    """
    if self.settings.force_subtitle_defaults and stream.disposition.get("default"):
      return True
    lang_blocklist = [] if stream.disposition.get("forced") else blocked_subtitle_languages
    if not self.validLanguage(stream.metadata["language"], swl, lang_blocklist):
      return False
    ignored_subtitle_dispositions = list(self.settings.ignored_subtitle_dispositions)
    if not prefer_non_hi_subs:
      ignored_subtitle_dispositions = [x for x in ignored_subtitle_dispositions if BaseCodec.DISPO_ALTS.get(x, x) != "hearing_impaired"]
    if not self.validDisposition(stream, ignored_subtitle_dispositions, self.settings.unique_subtitle_dispositions, stream.metadata["language"], blocked_subtitle_dispositions):
      return False
    return True

  def _process_subtitle_stream(
    self,
    s,
    inputfile,
    info,
    swl,
    blocked_subtitle_languages,
    blocked_subtitle_dispositions,
    subtitle_settings,
    valid_external_subs,
    ripsubopts,
    tagdata,
    prefer_non_hi_subs=True,
    scodecs=None,
    scodecs_image=None,
  ):
    """
    Evaluate a single embedded subtitle stream and update subtitle_settings, valid_external_subs, or ripsubopts.

    Handles language/disposition filtering, image vs text detection, cleanit/ffsubsync
    ripping, codec selection, and rip-for-extraction fallback.
    """
    # Custom skip
    try:
      if skipStream and skipStream(self, s, info, inputfile, tagdata):
        self.log.info("Subtitle stream %s will be skipped, custom skipStream function returned True." % (s.index))
        return
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.exception("Custom subtitle stream skip check error for stream %s." % (s.index))

    if not self._subtitle_passes_filter(s, swl, blocked_subtitle_languages, blocked_subtitle_dispositions, prefer_non_hi_subs=prefer_non_hi_subs):
      return

    try:
      image_based = self.isImageBasedSubtitle(inputfile, s.index, codec=s.codec, info=info)
      self.log.info("Stream %s is %s-based subtitle for codec %s." % (s.index, "image" if image_based else "text", s.codec))
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.error("Unknown error occurred while trying to determine if subtitle is text or image based. Probably corrupt, skipping.")
      return

    embed_codec = self._select_subtitle_codec(s.codec, image_based, embed=True, scodecs=scodecs, scodecs_image=scodecs_image)

    if embed_codec:
      if not image_based and ((self.settings.cleanit and cleanit) or (self.settings.ffsubsync and ffsubsync)):
        try:
          rip_codec = "copy" if s.codec in ["srt"] else "srt"
          rips = self.subtitles.ripSubs(inputfile, [self.generateRipSubOpts(inputfile, s, rip_codec)], include_all=True)
          if rips:
            new_sub_path = rips[0]
            new_sub = self.isValidSubtitleSource(new_sub_path)
            new_sub = self.subtitles.processExternalSub(new_sub, inputfile)
            if new_sub:
              self.log.info("Subtitle %s extracted for cleaning/syncing [subtitles.cleanit, subtitles.ffsubsync]." % (new_sub_path))
              self.cleanExternalSub(new_sub.path)
              self.subtitles.syncExternalSub(new_sub.path, inputfile)
              valid_external_subs.append(new_sub)
            return
        except Exception:
          self.log.exception("Subtitle rip and cleaning failed.")
      self.log.info("Creating %s subtitle stream from source stream %d." % (embed_codec, s.index))
      subtitle_setting = {"map": s.index, "codec": embed_codec, "language": s.metadata["language"], "disposition": s.dispostr, "debug": "subtitle.embed-subs"}
      subtitle_setting["is_forced"] = s.disposition.get("forced", False)
      subtitle_setting["title"] = self.subtitleStreamTitle(s, subtitle_setting, image_based, tagdata=tagdata)
      subtitle_settings.append(subtitle_setting)
      if self.settings.sub_first_language_stream and not s.disposition["forced"]:
        blocked_subtitle_languages.append(s.metadata["language"])
    else:
      rip_codec = self._select_subtitle_codec(s.codec, image_based, embed=False, scodecs=scodecs, scodecs_image=scodecs_image)
      if rip_codec:
        ripsubopts.append(self.generateRipSubOpts(inputfile, s, rip_codec))
        if self.settings.sub_first_language_stream and not s.disposition["forced"]:
          blocked_subtitle_languages.append(s.metadata["language"])

  def _process_external_sub(
    self,
    external_sub,
    inputfile,
    swl,
    blocked_subtitle_languages,
    blocked_subtitle_dispositions,
    subtitle_settings,
    sources,
    tagdata,
    prefer_non_hi_subs=True,
  ):
    """
    Evaluate a single external subtitle file and append a settings entry to subtitle_settings if appropriate.

    Handles image vs text detection, language/disposition filtering, source list management,
    and scheduling the external subtitle file for deletion after embedding.
    """
    sub_encoding = self.subtitles.detectSubEncoding(external_sub.path)
    try:
      image_based = self.isImageBasedSubtitle(external_sub.path, 0, sub_encoding=sub_encoding)
    except KeyboardInterrupt:
      raise
    except Exception:
      self.log.error("Unknown error occurred while trying to determine if subtitle is text or image based. Probably corrupt, skipping.")
      return
    if image_based:
      # -sub_charenc is only legal for text subtitle decoders; binary image
      # sidecars (.sup/.idx) always "detect" as cp1252/latin1 so the value is
      # meaningless there and would abort any decode of that stream.
      sub_encoding = None
    elif sub_encoding:
      self.log.info("External subtitle file %s is not UTF-8, using -sub_charenc %s [sub-encoding-detect]." % (os.path.basename(external_sub.path), sub_encoding))
    self.cleanDispositions(external_sub)
    stream = external_sub.subtitle[0]
    scodec = self._select_subtitle_codec(stream.codec if hasattr(stream, "codec") else "", image_based, embed=True)

    if not scodec:
      self.log.info("Skipping external subtitle file %s, no appropriate codecs found or embed disabled." % (os.path.basename(external_sub.path)))
      return

    if not self._subtitle_passes_filter(stream, swl, blocked_subtitle_languages, blocked_subtitle_dispositions, prefer_non_hi_subs=prefer_non_hi_subs):
      return

    if external_sub.path not in sources:
      sources.append(external_sub.path)

    sdisposition = stream.dispostr
    self.log.info("Creating %s subtitle stream by importing %s-based subtitle %s [embed-subs]." % (scodec, "Image" if image_based else "Text", os.path.basename(external_sub.path)))
    subtitle_setting = {
      "source": sources.index(external_sub.path),
      "map": 0,
      "codec": scodec,
      "disposition": sdisposition,
      "language": stream.metadata["language"],
      "is_forced": getattr(stream, "forced", False),
      "debug": "subtitle.embed-subs",
    }
    if sub_encoding:
      subtitle_setting["encoding"] = sub_encoding
    subtitle_setting["title"] = self.subtitleStreamTitle(stream, subtitle_setting, image_based, path=external_sub.path, tagdata=tagdata)
    subtitle_settings.append(subtitle_setting)
    self.log.debug("Path: %s." % external_sub.path)
    self.log.debug("Codec: %s." % scodec)
    self.log.debug("Language: %s." % stream.metadata["language"])
    self.log.debug("Disposition: %s." % sdisposition)

    self.deletesubs.add(external_sub.path)

    if self.settings.sub_first_language_stream and not stream.disposition["forced"]:
      blocked_subtitle_languages.append(stream.metadata["language"])

  def _warn_unsupported_encoders(self, codecs, stream_options):
    """Emit warnings for any chosen codec not supported by the current FFmpeg build."""
    encoders = [item for sublist in [codecs[x]["encoders"] for x in codecs] for item in sublist]
    for o in stream_options:
      if "codec" not in o or o["codec"] == "copy":
        continue
      ffcodec = self.converter.codec_name_to_ffmpeg_codec_name(o["codec"])
      if not ffcodec:
        self.log.warning("===========WARNING===========")
        self.log.warning(
          "The encoder you have chosen %s is not defined and is not supported by SMA-NG, conversion will likely fail. Please check that this is defined in ./converter/avcodecs.py and if not open a Github feature request to add support."
          % (o["codec"])
        )
        self.log.warning("===========WARNING===========")
      elif ffcodec not in encoders:
        self.log.warning("===========WARNING===========")
        self.log.warning(
          "The encoder you have chosen %s (%s) is not listed as supported in your FFMPEG build, conversion will likely fail, please use a build of FFMPEG that supports %s or choose a different encoder."
          % (o["codec"], ffcodec, ffcodec)
        )
        ffpcodec = Converter.codec_name_to_ffprobe_codec_name(o["codec"])
        if ffpcodec and ffpcodec in codecs and codecs[ffpcodec]["encoders"]:
          self.log.warning("Other encoders your current FFMPEG build does support for codec %s:" % (ffpcodec))
          self.log.warning(codecs[ffpcodec]["encoders"])
        self.log.warning("===========WARNING===========")

  # Determine if a stream has a valid language for the main option generator
  def validLanguage(self, language, whitelist, blocked=[]):
    """Return True if language passes the whitelist and is not in the blocked list."""
    return (len(whitelist) < 1 or language in whitelist) and language not in blocked

  # Complex valid disposition checker supporting unique dispositions, language combinations etc for the main option generator
  def validDisposition(self, stream, ignored, unique=False, language="", existing=None, append=True):
    if existing is None:
      existing = []
    """
        Check whether a stream's dispositions allow it to be included in the output.

        Rejects the stream if any of its active dispositions are in the ignored list.
        When unique=True, also rejects the stream if a stream with the same language
        and disposition profile has already been seen (tracked via the existing list).
        """
    truedispositions = [x for x in stream.disposition if stream.disposition[x]]
    for dispo in truedispositions:
      if BaseCodec.DISPO_ALTS.get(dispo, dispo) in ignored:
        self.log.debug("Ignoring stream because disposition %s is on the ignore list." % (dispo))
        return False
    if unique:
      search = "%s.%s" % (language, stream.dispostr)
      if search in existing:
        self.log.debug("Invalid disposition, stream fitting this disposition profile already exists, ignoring.")
        return False
      if append:
        self.log.debug("Valid disposition, adding %s to the ignored list." % (search))
        existing.append(search)
      return True
    return True

  # Help method to convert dispo string back into a dict
  def dispoStringToDict(self, dispostr):
    """Parse a disposition string like '+default-forced' into a dict of {flag: bool}."""
    dispo = {}
    if dispostr:
      d = re.findall("([+-][a-zA-Z_]*)", dispostr)
      for x in d:
        dispo[x[1:]] = x.startswith("+")
    return dispo

  # Simple disposition filter
  def checkDisposition(self, allowed, source):
    """Return True if all disposition flags in allowed are set in the source dict."""
    for a in allowed:
      if not source.get(a):
        return False
    return True

  @staticmethod
  def _init_hw_device_opts(hwaccel, name, device):
    """Return pre-input device arguments for *hwaccel* pointing at *device*.

    QSV uses the dedicated ``-qsv_device`` flag which accepts a DRI render
    node directly (no VAAPI intermediary needed):

        -qsv_device /dev/dri/renderD128

    All other hwaccel types use ``-init_hw_device``:

        -init_hw_device <hwaccel>=<name>:<device>
    """
    if hwaccel == "qsv":
      return ["-qsv_device", device]
    return ["-init_hw_device", "%s=%s:%s" % (hwaccel, name, device)]

  # Hardware acceleration options now with bit depth safety checks
  def setAcceleration(self, video_codec, pix_fmt, codecs=None, pix_fmts=None):
    """
    Build FFmpeg pre-options for hardware-accelerated decoding.

    Selects the first configured hwaccel platform available in the current
    FFmpeg build, optionally with a matching hardware decoder. Verifies bit
    depth support before enabling a decoder. Returns a list of FFmpeg
    argument strings to prepend before the input file.
    """
    opts = []
    pix_fmts = pix_fmts or self.converter.ffmpeg.pix_fmts
    bit_depth = pix_fmts.get(pix_fmt, 0)
    device = None
    # Look up which codecs and which decoders/encoders are available in this build of ffmpeg
    codecs = codecs or self.converter.ffmpeg.codecs

    # A codec missing from ffprobe's list has no decoders; keep the other hwaccel pre-options
    source_decoders = (codecs.get(video_codec) or {}).get("decoders", [])
    decoder_prefix = FFMpeg.DECODER_SYNONYMS.get(video_codec, video_codec)

    # Lookup which hardware acceleration platforms are available in this build of ffmpeg
    hwaccels = self.converter.ffmpeg.hwaccels

    self.log.debug("Selected hwaccel options:")
    self.log.debug(self.settings.hwaccels)
    self.log.debug("Selected hwaccel decoder pairs:")
    self.log.debug(self.settings.hwaccel_decoders)
    self.log.debug("FFMPEG hwaccels:")
    self.log.debug(hwaccels)
    self.log.debug("Input format %s bit depth %d." % (pix_fmt, bit_depth))

    # Find the first of the specified hardware acceleration platform that is available in this build of ffmpeg.  The order of specified hardware acceleration platforms determines priority.
    for hwaccel in self.settings.hwaccels:
      if hwaccel in hwaccels:
        device = self.settings.hwdevices.get(hwaccel)
        if device:
          self.log.debug("Setting hwaccel device to %s." % device)
          opts.extend(self._init_hw_device_opts(hwaccel, "sma", device))
          if hwaccel != "qsv":
            opts.extend(["-hwaccel_device", "sma"])

        if hwaccel == "qsv":
          # QSV `-extra_hw_frames` lives at input/device scope (right next
          # to `-hwaccel qsv`). ffmpeg 8.x rejects this option at encoder
          # scope, so SMA-NG no longer emits a second copy inside the
          # encoder optlist (would surface as "Error opening output files:
          # Invalid argument"). The single input-scope value here must
          # cover the encoder's look-ahead window.
          #
          # `base.converter.extra-hw-frames` overrides the auto-derived
          # value; 0 (default) means auto: max(video, hdr) look_ahead_depth
          # + 4, with a floor of 20 (preserves the historical default for
          # non-look-ahead workloads). ffmpeg's QSV device-init ceiling is
          # 100, so anything larger is clamped.
          _MAX_QSV_EXTRA_HW_FRAMES = 100
          override = max(
            int(getattr(self.settings, "extra_hw_frames", 0) or 0),
            int((self.settings.hdr or {}).get("extra_hw_frames", 0) or 0),
          )
          if override > 0:
            pool = override
          else:
            la_depth = max(
              int(getattr(self.settings, "look_ahead_depth", 0) or 0),
              int((self.settings.hdr or {}).get("look_ahead_depth", 0) or 0),
            )
            pool = max(20, la_depth + 4) if la_depth > 0 else 20
          pool = min(pool, _MAX_QSV_EXTRA_HW_FRAMES)
          opts.extend(["-extra_hw_frames", str(pool)])

        self.log.debug("%s hwaccel is supported by this ffmpeg build and will be used [hwaccels]." % hwaccel)
        opts.extend(["-hwaccel", hwaccel])
        if self.settings.hwoutputfmt.get(hwaccel):
          opts.extend(["-hwaccel_output_format", self.settings.hwoutputfmt[hwaccel]])

        # If there's a decoder for this acceleration platform, also use it
        decoder = self.converter.ffmpeg.hwaccel_decoder(video_codec, self.settings.hwoutputfmt.get(hwaccel, hwaccel))
        self.log.debug("Decoder: %s." % decoder)
        if decoder in source_decoders and decoder in self.settings.hwaccel_decoders:
          if Converter.decoder(decoder).supportsBitDepth(bit_depth):
            self.log.debug("%s decoder is also supported by this ffmpeg build and will also be used [hwaccel-decoders]." % decoder)
            opts.extend(["-vcodec", decoder])
            if self.log.isEnabledFor(logging.DEBUG):  # decoder_formats() spawns ffmpeg
              self.log.debug("Decoder formats:")
              self.log.debug(self.converter.ffmpeg.decoder_formats(decoder))
          else:
            self.log.debug("Decoder %s is supported but cannot support bit depth %d of format %s." % (decoder, bit_depth, pix_fmt))
        break
    if "-vcodec" not in opts:
      # No matching decoder found for hwaccel, see if there's still a valid decoder that may not match
      for decoder in self.settings.hwaccel_decoders:
        if decoder in source_decoders and decoder.startswith(decoder_prefix):
          if Converter.decoder(decoder).supportsBitDepth(bit_depth):
            self.log.debug("%s decoder is supported by this ffmpeg build and will also be used [hwaccel-decoders]." % decoder)
            opts.extend(["-vcodec", decoder])
            if self.log.isEnabledFor(logging.DEBUG):  # decoder_formats() spawns ffmpeg
              self.log.debug("Decoder formats:")
              self.log.debug(self.converter.ffmpeg.decoder_formats(decoder))
            break
          self.log.debug("Decoder %s is supported but cannot support bit depth %d of format %s." % (decoder, bit_depth, pix_fmt))
    return opts, device

  # Using sorting and filtering to determine which audio track should be flagged as default, only one track will be selected
  def setDefaultAudioStream(self, audio_streams):
    """
    Ensure exactly one audio stream has the default disposition.

    Prefers streams in the configured default audio language (adl). If none
    are marked default in that language, promotes the first preferred-language
    stream. Clears default flags from other languages and from extra streams
    in the preferred language.
    """
    if audio_streams:
      self.log.debug("Sorting audio streams for default audio stream designation.")
      preferred_language_audio_streams = [x for x in audio_streams if x.get("language") == self.settings.adl] if self.settings.adl else audio_streams
      default_stream = audio_streams[0]
      default_streams = [x for x in audio_streams if "+default" in (x.get("disposition") or "")]
      default_preferred_language_streams = [x for x in default_streams if x.get("language") == self.settings.adl] if self.settings.adl else default_streams
      default_streams_not_in_preferred_language = [x for x in default_streams if x not in default_preferred_language_streams]

      self.log.debug(
        "%d total audio streams with %d set to default disposition. %d defaults in your preferred language (%s), %d in other languages."
        % (len(audio_streams), len(default_streams), len(default_preferred_language_streams), self.settings.adl, len(default_streams_not_in_preferred_language))
      )
      if len(preferred_language_audio_streams) < 1:
        self.log.debug("No audio streams in your preferred language, using other languages to determine default stream.")

      if len(default_preferred_language_streams) < 1:
        try:
          potential_streams = preferred_language_audio_streams if len(preferred_language_audio_streams) > 0 else default_streams
          default_stream = potential_streams[0] if len(potential_streams) > 0 else audio_streams[0]
        except Exception:
          self.log.exception("Error setting default stream in preferred language.")
      elif len(default_preferred_language_streams) > 1:
        default_stream = default_preferred_language_streams[0]
        try:
          for remove in default_preferred_language_streams[1:]:
            if remove.get("disposition"):
              remove["disposition"] = remove.get("disposition").replace("+default", "-default")
          self.log.debug("%d streams in preferred language cleared of default disposition flag from preferred language." % (len(default_preferred_language_streams) - 1))
        except Exception:
          self.log.exception("Error in removing default disposition flag from extra audio streams, multiple streams may be set as default.")
      else:
        self.log.debug("Default audio stream already inherited from source material, will not override to audio-language-default.")
        default_stream = default_preferred_language_streams[0]

      default_streams_not_in_preferred_language = [x for x in default_streams_not_in_preferred_language if x != default_stream]
      if len(default_streams_not_in_preferred_language) > 0:
        self.log.debug("Cleaning up default disposition settings from not preferred languages. %d streams will have default flag removed." % (len(default_streams_not_in_preferred_language)))
        for remove in default_streams_not_in_preferred_language:
          if remove.get("disposition"):
            remove["disposition"] = remove.get("disposition").replace("+default", "-default")
      if default_stream.get("disposition"):
        default_stream["disposition"] = default_stream.get("disposition").replace("-default", "+default")
        if "+default" not in default_stream.get("disposition"):
          default_stream["disposition"] += "+default"
      else:
        default_stream["disposition"] = "+default"

      self.log.info(
        "Default audio stream set to %s %s %s channel stream [audio-default-sorting: %s]."
        % (default_stream["language"], default_stream["codec"], default_stream["channels"], self.settings.audio_sorting_default)
      )
    else:
      self.log.debug("Audio output is empty, unable to set default audio streams.")

  # Ensure that at least one subtitle stream is default based on language data
  def setDefaultSubtitleStream(self, subtitle_settings):
    """
    Set the default disposition on the first subtitle stream in the preferred language.

    Only acts when force_subtitle_defaults is enabled and no default subtitle stream
    already exists in the output options.
    """
    if len(subtitle_settings) > 0 and self.settings.sdl:
      if len([x for x in subtitle_settings if "+default" in (x.get("disposition") or "")]) < 1 and self.settings.force_subtitle_defaults:
        matches = [x for x in subtitle_settings if x.get("language") == self.settings.sdl]
        if not matches:
          self.log.debug("No subtitle stream found in default language %s, will not set a default subtitle stream.", self.settings.sdl)
          return
        default_stream = matches[0]

        if default_stream.get("disposition"):
          default_stream["disposition"] = default_stream.get("disposition").replace("-default", "+default")
          if "+default" not in default_stream.get("disposition"):
            default_stream["disposition"] += "+default"
        else:
          default_stream["disposition"] = "+default"

      else:
        self.log.debug("Default subtitle stream already inherited from source material, will not override to subtitle-language-default.")
    else:
      self.log.debug("Subtitle output is empty or no default subtitle language is set, will not pass over subtitle output to set a default stream.")

  # Returns the sorted source index from a map value, adjusted for stream-codec-combinations
  def getSourceIndexFromMap(self, m, info, combinations):
    """Return the source stream list index for map value m, resolving combination groups."""
    m = self.minResolvedMap(m, combinations)
    source = next((s for s in info.streams if s.index == m), None)
    if source:
      return info.streams.index(source)
    return 999

  # Returns a modified map value based on stream-codec-combinations used for sorting
  def minResolvedMap(self, m, combinations):
    """Return the lowest stream index in the combination group containing m, or m itself."""
    combination = next((c for c in combinations if m in c), None)
    if combination:
      return min(combination)
    return m

  # Sort streams
  def sortStreams(self, streams, keys, languages, codecs, info, combinations=None, tagdata=None):
    """
    Sort a list of streams or option dicts by the given key sequence.

    The first key has the highest precedence; later keys only break ties. Keys
    may include codec, channels, language,
    original-language, bitrate, map, ua, original, and disposition prefixes
    (e.g. 'd.default'). Append '.a' or '.d' to a key to force ascending or
    descending order. Returns the sorted list without modifying the original.
    """
    if combinations is None:
      combinations = []
    DISPO_PREFIX = "d."
    ASCENDING_SUFFIX = ".a"
    DESCENDING_SUFFIX = ".d"

    output = streams[:]
    self.log.debug("Sorting streams with keys %s." % (keys))
    original_language = tagdata.original_language if tagdata else None

    SORT_DICT = {
      "codec": lambda x: codecs.index(self.getCodecFromOptions(x, info)) if (self.getCodecFromOptions(x, info)) in codecs else 999,
      "channels": lambda x: x.get("channels", 999),
      "language": lambda x: languages.index(x.get("language")) if x.get("language") in languages else 999,
      "original-language": lambda x: x.get("language") == original_language,
      "bitrate": lambda x: x.get("bitrate", 999),
      "map": lambda x: self.getSourceIndexFromMap(x["map"], info, combinations),
      "ua": lambda x: "universal-audio" in x.get("debug", ""),
      "original": lambda x: "audio-copy-original" in x.get("debug", ""),
    }

    SORT_MEDIASTREAMINFO = {
      "codec": lambda x: codecs.index(x.codec) if x.codec in codecs else 999,
      "channels": lambda x: x.audio_channels,
      "language": lambda x: languages.index(x.metadata.get("language")) if x.metadata.get("language") in languages else 999,
      "original-language": lambda x: x.metadata.get("language") == original_language,
      "bitrate": lambda x: x.bitrate,
    }

    if len(streams) > 1:
      # Stable sorts applied last-to-first so the first key has the highest
      # precedence and later keys only break ties.
      for k in reversed(keys):
        sort = output[:]
        reverse = False
        if k.endswith(ASCENDING_SUFFIX):
          reverse = False
          k = k[: -len(ASCENDING_SUFFIX)]
        elif k.endswith(DESCENDING_SUFFIX):
          reverse = True
          k = k[: -len(DESCENDING_SUFFIX)]

        if isinstance(streams[0], dict):
          if k.startswith(DISPO_PREFIX):
            disposition = k[len(DISPO_PREFIX) :]
            if disposition:
              sort.sort(key=lambda x: "+%s" % (disposition) in x.get("disposition", ""), reverse=reverse)
          elif k in SORT_DICT:
            sort.sort(key=SORT_DICT[k], reverse=reverse)
          else:
            self.log.debug("Skipping sort key %s." % (k))
            continue
        else:
          if k.startswith(DISPO_PREFIX):
            disposition = k[len(DISPO_PREFIX) :]
            disposition = BaseCodec.DISPO_ALTS.get(disposition, disposition)
            if disposition and disposition in BaseCodec.DISPOSITIONS:
              sort.sort(key=lambda x: x.disposition.get(disposition), reverse=reverse)
          elif k in SORT_MEDIASTREAMINFO:
            sort.sort(key=SORT_MEDIASTREAMINFO[k], reverse=reverse)
          else:
            self.log.debug("Skipping sort key %s." % (k))
            continue
        self.log.debug("Sorted %s with %s:" % ("descending" if reverse else "ascending", k))
        self.log.debug(["%d->%d" % (output.index(x), sort.index(x)) for x in output])
        output = sort

    self.log.debug("Final sorting:")
    self.log.debug(["%d->%d" % (streams.index(x), output.index(x)) for x in streams])
    return output

  # Process external subtitle file with CleanIt library
  def cleanExternalSub(self, path):
    """Clean an external subtitle file using the CleanIt library, if enabled."""
    if self.settings.cleanit and cleanit:
      self.log.debug("Cleaning subtitle with path %s [subtitles.cleanit]." % (path))
      sub = cleanit.Subtitle(path)
      cfg = cleanit.Config.from_path(self.settings.cleanit_config) if self.settings.cleanit_config else cleanit.Config()
      rules = cfg.select_rules(tags=self.settings.cleanit_tags)
      if sub.clean(rules):
        sub.save()

  # Scan for external chapters file
  def scanForExternalMetadata(self, inputfile, suffix="metadata.txt"):
    """
    Scan the input file's directory for a metadata sidecar file.

    Looks for a file in the same directory whose name starts with the input
    filename and ends with the given suffix (default 'metadata.txt'). Returns
    the full path to the sidecar file if found, or None if none exists.
    """
    input_dir, filename, _ = self.parseFile(inputfile)
    for dirName, _, fileList in os.walk(input_dir):
      for fname in fileList:
        if fname.startswith(filename) and fname.endswith(suffix):
          self.log.debug("Found valid external metadata file %s." % (fname))
          return os.path.join(dirName, fname)
    return None

  # Undo output dir
  def restoreFromOutput(self, inputfile, outputfile, tagdata=None):
    """
    Move outputfile back from output_dir to the original input directory.

    When output_dir is set and move-to is not configured, and the outputfile
    resides inside output_dir, this method moves the file back alongside the
    original input. Returns the new output path, or the original outputfile
    path if the move fails or is not applicable.
    """
    if self.settings.output_dir and not self.settings.moveto and os.path.commonpath([self.settings.output_dir, outputfile]) == self.settings.output_dir:
      input_dir, _, _ = self.parseFile(inputfile)
      outputfilename = os.path.split(outputfile)[1]
      newoutputfile = os.path.join(input_dir, outputfilename)
      # Collision handling applies to the media file only; ripped subtitle
      # sidecars keep their language-coded names and replace older copies.
      is_media = self.parseFile(outputfile)[2] == str(self.settings.output_extension or "").lower()
      if is_media and os.path.isfile(newoutputfile) and os.path.abspath(newoutputfile) != os.path.abspath(outputfile):
        resolved = self._resolve_restore_collision(inputfile, outputfile, newoutputfile, tagdata)
        if resolved is None:
          # Identical bytes already in place (bypass copy): nothing to move.
          return newoutputfile
        newoutputfile = resolved
      self.log.info("Output file is in output_dir %s, moving back to original directory %s." % (self.settings.output_dir, input_dir))
      self.log.debug("New outputfile %s." % (newoutputfile))
      try:
        self._atomic_move(outputfile, newoutputfile)
      except KeyboardInterrupt:
        raise
      except Exception:
        self.log.exception("First attempt to move the file has failed.")
        try:
          self._atomic_move(outputfile, newoutputfile)
        except KeyboardInterrupt:
          raise
        except Exception:
          self.log.exception("Unable to move %s to %s" % (outputfile, newoutputfile))
          return outputfile
      return newoutputfile
    return outputfile

  def _earlier_sma_output_verdict(self, target, tagdata):
    """Classify *target* against the new job's *tagdata*; return ``(replace, reason)``.

    ``Metadata.writeTags`` stamps MP4 outputs with ``\xa9too`` = ``SMA-NG:<source>``
    plus the ``TMDB``/``TVDB``/``IMDB`` atoms and, for TV, ``tvsn``/``tves``. A
    target is replaceable only when it carries the SMA marker (any source name) and
    the first id both sides have, plus season and episode for TV, are equal.
    Reasons for refusing: ``no SMA marker``, ``identity not comparable``,
    ``different episode``.
    """
    try:
      tags = MP4(target).tags
    except KeyboardInterrupt:
      raise
    except Exception:
      tags = None
    if not tags:
      return False, "no SMA marker"
    marker = tags.get("\xa9too")
    if not marker or not str(marker[0]).startswith("SMA-NG:"):
      return False, "no SMA marker"
    if tagdata is None:
      return False, "identity not comparable"

    def atom(key):
      values = tags.get(key)
      if not values:
        return None
      return bytes(values[0]).decode("utf-8", errors="ignore") if isinstance(values[0], (bytes, bytearray)) else str(values[0])

    is_tv = getattr(tagdata, "mediatype", None) == MediaType.TV
    id_keys = (("TMDB", "tmdbid"), ("TVDB", "tvdbid")) if is_tv else (("TMDB", "tmdbid"), ("IMDB", "imdbid"))
    for atom_name, attr in id_keys:
      new_id = getattr(tagdata, attr, None)
      old_id = atom("----:com.apple.iTunes:" + atom_name)
      if new_id and old_id:
        if str(new_id) != old_id:
          return False, "different episode"
        break
    else:
      return False, "identity not comparable"
    if is_tv:
      new_sn, new_ep = getattr(tagdata, "season", None), getattr(tagdata, "episode", None)
      old_sn, old_ep = tags.get("tvsn"), tags.get("tves")
      if new_sn is None or new_ep is None or not old_sn or not old_ep:
        return False, "identity not comparable"
      if str(old_sn[0]) != str(new_sn) or str(old_ep[0]) != str(new_ep):
        return False, "different episode"
    return True, ""

  def _resolve_restore_collision(self, inputfile, outputfile, target, tagdata=None):
    """Pick a safe destination when moving *outputfile* back onto an existing *target*.

    - *target* is the input and ``delete`` is enabled: recycle it (a no-op
      when no recycle bin is configured) and replace it by design. A failed
      recycle copy keeps the input and numbers instead, so a backup failure
      never costs the original.
    - *target* holds the same bytes as *outputfile* (a bypass copy of the
      input): drop the redundant copy and return ``None`` (nothing to move).
    - ``delete`` is enabled and *target* is provably an earlier SMA output of
      the same episode/movie (``_earlier_sma_output_verdict``, matched on
      tagged ids, any source name): recycle it and replace it, so a re-grab
      leaves one file. A failed recycle keeps it and numbers.
    - Otherwise (``delete`` is off, or *target* is an unrelated file): keep
      the existing file and return a numbered path (``name.2.mp4``).
    """
    import filecmp

    is_input = os.path.abspath(target) == os.path.abspath(inputfile)
    if is_input and self.settings.delete:
      if self._recycle_to_bin(target):
        return target
      self.log.warning("Not replacing input %s: recycle bin copy failed." % target)
    try:
      if os.path.getsize(target) == os.path.getsize(outputfile) and filecmp.cmp(target, outputfile, shallow=False):
        self.log.debug("%s already holds identical content; dropping redundant output copy %s." % (target, outputfile))
        self.removeFile(outputfile)
        return None
    except OSError:
      pass
    if not is_input and self.settings.delete:
      replace, reason = self._earlier_sma_output_verdict(target, tagdata)
      if replace:
        if self._recycle_to_bin(target):
          self.log.info("%s is an earlier SMA-NG output of the same title; replacing it [output-replace-stale]." % target)
          return target
        self.log.warning("Not replacing earlier SMA-NG output %s: recycle bin copy failed." % target)
      else:
        self.log.info("Not replacing existing %s: %s [output-collision-reason]." % (target, reason))
    if is_input:
      reason = "delete is disabled" if not self.settings.delete else "recycle bin copy failed"
    else:
      reason = "is not the input being replaced"
    base, ext = os.path.splitext(target)
    candidate = self._first_free_numbered_path(base, ext, exists=os.path.exists)
    self.log.warning("%s already exists and %s; keeping it and restoring the output as %s [output-collision]." % (target, reason, candidate))
    return candidate

  # Reverse map option back to source stream
  def getSourceStream(self, index, info):
    """Return the stream at position index from info.streams."""
    return info.streams[index]

  # Safely get codec from options
  def getCodecFromOptions(self, x, info):
    """
    Resolve the effective codec name for an options dict entry.

    If the options entry specifies 'copy', returns the source stream's codec
    name from info; otherwise returns the codec value directly from options.
    """
    return self.getSourceStream(x["map"], info).codec if x.get("codec") == "copy" else x.get("codec")

  # Get subtitle extension based on codec
  def getSubExtensionFromCodec(self, codec):
    """
    Return the file extension for a given subtitle codec name.

    Looks up the codec in the subtitle_codec_extensions mapping. Falls back
    to using the codec name itself as the extension if no mapping is found.
    """
    try:
      return subtitle_codec_extensions[codec]
    except Exception:
      self.log.info("Wasn't able to determine subtitle file extension, defaulting to codec %s." % codec)
      return codec

  # Get subtitle file name based on options
  def getSubOutputFileFromOptions(self, inputfile, options, extension, include_all=False):
    """
    Build the subtitle output file path from an options dict.

    Extracts language and disposition from the options dict and delegates to
    getSubOutputFile() to construct the final path.
    """
    language = options["language"]
    return self.getSubOutputFile(inputfile, language, options["disposition"], extension, include_all)

  # Get subtitle file name based on language, disposition, and extension
  def getSubOutputFile(self, inputfile, language, disposition, extension, include_all):
    """
    Build the subtitle output file path from individual components.

    Constructs a filename of the form '<name>.<lang>[.<dispo>].<ext>' in the
    output_dir (or input directory). When include_all is True, all known
    disposition flags are considered for the filename suffix; otherwise only
    the dispositions listed in filename_dispositions settings are used.
    Appends a numeric counter if the file already exists.
    """
    disposition = self.dispoStringToDict(disposition)
    dispo = ""
    potentials = BaseCodec.DISPOSITIONS if include_all else self.settings.filename_dispositions
    for k in disposition:
      if disposition[k] and k in potentials:
        dispo += "." + k
    input_dir, filename, _input_extension = self.parseFile(inputfile)
    output_dir = self.settings.output_dir or input_dir
    if not os.path.exists(output_dir):
      try:
        os.makedirs(output_dir)
      except Exception:
        self.log.exception("Unable to make output directory %s." % (output_dir))
    outputfile = os.path.join(output_dir, filename + "." + language + dispo + "." + extension)

    i = 2
    while os.path.isfile(outputfile):
      self.log.debug("%s exists, appending %s to filename." % (outputfile, i))
      outputfile = os.path.join(output_dir, filename + "." + language + dispo + "." + str(i) + "." + extension)
      i += 1
    return outputfile

  # Generate options to rip a subtitle from a container file
  def generateRipSubOpts(self, inputfile, s, scodec):
    """
    Build an FFmpeg options dict to extract a subtitle track to an external file.

    Returns an options dict suitable for passing to ripSubs(), describing the
    source file, subtitle stream index, codec, language, disposition, and
    output format.
    """
    ripsub = [{"map": s.index, "codec": scodec, "language": s.metadata["language"], "debug": "subtitle"}]
    options = {"source": [inputfile], "subtitle": ripsub, "format": s.codec if scodec == "copy" else scodec, "disposition": s.dispostr, "language": s.metadata["language"], "index": s.index}
    return options

  # Get output file name
  def getOutputFile(self, input_dir, filename, input_extension, temp_extension=None, ignore_output_dir=False, number=0):
    """
    Build the output file path for a conversion.

    Uses output_dir from settings unless ignore_output_dir is True, in which
    case input_dir is used. Applies temp_extension if given, otherwise the
    configured output extension. Appends a numeric suffix (e.g. '.2') when
    number > 0. Creates the output directory if it does not exist. Returns a
    tuple of (outputfile_path, output_dir).
    """
    if ignore_output_dir:
      output_dir = input_dir
    else:
      output_dir = self.settings.output_dir or input_dir
    if not os.path.exists(output_dir):
      try:
        os.makedirs(output_dir)
      except Exception:
        self.log.exception("Unable to create output directory %s." % output_dir)
        return None, output_dir

    output_extension = temp_extension or self.settings.output_extension

    self.log.debug("Input directory: %s." % input_dir)
    self.log.debug("File name: %s." % filename)
    self.log.debug("Input extension: %s." % input_extension)
    self.log.debug("Output directory: %s." % output_dir)
    self.log.debug("Output extension: %s." % output_dir)

    counter = (".%d" % number) if number > 0 else ""

    outputfile = os.path.join(output_dir, filename + counter + "." + output_extension)

    self.log.debug("Output file: %s." % outputfile)
    return outputfile, output_dir

  # Framedata normalization
  def parseAndNormalize(self, inputstring, denominator, splitter="/"):
    """
    Parse a fraction string and normalize its numerator to a target denominator.

    Splits inputstring on splitter (default '/') to get numerator and
    denominator, then scales the numerator so the denominator equals the
    target denominator. Returns the normalized integer numerator.
    """
    n, d = [float(x) for x in inputstring.split(splitter)]
    if d == denominator:
      return n
    return int(round((n / d) * denominator))

  # Ensure framedata has minimum parameters
  def hasValidFrameData(self, framedata):
    """
    Check whether FFprobe framedata contains the required HDR side data.

    Returns True only if both 'Mastering display metadata' and 'Content light
    level metadata' entries are present in the side_data_list. Returns False
    on any error or missing data.
    """
    try:
      if "side_data_list" in framedata:
        types = [x["side_data_type"] for x in framedata["side_data_list"] if "side_data_type" in x]
        if "Mastering display metadata" in types and "Content light level metadata" in types:
          return True
      return False
    except Exception:
      return False

  def hasBitstreamVideoSubs(self, framedata):
    """
    Check whether framedata contains closed caption (bitstream subtitle) side data.

    Returns True if any entry in the side_data_list has a side_data_type that
    contains 'closed captions'. Returns False otherwise.
    """
    if "side_data_list" in framedata:
      for side_data in framedata["side_data_list"]:
        if "closed captions" in side_data.get("side_data_type", "").lower():
          return True
    return False

  # Framedata normalization
  def normalizeFramedata(self, framedata, hdr):
    """
    Normalize HDR mastering display values in FFprobe framedata.

    Sets 'hdr' and 'repeat-headers' flags when hdr is True, then normalizes
    all chromaticity and luminance fraction values in the 'Mastering display
    metadata' side data entry to standard denominators (50000 for
    chromaticity, 10000 for luminance). Returns the modified framedata dict,
    or the original dict unchanged if an exception occurs.
    """
    try:
      if hdr:
        framedata["hdr"] = True
        framedata["repeat-headers"] = True
      if "side_data_list" in framedata:
        for side_data in framedata["side_data_list"]:
          if side_data.get("side_data_type") == "Mastering display metadata":
            side_data["red_x"] = self.parseAndNormalize(side_data.get("red_x"), 50000)
            side_data["red_y"] = self.parseAndNormalize(side_data.get("red_y"), 50000)
            side_data["green_x"] = self.parseAndNormalize(side_data.get("green_x"), 50000)
            side_data["green_y"] = self.parseAndNormalize(side_data.get("green_y"), 50000)
            side_data["blue_x"] = self.parseAndNormalize(side_data.get("blue_x"), 50000)
            side_data["blue_y"] = self.parseAndNormalize(side_data.get("blue_y"), 50000)
            side_data["white_point_x"] = self.parseAndNormalize(side_data.get("white_point_x"), 50000)
            side_data["white_point_y"] = self.parseAndNormalize(side_data.get("white_point_y"), 50000)
            side_data["min_luminance"] = self.parseAndNormalize(side_data.get("min_luminance"), 10000)
            side_data["max_luminance"] = self.parseAndNormalize(side_data.get("max_luminance"), 10000)
            break
      return framedata
    except Exception:
      return framedata

  # HEVC Main tier limits per level (ITU-T H.265 Table A.8): MaxBR in kbit/s
  # and MaxCPB in kbit, which are equal for Main tier.
  _HEVC_MAIN_TIER_MAX_KBPS = {4.0: 12000, 4.1: 20000, 5.0: 25000, 5.1: 40000, 5.2: 60000, 6.0: 60000, 6.1: 120000, 6.2: 240000}

  @staticmethod
  def _unknown_bitrate_fallback_kbps(video, vwidth, vheight, max_kbps):
    """Fallback target (kbps) by output height for encoders with no
    constant-quality mode when the source bitrate is unknown, never above
    a positive *max_kbps* ceiling."""
    src_w, src_h = video.video_width, video.video_height
    height = vheight or (int(src_h * vwidth / src_w) if vwidth and src_w and src_h else src_h) or 0
    kbps = next(rate for floor, rate in UNKNOWN_BITRATE_FALLBACK_KBPS if height >= floor)
    if max_kbps and max_kbps > 0:
      kbps = min(kbps, int(max_kbps))
    return kbps

  def _clamp_vbv_to_level(self, vcodec, vlevel, vbitrate, vmaxrate, vbufsize):
    """Keep an HEVC encode's VBV (maxrate, bufsize) within the configured
    level's Main-tier limits, so the VBV peak and its 2x buffer never ask the
    encoder for more than the advertised level allows. Never lowers maxrate
    below the bitrate target. Returns the (maxrate, bufsize) strings."""
    if vcodec == "copy" or not vlevel or self._codec_family(vcodec) != "h265":
      return vmaxrate, vbufsize
    limit = self._HEVC_MAIN_TIER_MAX_KBPS.get(round(float(vlevel), 1))
    if not limit:
      return vmaxrate, vbufsize
    floor = int(vbitrate) if isinstance(vbitrate, (int, float)) else 0
    clamped = []
    for value in (vmaxrate, vbufsize):
      if isinstance(value, str) and value.endswith("k") and value[:-1].isdigit() and int(value[:-1]) > limit:
        value = "%dk" % max(limit, floor)
      clamped.append(value)
    if clamped != [vmaxrate, vbufsize]:
      self.log.info("Clamping VBV maxrate/bufsize %s/%s to HEVC level %s Main-tier limit %dk [video-level-vbv]." % (vmaxrate, vbufsize, vlevel, limit))
    return clamped[0], clamped[1]

  @staticmethod
  def _capped_fps(src_fps, max_fps):
    """Output rate for a source faster than *max_fps*: the standard rate of the
    source's own family that fits under the cap. PAL multiples (50) halve to
    25; NTSC rates (29.97, 47.95, 59.94) go to 23.976; integer rates (30, 48,
    60) go to 24. Outside the family, the fastest standard rate not above the
    cap; a cap below every standard rate is used as given (23.976 / 29.97 /
    59.94 as their exact NTSC rationals)."""
    limit = max_fps * 1.002
    ntsc = abs(src_fps * 1001 / 1000 - round(src_fps * 1001 / 1000)) < 0.01 and abs(src_fps - round(src_fps)) > 0.01
    if ntsc:
      family = [r for r in STANDARD_FPS if r != round(r)]
    elif round(src_fps) % 25 == 0:
      family = [25.0, 50.0]
    else:
      family = [24.0, 30.0, 60.0]
    fitting = [r for r in family if r <= limit]
    if fitting:
      return max(fitting)
    # Outside the source's family: the fastest standard rate not above the cap
    # itself (no slack here, so a 23.976 cap never yields 24.000).
    cap = next((exact for named, exact in NTSC_FPS.items() if abs(max_fps - named) < 0.01), max_fps)
    fitting = [r for r in STANDARD_FPS if r <= cap + 1e-6]
    return max(fitting) if fitting else cap

  # FFmpeg 9 removed -vsync and accepts only these named -fps_mode values.
  _FPS_MODE_VALID = frozenset({"passthrough", "cfr", "vfr", "auto"})
  # Legacy values and their FFmpeg 9 names. ``drop`` (discard timestamps) has
  # no equivalent; ``auto`` is the closest mode FFmpeg 9.1 accepts.
  _FPS_MODE_NAMES = {"0": "passthrough", "1": "cfr", "2": "vfr", "-1": "auto", "drop": "auto"}

  def _split_preopts_fps_mode(self, preopts):
    """Split ``-vsync``/``-fps_mode`` pairs out of user *preopts*.

    FFmpeg 9.1 has no global ``-vsync`` and ``-fps_mode`` is output-only, so
    either in front of ``-i`` aborts the run. Returns ``(kept, moved)``; the
    caller puts *moved* in the output options. Only flags in option position
    move (see :func:`_fps_mode_flag_indices`)."""
    pairs = set()
    for i in _fps_mode_flag_indices(preopts):
      pairs.update((i, i + 1))
    kept = [t for i, t in enumerate(preopts) if i not in pairs]
    moved = [t for i, t in enumerate(preopts) if i in pairs]
    return kept, moved

  def _user_ffmpeg_opts(self):
    """Operator ``(preopts, postopts)`` made valid for FFmpeg 9.1.

    fps-mode pairs from preopts move into the output options, ahead of the
    explicit postopts so an explicit value still wins, then every pair is
    normalised to a named ``-fps_mode``."""
    preopts, moved = self._split_preopts_fps_mode(list(self.settings.preopts))
    if moved:
      self.log.warning("Moving fps-mode options from preopts to the output options: FFmpeg 9.1 rejects -vsync and -fps_mode before the input [fps-mode-legacy].")
    return preopts, self._normalize_fps_mode(moved + list(self.settings.postopts))

  def _normalize_fps_mode(self, postopts):
    """Rewrite ``-vsync`` and invalid ``-fps_mode`` values to a named mode.

    Numeric values map to their names (0 passthrough, 1 cfr, 2 vfr, -1 auto),
    ``drop`` and unrecognised values become ``auto``, and ``-vsync`` becomes
    ``-fps_mode``. Warnings name only the resulting mode, never operator text."""
    out = list(postopts)
    for i in _fps_mode_flag_indices(out):
      flag, value = str(out[i]), str(out[i + 1]).strip().lower()
      new_flag = "-fps_mode" if flag == "-vsync" else flag
      if value in self._FPS_MODE_VALID:
        new_value = value
      elif value == "drop":
        new_value = "auto"
        self.log.warning("Rewriting fps mode drop to -fps_mode auto: FFmpeg 9.1 has no timestamp-discard equivalent [fps-mode-legacy].")
      elif value in self._FPS_MODE_NAMES:
        new_value = self._FPS_MODE_NAMES[value]
        self.log.warning("Rewriting a numeric fps mode to -fps_mode %s: FFmpeg 9.1 rejects numeric values [fps-mode-legacy]." % new_value)
      else:
        new_value = "auto"
        self.log.warning("Replacing an unrecognised fps mode with -fps_mode auto: FFmpeg 9.1 accepts only passthrough, cfr, vfr and auto [fps-mode-legacy].")
      if new_flag != flag and value in self._FPS_MODE_VALID:
        self.log.warning("Rewriting -vsync %s to -fps_mode %s: FFmpeg 9.1 removed -vsync [fps-mode-legacy]." % (new_value, new_value))
      if new_flag != flag or value not in self._FPS_MODE_VALID:
        out[i], out[i + 1] = new_flag, new_value
    return out

  def _drop_non_cfr_fps_mode(self, postopts):
    """Remove ``-fps_mode``/``-vsync`` pairs other than ``cfr`` when a max-fps
    cap emits ``-r:v``: ffmpeg aborts on -r with a non-CFR fps mode."""
    drop = set()
    for i in _fps_mode_flag_indices(postopts):
      if str(postopts[i + 1]).strip().lower() not in ("cfr", "1"):
        drop.update((i, i + 1))
    if drop:
      self.log.warning("Dropping %d non-cfr fps-mode option(s): they contradict the max-fps cap (-r:v) and ffmpeg would refuse the command [video-max-fps]." % (len(drop) // 2))
    return [t for i, t in enumerate(postopts) if i not in drop]

  @staticmethod
  def isDolbyVisionProfile5(video):
    """True for an HEVC stream whose container signals Dolby Vision profile 5
    (``dv_profile`` from the DOVI configuration record). Profile 5 has no
    HDR10/SDR base layer, so it can be copied but never re-encoded."""
    return video is not None and getattr(video, "dv_profile", None) == 5 and video.codec == "hevc"

  def isDolbyVision(self, framedata):
    """
    Check whether framedata contains Dolby Vision metadata side data.

    Returns True if a side_data_list entry with side_data_type 'dolby vision
    metadata' (case-insensitive) is present. Returns False otherwise.
    """
    try:
      if "side_data_list" in framedata:
        for side_data in framedata["side_data_list"]:
          if side_data.get("side_data_type", "").lower() == "dolby vision metadata":
            return True
    except Exception:
      return False
    return False

  _QSV_10BIT_PIX_FMTS = frozenset({"yuv420p10le", "yuv422p10le", "yuv444p10le", "yuv420p12le", "yuv422p12le", "yuv444p12le", "p010le", "p012le"})

  # Profile-specific limits on b-frames and reference frames. When the user
  # configured a higher count we cap to the spec maximum and INFO-log it so
  # the encoder doesn't fail with "too many reference frames" /
  # "B-frames not allowed in baseline profile".
  _HEVC_MAIN_MAX_B_FRAMES = 4
  _HEVC_MAIN_MAX_REF_FRAMES = 4
  _H264_BASELINE_MAX_B_FRAMES = 0

  # HEVC / H.264 encoder profiles that mandate >8-bit input. Selecting one of
  # these for an 8-bit output pipeline (e.g. an 8-bit H.264 DVD -> HEVC with
  # an nv12 surface) makes hevc_qsv / hevc_vaapi and the H.264 encoders abort
  # at init with encoder_init_failed. Each maps to its 8-bit sibling so the
  # pre-flight can repair the mismatch in place. Keys are compared lowercased
  # with internal whitespace preserved ("main 10" is a valid ffprobe spelling).
  _TEN_BIT_PROFILE_TO_EIGHT_BIT = {
    "main10": "main",
    "main 10": "main",
    "high10": "high",
    "high 10": "high",
  }

  # The mirror case: an 8-bit profile (main / high) stranded on a 10-bit
  # output pipeline (e.g. a 10-bit SDR x265 source whose profile fallback
  # resolved to "main" while the surface stays p010le). The encoder rejects
  # an 8-bit profile fed 10-bit surfaces the same way. Safe to upgrade here
  # because the pix_fmt bit-depth safety check above only leaves a 10-bit
  # output when the chosen encoder actually supports 10-bit.
  _EIGHT_BIT_PROFILE_TO_TEN_BIT = {
    "main": "main10",
    "high": "high10",
  }

  # Profile names (encoder spelling: lowercase, no spaces) by bit-depth class and codec family, used to pick the
  # first listed profile that matches the output depth. "main" is shared by H.264 and HEVC, so it fits either
  # family. Only the H.264 and HEVC families are filtered; other families keep the profile as written.
  _TEN_BIT_PROFILES = frozenset(["main10", "high10"])
  _EIGHT_BIT_PROFILES = frozenset(["main", "high", "baseline"])
  _H264_ONLY_PROFILES = frozenset(["baseline", "constrainedbaseline", "constrainedhigh", "high", "high10", "extended"])
  _HEVC_ONLY_PROFILES = frozenset(["main10", "main12", "main444", "main4:4:4", "rext", "mainstillpicture"])
  # HEVC range-extension families (main422-10, main444-16-intra, ...): libx264 rejects them all.
  _HEVC_ONLY_PROFILE_PREFIXES = ("main422", "main444")
  # ffprobe-only names no encoder accepts as -profile:v (libx264 aborts with "Error setting profile").
  _UNENCODABLE_PROFILES = frozenset(["constrainedbaseline", "constrainedhigh"])
  # The 10-bit profile each family derives when no listed profile matches a 10-bit output.
  _TEN_BIT_PROFILE_BY_FAMILY = {"h264": "high10", "h265": "main10"}
  _PROFILE_FAMILIES = ("h264", "h265")

  @staticmethod
  def _profile_token(profile):
    """Return *profile* in encoder spelling: lowercase without spaces ("Main 10" -> "main10")."""
    return "".join(profile.split()).lower()

  @classmethod
  def _profile_fits_family(cls, candidate, family):
    """True when profile token *candidate* is valid for codec *family* (shared names such as main fit both)."""
    if candidate in cls._UNENCODABLE_PROFILES:
      return False
    if family == "h264":
      return candidate not in cls._HEVC_ONLY_PROFILES and not candidate.startswith(cls._HEVC_ONLY_PROFILE_PREFIXES)
    if family == "h265":
      return candidate not in cls._H264_ONLY_PROFILES
    return True

  def _first_listed_profile(self, family, wanted=None):
    """First ``video.profile`` entry valid for codec *family* (and in *wanted*, when given), or None.

    H.264 / HEVC entries come back in encoder spelling; other families get the first entry as written.
    """
    for candidate in self.settings.vprofile or []:
      if not isinstance(candidate, str) or not candidate.strip():
        continue
      if family not in self._PROFILE_FAMILIES:
        return candidate
      token = self._profile_token(candidate)
      if self._profile_fits_family(token, family) and (wanted is None or token in wanted):
        return token
    return None

  def _listed_profile_tokens(self):
    """Return every ``video.profile`` entry in encoder spelling."""
    return {self._profile_token(p) for p in self.settings.vprofile or [] if isinstance(p, str)}

  # Encoders with a native max sample rate. Sources above the cap need to be
  # downsampled on the encode pass or the encoder refuses to initialise.
  _AUDIO_ENCODER_MAX_SAMPLERATE = {
    "aac": 48000,
    "libfdk_aac": 48000,
    "opus": 48000,
    "libopus": 48000,
  }

  # Native ffmpeg AC-3/E-AC-3/DTS encoders top out at 5.1 (6 channels) and
  # refuse to initialise on a 7.1 (8-channel) layout ("Specified channel
  # layout '7.1' is not supported by the eac3 encoder"). Keyed by both the
  # SMA codec name (eac3/ac3/dts) and the ffmpeg encoder name (dca) so the
  # cap applies regardless of which representation reaches us.
  _AUDIO_ENCODER_MAX_CHANNELS = {
    "ac3": 6,
    "eac3": 6,
    "dts": 6,
    "dca": 6,
  }

  def _cap_audio_channels(self, acodec, channels):
    """Cap the output channel count to the encoder's native maximum.

    ffmpeg's native ac3/eac3/dca encoders reject layouts above 5.1, so a
    7.1 source re-encoded to one of them dies at encoder init. Profiles with
    ``max-channels: 0`` (unlimited) otherwise pass the 8 source channels
    straight through. Downmix to the encoder's ceiling so the transcode
    succeeds instead of failing. Copy/None and higher-capacity encoders
    (aac, libfdk_aac, flac) pass through unchanged.
    """
    if acodec in (None, "copy"):
      return channels
    cap = self._AUDIO_ENCODER_MAX_CHANNELS.get(acodec)
    if not cap or not isinstance(channels, int) or channels <= cap:
      return channels
    self.log.info("Encoder %s caps channels at %d; downmixing from %d [adaptive-audio-channel-cap]." % (acodec, cap, channels))
    return cap

  def _cap_audio_samplerate(self, acodec, source_samplerate, current_samplerate):
    """Cap the output audio samplerate to the encoder's native maximum.

    Operates only when the encoder has a known cap and the *effective*
    output rate (current_samplerate if set, else the source rate) is
    above it. Returns the (possibly lowered) samplerate.
    """
    if acodec in (None, "copy"):
      return current_samplerate
    cap = self._AUDIO_ENCODER_MAX_SAMPLERATE.get(acodec)
    if not cap:
      return current_samplerate
    effective = current_samplerate or source_samplerate
    if not isinstance(effective, int) or effective <= cap:
      return current_samplerate
    self.log.info("Encoder %s caps samplerate at %d Hz; resampling from %d Hz [adaptive-audio-resample]." % (acodec, cap, effective))
    return cap

  # Common CFR frame rates. Anything else is treated as "possibly VFR" so we
  # opt into -fps_mode passthrough; the worst case is preserving timestamps
  # for a CFR source, which is harmless.
  _COMMON_CFR_RATES = (23.976, 24.0, 25.0, 29.97, 30.0, 48.0, 50.0, 59.94, 60.0)
  _CFR_RATE_TOLERANCE = 0.05

  def _source_likely_vfr(self, info):
    """Heuristically decide whether the source video is variable-frame-rate.

    True when field_order is "unknown" or the reported fps doesn't match
    a common CFR rate within a small tolerance. Used to opt into
    ``-fps_mode passthrough`` on mp4 remux to avoid non-monotonic DTS
    failures.
    """
    try:
      video = info.video
    except AttributeError:
      return False
    field_order = getattr(video, "field_order", None)
    fps = getattr(video, "fps", None)
    if isinstance(field_order, str) and field_order.lower() == "unknown":
      return True
    if not isinstance(fps, (int, float)) or fps <= 0:
      return False
    return not any(abs(fps - cfr) < self._CFR_RATE_TOLERANCE for cfr in self._COMMON_CFR_RATES)

  def _cap_frames_to_profile(self, vcodec, vprofile, vb_frames, vref_frames):
    """Cap b-frames / ref-frames to the limits of the chosen encoder profile.

    Operates only on positive (operator-configured) values; the sentinel
    ``-1`` means "leave it to the encoder default" and is passed through.
    """
    if vcodec == "copy" or not vprofile:
      return vb_frames, vref_frames

    profile = vprofile.lower()
    is_hevc = any(t in (vcodec or "") for t in ("hevc", "h265", "x265"))
    is_h264 = any(t in (vcodec or "") for t in ("h264", "x264")) and not is_hevc

    if is_hevc and profile == "main":
      if isinstance(vb_frames, int) and vb_frames > self._HEVC_MAIN_MAX_B_FRAMES:
        self.log.info("HEVC main profile caps b-frames at %d; lowering from %d [adaptive-profile-cap]." % (self._HEVC_MAIN_MAX_B_FRAMES, vb_frames))
        vb_frames = self._HEVC_MAIN_MAX_B_FRAMES
      if isinstance(vref_frames, int) and vref_frames > self._HEVC_MAIN_MAX_REF_FRAMES:
        self.log.info("HEVC main profile caps ref-frames at %d; lowering from %d [adaptive-profile-cap]." % (self._HEVC_MAIN_MAX_REF_FRAMES, vref_frames))
        vref_frames = self._HEVC_MAIN_MAX_REF_FRAMES
    elif is_h264 and profile == "baseline":
      if isinstance(vb_frames, int) and vb_frames > self._H264_BASELINE_MAX_B_FRAMES:
        self.log.info("H.264 baseline profile forbids b-frames; lowering from %d to 0 [adaptive-profile-cap]." % vb_frames)
        vb_frames = self._H264_BASELINE_MAX_B_FRAMES

    return vb_frames, vref_frames

  def _reconcile_profile_to_bit_depth(self, vcodec, vprofile, output_bit_depth):
    """Align the encoder profile's bit-depth class with the output pipeline.

    The profile fallback in :meth:`_select_video_codec` picks ``vprofile[0]``
    whenever the source's profile name isn't in the target codec's approved
    list. For a cross-codec transcode that is *always* the case: an H.264
    source reports an H.264 profile ("High"/"Main") which never matches an
    HEVC ``[main10, main]`` list, so the fallback fires on every DVD/x264 ->
    HEVC job. When the chosen profile's bit-depth class disagrees with the
    output surface, hevc_qsv / hevc_vaapi (and the H.264 encoders) abort at
    init with encoder_init_failed. Two mismatches occur:

    - 10-bit profile (``main10``) on an 8-bit output (no 10-bit pix_fmt, so
      the surface defaults to nv12) -> downgrade to the 8-bit sibling.
    - 8-bit profile (``main``) on a 10-bit output (e.g. a 10-bit SDR x265
      source whose surface stays p010le) -> upgrade to the 10-bit sibling.

    Repair either in place per the golden rule: adapt rather than fail. The
    upgrade direction is safe because the pix_fmt bit-depth safety check that
    runs before this only leaves a 10-bit output when the encoder supports it.

    This runs on the final codec, so it also repairs a profile that does not
    fit the codec family (a copy-time H.264 ``high`` left on a later HEVC
    re-encode): it takes the first listed profile that fits the family and
    output depth, or drops the profile when none fits. The downgrade prefers
    the direct sibling (``high10`` -> ``high``) when listed, then the first
    listed encodable 8-bit profile; the upgrade takes the first listed 10-bit
    profile. Otherwise the family's sibling is derived (``high10`` for H.264,
    ``main10`` for HEVC). H.264 / HEVC profiles come back in encoder spelling
    (``Main 10`` -> ``main10``). Returns *vprofile* unchanged for copy streams,
    absent profiles, and codec families other than H.264 / HEVC.
    """
    if vcodec == "copy" or not vprofile:
      return vprofile
    family = self._codec_family(vcodec)
    if family not in self._PROFILE_FAMILIES:
      return vprofile
    key = self._profile_token(vprofile)
    if not self._profile_fits_family(key, family):
      wanted = None
      if output_bit_depth:
        wanted = self._EIGHT_BIT_PROFILES if output_bit_depth <= 8 else self._TEN_BIT_PROFILES
      replacement = (wanted and self._first_listed_profile(family, wanted)) or self._first_listed_profile(family)
      self.log.info("Profile %s is not valid for the %s encoder; using %s instead [adaptive-profile-family]." % (vprofile, family, replacement or "no profile"))
      if not replacement:
        return None
      key = replacement
    if not output_bit_depth:
      return key
    if output_bit_depth <= 8:
      target = self._TEN_BIT_PROFILE_TO_EIGHT_BIT.get(key)
      reason = "requires 10-bit input but output is %d-bit" % output_bit_depth
      verb = "downgrading"
      # The direct sibling keeps the operator's quality tier (high10 -> high, not main).
      listed = target if target and target in self._listed_profile_tokens() else None
      listed = listed or self._first_listed_profile(family, self._EIGHT_BIT_PROFILES)
    else:
      target = self._TEN_BIT_PROFILE_BY_FAMILY[family] if key in self._EIGHT_BIT_PROFILE_TO_TEN_BIT else None
      reason = "caps at 8-bit but output is %d-bit" % output_bit_depth
      verb = "upgrading"
      listed = self._first_listed_profile(family, self._TEN_BIT_PROFILES)
    if not target:
      return key
    if listed:
      # A listed profile already matches the output depth: pick it, nothing to repair.
      self.log.debug("Profile %s %s; using listed profile %s for %d-bit output." % (vprofile, reason, listed, output_bit_depth))
      return listed
    replacement = target
    self.log.info("Profile %s %s; %s to %s to avoid encoder_init_failed [adaptive-profile-bit-depth]." % (vprofile, reason, verb, replacement))
    return replacement

  def _fold_scale_into_explicit_qsv_filter(self, info, video_opts):
    """Fold stream width/height into an explicit ``vpp_qsv``/``scale_qsv`` filter.

    When the configured filter chain already carries a QSV VPP segment and
    the stream also has a target width/height, the QSV codec would append
    its own ``scale_qsv`` — two chained QSV VPP sessions abort graph init on
    ffmpeg 8.x/iHD. Fold the dims into the existing segment (``w=``/``h=``)
    and drop width/height from the codec options. A segment that already
    scales keeps its own dims. A single-dimension target that can't be
    resolved (unknown source dims) is left untouched.
    """
    tw = int(video_opts.get("width") or 0)
    th = int(video_opts.get("height") or 0)
    if not (tw or th):
      return
    segments = parse_filter_segments(video_opts.get("filter"))
    idx = next((i for i, (name, _args, _raw) in enumerate(segments) if name in ("vpp_qsv", "scale_qsv")), None)
    if idx is None:
      return
    name, args, raw = segments[idx]
    if "w" in args or "h" in args:
      self.log.info("Explicit %s filter already scales; ignoring stream target %sx%s to avoid chaining a second QSV scaler [adaptive-qsv-downscale]." % (name, tw or "auto", th or "auto"))
      video_opts.pop("width", None)
      video_opts.pop("height", None)
      return
    width = getattr(info.video, "video_width", None)
    height = getattr(info.video, "video_height", None)
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
      if tw and not th:
        th = 2 * round(tw * height / width / 2)
      elif th and not tw:
        tw = 2 * round(th * width / height / 2)
    if not (tw and th):
      return
    aw, ah = max(2, (tw // 2) * 2), max(2, (th // 2) * 2)
    argstr = raw.partition("=")[2]
    new_raw = "%s=%s" % (name, ":".join(x for x in (argstr, "w=%d" % aw, "h=%d" % ah) if x))
    video_opts["filter"] = ",".join(new_raw if i == idx else seg[2] for i, seg in enumerate(segments))
    video_opts.pop("width", None)
    video_opts.pop("height", None)
    self.log.info("Folded stream downscale into explicit %s w=%d:h=%d to avoid chaining a second QSV scaler [adaptive-qsv-downscale]." % (name, aw, ah))

  def _qsv_passthrough_filter(self, info, output_pix_fmt=None, target_width=None, target_height=None):
    """Build the implicit ``vpp_qsv`` filter for the full-GPU QSV pipeline.

    Three responsibilities baked into one filter to keep the QSV pipeline
    on-GPU and visually correct:

    1. **Explicit output surface format**: vpp_qsv without an explicit
       ``format=`` token can hand the encoder a P010 (10-bit) surface
       when the encoder expects NV12 (8-bit) — the classic cause of
       *pink/magenta chroma frames* in ffmpeg 7.x/8.x QSV transcodes.
       Always pin the output format to match the chosen pix_fmt.
    2. **Surface dim preservation**: when nothing else changes we still
       want vpp_qsv in the chain to defeat ffmpeg 8.x's auto_scale
       interposition between decoder and encoder.
    3. **Operator downscale folding**: when ``target_width`` /
       ``target_height`` are given (video.max-width projection), the
       downscale happens inside this same vpp_qsv instead of the codec
       appending its own ``scale_qsv`` — chaining two QSV VPP sessions
       aborts graph init on ffmpeg 8.x/iHD. The missing dimension is
       derived from the source aspect ratio. Operator targets are
       floored to even (never rounded up): max-width is a cap, and
       ``vpp_qsv`` w/h SCALES rather than pads, so ceiling would stretch
       the picture past the requested size. A single-dimension target
       that can't be resolved (source dims unprobeable) is NOT folded —
       the returned filter carries no ``w=``/``h=`` and the caller keeps
       width/height on the stream for the codec's own expression-based
       scale path.

    Dimensions are never coerced beyond even values. Earlier revisions
    forced mod-16 (mod-32 for 10-bit) output dims through vpp_qsv, which
    SCALES — every 1920x1080 source shipped vertically stretched to
    1920x1088 and every derived downscale drifted off the source aspect
    ratio. QSV encoders accept any even dimensions; surface alignment is
    handled inside the driver via conformance cropping, so no pre-scale
    is needed. If a driver ever rejects the graph anyway, the fallback
    tiers rescue the job rather than this filter distorting the picture.
    """
    width = getattr(info.video, "video_width", None)
    height = getattr(info.video, "video_height", None)
    src_pix_fmt = getattr(info.video, "pix_fmt", None)
    is_10bit = output_pix_fmt in self._QSV_10BIT_PIX_FMTS if output_pix_fmt else src_pix_fmt in self._QSV_10BIT_PIX_FMTS
    surface_format = "p010le" if is_10bit else "nv12"

    parts: list[str] = []
    tw = int(target_width) if target_width else 0
    th = int(target_height) if target_height else 0
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
      if tw and not th:
        th = 2 * round(tw * height / width / 2)
      elif th and not tw:
        tw = 2 * round(th * width / height / 2)
    if tw and th:
      # Floor to even, never ceil: max-width is a CAP and vpp_qsv scales
      # (doesn't pad), so rounding up would both exceed the requested
      # size and stretch the picture. After flooring the width, re-derive
      # the height from the source aspect so the output never drifts off
      # the source aspect ratio.
      aw = max(2, (tw // 2) * 2)
      if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0 and not target_height:
        th = 2 * round(aw * height / width / 2)
      ah = max(2, (th // 2) * 2)
      parts.append("w=%d" % aw)
      parts.append("h=%d" % ah)
      self.log.info("Folding operator downscale into vpp_qsv w=%d:h=%d (target %sx%s, aspect preserved) [adaptive-qsv-downscale]." % (aw, ah, target_width or "auto", target_height or "auto"))

    # Always pin format. Without this, vpp_qsv may emit P010 surfaces to
    # an NV12-expecting encoder (or vice-versa) and the output frames
    # come out tinted pink/magenta. This is the explicit-output-format
    # workaround required since ffmpeg 7.x for QSV bit-depth transitions.
    parts.append("format=%s" % surface_format)
    # Log when source bit-depth differs from output bit-depth so the
    # operator can correlate any colour artefact with the conversion.
    src_is_10bit = src_pix_fmt in self._QSV_10BIT_PIX_FMTS
    if src_is_10bit != is_10bit:
      self.log.info("QSV pipeline converting %s -> %s via vpp_qsv format=%s [adaptive-qsv-format]." % (src_pix_fmt, output_pix_fmt or surface_format, surface_format))

    return "vpp_qsv=" + ":".join(parts)

  # Check if video stream meets criteria to be considered HDR
  def isHDRInput(self, videostream):
    """
    Check whether the video stream's colour properties match the configured HDR settings.

    Compares the stream's color space, transfer, and primaries against the
    hdr settings. Returns False immediately if no HDR screening parameters
    are defined. Returns True if all defined parameters match.
    """
    if len(self.settings.hdr["space"]) < 1 and len(self.settings.hdr["transfer"]) < 1 and len(self.settings.hdr["primaries"]) < 1:
      self.log.debug("No HDR screening parameters defined, returning false [hdr].")
      return False

    params = ["space", "transfer", "primaries"]
    for param in params:
      if param in videostream.color and len(self.settings.hdr.get(param)) > 0 and videostream.color.get(param) not in self.settings.hdr.get(param):
        self.log.debug("Stream is not HDR, color parameter %s does not match %s [hdr-%s]." % (videostream.color.get(param), self.settings.hdr.get(param), self.settings.hdr.get(param)))
        return False

    self.log.info("HDR video stream detected for %d." % videostream.index)
    return True

  def isHDR(self, videostream):
    """Alias for isHDRInput for backwards compatibility."""
    return self.isHDRInput(videostream)

  # Check if output pix_fmt is HDR
  def isHDROutput(self, pix_fmt, bit_depth):
    """
    Determine whether a pixel format and bit depth combination qualifies as HDR output.

    When pix_fmt is provided, returns True only if it is in the known HDR
    pixel format list and bit_depth is at least 10. When pix_fmt is None,
    returns True if bit_depth is at least 10.
    """
    if pix_fmt:
      hdr_pix_fmts = ["yuv420p10le", "yuv422p10le", "yuv444p10le", "yuv420p12le", "yuv422p12le", "yuv444p12le", "p010le"]
      return pix_fmt in hdr_pix_fmts and bit_depth >= 10
    else:
      return bit_depth >= 10

  # Run test conversion of subtitle to see if its image based, does not appear to be any other way to tell dynamically
  IMAGE_SUBTITLE_CODECS = frozenset({"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"})
  TEXT_SUBTITLE_CODECS = frozenset({"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text", "subviewer", "subviewer1", "microdvd", "jacosub", "sami", "realtext", "stl", "vplayer", "mpl2", "pjs"})

  def isImageBasedSubtitle(self, inputfile, map, sub_encoding=None, codec=None, info=None):
    """
    Test whether a subtitle track is image-based.

    A known codec name decides without spawning a process: PGS, DVD, DVB and
    XSUB are image-based; SubRip, ASS/SSA, mov_text, WebVTT and plain text are
    text-based. Only an unknown codec is test-converted: FFmpeg runs for up to
    1 second attempting a conversion to SRT, and an FFMpegConvertError means
    image-based. ``info`` (the already-probed source) spares the converter its
    own probe. sub_encoding is passed through as -sub_charenc so non-UTF-8
    text sidecars are not misread as image-based when their decode fails.
    """
    codec = (codec or "").lower()
    if codec in self.IMAGE_SUBTITLE_CODECS:
      return True
    if codec in self.TEXT_SUBTITLE_CODECS:
      return False
    ripsub = [{"map": map, "codec": "srt"}]
    options = {"source": [inputfile], "format": "srt", "subtitle": ripsub}
    if sub_encoding:
      options["sub-encoding"] = sub_encoding
    postopts = ["-t", "00:00:01"]
    try:
      conv = self.converter.convert(None, options, timeout=30, postopts=postopts, info=info)
      _, cmds = next(conv)
      self.log.debug("isImageBasedSubtitle FFmpeg command:")
      self.log.debug(self.printableFFMPEGCommand(cmds))
      for _, debug in conv:
        if debug:
          self.log.debug(debug)
    except FFMpegConvertError:
      return True
    return False

  @staticmethod
  def _already_processed_by_sma(info):
    """True when the container carries the SMA-NG stamp.

    Output is stamped ``-metadata:g encoding_tool=SMA-NG``; the muxer
    overwrites ``encoder`` with ``Lavf...`` so that tag alone never matches.
    ``encoder`` is still checked for files written by older releases.
    ffprobe format tags are parsed with lowercase keys and values.
    """
    metadata = getattr(getattr(info, "format", None), "metadata", None) or {}
    for key in ("encoding_tool", "encoder"):
      value = metadata.get(key)
      if isinstance(value, str) and value.strip().lower().startswith("sma"):
        return True
    return False

  # Check if video file meets criteria to just bypass conversion
  def canBypassConvert(self, inputfile, info, options=None):
    """
    Check whether the input file can skip FFmpeg conversion entirely.

    Returns True in three cases: the input and output extensions match and
    process-same-extensions is disabled; the file was already processed by
    SMA-NG and force-convert is off; or bypass-if-copying-all is enabled and
    all streams would be copied without reducing stream counts. Returns False
    otherwise.
    """
    # Process same extensions
    if self.settings.output_extension == self.parseFile(inputfile)[2]:
      if not self.settings.force_convert and not self.settings.process_same_extensions:
        self.log.info("Input and output extensions are the same so passing back the original file [process-same-extensions: %s]." % self.settings.process_same_extensions)
        return True
      elif self._already_processed_by_sma(info) and not self.settings.force_convert:
        self.log.info(
          "Input and output extensions match and the file appears to have already been processed by SMA-NG, enable force-convert to override [force-convert: %s]." % self.settings.force_convert
        )
        return True
      elif (
        self.settings.bypass_copy_all
        and options
        and len([x for x in [options["video"]] + [x for x in options["audio"]] + [x for x in options["subtitle"]] if x["codec"] != "copy"]) == 0
        and len(options["audio"]) == len(info.audio)
        and len(options["subtitle"]) == len(info.subtitle)
        and not self.settings.force_convert
      ):
        self.log.info(
          "Input and output extensions match, the file appears to copying all streams, and is not reducing the number of streams, enable force-convert to override [bypass-if-copying-all] [force-convert: %s]."
          % self.settings.force_convert
        )
        return True
    self.log.debug("canBypassConvert returned False.")
    return False

  def _attempt_ladder(self, preopts, options, outputfile, run_fn):
    """Run the convert pipeline with the configured fallback policy.

    Replaces the inline try/except triple that previously lived in
    ``convert()``. Each tier records an :class:`AttemptRecord`; on
    completion (success or final failure) one structured JSON log line
    is emitted via ``self.log.info`` under the ``ffmpeg.attempts`` event
    so /health and operators can see which tier ran and why earlier
    tiers fell over.

    Tier transitions remain the historical helpers
    (``_strip_hw_decoder_from_preopts``,
    ``_strip_qsv_input_pipeline_from_preopts``, ``_swap_hw_codec_to_sw``)
    — the typed-pipeline rewrite that retires them is Phase 2 work.

    Args:
        preopts: argv slice that precedes the input (``-i``) marker.
        options: mutable convert options dict (the encoder swap mutates
            ``options['video']['codec']`` in place).
        outputfile: path of the in-progress output (used to clean up
            partial files between tier retries).
        run_fn: callable that drives the converter generator; takes one
            ``preopts`` arg and raises :class:`FFMpegConvertError` on
            failure.
    """
    policy = getattr(self.settings, "fallback_policy", FallbackPolicy.AGGRESSIVE)
    records: list[AttemptRecord] = []
    self._attempt_options = options

    def _run(run_preopts, run_options):
      # Remember the options of the latest run so the attempts event names
      # the encoder that actually ran (after any hw_alt / full_sw swap).
      self._attempt_options = run_options
      run_fn(run_preopts, run_options)

    def _ms(start: float) -> int:
      return int((time.monotonic() - start) * 1000)

    def _classify(err: FFMpegConvertError) -> FfmpegFailureClass:
      blob = getattr(err, "output", "") or ""
      return parse_ffmpeg_failure(blob[-TAIL_BYTES:] if isinstance(blob, str) else blob)

    def _stop_reason(err: FFMpegConvertError) -> str | None:
      """Why no further tier can help (signal exit or output-side filesystem
      error), or ``None`` to keep climbing."""
      rc = getattr(err, "returncode", None)
      if not isinstance(rc, int):
        m = re.match(r"Exited with code (-?\d+)", str(getattr(err, "message", "") or ""))
        rc = int(m.group(1)) if m else None
      outfile = outputfile
      cmd = getattr(err, "cmd", None)
      if outfile is None and isinstance(cmd, (list, tuple)) and cmd:
        outfile = str(cmd[-1])
      blob = getattr(err, "output", "") or ""
      return ladder_stop_reason(rc, blob[-TAIL_BYTES:] if isinstance(blob, str) else blob, outfile=outfile)

    def _attempt(tier: str, run_preopts, run_options, *, clean: bool, stop_check: bool) -> tuple[FFMpegConvertError | None, FfmpegFailureClass | None]:
      """Run one tier. Returns ``(None, None)`` on success (the ``ok`` event is emitted).

      On failure the attempt is recorded and ``(error, failure_class)`` returned; with
      *stop_check* a stop reason (signal exit, output-side filesystem error)
      emits the ``failed`` event and re-raises. *clean* removes a partial
      output left by the previous tier before running.
      """
      if clean and outputfile is not None and os.path.isfile(outputfile):
        self.removeFile(outputfile)
      t_start = time.monotonic()
      try:
        _run(run_preopts, run_options)
        records.append(AttemptRecord(tier=tier, failure_class=None, duration_ms=_ms(t_start)))
        self._emit_attempt_log(records, "ok")
        return None, None
      except FFMpegConvertError as err:
        cls = _classify(err)
        records.append(AttemptRecord(tier=tier, failure_class=cls, duration_ms=_ms(t_start)))
        if stop_check and (stop := _stop_reason(err)) is not None:
          self.log.warning("[attempt-ladder] stop: %s; no further tiers" % stop)
          self._emit_attempt_log(records, "failed")
          raise
        return err, cls

    hw_err: FFMpegConvertError | None = None
    hw_alt_err: FFMpegConvertError | None = None
    sw_decode_err: FFMpegConvertError | None = None

    def _try_decode_side_rescue(from_tier: str, cls: FfmpegFailureClass) -> bool:
      """Attempt a software-decode + hardware-encode retry on a decode-side
      failure, even under the strict ``hw_only`` / ``hw_alt`` policies.

      The QSV decoder can't handle some source codecs (MPEG-4 ASP / XviD,
      some VC-1) that the QSV *encoder* is perfectly happy to produce. The
      regular ``hw_alt`` tier only swaps the encoder, so it re-runs the
      broken decoder and dies again. This rung keeps the expensive part
      (encode) on the GPU while moving decode to the CPU. Returns ``True``
      and emits the success log when the retry converts; ``False`` (with the
      failed attempt recorded) when it can't be built or also fails.

      Also fires on ``FILTER_INIT_FAILED``: a hardware filter graph that
      dies at init (e.g. a vf task aborting before the encoder opens) is
      equally cured by moving to system-memory frames — the software
      rewrite replaces every GPU filter with plain ``scale``/``format``
      the hardware encoder auto-uploads.
      """
      if cls not in (FfmpegFailureClass.DECODER_INIT_FAILED, FfmpegFailureClass.FILTER_INIT_FAILED):
        return False
      rescue_preopts = _strip_qsv_decode_keep_encoder(preopts)
      if rescue_preopts is None:
        return False
      rescue_options = copy.deepcopy(options)
      _rewrite_qsv_filter_for_sw_decode(rescue_options)
      self.log.warning(
        "Decode-side hardware failure (cause=%s); retrying with software decode + hardware encode (drop -hwaccel, keep %s encoder + QSV device) [decode-side-rescue]."
        % (cls.value, (rescue_options.get("video") or {}).get("codec")),
      )
      return _attempt("sw_decode_hw_encode", rescue_preopts, rescue_options, clean=True, stop_check=False)[0] is None

    # Tier 1: labelled copy / sw / hw from the options it runs
    first_tier = _first_attempt_tier(preopts, options)
    err, cls = _attempt(first_tier, preopts, options, clean=False, stop_check=True)
    if err is None:
      return
    hw_err = err
    if policy == FallbackPolicy.HW_ONLY:
      # Carve-out: a decode-side failure can still be rescued with software
      # decode + hardware encode without violating "no software encode".
      if _try_decode_side_rescue(first_tier, cls):
        return
      self.log.warning(
        "Conversion failed with hardware decoder and fallback-policy=hw_only; surfacing original error (cause=%s)." % cls.value,
      )
      self._emit_attempt_log(records, "failed")
      raise hw_err

    # Tier 2 (NEW): hw_alt — VAAPI encoder, QSV decoder preserved (hybrid).
    # Skipped silently when source isn't QSV-encoded, when the helper can't
    # swap, or when the deep-copied options would otherwise be wasted work.
    cls_hw = cls
    vaapi_overlay = self._resolve_vaapi_overlay(options)
    retry_preopts_alt = _rewrite_qsv_preopts_for_vaapi_encode(preopts)
    retry_options_alt = copy.deepcopy(options)
    original_codec_alt = _swap_qsv_codec_to_vaapi(retry_options_alt, vaapi_overlay)
    if original_codec_alt is not None:
      _rewrite_qsv_filter_for_vaapi_encode(retry_options_alt)
      self.log.warning(
        "Conversion failed with hw QSV (cause=%s); retrying with hw_alt (swap encoder %s -> %s, preserve QSV decoder via hwmap bridge). Original error: %s"
        % (cls_hw.value if cls_hw else "unknown", original_codec_alt, retry_options_alt["video"]["codec"], str(hw_err)[:300]),
      )
      err, cls = _attempt("hw_alt", retry_preopts_alt, retry_options_alt, clean=True, stop_check=True)
      if err is None:
        return
      hw_alt_err = err
      if policy == FallbackPolicy.HW_ALT:
        # The VAAPI encoder swap re-used the broken QSV decoder; a decode-side
        # failure here means software decode (keeping the QSV encoder) is the
        # only HW-encode path left before surfacing.
        if _try_decode_side_rescue("hw_alt", cls):
          return
        self.log.warning(
          "hw_alt also failed and fallback-policy=hw_alt; surfacing error (cause=%s)." % cls.value,
        )
        self._emit_attempt_log(records, "failed")
        raise hw_alt_err
    else:
      if policy == FallbackPolicy.HW_ALT:
        # No VAAPI tier possible (source wasn't QSV-encoded). Try a decode-side
        # rescue off the original hw failure before surfacing.
        if cls_hw is not None and _try_decode_side_rescue(first_tier, cls_hw):
          return
        self._emit_attempt_log(records, "failed")
        assert hw_err is not None
        raise hw_err

    # Tier 3: sw decode (hw encode retained)
    retry_preopts = _strip_hw_decoder_from_preopts(preopts)
    if retry_preopts is None:
      # No explicit hw decoder to strip (e.g. VAAPI/NVENC encode fed by a
      # software decoder): the sw_decode rung would re-run the identical
      # command. Go straight to the full-software rung when policy allows.
      if policy == FallbackPolicy.SW_DECODE_ONLY or _swap_hw_codec_to_sw(copy.deepcopy(options)) is None:
        self._emit_attempt_log(records, "failed")
        # Prefer the most recent error in the chain.
        assert (hw_alt_err or hw_err) is not None
        raise hw_alt_err or hw_err
      sw_decode_err = hw_alt_err or hw_err
      from_tier = first_tier if hw_alt_err is None else "hw_alt"
    else:
      cls_prev = records[-1].failure_class
      self.log.warning(
        "Conversion failed (cause=%s); retrying with software decode (stripping `-vcodec` from preopts). Last error: %s" % (cls_prev.value if cls_prev else "unknown", str(hw_alt_err or hw_err)[:300]),
      )
      err, cls = _attempt("sw_decode", retry_preopts, options, clean=True, stop_check=True)
      if err is None:
        return
      sw_decode_err = err
      if policy == FallbackPolicy.SW_DECODE_ONLY:
        self.log.warning(
          "Conversion failed with sw decode and fallback-policy=sw_decode_only; surfacing error (cause=%s)." % cls.value,
        )
        self._emit_attempt_log(records, "failed")
        raise sw_decode_err
      from_tier = "sw_decode"

    # Tier 4: full software (encoder swap + every hw filter/preopt stripped)
    stripped_preopts = _strip_qsv_input_pipeline_from_preopts(preopts)
    sw_preopts = stripped_preopts if stripped_preopts is not None else list(preopts or [])
    original_codec = _swap_hw_codec_to_sw(options)
    if original_codec is None:
      self._emit_attempt_log(records, "failed")
      assert sw_decode_err is not None
      raise sw_decode_err
    sw_notes = _rewrite_options_for_full_sw(options)
    cls1 = records[-1].failure_class
    self.log.warning(
      "Hardware retries failed (last tier=%s, cause=%s); falling back to full software pipeline (swapping encoder %s -> %s; %s). Error: %s"
      % (
        from_tier,
        cls1.value if cls1 else "unknown",
        original_codec,
        options["video"]["codec"],
        "; ".join(sw_notes) or "no hw filters to rewrite",
        str(sw_decode_err)[:300],
      ),
    )
    err, _cls = _attempt("full_sw", sw_preopts, options, clean=True, stop_check=False)
    if err is None:
      return
    self._emit_attempt_log(records, "failed")
    raise err

  def _resolve_vaapi_overlay(self, options):
    """Return the VAAPI overlay dict applicable to *options*.

    Reads the carrier value set by :meth:`generateOptions` when available;
    otherwise consults ``self.settings`` (HDR vs SDR) directly. Returns an
    empty dict when no overlay is defined so callers can pass the result
    through ``.get(...)`` safely.
    """
    if isinstance(options, dict) and "_vaapi_overlay" in options:
      carrier = options.get("_vaapi_overlay")
      return carrier if isinstance(carrier, dict) else {}
    settings = getattr(self, "settings", None)
    if settings is None:
      return {}
    sdr_overlay = getattr(settings, "vaapi", None)
    if isinstance(sdr_overlay, dict):
      return sdr_overlay
    hdr_dict = getattr(settings, "hdr", None)
    if isinstance(hdr_dict, dict):
      hdr_overlay = hdr_dict.get("vaapi")
      if isinstance(hdr_overlay, dict):
        return hdr_overlay
    return {}

  # Error lines that name a subtitle stream/codec/charset problem; stream listings and the summary line never match.
  _SUBTITLE_ERROR_RE = re.compile(
    r"(?:sist|sost)#\d+:\d+|subtitle (?:encoding|decoding)|iconv|"
    r"\[(?:srt|subrip|ass|ssa|webvtt|mov_text|dvdsub|dvbsub|pgssub|microdvd|text|subviewer|jacosub|sami|realtext|stl|vplayer|mpl2|pjs) @",
    re.I,
  )

  def _is_subtitle_failure(self, err, options, outputfile):
    """True when a failed encode names an embedded subtitle stream and a subtitle-less retry can help."""
    subs = options.get("subtitle") or []
    if not subs or any((sub.get("source") or 0) != 0 for sub in subs):
      return False
    blob = getattr(err, "output", "") or ""
    if isinstance(blob, bytes):
      blob = blob.decode("utf-8", errors="replace")
    if not isinstance(blob, str):
      return False
    rc = getattr(err, "returncode", None)
    if not isinstance(rc, int):
      m = re.match(r"Exited with code (-?\d+)", str(getattr(err, "message", "") or ""))
      rc = int(m.group(1)) if m else None
    if ladder_stop_reason(rc, blob[-TAIL_BYTES:], outfile=outputfile) is not None:
      return False
    lines = [ln for ln in blob.splitlines() if not re.match(r"\s*Stream #", ln) and not re.search(r"\bsubtitle:\s*\d", ln)]
    return any(self._SUBTITLE_ERROR_RE.search(ln) for ln in lines)

  def _emit_attempt_log(self, records: list[AttemptRecord], result: str) -> None:
    """Emit one structured JSON line summarising the fallback ladder run.

    Single-line per :doc:`brainstorming/2026-04-27-logging-refactor`; new
    structured fields go in the JSON payload, not multiple log records.
    """
    encoder_name, encoder_backend = _resolve_encoder(getattr(self, "_attempt_options", None))
    payload = {
      "event": "ffmpeg.attempts",
      "result": result,
      "encoder_name": encoder_name,
      "encoder_backend": encoder_backend,
      "attempts": [
        {
          "tier": r.tier,
          "failure_class": r.failure_class.value if r.failure_class else None,
          "duration_ms": r.duration_ms,
        }
        for r in records
      ],
    }
    if getattr(self, "_subtitle_drop", False) is True:
      payload["subtitle_drop"] = True
    if getattr(self, "_copy_fallback_active", False):
      # The output-larger-than-input copy run: a failure here keeps the
      # re-encode, so the worker must not attribute it to the job.
      payload["copy_fallback"] = True
    self.log.info(json.dumps(payload, sort_keys=True))
    child_events.emit(child_events.FFMPEG_ATTEMPTS, payload)

  def _write_ffmpeg_stderr_sidecar(self, e):
    """Persist the full ffmpeg stderr from a failed convert to a sidecar file.

    Per-line log records are truncated at the built-in width cap (default
    1024 chars), which is fine for streaming progress lines but loses the
    multi-KB stderr that ffmpeg emits on a hard failure (full encoder
    config, the offending option, the parse error). This helper writes
    the complete ``cmd`` + ``output`` payload to a per-job sidecar so the
    operator has the full story without changing the line-length cap.

    The sidecar is a transient cross-process bridge: this MediaProcessor
    runs in a subprocess spawned by the daemon worker, and the worker
    cannot capture stderr that ffmpeg has already buffered into
    ``FFMpegConvertError``. After the subprocess exits the daemon worker
    finds the sidecar by job id (see
    ``ConversionWorker._ingest_ffmpeg_stderr_sidecars``), copies its
    contents into ``jobs.ffmpeg_stderr`` in the job database, and
    deletes the sidecar. The on-disk file is therefore short-lived;
    consumers should query the database (or
    ``GET /jobs/<id>/ffmpeg-stderr``) rather than scrape this directory.

    The path is fixed at ``<project_root>/logs/ffmpeg-stderr/`` (see
    ``FFMPEG_STDERR_DIR`` in ``resources.daemon.constants``). The previous
    implementation walked the logger handler chain looking for a
    ``RotatingFileHandler`` and silently returned ``None`` when one
    wasn't found — which is exactly the case under Docker, where the
    daemon log goes to stdout. That left operators with no way to fetch
    the full stderr on failure. The directory is created on demand.

    Returns the absolute sidecar path on success or ``None`` if the
    exception has no captured output.
    """
    if not getattr(e, "output", None):
      return None
    try:
      from resources.daemon.constants import FFMPEG_STDERR_DIR

      stderr_dir = FFMPEG_STDERR_DIR
      os.makedirs(stderr_dir, exist_ok=True)

      try:
        from resources.daemon.context import _job_id

        job_id = _job_id.get()
      except Exception:
        job_id = "-"

      ts = time.strftime("%Y%m%d-%H%M%S")
      sidecar = os.path.join(stderr_dir, "ffmpeg.job%s.%s.stderr.log" % (job_id, ts))
      with open(sidecar, "w", encoding="utf-8") as f:
        f.write("# ffmpeg cmd:\n")
        f.write(getattr(e, "cmd", "") or "")
        f.write("\n\n# ffmpeg stderr:\n")
        f.write(e.output)
        if not e.output.endswith("\n"):
          f.write("\n")
      self._last_stderr_sidecar = sidecar
      return sidecar
    except Exception:
      self.log.debug("Could not write ffmpeg stderr sidecar.", exc_info=True)
      return None

  def _emit_failure_diagnosis(self, e, options, sidecar_path):
    """Emit a single-line structured JSON diagnosis of an ffmpeg failure.

    This is the log record future readers (operators, AI assistants)
    should grep for when investigating a transcode crash. It carries the
    coarse failure class, a specific cause, a human-readable hypothesis
    about what likely went wrong, the stderr line that triggered the
    classification, and a snapshot of the video/audio params SMA-NG
    chose. With this in the log there is no need to ask "what does this
    error mean?" — the hypothesis IS the answer, machine-readable.

    Output schema (all keys stable; values may evolve):

    ``{"event": "ffmpeg.failure_diagnosis", "failure_class": ...,
    "cause": ..., "hypothesis": ..., "signal": "<stderr line>",
    "video": {...}, "audio_codecs": [...], "format": ...,
    "source": "<path>", "sidecar": "<path>"}``
    """
    try:
      import json as _json

      diagnosis = diagnose_ffmpeg_failure(getattr(e, "output", ""))
      video_settings = (options or {}).get("video") or {}
      audio_settings = (options or {}).get("audio") or []
      source = (options or {}).get("source") or []
      payload = {
        "event": "ffmpeg.failure_diagnosis",
        **diagnosis.as_log_dict(),
        "video": {
          "codec": video_settings.get("codec"),
          "pix_fmt": video_settings.get("pix_fmt"),
          "profile": video_settings.get("profile"),
          "bitrate": video_settings.get("bitrate"),
          "maxrate": video_settings.get("maxrate"),
          "bufsize": video_settings.get("bufsize"),
          "filter": video_settings.get("filter"),
          "level": video_settings.get("level"),
          "b_frames": video_settings.get("b_frames"),
          "ref_frames": video_settings.get("ref_frames"),
        },
        "audio_codecs": [a.get("codec") for a in audio_settings if isinstance(a, dict)],
        "format": (options or {}).get("format"),
        "source": source[0] if source else None,
        "sidecar": sidecar_path,
      }
      self.log.error(_json.dumps(payload, default=str))
    except Exception:
      self.log.debug("Could not emit ffmpeg failure diagnosis.", exc_info=True)

  # Generate copy/paste friendly FFMPEG command
  def printableFFMPEGCommand(self, cmds):
    """Format an FFmpeg command list as a copy/paste-safe shell string.

    Uses ``shlex.quote`` so any argv element containing whitespace,
    quotes, or shell metacharacters round-trips through a shell
    correctly. Crucially, metadata values like ``title=FHD HDR`` are
    wrapped as ``'title=FHD HDR'`` so the printed command matches the
    actual subprocess argv (the conversion itself uses ``shell=False``
    Popen and is unaffected).
    """
    return " ".join(shlex.quote(str(item)) for item in cmds)

  # Encode a new file based on selected options, built in naming conflict resolution
  def convert(self, options, preopts, postopts, reportProgress=False, progressOutput=None, info=None, tagdata=None):
    """
    Run the FFmpeg conversion and return the output and input file paths.

    Resolves naming conflicts between input and output (renaming the input to
    a .original suffix or numbering the output), runs FFmpeg with optional
    progress reporting via displayProgressBar or a custom progressOutput
    callback, applies permissions to the output, and renames any temp
    extension to the final extension. Returns a tuple of (outputfile,
    inputfile), or (None, inputfile) on failure.

    *tagdata*, when given, lets a file already at the final name that is a
    provably earlier SMA-NG output of the same episode/movie
    (``_earlier_sma_output_verdict``) be replaced instead of numbered, so a
    re-grab leaves one file instead of a growing ``name.N.mp4`` trail.
    """
    self.log.info("Starting conversion.")
    inputfile = options["source"][0]
    input_dir, filename, input_extension = self.parseFile(inputfile)
    originalinputfile = inputfile
    outputfile, _output_dir = self.getOutputFile(input_dir, filename, input_extension, self.settings.temp_extension)
    finaloutputfile, _ = self.getOutputFile(input_dir, filename, input_extension)

    if outputfile is None or finaloutputfile is None:
      self.log.error("Unable to create output directory, aborting conversion.")
      return None, inputfile

    self.log.debug("Final output file: %s." % finaloutputfile)

    if len(options["audio"]) == 0:
      self.log.error("Conversion has no audio streams, aborting")
      return None, inputfile

    # Check if input file and the final output file are the same and preferentially rename files (input first, then output if that fails)
    if os.path.abspath(inputfile) == os.path.abspath(finaloutputfile):
      self.log.debug("Inputfile and final outputfile are the same, trying to rename inputfile first.")
      try:
        og = inputfile + ".original"
        i = 2
        while os.path.isfile(og):
          og = "%s.%d.original" % (inputfile, i)
          i += 1
        os.rename(inputfile, og)
        if self.settings.burn_subtitles:
          try:
            if self.raw(os.path.abspath(inputfile)) in (options["video"].get("filter") or ""):
              self.log.debug("Renaming inputfile in burnsubtitles filter if its present [burn-subtitles].")
              options["video"]["filter"] = options["video"]["filter"].replace(self.raw(os.path.abspath(inputfile)), self.raw(os.path.abspath(og)))
          except Exception:
            self.log.exception("Error trying to rename filter [burn-subtitles].")
        inputfile = og
        options["source"][0] = og
        self.log.debug("Renamed original file to %s." % inputfile)

      except Exception:
        i = 2
        while finaloutputfile and os.path.isfile(finaloutputfile):
          outputfile, _output_dir = self.getOutputFile(input_dir, filename, input_extension, self.settings.temp_extension, number=i)
          finaloutputfile, _ = self.getOutputFile(input_dir, filename, input_extension, number=i)
          i += 1
        self.log.debug("Unable to rename inputfile. Alternatively renaming output file to %s." % outputfile)

    if outputfile is None or finaloutputfile is None:
      self.log.error("Unable to determine output file path, aborting conversion.")
      return None, inputfile

    # A leftover temp-extension file is our own partial output from an
    # interrupted run: clear it when delete is enabled. A file already at the
    # FINAL name is never removed or overwritten — it may be an unrelated
    # file — so the new output is numbered instead (name.2.mp4) — unless it is
    # provably an earlier SMA-NG output of the same title, in which case it is
    # replaced below so a re-grab leaves one file.
    if self.settings.temp_extension and outputfile != finaloutputfile and os.path.isfile(outputfile) and self.settings.delete:
      self.log.debug("Removing leftover temporary output %s [temp_extension]." % outputfile)
      self.removeFile(outputfile)

    if self.settings.delete and finaloutputfile and os.path.isfile(finaloutputfile):
      replace, reason = self._earlier_sma_output_verdict(finaloutputfile, tagdata)
      if replace:
        if self._recycle_to_bin(finaloutputfile):
          self.log.info("%s is an earlier SMA-NG output of the same title; replacing it [output-replace-stale]." % finaloutputfile)
          self.removeFile(finaloutputfile)
        else:
          self.log.warning("Not replacing earlier SMA-NG output %s: recycle bin copy failed." % finaloutputfile)
      else:
        self.log.debug("Not replacing existing %s: %s [output-collision-reason]." % (finaloutputfile, reason))

    # Final sweep to make sure neither the working nor the final output path
    # exists, numbering as the final solution
    i = 2
    original_final = finaloutputfile
    while outputfile and finaloutputfile and (os.path.isfile(outputfile) or os.path.isfile(finaloutputfile)):
      outputfile, _output_dir = self.getOutputFile(input_dir, filename, input_extension, self.settings.temp_extension, number=i)
      finaloutputfile, _ = self.getOutputFile(input_dir, filename, input_extension, number=i)
      i += 1
    if finaloutputfile != original_final:
      self.log.warning("Output path %s already exists; writing the new output to %s instead of replacing it [output-collision]." % (original_final, finaloutputfile))

    if outputfile is None or finaloutputfile is None:
      self.log.error("Unable to determine output file path, aborting conversion.")
      return None, inputfile

    # Seed with the probe isValidSource already made (the file is only renamed, never changed)
    _probe_cache = {inputfile: info} if info else {}

    def _run_convert(_preopts, _options=None):
      """Drive the convert generator end-to-end. Returns True on success,
      raises FFMpegConvertError on failure (for retry consideration).

      ``_options`` is threaded through so the hw_alt tier can pass a
      deep-copied options dict without mutating the outer ``options``.
      Defaults to the closed-over ``options`` for backwards compatibility.
      """
      _opts = _options if _options is not None else options
      # Probe the source once; later ladder tiers reuse it. A failed probe (None) is passed on so
      # convert() probes (and reports) it itself.
      _src = _opts["source"][0] if _opts.get("source") else None
      if _src is not None and _src not in _probe_cache:
        _probe_cache[_src] = self.converter.probe(_src, posters_as_video=False)
      conv = self.converter.convert(
        outputfile,
        _opts,
        timeout=0,
        preopts=_preopts,
        postopts=postopts,
        strip_metadata=self.settings.strip_metadata and not _opts.get("_keep_metadata"),
        info=_probe_cache.get(_src),
      )
      _, _cmds = next(conv)
      self.log.info("FFmpeg command:")
      self.log.info("======================")
      self.log.info(self.printableFFMPEGCommand(_cmds))
      self.log.info("======================")
      _timecode = 0
      _debug: str = ""
      for _timecode, _raw_debug in conv:
        _debug = _raw_debug if isinstance(_raw_debug, str) else " ".join(str(x) for x in _raw_debug)
        if reportProgress:
          if progressOutput:
            progressOutput(_timecode, _debug)
          else:
            self.displayProgressBar(_timecode, _debug)
      if reportProgress:
        if progressOutput:
          progressOutput(100, _debug)
        else:
          self.displayProgressBar(100, newline=True)
      self.log.info("%s created." % outputfile)
      self.setPermissions(outputfile)

    def _restore_after_failure(failed_output):
      """Remove the partial output and put the input back under its original name."""
      if failed_output is not None and os.path.isfile(failed_output):
        self.removeFile(failed_output)
        self.log.error("%s deleted." % failed_output)
      if inputfile == originalinputfile:
        return None, originalinputfile
      try:
        os.rename(inputfile, originalinputfile)
        return None, originalinputfile
      except KeyboardInterrupt:
        raise
      except Exception:
        self.log.exception("Error restoring original inputfile after a failed conversion.")
        return None, inputfile

    self._subtitle_drop = False
    # The ladder rewrites options/preopts in place (full_sw swaps the codec and strips hw flags), so keep
    # pristine copies for the one subtitle-drop retry.
    pristine_options = copy.deepcopy(options)
    pristine_preopts = list(preopts or [])
    try:
      try:
        self._attempt_ladder(preopts, options, outputfile, _run_convert)
      except FFMpegConvertError as first_err:
        # Known text subtitle codecs are no longer test-converted up front, so a corrupt
        # subtitle stream only surfaces here. Drop the embedded subtitles and retry once
        # rather than failing the whole job [subtitle-drop-retry].
        if not self._is_subtitle_failure(first_err, pristine_options, outputfile):
          raise
        self.log.warning("Conversion failed on a subtitle stream; retrying once without embedded subtitles [subtitle-drop-retry]. Error: %s" % " ".join(str(first_err)[:300].split()))
        options.clear()
        options.update(pristine_options)
        options["subtitle"] = []
        self._subtitle_drop = True
        if os.path.isfile(outputfile):
          self.removeFile(outputfile)
        self._attempt_ladder(list(pristine_preopts), options, outputfile, _run_convert)
    except FFMpegConvertError as e:
      sidecar_path = self._write_ffmpeg_stderr_sidecar(e)
      self.log.error("Error converting file, FFMPEG error (pid=%s, msg=%s). Full cmd + stderr in sidecar: %s" % (getattr(e, "pid", "?"), getattr(e, "message", "?"), sidecar_path or "<unavailable>"))
      self._emit_failure_diagnosis(e, options, sidecar_path)
      return _restore_after_failure(outputfile)
    except (KeyboardInterrupt, TerminatedBySignal) as e:
      # Interrupted (daemon shutdown SIGTERM or Ctrl-C): keep what stderr ffmpeg
      # produced, drop the partial output and restore the input so a retry
      # starts clean, then keep unwinding.
      self._write_ffmpeg_stderr_sidecar(e)
      self.log.warning("Conversion interrupted by %s; removed partial output and restored the input" % type(e).__name__)
      _restore_after_failure(outputfile)
      raise
    except Exception:
      self.log.exception("Unexpected exception during conversion.")
      return _restore_after_failure(outputfile)

    # Check if the finaloutputfile differs from the outputfile. This can happen during above renaming or from temporary extension option
    if outputfile != finaloutputfile and outputfile is not None and finaloutputfile is not None:
      self.log.debug("Outputfile and finaloutputfile are different attempting to rename to final extension [temp_extension].")
      if os.path.exists(finaloutputfile):
        # Something appeared at the final name during the encode; never
        # clobber it (os.rename would silently replace it on POSIX).
        i = 2
        candidate = finaloutputfile
        while candidate and os.path.exists(candidate):
          candidate, _ = self.getOutputFile(input_dir, filename, input_extension, number=i)
          i += 1
        candidate = candidate or outputfile
        self.log.warning("Output path %s appeared during conversion; renaming the new output to %s instead [output-collision]." % (finaloutputfile, candidate))
        finaloutputfile = candidate
      try:
        os.rename(outputfile, finaloutputfile)
      except KeyboardInterrupt:
        raise
      except Exception:
        self.log.exception("Unable to rename output file to its final destination file extension [temp_extension].")
        finaloutputfile = outputfile

    return finaloutputfile, inputfile

  # Generate progress bar
  def displayProgressBar(self, complete, debug="", width=20, newline=False):
    """
    Print a text progress bar to stdout showing conversion progress.

    Renders a bar of the given width, the completion percentage, and
    optionally the current FFmpeg debug line when detailedprogress is
    enabled. Writes a newline at the end when newline is True. Falls back
    to printing the completion value if an exception occurs.

    Silently skips output when stdout is not connected to a TTY (e.g.
    when invoked as a daemon subprocess) to prevent progress-bar escape
    sequences from polluting log files. In non-TTY mode, emits the raw
    FFmpeg progress/debug line instead so daemon log consumers can still
    detect and forward periodic transcode progress updates.
    """
    if not sys.stdout.isatty():
      if debug:
        if child_events.enabled():
          # Daemon child: send the numbers over the event channel instead of the raw stats line.
          child_events.emit(child_events.PROGRESS, child_events.progress_payload(debug))
        else:
          print(debug.strip(), flush=True)
      return
    try:
      divider = 100 / width

      if complete > 100:
        complete = 100

      sys.stdout.write("\r")
      sys.stdout.write("[{0}] {1}% ".format("#" * int(round(complete / divider)) + " " * int(round(width - (complete / divider))), complete))
      if debug and self.settings.detailedprogress:
        if complete == 100:
          sys.stdout.write("%s" % debug.strip())
        else:
          sys.stdout.write(" %s" % debug.strip())
      if newline:
        sys.stdout.write("\n")
      sys.stdout.flush()
    except KeyboardInterrupt:
      raise
    except Exception:
      print(complete)

  # Break apart a file path into the directory, filename, and extension
  def parseFile(self, path):
    """
    Split a file path into its directory, base filename, and lowercase extension.

    Returns a tuple of (directory, filename_without_extension, extension)
    where the extension has no leading dot and is lowercased.
    """
    path = os.path.abspath(path)
    input_dir, filename = os.path.split(path)
    filename, input_extension = os.path.splitext(filename)
    input_extension = input_extension[1:]
    return input_dir, filename, input_extension.lower()

  # Process a file with QTFastStart, removing the original file
  def QTFS(self, inputfile):
    """
    Run qtfaststart to relocate the moov atom to the start of the file.

    Writes output to a temporary file then replaces the original. Skips
    processing for MKV output or when relocate_moov is disabled. Does
    nothing and returns the inputfile path unchanged if the file does not
    exist or qtfaststart raises a FastStartException.
    """
    TEMP_EXT = ".QTFS"
    # Relocate MOOV atom to the very beginning. Can double the time it takes to convert a file but makes streaming faster
    if os.path.isfile(inputfile) and self.settings.relocate_moov and self.settings.output_format not in ["mkv"]:
      from qtfaststart import exceptions, processor

      self.log.info("Relocating MOOV atom to start of file.")

      outputfile = inputfile + TEMP_EXT

      # Clear out the temp file if it exists
      if os.path.exists(outputfile):
        self.removeFile(outputfile, 0, 0)

      try:
        processor.process(inputfile, outputfile)
        self.setPermissions(outputfile)

        # Cleanup
        if self.removeFile(inputfile, replacement=outputfile):
          return inputfile
        else:
          self.log.error("Error cleaning up QTFS temp files.")
          return False
      except exceptions.FastStartException:
        self.log.debug("QT FastStart did not run - perhaps moov atom was at the start already or file is in the wrong format.")
        self._remove_qtfs_partial(outputfile)
        return inputfile
      except KeyboardInterrupt:
        self._remove_qtfs_partial(outputfile)
        raise
      except Exception as e:
        # Faststart is an optimisation; the converted file is already good.
        # Never let an IO error here fail the job or leave *.QTFS behind.
        self.log.warning("QT FastStart failed (%s: %s); keeping the converted file without moov relocation [relocate-moov]." % (type(e).__name__, e))
        self._remove_qtfs_partial(outputfile)
        return inputfile
    return inputfile

  def _remove_qtfs_partial(self, path):
    """Best-effort removal of a partial ``*.QTFS`` faststart temp file."""
    try:
      if os.path.isfile(path):
        os.remove(path)
    except OSError:
      self.log.debug("Unable to remove QTFS temp file %s." % path)

  @staticmethod
  def _number_on_collision(src, dst):
    """Return *dst*, or ``name.N.ext`` (N = 2, 3, ...) when *dst* already exists.

    An existing destination is never overwritten. When *dst* is the same file
    as *src* it is returned unchanged (nothing to replicate).
    """
    if not os.path.lexists(dst) or os.path.abspath(dst) == os.path.abspath(src):
      return dst
    base, ext = os.path.splitext(dst)
    return MediaProcessor._first_free_numbered_path(base, ext)

  # Makes additional copies of the input file in each directory specified in the copy_to option
  def replicate(self, inputfile, relativePath=None):
    """
    Copy the output file to copy-to directories and/or move it to the move-to directory.

    When copy-to is configured, atomically copies inputfile to each
    destination and appends those paths to the returned list. When move-to is
    configured, atomically moves inputfile to the destination and updates the
    first entry in the returned list. Returns a list of all resulting file
    paths, with the primary path at index 0.
    """
    files = [inputfile]

    if self.settings.copyto:
      self.log.debug("Copyto option is enabled.")
      for d in self.settings.copyto:
        if relativePath:
          d = os.path.join(d, relativePath)
        if not os.path.exists(d):
          os.makedirs(d)
        dst_path = self._number_on_collision(inputfile, os.path.join(d, os.path.split(inputfile)[1]))
        try:
          self._atomic_copy(inputfile, dst_path)
          self.log.info("%s copied to %s." % (inputfile, d))
          files.append(dst_path)
        except KeyboardInterrupt:
          raise
        except Exception:
          self.log.exception("First attempt to copy the file has failed.")
          try:
            self._atomic_copy(inputfile, dst_path)
            self.log.info("%s copied to %s." % (inputfile, d))
            files.append(dst_path)
          except KeyboardInterrupt:
            raise
          except Exception:
            self.log.exception("Unable to create additional copy of file in %s." % (d))

    if self.settings.moveto:
      self.log.debug("Moveto option is enabled.")
      moveto = os.path.join(self.settings.moveto, relativePath) if relativePath else self.settings.moveto
      if not os.path.exists(moveto):
        os.makedirs(moveto)
      moveto_path = self._number_on_collision(inputfile, os.path.join(moveto, os.path.basename(inputfile)))
      try:
        self._atomic_move(inputfile, moveto_path)
        self.log.info("%s moved to %s." % (inputfile, moveto))
        files[0] = moveto_path
      except KeyboardInterrupt:
        raise
      except Exception:
        self.log.exception("First attempt to move the file has failed.")
        try:
          self._atomic_move(inputfile, moveto_path)
          self.log.info("%s moved to %s." % (inputfile, moveto))
          files[0] = moveto_path
        except KeyboardInterrupt:
          raise
        except Exception:
          self.log.exception("Unable to move %s to %s" % (inputfile, moveto))
    for filename in files:
      self.log.debug("Final output file: %s." % filename)
    return files

  def outputDirHasFreeSpace(self, inputfile):
    """
    Check whether output_dir has enough free space to hold the converted file.

    Compares the available space on output_dir against the input file size
    multiplied by output_dir_ratio. Returns True when the check passes, when
    output_dir or output_dir_ratio is not configured, or when the check
    cannot be performed.
    """
    if self.settings.output_dir and self.settings.output_dir_ratio:
      try:
        needed = os.path.getsize(inputfile) * self.settings.output_dir_ratio
        usage = shutil.disk_usage(self.settings.output_dir)
        enough = usage.free > needed
        if not enough:
          self.log.info("Output-directory does not have enough free space (%s needed) [output-directory-space-ratio]." % needed)
        return enough
      except Exception:
        self.log.exception("Unable to check free space on output directory %s [output-directory-space-ratio]." % self.settings.output_dir)
    return True

  # Robust file removal function, with options to retry in the event the file is in use, and replace a deleted file
  def removeFile(self, filename, retries=2, delay=10, replacement=None):
    """
    Remove a file with retry logic, optionally replacing it with another file.

    Attempts to delete filename up to retries + 1 times, sleeping delay
    seconds between attempts. When replacement is provided, renames the
    replacement to filename after deletion. Returns True if the file no
    longer exists after the attempts, False if it still exists.
    """
    for _ in range(retries + 1):
      try:
        # Make sure file isn't read-only
        os.chmod(filename, int("0777", 8))
      except Exception:
        self.log.debug("Unable to set file permissions before deletion. This is not always required.")
      try:
        if os.path.exists(filename):
          os.remove(filename)
        # Replaces the newly deleted file with another by renaming (replacing an original with a newly created file)
        if replacement:
          os.rename(replacement, filename)
          filename = replacement
        break
      except KeyboardInterrupt:
        raise
      except Exception:
        self.log.exception("Unable to remove or replace file %s." % filename)
        if delay > 0:
          self.log.debug("Delaying for %s seconds before retrying." % delay)
          time.sleep(delay)
    return False if os.path.isfile(filename) else True

  # Formatter needed for burn subtitle filter syntax
  def raw(self, text):
    """
    Escape special characters in a path string for use in FFmpeg subtitle filter syntax.

    Replaces backslashes with double-backslashes and colons with escaped
    colons so the path can be safely embedded in a subtitles= filter value.
    """
    escape_dict = {"\\": r"\\", ":": "\\:"}
    output = ""
    for char in text:
      try:
        output += escape_dict[char]
      except KeyError:
        output += char
    return output
