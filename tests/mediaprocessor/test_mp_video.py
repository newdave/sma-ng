"""Tests for MediaProcessor video handling: bitrate estimation and clamping, rate control, HDR, profiles."""

from unittest.mock import MagicMock, patch

import pytest

from converter.ffmpeg import MediaInfo
from resources.analyzer import AnalyzerRecommendations
from resources.mediaprocessor import _VideoPlan
from tests.mediaprocessor.helpers import _make_mp


class TestEstimateVideoBitrate:
  """Test video bitrate estimation from container info."""

  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        settings = MagicMock()
        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = settings
        mp.log = MagicMock()
        return mp

  def test_basic_estimation(self, make_media_info):
    mp = self._make_processor()
    info = make_media_info(total_bitrate=10000000, audio_bitrate=128000)
    result = mp.estimateVideoBitrate(info)
    # (10000000 - 128000) / 1000 * 0.95 = ~9378
    assert result is not None
    assert result > 0
    assert result < 10000  # Should be in kbps range

  def test_no_audio_bitrate_uses_baserate(self, make_stream, make_format):
    mp = self._make_processor()
    info = MediaInfo()
    info.format = make_format(bitrate=10000000)
    video = make_stream(type="video", codec="h264", bitrate=None)
    video.framedata = {}
    info.streams.append(video)
    audio = make_stream(type="audio", codec="aac", index=1, bitrate=None, audio_channels=2)
    info.streams.append(audio)
    result = mp.estimateVideoBitrate(info)
    assert result is not None
    assert result > 0

  def test_returns_min_video_bitrate_when_lower(self, make_stream, make_format):
    mp = self._make_processor()
    info = MediaInfo()
    info.format = make_format(bitrate=50000000)
    video = make_stream(type="video", codec="h264", bitrate=5000000)
    video.framedata = {}
    info.streams.append(video)
    audio = make_stream(type="audio", codec="aac", index=1, bitrate=128000, audio_channels=2)
    info.streams.append(audio)
    result = mp.estimateVideoBitrate(info)
    assert result is not None
    # Should use the lower of detected vs calculated
    assert result == pytest.approx(5000.0, rel=0.1)


class TestIsHDROutput:
  def _make_processor(self):
    with patch("resources.mediaprocessor.Converter"):
      with patch("resources.readsettings.ReadSettings._validate_binaries"):
        from resources.mediaprocessor import MediaProcessor

        mp = MediaProcessor.__new__(MediaProcessor)
        mp.settings = MagicMock()
        mp.log = MagicMock()
        return mp

  def test_hdr_pix_fmt_and_depth(self):
    mp = self._make_processor()
    assert mp.isHDROutput("yuv420p10le", 10) is True

  def test_sdr_pix_fmt(self):
    mp = self._make_processor()
    assert mp.isHDROutput("yuv420p", 8) is False

  def test_hdr_pix_fmt_low_depth(self):
    mp = self._make_processor()
    assert mp.isHDROutput("yuv420p10le", 8) is False

  def test_no_pix_fmt_high_depth(self):
    mp = self._make_processor()
    assert mp.isHDROutput(None, 10) is True

  def test_no_pix_fmt_low_depth(self):
    mp = self._make_processor()
    assert mp.isHDROutput(None, 8) is False


class TestMaxBitrateVBV:
  """Test that vmaxbitrate populates VBV maxrate/bufsize in video_settings."""

  def _make_mp(self, tmp_yaml, vmaxbitrate):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["h264"]
      settings.vmaxbitrate = vmaxbitrate

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"h264": "libx264", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def test_vmaxbitrate_sets_maxrate_and_bufsize(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=8000)
    info = make_media_info(video_codec="h264", video_bitrate=10000000, total_bitrate=10128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    # The cap forced this re-encode: 8000k is the average target and the VBV
    # may peak at VBV_PEAK_RATIO (1.5x) above it.
    assert options["video"]["bitrate"] == 8000
    assert options["video"]["maxrate"] == "12000k"
    assert options["video"]["bufsize"] == "24000k"

  @pytest.mark.parametrize(
    "level,maxrate,bufsize,target,expected",
    [
      (5.2, "37500k", "75000k", 25000, ("37500k", "60000k")),  # hq HDR peak: buffer over the L5.2 CPB
      (4.1, "27000k", "54000k", 18000, ("20000k", "20000k")),  # both over L4.1
      (4.1, "27000k", "54000k", 22000, ("22000k", "22000k")),  # never below the target
      (5.2, "5250k", "10500k", 3500, ("5250k", "10500k")),  # within limits: unchanged
      (None, "37500k", "75000k", 25000, ("37500k", "75000k")),  # no level set
      (3.9, "37500k", "75000k", 25000, ("37500k", "75000k")),  # unknown level
    ],
  )
  def test_vbv_clamped_to_hevc_level(self, tmp_yaml, level, maxrate, bufsize, target, expected):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=0)
    assert mp._clamp_vbv_to_level("h265qsv", level, target, maxrate, bufsize) == expected

  def test_vbv_level_clamp_skips_copy_and_other_codecs(self, tmp_yaml):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=0)
    assert mp._clamp_vbv_to_level("copy", 4.1, 18000, "27000k", "54000k") == ("27000k", "54000k")
    assert mp._clamp_vbv_to_level("h264", 4.1, 18000, "27000k", "54000k") == ("27000k", "54000k")

  def test_vmaxbitrate_is_the_ceiling_when_it_did_not_force_the_reencode(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=8000)
    mp.settings.force_reencode = True
    mp.settings.global_quality = 0  # VBR at the ratio target, not ICQ
    info = make_media_info(video_codec="h264", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options["video"]["maxrate"] == "8000k"
    assert options["video"]["bufsize"] == "16000k"

  def test_zero_vmaxbitrate_leaves_vbv_unset(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=0)
    info = make_media_info(video_codec="h264", video_bitrate=5000000, total_bitrate=5128000, audio_bitrate=128000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["maxrate"] is None
    assert options["video"]["bufsize"] is None


class TestSameFamilyVideoBitrateClamp:
  """Same-family re-encode (e.g. h264 -> libx264) should cap at 1.0x source kbps."""

  def _make_mp(self, tmp_yaml, vbitrateratio=None):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["h264"]
      settings.vmaxbitrate = 50000  # high enough to not be the binding cap
      settings.vprofile = ["high"]  # forces re-encode (source profile defaults to "main")
      if vbitrateratio is not None:
        settings.vbitrateratio = vbitrateratio

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264"]},
      "hevc": {"encoders": ["libx265"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"h264": "libx264", "hevc": "libx265", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def test_same_family_high_target_clamped_to_source_estimate(self, tmp_yaml, make_media_info):
    # h264 source @ 10 Mbps, ratio 1.5 -> vbitrate above the source estimate; cap = 1.0x estimate.
    mp = self._make_mp(tmp_yaml, vbitrateratio={"h264": 1.5})
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] == "h264"  # re-encode (profile mismatch), not copy
    # vbitrate_estimate = 10000 * 0.95 (tolerance) = 9500; cap = estimate
    assert options["video"]["bitrate"] == pytest.approx(9500.0, rel=0.01)
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert any("video-same-family-bitrate-clamp" in w for w in warnings)

  def test_same_family_at_cap_not_changed(self, tmp_yaml, make_media_info):
    # Ratio 1.0 -> vbitrate equals the source estimate, so the 1.0x cap does not fire.
    mp = self._make_mp(tmp_yaml)
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] == "h264"  # re-encode (profile mismatch), not copy
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert not any("video-same-family-bitrate-clamp" in w for w in warnings)

  def test_different_family_not_clamped(self, tmp_yaml, make_media_info):
    # hevc source -> h264 output with ratio 1.5. Different family → no clamp.
    mp = self._make_mp(tmp_yaml, vbitrateratio={"hevc": 1.5})
    info = make_media_info(video_codec="hevc", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert not any("video-same-family-bitrate-clamp" in w for w in warnings)

  def test_copy_codec_not_clamped(self, tmp_yaml, make_media_info):
    # Source already h264 with matching profile, output codec list = ["h264"] -> copy. No clamp.
    mp = self._make_mp(tmp_yaml)
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    info.video.profile = "high"  # match settings.vprofile so copy is allowed
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] == "copy"
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert not any("video-same-family-bitrate-clamp" in w for w in warnings)


class TestVideoDimsOverride:
  """settings.video_dims_override (manual.py --repair-hybrid reencode) forces
  explicit output dimensions and defeats stream-copy."""

  def _make_mp(self, tmp_yaml, dims_override=None):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["h264"]
      settings.vmaxbitrate = 50000  # high enough to never force a re-encode
      settings.vprofile = ["high"]
      settings.video_dims_override = dims_override

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"h264": "libx264", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def _copyable_info(self, make_media_info, video_height=1080):
    # Source already h264 with matching profile → copy without the override.
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000, video_height=video_height)
    info.video.profile = "high"
    return info

  def test_override_forces_dims_and_reencode(self, tmp_yaml, make_media_info):
    # The hybrid-aspect scenario: a 1920x1088 stretched source rebuilt at
    # its true 1920x1080 dimensions.
    mp = self._make_mp(tmp_yaml, dims_override=(1920, 1080))
    info = self._copyable_info(make_media_info, video_height=1088)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mp4", info=info)
    assert options is not None
    assert options["video"]["width"] == 1920
    assert options["video"]["height"] == 1080
    assert options["video"]["codec"] != "copy"
    assert ".dims-override" in options["video"]["debug"]

  def test_no_override_keeps_copy_and_no_height(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, dims_override=None)
    info = self._copyable_info(make_media_info)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mp4", info=info)
    assert options is not None
    assert options["video"]["codec"] == "copy"
    assert options["video"]["height"] is None
    assert ".dims-override" not in options["video"]["debug"]

  def test_override_coerces_dims_to_int(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, dims_override=("1280", "720"))
    info = self._copyable_info(make_media_info)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mp4", info=info)
    assert options is not None
    assert options["video"]["width"] == 1280
    assert options["video"]["height"] == 720


class TestReencodeRateControlSelection:
  """Non-bitrate-driven re-encodes prefer ICQ (global-quality); the min-bitrate floor guards the VBR path."""

  def _make_mp(self, tmp_yaml, global_quality=0, vminbitrate=0, vmaxbitrate=50000):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["h264"]
      settings.vmaxbitrate = vmaxbitrate
      settings.vminbitrate = vminbitrate
      settings.global_quality = global_quality
      settings.vprofile = ["high"]  # forces re-encode (source profile defaults to "main")

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264"]},
      "hevc": {"encoders": ["libx265"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"h264": "libx264", "hevc": "libx265", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def _generate(self, mp, info):
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    return options

  def test_profile_forced_reencode_uses_icq_over_vbr(self, tmp_yaml, make_media_info):
    # Profile mismatch forces the re-encode; with global-quality configured the
    # ratio-derived bitrate target is dropped so ICQ takes over.
    mp = self._make_mp(tmp_yaml, global_quality=22)
    info = make_media_info(video_codec="h264", video_bitrate=450_000, total_bitrate=578_000, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] is None
    # maxrate/bufsize must be cleared too: QSV selects QVBR (not ICQ) when
    # global_quality and maxrate are both set, and QVBR with no bitrate
    # target fails encoder init.
    assert options["video"]["maxrate"] is None
    assert options["video"]["bufsize"] is None
    assert options["video"]["global_quality"] == 22
    assert ".icq" in options["video"]["debug"]
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("icq-rate-control" in m for m in infos)

  def test_unknown_source_bitrate_converts_with_icq(self, tmp_yaml, make_media_info):
    # Source with no bitrate at all: estimate is None. Must not raise, must not
    # carry a VBR target or VBV caps, and must fall to global-quality (ICQ).
    mp = self._make_mp(tmp_yaml, global_quality=22, vmaxbitrate=2000)
    info = make_media_info(video_codec="h264", video_bitrate=None, total_bitrate=None, audio_bitrate=128_000)
    assert mp.estimateVideoBitrate(info) is None
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] is None
    # libx264 keeps the operator's max-bitrate as a capped CRF (VBV without a target).
    assert options["video"]["maxrate"] == "2000k"
    assert options["video"]["bufsize"] == "4000k"
    assert options["video"]["global_quality"] == 22
    assert ".max-bitrate" not in options["video"]["debug"]
    assert ".bitrate-unknown" in options["video"]["debug"]

  def test_unknown_source_bitrate_without_global_quality(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, global_quality=0, vmaxbitrate=0)
    info = make_media_info(video_codec="h264", video_bitrate=None, total_bitrate=None, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["bitrate"] is None
    assert options["video"]["maxrate"] is None
    assert options["video"]["bufsize"] is None
    assert "global_quality" not in options["video"]
    debugs = [c.args[0] for c in mp.log.debug.call_args_list if c.args]
    assert any("[video-bitrate-unknown]" in m for m in debugs)

  def test_bitrate_driven_reencode_keeps_vbr_target(self, tmp_yaml, make_media_info):
    # Source over max-bitrate: the re-encode is bitrate-driven so the explicit
    # VBR target wins and global-quality stays out of the command.
    mp = self._make_mp(tmp_yaml, global_quality=22, vmaxbitrate=2000)
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] == 2000
    assert "global_quality" not in options["video"]
    assert ".icq" not in options["video"]["debug"]

  def test_min_bitrate_floor_raises_starved_vbr_target(self, tmp_yaml, make_media_info):
    # No global-quality: the VBR path stays, but the floor lifts the
    # ratio-derived target so a starved source isn't re-starved.
    mp = self._make_mp(tmp_yaml, global_quality=0, vminbitrate=1500)
    info = make_media_info(video_codec="h264", video_bitrate=450_000, total_bitrate=578_000, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] == 1500
    assert ".min-bitrate" in options["video"]["debug"]
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("video-min-bitrate" in m for m in infos)

  def test_no_floor_keeps_ratio_derived_target(self, tmp_yaml, make_media_info):
    # Default min-bitrate 0 and no global-quality: legacy behavior unchanged.
    mp = self._make_mp(tmp_yaml)
    info = make_media_info(video_codec="h264", video_bitrate=450_000, total_bitrate=578_000, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] == pytest.approx(427.5, rel=0.01)
    assert ".min-bitrate" not in options["video"]["debug"]
    assert ".icq" not in options["video"]["debug"]

  def test_min_bitrate_floor_lifts_vbv_ceiling(self, tmp_yaml, make_media_info):
    # Misconfigured floor above max-bitrate: the floor wins, and maxrate/
    # bufsize are lifted with it so the encoder never sees bitrate > maxrate
    # (a hard init failure on QSV/VAAPI).
    mp = self._make_mp(tmp_yaml, global_quality=0, vminbitrate=1500, vmaxbitrate=1000)
    info = make_media_info(video_codec="h264", video_bitrate=10_000_000, total_bitrate=10_128_000, audio_bitrate=128_000)
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bitrate"] == 1500
    assert options["video"]["maxrate"] == "1500k"
    assert options["video"]["bufsize"] == "3000k"

  def test_min_bitrate_projected_from_yaml(self, tmp_yaml):
    # YAML -> schema alias -> readsettings projection round-trip.
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml(overrides={"base": {"video": {"min-bitrate": 1500}}}))
    assert settings.vminbitrate == 1500

  def test_copy_path_unaffected_by_global_quality(self, tmp_yaml, make_media_info):
    # Matching profile -> copy; global-quality must not force a re-encode.
    mp = self._make_mp(tmp_yaml, global_quality=22, vminbitrate=1500)
    info = make_media_info(video_codec="h264", video_bitrate=450_000, total_bitrate=578_000, audio_bitrate=128_000)
    info.video.profile = "high"
    options = self._generate(mp, info)
    assert options is not None
    assert options["video"]["codec"] == "copy"
    assert "global_quality" not in options["video"]


class TestForceReencode:
  """force-reencode blocks the video-copy path even when the codec is accepted."""

  def _make_mp(self, tmp_yaml, force_reencode):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["hevc"]
      settings.vmaxbitrate = 50000  # high enough to not force a re-encode itself
      settings.vprofile = []  # don't let profile mismatch force the re-encode
      settings.force_reencode = force_reencode

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {"hevc": {"encoders": ["libx265"]}, "aac": {"encoders": ["aac"]}}
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"hevc": "libx265", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def _hevc_info(self, make_media_info):
    # Low-bitrate HEVC that SMA would normally copy (codec accepted, fits gates).
    return make_media_info(video_codec="hevc", video_bitrate=1_000_000, total_bitrate=1_128_000, audio_bitrate=128_000)

  def test_copy_when_force_reencode_off(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, force_reencode=False)
    info = self._hevc_info(make_media_info)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] == "copy"

  def test_reencode_when_force_reencode_on(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, force_reencode=True)
    info = self._hevc_info(make_media_info)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] != "copy"
    assert options["video"]["codec"] == "hevc"
    assert ".force-reencode" in options["video"]["debug"]


class TestHevcCopyEmptyHvcc:
  """An HEVC copy whose hvcC has no parameter sets gets hevc_mp4toannexb so the MP4 hvcC is rebuilt (SMANG-45)."""

  def _make_mp(self, tmp_yaml, vcodec=("hevc",), output_format="mp4", removebvs=False):
    mp = TestForceReencode()._make_mp(tmp_yaml, force_reencode=False)
    mp.settings.vcodec = list(vcodec)
    mp.settings.output_format = output_format
    mp.settings.removebvs = removebvs
    return mp

  def _video(self, mp, make_media_info, codec="hevc", extradata_size=23, framedata=None):
    info = make_media_info(video_codec=codec, video_bitrate=1_000_000, total_bitrate=1_128_000, audio_bitrate=128_000)
    info.video.extradata_size = extradata_size
    info.video.color = {"space": "bt709", "transfer": "bt709", "primaries": "bt709"}  # SDR: no HDR SEI strip
    if framedata is not None:
      info.video.framedata = framedata
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, _preopts, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    self.postopts = postopts
    return options["video"]

  @pytest.mark.parametrize("size", [23, 22, 1])
  def test_empty_hvcc_copy_into_mp4_adds_annexb_bsf(self, tmp_yaml, make_media_info, size):
    from converter.avcodecs import VideoCopyCodec

    mp = self._make_mp(tmp_yaml)
    video = self._video(mp, make_media_info, extradata_size=size)
    assert video["codec"] == "copy"
    assert video["bsf"] == "hevc_mp4toannexb"
    opts = VideoCopyCodec().parse_options(video)
    assert opts[opts.index("-bsf:v") + 1] == "hevc_mp4toannexb"
    assert self.postopts[self.postopts.index("-tag:v") + 1] == "hvc1"  # tag still applied
    assert "hevc_mp4toannexb" not in self.postopts  # not via the global postopts
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("[hevc-copy-empty-hvcc]" in m for m in infos)

  def test_chained_before_filter_units(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, removebvs=True)
    mp.hasBitstreamVideoSubs = MagicMock(return_value=True)
    video = self._video(mp, make_media_info)
    assert video["bsf"] == "hevc_mp4toannexb,filter_units=remove_types=39|40"

  @pytest.mark.parametrize("size", [2429, 24, 0, None])
  def test_hvcc_with_parameter_sets_or_no_hvcc_left_alone(self, tmp_yaml, make_media_info, size):
    # 0 / None: no hvcC at all; such a Matroska stream does not probe and the bsf does not repair it.
    mp = self._make_mp(tmp_yaml)
    video = self._video(mp, make_media_info, extradata_size=size)
    assert video["codec"] == "copy"
    assert video.get("bsf") is None

  def test_mkv_output_left_alone(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, output_format="mkv")
    video = self._video(mp, make_media_info)
    assert video["codec"] == "copy"
    assert video.get("bsf") is None

  def test_non_hevc_copy_left_alone(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vcodec=("h264",))
    mp.settings.vprofile = []
    video = self._video(mp, make_media_info, codec="h264")
    assert video["codec"] == "copy"
    assert video.get("bsf") is None

  @pytest.mark.parametrize("vcodec", ["h265qsv", "h265"])
  def test_encode_left_alone(self, tmp_yaml, make_media_info, vcodec):
    mp = self._make_mp(tmp_yaml, vcodec=(vcodec,))
    mp.settings.force_reencode = True
    video = self._video(mp, make_media_info)
    assert video["codec"] == vcodec
    assert "hevc_mp4toannexb" not in (video.get("bsf") or "")


class TestUnknownSourceBitrateEncoderFamilies:
  """Unknown source bitrate: each encoder family gets a quality mode it supports, never FFmpeg's 200k default."""

  def _make_mp(self, tmp_yaml, vcodec, global_quality=22, vmaxbitrate=8000, hdr_max_bitrate=None):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = [vcodec]
      settings.vmaxbitrate = vmaxbitrate
      settings.global_quality = global_quality
      if hdr_max_bitrate is not None:
        settings.hdr["codec"] = [vcodec]
        settings.hdr["space"] = ["bt2020nc"]
        settings.hdr["transfer"] = ["smpte2084"]
        settings.hdr["primaries"] = ["bt2020"]
        settings.hdr["max_bitrate"] = hdr_max_bitrate

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {"aac": {"encoders": ["aac"]}}
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8, "yuv420p10le": 10}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: c

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  @staticmethod
  def _unknown_info(make_media_info, height=1080):
    width = {2160: 3840, 1080: 1920, 720: 1280}[height]
    info = make_media_info(video_codec="mpeg2video", video_bitrate=None, total_bitrate=None, audio_bitrate=128_000, video_width=width, video_height=height)
    info.video.color = {"space": "bt709", "transfer": "bt709", "primaries": "bt709"}
    return info

  @staticmethod
  def _ffmpeg_args(mp, info, analyzer_recommendations=None):
    from converter.avcodecs import video_codec_list

    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info, analyzer_recommendations=analyzer_recommendations)
    assert options is not None
    video = options["video"]
    encoder = next(c for c in video_codec_list if c.codec_name == video["codec"])()
    return video, encoder.parse_options(dict(video))

  @staticmethod
  def _value(args, flag):
    return args[args.index(flag) + 1] if flag in args else None

  @pytest.mark.parametrize(
    "vcodec, quality_flag, quality_value, keeps_vbv",
    [
      ("hevc_qsv", "-global_quality", "22", False),
      ("h264qsv", "-global_quality", "22", False),
      ("av1qsv", "-global_quality", "22", False),
      # VAAPI/NVENC take no global-quality; their CQP default (hw_quality_default) applies.
      ("hevc_vaapi", "-qp", "23", False),
      ("hevc_nvenc", "-qp", "23", False),
      # AV1 qindex scale (0-255): 110 is about CRF 25-30.
      ("av1nvenc", "-qp", "110", False),
      # av1_vaapi has no -qp; CQP quality is -global_quality (global-quality 22 x5 -> qindex 110).
      ("av1vaapi", "-global_quality", "110", False),
      ("h264", None, None, True),
      ("h265", None, None, True),
      # libvpx-vp9 / libaom-av1 reject VBV without a bitrate (EINVAL); SVT-AV1 has no capped CRF.
      ("vp9", None, None, False),
      ("av1", None, None, False),
      ("svtav1", None, None, False),
      ("h264_videotoolbox", "-q:v", "65", True),
      ("h265_videotoolbox", "-q:v", "65", True),
    ],
  )
  def test_quality_mode_per_family(self, tmp_yaml, make_media_info, vcodec, quality_flag, quality_value, keeps_vbv):
    mp = self._make_mp(tmp_yaml, vcodec)
    # VideoToolbox -q:v exists only on Apple Silicon builds.
    with patch("platform.machine", return_value="arm64"):
      video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info))
    assert video["codec"] == vcodec
    assert video["bitrate"] is None
    assert "-vb" not in args
    assert "-b:v" not in args
    assert ".bitrate-unknown" in video["debug"]
    if quality_flag:
      assert self._value(args, quality_flag) == quality_value
    else:
      assert "-global_quality" not in args and "-qp" not in args
    if keeps_vbv:
      # Software capped CRF / VideoToolbox data-rate limit keep the operator's max-bitrate.
      assert self._value(args, "-maxrate:v") == "8000k"
      assert self._value(args, "-bufsize") == "16000k"
    else:
      assert "-maxrate:v" not in args
      assert "-bufsize" not in args

  @pytest.mark.parametrize("vcodec", ["h264_v4l2m2m", "h264_omx", "hevc_v4l2m2m"])
  @pytest.mark.parametrize("height, expected_kbps", [(2160, 20000), (1080, 6000), (720, 3000)])
  def test_no_quality_mode_encoder_uses_resolution_fallback(self, tmp_yaml, make_media_info, vcodec, height, expected_kbps):
    mp = self._make_mp(tmp_yaml, vcodec, global_quality=0, vmaxbitrate=0)
    video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info, height=height))
    assert video["bitrate"] == expected_kbps
    assert self._value(args, "-vb") == "%dk" % expected_kbps
    assert ".bitrate-unknown" in video["debug"]
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("video-bitrate-fallback" in m for m in infos)

  @pytest.mark.parametrize("vcodec", ["h264_videotoolbox", "h265_videotoolbox"])
  def test_videotoolbox_on_x86_64_uses_resolution_fallback(self, tmp_yaml, make_media_info, vcodec):
    # Intel VideoToolbox has no -q:v ("qscale not available for encoder"), so it needs a bitrate target.
    mp = self._make_mp(tmp_yaml, vcodec)
    with patch("platform.machine", return_value="x86_64"):
      video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info))
    assert video["bitrate"] == 6000
    assert self._value(args, "-vb") == "6000k"
    assert "-q:v" not in args
    assert self._value(args, "-maxrate:v") == "8000k"
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("video-bitrate-fallback" in m for m in infos)

  @pytest.mark.parametrize("vcodec", ["divx", "theora", "h263", "flv", "mpeg1", "mpeg2"])
  def test_legacy_encoders_use_resolution_fallback(self, tmp_yaml, make_media_info, vcodec):
    # No constant-quality default: without a target FFmpeg would encode at 200 kb/s.
    mp = self._make_mp(tmp_yaml, vcodec, global_quality=0, vmaxbitrate=0)
    video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info, height=720))
    assert video["bitrate"] == 3000
    assert self._value(args, "-vb") == "3000k"
    assert ".bitrate-unknown" in video["debug"]

  def test_fallback_bitrate_respects_max_bitrate(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, "h264_v4l2m2m", global_quality=0, vmaxbitrate=4000)
    video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info, height=2160))
    assert video["bitrate"] == 4000
    assert self._value(args, "-maxrate:v") == "4000k"

  def test_fallback_bitrate_raised_to_min_bitrate(self, tmp_yaml, make_media_info):
    # 720p fallback is 3000k; a 4500k min-bitrate floor still applies to it.
    mp = self._make_mp(tmp_yaml, "h264_v4l2m2m", global_quality=0, vmaxbitrate=0)
    mp.settings.vminbitrate = 4500
    video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info, height=720))
    assert video["bitrate"] == 4500
    assert self._value(args, "-vb") == "4500k"
    assert ".min-bitrate" in video["debug"]

  @pytest.mark.parametrize("vcodec, keeps_vbv", [("h264", True), ("hevc_qsv", False)])
  def test_analyzer_ceiling_with_unknown_bitrate(self, tmp_yaml, make_media_info, vcodec, keeps_vbv):
    from resources.analyzer import AnalyzerRecommendations

    mp = self._make_mp(tmp_yaml, vcodec, vmaxbitrate=0)
    recs = AnalyzerRecommendations(max_bitrate_ceiling=5000)
    video, args = self._ffmpeg_args(mp, self._unknown_info(make_media_info), analyzer_recommendations=recs)
    assert video["bitrate"] is None
    assert "-vb" not in args
    if keeps_vbv:
      assert self._value(args, "-maxrate:v") == "5000k"
      assert self._value(args, "-bufsize") == "10000k"
    else:
      assert "-maxrate:v" not in args and "-bufsize" not in args
      assert self._value(args, "-global_quality") == "22"

  @pytest.mark.parametrize("vcodec, keeps_vbv", [("h265", True), ("hevc_qsv", False)])
  def test_hdr_max_bitrate_with_unknown_bitrate(self, tmp_yaml, make_media_info, vcodec, keeps_vbv):
    mp = self._make_mp(tmp_yaml, vcodec, vmaxbitrate=0, hdr_max_bitrate=12000)
    info = self._unknown_info(make_media_info, height=2160)
    info.video.color = {"space": "bt2020nc", "transfer": "smpte2084", "primaries": "bt2020"}
    info.video.pix_fmt = "yuv420p10le"
    video, args = self._ffmpeg_args(mp, info)
    assert ".hdrInput" in video["debug"]
    assert video["bitrate"] is None
    assert "-vb" not in args
    if keeps_vbv:
      assert self._value(args, "-maxrate:v") == "12000k"
    else:
      assert "-maxrate:v" not in args and "-bufsize" not in args

  @pytest.mark.parametrize("vcodec, keeps_vbv", [("h264", True), ("hevc_qsv", False)])
  def test_negative_estimate_is_unknown(self, tmp_yaml, make_media_info, vcodec, keeps_vbv):
    # Assumed audio exceeds the container bitrate, so the estimate goes negative.
    mp = self._make_mp(tmp_yaml, vcodec)
    info = make_media_info(video_codec="mpeg2video", video_bitrate=None, total_bitrate=100_000, audio_bitrate=128_000)
    assert mp.estimateVideoBitrate(info) < 0
    video, args = self._ffmpeg_args(mp, info)
    assert video["bitrate"] is None
    assert "-vb" not in args
    assert ".bitrate-unknown" in video["debug"]
    if keeps_vbv:
      assert self._value(args, "-maxrate:v") == "8000k"
    else:
      assert "-maxrate:v" not in args
      assert self._value(args, "-global_quality") == "22"

  def test_bitrate_unknown_marker_is_optional_for_copy_fallback(self):
    from resources.mediaprocessor import MediaProcessor

    assert "bitrate-unknown" in MediaProcessor._OPTIONAL_REENCODE_REASONS


class TestHDRMaxBitrateOverride:
  """hdr.max_bitrate overrides video.max-bitrate for HDR sources only."""

  def _make_mp(self, tmp_yaml, vmaxbitrate, hdr_max_bitrate):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = ["hevc"]
      settings.vmaxbitrate = vmaxbitrate
      settings.hdr["codec"] = ["hevc"]
      settings.hdr["space"] = ["bt2020nc"]
      settings.hdr["transfer"] = ["smpte2084"]
      settings.hdr["primaries"] = ["bt2020"]
      settings.hdr["max_bitrate"] = hdr_max_bitrate

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "hevc": {"encoders": ["libx265"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8, "yuv420p10le": 10}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: {"hevc": "libx265", "aac": "aac"}.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def _hdr_info(self, make_media_info, video_bitrate):
    info = make_media_info(video_codec="hevc", video_bitrate=video_bitrate, total_bitrate=video_bitrate + 128000, audio_bitrate=128000)
    info.video.color = {"space": "bt2020nc", "transfer": "smpte2084", "primaries": "bt2020"}
    info.video.pix_fmt = "yuv420p10le"
    return info

  def test_hdr_max_bitrate_zero_disables_cap_and_allows_copy(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=18000, hdr_max_bitrate=0)
    info = self._hdr_info(make_media_info, video_bitrate=60_000_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] == "copy"

  def test_hdr_max_bitrate_negative_inherits_sdr_cap(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=18000, hdr_max_bitrate=-1)
    info = self._hdr_info(make_media_info, video_bitrate=60_000_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert options["video"]["codec"] != "copy"

  def test_hdr_max_bitrate_positive_caps_independently(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, vmaxbitrate=5000, hdr_max_bitrate=40000)
    info = self._hdr_info(make_media_info, video_bitrate=30_000_000)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    # 30 Mbps source under the 40 Mbps HDR cap → copy (would exceed the 5 Mbps SDR cap if SDR rule applied)
    assert options["video"]["codec"] == "copy"


# ---------------------------------------------------------------------------
# isHDRInput
# ---------------------------------------------------------------------------


class TestIsHDRInput:
  def _make_mp(self, hdr_params=None):
    mp = _make_mp()
    mp.settings.hdr = hdr_params or {
      "space": ["bt2020nc"],
      "transfer": ["smpte2084"],
      "primaries": ["bt2020"],
    }
    return mp

  def _make_stream(self, space=None, transfer=None, primaries=None):
    stream = MagicMock()
    stream.index = 0
    stream.color = {}
    if space:
      stream.color["space"] = space
    if transfer:
      stream.color["transfer"] = transfer
    if primaries:
      stream.color["primaries"] = primaries
    return stream

  def test_matching_hdr_params_returns_true(self):
    mp = self._make_mp()
    stream = self._make_stream(space="bt2020nc", transfer="smpte2084", primaries="bt2020")
    assert mp.isHDRInput(stream) is True

  def test_mismatched_space_returns_false(self):
    mp = self._make_mp()
    stream = self._make_stream(space="bt709", transfer="smpte2084", primaries="bt2020")
    assert mp.isHDRInput(stream) is False

  def test_no_hdr_params_configured_returns_false(self):
    mp = self._make_mp(hdr_params={"space": [], "transfer": [], "primaries": []})
    stream = self._make_stream(space="bt2020nc", transfer="smpte2084", primaries="bt2020")
    assert mp.isHDRInput(stream) is False

  def test_stream_missing_color_params_passes_if_hdr_not_configured(self):
    mp = self._make_mp(hdr_params={"space": [], "transfer": [], "primaries": []})
    stream = self._make_stream()
    assert mp.isHDRInput(stream) is False


# ---------------------------------------------------------------------------
# isDolbyVision
# ---------------------------------------------------------------------------


class TestIsDolbyVision:
  def _make_mp(self):
    return _make_mp()

  def test_dolby_vision_metadata_detected(self):
    mp = self._make_mp()
    framedata = {"side_data_list": [{"side_data_type": "Dolby Vision Metadata"}]}
    assert mp.isDolbyVision(framedata) is True

  def test_non_dv_side_data_returns_false(self):
    mp = self._make_mp()
    framedata = {"side_data_list": [{"side_data_type": "HDR Dynamic Metadata SMPTE2094-40 (HDR10+)"}]}
    assert mp.isDolbyVision(framedata) is False

  def test_no_side_data_list_returns_false(self):
    mp = self._make_mp()
    assert mp.isDolbyVision({}) is False

  def test_empty_side_data_list_returns_false(self):
    mp = self._make_mp()
    assert mp.isDolbyVision({"side_data_list": []}) is False

  def test_invalid_framedata_returns_false(self):
    mp = self._make_mp()
    assert mp.isDolbyVision(None) is False


# ---------------------------------------------------------------------------
# getDimensions
# ---------------------------------------------------------------------------


class TestGetDimensions:
  def _make_mp(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    return mp

  def test_returns_width_and_height(self):
    mp = self._make_mp()
    info = MagicMock()
    info.video.video_width = 1920
    info.video.video_height = 1080
    mp.converter.probe.return_value = info  # type: ignore[attr-defined]
    result = mp.getDimensions("/path/to/file.mkv")
    assert result == {"x": 1920, "y": 1080}

  def test_probe_returns_none_gives_zeros(self):
    mp = self._make_mp()
    mp.converter.probe.return_value = None  # type: ignore[attr-defined]
    result = mp.getDimensions("/path/to/file.mkv")
    assert result == {"x": 0, "y": 0}


class TestMatchBitrateProfile:
  """Test _match_bitrate_profile returns the correct profile or None."""

  def _make_mp_with_profiles(self, profiles):
    mp = _make_mp()
    mp.settings.vbitrate_profiles = profiles
    return mp

  def test_empty_profiles_returns_none(self):
    mp = self._make_mp_with_profiles([])
    assert mp._match_bitrate_profile(5000) is None

  def test_zero_source_kbps_returns_none(self):
    mp = self._make_mp_with_profiles([{"source_kbps": 0, "target": 2000, "maxrate": 4000}])
    assert mp._match_bitrate_profile(0) is None

  def test_none_source_kbps_returns_none(self):
    mp = self._make_mp_with_profiles([{"source_kbps": 0, "target": 2000, "maxrate": 4000}])
    assert mp._match_bitrate_profile(None) is None

  def test_source_below_all_tiers_returns_none(self):
    profiles = [
      {"source_kbps": 1000, "target": 2000, "maxrate": 4000},
      {"source_kbps": 4000, "target": 3000, "maxrate": 6000},
    ]
    mp = self._make_mp_with_profiles(profiles)
    assert mp._match_bitrate_profile(500) is None

  def test_source_exactly_at_tier_threshold_matches_that_tier(self):
    profiles = [
      {"source_kbps": 1000, "target": 2000, "maxrate": 4000},
      {"source_kbps": 4000, "target": 3000, "maxrate": 6000},
    ]
    mp = self._make_mp_with_profiles(profiles)
    result = mp._match_bitrate_profile(4000)
    assert result == {"source_kbps": 4000, "target": 3000, "maxrate": 6000}

  def test_source_between_tiers_matches_lower_tier(self):
    profiles = [
      {"source_kbps": 1000, "target": 2000, "maxrate": 4000},
      {"source_kbps": 4000, "target": 3000, "maxrate": 6000},
    ]
    mp = self._make_mp_with_profiles(profiles)
    result = mp._match_bitrate_profile(2500)
    assert result == {"source_kbps": 1000, "target": 2000, "maxrate": 4000}

  def test_source_above_all_tiers_matches_highest_tier(self):
    profiles = [
      {"source_kbps": 1000, "target": 2000, "maxrate": 4000},
      {"source_kbps": 4000, "target": 3000, "maxrate": 6000},
      {"source_kbps": 8000, "target": 5000, "maxrate": 10000},
    ]
    mp = self._make_mp_with_profiles(profiles)
    result = mp._match_bitrate_profile(20000)
    assert result == {"source_kbps": 8000, "target": 5000, "maxrate": 10000}

  def test_source_exactly_at_lowest_tier_matches_it(self):
    profiles = [
      {"source_kbps": 1000, "target": 2000, "maxrate": 4000},
    ]
    mp = self._make_mp_with_profiles(profiles)
    result = mp._match_bitrate_profile(1000)
    assert result == {"source_kbps": 1000, "target": 2000, "maxrate": 4000}

  def test_uhd_uses_uhd_profiles_when_configured(self):
    mp = _make_mp()
    mp.settings.vbitrate_profiles = [{"source_kbps": 1000, "target": 2000, "maxrate": 2500}]
    mp.settings.vbitrate_profiles_hd = [{"source_kbps": 5000, "target": 4000, "maxrate": 6000}]
    mp.settings.vbitrate_profiles_uhd = [{"source_kbps": 15000, "target": 12000, "maxrate": 25000}]
    result = mp._match_bitrate_profile(20000, uhd=True)
    assert result == {"source_kbps": 15000, "target": 12000, "maxrate": 25000}

  def test_uhd_without_uhd_profiles_returns_none(self):
    # Regression: a 4K source with no uhd profiles was previously falling
    # back to the HD profile list and getting clamped to a 1080p-tier
    # bitrate cap (e.g. 2500 kbps), which starved hevc_qsv mid-stream and
    # crashed the job. UHD with no UHD profiles must yield None so the
    # general max-bitrate path applies instead.
    mp = _make_mp()
    mp.settings.vbitrate_profiles = [{"source_kbps": 1000, "target": 2000, "maxrate": 2500}]
    mp.settings.vbitrate_profiles_hd = [{"source_kbps": 5000, "target": 4000, "maxrate": 6000}]
    mp.settings.vbitrate_profiles_uhd = []
    assert mp._match_bitrate_profile(20000, uhd=True) is None

  def test_hd_no_longer_includes_2160p(self):
    """`is_hd` now excludes 2160p so HD profile caps don't crush 4K."""
    mp = _make_mp()
    mp.settings.vbitrate_profiles = [{"source_kbps": 1000, "target": 2000, "maxrate": 2500}]
    mp.settings.vbitrate_profiles_hd = [{"source_kbps": 5000, "target": 4000, "maxrate": 6000}]
    mp.settings.vbitrate_profiles_uhd = []
    # hd=False, uhd=True for 2160p — caller decides; test that the function
    # honours uhd preference and does not silently consult hd profiles.
    assert mp._match_bitrate_profile(20000, hd=False, uhd=True) is None
    # hd=True for 1080p still works as before
    assert mp._match_bitrate_profile(20000, hd=True) == {"source_kbps": 5000, "target": 4000, "maxrate": 6000}


class TestResolveHdrColorTags:
  """`_resolve_hdr_color_tags` only stamps HDR10 metadata when the source
  was actually HDR. A 10-bit SDR source (yuv420p10le bt709) must not be
  tagged as bt2020 / smpte2084 / bt2020nc just because the encoder output
  is 10-bit, or players will tone-map SDR content as HDR."""

  HDR_SETTINGS = {"primaries": ["bt2020"], "transfer": ["smpte2084"], "space": ["bt2020nc"]}

  def test_sdr_input_sdr_output_returns_none(self):
    from resources.mediaprocessor import _resolve_hdr_color_tags

    assert _resolve_hdr_color_tags(False, False, self.HDR_SETTINGS) == (None, None, None)

  def test_sdr_input_10bit_output_does_not_tag_as_hdr(self):
    """Regression: 10-bit SDR source got bt2020/smpte2084 tags applied
    because isHDROutput returns True for any 10-bit pix_fmt."""
    from resources.mediaprocessor import _resolve_hdr_color_tags

    assert _resolve_hdr_color_tags(False, True, self.HDR_SETTINGS) == (None, None, None)

  def test_hdr_input_hdr_output_applies_configured_tags(self):
    from resources.mediaprocessor import _resolve_hdr_color_tags

    assert _resolve_hdr_color_tags(True, True, self.HDR_SETTINGS) == ("bt2020", "smpte2084", "bt2020nc")

  def test_missing_hdr_lists_yield_none(self):
    from resources.mediaprocessor import _resolve_hdr_color_tags

    assert _resolve_hdr_color_tags(True, True, {"primaries": [], "transfer": [], "space": []}) == (None, None, None)


class TestAdaptiveStripAttachments:
  """`_build_preopts_postopts` always drops data streams, and drops attachment
  streams unless the operator explicitly selected some via attachment-codec on
  a container that supports them (mp4 never can)."""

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

  def test_mp4_strips_attachments(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    # -map -0:t must appear adjacent in the postopts list.
    pairs = list(zip(postopts, postopts[1:]))
    assert ("-map", "-0:t") in pairs

  def test_mp4_strips_attachments_even_when_selected(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [], "video": {"filter": None}, "attachment": [{"map": 4, "codec": "copy"}]}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    pairs = list(zip(postopts, postopts[1:]))
    assert ("-map", "-0:t") in pairs

  def test_mkv_strips_attachments_when_none_selected(self):
    mp = self._mp()
    options = {"format": "mkv", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    pairs = list(zip(postopts, postopts[1:]))
    assert ("-map", "-0:t") in pairs

  def test_mkv_keeps_attachments_when_selected(self):
    mp = self._mp()
    options = {"format": "mkv", "audio": [], "video": {"filter": None}, "attachment": [{"map": 4, "codec": "copy"}]}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
    pairs = list(zip(postopts, postopts[1:]))
    assert ("-map", "-0:t") not in pairs

  def test_data_streams_always_stripped(self):
    mp = self._mp()
    for fmt in ("mp4", "mkv"):
      options = {"format": fmt, "audio": [], "video": {"filter": None}}
      _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(), {}, {}, options, [])
      pairs = list(zip(postopts, postopts[1:]))
      assert ("-map", "-0:d") in pairs


class TestAdaptiveVfrPassthrough:
  """`_build_preopts_postopts` injects -fps_mode passthrough for mp4 outputs
  whose source looks variable-frame-rate, preventing non-monotonic DTS at mux."""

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

  def _info(self, *, field_order="progressive", fps=23.976):
    info = MagicMock()
    info.video.codec = "h264"
    info.video.framedata = {}
    info.video.field_order = field_order
    info.video.fps = fps
    return info

  def test_unknown_field_order_triggers_passthrough(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(field_order="unknown"), {}, {}, options, [])
    assert "-fps_mode" in postopts
    assert "passthrough" in postopts

  def test_nonstandard_fps_triggers_passthrough(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(fps=37.5), {}, {}, options, [])
    assert "-fps_mode" in postopts

  def test_standard_fps_no_passthrough(self):
    mp = self._mp()
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(fps=23.976), {}, {}, options, [])
    assert "-fps_mode" not in postopts

  def test_mkv_output_no_passthrough(self):
    # mkv handles VFR natively, no need for the fps_mode workaround.
    mp = self._mp()
    options = {"format": "mkv", "audio": [], "video": {"filter": None}}
    _, postopts = mp._build_preopts_postopts("copy", ["copy"], self._info(field_order="unknown"), {}, {}, options, [])
    assert "-fps_mode" not in postopts


class TestCapFramesToProfile:
  """`_cap_frames_to_profile` lowers operator-configured b/ref-frame counts
  to the limits of the chosen encoder profile so the encoder doesn't fail
  with "too many reference frames"."""

  def test_hevc_main_caps_b_frames_at_4(self):
    mp = _make_mp()
    b, r = mp._cap_frames_to_profile("hevc_qsv", "main", 8, 2)
    assert b == 4
    assert r == 2

  def test_hevc_main_caps_ref_frames_at_4(self):
    mp = _make_mp()
    b, r = mp._cap_frames_to_profile("hevc", "main", 2, 8)
    assert b == 2
    assert r == 4

  def test_hevc_main10_not_capped(self):
    mp = _make_mp()
    b, r = mp._cap_frames_to_profile("hevc_qsv", "main10", 8, 8)
    assert b == 8
    assert r == 8

  def test_h264_baseline_forbids_b_frames(self):
    mp = _make_mp()
    b, _ = mp._cap_frames_to_profile("h264", "baseline", 3, 4)
    assert b == 0

  def test_h264_main_keeps_b_frames(self):
    mp = _make_mp()
    b, _ = mp._cap_frames_to_profile("h264_qsv", "main", 3, 4)
    assert b == 3

  def test_copy_codec_passthrough(self):
    mp = _make_mp()
    b, r = mp._cap_frames_to_profile("copy", "main", 8, 8)
    assert b == 8
    assert r == 8

  def test_sentinel_minus_one_preserved(self):
    mp = _make_mp()
    b, r = mp._cap_frames_to_profile("hevc_qsv", "main", -1, -1)
    assert b == -1
    assert r == -1


class TestReconcileProfileToBitDepth:
  """`_reconcile_profile_to_bit_depth` downgrades a 10-bit encoder profile to
  its 8-bit sibling when the output pipeline is 8-bit, so hevc_qsv/hevc_vaapi
  don't abort at init with encoder_init_failed (the main10-on-8-bit bug)."""

  def test_main10_on_8bit_downgrades_to_main(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main10", 8) == "main"

  def test_listed_profile_returned_in_encoder_spelling(self):
    # Operator wrote "Main": the listed profile is used, spelled as the encoder expects it.
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "Main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main10", 8) == "main"

  def test_derives_sibling_when_not_in_profile_list(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main10", 8) == "main"

  def test_main10_on_10bit_unchanged(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main10", 10) == "main10"

  def test_main_on_10bit_upgrades_to_main10(self):
    # Mirror case: an 8-bit profile stranded on a 10-bit output (e.g. 10-bit
    # SDR x265 source whose surface stays p010le) must upgrade or the encoder
    # aborts at init just the same.
    mp = _make_mp()
    mp.settings.vprofile = ["main", "main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"

  def test_upgrade_returns_listed_profile_in_encoder_spelling(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main", "Main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"

  def test_upgrade_derives_sibling_when_not_in_profile_list(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"

  def test_h264_high_on_10bit_upgrades_to_high10(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high", "high10"]
    assert mp._reconcile_profile_to_bit_depth("h264_qsv", "high", 10) == "high10"

  def test_main_on_8bit_unchanged(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main", "main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 8) == "main"

  def test_spaced_spelling_downgrades(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_vaapi", "Main 10", 8) == "main"

  def test_h264_high10_downgrades_to_high(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high10", "high"]
    assert mp._reconcile_profile_to_bit_depth("h264_qsv", "high10", 8) == "high"

  def test_8bit_profile_unchanged(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 8) == "main"

  def test_copy_codec_passthrough(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main"]
    assert mp._reconcile_profile_to_bit_depth("copy", "main10", 8) == "main10"

  def test_none_profile_passthrough(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", None, 8) is None

  def test_unknown_bit_depth_passthrough(self):
    # bit_depth 0 means "unknown"; don't gamble on a downgrade.
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main10", 0) == "main10"


# ---------------------------------------------------------------------------
# estimateVideoBitrate() - exception fallback branch
# ---------------------------------------------------------------------------


class TestEstimateVideoBitrateException:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def test_exception_falls_back_to_format_bitrate(self, make_stream, make_format):
    mp = self._make_mp()
    info = MagicMock()
    info.video = MagicMock()
    info.video.bitrate = None
    info.format = MagicMock()
    # Raise on first access (try block), return None on second (except block)
    bitrate_mock = MagicMock(side_effect=[Exception("no bitrate"), None])
    type(info.format).bitrate = property(fget=bitrate_mock)
    info.audio = []
    result = mp.estimateVideoBitrate(info)
    # Should return min_video_bitrate (None in this case) without raising
    assert result is None

  def test_no_bitrate_at_all_returns_none(self):
    mp = self._make_mp()
    info = MagicMock()
    info.video = MagicMock()
    info.video.bitrate = None
    info.format = MagicMock()
    info.format.bitrate = None
    info.audio = []
    result = mp.estimateVideoBitrate(info)
    assert result is None


class TestImageAttachmentsDropped:
  """generateOptions never maps image attachments, even if their codec is selected."""

  def _attachment(self, index, codec, mimetype, filename):
    from converter.ffmpeg import MediaStreamInfo

    a = MediaStreamInfo()
    a.index = index
    a.type = "attachment"
    a.codec = codec
    a.metadata = {"mimetype": mimetype, "filename": filename}
    return a

  def test_image_attachment_dropped_font_kept(self, tmp_yaml, make_media_info):
    mp = TestMaxBitrateVBV()._make_mp(tmp_yaml, vmaxbitrate=0)
    mp.settings.attachmentcodec = ["ttf", "mjpeg"]
    info = make_media_info(video_codec="h264")
    info.streams.extend(
      [
        self._attachment(3, "ttf", "application/x-truetype-font", "font.ttf"),
        self._attachment(4, "mjpeg", "image/jpeg", "cover.jpg"),
      ]
    )
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert options is not None
    assert [a["map"] for a in options["attachment"]] == [3]


class TestProfileMatchesBitDepth:
  """The first listed profile matching the output depth is chosen, within the target codec family."""

  def test_listed_10bit_profile_picked_without_adaptive_log(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main", "main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"
    mp.log.info.assert_not_called()

  def test_derived_sibling_still_logs_adaptive(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"
    assert "adaptive-profile-bit-depth" in mp.log.info.call_args[0][0]

  def test_hevc_ignores_h264_only_profiles(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high10", "main", "main10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"

  def test_h264_ignores_hevc_only_profiles(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "high", "high10"]
    assert mp._reconcile_profile_to_bit_depth("h264_vaapi", "high", 10) == "high10"

  @pytest.mark.parametrize("hevc_only", ["main12", "main422-10", "main422-12", "main444-8", "main444-10", "main444-16-intra", "rext", "mainstillpicture"])
  def test_h264_never_gets_hevc_range_extension_profiles(self, hevc_only):
    # libx264 aborts with "Error setting profile" on these HEVC-only names.
    mp = _make_mp()
    mp.settings.vprofile = [hevc_only, "high"]
    assert mp._first_listed_profile("h264") == "high"
    assert mp._first_listed_profile("h265") == hevc_only

  def test_first_matching_listed_profile_wins(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "main", "Main 10"]
    assert mp._reconcile_profile_to_bit_depth("hevc_qsv", "main", 10) == "main10"


class TestProfileFitsTargetFamily:
  """Never emit a profile the final encoder rejects: the chosen profile must fit the final codec family."""

  def _make_mp(self, tmp_yaml, vcodec, vprofile):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml())
      settings.vcodec = vcodec
      settings.vprofile = vprofile
      settings.vmaxbitrate = 0

    mock_converter = MagicMock()
    mock_converter.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264"]},
      "hevc": {"encoders": ["libx265"]},
      "aac": {"encoders": ["aac"]},
    }
    mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    names = {"h264": "libx264", "h265": "libx265", "aac": "aac"}
    mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: names.get(c, c)

    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = mock_converter
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def _video(self, mp, info):
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    return options["video"]

  def test_cross_family_listed_name_takes_first_profile_fitting_target(self, tmp_yaml, make_media_info):
    # H.264 Main source, HEVC target: "high" is H.264-only and libx265 rejects it.
    mp = self._make_mp(tmp_yaml, ["h265"], ["high", "main"])
    video = self._video(mp, make_media_info(video_codec="h264"))
    assert video["codec"] == "h265"
    assert video["profile"] == "main"

  def test_unlisted_source_profile_takes_first_profile_fitting_target(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, ["h265"], ["high", "main10", "main"])
    info = make_media_info(video_codec="h264")
    info.video.profile = "constrained baseline"
    video = self._video(mp, info)
    assert video["codec"] == "h265"
    assert video["profile"] == "main"

  def test_no_listed_profile_fits_target_emits_none(self, tmp_yaml, make_media_info):
    mp = self._make_mp(tmp_yaml, ["h265"], ["high"])
    video = self._video(mp, make_media_info(video_codec="h264"))
    assert video["codec"] == "h265"
    assert video["profile"] is None

  def test_copy_profile_refit_after_forced_reencode(self, tmp_yaml, make_media_info):
    # Copy-time profile "high" (H.264 source) survives into a later max-fps re-encode to HEVC.
    mp = self._make_mp(tmp_yaml, ["h265", "h264"], ["high", "main"])
    mp.settings.video_max_fps = 20
    info = make_media_info(video_codec="h264")
    info.video.profile = "high"
    video = self._video(mp, info)
    assert ".max-fps" in video["debug"]
    assert video["codec"] == "h265"
    assert video["profile"] == "main"

  def test_reconcile_replaces_wrong_family_profile(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high", "main"]
    assert mp._reconcile_profile_to_bit_depth("h265", "high", 8) == "main"

  def test_reconcile_wrong_family_picks_depth_match(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high10", "main", "main10"]
    assert mp._reconcile_profile_to_bit_depth("h265nvenc", "high10", 10) == "main10"

  def test_reconcile_drops_profile_when_none_fits_family(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high", "high10"]
    assert mp._reconcile_profile_to_bit_depth("h265qsv", "high", 8) is None

  def test_h264_downgrade_prefers_direct_sibling(self):
    mp = _make_mp()
    mp.settings.vprofile = ["high10", "main", "high"]
    assert mp._reconcile_profile_to_bit_depth("h264", "high10", 8) == "high"

  def test_h264_downgrade_skips_constrained_profiles(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main10", "constrained high", "main"]
    assert mp._reconcile_profile_to_bit_depth("h264vaapi", "high10", 8) == "main"

  def test_h264_main_on_10bit_derives_high10(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("h264", "main", 10) == "high10"

  def test_vp9_profile_left_unchanged(self):
    mp = _make_mp()
    mp.settings.vprofile = ["main"]
    assert mp._reconcile_profile_to_bit_depth("vp9", "main", 10) == "main"

  def test_returned_profile_uses_encoder_spelling(self):
    mp = _make_mp()
    mp.settings.vprofile = ["Main", "Main 10"]
    assert mp._reconcile_profile_to_bit_depth("h265qsv", "Main", 10) == "main10"
    assert mp._reconcile_profile_to_bit_depth("h265qsv", "Main 10", 10) == "main10"


class TestForceReencodeHelper:
  def test_swaps_to_fallback_codec_and_tags(self):
    from resources.mediaprocessor import MediaProcessor

    assert MediaProcessor._force_reencode("copy", "h264", "video", ".x") == ("h264", "video.x")
    assert MediaProcessor._force_reencode("hevc", "h264", "video", ".x") == ("h264", "video.x")

  def test_only_if_copy_keeps_an_existing_encoder_but_still_tags(self):
    from resources.mediaprocessor import MediaProcessor

    assert MediaProcessor._force_reencode("hevc", "h264", "video", ".x", only_if_copy=True) == ("hevc", "video.x")
    assert MediaProcessor._force_reencode("copy", "h264", "video", ".x", only_if_copy=True) == ("h264", "video.x")


def _plan(**kw):
  base = dict(
    vcodec="copy",
    vdebug="video",
    vbitrate_estimate=4000,
    vbitrate_unknown=False,
    vbitrate=4000,
    analyzer_max_bitrate=None,
    effective_vmaxbitrate=0,
    vwidth=None,
    vheight=None,
    dims_override=None,
    vlevel=None,
    vprofile=None,
  )
  base.update(kw)
  return _VideoPlan(**base)


class TestVideoStageHelpers:
  def _info(self, codec="h264", **video):
    info = MagicMock()
    info.video.codec = codec
    info.video.video_width = 1920
    info.video.video_height = 1080
    info.video.pix_fmt = "yuv420p"
    for k, v in video.items():
      setattr(info.video, k, v)
    return info

  def test_copy_gates_keeps_copy_when_nothing_objects(self):
    mp = _make_mp()
    mp.settings.force_reencode = False
    mp.settings.vbitrateratio = {"*": 1.0}
    mp.settings.vmaxbitrate = 0
    mp.settings.vwidth = 0
    mp.settings.video_dims_override = None
    mp.settings.video_level = 0
    mp.settings.vprofile = []
    mp.settings.hdr = {"profile": []}
    mp.estimateVideoBitrate = MagicMock(return_value=5000)
    plan = mp._video_copy_gates("/in.mkv", self._info(), False, ["h264", "hevc"], AnalyzerRecommendations(), "video")
    assert (plan.vcodec, plan.vdebug, plan.vbitrate, plan.vbitrate_estimate) == ("copy", "video", 5000.0, 5000)
    assert plan.vbitrate_unknown is False and plan.vwidth is None and plan.vprofile is None

  def test_copy_gates_force_reencode_and_width_cap(self):
    mp = _make_mp()
    mp.settings.force_reencode = True
    mp.settings.vbitrateratio = {"*": 1.0}
    mp.settings.vmaxbitrate = 0
    mp.settings.vwidth = 1280
    mp.settings.video_dims_override = None
    mp.settings.video_level = 0
    mp.settings.vprofile = []
    mp.settings.hdr = {"profile": []}
    mp.estimateVideoBitrate = MagicMock(return_value=5000)
    plan = mp._video_copy_gates("/in.mkv", self._info(), False, ["h264", "hevc"], AnalyzerRecommendations(), "video")
    assert plan.vcodec == "h264"
    assert plan.vdebug == "video.force-reencode.max-width"
    assert plan.vwidth == 1280

  def test_rate_targets_sets_vbv_from_max_bitrate(self):
    mp = _make_mp()
    mp._match_bitrate_profile = MagicMock(return_value=None)
    plan = mp._video_rate_targets(self._info(), ["h264"], _plan(vcodec="h264", effective_vmaxbitrate=8000))
    assert (plan.vmaxrate, plan.vbufsize, plan.profile_match) == ("8000k", "16000k", None)
    assert plan.vbitrate == 4000 and plan.vcodec == "h264"

  def test_rate_targets_crf_profile_forces_reencode(self):
    mp = _make_mp()
    mp._match_bitrate_profile = MagicMock(return_value={"target": 2000, "maxrate": 3000})
    plan = mp._video_rate_targets(self._info(), ["hevc"], _plan())
    assert (plan.vcodec, plan.vbitrate, plan.vmaxrate, plan.vbufsize) == ("hevc", 2000, "3000k", "6000k")
    assert plan.vdebug == "video.crf-profile"
    assert plan.profile_match == {"target": 2000, "maxrate": 3000}

  def test_hdr_overlay_sdr_uses_video_settings(self):
    mp = _make_mp()
    mp.settings.vfilter = "scale=1280:-2"
    mp.settings.vforcefilter = False
    mp.settings.hdr = {}
    mp.settings.preset = "slow"
    mp.settings.codec_params = "a=1"
    mp.settings.look_ahead_depth = 3
    mp.settings.global_quality = 22
    mp.settings.b_frames = 2
    mp.settings.ref_frames = 4
    plan = mp._video_hdr_overlay(False, ["h264"], _plan(vcodec="h264"))
    assert (plan.vfilter, plan.vpreset, plan.vparams) == ("scale=1280:-2", "slow", "a=1")
    assert (plan.vlook_ahead_depth, plan.vglobal_quality, plan.vb_frames, plan.vref_frames) == (3, 22, 2, 4)

  def test_hdr_overlay_hdr_values_win_and_force_filter(self):
    mp = _make_mp()
    mp.settings.vfilter = "sdr"
    mp.settings.hdr = {"filter": "hdr", "forcefilter": True, "preset": "p7", "codec_params": "h=1", "look_ahead_depth": 5, "global_quality": 18, "b_frames": 3, "ref_frames": 2}
    mp.settings.preset = "slow"
    mp.settings.codec_params = "a=1"
    mp.settings.look_ahead_depth = 3
    mp.settings.global_quality = 22
    mp.settings.b_frames = 2
    mp.settings.ref_frames = 4
    plan = mp._video_hdr_overlay(True, ["hevc"], _plan(vcodec="copy"))
    assert (plan.vfilter, plan.vpreset, plan.vparams) == ("hdr", "p7", "a=1 h=1")
    assert (plan.vlook_ahead_depth, plan.vglobal_quality, plan.vb_frames, plan.vref_frames) == (5, 18, 3, 2)
    assert (plan.vcodec, plan.vdebug) == ("hevc", "video.hdr-force-filter")

  def test_pix_fmt_unapproved_forces_reencode_and_first_format(self):
    mp = _make_mp()
    mp.settings.pix_fmt = ["yuv420p"]
    mp.settings.keep_source_pix_fmt = False
    mp.settings.hdr = {"pix_fmt": []}
    pix_fmts = {"yuv420p": 8, "yuv420p10le": 10}
    plan = mp._video_pix_fmt(self._info(pix_fmt="yuv420p10le"), pix_fmts, False, ["h264"], _plan(vcodec="copy"))
    assert (plan.vpix_fmt, plan.vcodec, plan.vdebug) == ("yuv420p", "h264", "video.pix_fmt")
    assert (plan.source_bit_depth, plan.bit_depth) == (10, 8)

  def test_analyzer_fps_dv_caps_frame_rate(self):
    mp = _make_mp()
    mp.settings.video_max_fps = 30
    mp.isDolbyVisionProfile5 = MagicMock(return_value=False)
    plan = mp._video_analyzer_fps_dv(self._info(fps=60.0), ["hevc"], AnalyzerRecommendations(), _plan(vfilter="f", vpreset="p"))
    assert (plan.vcodec, plan.vfps, plan.vdebug) == ("hevc", 30, "video.max-fps")
    assert (plan.vfilter, plan.vpreset, plan.dv_p5_copy) == ("f", "p", False)

  def test_analyzer_fps_dv_profile5_forces_copy(self):
    mp = _make_mp()
    mp.settings.video_max_fps = 0
    mp.isDolbyVisionProfile5 = MagicMock(return_value=True)
    plan = mp._video_analyzer_fps_dv(self._info(fps=24.0), ["hevc"], AnalyzerRecommendations(force_reencode=True), _plan(vcodec="copy", vfilter="f"))
    assert (plan.vcodec, plan.vfilter, plan.vfps, plan.dv_p5_copy) == ("copy", None, None, True)
    assert plan.vdebug == "video.analyzer-force-reencode.dv-p5-copy"

  def test_same_family_clamp_caps_bitrate_and_vbv(self):
    mp = _make_mp()
    plan = mp._video_same_family_clamp(self._info("hevc"), _plan(vcodec="hevc_qsv", vbitrate=9000, vbitrate_estimate=4000, vmaxrate="20000k", vbufsize="40000k"))
    assert (plan.vbitrate, plan.vmaxrate, plan.vbufsize) == (4000, "6000k", "12000k")

  def test_same_family_clamp_ignores_other_families_and_copy(self):
    mp = _make_mp()
    for codec, vcodec in (("h264", "hevc"), ("hevc", "copy")):
      plan = mp._video_same_family_clamp(self._info(codec), _plan(vcodec=vcodec, vbitrate=9000, vmaxrate="1k", vbufsize="2k"))
      assert (plan.vbitrate, plan.vmaxrate, plan.vbufsize) == (9000, "1k", "2k")

  def test_rate_control_raises_bitrate_to_floor(self):
    mp = _make_mp()
    mp.settings.vminbitrate = 1000
    plan = mp._video_rate_control(self._info(), _plan(vcodec="libx264", vbitrate=500, vmaxrate="400k", vbufsize="800k", vglobal_quality=0))
    assert (plan.vbitrate, plan.vmaxrate, plan.vbufsize, plan.vdebug) == (1000, "1000k", "2000k", "video.min-bitrate")

  def test_rate_control_drops_bitrate_for_icq(self):
    mp = _make_mp()
    mp.settings.vminbitrate = 0
    plan = mp._video_rate_control(self._info(), _plan(vcodec="libx264", vbitrate=5000, vmaxrate="6k", vbufsize="12k", vglobal_quality=23))
    assert (plan.vbitrate, plan.vmaxrate, plan.vbufsize, plan.vdebug) == (None, None, None, "video.icq")
