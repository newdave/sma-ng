#!/usr/bin/env python3
"""Codec class definitions mapping SMA-NG codec names to FFmpeg encoder/decoder identifiers."""

import glob
import os
import platform


class BaseCodec:
  """
  Base audio/video/subtitle codec class.
  """

  DISPOSITIONS = [
    "default",
    "dub",
    "original",
    "comment",
    "lyrics",
    "karaoke",
    "forced",
    "hearing_impaired",
    "visual_impaired",
    # 'clean_effects',
    # 'attached_pic',
    "captions",
    # 'descriptions',
    # 'dependent',
    # 'metadata',
  ]

  DISPO_ALTS = {"commentary": "comment", "force": "forced", "sdh": "hearing_impaired", "hi": "hearing_impaired", "cc": "hearing_impaired", "lyric": "lyrics", "dubbed": "dub"}

  DISPO_STRINGS = {
    "comment": "Commentary",
    "hearing_impaired": "Hearing Impaired",
    "visual_impaired": "Visual Impaired",
    "dub": "Dub",
    "forced": "Forced",
    "lyrics": "Lyrics",
    "Karaoke": "Karaoke",
    "original": "Original",
    "captions": "Captions",
  }

  UNDEFINED = "und"

  encoder_options = {}
  codec_name = None
  ffmpeg_codec_name = None
  ffprobe_codec_name = None
  max_depth = 9999

  def supportsBitDepth(self, depth):
    """Return True if the codec supports the given bit depth."""
    return depth <= self.max_depth

  def parse_options(self, opt):
    """Validate that opt['codec'] matches this codec's codec_name.

    Raises ValueError if the codec name is missing or does not match.
    Subclasses call super().parse_options(opt) at the top of their own
    parse_options implementations to perform this check before continuing.
    """
    if "codec" not in opt or opt["codec"] != self.codec_name:
      raise ValueError("invalid codec name")
    return

  def _codec_specific_parse_options(self, safe):
    """Apply codec-specific validation and transformation to the safe options dict.

    Called by parse_options after generic option sanitisation. Subclasses
    override this to validate or mutate 'safe' (e.g. clamping quality
    ranges, removing conflicting keys). Returns the (possibly modified) dict.
    """
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    """Return additional FFmpeg command-line tokens for this codec.

    Called at the end of parse_options after all common options have been
    emitted. Subclasses override this to append codec-specific flags (e.g.
    quality parameters, hardware device selectors). Returns a list of
    strings that will be appended to the option list.
    """
    return []

  def safe_disposition(self, dispo):
    """Return a disposition string that explicitly negates all unset flags.

    Takes an existing disposition string (e.g. '+default+forced') and
    appends '-<flag>' for every known disposition flag not already present,
    so that FFmpeg clears inherited flags rather than leaving them ambiguous.

    FFmpeg 8.x rewrote its CLI parser to be stricter about option-vs-value
    tokens. A value that begins with '-' (e.g. when the source stream had
    no positive disposition flags and the loop emits ``-default-dub-...``)
    is misread as the next option, the output filename gets consumed by
    something else, and the muxer fails with
    ``Error opening output files: Invalid argument``. Prefix the
    FFmpeg-special ``0`` clear-all token whenever the result would
    otherwise begin with ``-`` so the parser unambiguously consumes the
    full string as the disposition value. ``0`` is supported by FFmpeg
    6.x / 7.x / 8.x, so the fix is safe across versions.
    """
    dispo = dispo or ""
    for d in self.DISPOSITIONS:
      if d not in dispo:
        dispo += "-" + d
    if dispo.startswith("-"):
      dispo = "0" + dispo
    return dispo

  def safe_framedata(self, opts):
    """Return a safe frame-data string (currently unused stub, returns empty string)."""
    safe = ""
    return safe

  def safe_options(self, opts):
    """Filter and typecast raw options against this codec's encoder_options schema.

    Iterates over opts and retains only keys declared in encoder_options,
    casting each value to the declared type. Keys with a None value or
    a value that cannot be cast are silently dropped. Returns the filtered
    and cast dict.
    """
    safe = {}

    # Only copy options that are expected and of correct type
    # (and do typecasting on them)
    for k, v in opts.items():
      if k in self.encoder_options and v is not None:
        typ = self.encoder_options[k]
        try:
          safe[k] = typ(v)
        except ValueError:
          pass
    return safe

  @staticmethod
  def _sanitize_stream_metadata(safe):
    """Validate and remove malformed language/title/disposition keys from *safe* in place.

    - ``language``: removed when longer than 3 characters.
    - ``title``: removed when empty.
    - ``disposition``: removed when blank.

    Returns the modified ``safe`` dict.
    """
    if "language" in safe and len(safe["language"]) > 3:
      del safe["language"]
    if "title" in safe and len(safe["title"]) < 1:
      del safe["title"]
    if "disposition" in safe and len(safe["disposition"].strip()) < 1:
      del safe["disposition"]
    return safe

  @staticmethod
  def _build_stream_metadata(safe, stream_type, stream):
    """Emit ``-metadata:s:<stream_type>:<stream>`` flags for title/handler/language.

    Args:
        safe: Validated options dict (after ``_sanitize_stream_metadata``).
        stream_type: Single-letter stream specifier (``"a"``, ``"s"``, ``"v"``).
        stream: Stream index (int or str).

    Returns:
        List of FFmpeg argument tokens.
    """
    prefix = "-metadata:s:%s:%s" % (stream_type, stream)
    optlist = []
    if "title" in safe:
      optlist += [prefix, "title=" + str(safe["title"]), prefix, "handler_name=" + str(safe["title"])]
    else:
      optlist += [prefix, "title=", prefix, "handler_name="]
    lang = str(safe["language"]) if "language" in safe else BaseCodec.UNDEFINED
    optlist += [prefix, "language=" + lang]
    return optlist


class BaseDecoder:
  """
  Base decoder class.
  """

  decoder_name = None
  max_depth = 9999

  def supportsBitDepth(self, depth):
    return depth <= self.max_depth


class AudioCodec(BaseCodec):
  """
  Base audio codec class handles general audio options. Possible
  parameters are:
    * codec (string) - audio codec name
    * channels (integer) - number of audio channels
    * bitrate (integer) - stream bitrate
    * samplerate (integer) - sample rate (frequency)
    * language (string) - language of audio stream (3 char code)
    * map (int) - stream index
    * disposition (string) - disposition string (+default+forced)

  Supported audio codecs are: null (no audio), copy (copy from
  original), vorbis, aac, mp3, mp2
  """

  encoder_options = {
    "codec": str,
    "language": str,
    "title": str,
    "channels": int,
    "bitrate": int,
    "samplerate": int,
    "sample_fmt": str,
    "source": int,
    "path": str,
    "filter": str,
    "map": int,
    "disposition": str,
    "profile": str,
    "bsf": str,
  }

  max_channels = None  # subclasses set an int to cap channel count

  def _codec_specific_parse_options(self, safe, stream=0):
    if self.max_channels and "channels" in safe and safe["channels"] > self.max_channels:
      safe["channels"] = self.max_channels
    return safe

  def parse_options(self, opt, stream=0):
    """Translate an audio option dict into a list of FFmpeg command-line arguments.

    Validates opt via the base-class check, sanitises channels (1-12),
    bitrate (8-1536 kbps), samplerate (1000-50000 Hz), and language (max
    3 chars), then emits -c:a, -ac, -b:a, -ar, -filter, -profile, -metadata,
    -disposition, and -map tokens for the given stream index. Delegates
    codec-specific flags to _codec_specific_produce_ffmpeg_list.
    """
    super().parse_options(opt)
    safe = self.safe_options(opt)
    stream = str(stream)

    if "channels" in safe:
      c = safe["channels"]
      if c < 1 or c > 12:
        del safe["channels"]

    br = None
    if "bitrate" in safe:
      br = safe["bitrate"]
      if br < 8:
        br = 8
      if br > 1536:
        br = 1536

    if "samplerate" in safe:
      f = safe["samplerate"]
      if f < 1000 or f > 50000:
        del safe["samplerate"]

    if "language" in safe:
      l = safe["language"]
      if len(l) > 3:
        del safe["language"]

    if "source" in safe:
      s = safe["source"]
    else:
      s = 0

    if "filter" in safe:
      x = safe["filter"]
      if len(x) < 1:
        del safe["filter"]

    if "disposition" in safe:
      if len(safe["disposition"].strip()) < 1:
        del safe["disposition"]

    if "title" in safe:
      if len(safe["title"]) < 1:
        del safe["title"]

    safe = self._codec_specific_parse_options(safe)
    optlist = []
    optlist.extend(["-c:a:" + stream, self.ffmpeg_codec_name])
    if "path" in safe:
      optlist.extend(["-i", str(safe["path"])])
    if "map" in safe:
      optlist.extend(["-map", str(s) + ":" + str(safe["map"])])
    if "channels" in safe:
      optlist.extend(["-ac:a:" + stream, str(safe["channels"])])
    if "bitrate" in safe and br is not None:
      optlist.extend(["-b:a:" + stream, str(br) + "k"])
      optlist.extend(["-metadata:s:a:" + stream, "BPS=" + str(br * 1000)])
      optlist.extend(["-metadata:s:a:" + stream, "BPS-eng=" + str(br * 1000)])
    if "samplerate" in safe:
      optlist.extend(["-ar:a:" + stream, str(safe["samplerate"])])
    if "sample_fmt" in safe:
      optlist.extend(["-sample_fmt:a:" + stream, str(safe["sample_fmt"])])
    if "filter" in safe:
      optlist.extend(["-filter:a:" + stream, str(safe["filter"])])
    if "profile" in safe:
      optlist.extend(["-profile:a:" + stream, str(safe["profile"])])
    if "title" in safe:
      optlist.extend(["-metadata:s:a:" + stream, "title=" + str(safe["title"])])
      optlist.extend(["-metadata:s:a:" + stream, "handler_name=" + str(safe["title"])])
    else:
      optlist.extend(["-metadata:s:a:" + stream, "title="])
      optlist.extend(["-metadata:s:a:" + stream, "handler_name="])
    if "bsf" in safe:
      optlist.extend(["-bsf:a", safe["bsf"]])
    if "language" in safe:
      lang = str(safe["language"])
    else:
      lang = BaseCodec.UNDEFINED  # Never leave blank if not specified, always set to und for undefined
    optlist.extend(["-metadata:s:a:" + stream, "language=" + lang])
    optlist.extend(["-disposition:a:" + stream, self.safe_disposition(safe.get("disposition"))])

    optlist.extend(self._codec_specific_produce_ffmpeg_list(safe, stream))  # type: ignore[arg-type]
    return optlist


class SubtitleCodec(BaseCodec):
  """
  Base subtitle codec class handles general subtitle options. Possible
  parameters are:
    * codec (string) - subtitle codec name (mov_text, subrib, ssa only supported currently)
    * language (string) - language of subtitle stream (3 char code)
    * disposition (string) - disposition as string (+default+forced)

  Supported subtitle codecs are: null (no subtitle), mov_text
  """

  encoder_options = {
    "codec": str,
    "language": str,
    "title": str,
    "map": int,
    "source": int,
    "path": str,
    "disposition": str,
  }

  def parse_options(self, opt, stream=0):
    """Translate a subtitle option dict into a list of FFmpeg command-line arguments.

    Validates opt via the base-class check, sanitises language (max 3 chars)
    and disposition, then emits -c:s, -map, -metadata (title, handler_name,
    language), and -disposition tokens for the given stream index.
    Delegates codec-specific flags to _codec_specific_produce_ffmpeg_list.
    """
    super().parse_options(opt)
    stream = str(stream)
    safe = self.safe_options(opt)

    if "language" in safe:
      l = safe["language"]
      if len(l) > 3:
        del safe["language"]

    if "source" in safe:
      s = safe["source"]
    else:
      s = 0

    if "disposition" in safe:
      if len(safe["disposition"].strip()) < 1:
        del safe["disposition"]

    if "title" in safe:
      if len(safe["title"]) < 1:
        del safe["title"]

    safe = self._codec_specific_parse_options(safe)

    optlist = []
    optlist.extend(["-c:s:" + stream, self.ffmpeg_codec_name])
    stream = str(stream)
    if "map" in safe:
      optlist.extend(["-map", str(s) + ":" + str(safe["map"])])
    if "path" in safe:
      optlist.extend(["-i", str(safe["path"])])
    if "title" in safe:
      optlist.extend(["-metadata:s:s:" + stream, "title=" + str(safe["title"])])
      optlist.extend(["-metadata:s:s:" + stream, "handler_name=" + str(safe["title"])])
    else:
      optlist.extend(["-metadata:s:s:" + stream, "title="])
      optlist.extend(["-metadata:s:s:" + stream, "handler_name="])
    if "language" in safe:
      lang = str(safe["language"])
    else:
      lang = BaseCodec.UNDEFINED  # Never leave blank if not specified, always set to und for undefined
    optlist.extend(["-metadata:s:s:" + stream, "language=" + lang])
    optlist.extend(["-disposition:s:" + stream, self.safe_disposition(safe.get("disposition"))])

    optlist.extend(self._codec_specific_produce_ffmpeg_list(safe, stream))  # type: ignore[arg-type]
    return optlist


class VideoCodec(BaseCodec):
  """
  Base video codec class handles general video options. Possible
  parameters are:
    * codec (string) - video codec name
    * bitrate (string) - stream bitrate
    * fps (integer) - frames per second
    * width (integer) - video width
    * height (integer) - video height
    * mode (string) - aspect preserval mode; one of:
          * pad (default) - pad with black bars
          * crop - crop extra w/h
          * stretch - don't preserve aspect (distorts the picture;
            must be requested explicitly)
    * src_width (int) - source width
    * src_height (int) - source height

  Aspect preserval mode is only used if both source
  and both destination sizes are specified. If source
  dimensions are not specified, aspect settings are ignored.

  If source dimensions are specified, and only one
  of the destination dimensions is specified, the other one
  is calculated to preserve the aspect ratio.

  Supported video codecs are: null (no video), copy (copy directly
  from the source), Theora, H.264/AVC, DivX, VP8, H.263, Flv,
  MPEG-1, MPEG-2.
  """

  encoder_options = {
    "codec": str,
    "title": str,
    "bitrate": int,
    "maxrate": str,
    "bufsize": str,
    "fps": float,
    "width": int,
    "height": int,
    "mode": str,
    "src_width": int,
    "src_height": int,
    "filter": str,
    "pix_fmt": str,
    "field_order": str,
    "map": int,
    "bsf": str,
    "color_primaries": str,
    "color_transfer": str,
    "color_space": str,
  }

  # True for encoders with no constant-quality default (V4L2 M2M, mpeg4,
  # theora, h263, flv, mpeg1/2): without a bitrate target they silently fall
  # to FFmpeg's 200 kb/s default, so the planner must always give them one.
  needs_bitrate_target = False
  # True for encoders whose constant-quality mode honours maxrate/bufsize with
  # no bitrate target (capped CRF: libx264, libx265). Every other encoder
  # either rejects VBV without a target (libvpx-vp9, libaom-av1: EINVAL; QSV
  # ICQ picks QVBR and fails init) or ignores it, so the planner drops it.
  supports_capped_crf = False
  # False for encoders whose chain runs on hardware frames (QSV, NVENC): a
  # software scale/pad/crop ahead of scale_qsv/scale_cuda would receive GPU
  # surfaces (or need hwdownload/hwupload), so those codecs stretch instead.
  software_geometry_ok = True

  @classmethod
  def requires_bitrate_target(cls):
    """True when this encoder needs a bitrate target to avoid FFmpeg's default rate."""
    return cls.needs_bitrate_target

  @classmethod
  def keeps_vbv_without_target(cls):
    """True when maxrate/bufsize may ride along with no bitrate target (capped CRF)."""
    return cls.supports_capped_crf and not cls.requires_bitrate_target()

  def _aspect_corrections(self, sw, sh, w, h, mode):
    # If we don't have source info, we don't try to calculate
    # aspect corrections
    if not sw or not sh:
      return w, h, None

    # Original aspect ratio
    aspect = (1.0 * sw) / (1.0 * sh)

    # If we have only one dimension, we can easily calculate
    # the other to match the source aspect ratio
    if not w and not h:
      return w, h, None
    elif w and not h:
      h = int((1.0 * w) / aspect)
      return w, h, None
    elif h and not w:
      w = int(aspect * h)
      return w, h, None

    # If source and target dimensions are actually the same aspect
    # ratio, we've got nothing to do
    if int(aspect * h) == w:
      return w, h, None

    if mode == "stretch":
      return w, h, None

    target_aspect = (1.0 * w) / (1.0 * h)

    # crop/pad: scale the source to the inner size first, then crop/pad up to
    # the requested (w, h). The scale must precede pad/crop in the chain: an
    # output -s scale is appended after the -vf chain, which would squash the
    # padded/cropped frame. yuv420p-family encoders reject odd frame sizes, so
    # the final size is rounded up and the inner size down to even values. Any
    # geometry that does not fit falls back to stretch.
    w, h = w + (w % 2), h + (h % 2)
    target_aspect = (1.0 * w) / (1.0 * h)
    even = lambda v: v - (v % 2)  # noqa: E731

    if mode == "crop":
      if target_aspect > aspect:  # source is taller, crop top/bottom
        iw, ih = w, even(int(w / aspect))
        fits = ih > h
        crop = "crop=%d:%d:0:%d" % (w, h, even((ih - h) // 2))
      else:  # source is wider, crop left/right
        iw, ih = even(int(h * aspect)), h
        fits = iw > w
        crop = "crop=%d:%d:%d:0" % (w, h, even((iw - w) // 2))
      if not fits:
        return w, h, None
      return w, h, "scale=%d:%d,%s" % (iw, ih, crop)

    if mode == "pad":
      if target_aspect < aspect:  # source is wider, pad top/bottom
        iw, ih = w, even(int(w / aspect))
        fits = 0 < ih < h
        pad = "pad=%d:%d:0:%d" % (w, h, even((h - ih) // 2))
      else:  # source is taller, pad left/right
        iw, ih = even(int(h * aspect)), h
        fits = 0 < iw < w
        pad = "pad=%d:%d:%d:0" % (w, h, even((w - iw) // 2))
      if not fits:
        return w, h, None
      return w, h, "scale=%d:%d,%s" % (iw, ih, pad)

    # Unknown mode: stretch.
    return w, h, None

  def parse_options(self, opt, stream=0):
    """Translate a video option dict into a list of FFmpeg command-line arguments.

    Validates opt via the base-class check, sanitises fps, bitrate, CRF,
    field_order, and dimensions, then computes aspect-ratio corrections
    (stretch/crop/pad) via _aspect_corrections. Emits -vcodec, -map, -r:v,
    -pix_fmt, -field_order, -crf or -vb, -maxrate, -bufsize, -vf, -s,
    -aspect, -bsf:v, and -metadata tokens. Multiple -vf arguments are
    consolidated into a single comma-separated filter chain.
    """
    super().parse_options(opt)

    safe = self.safe_options(opt)

    if "fps" in safe:
      f = safe["fps"]
      if f < 1:
        del safe["fps"]

    if "bitrate" in safe:
      bitrate = safe["bitrate"]
      if bitrate < 1:
        del safe["bitrate"]

    if "field_order" in safe:
      if safe["field_order"] not in ["progressive", "tt", "bb", "tb", "bt"]:
        del safe["field_order"]

    w = None
    h = None

    if "width" in safe:
      w = safe["width"]
      if w < 16:
        del safe["width"]
        w = None

    if "height" in safe:
      h = safe["height"]
      if h < 16:
        del safe["height"]
        h = None

    sw = None
    sh = None

    if "src_width" in safe and "src_height" in safe:
      sw = safe["src_width"]
      sh = safe["src_height"]
      if not sw or not sh:
        sw = None
        sh = None

    # Default to pad: when both target dims are given and they mismatch the
    # source aspect ratio, letterbox rather than stretch — a stretched
    # picture must be an explicit operator choice, never a silent default.
    mode = "pad"
    if "mode" in safe:
      if safe["mode"] in ["stretch", "crop", "pad"]:
        mode = safe["mode"]

    ow, oh = w, h  # FIXED
    w, h, filters = self._aspect_corrections(sw, sh, w, h, mode)
    if filters and not self.software_geometry_ok:
      w, h, filters = ow, oh, None

    safe["width"] = w
    safe["height"] = h
    safe["aspect_filters"] = filters

    if w and h:
      safe["aspect"] = "%d:%d" % (w, h)

    if "title" in safe:
      if len(safe["title"]) < 1:
        del safe["title"]

    safe = self._codec_specific_parse_options(safe)

    w = safe.get("width", None)
    h = safe.get("height", None)
    filters = safe.get("aspect_filters", None)

    optlist = ["-vcodec", self.ffmpeg_codec_name]
    if "map" in safe:
      optlist.extend(["-map", "0:" + str(safe["map"])])
    if "fps" in safe:
      optlist.extend(["-r:v", str(safe["fps"])])
    if "pix_fmt" in safe:
      optlist.extend(["-pix_fmt", str(safe["pix_fmt"])])
    if safe.get("color_primaries"):
      optlist.extend(["-color_primaries", str(safe["color_primaries"])])
    if safe.get("color_transfer"):
      optlist.extend(["-color_trc", str(safe["color_transfer"])])
    if safe.get("color_space"):
      optlist.extend(["-colorspace", str(safe["color_space"])])
    if "field_order" in safe:
      optlist.extend(["-field_order", str(safe["field_order"])])
    if "bitrate" in safe:
      optlist.extend(["-vb", str(safe["bitrate"]) + "k"])
    if "maxrate" in safe:
      optlist.extend(["-maxrate:v", str(safe["maxrate"])])
    if "bufsize" in safe:
      optlist.extend(["-bufsize", str(safe["bufsize"])])
    if "bitrate" in safe:
      optlist.extend(["-metadata:s:v", "BPS=" + str(safe["bitrate"] * 1000)])
      optlist.extend(["-metadata:s:v", "BPS-eng=" + str(safe["bitrate"] * 1000)])
    # Collect -vf parts to emit as a single comma-joined filter chain
    vf_parts = []
    if "filter" in safe:
      vf_parts.append(str(safe["filter"]))
    if filters:
      vf_parts.append(filters)
    if w and h:
      optlist.extend(["-s", "%dx%d" % (w, h)])
      if ow and oh:
        optlist.extend(["-aspect", "%d:%d" % (ow, oh)])
    if "bsf" in safe:
      optlist.extend(["-bsf:v", safe["bsf"]])
    if "title" in safe:
      optlist.extend(["-metadata:s:v", "title=" + str(safe["title"])])
      optlist.extend(["-metadata:s:v", "handler_name=" + str(safe["title"])])
    else:
      optlist.extend(["-metadata:s:v", "title="])
      optlist.extend(["-metadata:s:v", "handler_name="])

    # Extract any -vf tokens from codec-specific list so they join the filter chain
    specific = self._codec_specific_produce_ffmpeg_list(safe, stream)
    i = 0
    while i < len(specific):
      if specific[i] == "-vf" and i + 1 < len(specific):
        vf_parts.append(specific[i + 1])
        i += 2
      else:
        optlist.append(specific[i])
        i += 1

    if vf_parts:
      optlist.extend(["-vf", ",".join(vf_parts)])

    return optlist


class AudioNullCodec(BaseCodec):
  """
  Null audio codec (no audio).
  """

  codec_name = None

  def parse_options(self, opt, stream=0):
    return ["-an"]


class VideoNullCodec(BaseCodec):
  """
  Null video codec (no video).
  """

  codec_name = None

  def parse_options(self, opt):
    return ["-vn"]


class SubtitleNullCodec(BaseCodec):
  """
  Null subtitle codec (no subtitle)
  """

  codec_name = None

  def parse_options(self, opt, stream=0):
    return ["-sn"]


class AudioCopyCodec(BaseCodec):
  """
  Copy audio stream directly from the source.
  """

  codec_name = "copy"
  encoder_options = {"map": int, "source": str, "bsf": str, "disposition": str, "language": str, "title": str}

  def parse_options(self, opt, stream=0):
    safe = self.safe_options(opt)
    self._sanitize_stream_metadata(safe)

    stream = str(stream)
    s = safe.get("source", 0)
    optlist = ["-c:a:" + stream, "copy"]
    if "map" in safe:
      optlist += ["-map", str(s) + ":" + str(safe["map"])]
    if "bsf" in safe:
      optlist += ["-bsf:a:" + stream, str(safe["bsf"])]
    optlist += self._build_stream_metadata(safe, "a", stream)
    optlist += ["-disposition:a:" + stream, self.safe_disposition(safe.get("disposition"))]
    return optlist


class VideoCopyCodec(BaseCodec):
  """
  Copy video stream directly from the source.
  """

  codec_name = "copy"
  encoder_options = {"map": int, "source": str, "fps": float, "bsf": str, "title": str}

  def parse_options(self, opt, stream=0):
    safe = self.safe_options(opt)
    if "fps" in safe and safe["fps"] < 1:
      del safe["fps"]
    if "title" in safe and len(safe["title"]) < 1:
      del safe["title"]

    s = safe.get("source", 0)
    optlist = ["-vcodec", "copy"]
    if "map" in safe:
      optlist += ["-map", str(s) + ":" + str(safe["map"])]
    if "fps" in safe:
      optlist += ["-r:v", str(safe["fps"])]
    if "bsf" in safe:
      optlist += ["-bsf:v", safe["bsf"]]
    optlist += self._build_stream_metadata(safe, "v", "")
    return optlist


class SubtitleCopyCodec(BaseCodec):
  """
  Copy subtitle stream directly from the source.
  """

  codec_name = "copy"
  encoder_options = {"map": int, "source": str, "disposition": str, "language": str, "title": str}

  def parse_options(self, opt, stream=0):
    safe = self.safe_options(opt)
    self._sanitize_stream_metadata(safe)

    stream = str(stream)
    s = safe.get("source", 0)
    optlist = ["-c:s:" + stream, "copy"]
    if "map" in safe:
      optlist += ["-map", str(s) + ":" + str(safe["map"])]
    optlist += self._build_stream_metadata(safe, "s", stream)
    optlist += ["-disposition:s:" + stream, self.safe_disposition(safe.get("disposition"))]
    return optlist


class AttachmentCopyCodec(BaseCodec):
  """
  Copy attachment stream directly from the source.
  """

  codec_name = "copy"
  encoder_options = {"map": int, "source": str, "filename": str, "mimetype": str}

  def parse_options(self, opt, stream=0):
    safe = self.safe_options(opt)

    stream = str(stream)
    s = safe.get("source", 0)
    optlist = ["-c:t:" + stream, "copy"]
    if "filename" in safe:
      optlist += ["-metadata:s:t:" + stream, "filename=" + str(safe["filename"])]
    if "mimetype" in safe:
      optlist += ["-metadata:s:t:" + stream, "mimetype=" + str(safe["mimetype"])]
    if "map" in safe:
      optlist += ["-map", str(s) + ":" + str(safe["map"])]
    return optlist


# Audio Codecs
class VorbisCodec(AudioCodec):
  """
  Vorbis audio codec.
  """

  codec_name = "vorbis"
  ffmpeg_codec_name = "libvorbis"
  ffprobe_codec_name = "vorbis"
  encoder_options = AudioCodec.encoder_options.copy()
  encoder_options.update(
    {
      "quality": int,  # audio quality. Range is 0-10 (10 highest quality)
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    if "quality" in safe:
      if safe["quality"] < 1 or safe["quality"] > 10:
        del safe["quality"]
      elif "bitrate" in safe:
        del safe["bitrate"]
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []
    stream = str(stream)

    if "quality" in safe:
      optlist.extend(["-q:a:" + stream, str(safe["quality"])])
    return optlist


class AacCodec(AudioCodec):
  """
  AAC audio codec.
  """

  codec_name = "aac"
  ffmpeg_codec_name = "aac"
  ffprobe_codec_name = "aac"
  max_channels = 6


class FdkAacCodec(AudioCodec):
  """
  AAC audio codec.
  """

  codec_name = "libfdk_aac"
  ffmpeg_codec_name = "libfdk_aac"
  ffprobe_codec_name = "aac"
  encoder_options = AudioCodec.encoder_options.copy()
  encoder_options.update(
    {
      "quality": int,  # audio quality. Range is 0-5 (5 highest quality)
    }
  )

  max_channels = 6

  def _codec_specific_parse_options(self, safe, stream=0):
    safe = super()._codec_specific_parse_options(safe, stream)
    if "profile" in safe:
      p = safe["profile"]
      if "channels" in safe:
        c = safe["channels"]
        if c > 2 and p in ["aac_he_v2"]:
          safe["channels"] = 2  # Max 2
      if "quality" in safe:
        q = safe["quality"]
        if q > 3 and p in ["aac_he", "aac_he_v2"]:
          safe["quality"] = 3  # Max 3
    if "quality" in safe:
      q = safe["quality"]
      if q < 1 or q > 5:
        del safe["quality"]
      elif "bitrate" in safe:
        del safe["bitrate"]
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []
    stream = str(stream)

    if "quality" in safe:
      optlist.extend(["-vbr:a:" + stream, str(safe["quality"])])
    return optlist


class FAacCodec(AudioCodec):
  """
  AAC audio codec.
  """

  codec_name = "libfaac"
  ffmpeg_codec_name = "libfaac"
  ffprobe_codec_name = "aac"
  max_channels = 6


class Ac3Codec(AudioCodec):
  """
  AC3 audio codec.
  """

  codec_name = "ac3"
  ffmpeg_codec_name = "ac3"
  ffprobe_codec_name = "ac3"
  max_channels = 6


class EAc3Codec(AudioCodec):
  """
  Dolby Digital Plus/EAC3 audio codec.
  """

  codec_name = "eac3"
  ffmpeg_codec_name = "eac3"
  ffprobe_codec_name = "eac3"

  def _codec_specific_parse_options(self, safe, stream=0):
    if "channels" in safe:
      c = safe["channels"]
      if c > 8:
        safe["channels"] = 6
    if "bitrate" in safe:
      br = safe["bitrate"]
      if br > 640:
        safe["bitrate"] = 640
    return safe


class TrueHDCodec(AudioCodec):
  """
  TrueHD audio codec.
  """

  codec_name = "truehd"
  ffmpeg_codec_name = "truehd"
  ffprobe_codec_name = "truehd"
  truehd_experimental_enable = ["-strict", "experimental"]

  def _codec_specific_parse_options(self, safe, stream=0):
    if "channels" in safe:
      c = safe["channels"]
      if c > 8:
        safe["channels"] = 8
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    return self.truehd_experimental_enable


class FlacCodec(AudioCodec):
  """
  FLAC audio codec.
  """

  codec_name = "flac"
  ffmpeg_codec_name = "flac"
  ffprobe_codec_name = "flac"


class DtsCodec(AudioCodec):
  """
  DTS audio codec.
  """

  codec_name = "dts"
  ffmpeg_codec_name = "dts"
  ffprobe_codec_name = "dts"
  dts_experimental_enable = ["-strict", "experimental"]

  def _codec_specific_parse_options(self, safe, stream=0):
    if "channels" in safe:
      c = safe["channels"]
      if c > 6:
        safe["channels"] = 6
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    return self.dts_experimental_enable


class Mp3Codec(AudioCodec):
  """
  MP3 (MPEG layer 3) audio codec.
  """

  codec_name = "mp3"
  ffmpeg_codec_name = "libmp3lame"
  ffprobe_codec_name = "mp3"
  encoder_options = AudioCodec.encoder_options.copy()
  encoder_options.update(
    {
      "quality": int,  # audio quality. Range is 9-0 (0 highest quality)
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    if "quality" in safe:
      q = safe["quality"]
      if q < 0 or q > 9:
        del safe["quality"]
      elif "bitrate" in safe:
        del safe["bitrate"]
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []
    stream = str(stream)

    if "quality" in safe:
      optlist.extend(["-q:a:" + stream, str(safe["quality"])])
    return optlist


class Mp2Codec(AudioCodec):
  """
  MP2 (MPEG layer 2) audio codec.
  """

  codec_name = "mp2"
  ffmpeg_codec_name = "mp2"
  ffprobe_codec_name = "mp2"


class OpusCodec(AudioCodec):
  """
  Opus audio codec
  """

  codec_name = "opus"
  ffmpeg_codec_name = "libopus"
  ffprobe_codec_name = "opus"


class PCMS24LECodec(AudioCodec):
  """
  PCM_S24LE Audio Codec
  """

  codec_name = "pcm_s24le"
  ffmpeg_codec_name = "pcm_s24le"
  ffprobe_codec_name = "pcm_s24le"


class PCMS16LECodec(AudioCodec):
  """
  PCM_S16LE Audio Codec
  """

  codec_name = "pcm_s16le"
  ffmpeg_codec_name = "pcm_s16le"
  ffprobe_codec_name = "pcm_s16le"


# Video Codecs
class TheoraCodec(VideoCodec):
  """
  Theora video codec.
  """

  codec_name = "theora"
  ffmpeg_codec_name = "libtheora"
  ffprobe_codec_name = "theora"
  needs_bitrate_target = True
  encoder_options = VideoCodec.encoder_options.copy()
  encoder_options.update(
    {
      "quality": int,  # audio quality. Range is 0-10 (10 highest quality)
    }
  )

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []
    if "quality" in safe:
      optlist.extend(["-qscale:v", safe["quality"]])
    return optlist


class H264Codec(VideoCodec):
  """
  H.264/AVC video codec.
  """

  codec_name = "h264"
  ffmpeg_codec_name = "libx264"
  ffprobe_codec_name = "h264"
  supports_capped_crf = True
  codec_params = "x264-params"
  levels = [1, 1.1, 1.2, 1.3, 2, 2.1, 2.2, 3, 3.1, 3.2, 4, 4.1, 4.2, 5, 5.1, 5.2, 6, 6.1, 6.2]
  encoder_options = VideoCodec.encoder_options.copy()
  encoder_options.update(
    {
      "preset": str,  # common presets are ultrafast, superfast, veryfast,
      # faster, fast, medium(default), slow, slower, veryslow
      "profile": str,  # default: not-set, for valid values see above link
      "level": float,  # default: not-set, values range from 3.0 to 4.2
      "tune": str,  # default: not-set, for valid values see above link
      "wscale": int,  # special handlers for the even number requirements of h264
      "hscale": int,  # special handlers for the even number requirements of h264
      "params": str,  # x264-params
    }
  )
  scale_filter = "scale"

  @staticmethod
  def codec_specific_level_conversion(ffprobe_level):
    return ffprobe_level / 10.0

  def _codec_specific_parse_options(self, safe, stream=0):
    if safe.get("width"):
      safe["width"] = 2 * round(safe["width"] / 2)
      safe["wscale"] = safe["width"]
      del safe["width"]
    if safe.get("height"):
      if safe["height"] % 2 == 0:
        safe["hscale"] = safe["height"]
      del safe["height"]
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []
    if "level" in safe:
      if safe["level"] not in self.levels:
        try:
          safe["level"] = [x for x in self.levels if x < safe["level"]][-1]
        except:
          del safe["level"]

    if "preset" in safe:
      optlist.extend(["-preset", safe["preset"]])
    if "profile" in safe:
      optlist.extend(["-profile:v", safe["profile"]])
    if "level" in safe:
      optlist.extend(["-level", "%0.1f" % safe["level"]])
    if "params" in safe and self.codec_params:
      optlist.extend(["-%s" % self.codec_params, safe["params"]])
    if "tune" in safe:
      optlist.extend(["-tune", safe["tune"]])
    if "wscale" in safe and "hscale" in safe:
      optlist.extend(["-vf", "%s=%s:%s" % (self.scale_filter, safe["wscale"], safe["hscale"])])
    elif "wscale" in safe:
      optlist.extend(["-vf", "%s=%s:trunc(ow/a/2)*2" % (self.scale_filter, safe["wscale"])])
    elif "hscale" in safe:
      optlist.extend(["-vf", "%s=trunc((oh*a)/2)*2:%s" % (self.scale_filter, safe["hscale"])])
    optlist.extend(["-tag:v", "avc1"])
    return optlist


class H264CodecAlt(H264Codec):
  """
  H.264/AVC video codec alternate.
  """

  codec_name = "x264"


import logging as _logging

# Module-level encoder-flag whitelists / blacklists.
#
# These are consumed by `HWAccelVideoCodec._emit_filtered_params` so the
# QSV codec classes can safely emit `safe["params"]` as individual tokens
# without leaking known VAAPI-only flags, and vice versa. Higher layers
# (config_schema migration shim, config:validate) catch most leaks
# earlier, but a defence-in-depth filter here closes the runtime hole
# for unknown / custom flags that the schema layer doesn't recognise.
#
# Single source of truth: config_schema's migration shim, the hw_alt
# QSV->VAAPI swap in resources/mediaprocessor.py and scripts/validate-config.py
# all import these sets. -global_quality, -low_power and -async_depth are
# deliberately absent: they are shared QSV/VAAPI encoder options
# (av1_vaapi takes its quality from -global_quality, AV1VAAPICodec.hw_quality_flag).
QSV_ONLY_HW_FLAGS = frozenset(
  {
    "-extbrc",
    "-b_strategy",
    "-look_ahead",
    "-look_ahead_depth",
    "-adaptive_i",
    "-adaptive_b",
    "-p_strategy",
    "-rdo",
  }
)

VAAPI_ONLY_HW_FLAGS = frozenset(
  {
    "-rc_mode",
    "-compression_level",
    "-qp",
  }
)

_QSV_ONLY_HW_FLAGS = QSV_ONLY_HW_FLAGS
_VAAPI_ONLY_HW_FLAGS = VAAPI_ONLY_HW_FLAGS

_HW_FILTER_LOG = _logging.getLogger("converter.avcodecs.hw-filter")

# CPU planar pixel formats -> QSV/VAAPI hardware surface names. GPU scalers
# (scale_qsv / vpp_qsv / scale_vaapi) only accept surface names (nv12,
# p010le, ...) and reject the CPU planar equivalents (yuv420p, yuv420p10le)
# with "Unsupported pixel format". Single source of truth — consumed by the
# codec classes below and by resources.mediaprocessor's filter rewrites.
QSV_SURFACE_FMT_MAP = {
  "yuv420p": "nv12",
  "yuv420p10le": "p010le",
  "yuv420p12le": "p012le",
}

# FFmpeg 9.1 NVENC registers P010 (not planar yuv420p10le) for 10-bit 4:2:0,
# so scale_cuda must emit the semi-planar surface. 8-bit yuv420p stays as is:
# NVENC accepts it directly.
NVENC_SURFACE_FMT_MAP = {
  "yuv420p10le": "p010le",
}


def parse_filter_segments(chain):
  """Split a ``-vf`` chain into ``(name, args, raw)`` tuples.

  ``name`` is the filter name, ``args`` the ``key=value`` pairs parsed from
  its colon-separated argument string (valueless args are skipped), ``raw``
  the original segment text for verbatim passthrough. Shared by the codec
  format-pin check and mediaprocessor's hw_alt / sw-decode filter rewrites
  so the chain grammar lives in exactly one place.

  Limitation: the comma split is naive — quoted filter arguments that
  contain commas (e.g. ``subtitles='a,b.srt'``) are split incorrectly. No
  current producer of these chains emits quoted args.
  """
  segments: list[tuple[str, dict[str, str], str]] = []
  for seg in str(chain or "").split(","):
    seg = seg.strip()
    if not seg:
      continue
    name, _, argstr = seg.partition("=")
    args: dict[str, str] = {}
    for part in argstr.split(":") if argstr else []:
      if "=" in part:
        key, val = part.split("=", 1)
        args[key] = val
    segments.append((name, args, seg))
  return segments


def _tokenise_params(params_str: str) -> list[str]:
  """Split a free-form codec-parameters string into FFmpeg argv tokens."""
  if not params_str:
    return []
  return params_str.split()


def _flag_value(params, flag):
  """Value following *flag* in a codec-parameters string, or None when absent."""
  tokens = _tokenise_params(params or "")
  for i, token in enumerate(tokens[:-1]):
    if token == flag:
      return tokens[i + 1]
  return None


def _drop_flag_pairs(tokens: list[str], flags: frozenset[str]) -> list[str]:
  """Silently drop each ``flag value`` pair where ``flag`` is in ``flags``.

  Used to dedupe flags emitted by dedicated codec-class code paths so
  they don't appear twice on the ffmpeg command line.
  """
  out: list[str] = []
  i = 0
  while i < len(tokens):
    tok = tokens[i]
    if tok in flags:
      if i + 1 < len(tokens) and not tokens[i + 1].startswith("-"):
        i += 2
      else:
        i += 1
      continue
    out.append(tok)
    i += 1
  return out


def _filter_wrong_encoder_tokens(tokens: list[str], forbidden: frozenset[str], encoder_label: str) -> list[str]:
  """Drop flag/value pairs whose flag appears in ``forbidden``.

  Logs one WARNING per dropped flag so operators can diagnose silent
  fallout (e.g. a VAAPI-only ``-rc_mode VBR`` landing in a QSV
  command line because it got pasted into the wrong subblock).
  """
  out: list[str] = []
  i = 0
  while i < len(tokens):
    tok = tokens[i]
    if tok in forbidden:
      value = ""
      if i + 1 < len(tokens) and not tokens[i + 1].startswith("-"):
        value = " " + tokens[i + 1]
        i += 1
      _HW_FILTER_LOG.warning(
        "Discarding `%s%s` from %s command line — this flag is not valid for the active encoder; "
        "move it into the matching encoder subblock (video.qsv / video.vaapi) "
        "in setup/local.yml. [hw-flag-filter]",
        tok,
        value,
        encoder_label,
      )
      i += 1
      continue
    out.append(tok)
    i += 1
  return out


_DEFAULT_VAAPI_RENDER_NODE = "/dev/dri/renderD128"


def _default_vaapi_render_node():
  """Return the VAAPI render node used when no hwdevice is configured.

  renderD128 is preferred; when it does not exist the first existing
  /dev/dri/renderD* node is used, falling back to renderD128.
  """
  if os.path.exists(_DEFAULT_VAAPI_RENDER_NODE):
    return _DEFAULT_VAAPI_RENDER_NODE
  nodes = sorted(glob.glob("/dev/dri/renderD*"))
  return nodes[0] if nodes else _DEFAULT_VAAPI_RENDER_NODE


class HWAccelVideoCodec:
  """Mixin providing shared parse/produce helpers for hardware-accelerated video codecs.

  ``software_geometry_ok`` is False here (see VideoCodec): hardware chains
  stretch rather than run software pad/crop. VAAPI re-enables it because its
  chain uploads software frames (``hwupload``) after the geometry filters.

  Subclasses set class attributes to configure behavior:
      hw_prefix: str - key prefix for scale vars in safe dict (e.g., 'qsv', 'vaapi', 'nvenc')
      hw_quality_key: str - safe dict key for quality value ('qp' or 'gq')
      hw_quality_flag: str - FFmpeg flag ('-qp' or '-global_quality')
      hw_quality_range: tuple(int, int) - valid (min, max) range for quality value
      hw_forbidden_flags: frozenset[str] - flag tokens from the OTHER hw
          encoder that must NOT reach this encoder's command line. The
          base class sets this to the empty set; QSV/VAAPI subclasses
          override.
  """

  software_geometry_ok = False
  hw_prefix = ""
  hw_quality_key = "qp"
  hw_quality_flag = "-qp"
  hw_quality_range = (0, 52)
  hw_quality_default = None
  hw_presets = None
  hw_profiles = None
  hw_extbrc = False
  hw_forbidden_flags: frozenset[str] = frozenset()
  # Hardware quality modes (QSV ICQ, NVENC/VAAPI CQP) take no VBV without a
  # bitrate target; overrides the software H264Codec/H265Codec capped CRF.
  supports_capped_crf = False
  # Flags this codec class emits via dedicated code paths (hw_extbrc,
  # the look-ahead block, b_frames, ref_frames, etc.). They MUST be
  # stripped from safe['params'] before `_emit_filtered_params` emits
  # the rest, otherwise the same flag appears twice on the ffmpeg
  # command line.
  hw_params_dedup_flags: frozenset[str] = frozenset()
  scale_filter: str = ""
  default_fmt: str = ""

  def _emit_filtered_params(self, safe: dict) -> list[str]:
    """Return ``safe['params']`` as a token list with wrong-encoder
    flags stripped AND flags-already-emitted-by-dedicated-paths stripped.

    Called by QSV/VAAPI subclasses whose ``codec_params`` is ``None``
    (so the parent ``H264Codec`` / ``H265Codec`` / ``AV1Codec``
    ``-x264-params``-style emission path is bypassed) but which still
    want the typed-field flags from ``ReadSettings._project_qsv`` /
    ``_project_vaapi`` to reach ffmpeg.

    Two filter passes apply:

    * ``hw_forbidden_flags`` — wrong-encoder tokens (logged as WARN).
    * ``hw_params_dedup_flags`` — flags this class already emits via
      dedicated code paths (e.g. ``-extbrc`` via ``hw_extbrc``,
      ``-bf`` via the b_frames block). Silently skipped to avoid
      double-emission.
    """
    params_str = safe.get("params") or ""
    if not params_str:
      return []
    tokens = _tokenise_params(params_str)
    if self.hw_forbidden_flags:
      tokens = _filter_wrong_encoder_tokens(tokens, self.hw_forbidden_flags, self.__class__.__name__)
    if self.hw_params_dedup_flags:
      tokens = _drop_flag_pairs(tokens, self.hw_params_dedup_flags)
    return tokens

  def _hw_parse_preset(self, safe):
    """Validate preset against hw_presets whitelist, remove if unsupported."""
    if self.hw_presets is not None and "preset" in safe:
      if safe["preset"] not in self.hw_presets:
        del safe["preset"]

  def _hw_parse_profile(self, safe):
    """Validate profile against hw_profiles whitelist, remove if unsupported."""
    if self.hw_profiles is not None and "profile" in safe:
      if safe["profile"] not in self.hw_profiles:
        del safe["profile"]

  def _hw_parse_scale(self, safe):
    """Convert width/height to hw-prefixed scale variables."""
    p = self.hw_prefix
    if safe.get("width"):
      safe["width"] = 2 * round(safe["width"] / 2)
      safe[p + "_wscale"] = safe["width"]
      del safe["width"]
    if safe.get("height"):
      if safe["height"] % 2 == 0:
        safe[p + "_hscale"] = safe["height"]
      del safe["height"]

  def _hw_parse_quality(self, safe):
    """Apply hw_quality_default when no explicit quality or bitrate is present.

    Honors an operator-supplied ``global_quality`` value (from
    ``base.video.global_quality`` / ``base.hdr.global_quality``) by
    routing it onto the codec's quality key, but only when no
    bitrate target is set (ICQ and VBR are mutually exclusive).
    """
    if "global_quality" in safe:
      gq = safe.pop("global_quality")
      if gq and gq > 0 and "bitrate" not in safe and self.hw_quality_key not in safe:
        safe[self.hw_quality_key] = gq
    if self.hw_quality_key not in safe and "bitrate" not in safe and self.hw_quality_default is not None:
      safe[self.hw_quality_key] = self.hw_quality_default

  # Module-level single source of truth; kept as a class attribute for
  # existing subclass/test references.
  _QSV_SURFACE_FMT_MAP = QSV_SURFACE_FMT_MAP

  def _hw_parse_pix_fmt(self, safe):
    """Move pix_fmt to hw-prefixed key.

    For QSV and VAAPI, also translate CPU planar names (yuv420p,
    yuv420p10le) to the matching surface name (nv12, p010le) since
    scale_qsv/vpp_qsv/scale_vaapi refuse the CPU names. For NVENC, map
    yuv420p10le to p010le: hevc_nvenc has no planar 10-bit 4:2:0 input.
    """
    if "pix_fmt" in safe:
      value = safe["pix_fmt"]
      if self.hw_prefix in ("qsv", "vaapi", "vulkan"):
        value = self._QSV_SURFACE_FMT_MAP.get(value, value)
      elif self.hw_prefix == "nvenc":
        value = NVENC_SURFACE_FMT_MAP.get(value, value)
      safe[self.hw_prefix + "_pix_fmt"] = value
      del safe["pix_fmt"]

  def _hw_quality_opts(self, safe):
    """Produce quality flag + rate control options."""
    optlist = []
    if self.hw_quality_key in safe:
      optlist.extend([self.hw_quality_flag, str(safe[self.hw_quality_key])])
      if self.hw_quality_flag != "-global_quality":
        if "maxrate" in safe:
          optlist.extend(["-maxrate:v", str(safe["maxrate"])])
        if "bufsize" in safe:
          optlist.extend(["-bufsize", str(safe["bufsize"])])
    # extbrc (Intel EncTools BRC) is what makes -look_ahead_depth work on
    # hevc_qsv. Always on for bitrate targets; on the ICQ path it follows the
    # configured qsv.extbrc, which would otherwise be stripped from params as
    # a dedicated-path flag and never reach ffmpeg.
    if self.hw_extbrc and ("bitrate" in safe or _flag_value(safe.get("params"), "-extbrc") == "1"):
      optlist.extend(["-extbrc", "1"])
    return optlist

  def _hw_device_opts(self, safe, hwdownload_filter="hwdownload,format=nv12,hwupload"):
    """Produce device selection and hwdownload options."""
    optlist = []
    if "device" in safe:
      optlist.extend(["-filter_hw_device", safe["device"]])
      if "decode_device" in safe and safe["decode_device"] != safe["device"]:
        optlist.extend(["-vf", hwdownload_filter])
    elif "decode_device" in safe:
      optlist.extend(["-vf", hwdownload_filter])
    return optlist

  def _hw_scale_opts(self, safe, fmtstr=""):
    """Produce named-parameter scale filter options (w=X:h=Y style)."""
    p = self.hw_prefix
    wkey, hkey = p + "_wscale", p + "_hscale"
    if wkey in safe and hkey in safe:
      return ["-vf", "%s=w=%s:h=%s%s" % (self.scale_filter, safe[wkey], safe[hkey], fmtstr)]
    elif wkey in safe:
      return ["-vf", "%s=w=%s:h=trunc(ow/a/2)*2%s" % (self.scale_filter, safe[wkey], fmtstr)]
    elif hkey in safe:
      return ["-vf", "%s=w=trunc((oh*a)/2)*2:h=%s%s" % (self.scale_filter, safe[hkey], fmtstr)]
    return []


class QSVVideoCodec(HWAccelVideoCodec):
  """Intel QSV intermediate: scale/format emission against the explicit
  filter chain. Keeps QSV-only VPP semantics off the shared
  ``HWAccelVideoCodec`` base so NVEnc/VAAPI codecs don't inherit them."""

  @staticmethod
  def _explicit_filter_pins_qsv_format(safe, wanted=None):
    """True when safe['filter'] already carries a QSV filter whose
    ``format=`` pin matches *wanted* (any pin when *wanted* is None).

    MediaProcessor's implicit ``vpp_qsv`` passthrough always pins
    ``format=`` (the ffmpeg 7.x+ bit-depth workaround), so a second
    format-only ``scale_qsv`` from the encoder would chain two QSV VPP
    sessions for no effect. The value comparison guards the rare case
    where the explicit pin and the profile pix-fmt diverge — suppressing
    then would silently encode at the pinned (wrong) bit depth.
    """
    for name, args, _raw in parse_filter_segments(safe.get("filter")):
      if name in ("vpp_qsv", "scale_qsv") and "format" in args:
        if wanted is None or args["format"] == wanted:
          return True
    return False

  def _qsv_scale_opts(self, safe):
    """Produce the QSV scale/format ``-vf`` fragment from width/height and
    ``qsv_pix_fmt``.

    An explicit scale (width/height set on the stream) always wins. A
    format-only ``scale_qsv=format=F`` is emitted ONLY when the explicit
    filter chain doesn't already pin the same surface format via
    ``vpp_qsv``/``scale_qsv`` — otherwise the command carries a redundant
    second QSV VPP pass (regression seen on 4K HDR hq jobs where the
    profile pix-fmt list added ``scale_qsv=format=p010le`` after the
    alignment ``vpp_qsv=...:format=p010le``; job 22893).
    """
    fmtstr = ":format=%s" % safe["qsv_pix_fmt"] if "qsv_pix_fmt" in safe else ""
    scale = self._hw_scale_opts(safe, fmtstr)
    if scale:
      return scale
    if fmtstr and not self._explicit_filter_pins_qsv_format(safe, wanted=safe.get("qsv_pix_fmt")):
      return ["-vf", "%s=%s" % (self.scale_filter, fmtstr[1:])]
    return []


# FFmpeg 9 removed these preset aliases and renumbered the remaining NVENC
# presets. Emit names so existing settings select the same preset on 8 and 9.
_NVENC_8_PRESETS = (
  "default",
  "slow",
  "medium",
  "fast",
  "hp",
  "hq",
  "bd",
  "ll",
  "llhq",
  "llhp",
  "lossless",
  "losslesshp",
  "p1",
  "p2",
  "p3",
  "p4",
  "p5",
  "p6",
  "p7",
)
_NVENC_9_PRESETS = ("p1", "p2", "p3", "p4", "p5", "p6", "p7")
_NVENC_NUMERIC_PRESETS = {str(i): name for i, name in enumerate(_NVENC_8_PRESETS)}
_NVENC_PRESET_ALIASES = {
  "default": ("p4", None),
  "slow": ("p7", None),
  "medium": ("p4", None),
  "fast": ("p1", None),
  "hp": ("p1", None),
  "hq": ("p7", None),
  "bd": ("p5", None),
  "ll": ("p4", "ll"),
  "llhq": ("p7", "ll"),
  "llhp": ("p1", "ll"),
  "lossless": ("p4", "lossless"),
  "losslesshp": ("p1", "lossless"),
}


def _normalize_nvenc_preset(safe):
  if "preset" not in safe:
    return
  preset = str(safe["preset"])
  preset = _NVENC_NUMERIC_PRESETS.get(preset, preset)
  preset, tune = _NVENC_PRESET_ALIASES.get(preset, (preset, None))
  if preset not in _NVENC_9_PRESETS:
    # Repair rather than fail: FFmpeg 9 rejects any other preset name.
    _logging.getLogger(__name__).warning("Unknown NVENC preset %r is not valid in FFmpeg 9; using p4 [nvenc-preset-repaired].", preset)
    preset = "p4"
  safe["preset"] = preset
  # FFmpeg 8 gave explicit lossless tuning precedence over low-latency presets.
  if tune and safe.get("tune") not in ("lossless", "4"):
    safe["tune"] = tune


class NVEncH264Codec(HWAccelVideoCodec, H264Codec):
  """
  Nvidia H.264/AVC video codec.
  """

  codec_name = "h264_nvenc"
  ffmpeg_codec_name = "h264_nvenc"
  scale_filter = "scale_cuda"
  max_depth = 8
  hw_prefix = "nvenc"
  hw_quality_default = 23
  codec_params = None
  encoder_options = H264Codec.encoder_options.copy()
  encoder_options.update(
    {
      "decode_device": str,
      "device": str,
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    self._hw_parse_scale(safe)
    self._hw_parse_quality(safe)
    self._hw_parse_pix_fmt(safe)
    _normalize_nvenc_preset(safe)
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = super()._codec_specific_produce_ffmpeg_list(safe, stream)
    optlist.extend(self._hw_quality_opts(safe))
    optlist.extend(self._hw_device_opts(safe))
    fmtstr = ":format=%s" % safe["nvenc_pix_fmt"] if "nvenc_pix_fmt" in safe else ""
    scale = self._hw_scale_opts(safe, fmtstr)
    if scale:
      optlist.extend(scale)
    elif fmtstr:
      optlist.extend(["-vf", "%s=%s" % (self.scale_filter, fmtstr[1:])])
    return optlist


class NVEncH264CodecCuda(NVEncH264Codec):
  """
  Nvidia H.264/AVC video codec using scale_cuda filter.
  """

  codec_name = "h264_nvenc_cuda"


# VideoToolbox constant-quality level (-q:v, 1-100, higher is better) used
# when no bitrate target is set; without it FFmpeg's 200 kb/s default applies.
VIDEOTOOLBOX_QUALITY_DEFAULT = 65


def videotoolbox_qscale_available():
  """VideoToolbox -q:v exists only in arm64 FFmpeg builds (vtenc_qscale_enabled()
  is TARGET_CPU_ARM64); x86_64 fails init with "qscale not available for encoder"."""
  return platform.machine() == "arm64"


class VideotoolboxVideoCodec:
  """VideoToolbox mixin: constant quality (-q:v) when no bitrate target is set
  on Apple Silicon; on x86_64 the planner must supply a bitrate target."""

  vt_quality_default = VIDEOTOOLBOX_QUALITY_DEFAULT

  @classmethod
  def requires_bitrate_target(cls):
    return not videotoolbox_qscale_available()

  @classmethod
  def keeps_vbv_without_target(cls):
    # -q:v honours the max-bitrate data-rate limit.
    return videotoolbox_qscale_available()

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = super()._codec_specific_produce_ffmpeg_list(safe, stream)
    if "bitrate" not in safe and videotoolbox_qscale_available():
      optlist.extend(["-q:v", str(self.vt_quality_default)])
    return optlist


class VideotoolboxEncH264(VideotoolboxVideoCodec, H264Codec):
  """
  Videotoolbox H.264/AVC video codec.
  """

  codec_name = "h264_videotoolbox"
  ffmpeg_codec_name = "h264_videotoolbox"
  hw_prefix = "videotoolbox"


class OMXH264Codec(H264Codec):
  """
  ``h264_omx`` alias for software H.264 (libx264).

  FFmpeg 9 removed the OpenMAX encoder. Existing configs that name ``h264_omx``
  encode with libx264 instead of failing (including under ``hw_only``).
  """

  codec_name = "h264_omx"
  # libx264 needs system-memory frames. The planner must not add automatic
  # -hwaccel input setup (e.g. -hwaccel_output_format cuda with gpu: nvenc).
  skips_hw_input = True

  def parse_options(self, opt, stream=0):
    _logging.getLogger(__name__).warning("h264_omx was removed in FFmpeg 9; encoding with software h264 (libx264) instead [omx-removed].")
    return super().parse_options(opt, stream)


class VAAPIVideoCodec(HWAccelVideoCodec):
  """VAAPI-specific mixin with device init fallback and hwupload filter chain."""

  software_geometry_ok = True
  hw_prefix = "vaapi"
  hw_quality_default = 23
  default_fmt = "nv12"
  # Drop QSV-only tokens before passing safe['params'] to hevc_vaapi /
  # h264_vaapi / av1_vaapi — they are not valid VAAPI options and would
  # produce "Error opening output files" at encoder init.
  hw_forbidden_flags = _QSV_ONLY_HW_FLAGS

  def _hw_device_opts(self, safe, hwdownload_filter="hwdownload"):
    optlist = []
    if "device" in safe:
      optlist.extend(["-filter_hw_device", safe["device"]])
      if "decode_device" in safe and safe["decode_device"] != safe["device"]:
        optlist.extend(["-vf", hwdownload_filter])
    else:
      optlist.extend(["-init_hw_device", "vaapi=vaapi0:%s" % _default_vaapi_render_node(), "-filter_hw_device", "vaapi0"])
      if "decode_device" in safe:
        optlist.extend(["-vf", hwdownload_filter])
    return optlist

  def _hw_vaapi_scale_opts(self, safe):
    """VAAPI-specific scale filter with format conversion and hwupload.

    Suppressed entirely when the explicit filter chain carries an
    ``hwmap`` bridge (the hw_alt hybrid tier: QSV decoder output mapped
    onto the VAAPI device). Frames then reach the encoder as VAAPI
    hardware surfaces, so the software upload chain
    (``format=...,hwupload``) must not be appended — scaling and the
    surface-format pin already live in the bridge rewrite
    (``scale_vaapi`` after ``hwmap=derive_device=vaapi``).
    """
    if "hwmap=" in str(safe.get("filter") or ""):
      return []
    p = self.hw_prefix
    wkey, hkey = p + "_wscale", p + "_hscale"
    fmt = safe.get(p + "_pix_fmt", self.default_fmt)
    fmtstr = ":format=%s" % safe[p + "_pix_fmt"] if p + "_pix_fmt" in safe else ""

    if wkey in safe and hkey in safe:
      return ["-vf", "format=%s|vaapi,hwupload,%s=w=%s:h=%s%s" % (fmt, self.scale_filter, safe[wkey], safe[hkey], fmtstr)]
    elif wkey in safe:
      return ["-vf", "format=%s|vaapi,hwupload,%s=w=%s:h=trunc(ow/a/2)*2%s" % (fmt, self.scale_filter, safe[wkey], fmtstr)]
    elif hkey in safe:
      return ["-vf", "format=%s|vaapi,hwupload,%s=w=trunc((oh*a)/2)*2:h=%s%s" % (fmt, self.scale_filter, safe[hkey], fmtstr)]
    else:
      fmtstr = ",%s=%s" % (self.scale_filter, fmtstr[1:]) if fmtstr else ""
      return ["-vf", "format=%s|vaapi,hwupload%s" % (fmt, fmtstr)]


class H264VAAPICodec(VAAPIVideoCodec, H264Codec):
  """
  H.264/AVC VAAPI video codec.
  """

  codec_name = "h264vaapi"
  ffmpeg_codec_name = "h264_vaapi"
  scale_filter = "scale_vaapi"
  codec_params = None
  encoder_options = H264Codec.encoder_options.copy()
  encoder_options.update(
    {
      "decode_device": str,
      "device": str,
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    self._hw_parse_scale(safe)
    self._hw_parse_quality(safe)
    self._hw_parse_pix_fmt(safe)
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = super()._codec_specific_produce_ffmpeg_list(safe, stream)
    optlist.extend(self._hw_quality_opts(safe))
    optlist.extend(self._hw_device_opts(safe))
    optlist.extend(self._hw_vaapi_scale_opts(safe))
    optlist.extend(self._emit_filtered_params(safe))
    return optlist


class H264QSVCodec(QSVVideoCodec, H264Codec):
  """
  H.264/AVC QSV video codec.
  """

  codec_name = "h264qsv"
  ffmpeg_codec_name = "h264_qsv"
  scale_filter = "scale_qsv"
  hw_prefix = "qsv"
  hw_forbidden_flags = _VAAPI_ONLY_HW_FLAGS
  hw_quality_key = "gq"
  hw_quality_flag = "-global_quality"
  hw_quality_range = (1, 51)
  hw_quality_default = 25
  hw_presets = ("veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow")
  hw_profiles = ("baseline", "main", "high", "high10")
  hw_extbrc = True
  hw_params_dedup_flags = frozenset({"-extbrc", "-look_ahead", "-look_ahead_depth", "-bf", "-refs"})
  codec_params = None
  encoder_options = H264Codec.encoder_options.copy()
  encoder_options.update(
    {
      "decode_device": str,
      "device": str,
      "look_ahead_depth": int,
      "global_quality": int,
      "b_frames": int,
      "ref_frames": int,
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    # Convert width/height to qsv_wscale/qsv_hscale BEFORE the software
    # parent maps them to wscale/hscale, so scale and format fold into a
    # single scale_qsv filter (two chained QSV VPP sessions abort on ffmpeg 8).
    self._hw_parse_scale(safe)
    safe = super()._codec_specific_parse_options(safe, stream)
    self._hw_parse_quality(safe)
    self._hw_parse_pix_fmt(safe)
    self._hw_parse_preset(safe)
    self._hw_parse_profile(safe)
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []
    if "level" in safe:
      if safe["level"] not in self.levels:
        try:
          safe["level"] = [x for x in self.levels if x < safe["level"]][-1]
        except:
          del safe["level"]

    if "level" in safe:
      optlist.extend(["-level", "%0.0f" % (safe["level"] * 10)])
      del safe["level"]

    optlist.extend(self._hw_quality_opts(safe))
    optlist.extend(self._hw_device_opts(safe))
    optlist.extend(self._qsv_scale_opts(safe))
    optlist.extend(super()._codec_specific_produce_ffmpeg_list(safe, stream))
    optlist.extend(self._emit_filtered_params(safe))
    look_ahead_depth = safe.get("look_ahead_depth", 0)
    if look_ahead_depth and look_ahead_depth > 0:
      optlist.extend(["-look_ahead", "1", "-look_ahead_depth", str(look_ahead_depth)])
    else:
      optlist.extend(["-look_ahead", "0"])
    if "b_frames" in safe and safe["b_frames"] >= 0:
      optlist.extend(["-bf", str(safe["b_frames"])])
    if "ref_frames" in safe and safe["ref_frames"] >= 0:
      optlist.extend(["-refs", str(safe["ref_frames"])])
    return optlist


class H264V4l2m2mCodec(H264Codec):
  """
  H.264/AVC video codec.
  """

  codec_name = "h264_v4l2m2m"
  ffmpeg_codec_name = "h264_v4l2m2m"
  needs_bitrate_target = True

  def _codec_specific_parse_options(self, safe, stream=0):
    safe["pix_fmt"] = "yuv420p"
    return safe


class H264V4l2m2mDecoder(BaseDecoder):
  """H.264 hardware decoder using the V4L2 M2M (Video4Linux2 memory-to-memory) interface."""

  decoder_name = "h264_v4l2m2m"
  max_depth = 8


class H265Codec(VideoCodec):
  """
  H.265/AVC video codec.
  """

  codec_name = "h265"
  ffmpeg_codec_name = "libx265"
  ffprobe_codec_name = "hevc"
  supports_capped_crf = True
  codec_params = "x265-params"
  levels = [1, 2, 2.1, 3, 3.1, 4, 4.1, 5, 5.1, 5.2, 6, 6.1, 6.2]  # 8.5 excluded
  encoder_options = VideoCodec.encoder_options.copy()
  encoder_options.update(
    {
      "preset": str,  # common presets are ultrafast, superfast, veryfast,
      # faster, fast, medium(default), slow, slower, veryslow
      "profile": str,  # default: not-set, for valid values see above link
      "level": float,  # default: not-set, values range from 3.0 to 4.2
      "tune": str,  # default: not-set, for valid values see above link
      "wscale": int,  # special handlers for the even number requirements of h265
      "hscale": int,  # special handlers for the even number requirements of h265
      "params": str,  # x265-params
      "framedata": dict,  # dynamic params for framedata
    }
  )
  scale_filter = "scale"

  @staticmethod
  def codec_specific_level_conversion(ffprobe_level):
    return ffprobe_level / 30.0

  def _codec_specific_parse_options(self, safe, stream=0):
    if safe.get("width"):
      safe["width"] = 2 * round(safe["width"] / 2)
      safe["wscale"] = safe["width"]
      del safe["width"]
    if safe.get("height"):
      if safe["height"] % 2 == 0:
        safe["hscale"] = safe["height"]
      del safe["height"]
    return safe

  def safe_framedata(self, opts):
    params = ""
    if opts.get("hdr"):
      params += "hdr-opt=1:"
    if opts.get("repeat-headers"):
      params += "repeat-headers=1:"
    if "color_primaries" in opts:
      params += "colorprim=" + opts["color_primaries"] + ":"
    if "color_transfer" in opts:
      params += "transfer=" + opts["color_transfer"] + ":"
    if "color_space" in opts:
      params += "colormatrix=" + opts["color_space"] + ":"
    if "side_data_list" in opts:
      for side_data in opts["side_data_list"]:
        if side_data.get("side_data_type") == "Mastering display metadata":
          red_x = side_data["red_x"]
          red_y = side_data["red_y"]
          green_x = side_data["green_x"]
          green_y = side_data["green_y"]
          blue_x = side_data["blue_x"]
          blue_y = side_data["blue_y"]
          wp_x = side_data["white_point_x"]
          wp_y = side_data["white_point_y"]
          min_l = side_data["min_luminance"]
          max_l = side_data["max_luminance"]
          params += "master-display=G(%d,%d)B(%d,%d)R(%d,%d)WP(%d,%d)L(%d,%d):" % (green_x, green_y, blue_x, blue_y, red_x, red_y, wp_x, wp_y, max_l, min_l)
        elif side_data.get("side_data_type") == "Content light level metadata":
          max_content = side_data["max_content"]
          max_average = side_data["max_average"]
          params += "max-cll=%d,%d:" % (max_content, max_average)
    return params[:-1]

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []

    if "level" in safe:
      if safe["level"] not in self.levels:
        try:
          safe["level"] = [x for x in self.levels if x < safe["level"]][-1]
        except:
          del safe["level"]

    if "preset" in safe:
      optlist.extend(["-preset", safe["preset"]])
    if "profile" in safe:
      optlist.extend(["-profile:v", safe["profile"]])
    if "level" in safe:
      optlist.extend(["-level", "%0.1f" % safe["level"]])
    params = ""
    if "params" in safe:
      params = safe["params"]
    if "framedata" in safe:
      if params:
        params = params + ":"
      params = params + self.safe_framedata(safe["framedata"])
    if params and self.codec_params:
      optlist.extend(["-%s" % self.codec_params, params])
    if "tune" in safe:
      optlist.extend(["-tune", safe["tune"]])
    if "wscale" in safe and "hscale" in safe:
      optlist.extend(["-vf", "%s=%s:%s" % (self.scale_filter, safe["wscale"], safe["hscale"])])
    elif "wscale" in safe:
      optlist.extend(["-vf", "%s=%s:trunc(ow/a/2)*2" % (self.scale_filter, safe["wscale"])])
    elif "hscale" in safe:
      optlist.extend(["-vf", "%s=trunc((oh*a)/2)*2:%s" % (self.scale_filter, safe["hscale"])])
    optlist.extend(["-tag:v", "hvc1"])
    return optlist


class H265CodecAlt(H265Codec):
  """
  H.265/AVC video codec alternate.
  """

  codec_name = "hevc"


class H265QSVCodec(QSVVideoCodec, H265Codec):
  """
  HEVC QSV video codec.
  """

  codec_name = "h265qsv"
  ffmpeg_codec_name = "hevc_qsv"
  scale_filter = "scale_qsv"
  hw_prefix = "qsv"
  hw_forbidden_flags = _VAAPI_ONLY_HW_FLAGS
  # Dedicated emission paths in this class' _codec_specific_produce_ffmpeg_list
  # already emit these. Strip from params to avoid double-emit on the
  # ffmpeg command line.
  hw_params_dedup_flags = frozenset({"-extbrc", "-look_ahead", "-look_ahead_depth", "-bf", "-refs"})
  hw_quality_key = "gq"
  hw_quality_flag = "-global_quality"
  hw_quality_range = (1, 51)
  hw_quality_default = 25
  hw_presets = ("veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow")
  hw_profiles = ("main", "main10", "main444")
  hw_extbrc = True
  codec_params = None
  encoder_options = H265Codec.encoder_options.copy()
  encoder_options.update(
    {
      "decode_device": str,
      "device": str,
      "look_ahead_depth": int,
      "global_quality": int,
      "b_frames": int,
      "ref_frames": int,
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    # Convert width/height to qsv_wscale/qsv_hscale BEFORE the software
    # parent maps them to wscale/hscale, so scale and format fold into a
    # single scale_qsv filter (two chained QSV VPP sessions abort on ffmpeg 8).
    self._hw_parse_scale(safe)
    safe = super()._codec_specific_parse_options(safe, stream)
    self._hw_parse_quality(safe)
    self._hw_parse_pix_fmt(safe)
    self._hw_parse_preset(safe)
    self._hw_parse_profile(safe)
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []
    if "level" in safe:
      if safe["level"] not in self.levels:
        try:
          safe["level"] = [x for x in self.levels if x < safe["level"]][-1]
        except:
          del safe["level"]

    if "level" in safe:
      optlist.extend(["-level", "%0.0f" % (safe["level"] * 10)])
      del safe["level"]

    optlist.extend(self._hw_quality_opts(safe))
    optlist.extend(self._hw_device_opts(safe))
    optlist.extend(self._qsv_scale_opts(safe))
    optlist.extend(super()._codec_specific_produce_ffmpeg_list(safe, stream))
    # Emit the assembled qsv typed-field flag string (low-power, async-depth,
    # extbrc, adaptive-i/b, p-strategy, rdo, etc.) as individual tokens.
    # codec_params=None gates out the parent class's `-x265-params` style
    # emission, so without this hook those flags would be silently dropped.
    # Wrong-encoder flags (anything in _VAAPI_ONLY_HW_FLAGS) are stripped
    # with a one-time WARNING.
    optlist.extend(self._emit_filtered_params(safe))
    look_ahead_depth = safe.get("look_ahead_depth", 0)
    if look_ahead_depth and look_ahead_depth > 0:
      # `-extra_hw_frames` is a device/hwframe-context option, not an encoder
      # option; ffmpeg 8.x fails the conversion when it appears in encoder
      # scope ("Codec AVOption extra_hw_frames is not a encoding option"
      # → "Error opening output files: Invalid argument"). The global
      # `-extra_hw_frames` set at input scope by MediaProcessor already
      # provides the QSV pipeline pool needed for look-ahead.
      optlist.extend(["-look_ahead", "1", "-look_ahead_depth", str(look_ahead_depth)])
    else:
      optlist.extend(["-look_ahead", "0"])
    if "b_frames" in safe and safe["b_frames"] >= 0:
      optlist.extend(["-bf", str(safe["b_frames"])])
    if "ref_frames" in safe and safe["ref_frames"] >= 0:
      optlist.extend(["-refs", str(safe["ref_frames"])])
    return optlist


class H265QSVCodecAlt(H265QSVCodec):
  """
  HEVC video codec alternate.
  """

  codec_name = "hevc_qsv"


class H265QSVCodecPatched(H265QSVCodec):
  """
  HEVC QSV alternate designed to work with patched FFMPEG that supports HDR metadata.
  Patch
      https://patchwork.ffmpeg.org/project/ffmpeg/patch/20201202131826.10558-1-omondifredrick@gmail.com/
  Github issue
      https://github.com/mdhiggins/sickbeard_mp4_automator/issues/1366
  """

  codec_name = "hevcqsvpatched"
  codec_params = "qsv_params"

  def safe_framedata(self, opts):
    params = ""
    if "color_primaries" in opts:
      params += "colorprim=" + opts["color_primaries"] + ":"
    if "color_transfer" in opts:
      params += "transfer=" + opts["color_transfer"] + ":"
    if "color_space" in opts:
      params += "colormatrix=" + opts["color_space"] + ":"
    if "side_data_list" in opts:
      for side_data in opts["side_data_list"]:
        if side_data.get("side_data_type") == "Mastering display metadata":
          red_x = side_data["red_x"]
          red_y = side_data["red_y"]
          green_x = side_data["green_x"]
          green_y = side_data["green_y"]
          blue_x = side_data["blue_x"]
          blue_y = side_data["blue_y"]
          wp_x = side_data["white_point_x"]
          wp_y = side_data["white_point_y"]
          min_l = side_data["min_luminance"]
          min_l = 50 if min_l < 50 else min_l
          max_l = side_data["max_luminance"]
          max_l = 10000000 if max_l > 10000000 else max_l
          params += "master-display=G(%d,%d)B(%d,%d)R(%d,%d)WP(%d,%d)L(%d,%d):" % (green_x, green_y, blue_x, blue_y, red_x, red_y, wp_x, wp_y, min_l, max_l)
        elif side_data.get("side_data_type") == "Content light level metadata":
          max_content = side_data["max_content"]
          max_average = side_data["max_average"]
          if max_content == 0 and max_average == 0:
            continue
          max_content = 1000 if max_content > 1000 else max_content
          max_average = 400 if max_average < 400 else max_average
          max_content = max_average if max_content < max_average else max_content
          params += "max-cll=%d,%d:" % (max_content, max_average)
    return params[:-1]


class H265VAAPICodec(VAAPIVideoCodec, H265Codec):
  """
  H.265/AVC VAAPI video codec.
  """

  codec_name = "h265vaapi"
  ffmpeg_codec_name = "hevc_vaapi"
  scale_filter = "scale_vaapi"
  codec_params = None
  encoder_options = H265Codec.encoder_options.copy()
  encoder_options.update(
    {
      "decode_device": str,
      "device": str,
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    self._hw_parse_scale(safe)
    self._hw_parse_quality(safe)
    self._hw_parse_pix_fmt(safe)
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = super()._codec_specific_produce_ffmpeg_list(safe, stream)
    optlist.extend(self._hw_quality_opts(safe))
    optlist.extend(self._hw_device_opts(safe))
    optlist.extend(self._hw_vaapi_scale_opts(safe))
    optlist.extend(self._emit_filtered_params(safe))
    return optlist


class H265VAAPICodecAlt(H265VAAPICodec):
  """
  HEVC video codec alternate.
  """

  codec_name = "hevc_vaapi"


class H265V4l2m2mCodec(H265Codec):
  """
  HEVC video codec.
  """

  codec_name = "hevc_v4l2m2m"
  ffmpeg_codec_name = "hevc_v4l2m2m"
  needs_bitrate_target = True


class H265V4l2m2mDecoder(BaseDecoder):
  """H.265/HEVC hardware decoder using the V4L2 M2M (Video4Linux2 memory-to-memory) interface."""

  decoder_name = "hevc_v4l2m2m"
  max_depth = 10


class NVEncH265Codec(HWAccelVideoCodec, H265Codec):
  """
  Nvidia H.265/AVC video codec.
  """

  codec_name = "h265_nvenc"
  ffmpeg_codec_name = "hevc_nvenc"
  scale_filter = "scale_cuda"
  max_depth = 10
  hw_prefix = "nvenc"
  hw_quality_default = 23
  codec_params = None
  encoder_options = H265Codec.encoder_options.copy()
  encoder_options.update(
    {
      "decode_device": str,
      "device": str,
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    self._hw_parse_scale(safe)
    self._hw_parse_quality(safe)
    self._hw_parse_pix_fmt(safe)
    _normalize_nvenc_preset(safe)
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = super()._codec_specific_produce_ffmpeg_list(safe, stream)
    optlist.extend(self._hw_quality_opts(safe))
    optlist.extend(self._hw_device_opts(safe))
    fmtstr = ":format=%s" % safe["nvenc_pix_fmt"] if "nvenc_pix_fmt" in safe else ""
    scale = self._hw_scale_opts(safe, fmtstr)
    if scale:
      optlist.extend(scale)
    elif fmtstr:
      optlist.extend(["-vf", "%s=%s" % (self.scale_filter, fmtstr[1:])])
    return optlist


class NVEncH265CodecAlt(NVEncH265Codec):
  """
  Nvidia H.265/AVC video codec alternate.
  """

  codec_name = "hevc_nvenc"


class NVEncH265CodecCuda(NVEncH265Codec):
  """
  Nvidia H.265/AVC video codec using scale_cuda filter.
  """

  codec_name = "h265_nvenc_cuda"


class NVEncH265CodecCudaAlt(NVEncH265CodecCuda):
  """
  Nvidia H.265/AVC video codec using scale_cuda filter alternate.
  """

  codec_name = "hevc_nvenc_cuda"


class NVEncH265CodecPatched(NVEncH265Codec):
  """
  Nvidia H.265/AVC video codec alternate designed to work with patched FFMPEG that supports HDR metadata.
  https://github.com/klob/FFmpeg/releases/tag/release-hevc_nvenc_hdr_sei
  """

  codec_name = "hevc_nvenc_patched"

  color_transfer = {"smpte2084": 16, "smpte2086": 18, "bt709": 1}
  color_primaries = {"bt2020": 9, "bt709": 1}
  color_space = {"bt2020nc": 9, "bt709": 1}

  def _codec_specific_parse_options(self, safe, stream=0):
    safe = super()._codec_specific_parse_options(safe, stream)
    if "framedata" in safe:
      if "bsf" in safe:
        safe["bsf"] = safe["bsf"] + "," + self.safe_framedata(safe["framedata"])
      else:
        safe["bsf"] = self.safe_framedata(safe["framedata"])
      del safe["framedata"]
    return safe

  def safe_framedata(self, opts):
    metadata = "hevc_metadata="
    if "color_primaries" in opts and self.color_primaries.get(opts["color_primaries"]):
      metadata += "colour_primaries=%d:" % (self.color_primaries.get(opts["color_primaries"]))
    if "color_transfer" in opts and self.color_transfer.get(opts["color_transfer"]):
      metadata += "transfer_characteristics=%d:" % (self.color_transfer.get(opts["color_transfer"]))
    if "color_space" in opts and self.color_space.get(opts["color_space"]):
      metadata += "matrix_coefficients=%d:" % (self.color_space.get(opts["color_space"]))
    if "side_data_list" in opts:
      for side_data in opts["side_data_list"]:
        if side_data.get("side_data_type") == "Mastering display metadata":
          red_x = side_data["red_x"]
          red_y = side_data["red_y"]
          green_x = side_data["green_x"]
          green_y = side_data["green_y"]
          blue_x = side_data["blue_x"]
          blue_y = side_data["blue_y"]
          wp_x = side_data["white_point_x"]
          wp_y = side_data["white_point_y"]
          min_l = side_data["min_luminance"]
          min_l = 50 if min_l < 50 else min_l
          max_l = side_data["max_luminance"]
          max_l = 10000000 if max_l > 10000000 else max_l
          metadata += 'master_display="G(%d|%d)B(%d|%d)R(%d|%d)WP(%d|%d)L(%d|%d)":' % (green_x, green_y, blue_x, blue_y, red_x, red_y, wp_x, wp_y, max_l, min_l)
        elif side_data.get("side_data_type") == "Content light level metadata":
          max_content = side_data["max_content"]
          max_average = side_data["max_average"]
          if max_content == 0 and max_average == 0:
            continue
          max_content = 1000 if max_content > 1000 else max_content
          max_average = 400 if max_average < 400 else max_average
          max_content = max_average if max_content < max_average else max_content
          metadata += 'max_cll="%d|%d":' % (max_content, max_average)
    return metadata[:-1]


class H264CuvidDecoder(BaseDecoder):
  """H.264 hardware decoder using NVIDIA CUVID (CUDA Video Decode)."""

  decoder_name = "h264_cuvid"
  max_depth = 8


class H265CuvidDecoder(BaseDecoder):
  """H.265/HEVC hardware decoder using NVIDIA CUVID (CUDA Video Decode)."""

  decoder_name = "hevc_cuvid"
  max_depth = 10


class VideotoolboxEncH265(VideotoolboxVideoCodec, H265Codec):
  """
  Videotoolbox H.265/HEVC video codec.
  """

  codec_name = "h265_videotoolbox"
  ffmpeg_codec_name = "hevc_videotoolbox"
  hw_prefix = "videotoolbox"


class DivxCodec(VideoCodec):
  """
  DivX video codec.
  """

  codec_name = "divx"
  ffmpeg_codec_name = "mpeg4"
  ffprobe_codec_name = "mpeg4"
  needs_bitrate_target = True


class Vp8Codec(VideoCodec):
  """
  Google VP8 video codec.
  """

  codec_name = "vp8"
  ffmpeg_codec_name = "libvpx"
  ffprobe_codec_name = "vp8"


class Vp9Codec(VideoCodec):
  """
  Google VP9 video codec.
  """

  codec_name = "vp9"
  ffmpeg_codec_name = "libvpx-vp9"
  ffprobe_codec_name = "vp9"
  encoder_options = VideoCodec.encoder_options.copy()
  encoder_options.update(
    {
      "profile": str,  # default: not-set, for valid values see above link
      "framedata": dict,  # dynamic params for framedata
    }
  )
  color_transfer = {"smpte2084": 16, "smpte2086": 18, "bt709": 1}
  color_primaries = {"bt2020": 9, "bt709": 1}
  color_space = {"bt2020nc": 9, "bt709": 1}

  def _codec_specific_parse_options(self, safe, stream=0):
    framedata = safe.get("framedata") or {}
    if "color_primaries" in framedata and self.color_primaries.get(framedata["color_primaries"]):
      safe["color_primaries"] = self.color_primaries.get(framedata["color_primaries"])
    if "color_transfer" in framedata and self.color_transfer.get(framedata["color_transfer"]):
      safe["color_transfer"] = self.color_transfer.get(framedata["color_transfer"])
    if "color_space" in framedata and self.color_space.get(framedata["color_space"]):
      safe["color_space"] = self.color_space.get(framedata["color_space"])
    if "color_range" in framedata and framedata["color_range"] in [0, 1, 2]:
      safe["color_range"] = framedata["color_range"]
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = super()._codec_specific_produce_ffmpeg_list(safe, stream)
    if "profile" in safe:
      optlist.extend(["-profile:v", safe["profile"]])
    if "color_primaries" in safe:
      optlist.extend(["-color_primaries", safe["color_primaries"]])
    if "color_transfer" in safe:
      optlist.extend(["-color_trc", safe["color_transfer"]])
    if "color_space" in safe:
      optlist.extend(["-colorspace", safe["color_space"]])
    if "color_range" in safe:
      optlist.extend(["-color_range", safe["color_range"]])
    return optlist


class AV1Codec(VideoCodec):
  """
  Libaom-AV1 Codec
  """

  codec_name = "av1"
  ffmpeg_codec_name = "libaom-av1"
  ffprobe_codec_name = "av1"
  encoder_options = VideoCodec.encoder_options.copy()
  encoder_options.update(
    {
      "preset": int,  # present range 0-13
      "framedata": dict,  # dynamic params for framedata
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    if "preset" in safe:
      p = safe["preset"]
      if p < 0 or p > 13:
        del safe["preset"]
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []

    if "preset" in safe:
      optlist.extend(["-preset", str(safe["preset"])])
    if "framedata" in safe:
      if "color_space" in safe["framedata"]:
        optlist.extend(["-colorspace", str(safe["framedata"]["color_space"])])
      if "color_transfer" in safe["framedata"]:
        optlist.extend(["-color_trc", str(safe["framedata"]["color_transfer"])])
      if "color_primaries" in safe["framedata"]:
        optlist.extend(["-color_primaries", str(safe["framedata"]["color_primaries"])])
    return optlist


class SVTAV1Codec(AV1Codec):
  """
  SVT-AV1 Codec
  """

  codec_name = "svtav1"
  ffmpeg_codec_name = "libsvtav1"


class RAV1ECodec(AV1Codec):
  """
  RAV1E Codec
  """

  codec_name = "rav1e"
  ffmpeg_codec_name = "librav1e"


class AV1QSVCodec(QSVVideoCodec, AV1Codec):
  """
  QSV AV1 Codec
  """

  codec_name = "av1qsv"
  ffmpeg_codec_name = "av1_qsv"
  scale_filter = "scale_qsv"
  hw_prefix = "qsv"
  hw_forbidden_flags = _VAAPI_ONLY_HW_FLAGS
  hw_params_dedup_flags = frozenset({"-extbrc", "-look_ahead", "-look_ahead_depth", "-bf", "-refs"})
  hw_quality_key = "gq"
  hw_quality_flag = "-global_quality"
  hw_quality_range = (1, 51)
  hw_quality_default = 25
  hw_presets = ("veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow")
  hw_extbrc = True
  encoder_options = AV1Codec.encoder_options.copy()
  encoder_options.update(
    {
      "decode_device": str,
      "device": str,
      "look_ahead_depth": int,
      "global_quality": int,
      "b_frames": int,
      "ref_frames": int,
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    safe = super()._codec_specific_parse_options(safe, stream)
    self._hw_parse_scale(safe)
    self._hw_parse_quality(safe)
    self._hw_parse_pix_fmt(safe)
    self._hw_parse_preset(safe)
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []
    if "preset" in safe:
      optlist.extend(["-preset", str(safe["preset"])])
    optlist.extend(self._hw_quality_opts(safe))
    optlist.extend(self._hw_device_opts(safe))
    optlist.extend(self._qsv_scale_opts(safe))
    optlist.extend(self._emit_filtered_params(safe))
    look_ahead_depth = safe.get("look_ahead_depth", 0)
    if look_ahead_depth and look_ahead_depth > 0:
      optlist.extend(["-look_ahead", "1", "-look_ahead_depth", str(look_ahead_depth)])
    else:
      optlist.extend(["-look_ahead", "0"])
    if "b_frames" in safe and safe["b_frames"] >= 0:
      optlist.extend(["-bf", str(safe["b_frames"])])
    if "ref_frames" in safe and safe["ref_frames"] >= 0:
      optlist.extend(["-refs", str(safe["ref_frames"])])
    return optlist


def av1_qindex_from_global_quality(gq: int) -> int:
  """Map a global-quality value (shared 1-51 ICQ scale) to the AV1 0-255 qindex scale."""
  return max(1, min(255, int(gq) * 5))


class AV1VAAPICodec(VAAPIVideoCodec, AV1Codec):
  """
  AV1 VAAPI Codec

  av1_vaapi has no private ``-qp`` option (FFmpeg drops it unused); constant
  quality comes from ``-global_quality`` on the AV1 0-255 qindex scale. With
  no bitrate target, ``-rc_mode CQP`` is pinned, because rc_mode auto picks
  ICQ where the driver supports it and ICQ clips quality to 1-51.
  """

  codec_name = "av1vaapi"
  ffmpeg_codec_name = "av1_vaapi"
  scale_filter = "scale_vaapi"
  hw_quality_key = "gq"
  hw_quality_flag = "-global_quality"
  hw_quality_range = (0, 255)
  # 110 is about CRF 25-30 (same qindex as av1_nvenc); 23 would be near-lossless.
  hw_quality_default = 110
  encoder_options = AV1Codec.encoder_options.copy()
  encoder_options.update(
    {
      "decode_device": str,
      "device": str,
      "global_quality": int,
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    safe = super()._codec_specific_parse_options(safe, stream)
    self._hw_parse_scale(safe)
    if safe.get("global_quality") and safe["global_quality"] > 0:
      safe["global_quality"] = av1_qindex_from_global_quality(safe["global_quality"])
    self._hw_parse_quality(safe)
    self._hw_parse_pix_fmt(safe)
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []
    if "preset" in safe:
      optlist.extend(["-preset", str(safe["preset"])])
    if self.hw_quality_key in safe and "bitrate" not in safe:
      optlist.extend(["-rc_mode", "CQP"])
    optlist.extend(self._hw_quality_opts(safe))
    optlist.extend(self._hw_device_opts(safe))
    optlist.extend(self._hw_vaapi_scale_opts(safe))
    optlist.extend(self._emit_filtered_params(safe))
    return optlist


_DEFAULT_VULKAN_DEVICE = "0"


class VulkanVideoCodec(HWAccelVideoCodec):
  """Vulkan Video mixin (h264_vulkan / hevc_vulkan / av1_vulkan, FFmpeg 9.1).

  The encoders accept only Vulkan frames (nv12 / p010 underneath), so
  software-decoded input is uploaded with ``format=<sw>|vulkan,hwupload``;
  hwupload passes frames that are already Vulkan surfaces (``-hwaccel
  vulkan -hwaccel_output_format vulkan``) through unchanged.

  Rate control is left on the encoder's ``rc_mode auto``: an explicit
  ``-qp`` selects CQP and a bitrate target selects VBR, CBR or the driver
  mode, whichever the device supports. Forcing ``-rc_mode vbr`` would fail
  init on drivers without VBR.

  The encoders have no ``-preset``; ``-tune`` takes Vulkan tuning modes
  (hq, ll, ull, lossless), not x264/x265 tunes; and ``-level`` takes the
  named constants ("4", "4.1"), not "4.0".
  """

  hw_prefix = "vulkan"
  hw_quality_default = 23
  hw_quality_range = (0, 51)
  default_fmt = "nv12"
  scale_filter = "scale_vulkan"
  codec_params = None
  hw_tunes = ("default", "hq", "ll", "ull", "lossless")
  # Vulkan shares -qp, -rc_mode and -async_depth names with VAAPI; only
  # QSV-only flags and VAAPI's -compression_level are foreign here.
  hw_forbidden_flags = _QSV_ONLY_HW_FLAGS | frozenset({"-compression_level", "-low_power"})
  hw_params_dedup_flags = frozenset({"-qp"})
  software_geometry_ok = False

  def _codec_specific_parse_options(self, safe, stream=0):
    safe.pop("preset", None)
    if "tune" in safe and safe["tune"] not in self.hw_tunes:
      del safe["tune"]
    self._hw_parse_profile(safe)
    self._hw_parse_scale(safe)
    self._hw_parse_quality(safe)
    self._hw_parse_pix_fmt(safe)
    return safe

  def _vulkan_level(self, level):
    """Clamp *level* to the encoder's level list and format it as the
    named constant the Vulkan encoders expect ("4", "4.1")."""
    levels = getattr(self, "levels", None)
    if not levels:
      return None
    if level not in levels:
      lower = [x for x in levels if x < level]
      if not lower:
        return None
      level = lower[-1]
    return "%g" % level

  def _hw_device_opts(self, safe, hwdownload_filter="hwdownload"):
    optlist = []
    if "device" in safe:
      optlist.extend(["-filter_hw_device", safe["device"]])
      if "decode_device" in safe and safe["decode_device"] != safe["device"]:
        optlist.extend(["-vf", hwdownload_filter])
    else:
      optlist.extend(["-init_hw_device", "vulkan=vk0:%s" % _DEFAULT_VULKAN_DEVICE, "-filter_hw_device", "vk0"])
      if "decode_device" in safe:
        optlist.extend(["-vf", hwdownload_filter])
    return optlist

  def _hw_vulkan_scale_opts(self, safe):
    """Upload to Vulkan, then scale / pin the surface format with scale_vulkan."""
    p = self.hw_prefix
    wkey, hkey = p + "_wscale", p + "_hscale"
    fmt = safe.get(p + "_pix_fmt", self.default_fmt)
    fmtstr = ":format=%s" % safe[p + "_pix_fmt"] if p + "_pix_fmt" in safe else ""
    upload = "format=%s|vulkan,hwupload" % fmt
    if wkey in safe and hkey in safe:
      return ["-vf", "%s,%s=w=%s:h=%s%s" % (upload, self.scale_filter, safe[wkey], safe[hkey], fmtstr)]
    if wkey in safe:
      return ["-vf", "%s,%s=w=%s:h=trunc(ow/a/2)*2%s" % (upload, self.scale_filter, safe[wkey], fmtstr)]
    if hkey in safe:
      return ["-vf", "%s,%s=w=trunc((oh*a)/2)*2:h=%s%s" % (upload, self.scale_filter, safe[hkey], fmtstr)]
    if fmtstr:
      return ["-vf", "%s,%s=%s" % (upload, self.scale_filter, fmtstr[1:])]
    return ["-vf", upload]

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    level = safe.pop("level", None)
    optlist = super()._codec_specific_produce_ffmpeg_list(safe, stream)
    if level is not None:
      name = self._vulkan_level(level)
      if name:
        optlist.extend(["-level", name])
    optlist.extend(self._hw_quality_opts(safe))
    optlist.extend(self._hw_device_opts(safe))
    optlist.extend(self._hw_vulkan_scale_opts(safe))
    optlist.extend(self._emit_filtered_params(safe))
    return optlist


class H264VulkanCodec(VulkanVideoCodec, H264Codec):
  """H.264/AVC Vulkan Video encoder (h264_vulkan)."""

  codec_name = "h264vulkan"
  ffmpeg_codec_name = "h264_vulkan"
  max_depth = 8
  hw_profiles = ("constrained_baseline", "main", "high", "high444p")
  encoder_options = H264Codec.encoder_options.copy()
  encoder_options.update({"decode_device": str, "device": str})


class H264VulkanCodecAlt(H264VulkanCodec):
  """``h264_vulkan`` alias for H264VulkanCodec."""

  codec_name = "h264_vulkan"


class H265VulkanCodec(VulkanVideoCodec, H265Codec):
  """H.265/HEVC Vulkan Video encoder (hevc_vulkan)."""

  codec_name = "h265vulkan"
  ffmpeg_codec_name = "hevc_vulkan"
  hw_profiles = ("main", "main10", "rext")
  encoder_options = H265Codec.encoder_options.copy()
  encoder_options.update({"decode_device": str, "device": str})


class H265VulkanCodecAlt(H265VulkanCodec):
  """``hevc_vulkan`` alias for H265VulkanCodec."""

  codec_name = "hevc_vulkan"


class AV1VulkanCodec(VulkanVideoCodec, AV1Codec):
  """AV1 Vulkan Video encoder (av1_vulkan).

  ``-qp`` is on the AV1 0-255 qindex scale; 110 is about CRF 25-30, matching
  av1_nvenc and av1_vaapi (23 would be near-lossless).
  """

  codec_name = "av1vulkan"
  ffmpeg_codec_name = "av1_vulkan"
  hw_quality_range = (0, 255)
  hw_quality_default = 110
  encoder_options = AV1Codec.encoder_options.copy()
  encoder_options.update({"decode_device": str, "device": str, "global_quality": int, "preset": str, "tune": str})

  def _codec_specific_parse_options(self, safe, stream=0):
    if safe.get("global_quality") and safe["global_quality"] > 0:
      safe["global_quality"] = av1_qindex_from_global_quality(safe["global_quality"])
    return super()._codec_specific_parse_options(safe, stream)


class AV1VulkanCodecAlt(AV1VulkanCodec):
  """``av1_vulkan`` alias for AV1VulkanCodec."""

  codec_name = "av1_vulkan"


class NVEncAV1Codec(HWAccelVideoCodec, AV1Codec):
  """
  NVEnc AV1 Codec
  """

  codec_name = "av1nvenc"
  ffmpeg_codec_name = "av1_nvenc"
  hw_prefix = "nvenc"
  # av1_nvenc -qp is on the AV1 0-255 qindex scale; 110 is about CRF 25-30
  # (23 would be near-lossless). Without it a target-less encode falls to
  # av1_nvenc's built-in 2 Mb/s VBR.
  hw_quality_range = (0, 255)
  hw_quality_default = 110
  # av1_nvenc takes NVENC preset names (hq, p5) and a tune, unlike the integer
  # SVT-AV1/libaom preset, so override the inherited int type.
  encoder_options = AV1Codec.encoder_options.copy()
  encoder_options.update({"preset": str, "tune": str})

  def _codec_specific_parse_options(self, safe, stream=0):
    self._hw_parse_quality(safe)
    _normalize_nvenc_preset(safe)
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = super()._codec_specific_produce_ffmpeg_list(safe, stream)
    optlist.extend(self._hw_quality_opts(safe))
    if "tune" in safe:
      optlist.extend(["-tune", safe["tune"]])
    return optlist


class Vp9QSVCodec(QSVVideoCodec, Vp9Codec):
  """
  Google VP9 QSV video codec.
  """

  codec_name = "vp9qsv"
  ffmpeg_codec_name = "vp9_qsv"
  scale_filter = "scale_qsv"
  hw_prefix = "qsv"
  hw_forbidden_flags = _VAAPI_ONLY_HW_FLAGS
  hw_quality_key = "gq"
  hw_quality_flag = "-global_quality"
  hw_quality_range = (1, 255)
  hw_quality_default = 25
  hw_presets = ("veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow")
  hw_extbrc = True
  encoder_options = Vp9Codec.encoder_options.copy()
  encoder_options.update(
    {
      "decode_device": str,
      "device": str,
      "look_ahead_depth": int,
      "global_quality": int,
      "b_frames": int,
      "ref_frames": int,
    }
  )

  def _codec_specific_parse_options(self, safe, stream=0):
    if "framedata" in safe:
      safe = super()._codec_specific_parse_options(safe, stream)
    self._hw_parse_scale(safe)
    self._hw_parse_quality(safe)
    self._hw_parse_pix_fmt(safe)
    self._hw_parse_preset(safe)
    return safe

  def _codec_specific_produce_ffmpeg_list(self, safe, stream=0):
    optlist = []
    optlist.extend(self._hw_quality_opts(safe))
    optlist.extend(self._hw_device_opts(safe))
    optlist.extend(self._qsv_scale_opts(safe))
    look_ahead_depth = safe.get("look_ahead_depth", 0)
    if look_ahead_depth and look_ahead_depth > 0:
      # See H265QSVCodec for why -extra_hw_frames is no longer emitted at
      # encoder scope (ffmpeg 8.x rejects it as a non-encoding option).
      optlist.extend(["-look_ahead", "1", "-look_ahead_depth", str(look_ahead_depth)])
    else:
      optlist.extend(["-look_ahead", "0"])
    if "b_frames" in safe and safe["b_frames"] >= 0:
      optlist.extend(["-bf", str(safe["b_frames"])])
    if "ref_frames" in safe and safe["ref_frames"] >= 0:
      optlist.extend(["-refs", str(safe["ref_frames"])])
    return optlist


class Vp9QSVAltCodec(Vp9QSVCodec):
  """
  Google VP9 QSV video codec alt.
  """

  codec_name = "vp9_qsv"


class H263Codec(VideoCodec):
  """
  H.263 video codec.
  """

  codec_name = "h263"
  ffmpeg_codec_name = "h263"
  ffprobe_codec_name = "h263"
  needs_bitrate_target = True


class FlvCodec(VideoCodec):
  """
  Flash Video codec.
  """

  codec_name = "flv"
  ffmpeg_codec_name = "flv"
  ffprobe_codec_name = "flv1"
  needs_bitrate_target = True


class MpegCodec(VideoCodec):
  """
  Base MPEG video codec.
  """

  needs_bitrate_target = True

  # Workaround for a bug in ffmpeg in which aspect ratio
  # is not correctly preserved, so we have to set it
  # again in vf; take care to put it *before* crop/pad, so
  # it uses the same adjusted dimensions as the codec itself
  # (pad/crop will adjust it further if neccessary)
  def _codec_specific_parse_options(self, safe, stream=0):
    w = safe["width"]
    h = safe["height"]

    if w and h:
      filters = safe["aspect_filters"]
      tmp = "aspect=%d:%d" % (w, h)

      if filters is None:
        safe["aspect_filters"] = tmp
      else:
        safe["aspect_filters"] = tmp + "," + filters

    return safe


class Mpeg1Codec(MpegCodec):
  """
  MPEG-1 video codec.
  """

  codec_name = "mpeg1"
  ffmpeg_codec_name = "mpeg1video"
  ffprobe_codec_name = "mpeg1video"


class Mpeg2Codec(MpegCodec):
  """
  MPEG-2 video codec.
  """

  codec_name = "mpeg2"
  ffmpeg_codec_name = "mpeg2video"
  ffprobe_codec_name = "mpeg2video"


# Subtitle Codecs
class MOVTextCodec(SubtitleCodec):
  """
  mov_text subtitle codec.
  """

  codec_name = "mov_text"
  ffmpeg_codec_name = "mov_text"
  ffprobe_codec_name = "mov_text"


class SrtCodec(SubtitleCodec):
  """
  SRT subtitle codec.
  """

  codec_name = "srt"
  ffmpeg_codec_name = "srt"
  ffprobe_codec_name = "srt"


class WebVTTCodec(SubtitleCodec):
  """
  SRT subtitle codec.
  """

  codec_name = "webvtt"
  ffmpeg_codec_name = "webvtt"
  ffprobe_codec_name = "webvtt"


class PGSCodec(SubtitleCodec):
  """
  PGS subtitle codec.
  """

  codec_name = "pgs"
  ffmpeg_codec_name = "copy"  # Does not have an encoder
  ffprobe_codec_name = "hdmv_pgs_subtitle"


class PGSCodecAlt(PGSCodec):
  """
  PGS subtitle codec alternate.
  """

  codec_name = "hdmv_pgs_subtitle"


class SSACodec(SubtitleCodec):
  """
  SSA (SubStation Alpha) subtitle.
  """

  codec_name = "ass"
  ffmpeg_codec_name = "ass"
  ffprobe_codec_name = "ass"


class SSACodecAlt(SSACodec):
  """
  SSA (SubStation Alpha) subtitle.
  """

  codec_name = "ssa"


class SubRip(SubtitleCodec):
  """
  SubRip subtitle.
  """

  codec_name = "subrip"
  ffmpeg_codec_name = "subrip"
  ffprobe_codec_name = "subrip"


class DVBSub(SubtitleCodec):
  """
  DVB subtitles.
  """

  codec_name = "dvbsub"
  ffmpeg_codec_name = "dvbsub"
  ffprobe_codec_name = "dvb_subtitle"


class DVDSub(SubtitleCodec):
  """
  DVD subtitles.
  """

  codec_name = "dvdsub"
  ffmpeg_codec_name = "dvdsub"
  ffprobe_codec_name = "dvd_subtitle"


class DVDSubAlt(DVDSub):
  """
  DVD subtitles alternate.
  """

  codec_name = "dvd_subtitle"


audio_codec_list = [
  AudioNullCodec,
  AudioCopyCodec,
  VorbisCodec,
  AacCodec,
  Mp3Codec,
  Mp2Codec,
  FdkAacCodec,
  FAacCodec,
  EAc3Codec,
  Ac3Codec,
  DtsCodec,
  FlacCodec,
  OpusCodec,
  PCMS24LECodec,
  PCMS16LECodec,
  TrueHDCodec,
]

video_codec_list = [
  VideoNullCodec,
  VideoCopyCodec,
  TheoraCodec,
  H263Codec,
  H264Codec,
  H264CodecAlt,
  H264QSVCodec,
  H264VAAPICodec,
  H264VulkanCodec,
  H264VulkanCodecAlt,
  OMXH264Codec,
  VideotoolboxEncH264,
  NVEncH264Codec,
  NVEncH264CodecCuda,
  H264V4l2m2mCodec,
  H265Codec,
  H265QSVCodecAlt,
  H265QSVCodec,
  H265CodecAlt,
  H265QSVCodecPatched,
  H265VAAPICodec,
  H265VAAPICodecAlt,
  H265VulkanCodec,
  H265VulkanCodecAlt,
  VideotoolboxEncH265,
  NVEncH265Codec,
  NVEncH265CodecAlt,
  NVEncH265CodecPatched,
  H265V4l2m2mCodec,
  NVEncH265CodecCuda,
  NVEncH265CodecCudaAlt,
  DivxCodec,
  Vp8Codec,
  Vp9Codec,
  Vp9QSVCodec,
  Vp9QSVAltCodec,
  FlvCodec,
  Mpeg1Codec,
  Mpeg2Codec,
  AV1Codec,
  SVTAV1Codec,
  RAV1ECodec,
  AV1QSVCodec,
  AV1VAAPICodec,
  AV1VulkanCodec,
  AV1VulkanCodecAlt,
  NVEncAV1Codec,
]

subtitle_codec_list = [SubtitleNullCodec, SubtitleCopyCodec, MOVTextCodec, SrtCodec, SSACodec, SSACodecAlt, SubRip, DVDSub, DVBSub, DVDSubAlt, WebVTTCodec, PGSCodec, PGSCodecAlt]

attachment_codec_list = [AttachmentCopyCodec]

decoder_list = [H264CuvidDecoder, H264V4l2m2mDecoder, H265CuvidDecoder, H265V4l2m2mDecoder]
