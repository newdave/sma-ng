"""Pydantic v2 schema for sma-ng.yml.

Single source of truth for the four-bucket config layout:
``daemon`` / ``base`` / ``profiles`` / ``services``. The legacy flat layout
(top-level ``converter:``, ``video:`` etc.) is rejected by ConfigLoader,
not by this schema.

Field names are snake_case Python identifiers; YAML aliases are kebab-case
via ``alias_generator``. Both forms are accepted on input
(``populate_by_name=True``); ``model_dump(by_alias=True)`` emits kebab-case
for the sample generator.

Unknown keys are allowed (``extra="allow"``) and surfaced as warnings by
ConfigLoader after validation — see brainstorming/2026-04-26-config-restructure.md
"warn-and-continue on unknown keys" decision.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from enum import Enum
from typing import Annotated, Any
from urllib.parse import urlparse

from pydantic import AliasChoices, BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from converter.avcodecs import QSV_ONLY_HW_FLAGS, VAAPI_ONLY_HW_FLAGS

_log = logging.getLogger(__name__)


def _flatten_codec_parameters(value: Any) -> Any:
  """Accept a YAML list of flag fragments and collapse it to one string.

  Operators frequently want to author ``codec-parameters`` as a list so each
  flag (or flag pair) sits on its own line for readability, e.g.::

      codec-parameters:
        - -low_power 0
        - -async_depth 4
        - -adaptive_i 1
        - -adaptive_b 1

  is equivalent to ``"-low_power 0 -async_depth 4 -adaptive_i 1 -adaptive_b 1"``.
  Strings still parse identically so existing configs are unchanged. ``None``
  and empty entries are dropped; surrounding whitespace on each entry is
  trimmed.

  The internal representation stays as a single ``str`` because the runtime
  reads ``settings.codec_params`` and splits on whitespace anyway.
  """
  if isinstance(value, list):
    return " ".join(str(item).strip() for item in value if item is not None and str(item).strip())
  return value


CodecParameters = Annotated[str, BeforeValidator(_flatten_codec_parameters)]


class FallbackPolicy(str, Enum):
  """Policy for the QSV/HW → SW fallback ladder in MediaProcessor.

  Values are stable strings consumed by /health metrics and ops dashboards;
  do not rename existing entries.

  The full 4-tier ``aggressive`` ladder is
  ``hw → hw_alt → sw_decode → full_sw``. The ``hw_alt`` tier swaps a
  failing QSV encoder for the same-vendor VAAPI encoder while preserving
  the (working) QSV decoder via a zero-copy hwmap bridge.

  - AGGRESSIVE: try hw → hw_alt → sw_decode → full_sw (legacy default
    behaviour selected by the deprecated ``software-fallback: true``).
  - SW_DECODE_ONLY: try hw → hw_alt → sw_decode; never swap encoder to
    software.
  - HW_ALT: try hw → hw_alt only; stop before any software encode.
  - HW_ONLY: surface hw failures immediately; no retries. Equivalent to
    the deprecated ``software-fallback: false``.
  """

  AGGRESSIVE = "aggressive"
  SW_DECODE_ONLY = "sw_decode_only"
  HW_ALT = "hw_alt"
  HW_ONLY = "hw_only"


def _to_kebab(name: str) -> str:
  return name.replace("_", "-")


class _Base(BaseModel):
  model_config = ConfigDict(
    extra="allow",
    populate_by_name=True,
    alias_generator=_to_kebab,
  )


# ---------------------------------------------------------------------------
# Converter / video / hdr / analyzer / naming / metadata / permissions
# ---------------------------------------------------------------------------


class ConverterSettings(_Base):
  ffmpeg: str = "ffmpeg"
  ffprobe: str = "ffprobe"
  threads: int = 0
  hwaccels: list[str] = Field(default_factory=list)
  hwaccel_decoders: list[str] = Field(default_factory=list)
  hwdevices: dict[str, str] = Field(default_factory=dict)
  hwaccel_output_format: dict[str, str] = Field(default_factory=dict)
  output_directory: str = ""
  output_directory_space_ratio: float = 0.0
  output_format: str = "mp4"
  output_extension: str = "mp4"
  temp_extension: str = ""
  minimum_size: int = 0
  ignored_extensions: list[str] = Field(default_factory=lambda: ["nfo", "ds_store"])
  copy_to: list[str] = Field(default_factory=list)
  move_to: str = ""
  delete_original: bool = True
  recycle_bin: str = ""
  process_same_extensions: bool = False
  bypass_if_copying_all: bool = False
  force_convert: bool = False
  force_reencode: bool = False
  post_process: bool = False
  wait_post_process: bool = False
  detailed_progress: bool = False
  # Fallback ladder policy for hardware-accelerated conversions. Four
  # tiers exist in MediaProcessor: hw → hw_alt → sw_decode → full_sw.
  # The hw_alt tier swaps a failing QSV encoder for the same-vendor
  # VAAPI encoder (preserving the QSV decoder via a zero-copy hwmap
  # bridge) and only fires when the source pipeline is QSV-encoded.
  # The policy selects how far the ladder is allowed to descend on failure:
  #   - hw_only        — surface hw failures immediately (recommended on
  #                      production nodes where a /dev/dri or QSV runtime
  #                      problem should fail loudly, not get masked by a
  #                      silent CPU encode);
  #   - hw_alt         — try hw, then hw_alt; stop before any SW encode;
  #   - sw_decode_only — try hw, hw_alt, then sw decode; never swap the
  #                      encoder to software;
  #   - aggressive     — full legacy ladder (hw → hw_alt → sw_decode →
  #                      full_sw); legacy `software-fallback: true` maps
  #                      here so operators upgrading from the boolean see
  #                      the same recovery envelope plus the new hw_alt
  #                      stop on the way down.
  # Default mirrors the prior `software-fallback: true` semantics so
  # operators upgrading from the boolean see no behaviour change.
  fallback_policy: FallbackPolicy = FallbackPolicy.AGGRESSIVE
  # Deprecated alias: legacy `software-fallback: bool` is migrated to
  # `fallback-policy` by the model validator below. Removed in a future
  # minor release.
  software_fallback: bool | None = Field(default=None, exclude=True)
  preopts: list[str] = Field(default_factory=list)
  postopts: list[str] = Field(default_factory=list)
  regex_directory_replace: str = r"[^\w\-_\. ]"

  @field_validator("preopts", "postopts", mode="before")
  @classmethod
  def _stringify_numeric_opts(cls, value: Any) -> Any:
    """Accept unquoted YAML numbers such as ``postopts: [-vsync, 0]``.

    FFmpeg arguments are strings; YAML parses a bare ``0`` or ``1.5`` as a
    number. Booleans and other types are left for normal validation."""
    if isinstance(value, (list, tuple)):
      return [str(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for v in value]
    return value

  @model_validator(mode="before")
  @classmethod
  def _migrate_software_fallback(cls, data):
    """Map the deprecated boolean ``software-fallback`` onto ``fallback-policy``.

    Skipped when ``fallback-policy`` is already provided (new key wins).
    Sets a sentinel ``_software_fallback_deprecated`` so ReadSettings can
    emit a single load-time deprecation warning.
    """
    if not isinstance(data, dict):
      return data
    # Accept both YAML kebab-case and Python snake_case input keys.
    has_new = "fallback-policy" in data or "fallback_policy" in data
    legacy_key = None
    for k in ("software-fallback", "software_fallback"):
      if k in data:
        legacy_key = k
        break
    if has_new or legacy_key is None:
      return data
    legacy_value = data.pop(legacy_key)
    if legacy_value is None:
      return data
    data["fallback-policy"] = FallbackPolicy.AGGRESSIVE.value if bool(legacy_value) else FallbackPolicy.HW_ONLY.value
    data["_software_fallback_deprecated"] = True
    return data


class PermissionSettings(_Base):
  # `mode` is accepted as an alias for `chmod` — Linux/Unix users
  # naturally reach for "mode" when describing file-permission bits.
  # Bare integers in YAML (`mode: 777`, `chmod: 664`) are interpreted as
  # the user's typed *octal digits*, matching how operators talk about
  # POSIX file modes — never as decimal-encoded mode bits.
  chmod: str = Field(default="0664", validation_alias=AliasChoices("chmod", "mode"))
  uid: int = -1
  gid: int = -1

  @model_validator(mode="before")
  @classmethod
  def _stringify_chmod(cls, data):
    if not isinstance(data, dict):
      return data
    if "mode" in data and "chmod" not in data:
      data["chmod"] = data.pop("mode")
    v = data.get("chmod")
    if isinstance(v, int):
      # Treat the int as the operator's typed octal digits: `777` → "0777",
      # `664` → "0664". Reject anything that isn't a valid 3-or-4-digit
      # octal mode so silent typos like `mode: 999` don't slip through.
      s = str(v)
      if v < 0 or any(c not in "01234567" for c in s) or len(s) > 4:
        raise ValueError(f"chmod must be a 3-4 digit octal mode, got {v!r}")
      data["chmod"] = s.zfill(4) if len(s) == 4 else "0" + s.zfill(3)
    elif isinstance(v, str) and not re.fullmatch(r"[0-7]{3,4}", v.strip()):
      # Soft failure: keep the config loadable and fall back to the default.
      _log.warning("permissions.chmod %r is not a 3-4 digit octal mode; defaulting to 0664", v)
      data["chmod"] = "0664"
    return data


class MetadataSettings(_Base):
  relocate_moov: bool = True
  full_path_guess: bool = True
  tag: bool = True
  tag_language: str = "eng"
  sanitize_disposition: str = ""
  strip_metadata: bool = False
  keep_titles: bool = False


# Encoder-specific flag sets live in converter.avcodecs (single source of truth).
_QSV_ONLY_FLAG_TOKENS = QSV_ONLY_HW_FLAGS
_VAAPI_ONLY_FLAG_TOKENS = VAAPI_ONLY_HW_FLAGS


def _migrate_encoder_flags(data: Any) -> Any:
  """Lift QSV/VAAPI-specific tokens out of a legacy ``codec-parameters``
  string into typed ``qsv:`` / ``vaapi:`` subblocks.

  Shared between ``VideoSettings`` and ``HDRSettings`` model validators.
  See VideoSettings._migrate_legacy_encoder_flags for the operator-facing
  rationale.
  """
  if not isinstance(data, dict):
    return data
  raw = data.get("codec-parameters")
  if raw is None:
    raw = data.get("codec_parameters")
  # Accept list-form input — operators frequently write codec-parameters
  # as a YAML list (one flag-pair per line) for readability. Flatten to
  # a single string before scanning.
  if isinstance(raw, list):
    raw = " ".join(str(item).strip() for item in raw if item is not None and str(item).strip())
  if not isinstance(raw, str) or not raw.strip():
    return data

  tokens = raw.split()
  qsv_lifted: list[str] = []
  vaapi_lifted: list[str] = []
  keep: list[str] = []
  i = 0
  while i < len(tokens):
    tok = tokens[i]
    consumes_value = i + 1 < len(tokens) and not tokens[i + 1].startswith("-")
    if tok in _QSV_ONLY_FLAG_TOKENS:
      qsv_lifted.append(tok)
      if consumes_value:
        qsv_lifted.append(tokens[i + 1])
        i += 2
        continue
      i += 1
      continue
    if tok in _VAAPI_ONLY_FLAG_TOKENS:
      vaapi_lifted.append(tok)
      if consumes_value:
        vaapi_lifted.append(tokens[i + 1])
        i += 2
        continue
      i += 1
      continue
    keep.append(tok)
    if consumes_value:
      keep.append(tokens[i + 1])
      i += 2
      continue
    i += 1

  if qsv_lifted:
    qsv_block = data.setdefault("qsv", {})
    if isinstance(qsv_block, dict):
      existing = qsv_block.get("codec-parameters") or qsv_block.get("codec_parameters") or ""
      if isinstance(existing, list):
        existing = " ".join(str(x) for x in existing)
      combined = (str(existing).strip() + " " + " ".join(qsv_lifted)).strip()
      qsv_block["codec-parameters"] = combined
  if vaapi_lifted:
    vaapi_block = data.setdefault("vaapi", {})
    if isinstance(vaapi_block, dict):
      existing = vaapi_block.get("codec-parameters") or vaapi_block.get("codec_parameters") or ""
      if isinstance(existing, list):
        existing = " ".join(str(x) for x in existing)
      combined = (str(existing).strip() + " " + " ".join(vaapi_lifted)).strip()
      vaapi_block["codec-parameters"] = combined
  if qsv_lifted or vaapi_lifted:
    remaining = " ".join(keep).strip()
    if "codec-parameters" in data:
      data["codec-parameters"] = remaining
    else:
      data["codec_parameters"] = remaining
  return data


class QSVSettings(_Base):
  """Intel QSV encoder option overrides applied when the active encoder
  is ``hevc_qsv`` / ``h264_qsv`` / ``av1_qsv``.

  Every field is sentinel-defaulted; unset values inherit from the parent
  ``VideoSettings`` (for shared keys like ``preset`` / ``b_frames``) or
  are simply not emitted (for QSV-only flags like ``extbrc`` /
  ``rdo``).

  The runtime never reads from this block when the active encoder is
  NOT a QSV encoder — so a misconfigured ``video.qsv.low-power`` under
  ``gpu: vaapi`` is silently inert (no spurious ``-low_power`` on the
  hevc_vaapi command line).
  """

  # Shared with parent VideoSettings — these fields exist at both
  # levels; when set here, override the parent. Sentinel = inherit.
  preset: str = ""
  b_frames: int = -1
  ref_frames: int = -1
  global_quality: int = 0
  look_ahead_depth: int = 0
  extra_hw_frames: int = 0

  # Encoder flags. low_power / async_depth also exist on VAAPI (see
  # VAAPISettings); the rest are QSV-only. All optional; -1 / "" / negative
  # sentinels mean "don't emit".
  low_power: int = -1
  async_depth: int = 0
  extbrc: int = -1
  b_strategy: int = -1
  adaptive_i: int = -1
  adaptive_b: int = -1
  p_strategy: int = -1
  rdo: int = -1

  # Free-form QSV-only extras. Appended to the assembled flag list at
  # runtime when the active encoder is QSV. Anything in here is NOT
  # passed to non-QSV encoders (the safety guarantee).
  codec_parameters: CodecParameters = ""


class VAAPISettings(_Base):
  """VAAPI encoder option overrides applied when the active encoder is
  ``hevc_vaapi`` / ``h264_vaapi`` / ``av1_vaapi`` (the ``hw_alt`` tier).

  All fields are optional sentinels; unset values inherit from the parent
  ``VideoSettings`` or ``HDRSettings`` block at runtime overlay time
  (same sentinel-fallback shape as the HDR → video overlay).

  VAAPI's encoder accepts different flags from QSV. ``-global_quality``
  (QSV ICQ) maps to ``-rc_mode CQP -qp <N>`` on ``hevc_vaapi`` /
  ``h264_vaapi`` (``av1_vaapi`` takes ``-global_quality`` itself); use
  ``-rc_mode VBR -b:v <rate> -maxrate <max>`` for capped-VBR.

  The runtime never reads from this block when the active encoder is
  NOT a VAAPI encoder — so a misconfigured ``video.vaapi.rc-mode``
  under ``gpu: qsv`` is silently inert.
  """

  # Shared with parent VideoSettings — overrides when set.
  preset: str = ""
  b_frames: int = -1
  ref_frames: int = -1
  global_quality: int = 0
  max_level: float = 0.0
  look_ahead_depth: int = 0

  # VAAPI-only flags.
  rc_mode: str = ""
  compression_level: int = 0
  low_power: int = -1
  async_depth: int = 0

  # Free-form VAAPI-only extras.
  codec_parameters: CodecParameters = ""


# Hardware backend -> the FFmpeg encoder the daemon test-encodes at startup. The keys are the names
# a profile may require (``requires-gpu``); the daemon probes each backend a config mentions.
HWACCEL_ENCODERS = {
  "nvenc": "h264_nvenc",
  "qsv": "h264_qsv",
  "vaapi": "h264_vaapi",
  "vulkan": "h264_vulkan",
  "videotoolbox": "h264_videotoolbox",
}


class VideoSettings(_Base):
  gpu: str = ""
  codec: list[str] = Field(default_factory=lambda: ["h265"])
  max_bitrate: int = 0
  # Floor (kbps) applied to any computed video bitrate target when a stream
  # is being re-encoded. Prevents bitrate-ratio maths from compounding
  # quality loss on already-starved sources (e.g. a 450 kbps HEVC source
  # being re-encoded at 450k x 0.8 = 360k). 0 disables the floor. Has no
  # effect on streams that are copied, and no effect when the re-encode
  # uses quality-governed rate control (global-quality with no bitrate target).
  min_bitrate: int = 0
  bitrate_ratio: dict[str, float] = Field(default_factory=dict)
  crf_profiles: str = ""
  crf_profiles_hd: str = ""
  crf_profiles_uhd: str = ""
  preset: str = ""
  codec_parameters: CodecParameters = ""
  dynamic_parameters: bool = False
  max_width: int = 0
  # Highest output frame rate (fps). A faster source is re-encoded at the
  # standard rate of its own family that fits under the cap (25 -> 50 fps
  # halves to 25, 29.97/59.94 go to 23.976, 30/60 to 24); frames are dropped
  # evenly by ffmpeg -r. 0 = keep the source rate.
  max_fps: float = Field(default=0.0, ge=0.0)
  # Remove Dolby Vision (RPU, configuration record and profile 7 enhancement
  # layer) and keep the HDR10/HLG/SDR base layer, on copy and re-encode.
  # Profile 5 has no base layer and always keeps Dolby Vision.
  strip_dolby_vision: bool = False
  profile: list[str] = Field(default_factory=list)
  max_level: float = 0.0
  pix_fmt: list[str] = Field(default_factory=list)
  prioritize_source_pix_fmt: bool = True
  filter: str = ""
  force_filter: bool = False
  look_ahead_depth: int = 0
  global_quality: int = 0
  b_frames: int = -1
  ref_frames: int = -1
  # QSV `-extra_hw_frames` pool size (input/device scope). 0 = auto: derive
  # from look-ahead-depth + 4 with a floor of 20. Any positive value is
  # used verbatim, clamped to ffmpeg's QSV ceiling of 100. Only applied
  # when `gpu: qsv`. Profiles can override per path (profiles.<name>.video.extra-hw-frames).
  extra_hw_frames: int = 0
  # Nested per-encoder overlays. The runtime reads from the block
  # matching the active encoder (qsv: when codec resolves to a QSV
  # encoder, vaapi: when the hw_alt tier fires). The OTHER block is
  # silently ignored — operators can write QSV-only flags here without
  # them leaking to a VAAPI command line.
  qsv: QSVSettings = Field(default_factory=QSVSettings)
  vaapi: VAAPISettings = Field(default_factory=VAAPISettings)

  @model_validator(mode="before")
  @classmethod
  def _migrate_legacy_encoder_flags(cls, data: Any) -> Any:
    """Lift QSV/VAAPI-specific flags out of legacy ``codec-parameters``
    strings into the new typed ``qsv:`` / ``vaapi:`` subblocks.

    Older configs (and the upstream sma-ng.yml.sample) write the entire
    encoder flag set as a free-form string under ``codec-parameters``.
    The runtime can't safely pass that string to a non-matching encoder
    without rejecting half its flags. This validator runs at parse time
    and lifts known QSV-only tokens into ``qsv.codec-parameters`` and
    VAAPI-only tokens into ``vaapi.codec-parameters``, leaving the
    remainder under the parent ``codec-parameters`` as encoder-agnostic.

    See module-level ``_migrate_encoder_flags`` for the implementation.
    """
    return _migrate_encoder_flags(data)


class HDRSettings(_Base):
  codec: list[str] = Field(default_factory=list)
  pix_fmt: list[str] = Field(default_factory=list)
  space: list[str] = Field(default_factory=lambda: ["bt2020nc"])
  transfer: list[str] = Field(default_factory=lambda: ["smpte2084"])
  primaries: list[str] = Field(default_factory=lambda: ["bt2020"])
  preset: str = ""
  codec_parameters: CodecParameters = ""
  filter: str = ""
  force_filter: bool = False
  profile: list[str] = Field(default_factory=list)
  look_ahead_depth: int = 0
  global_quality: int = 0
  b_frames: int = -1
  ref_frames: int = -1
  # See VideoSettings.extra_hw_frames — same semantics for HDR encodes.
  extra_hw_frames: int = 0
  # HDR-specific override of video.max-bitrate. Set to a positive kbps value
  # to cap HDR sources independently of the SDR ceiling. Set to 0 to disable
  # the cap entirely for HDR sources (useful on the 4K profile so HDR remuxes
  # copy through instead of being re-encoded just because the source bitrate
  # exceeds the SDR target). Negative leaves the SDR cap in effect.
  max_bitrate: int = -1
  # HDR-specific per-encoder overlays. Same shape and semantics as
  # VideoSettings.qsv / VideoSettings.vaapi (see those classes).
  qsv: QSVSettings = Field(default_factory=QSVSettings)
  vaapi: VAAPISettings = Field(default_factory=VAAPISettings)

  @model_validator(mode="before")
  @classmethod
  def _migrate_legacy_encoder_flags(cls, data: Any) -> Any:
    """Mirror of VideoSettings._migrate_legacy_encoder_flags for HDR."""
    return _migrate_encoder_flags(data)


class AnalyzerSettings(_Base):
  enabled: bool = False
  backend: str = "openvino"
  device: str = "AUTO"
  model_dir: str = ""
  cache_dir: str = ""
  max_frames: int = 12
  target_width: int = 960
  allow_codec_reorder: bool = True
  allow_bitrate_adjustments: bool = True
  allow_preset_adjustments: bool = True
  allow_filter_adjustments: bool = True
  allow_force_reencode: bool = True


class NamingSettings(_Base):
  # Defaults match the Sonarr 'default' and Radarr 'plex-tmdb' TRaSH formats Recyclarr syncs to the arrs.
  enabled: bool = False
  tv_template: str = (
    "{Series CleanTitleWithoutYear} {(Series Year)} - S{season:00}E{episode:00} - {Episode CleanTitle:90}"
    " {[Custom Formats]}{[Quality Full]}{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}"
    "{[MediaInfo VideoDynamicRangeType]}{[Mediainfo VideoCodec]}{-Release Group}"
  )
  tv_airdate_template: str = (
    "{Series CleanTitleWithoutYear} {(Series Year)} - {Air-Date} - {Episode CleanTitle:90}"
    " {[Custom Formats]}{[Quality Full]}{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}"
    "{[MediaInfo VideoDynamicRangeType]}{[Mediainfo VideoCodec]}{-Release Group}"
  )
  movie_template: str = (
    "{Movie CleanTitle} {(Release Year)} {tmdb-{TmdbId}} - {edition-{Edition Tags}}"
    " {[MediaInfo 3D]}{[Custom Formats]}{[Quality Full]}{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}"
    "{[MediaInfo VideoDynamicRangeType]}{[Mediainfo VideoCodec]}{-Release Group}"
  )


# ---------------------------------------------------------------------------
# Audio (with nested sorting / universal / channel-filters)
# ---------------------------------------------------------------------------


class AudioSorting(_Base):
  sorting: list[str] = Field(default_factory=lambda: ["language", "d.comment", "map"])
  default_sorting: list[str] = Field(default_factory=lambda: ["d.comment", "map"])
  codecs: list[str] = Field(default_factory=list)


class UniversalAudio(_Base):
  enabled: bool = False
  codec: list[str] = Field(default_factory=lambda: ["aac"])
  channel_bitrate: int = 128
  variable_bitrate: int = 0
  first_stream_only: bool = False
  filter: str = ""
  profile: str = ""
  force_filter: bool = False


class AudioSettings(_Base):
  codec: list[str] = Field(default_factory=lambda: ["ac3"])
  languages: list[str] = Field(default_factory=list)
  default_language: str = ""
  include_original_language: bool = True
  first_stream_of_language: bool = False
  channel_bitrate: int = 128
  variable_bitrate: int = 0
  max_bitrate: int = 0
  max_channels: int = 0
  filter: str = ""
  profile: str = ""
  force_filter: bool = False
  sample_rates: list[int] = Field(default_factory=list)
  sample_format: str = ""
  atmos_force_copy: bool = False
  copy_original: bool = False
  aac_adtstoasc: bool = False
  ignored_dispositions: list[str] = Field(default_factory=list)
  force_default: bool = False
  unique_dispositions: bool = False
  stream_codec_combinations: list[Any] = Field(default_factory=list)
  sorting: AudioSorting = Field(default_factory=AudioSorting)
  universal: UniversalAudio = Field(default_factory=UniversalAudio)
  # Section-level on/off shortcut. ``universal-audio: false`` is a
  # convenience alias for ``universal.enabled: false`` — kept in the
  # schema because it's the form most operators reach for first.
  # When set, it overrides ``universal.enabled`` (see model_validator).
  universal_audio: bool | None = None
  channel_filters: dict[str, str] = Field(
    default_factory=lambda: {
      "6-2": "pan=stereo|FL=0.5*FC+0.707*FL+0.707*BL+0.5*LFE|FR=0.5*FC+0.707*FR+0.707*BR+0.5*LFE",
    }
  )

  @field_validator("channel_filters")
  @classmethod
  def _check_channel_filter_keys(cls, value: dict[str, str]) -> dict[str, str]:
    """Warn about keys that are not ``<in-channels>-<out-channels>``.

    Such keys are skipped at runtime; warn rather than reject so an
    otherwise working config keeps loading.
    """
    for key in value:
      if not re.fullmatch(r"\d+-\d+", str(key)):
        _log.warning("audio.channel-filters key %r is not of the form '<in>-<out>' (e.g. '6-2'); ignored", key)
    return value


# ---------------------------------------------------------------------------
# Subtitle (with nested sorting / cleanit / ffsubsync / subliminal)
# ---------------------------------------------------------------------------


class SubtitleSorting(_Base):
  sorting: list[str] = Field(default_factory=lambda: ["language", "d.forced.d", "d.default.d", "d.comment"])
  codecs: list[str] = Field(default_factory=list)
  burn_sorting: list[str] = Field(default_factory=lambda: ["d.forced.d", "d.default.d", "d.comment", "language"])


class CleanitSettings(_Base):
  enabled: bool = False
  config_path: str = ""
  tags: list[str] = Field(default_factory=list)


class FFSubsyncSettings(_Base):
  enabled: bool = False


class SubliminalAuth(_Base):
  opensubtitles: str = ""
  tvsubtitles: str = ""


class SubliminalSettings(_Base):
  download_subs: bool = False
  download_forced_subs: bool = False
  include_hearing_impaired_subs: bool = False
  providers: list[str] = Field(default_factory=list)
  auth: SubliminalAuth = Field(default_factory=SubliminalAuth)


class SubtitleSettings(_Base):
  codec: list[str] = Field(default_factory=lambda: ["mov_text"])
  codec_image_based: list[str] = Field(default_factory=list)
  languages: list[str] = Field(default_factory=list)
  default_language: str = ""
  force_default: bool = False
  include_original_language: bool = False
  first_stream_of_language: bool = False
  encoding: str = ""
  burn_subtitles: bool = False
  burn_dispositions: list[str] = Field(default_factory=list)
  embed_subs: bool = True
  embed_image_subs: bool = False
  embed_only_internal_subs: bool = False
  filename_dispositions: str = "forced"
  ignore_embedded_subs: bool = False
  ignored_dispositions: list[str] = Field(default_factory=list)
  unique_dispositions: bool = False
  attachment_codec: list[str] = Field(default_factory=list)
  remove_bitstream_subs: bool = False
  sorting: SubtitleSorting = Field(default_factory=SubtitleSorting)
  cleanit: CleanitSettings = Field(default_factory=CleanitSettings)
  ffsubsync: FFSubsyncSettings = Field(default_factory=FFSubsyncSettings)
  subliminal: SubliminalSettings = Field(default_factory=SubliminalSettings)


# ---------------------------------------------------------------------------
# BaseConfig + ProfileOverlay
# ---------------------------------------------------------------------------


class BaseConfig(_Base):
  converter: ConverterSettings = Field(default_factory=ConverterSettings)
  permissions: PermissionSettings = Field(default_factory=PermissionSettings)
  metadata: MetadataSettings = Field(default_factory=MetadataSettings)
  video: VideoSettings = Field(default_factory=VideoSettings)
  hdr: HDRSettings = Field(default_factory=HDRSettings)
  analyzer: AnalyzerSettings = Field(default_factory=AnalyzerSettings)
  naming: NamingSettings = Field(default_factory=NamingSettings)
  audio: AudioSettings = Field(default_factory=AudioSettings)
  subtitle: SubtitleSettings = Field(default_factory=SubtitleSettings)


class ProfileOverlay(_Base):
  """Mirror of BaseConfig with every section optional.

  Used as a shallow-per-section overlay on top of ``base`` (matches the
  existing _apply_profile semantic in readsettings.py:497-504).
  """

  converter: ConverterSettings | None = None
  permissions: PermissionSettings | None = None
  metadata: MetadataSettings | None = None
  video: VideoSettings | None = None
  hdr: HDRSettings | None = None
  analyzer: AnalyzerSettings | None = None
  naming: NamingSettings | None = None
  audio: AudioSettings | None = None
  subtitle: SubtitleSettings | None = None
  # Cluster-wide concurrency cap for this profile, counted across every
  # daemon node. None / <=0 means unlimited (default). Enforced at claim time by the daemon's
  # claim_next_job — a pending job whose profile is at-cap is skipped
  # until a running peer finishes. Intended for heavy profiles (e.g.
  # 4K HDR `hq`) where running multiple in parallel would saturate the
  # GPU encoder or the output filesystem.
  max_concurrent: int | None = None
  # Per-node concurrency cap for this profile: each node may run this many
  # jobs of the profile at once, counted only among the jobs running on
  # that node. None / <=0 means unlimited. Composes with ``max-concurrent``
  # (the cluster-wide cap) — the tighter wins.
  max_concurrent_per_node: int | None = None
  # Hardware this profile needs: one backend name (nvenc, qsv, vaapi, vulkan or videotoolbox). A node
  # takes the profile's jobs only when its startup check of that backend passed; unset means any node.
  # It is never inferred from ``video.gpu``, so a profile that names nothing keeps its software fallback.
  requires_gpu: str | None = None
  # Weight this profile carries against ``daemon.concurrency-budget``.
  # The cost of the jobs running on the claiming node is summed; a new
  # claim is refused when the sum + this_job.cost would exceed that node's
  # budget. Default 1 means
  # every profile counts equally — with the matching default budget
  # (``daemon.workers``) this preserves byte-identical behaviour to a
  # pre-budget install. Tune to reflect real encoder cost: e.g.
  # ``hq.concurrency-cost: 6 / rq: 2 / lq: 1`` with budget 6 means
  # "1 hq saturates the node, or 3 rq, or 6 lq, or any sum ≤ 6".
  concurrency_cost: int = 1
  # Additive bias applied to every job in this profile at claim
  # ORDER BY time. Effective claim ordering is
  #   (jobs.priority + profile_weight) DESC, created_at ASC
  # so a positive weight pulls the profile forward and a negative
  # weight pushes it back. Default 0 reproduces the historical claim
  # order. Composes with the per-row ``jobs.priority`` column (the
  # ▲/▼ controls in the dashboard); whichever sum wins. No effect on
  # caps/budget — a profile that is at-cap or over-budget is skipped
  # regardless of weight.
  priority_weight: int = 0

  @field_validator("requires_gpu", mode="before")
  @classmethod
  def _check_requires_gpu(cls, value):
    if value is None:
      return None
    name = str(value).strip().lower()
    if not name:
      return None
    if name not in HWACCEL_ENCODERS:
      raise ValueError("requires-gpu must be one of %s, got %r" % (", ".join(HWACCEL_ENCODERS), value))
    return name


# ---------------------------------------------------------------------------
# Services (named instances)
# ---------------------------------------------------------------------------


def _validate_service_url(value: str) -> str:
  """Require ``http(s)://host[:port][/webroot]`` for a service ``url``.

  A scheme-less value such as ``sonarr:8989`` parses with no hostname and every
  API call would go to ``http://:80``; reject it at config load instead. The
  error names the corrected form. Credentials, a query string and a fragment are
  rejected too because the API URL is rebuilt from host, port and path only and
  they would be dropped silently (use ``apikey`` / ``token``). An empty string
  stays valid (the service is treated as unconfigured).
  """
  if not value or not value.strip():
    return value
  url = value.strip()
  hint = "use http://" + url.split("://", 1)[-1].lstrip("/")
  try:
    parsed = urlparse(url)
    port = parsed.port
  except ValueError as e:
    raise ValueError(f"service url {value!r} is not a valid URL ({e}); {hint}") from e
  if parsed.scheme not in ("http", "https") or not parsed.hostname:
    raise ValueError(f"service url {value!r} must look like http(s)://host[:port][/path]; {hint}")
  if port == 0:
    raise ValueError(f"service url {value!r} has port 0; use the service's real port, e.g. {hint}")
  if parsed.username or parsed.password or parsed.query or parsed.fragment:
    clean = f"{parsed.scheme}://{parsed.netloc.rpartition('@')[2]}{parsed.path}"
    raise ValueError(f"service url {value!r} must not carry credentials, a query string or a fragment (they would be ignored); put the key in apikey/token and use {clean}")
  return url


class SonarrInstance(_Base):
  url: str
  apikey: str = ""
  # Local path -> path as Sonarr/Radarr sees it, ``local=remote[,local=remote]``;
  # used by ``--arr-rename`` to find the file's record.
  path_mapping: str = ""
  force_rename: bool = False
  rescan: bool = True
  in_progress_check: bool = True
  block_reprocess: bool = False

  @field_validator("url")
  @classmethod
  def _check_url(cls, value: str) -> str:
    return _validate_service_url(value)


class RadarrInstance(SonarrInstance):
  pass


class PlexInstance(_Base):
  url: str
  token: str = ""
  refresh: bool = False
  ignore_certs: bool = False
  path_mapping: str = ""
  plexmatch: bool = True
  # Legacy fields read by post_process/plex.py for the older
  # username/password auth path. Keep them in the schema so configs
  # carrying them don't trigger Unknown-config-key warnings.
  username: str = ""
  servername: str = ""

  @field_validator("url")
  @classmethod
  def _check_url(cls, value: str) -> str:
    return _validate_service_url(value)


class AutoscanInstance(_Base):
  url: str
  username: str = ""
  password: str = ""
  path_mapping: str = ""
  ignore_certs: bool = False
  enabled: bool = True
  # Autoscan trigger names that forwarded Sonarr/Radarr webhooks are posted
  # to (``/triggers/<name>``); must match the trigger names in Autoscan's config.
  sonarr_trigger: str = "sonarr"
  radarr_trigger: str = "radarr"

  @field_validator("url")
  @classmethod
  def _check_url(cls, value: str) -> str:
    return _validate_service_url(value)


class EmbyInstance(_Base):
  """Emby Media Server instance.

  ``apikey`` is generated under the Emby admin dashboard at
  Settings → Advanced → API Keys. The refresh path uses
  ``POST /emby/Library/Media/Updated`` (the same call Sonarr/Radarr make).
  """

  url: str
  apikey: str = ""
  refresh: bool = False
  ignore_certs: bool = False
  path_mapping: str = ""
  enabled: bool = True

  @field_validator("url")
  @classmethod
  def _check_url(cls, value: str) -> str:
    return _validate_service_url(value)


class JellyfinInstance(_Base):
  """Jellyfin Media Server instance.

  ``apikey`` is created under the Jellyfin admin dashboard at
  Dashboard → API Keys. The refresh path uses
  ``POST /Library/Media/Updated`` — Jellyfin retained the Emby endpoint
  shape after the fork. ``token`` is accepted as a legacy alias for
  ``apikey`` so older stamped configs validate without warnings.
  """

  url: str
  apikey: str = Field(default="", validation_alias=AliasChoices("apikey", "token"))
  refresh: bool = False
  ignore_certs: bool = False
  path_mapping: str = ""
  enabled: bool = True

  @field_validator("url")
  @classmethod
  def _check_url(cls, value: str) -> str:
    return _validate_service_url(value)


class Services(_Base):
  sonarr: dict[str, SonarrInstance] = Field(default_factory=dict)
  radarr: dict[str, RadarrInstance] = Field(default_factory=dict)
  plex: dict[str, PlexInstance] = Field(default_factory=dict)
  emby: dict[str, EmbyInstance] = Field(default_factory=dict)
  jellyfin: dict[str, JellyfinInstance] = Field(default_factory=dict)
  autoscan: dict[str, AutoscanInstance] = Field(default_factory=dict)

  @model_validator(mode="before")
  @classmethod
  def _apply_service_defaults(cls, data: Any) -> Any:
    """Cascade ``_defaults`` from each service type onto its sibling instances.

    Lets operators DRY up the boilerplate they'd otherwise repeat across
    every named instance::

        services:
          sonarr:
            _defaults:
              rescan: true
              force-rename: true
              in-progress-check: true
              block-reprocess: false
            1080p:
              url: https://sonarr-1080p.example.com
              apikey: abc
            4k:
              url: https://sonarr-4k.example.com
              apikey: def
              rescan: false

    Each named instance dict is merged ON TOP OF the type's ``_defaults``
    so per-instance values win (URLs and keys are per-instance; common
    flags like ``rescan: true`` inherit). Instances carry no path or
    profile; those come from ``daemon.routing`` rules that reference the
    instance as ``<type>.<name>``. The ``_defaults`` entry is
    consumed here and never appears as a real instance — downstream code
    (stamp_daemon, services-json, readsettings) sees the same fully-
    expanded shape as today.
    """
    if not isinstance(data, dict):
      return data
    for _stype, instances in list(data.items()):
      if not isinstance(instances, dict):
        continue
      defaults = instances.pop("_defaults", None)
      if not isinstance(defaults, dict):
        continue
      for inst_name, inst_data in list(instances.items()):
        if not isinstance(inst_data, dict):
          continue
        merged = {**defaults, **inst_data}
        instances[inst_name] = merged
    return data


# ---------------------------------------------------------------------------
# Daemon (incl. routing, scan_paths, path_rewrites)
# ---------------------------------------------------------------------------


class ScanPath(_Base):
  path: str
  interval: int = Field(default=3600, ge=1)
  enabled: bool = True
  rewrite_from: str = ""
  rewrite_to: str = ""


class PathRewrite(_Base):
  # ``from`` is a Python keyword; expose the field as ``from_`` and alias
  # back to the kebab/yaml key ``from``.
  from_: str = Field(alias="from")
  to: str


class RoutingRule(_Base):
  match: str
  profile: str | None = None
  services: list[str] = Field(default_factory=list)
  # Overrides base.converter.recycle-bin (and any profile's override of it)
  # for files under `match`. Lets each library root (e.g. Movies vs TV) keep
  # its own recycle-bin directory even when they share the same profile.
  recycle_bin: str | None = None

  @field_validator("match")
  @classmethod
  def _match_not_empty(cls, value: str) -> str:
    """Reject empty / ``/`` patterns.

    Such a pattern matches every path and silently defeats
    ``daemon.strict-routing``. Use an explicit directory prefix such as
    ``/media/tv`` (an explicit glob catch-all like ``**`` is still accepted).
    """
    if not value.strip().strip("/"):
      raise ValueError(f"routing match {value!r} would match every path; use a directory prefix such as '/media/tv'")
    return value


class ConfigWatchSettings(_Base):
  enabled: bool = True
  # interval_seconds 0 disables the watcher.
  interval_seconds: int = Field(default=5, ge=0)
  debounce_seconds: int = Field(default=2, ge=0)


# ---------------------------------------------------------------------------
# Library audit (errors / orphan sidecars / leftover tmp / preconv originals /
# tmdb-tvdb duplicates). Distributed across cluster via PG queue + claim.
# ---------------------------------------------------------------------------


_DEFAULT_AUDIT_SKIP_DIRS = [
  "Extras",
  "Featurettes",
  "Behind The Scenes",
  "Deleted Scenes",
  "Interviews",
  "Other",
  # Plex Media Optimizer output. Plex owns these pre-transcoded copies and
  # tracks them in its own DB; while one is being written it has no moov atom
  # yet, so probing it yields a false ffprobe_failed finding.
  "Plex Versions",
  "Specials",
  "Trailers",
]


class AuditPath(_Base):
  path: str
  enabled: bool = True
  rewrite_from: str = ""
  rewrite_to: str = ""


class AuditAutoFix(_Base):
  ffprobe_failed: bool = False
  orphan_sidecar: bool = False
  leftover_tmp: bool = False
  preconv_original: bool = False
  # Losslessly remux hybrid-aspect findings (outputs stretched by the former
  # QSV alignment bug) with a corrective display aspect ratio.
  hybrid_aspect: bool = False
  # Stream-copy repair of stream-damage findings: drop data streams, unknown
  # streams and artwork (the same fix as repair.py).
  stream_damage: bool = False


class AuditSettings(_Base):
  enabled: bool = False
  paths: list[AuditPath] = Field(default_factory=list)
  # The audit loop clamps to a 60 s minimum, so 0 degrades rather than fails.
  interval_seconds: int = Field(default=86400, ge=0)
  skip_dirs: list[str] = Field(default_factory=lambda: list(_DEFAULT_AUDIT_SKIP_DIRS))
  # Clamped to at least 1 worker at run time.
  concurrency: int = Field(default=2, ge=0)
  batch_size: int = Field(default=50, ge=1)
  claim_stale_seconds: int = Field(default=600, ge=1)
  dry_run: bool = True
  auto_fix: AuditAutoFix = Field(default_factory=AuditAutoFix)


class DaemonConfig(_Base):
  host: str = "0.0.0.0"
  port: int = Field(default=8585, ge=1, le=65535)
  workers: int = Field(default=4, ge=1)
  api_key: str | None = None
  db_url: str | None = None
  ffmpeg_dir: str | None = None
  node_id: str | None = None
  username: str = ""
  password: str = ""
  # Client networks (CIDR or single address) that may call every endpoint
  # without the API key, e.g. a home LAN so the web UI never asks for it.
  # Empty (default) means every client needs the key when one is configured.
  trusted_networks: list[str] = Field(default_factory=list)
  # Host names browsers may use to reach the daemon (DNS-rebinding guard).
  # Empty (default) checks no Host header. When set, a request allowed without
  # a key (auth off or trusted network) must name one of these, an IP address
  # or localhost in its Host header.
  allowed_hosts: list[str] = Field(default_factory=list)
  # 0 disables the per-job timeout.
  job_timeout_seconds: int = Field(default=7200, ge=0)
  # Longest shutdown/restart waits for in-flight conversions before killing and
  # requeuing them. Keep it below the compose stop_grace_period (default 2m) so
  # the requeue happens before Docker's SIGKILL. 0 = job timeout + 5 minutes.
  shutdown_grace_seconds: int = Field(default=100, ge=0)
  # Cluster (PostgreSQL) heartbeat cadence and stale-node threshold.
  # CLI --heartbeat-interval / --stale-seconds override these.
  heartbeat_interval: int = Field(default=30, ge=1)
  stale_seconds: int = Field(default=120, ge=1)
  progress_log_interval: int = Field(default=30, ge=1)
  smoke_test: bool = True
  # Retention settings below keep data forever by default: 0 disables the
  # age-based deletion. Operators opt in by setting a positive number of days.
  recycle_bin_max_age_days: int = Field(default=0, ge=0)
  recycle_bin_min_free_gb: int = Field(default=0, ge=0)
  # Seconds between recycle-bin cleanup sweeps. Short enough that a burst of
  # conversions cannot fill the bin between sweeps.
  recycle_bin_interval_seconds: int = Field(default=300, ge=60)
  # Seconds a completed job blocks re-queueing the same path (scanner and webhooks); 0 disables.
  job_dedupe_window_seconds: int = Field(default=21600, ge=0)
  # Days a finished job (completed, failed, cancelled) is kept; 0 disables automatic pruning.
  job_retention_days: int = Field(default=0, ge=0)
  # Days to keep cluster log rows; 0 disables. Ignored while log archiving is active (archiver removes rows).
  log_ttl_days: int = Field(default=0, ge=0)
  node_expiry_days: int = Field(default=0, ge=0)
  log_archive_dir: str = ""
  log_archive_after_days: int = Field(default=7, ge=0)
  log_delete_after_days: int = Field(default=0, ge=0)
  # Storage janitor — periodic sweep of leftover *.sma / *.smatmp /
  # zero-byte *.mp4 files in the converter output_directory. Both keys
  # nullable so operators can disable the janitor without removing the
  # block; ``interval_seconds <= 0`` or ``max_age_seconds <= 0`` skips
  # the sweep loop entirely (the gauges still register).
  storage_janitor_interval_seconds: int | None = 900
  storage_janitor_max_age_seconds: int | None = 21600
  # At daemon startup remove leftover SMA temp files (*.sma, *.smatmp,
  # zero-byte *.mp4 older than a minute) from `base.converter.output-directory`.
  # Never touches other files or sub-directories. Opt-in: default False.
  storage_clear_on_start: bool = False
  # Per-node encoder-capacity budget. Each job running on this node
  # consumes its ``profiles.<name>.concurrency-cost`` units; a new claim
  # is refused when the node's sum + this_job.cost would exceed the budget.
  # Other nodes' jobs do not count. None / <=0
  # resolves at runtime to ``workers``, which together with the
  # default ``concurrency-cost: 1`` reproduces today's behaviour
  # (every job costs 1 against a budget of ``workers``). Misconfigured
  # cost > budget refuses to start at config-validation time.
  concurrency_budget: int | None = None
  default_args: list[str] | str = Field(default_factory=list)
  scan_paths: list[ScanPath] = Field(default_factory=list)
  path_rewrites: list[PathRewrite] = Field(default_factory=list)
  routing: list[RoutingRule] = Field(default_factory=list)
  # Refuse jobs whose paths don't match any routing rule. Default False
  # preserves the historical bare-base fallback; setting True forces every
  # ingested path to fall under an explicit rule, surfacing misconfigured
  # mounts at queue time instead of silently transcoding with default
  # settings.
  strict_routing: bool = False
  media_extensions: list[str] = Field(default_factory=lambda: [".mkv", ".m4v", ".avi", ".mov", ".wmv", ".ts", ".flv", ".webm"])
  config_watch: ConfigWatchSettings = Field(default_factory=ConfigWatchSettings)
  audit: AuditSettings = Field(default_factory=AuditSettings)

  @field_validator("trusted_networks", mode="before")
  @classmethod
  def _validate_trusted_networks(cls, value: Any) -> list[str]:
    """Normalise each entry to CIDR form; a bare address becomes a /32 or /128. A scalar is one entry."""
    if value is None:
      return []
    if isinstance(value, str):
      value = [value]
    if not isinstance(value, (list, tuple)):
      raise ValueError("trusted-networks must be a list of IP networks or addresses")
    out = []
    for raw in value:
      try:
        net = ipaddress.ip_network(str(raw).strip(), strict=False)
      except ValueError as e:
        raise ValueError("trusted-networks entry %r is not an IP network or address: %s" % (raw, e)) from e
      if net.prefixlen == 0:
        raise ValueError("trusted-networks entry %r (/0) would trust every client and disable API-key auth; list your real networks instead, e.g. trusted-networks: [192.168.1.0/24]" % (raw,))
      out.append(str(net))
    return out

  @field_validator("allowed_hosts", mode="before")
  @classmethod
  def _validate_allowed_hosts(cls, value: Any) -> list[str]:
    """Lower-case each host name; a scalar is one entry. Entries are bare names: no scheme, port or path."""
    if value is None:
      return []
    if isinstance(value, str):
      value = [value]
    if not isinstance(value, (list, tuple)):
      raise ValueError("allowed-hosts must be a list of host names")
    out = []
    for raw in value:
      host = str(raw).strip().lower().rstrip(".")
      if "*" in host:
        raise ValueError("allowed-hosts entry %r: wildcards are not supported; list each host name" % raw)
      try:
        ipaddress.ip_address(host.strip("[]"))
      except ValueError:
        pass
      else:
        raise ValueError("allowed-hosts entry %r is an IP address; IP addresses always pass, list host names only" % raw)
      if not host or any(c in host for c in "/:@ []"):
        raise ValueError("allowed-hosts entry %r must be a bare host name such as sma.example.lan (no scheme, port or path)" % raw)
      try:
        # Browsers send internationalised names in their ASCII (punycode) form.
        host = host.encode("idna").decode("ascii")
      except UnicodeError as e:
        raise ValueError("allowed-hosts entry %r is not a valid host name: %s" % (raw, e)) from e
      out.append(host)
    return out


# ---------------------------------------------------------------------------
# Top-level
# ---------------------------------------------------------------------------


class SmaConfig(_Base):
  daemon: DaemonConfig = Field(default_factory=DaemonConfig)
  base: BaseConfig = Field(default_factory=BaseConfig)
  profiles: dict[str, ProfileOverlay] = Field(default_factory=dict)
  services: Services = Field(default_factory=Services)

  @model_validator(mode="after")
  def _propagate_universal_audio_shortcut(self) -> SmaConfig:
    """When ``base.audio.universal-audio`` is set, mirror it onto
    ``base.audio.universal.enabled`` (and the same for every profile
    overlay) so the shortcut behaves like operators expect."""
    if self.base.audio.universal_audio is not None:
      self.base.audio.universal.enabled = bool(self.base.audio.universal_audio)
    for prof in self.profiles.values():
      if prof.audio is not None and prof.audio.universal_audio is not None:
        prof.audio.universal.enabled = bool(prof.audio.universal_audio)
        # Mark the nested field as explicitly set so apply_profile's
        # ``exclude_unset`` dump carries the shortcut onto the base config.
        prof.audio.universal.model_fields_set.add("enabled")
        prof.audio.model_fields_set.add("universal")
    return self

  @model_validator(mode="after")
  def _validate_routing_references(self) -> SmaConfig:
    """Cross-reference every routing rule against profiles + services.

    A typo here (``sonarr.kid`` vs ``sonarr.kids``) is the most common
    operational failure mode the schema is supposed to catch — fail hard
    with the dotted path so the user sees it at startup.
    """
    for i, rule in enumerate(self.daemon.routing):
      for ref in rule.services:
        if "." not in ref:
          raise ValueError(f"daemon.routing[{i}].services: '{ref}' must be of form '<type>.<instance>'")
        stype, sname = ref.split(".", 1)
        instances = getattr(self.services, stype, None)
        if instances is None:
          raise ValueError(f"daemon.routing[{i}].services: unknown service type '{stype}'")
        if sname not in instances:
          raise ValueError(f"daemon.routing[{i}].services: '{ref}' has no matching services.{stype}.{sname}")
      if rule.profile is not None and rule.profile not in self.profiles:
        raise ValueError(f"daemon.routing[{i}].profile: '{rule.profile}' not defined under profiles")
    return self

  @model_validator(mode="after")
  def _validate_concurrency_budget(self) -> SmaConfig:
    """Refuse to start when any profile's ``concurrency-cost`` exceeds
    the effective budget. Such a profile would be unclaimable forever —
    failing here surfaces the misconfiguration loudly at boot rather
    than silently stalling a queue.

    Effective budget = ``daemon.concurrency-budget`` if positive, else
    ``daemon.workers``. Profiles with ``concurrency-cost <= 0`` are
    treated as cost=1 (the schema default) so a stray zero in YAML
    doesn't silently disable accounting.
    """
    raw_budget = self.daemon.concurrency_budget
    effective_budget = raw_budget if (raw_budget and raw_budget > 0) else self.daemon.workers
    if effective_budget <= 0:
      return self
    for name, overlay in self.profiles.items():
      cost = overlay.concurrency_cost if overlay.concurrency_cost and overlay.concurrency_cost > 0 else 1
      if cost > effective_budget:
        raise ValueError(
          f"profiles.{name}.concurrency-cost={cost} exceeds the effective "
          f"daemon concurrency budget ({effective_budget}); the profile would "
          f"be unclaimable. Lower the cost or raise daemon.concurrency-budget."
        )
    return self


__all__ = [
  "AnalyzerSettings",
  "AudioSettings",
  "AudioSorting",
  "AuditAutoFix",
  "AuditPath",
  "AuditSettings",
  "AutoscanInstance",
  "BaseConfig",
  "CleanitSettings",
  "ConverterSettings",
  "DaemonConfig",
  "EmbyInstance",
  "FFSubsyncSettings",
  "FallbackPolicy",
  "HDRSettings",
  "JellyfinInstance",
  "MetadataSettings",
  "NamingSettings",
  "PathRewrite",
  "PermissionSettings",
  "PlexInstance",
  "ProfileOverlay",
  "RadarrInstance",
  "RoutingRule",
  "ScanPath",
  "Services",
  "SmaConfig",
  "SonarrInstance",
  "SubliminalAuth",
  "SubliminalSettings",
  "SubtitleSettings",
  "SubtitleSorting",
  "UniversalAudio",
  "QSVSettings",
  "VAAPISettings",
  "VideoSettings",
]
