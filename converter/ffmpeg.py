#!/usr/bin/env python3
"""
FFprobe/FFmpeg wrapper for SMA-NG.

Provides MediaFormatInfo, MediaStreamInfo, and MediaInfo data classes for
parsing FFprobe output, and the FFMpeg class for invoking FFmpeg conversions
with progress reporting.
"""

import codecs
import json
import locale
import logging
import os
import os.path
import re
import signal
from subprocess import PIPE, Popen, TimeoutExpired
from typing import overload

from converter.avcodecs import BaseCodec, video_codec_list

log = logging.getLogger(__name__)

console_encoding = locale.getencoding() or "UTF-8"

STDERR_CHUNK = 4096

# Retained ffmpeg stderr for error reporting: the head keeps the banner, input and stream-mapping
# lines; the tail keeps the failure itself. Progress lines in between are the only thing dropped.
STDERR_HEAD_CHARS = 64 * 1024
STDERR_TAIL_CHARS = 192 * 1024
STDERR_TRUNCATED_MARKER = "\n[... ffmpeg stderr truncated ...]\n"


class _BoundedCapture:
  """Accumulate text, keeping only a bounded head and tail."""

  def __init__(self, head_chars=STDERR_HEAD_CHARS, tail_chars=STDERR_TAIL_CHARS):
    self.head_chars = head_chars
    self.tail_chars = tail_chars
    self.head = ""
    self.tail = ""
    self.dropped = False
    self.seen = False

  def add(self, text):
    if not text:
      return
    self.seen = True
    if len(self.head) < self.head_chars:
      room = self.head_chars - len(self.head)
      self.head += text[:room]
      text = text[room:]
    if text:
      self.tail += text
      if len(self.tail) > 2 * self.tail_chars:
        self.tail = self.tail[-self.tail_chars :]
        self.dropped = True

  def text(self):
    tail = self.tail
    if len(tail) > self.tail_chars:
      tail = tail[-self.tail_chars :]
      self.dropped = True
    return self.head + (STDERR_TRUNCATED_MARKER if self.dropped else "") + tail


STRICT = {"very": 2, "strict": 1, "normal": 0, "unofficial": -1, "experimental": -2}


class FFMpegError(Exception):
  """Raised when FFmpeg or FFprobe cannot be located or executed."""


class TerminatedBySignal(BaseException):
  """Raised by manual.py's SIGTERM handler to unwind a running conversion.

  Derives from BaseException so ``except Exception`` fallbacks do not
  swallow it or retry the next fallback tier.
  """


class FFMpegConvertError(Exception):
  def __init__(self, message, cmd, output, details=None, pid=0, returncode=None):
    """
    @param    message: Error message.
    @type     message: C{str}

    @param    cmd: Full command string used to spawn ffmpeg.
    @type     cmd: C{str}

    @param    output: Full stdout output from the ffmpeg command.
    @type     output: C{str}

    @param    details: Optional error details.
    @type     details: C{str}
    """
    super().__init__(message)

    self.message = message
    self.cmd = cmd
    self.output = output
    self.details = details
    self.pid = pid
    self.returncode = returncode

  def __repr__(self):
    error = self.details if self.details else self.message
    return '<FFMpegConvertError error="%s", pid=%s, cmd="%s">' % (error, self.pid, self.cmd)

  def __str__(self):
    return self.__repr__()


class MediaFormatInfo:
  """
  Describes the media container format. The attributes are:
    * format - format (short) name (eg. "ogg")
    * fullname - format full (descriptive) name
    * bitrate - total bitrate (bps)
    * duration - media duration in seconds
    * filesize - file size
  """

  def __init__(self):
    self.format = None
    self.fullname = None
    self.bitrate = None
    self.duration = None
    self.filesize = None
    self.metadata = {}

  def parse_ffprobe(self, key, val):
    """
    Parse raw ffprobe output (key=value).
    """
    if key == "format_name":
      self.format = val
    elif key == "format_long_name":
      self.fullname = val
    elif key == "bit_rate":
      self.bitrate = MediaStreamInfo.parse_float(val, None)
    elif key == "duration":
      self.duration = MediaStreamInfo.parse_float(val, None)
    elif key == "size":
      self.size = MediaStreamInfo.parse_float(val, None)

    if key.startswith("TAG:"):
      key = key.split("TAG:")[1].lower()
      value = val.lower().strip()
      self.metadata[key] = value

  def __repr__(self):
    if self.duration is None:
      return "MediaFormatInfo(format=%s)" % self.format
    return "MediaFormatInfo(format=%s, duration=%.2f)" % (self.format, self.duration)


class MediaStreamInfo:
  """
  Describes one stream inside a media file. The general
  attributes are:
    * index - stream index inside the container (0-based)
    * type - stream type, either 'audio' or 'video'
    * codec - codec (short) name (e.g "vorbis", "theora")
    * codec_tag - container codec tag (e.g. "avc1", "tmcd", "text")
    * codec_desc - codec full (descriptive) name
    * duration - stream duration in seconds
    * map - stream index for ffmpeg mapping
    * metadata - optional metadata associated with a video or audio stream
    * bitrate - stream bitrate in bytes/second
    * attached_pic - (0, 1 or None) is stream a poster image? (e.g. in mp3)
    * fps - average frames per second
  Video-specific attributes are:
    * video_width - width of video in pixels
    * dv_profile - Dolby Vision profile from the container's DOVI
      configuration record, or None when the container signals none
    * video_height - height of video in pixels
    * sample_aspect_ratio - pixel aspect ratio as reported by ffprobe
      (e.g. "1:1", "135:136"), or None when not reported
    * extradata_size - codec extradata size in bytes (e.g. the hvcC record
      of an HEVC stream), or None when ffprobe does not report it
  Audio-specific attributes are:
    * audio_channels - the number of channels in the stream
    * audio_samplerate - sample rate (Hz)
  """

  def __init__(self):
    self.index = None
    self.type = None
    self.codec = None
    self.codec_tag = None
    self.codec_desc = None
    self.duration = None
    self.bitrate = None
    self.video_width = None
    self.video_height = None
    self.sample_aspect_ratio = None
    self.extradata_size = None
    self.fps = None
    self.video_level = None
    self.pix_fmt = None
    self.profile = None
    self.audio_channels = None
    self.audio_samplerate = None
    self.dv_profile = None
    self.attached_pic = None
    self.field_order = None
    self.metadata = {}
    self.disposition = {}
    self.color = {}
    self.framedata = {}

  @property
  def json(self):
    """Return a JSON-serialisable dict summarising the stream.

    Common keys are 'index' and 'codec'. Audio streams additionally include
    channels, samplerate, language, and disposition. Video streams include
    pix_fmt, profile, fps, framedata, dimensions, level, and field_order.
    Subtitle streams include disposition and language. Attachment streams
    include filename and mimetype.
    """
    language = self.metadata.get("language", "und")
    out = {"index": self.index, "codec": self.codec}

    if self.bitrate:
      out["bitrate"] = self.bitrate

    if self.type == "audio":
      out["channels"] = self.audio_channels
      out["samplerate"] = self.audio_samplerate
      out["language"] = language
      out["disposition"] = self.dispostr
    elif self.type == "video":
      out["pix_fmt"] = self.pix_fmt
      out["profile"] = self.profile
      out["fps"] = self.fps
      out["framedata"] = self.framedata
      if self.video_width and self.video_height:
        out["dimensions"] = "%dx%d" % (self.video_width, self.video_height)
      if self.video_level:
        out["level"] = self.video_level
      out["field_order"] = self.field_order
    elif self.type == "subtitle":
      out["disposition"] = self.dispostr
      out["language"] = language
    elif self.type == "attachment":
      out["filename"] = self.metadata.get("filename")
      out["mimetype"] = self.metadata.get("mimetype")
    return out

  @property
  def dispostr(self):
    """Return the stream's disposition as a signed string (e.g. '+default-forced').

    Iterates over known BaseCodec.DISPOSITIONS flags. Flags that are set
    (truthy) contribute '+<flag>' and flags that are unset contribute
    '-<flag>'. Flags absent from the parsed disposition dict are skipped.
    """
    disposition = ""
    for k in self.disposition:
      if k in BaseCodec.DISPOSITIONS:
        if self.disposition[k]:
          disposition += "+" + k
        else:
          disposition += "-" + k
    return disposition

  @overload
  @staticmethod
  def parse_float(val, default: None) -> float | None: ...
  @overload
  @staticmethod
  def parse_float(val, default: float = ...) -> float: ...
  @staticmethod
  def parse_float(val, default: float | None = 0.0) -> float | None:
    """Convert val to float, returning default on failure."""
    try:
      return float(val)
    except Exception:
      return default

  @overload
  @staticmethod
  def parse_int(val, default: None) -> int | None: ...
  @overload
  @staticmethod
  def parse_int(val, default: int = ...) -> int: ...
  @staticmethod
  def parse_int(val, default: int | None = 0) -> int | None:
    """Convert val to int, returning default on failure."""
    try:
      return int(val)
    except Exception:
      return default

  @staticmethod
  def parse_bool(val, default=False):
    """Convert val to bool, returning default on failure."""
    try:
      return bool(val)
    except Exception:
      return default

  def parse_ffprobe(self, key, val):
    """
    Parse raw ffprobe output (key=value).
    """

    if key == "index":
      self.index = self.parse_int(val)
    elif key == "codec_type":
      self.type = val
    elif key == "codec_name":
      self.codec = val.lower()
    elif key == "codec_tag_string":
      self.codec_tag = val.lower()
    elif key == "codec_long_name":
      self.codec_desc = val
    elif key == "duration":
      self.duration = self.parse_float(val)
    elif key == "bit_rate":
      self.bitrate = self.parse_int(val, None)
    elif key == "width":
      self.video_width = self.parse_int(val)
    elif key == "height":
      self.video_height = self.parse_int(val)
    elif key == "sample_aspect_ratio":
      # ffprobe reports "N/A" or "0:1" when the stream carries no PAR.
      self.sample_aspect_ratio = val if val and ":" in val and not val.startswith("0:") else None
    elif key == "extradata_size":
      self.extradata_size = self.parse_int(val, None)
    elif key == "channels":
      self.audio_channels = self.parse_int(val)
    elif key == "sample_rate":
      self.audio_samplerate = self.parse_int(val)
    elif key == "dv_profile":
      # From the stream's "DOVI configuration record" side data: the container
      # signals Dolby Vision (MP4 dvcC/dvvC box, Matroska block addition mapping).
      self.dv_profile = self.parse_int(val)
    elif key == "DISPOSITION:attached_pic":
      self.attached_pic = self.parse_int(val)
    elif key == "profile":
      self.profile = val.lower().replace(" ", "")
    elif key == "DISPOSITION:forced":
      self.forced = self.parse_bool(self.parse_int(val))
    elif key == "DISPOSITION:default":
      self.default = self.parse_bool(self.parse_int(val))
    elif key.lower().startswith("tag:bps"):
      self.bitrate = self.bitrate or self.parse_int(val, None)

    if self.bitrate and self.bitrate < 1000:
      self.bitrate = None

    if key.startswith("TAG:"):
      key = key.split("TAG:")[1].lower()
      if key in ["title"]:
        value = val.strip()
      else:
        value = val.lower().strip()
      self.metadata[key] = value

    if key.startswith("DISPOSITION:"):
      key = key.split("DISPOSITION:")[1].lower()
      value = val.lower().strip()
      self.disposition[key] = self.parse_bool(self.parse_int(value))

    if self.type == "audio":
      if key == "avg_frame_rate":
        if "/" in val:
          n, d = val.split("/")
          n = self.parse_float(n)
          d = self.parse_float(d)
          if n > 0.0 and d > 0.0:
            self.fps = float(n) / float(d)
        elif "." in val:
          self.fps = self.parse_float(val)

    if self.type == "video":
      if key == "r_frame_rate":
        if "/" in val:
          n, d = val.split("/")
          n = self.parse_float(n)
          d = self.parse_float(d)
          if n > 0.0 and d > 0.0:
            self.fps = float(n) / float(d)
        elif "." in val:
          self.fps = self.parse_float(val)
      elif key == "level":
        self.video_level = self.parse_float(val)
        try:
          codec_class = next(x for x in video_codec_list if x.ffprobe_codec_name == self.codec)
          self.video_level = codec_class.codec_specific_level_conversion(self.video_level)
        except Exception:
          pass
      elif key == "pix_fmt":
        self.pix_fmt = val.lower()
      elif key == "field_order":
        self.field_order = val.lower()
      elif key == "color_range":
        self.color["range"] = val.lower()
      elif key == "color_space":
        self.color["space"] = val.lower()
      elif key == "color_transfer":
        self.color["transfer"] = val.lower()
      elif key == "color_primaries":
        self.color["primaries"] = val.lower()

  def __repr__(self):
    d = ""
    metadata_str = ["%s=%s" % (key, value) for key, value in self.metadata.items()]
    metadata_str = ", ".join(metadata_str)

    if self.type == "audio":
      d = "type=%s, codec=%s, channels=%s, rate=%s" % (self.type, self.codec, self.audio_channels, self.audio_samplerate)
    elif self.type == "video":
      d = "type=%s, codec=%s, width=%s, height=%s, fps=%s" % (self.type, self.codec, self.video_width, self.video_height, self.fps)
    elif self.type == "subtitle":
      d = "type=%s, codec=%s" % (self.type, self.codec)
    if self.bitrate is not None:
      d += ", bitrate=%s" % self.bitrate

    if self.metadata:
      value = "MediaStreamInfo(%s, %s)" % (d, metadata_str)
    else:
      value = "MediaStreamInfo(%s)" % d

    return value


COVER_ART_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")

# Still-image codecs that only appear as video streams when they carry cover
# art: flagged attached_pic, or demoted to a real video track (mp4v tag, no
# disposition) by an older "-map 0" repair remux.
COVER_ART_VIDEO_CODECS = frozenset({"mjpeg", "png", "bmp", "gif", "webp", "tiff"})


KNOWN_STREAM_TYPES = frozenset({"video", "audio", "subtitle", "attachment", "data"})
UNKNOWN_CODECS = frozenset({"", "none", "unknown"})


def is_unknown_stream(stream):
  """True when FFprobe could not classify the stream (unknown codec_type) or
  identify its codec. Such streams are never copied to any output."""
  return stream.type not in KNOWN_STREAM_TYPES or (stream.codec or "") in UNKNOWN_CODECS


def is_cover_art_attachment(stream):
  """True when an attachment stream is an image (cover art) rather than e.g. a font."""
  mimetype = str(stream.metadata.get("mimetype", "")).lower()
  filename = str(stream.metadata.get("filename", "")).lower()
  return mimetype.startswith("image/") or filename.endswith(COVER_ART_EXTENSIONS)


class MediaInfo:
  """
  Information about media object, as parsed by ffprobe.
  The attributes are:
    * format - a MediaFormatInfo object
    * streams - a list of MediaStreamInfo objects
    * path - path to file
  """

  def __init__(self, posters_as_video=True):
    """
    :param posters_as_video: Take poster images (mainly for audio files) as
        A video stream, defaults to True
    """
    self.format = MediaFormatInfo()
    self.posters_as_video = posters_as_video
    self.streams = []
    self.framedata = []
    self.path = None
    # Chapter count, only when probe() was called with chapters=True; None otherwise.
    self.chapters: int | None = None

  @property
  def json(self):
    """Return a JSON-serialisable dict summarising format and all streams.

    Keys: 'format', 'format-fullname', 'video' (from the first video
    stream), 'audio' (list), 'subtitle' (list), 'attachment' (list).
    """
    return {
      "format": self.format.format,
      "format-fullname": self.format.fullname,
      "filename": os.path.basename(self.path) if self.path else None,
      "video": self.video.json if self.video else None,
      "audio": [x.json for x in self.audio],
      "subtitle": [x.json for x in self.subtitle],
      "attachment": [x.json for x in self.attachment],
    }

  def parse_ffprobe(self, raw):
    """
    Parse raw ffprobe output.
    """
    in_format = False
    current_stream = None

    for line in raw.split("\n"):
      line = line.strip()
      if line == "":
        continue
      if line == "[STREAM]":
        current_stream = MediaStreamInfo()
      elif line == "[/STREAM]":
        if current_stream is not None and current_stream.type:
          self.streams.append(current_stream)
        current_stream = None
      elif line == "[FORMAT]":
        in_format = True
      elif line == "[/FORMAT]":
        in_format = False
      elif "=" in line:
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if current_stream:
          current_stream.parse_ffprobe(k, v)
        elif in_format:
          self.format.parse_ffprobe(k, v)

  def __repr__(self):
    return "MediaInfo(format=%s, streams=%s)" % (repr(self.format), repr(self.streams))

  def _primary_video(self, include_posters):
    videos = [s for s in self.streams if s.type == "video" and not is_unknown_stream(s) and (include_posters or not s.attached_pic)]
    for s in videos:
      if s.codec not in COVER_ART_VIDEO_CODECS:
        return s
    return videos[0] if videos else None

  @property
  def video(self):
    """
    Primary video stream, or None if there are no video streams.

    A still-image stream (cover art) is only returned when the file has no
    real picture, e.g. a genuine MJPEG movie or, with posters_as_video, an
    audio file's poster.
    """
    return self._primary_video(self.posters_as_video)

  @property
  def cover_art(self):
    """
    Every artwork stream SMA must drop: attached pictures, still-image video
    streams other than the primary picture (posters demoted to a real video
    track) and image attachments. Font attachments are not artwork.
    """
    primary = self._primary_video(False)
    return [s for s in self.streams if (s.type == "video" and s is not primary and (s.attached_pic or s.codec in COVER_ART_VIDEO_CODECS)) or (s.type == "attachment" and is_cover_art_attachment(s))]

  @property
  def posters(self):
    """All streams flagged as attached pictures (poster images)."""
    return [s for s in self.streams if s.attached_pic]

  @property
  def unknown(self):
    """Streams FFprobe could not classify or identify (see is_unknown_stream)."""
    return [s for s in self.streams if is_unknown_stream(s)]

  def _of_type(self, kind):
    return [s for s in self.streams if s.type == kind and not is_unknown_stream(s)]

  @property
  def audio(self):
    """
    All audio streams with an identified codec
    """
    return self._of_type("audio")

  @property
  def subtitle(self):
    """
    All subtitle streams with an identified codec
    """
    return self._of_type("subtitle")

  @property
  def attachment(self):
    """
    All attachment streams with an identified codec
    """
    return self._of_type("attachment")


def file_url(path):
  """Return *path* as an absolute ``file:`` URL ffmpeg/ffprobe treat strictly as a file.

  A bare name containing ``:`` can be read as a protocol (``concat:``, ``http:``)
  and one starting with ``-`` as an option. ``file:`` plus an absolute path is
  neither. Already-prefixed values pass through, so the call is idempotent.
  """
  path = str(path)
  if os.name == "nt" or path.startswith("file:"):
    return path
  return "file:" + os.path.abspath(path)


def _strip_file_prefix(path):
  return path[len("file:") :] if str(path).startswith("file:") else path


class FFMpeg:
  """
  FFMPeg wrapper object, takes care of calling the ffmpeg binaries,
  passing options and parsing the output.

  >>> f = FFMpeg()
  """

  CODECS_LINE_RE = re.compile(r"^ ([A-Z.]{6}) ([^ \=]+) +(.+)$", re.M)
  CODECS_DECODERS_RE = re.compile(r" \(decoders: ([^)]+)\)")
  CODECS_ENCODERS_RE = re.compile(r" \(encoders: ([^)]+)\)")
  # Seconds a probe/capability query may run before the child is killed. Generous
  # because first reads on slow NFS/SMB mounts routinely take minutes.
  PROBE_TIMEOUT = 600

  DECODER_SYNONYMS = {"mpeg1video": "mpeg1", "mpeg2video": "mpeg2"}

  def __init__(self, ffmpeg_path=None, ffprobe_path=None):
    """
    Initialize a new FFMpeg wrapper object. Optional parameters specify
    the paths to ffmpeg and ffprobe utilities.
    """

    def which(name):
      path = os.environ.get("PATH", os.defpath)
      for d in path.split(os.pathsep):
        fpath = os.path.join(d, name)
        if os.path.exists(fpath) and os.access(fpath, os.X_OK):
          return fpath
      return None

    if ffmpeg_path is None:
      ffmpeg_path = "ffmpeg"

    if ffprobe_path is None:
      ffprobe_path = "ffprobe"

    if "/" not in ffmpeg_path:
      ffmpeg_path = which(ffmpeg_path) or ffmpeg_path
    if "/" not in ffprobe_path:
      ffprobe_path = which(ffprobe_path) or ffprobe_path

    self.ffmpeg_path = ffmpeg_path
    self.ffprobe_path = ffprobe_path

    if not os.path.exists(self.ffmpeg_path):
      raise FFMpegError("ffmpeg binary not found: " + self.ffmpeg_path)

    if not os.path.exists(self.ffprobe_path):
      raise FFMpegError("ffprobe binary not found: " + self.ffprobe_path)

  def _capability(self, key, cmds, parse):
    """Run a capability query once per instance and cache the parsed result.

    A failing or hung binary degrades to the parse of empty output (an empty
    capability set) with one warning, and the failure is not cached, so a later
    access retries once ffmpeg recovers.
    """
    cache = self.__dict__.setdefault("_capability_cache", {})
    if key in cache:
      return cache[key]
    try:
      raw = self._get_stdout(cmds)
    except FFMpegError as e:
      log.warning("FFmpeg capability query %s failed (%s); treating as empty", key, e)
      return parse("")
    cache[key] = parse(raw)
    return cache[key]

  @property
  def codecs(self):
    """Return a dict mapping codec names to their encoder/decoder lists.

    Queries ffprobe -codecs and parses the output into a dict of the form
    {codec_name: {'encoders': [...], 'decoders': [...]}}. Where a codec is
    its own encoder or decoder, its name appears in the respective list.
    """

    def parse(raw_output):
      raw_codecs = {line_match.group(2): (line_match.group(1), line_match.group(3)) for line_match in self.CODECS_LINE_RE.finditer(raw_output)}
      codecs: dict = {}
      for codec, coders in raw_codecs.items():
        decoders_match = self.CODECS_DECODERS_RE.search(coders[1])
        encoders_match = self.CODECS_ENCODERS_RE.search(coders[1])
        self_encoder = [codec] if coders[0][1] == "E" else []
        self_decoder = [codec] if coders[0][0] == "D" else []
        codecs[codec] = dict(decoders=(decoders_match and decoders_match.group(1).split()) or self_decoder, encoders=(encoders_match and encoders_match.group(1).split()) or self_encoder)
      return codecs

    return self._capability("codecs", [self.ffprobe_path, "-hide_banner", "-codecs"], parse)

  @property
  def hwaccels(self):
    """Return a list of hardware acceleration method names supported by FFmpeg."""
    return self._capability("hwaccels", [self.ffmpeg_path, "-hide_banner", "-hwaccels"], lambda raw: [h.strip() for h in raw.split("\n")[1:] if h.strip()])

  @property
  def bsfs(self):
    """Return the set of bitstream filter names in the FFmpeg build (probed once)."""
    return self._capability("bsfs", [self.ffmpeg_path, "-hide_banner", "-bsfs"], lambda raw: {line.strip() for line in raw.split("\n") if line.strip() and not line.strip().endswith(":")})

  @property
  def encoders(self):
    """Return a list of all encoder names available in the FFmpeg build."""
    return self._capability("encoders", [self.ffmpeg_path, "-hide_banner", "-encoders"], lambda raw: [m.group(2) for m in self.CODECS_LINE_RE.finditer(raw)])

  @property
  def decoders(self):
    """Return a list of all decoder names available in the FFmpeg build."""
    return self._capability("decoders", [self.ffmpeg_path, "-hide_banner", "-decoders"], lambda raw: [m.group(2) for m in self.CODECS_LINE_RE.finditer(raw)])

  @property
  def pix_fmts(self):
    """Return a dict mapping pixel format names to their maximum bit depth.

    Queries ffmpeg -pix_fmts and parses the bit-depth field (which may be
    a hyphen-separated list of per-component depths) into the maximum value.
    """

    def parse(raw):
      formats = {}
      for f in [f.strip() for f in raw.split("\n")[8:] if f.strip()]:
        frmt = [x for x in f.split(" ") if x]
        if len(frmt) == 5:
          formats[str(frmt[1])] = max([int(b) for b in frmt[4].split("-")])
      return formats

    return self._capability("pix_fmts", [self.ffmpeg_path, "-hide_banner", "-pix_fmts"], parse)

  def hwaccel_decoder(self, video_codec, hwaccel):
    """Return the FFmpeg decoder name for hardware-accelerated decoding.

    Combines the codec name (mapped through DECODER_SYNONYMS if necessary)
    with the hwaccel name, e.g. 'h264' + 'cuvid' -> 'h264_cuvid'.
    """
    source_codec = self.DECODER_SYNONYMS.get(video_codec, video_codec)
    return f"{source_codec}_{hwaccel}"

  def encoder_formats(self, encoder):
    """Return the list of pixel formats supported by the named encoder.

    Parses the 'Supported pixel formats:' line from ffmpeg -h encoder=<name>.
    Returns an empty list if the encoder is not found or has no format list.
    """
    prefix = "Supported pixel formats:"
    try:
      raw = self._get_stdout([self.ffmpeg_path, "-hide_banner", "-h", "encoder=%s" % encoder])
    except FFMpegError as e:
      log.warning("FFmpeg encoder query for %s failed (%s); treating as empty", encoder, e)
      return []
    formatline = next((line.strip() for line in raw.split("\n")[1:] if line and line.strip().startswith(prefix)), "")
    formats = formatline.split(":")
    return formats[1].strip().split(" ") if formats and len(formats) > 1 else []

  def decoder_formats(self, decoder):
    """Return the list of pixel formats supported by the named decoder.

    Parses the 'Supported pixel formats:' line from ffmpeg -h decoder=<name>.
    Returns an empty list if the decoder is not found or has no format list.
    """
    prefix = "Supported pixel formats:"
    try:
      raw = self._get_stdout([self.ffmpeg_path, "-hide_banner", "-h", "decoder=%s" % decoder])
    except FFMpegError as e:
      log.warning("FFmpeg decoder query for %s failed (%s); treating as empty", decoder, e)
      return []
    formatline = next((line.strip() for line in raw.split("\n")[1:] if line and line.strip().startswith(prefix)), "")
    formats = formatline.split(":")
    return formats[1].strip().split(" ") if formats and len(formats) > 1 else []

  @staticmethod
  def _stop_child(p, grace=5):
    """Terminate ffmpeg process *p*, escalating to SIGKILL after *grace* seconds. Never raises."""
    try:
      if p.poll() is None:
        p.terminate()
        try:
          p.wait(timeout=grace)
        except Exception:
          p.kill()
          p.wait(timeout=grace)
    except Exception:
      pass

  @staticmethod
  def _spawn(cmds):
    clean_cmds = []
    try:
      for cmd in cmds:
        clean_cmds.append(str(cmd))
      cmds = clean_cmds
    except KeyboardInterrupt:
      raise
    except Exception:
      raise FFMpegError("There was an error making all command line parameters a string")
    return Popen(cmds, shell=False, stdin=PIPE, stdout=PIPE, stderr=PIPE, close_fds=(os.name != "nt"), startupinfo=None)

  def _get_stdout(self, cmds, timeout=None, check=True):
    """
    Return the decoded stdout output for the command.

    The child is killed and FFMpegError raised after *timeout* seconds
    (default PROBE_TIMEOUT) so a stalled NFS/SMB read cannot block a worker
    forever. With *check*, a non-zero exit that produced no output raises
    FFMpegError; non-zero exits that still printed data are tolerated because
    ffprobe reports damaged files that way yet prints usable stream info.
    """
    p = self._spawn(cmds)
    try:
      stdout_data, _stderr = p.communicate(timeout=timeout or self.PROBE_TIMEOUT)
    except TimeoutExpired:
      p.kill()
      p.communicate()
      raise FFMpegError("%s timed out after %ds" % (os.path.basename(str(cmds[0])), timeout or self.PROBE_TIMEOUT))
    if check and p.returncode and not stdout_data:
      raise FFMpegError("%s exited with code %s" % (os.path.basename(str(cmds[0])), p.returncode))
    return stdout_data.decode(console_encoding, errors="ignore")

  def framedata(self, fname):
    """Return frame-level metadata for the first video frame of fname.

    Uses ffprobe with -show_frames and -read_intervals %+#1 to extract
    color_space, color_primaries, color_transfer, side_data_list, and
    pix_fmt from the first video frame. Returns the parsed dict, or raises
    FFMpegError if the frame data cannot be obtained.
    """
    try:
      stdout_data = self._get_stdout(
        [
          self.ffprobe_path,
          "-hide_banner",
          "-loglevel",
          "warning",
          "-select_streams",
          "v:0",
          "-print_format",
          "json",
          "-show_frames",
          "-read_intervals",
          "%+#1",
          "-show_entries",
          "frame=color_space,color_primaries,color_transfer,side_data_list,pix_fmt",
          "-probesize",
          "50M",
          "-analyzeduration",
          "100M",
          "-i",
          file_url(fname),
        ]
      )
      return json.loads(stdout_data)["frames"][0]
    except KeyboardInterrupt:
      raise
    except Exception:
      raise FFMpegError("Unable to obtain FFMPEG framedata")

  def probe(self, fname, posters_as_video=True, framedata=True, chapters=False):
    """
    Examine the media file and determine its format and media streams.
    Returns the MediaInfo object, or None if the specified file is
    not a valid media file.

    >>> info = FFMpeg().probe('test1.ogg')
    >>> info.format
    'ogg'
    >>> info.duration
    33.00
    >>> info.video.codec
    'theora'
    >>> info.video.width
    720
    >>> info.video.height
    400
    >>> info.audio.codec
    'vorbis'
    >>> info.audio.channels
    2
    :param posters_as_video: Take poster images (mainly for audio files) as
        A video stream, defaults to True
    :param framedata: Read the primary video stream's first-frame side data
        (HDR mastering/light levels) with a second ffprobe pass. Callers that
        only need the stream layout (repair, library audit) pass False.
    :param chapters: Also fetch the chapter count (``info.chapters``) in the
        same ffprobe pass. Callers that don't need it (most of them) leave
        this False to skip the extra output.
    """

    if not os.path.exists(fname):
      return None

    info = MediaInfo(posters_as_video)
    info.path = fname

    cmd = [self.ffprobe_path, "-show_format", "-show_streams", "-show_entries", "stream_tags:format_tags"]
    if chapters:
      cmd.append("-show_chapters")
    cmd.append(file_url(fname))
    # check=False: a damaged file makes ffprobe exit non-zero with empty output,
    # which stays the documented "not a valid media file" (None) result.
    stdout_data = self._get_stdout(cmd, check=False)
    info.parse_ffprobe(stdout_data)
    if chapters:
      info.chapters = stdout_data.count("[CHAPTER]")

    if not info.format.format and len(info.streams) == 0:
      return None

    try:
      if framedata and info.video is not None:
        info.video.framedata = self.framedata(fname)
    except KeyboardInterrupt:
      raise
    except Exception:
      pass

    return info

  def generateCommands(self, outfile, opts, preopts=None, postopts=None):
    """Build and return the complete FFmpeg command list.

    Assembles [ffmpeg_path] + preopts + opts + postopts, applies minstrict
    deduplication, then appends ['-y', outfile] for a real output file or
    ['-f', 'null', '-'] for a null sink (when outfile is falsy).
    """
    # -nostdin: the child never reads the (unused) stdin pipe, so it cannot
    # block on or react to stray terminal input. Inputs become file: URLs.
    cmds = [self.ffmpeg_path, "-nostdin"]
    if preopts:
      cmds.extend(preopts)

    cmds.extend(FFMpeg._file_inputs(FFMpeg._ensure_cuda_frames(preopts, opts)))
    if postopts:
      cmds.extend(postopts)

    self.minstrict(cmds)

    if outfile:
      cmds.extend(["-y", file_url(outfile)])
    else:
      cmds.extend(["-f", "null", "-"])
    return cmds

  @staticmethod
  def _file_inputs(opts):
    """Rewrite every ``-i <path>`` input in *opts* to an absolute ``file:`` URL."""
    opts = list(opts)
    for i, tok in enumerate(opts[:-1]):
      if tok == "-i":
        opts[i + 1] = file_url(opts[i + 1])
    return opts

  @staticmethod
  def _ensure_cuda_frames(preopts, opts):
    """Upload frames before ``scale_cuda`` when the input is not on the GPU.

    ``scale_cuda`` only accepts CUDA frames. They exist only when the decoder
    runs with ``-hwaccel_output_format cuda``; after a software-decode fallback,
    or with no hwaccel configured, the filter would fail. Insert
    ``hwupload_cuda`` in front of it in that case (repair, do not fail).
    """
    opts = list(opts)
    pre = list(preopts or [])
    cuda_frames = any(pre[i] == "-hwaccel_output_format" and pre[i + 1] == "cuda" for i in range(len(pre) - 1))
    if cuda_frames:
      return opts
    for i, tok in enumerate(opts[:-1]):
      if tok not in ("-vf", "-filter:v"):
        continue
      chain = opts[i + 1]
      if "hwupload_cuda" in chain or not re.search(r"(^|,)scale_cuda(=|,|$)", chain):
        continue
      opts[i + 1] = re.sub(r"(^|,)scale_cuda(=|,|$)", lambda m: m.group(1) + "hwupload_cuda," + "scale_cuda" + m.group(2), chain, count=1)
    return opts

  def minstrict(self, cmds):
    """
    Ensure that only one -strict parameter ends up in the final
    command and use the least strict option specified
    """
    if cmds.count("-strict") > 1:
      strictmin = max(STRICT.values())
      indices = []
      for index, cmd in enumerate(cmds):
        if cmd == "-strict":
          svalue = cmds[index + 1]
          try:
            svalue = int(svalue)
          except Exception:
            svalue = STRICT.get(svalue, strictmin)
          strictmin = min((svalue, strictmin))
          indices.extend([index, index + 1])
      indices = sorted(indices, reverse=True)
      for idx in indices:
        if idx < len(cmds):
          cmds.pop(idx)
      cmds.extend(["-strict", str(strictmin)])

  def convert(self, outfile, opts, timeout=10, preopts=None, postopts=None):
    """
    Convert the source media (infile) according to specified options
    (a list of ffmpeg switches as strings) and save it to outfile.

    Convert returns a generator that needs to be iterated to drive the
    conversion process. The generator will periodically yield timecode
    of currently processed part of the file (ie. at which second in the
    content is the conversion process currently).

    The optional timeout argument specifies how long should the operation
    be blocked in case ffmpeg gets stuck and doesn't report back. See
    the documentation in Converter.convert() for more details about this
    option.

    >>> conv = FFMpeg().convert('test.ogg', '/tmp/output.mp3',
    ...    ['-acodec libmp3lame', '-vn'])
    >>> for timecode, debug in conv:
    ...    pass # can be used to inform the user about conversion progress

    """
    if os.name == "nt":
      timeout = 0
      if outfile and len(outfile) > 260:
        outfile = "\\\\?\\" + outfile

    infile = opts[opts.index("-i") + 1]

    if not os.path.exists(_strip_file_prefix(infile)):
      raise FFMpegError("Input file doesn't exist: " + infile)

    cmds = self.generateCommands(outfile, opts, preopts, postopts)

    yield 0, cmds

    if timeout:

      def on_sigalrm(*_):
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        raise Exception("timed out while waiting for ffmpeg")

      signal.signal(signal.SIGALRM, on_sigalrm)

    try:
      p = self._spawn(cmds)
    except OSError:
      raise FFMpegError("Error while calling ffmpeg binary")

    if p.stderr is None:
      raise FFMpegError("ffmpeg subprocess has no stderr handle")

    yielded = False
    buf = ""
    capture = _BoundedCapture()
    decoder = codecs.getincrementaldecoder(console_encoding)(errors="replace")
    pat = re.compile(r"time=([0-9.:]+) ")
    try:
      while True:
        if timeout:
          signal.alarm(timeout)

        ret = p.stderr.read1(STDERR_CHUNK)  # type: ignore[attr-defined]  # returns what is available; read(n) would block for n bytes
        if isinstance(ret, str):
          ret = ret.encode(console_encoding, errors="ignore")

        if timeout:
          signal.alarm(0)

        if not ret:
          # For small or very fast jobs, ffmpeg may never output a '\r'.  When EOF is reached, yield if we haven't yet.
          capture.add(decoder.decode(b"", final=True))
          if not yielded:
            yielded = True
            yield 10, ""
          break

        decoded = decoder.decode(ret)

        capture.add(decoded)
        buf += decoded
        while "\r" in buf:
          line, buf = buf.split("\r", 1)

          tmp = pat.findall(line)
          if len(tmp) == 1:
            timespec = tmp[0]
            if ":" in timespec:
              timecode = 0
              for part in timespec.split(":"):
                timecode = 60 * timecode + float(part)
            else:
              timecode = float(tmp[0])
            yielded = True
            debug = line.strip()
            debug = debug if debug.startswith("frame") else ""
            yield timecode, debug
        if len(buf) > STDERR_TAIL_CHARS:
          buf = buf[-STDERR_TAIL_CHARS:]  # no "\r" seen (e.g. -nostats): keep the pending line bounded
    except BaseException as interrupt:
      # SIGTERM/SIGINT (or generator close) mid-encode: do not orphan ffmpeg. Stop it and
      # hand the captured stderr to the caller so it can write the stderr sidecar.
      self._stop_child(p)
      if not isinstance(interrupt, GeneratorExit):
        interrupt.cmd = " ".join(cmds)  # type: ignore[attr-defined]
        interrupt.output = capture.text()  # type: ignore[attr-defined]
      raise

    if timeout:
      signal.signal(signal.SIGALRM, signal.SIG_DFL)

    p.communicate()  # wait for process to exit

    total_output = capture.text()
    if not capture.seen:
      raise FFMpegError("Error while calling ffmpeg binary")

    cmd = " ".join(cmds)
    if p.returncode != 0:
      # Use the last non-empty line of output as the error detail.
      last_line = next((l for l in reversed(total_output.split("\n")) if l.strip()), "")
      raise FFMpegConvertError("Exited with code %d" % p.returncode, cmd, total_output, last_line, pid=p.pid, returncode=p.returncode)
