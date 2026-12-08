"""Tests for MediaProcessor audio handling: samplerate/channel caps, Atmos and audio stream processing."""

from unittest.mock import MagicMock, patch

import pytest

from converter.ffmpeg import MediaInfo
from resources.mediaprocessor import _AudioPlan
from tests.mediaprocessor.helpers import _make_mp


class TestIsAudioStreamAtmos:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_atmos_detected(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", profile="atmos")
    assert mp.isAudioStreamAtmos(stream) is True

  def test_non_atmos(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio", profile="lc")
    assert mp.isAudioStreamAtmos(stream) is False

  def test_no_profile(self, make_stream):
    mp = self._make_processor()
    stream = make_stream(type="audio")
    stream.profile = None
    assert not mp.isAudioStreamAtmos(stream)


class TestGetDefaultAudioLanguage:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_dict_options_with_default(self):
    mp = self._make_processor()
    options = {"audio": [{"disposition": "+default-forced", "language": "eng"}, {"disposition": "-default-forced", "language": "fra"}]}
    assert mp.getDefaultAudioLanguage(options) == "eng"

  def test_dict_options_no_default(self):
    mp = self._make_processor()
    options = {"audio": [{"disposition": "-default-forced", "language": "eng"}]}
    assert mp.getDefaultAudioLanguage(options) is None

  def test_mediainfo_options(self, make_stream):
    mp = self._make_processor()
    info = MediaInfo()
    s = make_stream(type="audio", disposition={"default": True, "forced": False})
    s.metadata = {"language": "jpn"}
    info.streams.append(s)
    assert mp.getDefaultAudioLanguage(info) == "jpn"


class TestCapAudioSamplerate:
  """`_cap_audio_samplerate` lowers the output samplerate when the chosen
  encoder doesn't support the source rate (libfdk_aac / opus → 48 kHz)."""

  def test_aac_resamples_96k_source(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("aac", 96000, None) == 48000

  def test_libfdk_aac_resamples_192k_source(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("libfdk_aac", 192000, None) == 48000

  def test_opus_resamples_88k_source(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("opus", 88200, None) == 48000

  def test_aac_passes_through_48k(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("aac", 48000, None) is None

  def test_aac_passes_through_44k(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("aac", 44100, None) is None

  def test_copy_codec_no_resample(self):
    mp = _make_mp()
    assert mp._cap_audio_samplerate("copy", 96000, None) is None

  def test_unknown_codec_passthrough(self):
    mp = _make_mp()
    # eac3, flac etc handle high sample rates natively
    assert mp._cap_audio_samplerate("eac3", 96000, None) is None

  def test_caps_current_samplerate_too(self):
    # If something already configured 96k for asample, still cap.
    mp = _make_mp()
    assert mp._cap_audio_samplerate("aac", 96000, 96000) == 48000


class TestCapAudioChannels:
  """`_cap_audio_channels` clamps the output channel count when the chosen
  encoder can't handle it (native ac3/eac3/dca top out at 5.1). Prevents the
  "Specified channel layout '7.1' is not supported by the eac3 encoder"
  encoder-init failure on 7.1 sources re-encoded under a max-channels: 0
  profile."""

  def test_eac3_caps_71_source_to_6(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("eac3", 8) == 6

  def test_ac3_caps_71_source_to_6(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("ac3", 8) == 6

  def test_dts_caps_71_source_to_6(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("dts", 8) == 6

  def test_dca_encoder_name_caps_to_6(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("dca", 8) == 6

  def test_eac3_passes_through_51(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("eac3", 6) == 6

  def test_eac3_passes_through_stereo(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("eac3", 2) == 2

  def test_copy_codec_not_capped(self):
    mp = _make_mp()
    assert mp._cap_audio_channels("copy", 8) == 8

  def test_none_codec_not_capped(self):
    mp = _make_mp()
    assert mp._cap_audio_channels(None, 8) == 8

  def test_aac_not_capped(self):
    # native aac handles 7.1 natively; only the AC-3/DTS family is limited
    mp = _make_mp()
    assert mp._cap_audio_channels("aac", 8) == 8


class TestAdaptiveStrictExperimentalAudio:
  """`_build_preopts_postopts` adds `-strict experimental` once for mp4
  outputs that mux audio codecs ffmpeg considers experimental in MP4."""

  def _mp(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.settings.hwdevices = {}
    mp.settings.preopts = []
    mp.settings.postopts = []
    mp.getCodecFromOptions = lambda a, info: a["codec"]
    mp.isDolbyVision = MagicMock(return_value=False)
    mp.setAcceleration = MagicMock(return_value=([], None))
    return mp

  def _info(self):
    info = MagicMock()
    info.video.codec = "h264"
    info.video.framedata = {}
    return info

  def test_truehd_adds_strict_experimental(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [{"codec": "truehd"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert postopts.count("-strict") == 1
    assert "experimental" in postopts

  def test_opus_adds_strict_experimental(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [{"codec": "opus"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert "-strict" in postopts
    assert "experimental" in postopts

  def test_dts_adds_strict_experimental(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [{"codec": "dts"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert "-strict" in postopts

  def test_strict_not_added_for_aac(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [{"codec": "aac"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert "-strict" not in postopts

  def test_strict_added_only_once_for_multiple_experimental(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [{"codec": "truehd"}, {"codec": "opus"}, {"codec": "dts"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert postopts.count("-strict") == 1

  def test_strict_not_added_for_mkv(self):
    mp = self._mp()
    options = {"format": "mkv", "audio": [{"codec": "opus"}], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    assert "-strict" not in postopts


# ---------------------------------------------------------------------------
# _process_audio_stream() - key branches
# ---------------------------------------------------------------------------


class TestProcessAudioStream:
  def _make_mp(self):
    mp = _make_mp()
    mp.settings.acodec = ["aac"]
    mp.settings.ua = []
    mp.settings.ua_bitrate = 128
    mp.settings.ua_vbr = 0
    mp.settings.ua_filter = None
    mp.settings.ua_profile = None
    mp.settings.ua_forcefilter = False
    mp.settings.ua_first_only = False
    mp.settings.audio_samplerates = []
    mp.settings.audio_sampleformat = None
    mp.settings.maxchannels = 0
    mp.settings.abitrate = 128
    mp.settings.amaxbitrate = 0
    mp.settings.afilter = None
    mp.settings.aforcefilter = False
    mp.settings.afilterchannels = {}
    mp.settings.avbr = 0
    mp.settings.aprofile = None
    mp.settings.aac_adtstoasc = False
    mp.settings.audio_copyoriginal = False
    mp.settings.audio_first_language_stream = False
    mp.settings.audio_atmos_force_copy = False
    mp.settings.force_audio_defaults = False
    mp.settings.ignored_audio_dispositions = []
    mp.settings.unique_audio_dispositions = False
    return mp

  def _make_audio_stream(self, codec="aac", channels=2, lang="eng", bitrate=128000, index=1):
    from converter.ffmpeg import MediaStreamInfo

    a = MediaStreamInfo()
    a.type = "audio"
    a.codec = codec
    a.index = index
    a.bitrate = bitrate
    a.audio_channels = channels
    a.audio_samplerate = 48000
    a.metadata = {"language": lang}
    a.disposition = {"default": True, "forced": False, "comment": False}
    a.profile = None
    return a

  def _make_info(self, audio_streams=None):
    from converter.ffmpeg import MediaInfo

    info = MediaInfo()
    for a in audio_streams or []:
      info.streams.append(a)
    return info

  def test_basic_aac_stream_appended(self):
    mp = self._make_mp()
    a = self._make_audio_stream("aac", channels=2)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert len(audio_settings) == 1
    assert audio_settings[0]["codec"] == "copy"

  def test_non_whitelisted_language_skipped(self):
    mp = self._make_mp()
    a = self._make_audio_stream("aac", lang="deu")
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, ["eng"], True, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert len(audio_settings) == 0

  def test_max_channels_limits_channels(self):
    mp = self._make_mp()
    mp.settings.maxchannels = 2
    a = self._make_audio_stream("aac", channels=6)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["channels"] == 2

  def test_copy_original_appends_extra_stream(self):
    mp = self._make_mp()
    mp.settings.audio_copyoriginal = True
    a = self._make_audio_stream("ac3", channels=6)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    # One transcoded + one copy-original
    assert len(audio_settings) == 2
    copy_orig = next((x for x in audio_settings if x.get("debug") == "audio-copy-original"), None)
    assert copy_orig is not None
    assert copy_orig["codec"] == "copy"

  def test_ua_creates_stereo_stream(self):
    mp = self._make_mp()
    a = self._make_audio_stream("aac", channels=6)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None), patch("resources.mediaprocessor.skipUA", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], True, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=["aac"])
    # Should have original + UA stereo
    assert len(audio_settings) == 2
    ua = next((x for x in audio_settings if x.get("debug") == "universal-audio"), None)
    assert ua is not None
    assert ua["channels"] == 2

  def test_force_filter_prevents_copy(self):
    mp = self._make_mp()
    mp.settings.afilter = "loudnorm"
    mp.settings.aforcefilter = True
    a = self._make_audio_stream("aac", channels=2)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["codec"] != "copy"

  def test_amaxbitrate_caps_bitrate(self):
    mp = self._make_mp()
    mp.settings.abitrate = 256
    mp.settings.amaxbitrate = 256
    # ac3 source -> aac output, so the same-codec source-bitrate clamp does
    # not apply and amaxbitrate is the binding cap.
    a = self._make_audio_stream("ac3", channels=8)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 256

  def test_zero_abitrate_uses_source_bitrate(self):
    mp = self._make_mp()
    mp.settings.abitrate = 0
    a = self._make_audio_stream("aac", channels=2, bitrate=192000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    # bitrate = (192000/1000 / 2) * 2 = 192
    assert audio_settings[0]["bitrate"] == pytest.approx(192.0, rel=0.1)

  def test_first_language_stream_blocks_others(self):
    mp = self._make_mp()
    mp.settings.audio_first_language_stream = True
    a = self._make_audio_stream("aac", lang="eng")
    info = self._make_info([a])
    audio_settings = []
    blocked = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, blocked, [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert "eng" in blocked

  def test_atmos_force_copy(self):
    mp = self._make_mp()
    mp.settings.audio_atmos_force_copy = True
    a = self._make_audio_stream("eac3", channels=6)
    a.profile = "Dolby TrueHD + Dolby Atmos"
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["codec"] == "copy"

  def test_atmos_extra_copy_is_never_default_and_follows_its_conversion(self):
    from resources.mediaprocessor import ATMOS_EXTRA_COPY_DEBUG, MediaProcessor

    mp = self._make_mp()
    mp.settings.audio_atmos_force_copy = True
    mp.settings.output_format = "mp4"
    a = self._make_audio_stream("truehd", channels=8)
    a.profile = "Dolby TrueHD + Dolby Atmos"
    a.disposition = {"default": True}
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["eac3"], ua_codecs=[])
    converted, extra = audio_settings
    assert extra["debug"] == ATMOS_EXTRA_COPY_DEBUG
    assert "+default" not in (extra.get("disposition") or "")
    # A channel-descending sort puts the 8-channel copy first; placement restores it after its conversion.
    other = {"map": 9, "codec": "aac", "debug": "audio"}
    placed = MediaProcessor._place_atmos_extra_copies([extra, other, converted])
    assert placed == [other, converted, extra]

  def test_place_atmos_extra_copies_without_extras_is_identity(self):
    from resources.mediaprocessor import MediaProcessor

    streams = [{"map": 1, "debug": "audio"}, {"map": 2, "debug": "audio-copy-original"}]
    assert MediaProcessor._place_atmos_extra_copies(streams) is streams

  @pytest.mark.parametrize(
    "source_codec,output_format,expected",
    [
      ("truehd", "mp4", ["eac3", "copy"]),  # playable conversion first, Atmos kept alongside
      ("truehd", "mkv", ["copy"]),  # MKV players handle TrueHD: plain force-copy
      ("eac3", "mp4", ["copy"]),  # EAC3 Atmos (JOC) plays in MP4: plain force-copy
    ],
  )
  def test_atmos_force_copy_by_container(self, source_codec, output_format, expected):
    mp = self._make_mp()
    mp.settings.audio_atmos_force_copy = True
    mp.settings.output_format = output_format
    a = self._make_audio_stream(source_codec, channels=8)
    a.profile = "Dolby TrueHD + Dolby Atmos"
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["eac3"], ua_codecs=[])
    assert [s["codec"] for s in audio_settings] == expected

  def test_aac_adtstoasc_set_for_copy(self):
    mp = self._make_mp()
    mp.settings.aac_adtstoasc = True
    a = self._make_audio_stream("aac", channels=2)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["bsf"] == "aac_adtstoasc"

  def test_same_codec_reencode_clamps_to_source_bitrate(self):
    mp = self._make_mp()
    mp.settings.acodec = ["ac3"]
    mp.settings.abitrate = 256
    mp.settings.afilter = "loudnorm"
    mp.settings.aforcefilter = True
    a = self._make_audio_stream("ac3", channels=2, bitrate=192000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["ac3"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 192
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert any("audio-same-codec-bitrate-clamp" in w for w in warnings)

  def test_same_codec_reencode_below_source_not_changed(self):
    mp = self._make_mp()
    mp.settings.acodec = ["ac3"]
    mp.settings.abitrate = 64
    mp.settings.afilter = "loudnorm"
    mp.settings.aforcefilter = True
    a = self._make_audio_stream("ac3", channels=2, bitrate=384000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["ac3"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 128

  def test_different_codec_reencode_not_clamped(self):
    mp = self._make_mp()
    mp.settings.acodec = ["aac"]
    mp.settings.abitrate = 256
    a = self._make_audio_stream("ac3", channels=2, bitrate=128000)
    info = self._make_info([a])
    audio_settings = []
    with patch("resources.mediaprocessor.skipStream", None), patch("resources.mediaprocessor.blockAudioCopy", None):
      mp._process_audio_stream(a, "/fake/input.mkv", info, [], False, [], [], audio_settings, None, acodecs=["aac"], ua_codecs=[])
    assert audio_settings[0]["bitrate"] == 512


def _aplan(**kw):
  base = dict(acodec="aac", audio_channels=2, abitrate=256, avbr=0, aprofile=None, adebug="audio", afilter=None, asample=None, adisposition="+default")
  base.update(kw)
  return _AudioPlan(**base)


class TestAudioStageHelpers:
  def _stream(self, codec="aac", bitrate=640000, channels=2):
    a = MagicMock()
    a.codec = codec
    a.bitrate = bitrate
    a.index = 1
    a.audio_channels = channels
    a.audio_samplerate = 48000
    a.dispostr = "+default"
    a.metadata = {"language": "eng"}
    return a

  def _settings(self, mp):
    s = mp.settings
    s.maxchannels = 0
    s.abitrate = 128
    s.avbr = 0
    s.aprofile = ""
    s.afilter = ""
    s.aforcefilter = False
    s.afilterchannels = {}
    s.audio_samplerates = []
    s.ua_bitrate = 128
    s.ua_vbr = 0
    s.ua_profile = ""
    s.ua_filter = ""
    s.ua_forcefilter = False
    s.audio_sampleformat = None
    return s

  def test_bitrate_limits_clamps_same_codec_to_source(self):
    mp = _make_mp()
    mp.settings.abitrate = 128
    mp.settings.amaxbitrate = 0
    plan = mp._audio_bitrate_limits(self._stream("aac", 256000), _aplan(abitrate=512), ["aac"])
    assert (plan.acodec, plan.abitrate) == ("aac", 256)

  def test_bitrate_limits_unknown_source_bitrate_uses_channel_default(self):
    mp = _make_mp()
    mp.settings.abitrate = 0
    mp.settings.amaxbitrate = 0
    for bitrate in (None, 0):
      plan = mp._audio_bitrate_limits(self._stream("flac", bitrate, channels=6), _aplan(acodec="aac", audio_channels=6, abitrate=0), ["aac"])
      assert plan.abitrate == 6 * mp.default_channel_bitrate

  def test_bitrate_limits_unknown_source_bitrate_respects_max_and_skips_same_codec_clamp(self):
    mp = _make_mp()
    mp.settings.abitrate = 0
    mp.settings.amaxbitrate = 300
    plan = mp._audio_bitrate_limits(self._stream("aac", None, channels=6), _aplan(acodec="aac", audio_channels=6, abitrate=0), ["aac"])
    assert plan.abitrate == 300
    mp.settings.amaxbitrate = 0
    plan = mp._audio_bitrate_limits(self._stream("aac", None, channels=6), _aplan(acodec="aac", audio_channels=6, abitrate=0), ["aac"])
    assert (plan.acodec, plan.abitrate) == ("aac", 6 * mp.default_channel_bitrate)

  def test_bitrate_limits_max_bitrate_forces_first_codec(self):
    mp = _make_mp()
    mp.settings.abitrate = 128
    mp.settings.amaxbitrate = 300
    plan = mp._audio_bitrate_limits(self._stream("ac3", 0), _aplan(acodec="copy", abitrate=500), ["aac"])
    assert (plan.acodec, plan.abitrate) == ("aac", 300)

  def test_atmos_policy_forces_copy(self):
    mp = _make_mp()
    mp.settings.audio_atmos_force_copy = True
    mp.settings.output_format = "mkv"
    mp.isAudioStreamAtmos = MagicMock(return_value=True)
    plan = mp._audio_atmos_policy(self._stream("eac3"), _aplan())
    assert (plan.acodec, plan.atmos_extra_copy) == ("copy", False)

  def test_atmos_policy_mp4_truehd_keeps_conversion_plus_extra_copy(self):
    mp = _make_mp()
    mp.settings.audio_atmos_force_copy = True
    mp.settings.output_format = "mp4"
    mp.isAudioStreamAtmos = MagicMock(return_value=True)
    plan = mp._audio_atmos_policy(self._stream("truehd"), _aplan())
    assert (plan.acodec, plan.atmos_extra_copy) == ("aac", True)

  def test_atmos_policy_off_is_a_noop(self):
    mp = _make_mp()
    mp.settings.audio_atmos_force_copy = False
    plan = mp._audio_atmos_policy(self._stream(), _aplan())
    assert (plan.acodec, plan.atmos_extra_copy) == ("aac", False)

  def test_stream_allowed_rejects_filtered_language(self):
    mp = _make_mp()
    mp.settings.force_audio_defaults = False
    mp.validLanguage = MagicMock(return_value=False)
    a = self._stream()
    a.disposition = {}
    assert mp._audio_stream_allowed(a, "/in.mkv", MagicMock(), ["eng"], [], [], None) is False

  def test_stream_allowed_accepts_forced_default_without_filters(self):
    mp = _make_mp()
    mp.settings.force_audio_defaults = True
    mp.validLanguage = MagicMock(return_value=False)
    mp.validDisposition = MagicMock(return_value=False)
    a = self._stream()
    a.disposition = {"default": 1}
    assert mp._audio_stream_allowed(a, "/in.mkv", MagicMock(), ["eng"], [], [], None) is True
    mp.validLanguage.assert_not_called()
    mp.validDisposition.assert_not_called()

  def test_universal_data_builds_stereo_stream_for_surround_source(self):
    mp = _make_mp()
    self._settings(mp)
    mp.audioStreamTitle = MagicMock(return_value="Stereo")
    a = self._stream("eac3", channels=6)
    ua, uadata = mp._audio_universal_data(a, "/in.mkv", MagicMock(), True, ["aac"], None)
    assert ua is True
    assert (uadata["codec"], uadata["channels"], uadata["debug"], uadata["title"], uadata["map"]) == ("aac", 2, "universal-audio", "Stereo", 1)

  def test_universal_data_none_when_not_allowed(self):
    mp = _make_mp()
    self._settings(mp)
    ua, uadata = mp._audio_universal_data(self._stream(channels=6), "/in.mkv", MagicMock(), False, ["aac"], None)
    assert (ua, uadata) == (False, None)

  def test_codec_selection_copies_when_codec_is_accepted(self):
    mp = _make_mp()
    self._settings(mp)
    plan = mp._audio_codec_selection(self._stream("aac", channels=2), "/in.mkv", False, ["aac"], ["aac"])
    assert (plan.acodec, plan.audio_channels, plan.abitrate, plan.adebug, plan.adisposition) == ("copy", 2, 256, "audio", "+default")

  def test_codec_selection_max_channels_forces_reencode(self):
    mp = _make_mp()
    s = self._settings(mp)
    s.maxchannels = 2
    plan = mp._audio_codec_selection(self._stream("aac", channels=6), "/in.mkv", False, ["aac"], ["aac"])
    assert (plan.acodec, plan.audio_channels, plan.abitrate, plan.adebug) == ("aac", 2, 256, "audio.max-channels")

  def test_codec_selection_stereo_ua_source_uses_ua_codecs(self):
    mp = _make_mp()
    self._settings(mp)
    plan = mp._audio_codec_selection(self._stream("ac3", channels=2), "/in.mkv", True, ["eac3"], ["aac"])
    assert (plan.acodec, plan.adebug) == ("aac", "universal-audio")

  def test_append_audio_settings_emits_converted_ua_and_copy_original(self):
    mp = _make_mp()
    mp.settings.audio_sampleformat = None
    mp.settings.audio_copyoriginal = True
    mp.settings.audio_first_language_stream = True
    mp.audioStreamTitle = MagicMock(return_value="T")
    audio_settings, blocked = [], []
    uadata = {"codec": "aac", "debug": "universal-audio"}
    mp._append_audio_settings(self._stream("dts"), None, audio_settings, blocked, uadata, _aplan(adebug="audio", absf=None))
    assert [x["debug"] for x in audio_settings] == ["audio", "universal-audio", "audio-copy-original"]
    assert audio_settings[0]["codec"] == "aac" and audio_settings[2]["codec"] == "copy"
    assert blocked == ["eng"]

  def test_append_audio_settings_atmos_extra_copy_is_not_default(self):
    from resources.mediaprocessor import ATMOS_EXTRA_COPY_DEBUG

    mp = _make_mp()
    mp.settings.audio_sampleformat = None
    mp.settings.audio_copyoriginal = False
    mp.settings.audio_first_language_stream = False
    mp.audioStreamTitle = MagicMock(return_value="T")
    audio_settings = []
    mp._append_audio_settings(self._stream("truehd"), None, audio_settings, [], None, _aplan(atmos_extra_copy=True))
    assert [x["debug"] for x in audio_settings] == ["audio", ATMOS_EXTRA_COPY_DEBUG]
    assert audio_settings[1]["disposition"] == "-default"
