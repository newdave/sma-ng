"""
SMA-NG File Naming Engine

Template-based file renaming after conversion. Gathers data from:
1. Sonarr/Radarr API (preferred, if available)
2. FFprobe + guessit + TMDB metadata (fallback)

Default templates follow Sonarr/Radarr naming conventions.
"""

import logging
import os
import re
from datetime import datetime

try:
  import requests as _requests
except ImportError:
  _requests = None

# Sonarr/Radarr token grammar: {<prefix>Token Name<:fmt><suffix>}. The prefix and
# suffix are literal non-alphanumeric text written only when the token has a value:
#   {[Token]} {(Token)} {-Token} { Token} {Token:00}
# and one bracket may span two tokens: {[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}
_TOKEN_RE = re.compile(
  r"\{"
  r"(?P<pre>[^A-Za-z0-9{}]*)"
  r"(?P<key>[A-Za-z0-9](?:[^{}:]*[A-Za-z0-9])?)"
  r"(?P<fmt>:[^{}\[\]()]*?)?"
  r"(?P<suf>[^A-Za-z0-9{}:]*)"
  r"\}"
)
_EMPTY_BRACKETS_RE = re.compile(r"\[\]")
_EMPTY_PARENS_RE = re.compile(r"\(\)")
_MULTI_SPACE_RE = re.compile(r"\s{2,}")

# Codec display names
VIDEO_CODEC_DISPLAY = {
  "h264": "x264",
  "x264": "x264",
  "avc": "x264",
  "h265": "x265",
  "x265": "x265",
  "hevc": "x265",
  "av1": "AV1",
  "vp9": "VP9",
  "mpeg4": "XviD",
  "msmpeg4v2": "XviD",
  "msmpeg4v3": "XviD",
  "mpeg2video": "MPEG2",
  "vc1": "VC1",
}

AUDIO_CODEC_DISPLAY = {
  "aac": "AAC",
  "ac3": "AC3",
  "eac3": "EAC3",
  "dts": "DTS",
  "truehd": "TrueHD",
  "flac": "FLAC",
  "mp3": "MP3",
  "opus": "Opus",
  "vorbis": "Vorbis",
  "pcm_s16le": "PCM",
  "pcm_s24le": "PCM",
  "dts-hd ma": "DTS-HD MA",
  "dts-hd hra": "DTS-HD HRA",
}

AUDIO_CHANNELS_DISPLAY = {
  1: "1.0",
  2: "2.0",
  3: "2.1",
  6: "5.1",
  7: "6.1",
  8: "7.1",
}

# Resolution labels as Sonarr/Radarr spell them inside quality names (Bluray-2160p)
QUALITY_MAP = {
  (7600, 99999): "4320p",
  (3800, 7599): "2160p",
  (1900, 3799): "1080p",
  (1260, 1899): "720p",
  (0, 1259): "SD",
}

# guessit source -> source prefix of the Sonarr/Radarr quality name (Bluray-2160p, WEBDL-1080p)
SOURCE_MAP = {
  "bluray": "Bluray",
  "blu-ray": "Bluray",
  "ultra hd blu-ray": "Bluray",
  "bdrip": "Bluray",
  "brrip": "Bluray",
  "web-dl": "WEBDL",
  "webdl": "WEBDL",
  "web": "WEBDL",
  "webrip": "WEBRip",
  "web-rip": "WEBRip",
  "hdtv": "HDTV",
  "pdtv": "PDTV",
  "dsr": "DSR",
  "dvdrip": "DVDRip",
  "dvd": "DVD",
  "remux": "Remux",
}

# guessit source + other 'Rip' combinations that change the display name
_RIP_SOURCE_MAP = {"web": "WEBRip", "dvd": "DVDRip"}

# Video codec tokens as written in release names
_SOURCE_CODEC_RE = re.compile(r"(?<![A-Za-z0-9])(h[.\s]?26[45]|x26[45]|hevc|avc|av1|xvid|divx)(?![A-Za-z0-9])", re.IGNORECASE)

# classify_hdr() class -> Sonarr/Radarr {MediaInfo VideoDynamicRangeType} value
HDR_DISPLAY = {
  "hdr10": "HDR10",
  "hdr10plus": "HDR10Plus",
  "hlg": "HLG",
  "dolby_vision": "DV",
}
# Dolby Vision with a base-layer fallback is "DV HDR10" / "DV HLG" in arr names
_DV_FALLBACK_DISPLAY = {"smpte2084": "DV HDR10", "arib-std-b67": "DV HLG"}

_HDR_CLASS_TRANSFERS = {"smpte2084": "hdr10", "arib-std-b67": "hlg"}


def classify_hdr(video):
  """Return the dynamic-range class of a probed video stream (None-safe).

  One of ``sdr``, ``hdr10``, ``hdr10plus``, ``dolby_vision`` or ``hlg``.
  Dolby Vision comes from the container's DOVI configuration record
  (``dv_profile``) or Dolby Vision frame side data; HDR10+ from SMPTE 2094-40
  dynamic-metadata frame side data. Both are only visible when the probe
  exposes them, otherwise such a stream is reported as plain ``hdr10``.
  This is separate from ``HDR_DISPLAY``, which only feeds file names.
  """
  if video is None:
    return None
  framedata = video.framedata or {}
  side_types = [str(x.get("side_data_type", "")).lower() for x in framedata.get("side_data_list") or [] if isinstance(x, dict)]
  if isinstance(getattr(video, "dv_profile", None), int) or any("dolby vision" in t for t in side_types):
    return "dolby_vision"
  transfer = (framedata.get("color_transfer", "") or (video.color or {}).get("transfer", "") or "").lower()
  hdr = _HDR_CLASS_TRANSFERS.get(transfer, "sdr")
  if hdr == "hdr10" and any("smpte2094-40" in t or "hdr10+" in t for t in side_types):
    return "hdr10plus"
  return hdr


# Default naming templates: the TRaSH Sonarr 'default' and Radarr 'plex-tmdb' formats Recyclarr syncs
DEFAULT_TV_TEMPLATE = "{Series CleanTitleWithoutYear} {(Series Year)} - S{season:00}E{episode:00} - {Episode CleanTitle:90} {[Custom Formats]}{[Quality Full]}{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}{[MediaInfo VideoDynamicRangeType]}{[Mediainfo VideoCodec]}{-Release Group}"
DEFAULT_TV_AIRDATE_TEMPLATE = "{Series CleanTitleWithoutYear} {(Series Year)} - {Air-Date} - {Episode CleanTitle:90} {[Custom Formats]}{[Quality Full]}{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}{[MediaInfo VideoDynamicRangeType]}{[Mediainfo VideoCodec]}{-Release Group}"
DEFAULT_MOVIE_TEMPLATE = "{Movie CleanTitle} {(Release Year)} {tmdb-{TmdbId}} - {edition-{Edition Tags}} {[MediaInfo 3D]}{[Custom Formats]}{[Quality Full]}{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}{[MediaInfo VideoDynamicRangeType]}{[Mediainfo VideoCodec]}{-Release Group}"

# Characters unsafe for filenames
UNSAFE_CHARS = re.compile(r'[<>:"/\\|?*]')

# Air date in a release name: YYYY-MM-DD with a consistent separator drawn
# from the set commonly used by release names (hyphen, dot, underscore, space).
_AIR_DATE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})([-._ ])(\d{2})\2(\d{2})(?!\d)")


def extract_air_date(text):
  """Extract an air date from a filename and normalize to YYYY-MM-DD.

  Accepts hyphen/dot/underscore/space separators (consistent within one
  date). Returns None when no plausible date is present.
  """
  for m in _AIR_DATE_RE.finditer(text or ""):
    candidate = "%s-%s-%s" % (m.group(1), m.group(3), m.group(4))
    try:
      datetime.strptime(candidate, "%Y-%m-%d")
    except ValueError:
      continue
    return candidate
  return None


_TRAILING_YEAR_RE = re.compile(r"\s*\(\d{4}\)\s*$")


def strip_trailing_year(title, year=None):
  """Drop a trailing ' (YYYY)' only when it repeats ``year``, so the year is not doubled in titleyear.

  Without a known year, or with a different one, the title is returned unchanged
  (Sonarr's TitleYear rule): the year may be what disambiguates the series.
  Other parenthetical text always stays.
  """
  title = title or ""
  if not year:
    return title
  m = _TRAILING_YEAR_RE.search(title)
  if not m or m.group(0).strip() != "(%s)" % year:
    return title
  stripped = title[: m.start()]
  return stripped if stripped.strip() else title


def sanitize_filename(name):
  """Remove characters unsafe for filenames."""
  name = UNSAFE_CHARS.sub("", name)
  name = name.strip(". ")
  return name


def _get_quality_label(width):
  """Get quality label from video width."""
  for (lo, hi), label in QUALITY_MAP.items():
    if lo <= width <= hi:
      return label
  return "SD"


def _get_source(guess_data):
  """Extract source type from guessit data."""
  source = guess_data.get("source", "")
  other = guess_data.get("other", "") or []
  flags = {o.lower() for o in ([other] if isinstance(other, str) else other) if isinstance(o, str)}
  if isinstance(source, str) and source:
    key = source.lower()
    # guessit reports WEBRip as source 'Web' + other 'Rip'; DVDRip likewise.
    if "rip" in flags and key in _RIP_SOURCE_MAP:
      return _RIP_SOURCE_MAP[key]
    if "remux" in flags and key in ("blu-ray", "bluray", "ultra hd blu-ray"):
      return "Remux"
    return SOURCE_MAP.get(key, source)
  if not source and "remux" in flags:
    return "Remux"
  return ""


# Words that guessit may mis-classify as a release group when they are
# actually fragments of quality/source tags (e.g. 'Hybrid Resolution').
_BOGUS_RELEASE_GROUPS = frozenset(
  [
    "resolution",
    "hybrid",
    "remux",
    "repack",
    "proper",
    "remastered",
    "extended",
    "theatrical",
    "bluray",
    "blu-ray",
    "web",
    "webrip",
    "web-dl",
    "webdl",
    "hdtv",
    "pdtv",
    "dvdrip",
    "dvd",
  ]
)


def _get_release_group(guess_data):
  """Extract release group from guessit data, filtering known false positives."""
  rg = guess_data.get("release_group", "") or ""
  if rg.lower() in _BOGUS_RELEASE_GROUPS:
    return ""
  return rg


class NamingData:
  """Container for all data needed to build a filename."""

  def __init__(self):
    # Common
    self.quality = ""  # e.g., '1080p'
    self.quality_full = ""  # e.g., 'HDTV-1080p'
    self.source = ""  # e.g., 'HDTV', 'BluRay', 'WEB-DL'
    self.video_codec = ""  # e.g., 'x265'
    self.audio_codec = ""  # e.g., 'EAC3'
    self.audio_channels = ""  # e.g., '5.1'
    self.hdr = ""  # e.g., 'HDR'
    self.release_group = ""  # e.g., 'MeGusta'
    self.tmdbid = ""  # e.g., '63770'
    self.edition = ""  # e.g., 'Remastered'

    # TV
    self.series_title = ""
    self.series_year = ""
    self.series_titleyear = ""
    self.series_type = ""  # Sonarr seriesType: 'standard', 'daily', 'anime'
    self.season = 0
    self.episode = 0
    self.episodes = []
    self.episode_title = ""
    self.episode_cleantitle = ""
    self.air_date = ""  # YYYY-MM-DD for airdate-based episodes
    self.episode_substituted = False  # TMDB air-date remap replaced the arr episode number

    # Movie
    self.movie_title = ""
    self.movie_cleantitle = ""
    self.movie_year = ""

  def from_mediainfo(self, info, guess_data=None):
    """Populate from FFprobe MediaInfo and optional guessit data."""
    if info.video:
      width = info.video.video_width or 0
      self.quality = _get_quality_label(width)
      codec_name = (info.video.codec or "").lower()
      self.video_codec = VIDEO_CODEC_DISPLAY.get(codec_name, codec_name.upper())

      # HDR detection, spelled like the arr VideoDynamicRangeType token
      hdr_class = classify_hdr(info.video)
      self.hdr = HDR_DISPLAY.get(hdr_class or "", "")
      if hdr_class == "dolby_vision":
        transfer = (info.video.framedata.get("color_transfer", "") or (info.video.color or {}).get("transfer", "") or "").lower()
        self.hdr = _DV_FALLBACK_DISPLAY.get(transfer, self.hdr)

    if info.audio and len(info.audio) > 0:
      audio = info.audio[0]
      codec_name = (audio.codec or "").lower()
      profile = (audio.profile or "").lower()
      if "atmos" in profile:
        self.audio_codec = "TrueHD Atmos" if "truehd" in codec_name else "EAC3 Atmos"
      elif codec_name == "dts" and "ma" in profile:
        self.audio_codec = "DTS-HD MA"
      else:
        self.audio_codec = AUDIO_CODEC_DISPLAY.get(codec_name, codec_name.upper())
      channels = audio.audio_channels or 0
      self.audio_channels = AUDIO_CHANNELS_DISPLAY.get(channels, "%d.0" % channels if channels else "")

    if guess_data:
      self.source = _get_source(guess_data)
      self.release_group = _get_release_group(guess_data)
      edition = guess_data.get("edition", "") or ""
      self.edition = " ".join(edition) if isinstance(edition, list) else str(edition)

    self.quality_full = ("%s-%s" % (self.source, self.quality)) if self.source else self.quality

  def keep_source_codec(self, source_name):
    """Keep the codec token written in the source name when it names the output codec family.

    Call this only when the video stream is copied (see ``video_is_copy``): the
    probed codec only says h264/hevc, so a stream copy would otherwise be
    renamed [h264] -> [x264]. A real re-encode must keep the probed token.
    A source token the display map spells specially (AV1) is normalised through it.
    """
    if not self.video_codec:
      return
    for m in _SOURCE_CODEC_RE.finditer(os.path.basename(source_name or "")):
      token = m.group(1)
      display = VIDEO_CODEC_DISPLAY.get(token.lower().replace(".", "").replace(" ", ""))
      if display == self.video_codec:
        self.video_codec = display if token.lower() == "av1" else token
        return

  def from_tagdata(self, tagdata):
    """Populate from TMDB Metadata object."""
    if not tagdata:
      return

    from resources.metadata import MediaType

    if tagdata.mediatype == MediaType.TV:
      year = ""
      if hasattr(tagdata, "showdata") and tagdata.showdata:
        first_air = tagdata.showdata.get("first_air_date", "")
        if first_air and len(first_air) >= 4:
          year = first_air[:4]
      self.series_title = strip_trailing_year(tagdata.showname, year)
      self.series_year = year
      self.series_titleyear = "%s (%s)" % (self.series_title, year) if year else self.series_title
      self.season = int(tagdata.season or 0)
      self.episode = int(tagdata.episode or 0)
      self.episodes = sorted(tagdata.episodes) if getattr(tagdata, "episodes", None) else [self.episode]
      self.episode_title = tagdata.title or ""
      self.episode_cleantitle = sanitize_filename(self.episode_title)
      # Metadata sets .date to the episode air date; keep it as a fallback
      # for the airdate template. Strict checks keep Mock/None values out.
      date = getattr(tagdata, "date", None)
      if isinstance(date, str):
        self.air_date = extract_air_date(date) or self.air_date
      self.episode_substituted = getattr(tagdata, "episode_substituted", False) is True
    elif tagdata.mediatype == MediaType.Movie:
      date = getattr(tagdata, "date", "") or ""
      self.movie_year = date[:4] if len(date) >= 4 else ""
      self.movie_title = strip_trailing_year(tagdata.title, self.movie_year)
      self.movie_cleantitle = sanitize_filename(self.movie_title)

    # Common to both TV and Movie
    if getattr(tagdata, "tmdbid", None):
      self.tmdbid = str(tagdata.tmdbid)

  def from_sonarr(self, instance, filepath, log):
    """Try to get naming data from Sonarr API. Returns True on success."""
    return self._from_arr_api(instance, filepath, "sonarr", log)

  def from_radarr(self, instance, filepath, log):
    """Try to get naming data from Radarr API. Returns True on success."""
    return self._from_arr_api(instance, filepath, "radarr", log)

  def _from_arr_api(self, instance, filepath, arr_type, log):
    """Query Sonarr/Radarr /api/v3/parse for naming and quality data."""
    if not _requests or not instance or not instance.get("apikey"):
      return False
    try:
      ssl = instance.get("ssl", False)
      protocol = "https://" if ssl else "http://"
      base_url = protocol + instance["host"] + ":" + str(instance["port"]) + instance.get("webroot", "")
      headers = {"X-Api-Key": instance["apikey"], "User-Agent": "SMA-NG naming"}
      r = _requests.get(base_url + "/api/v3/parse", headers=headers, params={"title": os.path.basename(filepath)}, timeout=10)
      data = r.json()
    except Exception:
      log.debug("Failed to query %s API for naming data" % arr_type)
      return False

    try:
      self._apply_arr_quality(data)
      if arr_type == "sonarr":
        self._apply_sonarr_data(data, log)
      else:
        self._apply_radarr_data(data, log)
      return True
    except Exception:
      return False

  def _apply_arr_quality(self, data):
    """Extract quality/source/release-group from a Sonarr or Radarr parse response.

    Both arrs nest them under ``parsedEpisodeInfo`` / ``parsedMovieInfo``; the
    quality ``name`` (``Bluray-2160p``) is exactly what the arr renders for
    ``{Quality Full}``.
    """
    parsed = data.get("parsedMovieInfo") or data.get("parsedEpisodeInfo") or {}
    q = (parsed.get("quality") or {}).get("quality") or {}
    resolution = q.get("resolution")
    if isinstance(resolution, int) and resolution > 0:
      self.quality = "%dp" % resolution
    if parsed.get("releaseGroup"):
      self.release_group = parsed["releaseGroup"]
    name = q.get("name") or ""
    if name and name.lower() != "unknown":
      self.source = name.split("-", 1)[0] if "-" in name else self.source
      self.quality_full = name
    else:
      self.quality_full = ("%s-%s" % (self.source, self.quality)) if self.source else self.quality

  def _apply_sonarr_data(self, data, log):
    """Apply Sonarr parse response fields to this NamingData instance."""
    if data.get("series"):
      series = data["series"]
      self.series_type = series.get("seriesType", "") or ""
      year = series.get("year")
      if year:  # don't overwrite a known year with 0 or None
        self.series_year = str(year)
      self.series_title = strip_trailing_year(series.get("title", self.series_title), self.series_year)
      self.series_titleyear = "%s (%s)" % (self.series_title, self.series_year) if self.series_year else self.series_title

    if data.get("episodes"):
      eps = data["episodes"]
      prev_season, prev_episode = self.season, self.episode
      season, episode = eps[0].get("seasonNumber"), eps[0].get("episodeNumber")
      if isinstance(season, int):
        self.season = season
      if isinstance(episode, int):
        self.episode = episode
      self.episodes = sorted(ep.get("episodeNumber") for ep in eps if isinstance(ep.get("episodeNumber"), int))
      titles = [ep.get("title", "") for ep in eps if ep.get("title")]
      self.episode_title = " / ".join(titles) if titles else self.episode_title
      self.episode_cleantitle = sanitize_filename(self.episode_title)
      # Prefer Sonarr's airDate; fall back to what we already have
      air = eps[0].get("airDate", "") or eps[0].get("air_date", "")
      if air:
        self.air_date = air
      if prev_season and (prev_season, prev_episode) != (self.season, self.episode):
        log.info(
          "Sonarr numbering overrides earlier S%02dE%02d with S%02dE%02d for %s (airDate %s)" % (prev_season, prev_episode, self.season, self.episode, self.series_title, self.air_date or "n/a")
        )

    ep_display = "-E".join("%02d" % e for e in self.episodes) if self.episodes else "%02d" % self.episode
    log.debug("Got naming data from Sonarr: %s S%02dE%s" % (self.series_title, self.season, ep_display))

  def _apply_radarr_data(self, data, log):
    """Apply Radarr parse response fields to this NamingData instance."""
    if data.get("movie"):
      movie = data["movie"]
      year = movie.get("year")
      if year:  # don't overwrite a known year with 0 or None
        self.movie_year = str(year)
      self.movie_title = strip_trailing_year(movie.get("title", self.movie_title), self.movie_year)
      self.movie_cleantitle = sanitize_filename(self.movie_title)
      if not self.tmdbid and movie.get("tmdbId"):
        self.tmdbid = str(movie["tmdbId"])
    edition = (data.get("parsedMovieInfo") or {}).get("edition")
    if edition:
      self.edition = edition

    log.debug("Got naming data from Radarr: %s (%s)" % (self.movie_title, self.movie_year))


def apply_template(template, data):
  """
  Apply a naming template with NamingData.

  Template syntax:
  - {token} - required, blank if missing
  - {token:00} - zero-padded number
  - {[token]} - optional bracket-wrapped section (omitted if token is empty)
  - {-token} - optional dash-prefixed (omitted if token is empty)
  - { token} - optional space-prefixed (omitted if token is empty)
  - {[tokenA}{ tokenB]} - one bracket spanning two tokens (arr audio form)

  Supported tokens:
  TV: Series TitleYear, season, episode, Episode CleanTitle, Episode Title
  Movie: Movie Title, Movie CleanTitle, Release Year
  Common: Quality, Quality Full, Source, VideoCodec, AudioCodec, AudioChannels,
          VideoDynamicRangeType, ReleaseGroup, Custom Formats, Air-Date
  """
  token_map = {
    "series titleyear": data.series_titleyear,
    "series title": data.series_title,
    "series cleantitlewithoutyear": sanitize_filename(data.series_title),
    "series year": data.series_year,
    "season": data.season,
    "episode": data.episodes if len(data.episodes) > 1 else data.episode,
    "episode title": data.episode_title,
    "episode cleantitle": data.episode_cleantitle,
    "movie title": data.movie_title,
    "movie cleantitle": data.movie_cleantitle,
    "release year": data.movie_year,
    "quality": data.quality,
    "quality full": data.quality_full,
    "source": data.source,
    "videocodec": data.video_codec,
    "mediainfo videocodec": data.video_codec,
    "audiocodec": data.audio_codec,
    "mediainfo audiocodec": data.audio_codec,
    "audiochannels": data.audio_channels,
    "mediainfo audiochannels": data.audio_channels,
    "videodynamicrangetype": data.hdr,
    "mediainfo videodynamicrangetype": data.hdr,
    "releasegroup": data.release_group,
    "release group": data.release_group,
    "custom formats": "",  # Not available without Sonarr/Radarr
    "air-date": data.air_date,
    "airdate": data.air_date,
    "tmdbid": data.tmdbid,
    # Plex/Radarr id and edition tags are literal braces: {tmdb-693} {edition-Remastered}
    "tmdb-id": ("{tmdb-%s}" % data.tmdbid) if data.tmdbid else "",
    "edition-tag": ("{edition-%s}" % data.edition) if data.edition else "",
  }

  def _apply_format(val, fmt):
    if isinstance(val, list):
      sorted_eps = sorted(val)
      first = _apply_format(sorted_eps[0], fmt)
      if len(sorted_eps) == 1:
        return first
      last = _apply_format(sorted_eps[-1], fmt)
      return "%s-E%s" % (first, last)
    if not fmt:
      return str(val)
    fmt_spec = fmt[1:]  # strip the ":"
    if all(c == "0" for c in fmt_spec) and len(fmt_spec) > 0:
      pad = len(fmt_spec)
      if isinstance(val, int):
        return str(val).zfill(pad)
      elif isinstance(val, str) and val.isdigit():
        return val.zfill(pad)
    elif fmt_spec.isdigit():
      return str(val)[: int(fmt_spec)]
    return str(val)

  def _replace(m):
    # Prefix and suffix are written only around a non-empty value (0 counts as a value).
    val = token_map.get(m.group("key").strip().lower(), "")
    if not val and val != 0:
      return ""
    return m.group("pre") + _apply_format(val, m.group("fmt")) + m.group("suf")

  # Pre-process Radarr/Plex-style nested-brace tokens.
  # {tmdb-{TmdbId}}  → {tmdb-id}     renders as {tmdb-NNNNN} or ""
  # {edition-{...}}  → {edition-tag} renders as {edition-Remastered} or ""
  # {[...3D...]}     → ""           no 3D data
  # other {x-{y}}    → ""           unknown nested token
  template = re.sub(r"\{tmdb-\{[^}]+\}\}", "{tmdb-id}", template)
  template = re.sub(r"\{edition-\{[^}]+\}\}", "{edition-tag}", template)
  template = re.sub(r"\{\[[^\]]*3[Dd][^\]]*\]\}", "", template)
  template = re.sub(r"\{[^{}]+-\{[^}]+\}\}", "", template)

  result = _TOKEN_RE.sub(_replace, template)
  result = _EMPTY_BRACKETS_RE.sub("", result)
  result = _EMPTY_PARENS_RE.sub("", result)
  result = _MULTI_SPACE_RE.sub(" ", result)
  result = result.strip(" -")

  return sanitize_filename(result)


def rename_file(filepath, new_name, log=None):
  """
  Rename a file, preserving directory and extension.

  Args:
      filepath: Current absolute path to file
      new_name: New filename (without extension)
      log: Optional logger

  Returns:
      New absolute path, or original path if rename fails
  """
  log = log or logging.getLogger(__name__)
  directory = os.path.dirname(filepath)
  ext = os.path.splitext(filepath)[1]
  new_path = os.path.join(directory, new_name + ext)

  if new_path == filepath:
    log.debug("Filename unchanged, skipping rename.")
    return filepath

  if os.path.exists(new_path):
    log.warning("Target filename already exists: %s" % new_path)
    return filepath

  try:
    _rename_no_clobber(filepath, new_path)
  except FileExistsError:
    log.warning("Target filename already exists: %s" % new_path)
    return filepath
  except OSError:
    log.exception("Failed to rename file")
    return filepath

  log.info("Renamed: %s -> %s" % (os.path.basename(filepath), os.path.basename(new_path)))
  _rename_sidecars(filepath, new_path, log)
  return new_path


_SIDECAR_EXTS = (".srt", ".ass", ".vtt", ".sub", ".idx")
_SIDECAR_SUFFIX_RE = re.compile(r"^(?:\.[A-Za-z0-9-]{1,10}){0,2}$")


def _rename_no_clobber(src, dst):
  """Rename *src* to *dst*, raising FileExistsError instead of overwriting.

  Uses a hard link + unlink so an existing *dst* is never replaced. On
  filesystems without hard-link support, falls back to creating *dst*
  exclusively (O_EXCL) and renaming over that placeholder.
  """
  try:
    os.link(src, dst)
  except FileExistsError:
    raise
  except OSError:
    fd = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.close(fd)
    try:
      os.rename(src, dst)
    except OSError:
      try:
        os.unlink(dst)
      except OSError:
        pass
      raise
    return
  os.unlink(src)


def _rename_sidecars(old_path, new_path, log):
  """Rename subtitle sidecars (same stem, optional language suffix) next to a renamed media file."""
  directory = os.path.dirname(old_path)
  old_stem = os.path.splitext(os.path.basename(old_path))[0]
  new_stem = os.path.splitext(os.path.basename(new_path))[0]
  try:
    names = os.listdir(directory or ".")
  except OSError:
    return
  for name in names:
    base, ext = os.path.splitext(name)
    if ext.lower() not in _SIDECAR_EXTS or not base.startswith(old_stem):
      continue
    if not _SIDECAR_SUFFIX_RE.match(base[len(old_stem) :]):
      continue
    src = os.path.join(directory, name)
    dst = os.path.join(directory, new_stem + base[len(old_stem) :] + ext)
    if src == dst:
      continue
    try:
      _rename_no_clobber(src, dst)
      log.info("Renamed sidecar: %s -> %s" % (name, os.path.basename(dst)))
    except FileExistsError:
      log.warning("Sidecar target already exists, left in place: %s" % dst)
    except OSError:
      log.exception("Failed to rename sidecar %s" % name)


def video_is_copy(options):
  """Return True when the conversion options copy the video stream."""
  video = (options or {}).get("video")
  if not isinstance(video, dict):
    return False
  return (video.get("action") or ("copy" if video.get("codec") == "copy" else "")) == "copy"


def generate_name(filepath, info, tagdata, settings, guess_data=None, log=None, lookup_path=None, video_copied=False, original=None):
  """
  Generate a new filename using the naming template.

  Tries Sonarr/Radarr API first, falls back to local data.

  Args:
      filepath: Current file path (used for extension; may be a temp output path)
      info: MediaInfo from FFprobe
      tagdata: TMDB Metadata object (or None)
      settings: ReadSettings instance
      guess_data: Optional guessit result dict
      log: Optional logger
      lookup_path: Path used for Sonarr/Radarr API path-prefix matching.  When
          the output file is in a temp directory (e.g. output-directory), pass
          the original *input* path here so the configured instance path
          prefixes resolve correctly.
      original: Original release filename (the one guessit parsed); its codec token wins over lookup_path.
      video_copied: True when the video stream is copied; only then is the codec
          token written in the source name kept (h264 stays h264, not x264).

  Returns:
      New filename (without extension), or None if naming disabled
  """
  log = log or logging.getLogger(__name__)

  if not getattr(settings, "naming_enabled", False):
    return None

  from resources.metadata import MediaType

  is_tv = tagdata and tagdata.mediatype == MediaType.TV
  template = settings.naming_tv_template if is_tv else settings.naming_movie_template

  data = NamingData()

  # Populate from local sources
  data.from_mediainfo(info, guess_data)
  data.from_tagdata(tagdata)
  if video_copied:
    data.keep_source_codec(original or lookup_path or filepath)

  # Use lookup_path for API matching when the output file is in a temp dir
  api_path = lookup_path or filepath

  # Try Sonarr/Radarr API for richer naming data
  api_success = False
  from resources.mediamanager import matching_arr_instances

  arr_kind = "sonarr" if is_tv else "radarr"
  arr_method = data.from_sonarr if is_tv else data.from_radarr
  for instance, _kind in matching_arr_instances(api_path, settings, kinds=(arr_kind,)):
    api_success = arr_method(instance, api_path, log)
    if api_success:
      break

  if not api_success:
    log.debug("Using local data for naming (no API match)")

  # Guard: air-date-based episodes must never use the standard SxxExx
  # template — the resulting names are unmatchable on re-import.  Signals:
  #   - episode 0: TMDB placeholder for an air-date episode it can't number.
  #   - Sonarr reports the series as 'daily' (late-night/news shows whose
  #     Sonarr episode numbers, e.g. S24E2510, don't exist on TMDB).
  #   - Metadata remapped the episode number via air-date matching, proving
  #     the arr and TMDB numbering schemes disagree.
  #   - The title is a TMDB placeholder ("Episode NNNN"), the source
  #     filename carries an air date, and the series type is unknown — the
  #     numbering is untrustworthy.  When Sonarr affirmed the series as
  #     'standard' or 'anime', "Episode N" may be the real title (common on
  #     international shows) and SxxExx stays authoritative.
  # Use the airdate template, sourcing the date from Sonarr data, TMDB tag
  # data, or the filename.  If no date is available at all, skip the rename
  # entirely rather than produce "S11E00 - Episode 0".
  _placeholder = re.compile(r"^[Ee]pisode\s+\d+$")
  filename_date = extract_air_date(os.path.basename(lookup_path or filepath))
  is_airdate_episode = is_tv and (
    data.episode == 0 or data.series_type == "daily" or data.episode_substituted or (not data.series_type and bool(_placeholder.match(data.episode_title or "")) and bool(filename_date))
  )
  if is_airdate_episode:
    # Air date may already be set from Sonarr or TMDB; fall back to filename.
    if not data.air_date and filename_date:
      data.air_date = filename_date
    if not data.air_date:
      log.warning(
        "Air-date episode with no air date — skipping rename for (%s)",
        os.path.basename(lookup_path or filepath),
      )
      return None
    # Clear placeholder titles so they don't appear in the output filename.
    # TMDB falls back to "Episode <n>" when it has no real title.
    if not data.episode_title or _placeholder.match(data.episode_title):
      data.episode_title = ""
      data.episode_cleantitle = ""
    airdate_template = getattr(settings, "naming_tv_airdate_template", DEFAULT_TV_AIRDATE_TEMPLATE)
    new_name = apply_template(airdate_template, data)
    if new_name:
      return new_name
    log.warning(
      "Airdate template produced empty result for (%s), skipping rename",
      os.path.basename(lookup_path or filepath),
    )
    return None

  new_name = apply_template(template, data)
  if not new_name:
    log.warning("Naming template produced empty result, skipping rename")
    return None

  return new_name
