"""Regression tests for conversion-pipeline fixes in MediaProcessor.

Covers: full-software fallback for every hardware encoder family (no hw
filters/preopts survive), hybrid-aspect dims override (stretch scale),
collision-safe output naming, per-job language/metadata isolation, the
encoding_tool already-processed check, None-safe duplicate sorting,
codec-aware SEI bitstream filtering, mp4 subtitle container filtering,
QTFS IO-error recovery, Dolby Vision re-encode warning, explicit vpp_qsv
scale folding, and Emby/Jellyfin deleted-path notification.
"""

import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from converter import FFMpegConvertError
from converter.avcodecs import video_codec_list
from resources.config_schema import FallbackPolicy
from resources.mediaprocessor import MediaProcessor, _rewrite_options_for_full_sw, _swap_hw_codec_to_sw
from resources.metadata import MediaType

HW_TOKENS = ("qsv", "vaapi", "cuda", "npp", "nvenc", "hwupload", "hwmap", "hwdownload", "videotoolbox")
HW_PREOPT_FLAGS = ("-hwaccel", "-hwaccel_output_format", "-init_hw_device", "-filter_hw_device", "-qsv_device", "-vaapi_device", "-hwaccel_device")


def _video_argv(video):
  """Render the video stream options to an ffmpeg argv slice via the codec class."""
  codec = video["codec"]
  cls = next(c for c in video_codec_list if c.codec_name == codec)
  return cls().parse_options(dict(video))


def _ladder_mp(policy=FallbackPolicy.AGGRESSIVE):
  mp = MediaProcessor.__new__(MediaProcessor)
  mp.settings = MagicMock()
  mp.settings.fallback_policy = policy
  mp.log = MagicMock()
  mp.removeFile = MagicMock()
  return mp


def _run_to_full_sw(preopts, options):
  """Drive the ladder failing every tier except the software-encoder one."""
  mp = _ladder_mp()
  attempts = []

  def run_fn(pre, opts=None):
    opts = opts if opts is not None else options
    attempts.append((list(pre), opts))
    codec = opts["video"]["codec"]
    if codec in ("h264", "h265", "svtav1"):
      return None
    raise FFMpegConvertError("fail", "ffmpeg", "boom")

  mp._attempt_ladder(preopts, options, None, run_fn)
  return mp, attempts


def _assert_no_hw(preopts, argv):
  for flag in HW_PREOPT_FLAGS:
    assert flag not in preopts
  joined = " ".join(str(x) for x in argv)
  for token in HW_TOKENS:
    assert token not in joined, (token, joined)


class TestFullSoftwareTierAllHwFamilies:
  def test_qsv_full_sw_strips_vpp_qsv_and_device(self):
    preopts = ["-qsv_device", "/dev/dri/renderD128", "-hwaccel", "qsv", "-hwaccel_output_format", "qsv", "-vcodec", "hevc_qsv"]
    options = {
      "video": {
        "codec": "h265qsv",
        "filter": "vpp_qsv=w=1280:h=720:format=p010le",
        "pix_fmt": "p010le",
        "params": "-low_power 1 -look_ahead_depth 40",
        "preset": "veryslow",
        "global_quality": 22,
      }
    }
    mp, attempts = _run_to_full_sw(preopts, options)
    final_pre, final_opts = attempts[-1]
    assert final_opts["video"]["codec"] == "h265"
    argv = _video_argv(final_opts["video"])
    _assert_no_hw(final_pre, argv)
    vf = argv[argv.index("-vf") + 1]
    assert "scale=1280:720" in vf
    assert "format=yuv420p10le" in vf
    assert "-x265-params" not in argv  # hw flag-style params dropped
    assert argv[argv.index("-preset") + 1] == "veryslow"
    warnings = " ".join(c.args[0] for c in mp.log.warning.call_args_list if c.args)
    assert "full software pipeline" in warnings

  def test_vaapi_full_sw_without_hw_decoder_skips_straight_to_software(self):
    preopts = ["-init_hw_device", "vaapi=sma:/dev/dri/renderD128"]
    options = {"video": {"codec": "hevc_vaapi", "device": "sma", "filter": "scale_vaapi=w=1280:h=720:format=p010", "pix_fmt": "yuv420p10le"}}
    _mp, attempts = _run_to_full_sw(preopts, options)
    # hw, then full_sw (no -vcodec to strip so sw_decode is skipped; not QSV so no hw_alt).
    assert len(attempts) == 2
    final_pre, final_opts = attempts[-1]
    assert final_opts["video"]["codec"] == "h265"
    assert "device" not in final_opts["video"]
    argv = _video_argv(final_opts["video"])
    _assert_no_hw(final_pre, argv)
    assert "scale=1280:720" in argv[argv.index("-vf") + 1]

  def test_nvenc_full_sw_rewrites_positional_scale_cuda(self):
    preopts = ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda", "-vcodec", "hevc_cuvid"]
    options = {"video": {"codec": "hevc_nvenc", "filter": "scale_cuda=1280:720,hwdownload,format=nv12", "preset": "p7", "tune": "hq"}}
    _mp, attempts = _run_to_full_sw(preopts, options)
    final_pre, final_opts = attempts[-1]
    assert final_opts["video"]["codec"] == "h265"
    argv = _video_argv(final_opts["video"])
    _assert_no_hw(final_pre, argv)
    vf = argv[argv.index("-vf") + 1]
    assert vf.startswith("scale=1280:720")
    assert "format=yuv420p" in vf
    assert "-preset" not in argv
    assert "-tune" not in argv

  @pytest.mark.parametrize(
    ("hw", "sw"),
    [("h264_nvenc", "h264"), ("h264vaapi", "h264"), ("av1_vaapi", "svtav1"), ("av1nvenc", "svtav1"), ("hevc_videotoolbox", "h265"), ("h264qsv", "h264")],
  )
  def test_swap_maps_every_family(self, hw, sw):
    opts = {"video": {"codec": hw, "device": "sma", "global_quality": 20}}
    assert _swap_hw_codec_to_sw(opts) == hw
    assert opts["video"]["codec"] == sw
    assert "device" not in opts["video"]
    assert "global_quality" not in opts["video"]

  def test_operator_preopts_kept_when_no_hw_flags(self):
    """No hw preopts to strip must not wipe operator preopts."""
    options = {"video": {"codec": "h264_nvenc"}}
    _mp, attempts = _run_to_full_sw(["-probesize", "50M"], options)
    assert attempts[-1][0] == ["-probesize", "50M"]

  def test_sw_decode_only_policy_never_swaps_without_hw_decoder(self):
    mp = _ladder_mp(FallbackPolicy.SW_DECODE_ONLY)
    options = {"video": {"codec": "hevc_vaapi"}}

    def run_fn(_pre, _opts=None):
      raise FFMpegConvertError("fail", "ffmpeg", "boom")

    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder(["-init_hw_device", "vaapi=sma:/dev/dri/renderD128"], options, None, run_fn)
    assert options["video"]["codec"] == "hevc_vaapi"

  def test_rewrite_keeps_x26x_style_params_and_sw_filters(self):
    opts = {"video": {"codec": "h265", "filter": "yadif,hwupload,tonemap_vaapi=format=nv12", "params": "aq-mode=3:psy-rd=1"}}
    notes = _rewrite_options_for_full_sw(opts)
    assert opts["video"]["filter"] == "yadif"
    assert opts["video"]["params"] == "aq-mode=3:psy-rd=1"
    assert any("tonemap_vaapi" in n for n in notes)


# ---------------------------------------------------------------------------
# generateOptions-backed tests
# ---------------------------------------------------------------------------


def _gen_mp(tmp_yaml, **settings_overrides):
  with patch("resources.readsettings.ReadSettings._validate_binaries"):
    from resources.readsettings import ReadSettings

    settings = ReadSettings(tmp_yaml())
  settings.vcodec = ["h264"]
  for key, val in settings_overrides.items():
    setattr(settings, key, val)
  conv = MagicMock()
  conv.ffmpeg.codecs = {"h264": {"encoders": ["libx264"]}, "hevc": {"encoders": ["libx265"]}, "aac": {"encoders": ["aac"]}}
  conv.ffmpeg.pix_fmts = {"yuv420p": 8}
  conv.ffmpeg.bsfs = {"dovi_rpu", "filter_units", "hevc_mp4toannexb"}
  mp = MediaProcessor.__new__(MediaProcessor)
  mp.settings = settings
  mp.converter = conv
  mp.log = MagicMock()
  mp.deletesubs = set()
  from resources.subtitles import SubtitleProcessor

  mp.subtitles = SubtitleProcessor(mp)
  return mp


def _generate(mp, info, path="/fake/input.mkv"):
  with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
    options, *_ = mp.generateOptions(path, info=info)
  return options


class TestDimsOverrideStretch:
  def test_hybrid_override_scales_exactly_without_pad(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, video_dims_override=(1920, 1080))
    info = make_media_info(video_codec="h264", video_width=1920, video_height=1088)
    options = _generate(mp, info)
    video = options["video"]
    assert video["mode"] == "stretch"
    argv = _video_argv({**video, "src_width": 1920, "src_height": 1088})
    vf = argv[argv.index("-vf") + 1]
    assert "scale=1920:1080" in vf
    assert "pad=" not in vf


class TestBitstreamSeiFilter:
  def test_hevc_copy_uses_hevc_sei_types(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, removebvs=True)
    mp.settings.vcodec = ["hevc"]
    mp.hasBitstreamVideoSubs = MagicMock(return_value=True)
    info = make_media_info(video_codec="hevc")
    options = _generate(mp, info)
    assert options["video"]["codec"] == "copy"
    assert options["video"]["bsf"] == "filter_units=remove_types=39|40"

  def test_h264_uses_sei_type_6(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, removebvs=True)
    mp.hasBitstreamVideoSubs = MagicMock(return_value=True)
    info = make_media_info(video_codec="h264")
    options = _generate(mp, info)
    assert options["video"]["bsf"] == "filter_units=remove_types=6"


class TestDolbyVisionWarning:
  def test_reencoded_dv_source_warns(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, force_reencode=True)
    info = make_media_info(video_codec="h264")
    info.video.framedata = {"side_data_list": [{"side_data_type": "Dolby Vision Metadata"}]}
    _generate(mp, info)
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert any("[dolby-vision]" in w for w in warnings)


def _dv_info(make_media_info, profile, codec="hevc"):
  info = make_media_info(video_codec=codec)
  info.video.dv_profile = profile
  return info


def _warnings(mp):
  return [c.args[0] for c in mp.log.warning.call_args_list if c.args]


class TestDolbyVisionProfile5:
  def test_profile_5_is_copied_instead_of_reencoded(self, tmp_yaml, make_media_info):
    # Source hevc is not in vcodecs [h264], so it would normally be re-encoded.
    mp = _gen_mp(tmp_yaml)
    options = _generate(mp, _dv_info(make_media_info, 5))
    assert options["video"]["codec"] == "copy"
    assert not options["video"].get("filter")
    assert any("[dolby-vision-p5]" in w for w in _warnings(mp))

  def test_profile_5_overrides_force_reencode(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, force_reencode=True)
    assert _generate(mp, _dv_info(make_media_info, 5))["video"]["codec"] == "copy"

  @pytest.mark.parametrize("profile", [None, 7, 8])
  def test_other_profiles_still_reencode(self, tmp_yaml, make_media_info, profile):
    mp = _gen_mp(tmp_yaml)
    options = _generate(mp, _dv_info(make_media_info, profile))
    assert options["video"]["codec"] != "copy"
    assert not any("[dolby-vision-p5]" in w for w in _warnings(mp))

  def test_profile_5_is_never_burned(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml)
    mp.subtitles.burnSubtitleFilter = MagicMock(return_value="subtitles=x.srt")
    options = _generate(mp, _dv_info(make_media_info, 5))
    assert options["video"]["codec"] == "copy"
    assert "subtitles=" not in (options["video"].get("filter") or "")
    assert any("Not burning subtitles" in w for w in _warnings(mp))

  @pytest.mark.parametrize("profile,expected", [(5, True), (8, False), (None, False)])
  def test_is_dolby_vision_profile_5(self, make_media_info, profile, expected):
    assert MediaProcessor.isDolbyVisionProfile5(_dv_info(make_media_info, profile).video) is expected

  def test_non_hevc_profile_5_marker_is_ignored(self, make_media_info):
    assert MediaProcessor.isDolbyVisionProfile5(_dv_info(make_media_info, 5, codec="av1").video) is False

  @staticmethod
  def _postopts(mp, info, fmt="mp4"):
    mp.settings.output_format = fmt
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, _preopts, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    return options, postopts

  @pytest.mark.parametrize("profile,tag", [(5, "dvh1"), (8, "hvc1")])
  def test_copied_hevc_tag(self, tmp_yaml, make_media_info, profile, tag):
    mp = _gen_mp(tmp_yaml)
    mp.settings.vcodec = ["hevc", "h264"]  # hevc in the pool, so profile 8 is copied too
    _options, postopts = self._postopts(mp, _dv_info(make_media_info, profile))
    assert postopts[postopts.index("-tag:v") + 1] == tag

  def test_profile_5_copy_keeps_hdr_sei(self, tmp_yaml, make_media_info):
    # Pool pix_fmt is 8-bit, so the abandoned re-encode would not be HDR; the
    # copied source still is, and its HDR SEI must not be filtered out.
    mp = _gen_mp(tmp_yaml)
    info = _dv_info(make_media_info, 5)
    info.video.pix_fmt = "yuv420p10le"
    info.video.color = {"space": "bt2020nc", "transfer": "smpte2084", "primaries": "bt2020"}
    options = _generate(mp, info)
    assert options["video"]["codec"] == "copy"
    assert "filter_units" not in (options["video"].get("bsf") or "")

  @pytest.mark.parametrize("order", [("experimental", "unofficial"), ("unofficial", "experimental")])
  def test_strict_flags_collapse_to_most_permissive(self, order):
    # TrueHD/DTS/Opus in MP4 add -strict experimental and DV adds -strict
    # unofficial; FFMpeg.minstrict keeps one, the most permissive (-2), which
    # allows both, whatever order they were added in.
    from converter.ffmpeg import FFMpeg

    cmds = ["ffmpeg", "-strict", order[0], "-strict", order[1]]
    FFMpeg.minstrict(None, cmds)
    assert cmds.count("-strict") == 1 and cmds[cmds.index("-strict") + 1] == "-2"

  def test_container_dv_record_sets_strict_unofficial(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      _options, _preopts, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=_dv_info(make_media_info, 8))
    assert postopts[postopts.index("-strict") + 1] == "unofficial"


class TestStripDolbyVision:
  @staticmethod
  def _run(mp, info, vcodecs=("hevc", "h264")):
    mp.settings.vcodec = list(vcodecs)
    mp.settings.output_format = "mp4"
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, _preopts, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    return options, postopts

  def test_profile_8_copy_strips_rpu_record_and_el(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml)
    mp.settings.strip_dolby_vision = True
    options, postopts = self._run(mp, _dv_info(make_media_info, 8))
    assert options["video"]["codec"] == "copy"
    bsf = options["video"]["bsf"]
    assert bsf.startswith("dovi_rpu=strip=1,filter_units=remove_types=")
    assert "63" in bsf.rsplit("=", 1)[1].split("|")
    assert "unofficial" not in postopts
    assert postopts[postopts.index("-tag:v") + 1] == "hvc1"

  def test_side_data_only_source_keeps_dolby_vision(self, tmp_yaml, make_media_info):
    # Frame side data alone does not name the profile; it could be profile 5,
    # which has no base layer, so Dolby Vision is kept.
    mp = _gen_mp(tmp_yaml)
    mp.settings.strip_dolby_vision = True
    info = make_media_info(video_codec="hevc")
    info.video.framedata = {"side_data_list": [{"side_data_type": "Dolby Vision Metadata"}]}
    options, postopts = self._run(mp, info)
    assert "dovi_rpu" not in (options["video"].get("bsf") or "")
    assert postopts[postopts.index("-strict") + 1] == "unofficial"
    assert any("profile is unknown" in w for w in _warnings(mp))

  def test_ffmpeg_without_dovi_rpu_keeps_dolby_vision(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml)
    mp.settings.strip_dolby_vision = True
    mp.converter.ffmpeg.bsfs = {"filter_units"}
    options, postopts = self._run(mp, _dv_info(make_media_info, 8))
    assert "dovi_rpu" not in (options["video"].get("bsf") or "")
    assert postopts[postopts.index("-strict") + 1] == "unofficial"
    assert any("no dovi_rpu bitstream filter" in w for w in _warnings(mp))

  def test_av1_output_strips_without_filter_units(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml)
    mp.settings.strip_dolby_vision = True
    assert mp._video_bsf(_dv_info(make_media_info, 10, codec="av1").video, "av1") == "dovi_rpu=strip=1"

  def test_copy_fallback_strips(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml)
    mp.settings.strip_dolby_vision = True
    mp.settings.output_format = "mkv"
    video = _dv_info(make_media_info, 8).video
    assert mp._copy_video_bsf(video, "mkv", mp._video_bsf(video, video.codec)).startswith("dovi_rpu=strip=1")

  def test_reencode_to_hevc_strips_output(self, tmp_yaml, make_media_info):
    # libx265 re-emits the RPU from frame side data, so the encoded stream is filtered too.
    mp = _gen_mp(tmp_yaml, force_reencode=True)
    mp.settings.strip_dolby_vision = True
    options, _postopts = self._run(mp, _dv_info(make_media_info, 8), vcodecs=("h265",))
    assert options["video"]["codec"] != "copy"
    assert options["video"]["bsf"].startswith("dovi_rpu=strip=1")

  def test_profile_5_keeps_dolby_vision_and_warns(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml)
    mp.settings.strip_dolby_vision = True
    options, postopts = self._run(mp, _dv_info(make_media_info, 5))
    assert "dovi_rpu" not in (options["video"].get("bsf") or "")
    assert postopts[postopts.index("-strict") + 1] == "unofficial"
    assert any("strip-dolby-vision is on" in w and "[dolby-vision-p5]" in w for w in _warnings(mp))

  def test_off_by_default(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml)
    assert mp.settings.strip_dolby_vision is False
    options, postopts = self._run(mp, _dv_info(make_media_info, 8))
    assert "dovi_rpu" not in (options["video"].get("bsf") or "")
    assert postopts[postopts.index("-strict") + 1] == "unofficial"

  def test_config_key_default_and_profile_overlay(self, tmp_yaml):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.readsettings import ReadSettings

      overrides = {"base": {"video": {"strip-dolby-vision": True}}, "profiles": {"keep-dv": {"video": {"strip-dolby-vision": False}}}}
      assert ReadSettings(tmp_yaml({})).strip_dolby_vision is False
      assert ReadSettings(tmp_yaml(overrides)).strip_dolby_vision is True
      assert ReadSettings(tmp_yaml(overrides), profile="keep-dv").strip_dolby_vision is False

  def test_avc_profile_9_copy_keeps_strict_unofficial(self, tmp_yaml, make_media_info):
    # dovi_rpu only runs for HEVC/AV1 output, so the DOVI record stays on an
    # AVC copy and the MP4 muxer still needs -strict unofficial to write it.
    mp = _gen_mp(tmp_yaml)
    mp.settings.strip_dolby_vision = True
    options, postopts = self._run(mp, _dv_info(make_media_info, 9, codec="h264"), vcodecs=("h264",))
    assert options["video"]["codec"] == "copy"
    assert "dovi_rpu" not in (options["video"].get("bsf") or "")
    assert postopts[postopts.index("-strict") + 1] == "unofficial"
    assert any("copied video is h264, which dovi_rpu cannot strip" in w and "[strip-dolby-vision]" in w for w in _warnings(mp))

  def test_reencode_to_h264_uses_generic_dolby_vision_warning(self, tmp_yaml, make_media_info):
    # The H.264 encoder drops Dolby Vision anyway, so the strip skip is not reported;
    # the generic [dolby-vision] re-encode warning explains the loss instead.
    mp = _gen_mp(tmp_yaml, force_reencode=True)
    mp.settings.strip_dolby_vision = True
    info = _dv_info(make_media_info, 8)
    info.video.framedata = {"side_data_list": [{"side_data_type": "Dolby Vision Metadata"}]}
    options, _postopts = self._run(mp, info, vcodecs=("h264",))
    assert options["video"]["codec"] != "copy"
    warnings = _warnings(mp)
    assert not any("cannot strip" in w for w in warnings)
    assert any("[dolby-vision]" in w for w in warnings)

  def test_h264_output_has_no_dovi_filter(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml)
    mp.settings.strip_dolby_vision = True
    assert mp._video_bsf(_dv_info(make_media_info, 8).video, "h264") is None


class TestPerJobIsolation:
  def test_original_language_does_not_leak_between_files(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, audio_original_language=True, subtitle_original_language=True)
    mp.settings.awl = ["eng"]
    mp.settings.swl = ["eng"]
    mp.settings.adl = None
    mp.settings.sdl = None
    info = make_media_info()

    awl, swl = mp.safeLanguage(info, MagicMock(original_language="jpn"))
    assert "jpn" in awl
    assert mp.settings.awl == ["eng"]
    assert mp.settings.swl == ["eng"]
    assert mp.settings.adl == "jpn"  # job-scoped default while this file runs

    awl, swl = mp.safeLanguage(make_media_info(), MagicMock(original_language="fra"))
    assert "jpn" not in awl and "fra" in awl
    assert mp.settings.adl == "fra"

    mp.safeLanguage(make_media_info(), None)
    assert mp.settings.adl is None
    assert mp.settings.sdl is None

  def test_external_metadata_does_not_flip_strip_metadata_setting(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, strip_metadata=True)
    mp.scanForExternalMetadata = MagicMock(return_value="/fake/input.txt")
    options = _generate(mp, make_media_info())
    assert options["_keep_metadata"] is True
    assert mp.settings.strip_metadata is True
    mp.scanForExternalMetadata = MagicMock(return_value=None)
    assert "_keep_metadata" not in _generate(mp, make_media_info())


class TestExplicitQsvScaleFold:
  def test_width_folds_into_explicit_vpp_qsv(self, make_media_info):
    mp = MediaProcessor.__new__(MediaProcessor)
    mp.log = MagicMock()
    info = make_media_info(video_width=3840, video_height=2160)
    video = {"codec": "h265qsv", "filter": "vpp_qsv=format=p010le", "width": 1920, "pix_fmt": "p010le"}
    mp._fold_scale_into_explicit_qsv_filter(info, video)
    assert video["filter"] == "vpp_qsv=format=p010le:w=1920:h=1080"
    assert "width" not in video and "height" not in video
    argv = _video_argv(video)
    joined = " ".join(str(x) for x in argv)
    assert joined.count("vpp_qsv") + joined.count("scale_qsv") == 1

  def test_no_qsv_segment_leaves_options(self, make_media_info):
    mp = MediaProcessor.__new__(MediaProcessor)
    mp.log = MagicMock()
    video = {"codec": "h265qsv", "filter": "yadif", "width": 1920}
    mp._fold_scale_into_explicit_qsv_filter(make_media_info(), video)
    assert video == {"codec": "h265qsv", "filter": "yadif", "width": 1920}


# ---------------------------------------------------------------------------
# Output naming / overwrite safety
# ---------------------------------------------------------------------------


def _convert_mp(tmp_path, temp_extension=None, delete=True):
  mp = MediaProcessor.__new__(MediaProcessor)
  mp.settings = MagicMock()
  mp.settings.output_extension = "mp4"
  mp.settings.output_dir = None
  mp.settings.temp_extension = temp_extension
  mp.settings.delete = delete
  mp.settings.strip_metadata = False
  mp.settings.burn_subtitles = False
  mp.settings.fallback_policy = FallbackPolicy.AGGRESSIVE
  mp.log = MagicMock()
  mp.converter = MagicMock()
  mp.setPermissions = MagicMock()
  return mp


def _fake_convert(written):
  def fake(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
    written.append((outputfile, strip_metadata))
    with open(outputfile, "wb") as fh:
      fh.write(b"new")
    yield None, ["ffmpeg"]
    yield 100, ""

  return fake


class TestOutputCollision:
  def test_temp_extension_never_replaces_existing_final_file(self, tmp_path):
    mp = _convert_mp(tmp_path, temp_extension="part")
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"src")
    existing = tmp_path / "movie.mp4"
    existing.write_bytes(b"unrelated")
    written = []
    mp.converter.convert = _fake_convert(written)
    result, _ = mp.convert({"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []}, [], [], False, None)
    assert result == str(tmp_path / "movie.2.mp4")
    assert written[0][0] == str(tmp_path / "movie.2.part")
    assert existing.read_bytes() == b"unrelated"

  def test_delete_true_numbers_instead_of_removing_existing(self, tmp_path):
    mp = _convert_mp(tmp_path, delete=True)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"src")
    existing = tmp_path / "movie.mp4"
    existing.write_bytes(b"unrelated")
    mp.converter.convert = _fake_convert([])
    result, _ = mp.convert({"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []}, [], [], False, None)
    assert result == str(tmp_path / "movie.2.mp4")
    assert existing.read_bytes() == b"unrelated"

  def test_keep_metadata_option_overrides_strip_per_job(self, tmp_path):
    mp = _convert_mp(tmp_path)
    mp.settings.strip_metadata = True
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"src")
    written = []
    mp.converter.convert = _fake_convert(written)
    mp.convert({"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": [], "_keep_metadata": True}, [], [], False, None)
    assert written[0][1] is False

  def test_unexpected_error_removes_partial_output(self, tmp_path):
    mp = _convert_mp(tmp_path, temp_extension="part")
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"src")
    mp.removeFile = MagicMock(side_effect=lambda p, *a, **k: os.remove(p) or True)

    def boom(outputfile, opts, timeout=None, preopts=None, postopts=None, strip_metadata=False, info=None):
      with open(outputfile, "wb") as fh:
        fh.write(b"partial")
      yield None, ["ffmpeg"]
      raise OSError("disk full")

    mp.converter.convert = boom
    result, inp = mp.convert({"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []}, [], [], False, None)
    assert result is None
    assert inp == str(src)
    assert not (tmp_path / "movie.part").exists()


class TestConvertReplacesStaleOutput:
  """convert()'s own final-name collision check (not the output_dir restore path)."""

  @staticmethod
  def _tags(tool="SMA-NG:old.release.mkv", tmdb=None, tvdb=None, imdb=None, season=None, episode=None):
    d = {}
    if tool is not None:
      d["\xa9too"] = [tool]
    for name, val in (("TMDB", tmdb), ("TVDB", tvdb), ("IMDB", imdb)):
      if val is not None:
        d["----:com.apple.iTunes:" + name] = [str(val).encode()]
    if season is not None:
      d["tvsn"] = [season]
    if episode is not None:
      d["tves"] = [episode]
    holder = MagicMock()
    holder.tags = d
    return holder

  @staticmethod
  def _tv(tmdb=1, tvdb=2, season=1, episode=3):
    return SimpleNamespace(mediatype=MediaType.TV, tmdbid=tmdb, tvdbid=tvdb, imdbid=None, season=season, episode=episode)

  def test_matching_earlier_sma_output_is_replaced_not_numbered(self, tmp_path):
    mp = _convert_mp(tmp_path, delete=True)
    mp._recycle_to_bin = MagicMock(return_value=True)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"src")
    existing = tmp_path / "movie.mp4"
    existing.write_bytes(b"old-output")
    mp.converter.convert = _fake_convert([])
    tags = self._tags(tmdb=1, tvdb=2, season=1, episode=3)
    with patch("resources.mediaprocessor.MP4", return_value=tags):
      result, _ = mp.convert(
        {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []},
        [],
        [],
        False,
        None,
        tagdata=self._tv(),
      )
    assert result == str(existing)
    assert existing.read_bytes() == b"new"
    mp._recycle_to_bin.assert_called_once_with(str(existing))

  def test_different_episode_is_still_numbered(self, tmp_path):
    mp = _convert_mp(tmp_path, delete=True)
    mp._recycle_to_bin = MagicMock(return_value=True)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"src")
    existing = tmp_path / "movie.mp4"
    existing.write_bytes(b"old-output")
    mp.converter.convert = _fake_convert([])
    tags = self._tags(tmdb=1, season=1, episode=4)
    with patch("resources.mediaprocessor.MP4", return_value=tags):
      result, _ = mp.convert(
        {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []},
        [],
        [],
        False,
        None,
        tagdata=self._tv(episode=3),
      )
    assert result == str(tmp_path / "movie.2.mp4")
    assert existing.read_bytes() == b"old-output"
    mp._recycle_to_bin.assert_not_called()

  def test_recycle_failure_keeps_existing_and_numbers(self, tmp_path):
    mp = _convert_mp(tmp_path, delete=True)
    mp._recycle_to_bin = MagicMock(return_value=False)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"src")
    existing = tmp_path / "movie.mp4"
    existing.write_bytes(b"old-output")
    mp.converter.convert = _fake_convert([])
    tags = self._tags(tmdb=1, season=1, episode=3)
    with patch("resources.mediaprocessor.MP4", return_value=tags):
      result, _ = mp.convert(
        {"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []},
        [],
        [],
        False,
        None,
        tagdata=self._tv(),
      )
    assert result == str(tmp_path / "movie.2.mp4")
    assert existing.read_bytes() == b"old-output"

  def test_matching_marker_without_tagdata_is_not_replaced(self, tmp_path):
    mp = _convert_mp(tmp_path, delete=True)
    mp._recycle_to_bin = MagicMock(return_value=True)
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"src")
    existing = tmp_path / "movie.mp4"
    existing.write_bytes(b"old-output")
    mp.converter.convert = _fake_convert([])
    tags = self._tags(tmdb=1, season=1, episode=3)
    with patch("resources.mediaprocessor.MP4", return_value=tags):
      result, _ = mp.convert({"source": [str(src)], "audio": [{"codec": "aac"}], "video": {}, "subtitle": []}, [], [], False, None)
    assert result == str(tmp_path / "movie.2.mp4")
    assert existing.read_bytes() == b"old-output"
    mp._recycle_to_bin.assert_not_called()


class TestRestoreFromOutputCollision:
  def _mp(self, tmp_path, delete):
    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = MagicMock()
    mp.settings.output_dir = str(tmp_path / "out")
    mp.settings.moveto = None
    mp.settings.delete = delete
    mp.settings.output_extension = "mp4"
    mp.log = MagicMock()
    mp.removeFile = MagicMock(side_effect=lambda p, *a, **k: os.remove(p) or True)
    (tmp_path / "out").mkdir()
    (tmp_path / "in").mkdir()
    return mp

  def test_delete_false_keeps_same_named_original(self, tmp_path):
    mp = self._mp(tmp_path, delete=False)
    src = tmp_path / "in" / "movie.mp4"
    src.write_bytes(b"original")
    out = tmp_path / "out" / "movie.mp4"
    out.write_bytes(b"converted")
    result = mp.restoreFromOutput(str(src), str(out))
    assert result == str(tmp_path / "in" / "movie.2.mp4")
    assert src.read_bytes() == b"original"
    assert (tmp_path / "in" / "movie.2.mp4").read_bytes() == b"converted"

  def test_delete_true_replaces_input_by_design(self, tmp_path):
    mp = self._mp(tmp_path, delete=True)
    src = tmp_path / "in" / "movie.mp4"
    src.write_bytes(b"original")
    out = tmp_path / "out" / "movie.mp4"
    out.write_bytes(b"converted")
    result = mp.restoreFromOutput(str(src), str(out))
    assert result == str(src)
    assert src.read_bytes() == b"converted"

  def test_unrelated_existing_file_is_never_replaced(self, tmp_path):
    mp = self._mp(tmp_path, delete=True)
    src = tmp_path / "in" / "movie.mkv"
    src.write_bytes(b"source")
    other = tmp_path / "in" / "movie.mp4"
    other.write_bytes(b"unrelated")
    out = tmp_path / "out" / "movie.mp4"
    out.write_bytes(b"converted")
    result = mp.restoreFromOutput(str(src), str(out))
    assert result == str(tmp_path / "in" / "movie.2.mp4")
    assert other.read_bytes() == b"unrelated"

  @staticmethod
  def _tags(tool="SMA-NG:old.release.mkv", tmdb=None, tvdb=None, imdb=None, season=None, episode=None):
    d = {}
    if tool is not None:
      d["\xa9too"] = [tool]
    for name, val in (("TMDB", tmdb), ("TVDB", tvdb), ("IMDB", imdb)):
      if val is not None:
        d["----:com.apple.iTunes:" + name] = [str(val).encode()]
    if season is not None:
      d["tvsn"] = [season]
    if episode is not None:
      d["tves"] = [episode]
    holder = MagicMock()
    holder.tags = d
    return holder

  @staticmethod
  def _tv(tmdb=1, tvdb=2, season=1, episode=3):
    return SimpleNamespace(mediatype=MediaType.TV, tmdbid=tmdb, tvdbid=tvdb, imdbid=None, season=season, episode=episode)

  @staticmethod
  def _movie(tmdb=7, imdb="tt1"):
    return SimpleNamespace(mediatype=MediaType.Movie, tmdbid=tmdb, imdbid=imdb, tvdbid=None, season=None, episode=None)

  def _run(self, tmp_path, tags, tagdata, delete=True, recycle=True):
    mp = self._mp(tmp_path, delete=delete)
    mp._recycle_to_bin = MagicMock(return_value=recycle)
    src = tmp_path / "in" / "regrab.release.mkv"
    src.write_bytes(b"regrab")
    old = tmp_path / "in" / "movie.mp4"
    old.write_bytes(b"old-output")
    out = tmp_path / "out" / "movie.mp4"
    out.write_bytes(b"converted")
    with patch("resources.mediaprocessor.MP4", return_value=tags):
      result = mp.restoreFromOutput(str(src), str(out), tagdata=tagdata)
    return mp, old, result

  def test_regrab_different_source_name_same_episode_is_replaced(self, tmp_path):
    mp, old, result = self._run(tmp_path, self._tags(tmdb=1, tvdb=2, season=1, episode=3), self._tv())
    assert result == str(old)
    assert old.read_bytes() == b"converted"
    assert not (tmp_path / "in" / "movie.2.mp4").exists()
    mp._recycle_to_bin.assert_called_once_with(str(old))

  def test_same_filename_different_episode_is_numbered(self, tmp_path):
    mp, old, result = self._run(tmp_path, self._tags(tmdb=1, season=1, episode=4), self._tv(episode=3))
    assert result == str(tmp_path / "in" / "movie.2.mp4")
    assert old.read_bytes() == b"old-output"
    mp._recycle_to_bin.assert_not_called()
    assert "different episode" in str(mp.log.info.call_args_list)

  def test_different_season_is_numbered(self, tmp_path):
    _, old, result = self._run(tmp_path, self._tags(tmdb=1, season=2, episode=3), self._tv(season=1))
    assert result == str(tmp_path / "in" / "movie.2.mp4")

  def test_tvdb_used_when_tmdb_missing_on_target(self, tmp_path):
    _, old, result = self._run(tmp_path, self._tags(tvdb=2, season=1, episode=3), self._tv())
    assert result == str(old)

  @pytest.mark.parametrize(
    "tags,kind",
    [
      (dict(season=1, episode=3), "tv"),  # target lacks ids
      (dict(tmdb=1, season=1, episode=3), "none"),  # job has no tagdata
      (dict(tmdb=1), "tv"),  # target lacks season/episode
      (dict(tmdb=1, season=1, episode=3), "noid"),  # job lacks ids
    ],
  )
  def test_marker_without_comparable_ids_is_numbered_with_reason(self, tmp_path, tags, kind):
    td = {"tv": self._tv(), "none": None, "noid": self._tv(tmdb=None, tvdb=None)}[kind]
    mp, old, result = self._run(tmp_path, self._tags(**tags), td)
    assert result == str(tmp_path / "in" / "movie.2.mp4")
    assert old.read_bytes() == b"old-output"
    mp._recycle_to_bin.assert_not_called()
    assert "identity not comparable" in str(mp.log.info.call_args_list)

  @pytest.mark.parametrize("tool", ["Lavf60.3.100", None])
  def test_non_sma_file_with_matching_ids_is_numbered(self, tmp_path, tool):
    mp, old, result = self._run(tmp_path, self._tags(tool=tool, tmdb=1, season=1, episode=3), self._tv())
    assert result == str(tmp_path / "in" / "movie.2.mp4")
    assert old.read_bytes() == b"old-output"
    mp._recycle_to_bin.assert_not_called()
    assert "no SMA marker" in str(mp.log.info.call_args_list)

  def test_movie_replaced_by_tmdb_id(self, tmp_path):
    _, old, result = self._run(tmp_path, self._tags(tmdb=7), self._movie())
    assert result == str(old)

  def test_movie_different_tmdb_numbered(self, tmp_path):
    _, old, result = self._run(tmp_path, self._tags(tmdb=8), self._movie())
    assert result == str(tmp_path / "in" / "movie.2.mp4")

  def test_movie_falls_back_to_imdb(self, tmp_path):
    _, old, result = self._run(tmp_path, self._tags(imdb="tt1"), self._movie())
    assert result == str(old)

  def test_recycle_failure_keeps_existing_and_numbers(self, tmp_path):
    mp, old, result = self._run(tmp_path, self._tags(tmdb=1, season=1, episode=3), self._tv(), recycle=False)
    assert result == str(tmp_path / "in" / "movie.2.mp4")
    assert old.read_bytes() == b"old-output"

  def test_not_replaced_when_delete_off(self, tmp_path):
    mp, old, result = self._run(tmp_path, self._tags(tmdb=1, season=1, episode=3), self._tv(), delete=False)
    assert result == str(tmp_path / "in" / "movie.2.mp4")
    mp._recycle_to_bin.assert_not_called()

  def test_unreadable_target_is_not_replaced(self, tmp_path):
    mp = self._mp(tmp_path, delete=True)
    src = tmp_path / "in" / "movie.mkv"
    src.write_bytes(b"regrab")
    old = tmp_path / "in" / "movie.mp4"
    old.write_bytes(b"not an mp4")
    out = tmp_path / "out" / "movie.mp4"
    out.write_bytes(b"converted")
    result = mp.restoreFromOutput(str(src), str(out))
    assert result == str(tmp_path / "in" / "movie.2.mp4")
    assert old.read_bytes() == b"not an mp4"

  def test_identical_bypass_copy_is_not_duplicated(self, tmp_path):
    mp = self._mp(tmp_path, delete=False)
    src = tmp_path / "in" / "movie.mp4"
    src.write_bytes(b"same")
    out = tmp_path / "out" / "movie.mp4"
    out.write_bytes(b"same")
    result = mp.restoreFromOutput(str(src), str(out))
    assert result == str(src)
    assert not out.exists()
    assert not (tmp_path / "in" / "movie.2.mp4").exists()


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


class TestAlreadyProcessedCheck:
  def _mp(self):
    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = MagicMock()
    mp.settings.output_extension = "mp4"
    mp.settings.force_convert = False
    mp.settings.process_same_extensions = True
    mp.settings.bypass_copy_all = False
    mp.log = MagicMock()
    return mp

  @pytest.mark.parametrize("meta", [{"encoding_tool": "sma-ng", "encoder": "lavf61.7.100"}, {"encoder": "sma-ng"}, {"encoding_tool": "SMA-NG"}])
  def test_detects_stamp(self, meta):
    info = MagicMock()
    info.format.metadata = meta
    assert self._mp().canBypassConvert("/x/movie.mp4", info) is True

  def test_lavf_only_is_not_processed(self):
    info = MagicMock()
    info.format.metadata = {"encoder": "lavf61.7.100"}
    assert self._mp().canBypassConvert("/x/movie.mp4", info) is False


class TestDuplicateStreamSortNoneBitrate:
  def test_none_bitrate_sorts_last(self):
    mp = MediaProcessor.__new__(MediaProcessor)
    mp.getSourceStream = MagicMock(return_value=MagicMock(disposition={"default": False}))
    opts = [{"codec": "copy", "bitrate": None, "map": 1}, {"codec": "copy", "bitrate": 640, "map": 2}]
    mp.duplicateStreamSort(opts, MagicMock())
    assert [o["map"] for o in opts] == [2, 1]


class TestMp4SubtitleContainerFilter:
  def _mp(self, fmt="mp4"):
    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = MagicMock()
    mp.settings.output_format = fmt
    mp.settings.embedsubs = True
    mp.settings.embedimgsubs = True
    mp.log = MagicMock()
    return mp

  def test_srt_pool_entry_skipped_for_mov_text(self):
    assert self._mp()._select_subtitle_codec("subrip", False, True, scodecs=["srt", "mov_text"], scodecs_image=[]) == "mov_text"

  def test_text_falls_back_to_mov_text(self):
    assert self._mp()._select_subtitle_codec("ass", False, True, scodecs=["ass", "srt"], scodecs_image=[]) == "mov_text"

  def test_pgs_copy_not_embeddable_in_mp4(self):
    assert self._mp()._select_subtitle_codec("hdmv_pgs_subtitle", True, True, scodecs=[], scodecs_image=["hdmv_pgs_subtitle"]) is None

  def test_image_falls_through_to_dvdsub(self):
    assert self._mp()._select_subtitle_codec("hdmv_pgs_subtitle", True, True, scodecs=[], scodecs_image=["pgs", "dvdsub"]) == "dvdsub"

  def test_mov_text_copy_kept(self):
    assert self._mp()._select_subtitle_codec("mov_text", False, True, scodecs=["mov_text"], scodecs_image=[]) == "copy"

  def test_mkv_output_unfiltered(self):
    assert self._mp("mkv")._select_subtitle_codec("subrip", False, True, scodecs=["srt"], scodecs_image=[]) == "srt"


class TestQtfsIoError:
  def test_io_error_keeps_file_and_cleans_partial(self, tmp_path):
    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = MagicMock()
    mp.settings.relocate_moov = True
    mp.settings.output_format = "mp4"
    mp.log = MagicMock()
    mp.removeFile = MagicMock(return_value=True)
    f = tmp_path / "movie.mp4"
    f.write_bytes(b"data")

    def fail(src, dst):
      with open(dst, "wb") as fh:
        fh.write(b"half")
      raise OSError("No space left on device")

    with patch("qtfaststart.processor.process", side_effect=fail):
      assert mp.QTFS(str(f)) == str(f)
    assert f.read_bytes() == b"data"
    assert not (tmp_path / "movie.mp4.QTFS").exists()


class TestDefaultDispositionSentinel:
  def test_disposition_gets_valid_default_flag(self):
    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = MagicMock()
    mp.settings.adl = "eng"
    mp.settings.audio_sorting_default = []
    mp.log = MagicMock()
    stream = {"language": "eng", "codec": "aac", "channels": 2, "disposition": "+comment"}
    mp.setDefaultAudioStream([stream])
    assert "DOESTHISEVENWORK" not in stream["disposition"]
    assert "+default" in stream["disposition"]


class TestPostDeletedPath:
  def _mp(self):
    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = MagicMock()
    mp.settings.postprocess = False
    mp.settings.Plex = {}
    mp.settings.autoscan_instances = None
    mp.settings.emby_instances = [{"url": "x"}]
    mp.settings.jellyfin_instances = [{"url": "y"}]
    mp.log = MagicMock()
    return mp

  def test_missing_different_input_reported_deleted(self, tmp_path):
    out = tmp_path / "movie.mp4"
    out.write_bytes(b"x")
    gone = str(tmp_path / "movie.mkv")
    with patch("resources.mediaprocessor.emby_refresh.refreshEmby") as emby, patch("resources.mediaprocessor.jellyfin_refresh.refreshJellyfin") as jf:
      self._mp().post([str(out)], "movie", input_path=gone)
    assert emby.call_args.kwargs["deleted_path"] == gone
    assert jf.call_args.kwargs["deleted_path"] == gone

  def test_existing_or_same_input_not_reported(self, tmp_path):
    out = tmp_path / "movie.mp4"
    out.write_bytes(b"x")
    kept = tmp_path / "movie.mkv"
    kept.write_bytes(b"x")
    with patch("resources.mediaprocessor.emby_refresh.refreshEmby") as emby, patch("resources.mediaprocessor.jellyfin_refresh.refreshJellyfin") as jf:
      self._mp().post([str(out)], "movie", input_path=str(kept))
      self._mp().post([str(out)], "movie", input_path=str(out))
    assert all(c.kwargs["deleted_path"] is None for c in emby.call_args_list)
    assert all(c.kwargs["deleted_path"] is None for c in jf.call_args_list)


class TestMaxFps:
  @pytest.mark.parametrize(
    "src_fps,max_fps,expected",
    [
      (47.952, 23.976, 24000 / 1001),  # double-rate source halved
      (29.97, 23.976, 24000 / 1001),
      (59.94, 29.97, 30000 / 1001),  # NTSC rationals, not the rounded values
      (50.0, 25.0, 25.0),
      (29.97, 23.98, 24000 / 1001),  # near-NTSC value snapped to the exact rate
      # Cap 25: nothing above the standard 24/25 fps, each source to its own family.
      (50.0, 25.0, 25.0),
      (29.97, 25.0, 24000 / 1001),
      (59.94, 25.0, 24000 / 1001),
      (47.952, 25.0, 24000 / 1001),
      (30.0, 25.0, 24.0),
      (60.0, 25.0, 24.0),
      (25.0, 23.976, 24000 / 1001),  # PAL under a film cap: never 24.000 above the cap
    ],
  )
  def test_faster_source_is_reencoded_at_the_cap(self, tmp_yaml, make_media_info, src_fps, max_fps, expected):
    mp = _gen_mp(tmp_yaml, video_max_fps=max_fps)
    info = make_media_info(video_codec="h264")  # h264 is in the pool, so it would otherwise be copied
    info.video.fps = src_fps
    video = _generate(mp, info)["video"]
    assert video["codec"] != "copy"
    assert video["fps"] == pytest.approx(expected)
    assert ".max-fps" in video["debug"]

  @pytest.mark.parametrize("src_fps,max_fps", [(23.976, 23.976), (23.976023976, 23.976), (24.0, 23.976), (25.0, 0), (25.0, 30.0), (23.976, 25.0), (24.0, 25.0), (25.0, 25.0)])
  def test_source_at_or_under_the_cap_is_untouched(self, tmp_yaml, make_media_info, src_fps, max_fps):
    # 24.0 vs 23.976 is within the 0.2 % slack: not worth dropping one frame in a thousand.
    mp = _gen_mp(tmp_yaml, video_max_fps=max_fps)
    info = make_media_info(video_codec="h264")
    info.video.fps = src_fps
    video = _generate(mp, info)["video"]
    assert video["codec"] == "copy"
    assert "fps" not in video

  def test_dolby_vision_profile_5_keeps_its_rate(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, video_max_fps=23.976)
    info = _dv_info(make_media_info, 5)
    info.video.fps = 59.94
    video = _generate(mp, info)["video"]
    assert video["codec"] == "copy" and "fps" not in video

  def test_cap_reaches_the_ffmpeg_command_and_skips_vfr_passthrough(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, video_max_fps=23.976)
    mp.settings.output_format = "mp4"
    mp._source_likely_vfr = MagicMock(return_value=True)
    info = make_media_info(video_codec="h264")
    info.video.fps = 29.97
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, _pre, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    argv = _video_argv(options["video"])
    assert float(argv[argv.index("-r:v") + 1]) == pytest.approx(24000 / 1001)
    assert "-fps_mode" not in postopts


class TestMaxFpsConfig:
  def _settings(self, tmp_yaml, overrides, profile=None):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.readsettings import ReadSettings

      return ReadSettings(tmp_yaml(overrides), profile=profile)

  def test_kebab_key_and_profile_overlay(self, tmp_yaml):
    overrides = {"base": {"video": {"max-fps": 23.976}}, "profiles": {"preserve": {"video": {"max-fps": 0}}}}
    assert self._settings(tmp_yaml, overrides).video_max_fps == 23.976
    assert self._settings(tmp_yaml, overrides, profile="preserve").video_max_fps == 0

  def test_default_is_off(self, tmp_yaml):
    assert self._settings(tmp_yaml, {}).video_max_fps == 0

  def test_negative_is_rejected(self, tmp_yaml):
    from resources.config_loader import ConfigError

    with pytest.raises((ConfigError, ValueError, SystemExit)):
      self._settings(tmp_yaml, {"base": {"video": {"max-fps": -1}}})


class TestMaxFpsPostopts:
  @pytest.mark.parametrize(
    "user_postopts,kept",
    [
      (["-fps_mode", "passthrough"], []),
      (["-vsync", "vfr", "-movflags", "+faststart"], ["-movflags", "+faststart"]),
      (["-fps_mode:v", "passthrough"], []),
      (["-fps_mode", "cfr"], ["-fps_mode", "cfr"]),
    ],
  )
  def test_non_cfr_fps_mode_is_dropped_under_the_cap(self, tmp_yaml, make_media_info, user_postopts, kept):
    mp = _gen_mp(tmp_yaml, video_max_fps=23.976)
    mp.settings.postopts = list(user_postopts)
    info = make_media_info(video_codec="h264")
    info.video.fps = 29.97
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      _options, _pre, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    tail = [x for x in postopts if x in ("-fps_mode", "-fps_mode:v", "-vsync", "passthrough", "vfr", "cfr", "-movflags", "+faststart")]
    assert tail == kept

  def test_user_fps_mode_untouched_without_the_cap(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml)
    mp.settings.postopts = ["-fps_mode", "passthrough"]
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      _options, _pre, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=make_media_info(video_codec="h264"))
    assert postopts[-2:] == ["-fps_mode", "passthrough"]

  @pytest.mark.parametrize(
    "user_postopts,expected",
    [
      (["-vsync", "0"], ["-fps_mode", "passthrough"]),
      (["-vsync", "1"], ["-fps_mode", "cfr"]),
      (["-vsync", "2"], ["-fps_mode", "vfr"]),
      (["-vsync", "-1"], ["-fps_mode", "auto"]),
      (["-vsync", "vfr"], ["-fps_mode", "vfr"]),
      # no-argument options before -vsync must not swallow it
      (["-psnr", "-vsync", "0"], ["-fps_mode", "passthrough"]),
      (["-seek_timestamp", "-vsync", "0"], ["-fps_mode", "passthrough"]),
      (["-fps_mode", "0"], ["-fps_mode", "passthrough"]),
      (["-fps_mode:v", "2"], ["-fps_mode:v", "vfr"]),
      (["-vsync", 1], ["-fps_mode", "cfr"]),
      # drop discarded timestamps; FFmpeg 9.1 has no equivalent, auto is the closest accepted mode.
      (["-vsync", "drop"], ["-fps_mode", "auto"]),
      (["-fps_mode", "drop"], ["-fps_mode", "auto"]),
      (["-fps_mode:v", "drop"], ["-fps_mode:v", "auto"]),
      (["-fps_mode", "bogus"], ["-fps_mode", "auto"]),
    ],
  )
  def test_legacy_vsync_and_numeric_fps_mode_are_rewritten(self, tmp_yaml, make_media_info, user_postopts, expected):
    mp = _gen_mp(tmp_yaml)
    mp.settings.postopts = list(user_postopts)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      _options, _pre, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=make_media_info(video_codec="h264"))
    assert postopts[-2:] == expected
    assert "-vsync" not in postopts
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args and "fps-mode-legacy" in c.args[0]]
    assert len(warnings) == 1
    assert "\n" not in warnings[0]
    # Only recognised mode names reach the log, never the operator's flag or operand text.
    assert "bogus" not in warnings[0]
    assert ":v" not in warnings[0]
    assert mp.settings.postopts == user_postopts

  @pytest.mark.parametrize("user_postopts", [["-fps_mode", "passthrough"], ["-fps_mode", "CFR"], ["-vsync"], ["-movflags", "+faststart"]])
  def test_named_fps_mode_and_unrelated_postopts_pass_through(self, tmp_yaml, make_media_info, user_postopts):
    mp = _gen_mp(tmp_yaml)
    mp.settings.postopts = list(user_postopts)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      _options, _pre, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=make_media_info(video_codec="h264"))
    assert postopts[-len(user_postopts) :] == user_postopts
    assert not [c for c in mp.log.warning.call_args_list if c.args and "fps-mode-legacy" in c.args[0]]

  def test_legacy_vsync_cfr_survives_the_max_fps_cap(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, video_max_fps=23.976)
    mp.settings.postopts = ["-vsync", "1"]
    info = make_media_info(video_codec="h264")
    info.video.fps = 29.97
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      _options, _pre, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert postopts[-2:] == ["-fps_mode", "cfr"]

  @pytest.mark.parametrize(
    "user_preopts,user_postopts,expected_tail",
    [
      (["-vsync", "0"], [], ["-fps_mode", "passthrough"]),
      (["-fflags", "+genpts", "-vsync", "drop"], ["-movflags", "+faststart"], ["-fps_mode", "auto", "-movflags", "+faststart"]),
      # The moved pair goes first, so an explicit postopts value is last and wins.
      (["-vsync", "2"], ["-fps_mode", "cfr"], ["-fps_mode", "vfr", "-fps_mode", "cfr"]),
      (["-fps_mode:v", "1"], [], ["-fps_mode:v", "cfr"]),
    ],
  )
  def test_legacy_fps_mode_in_preopts_moves_to_output_options(self, tmp_yaml, make_media_info, user_preopts, user_postopts, expected_tail):
    mp = _gen_mp(tmp_yaml)
    mp.settings.preopts = list(user_preopts)
    mp.settings.postopts = list(user_postopts)
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      _options, preopts, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=make_media_info(video_codec="h264"))
    assert not any(str(o).startswith(("-vsync", "-fps_mode")) for o in preopts)
    assert "-fflags" not in user_preopts or preopts[-2:] == ["-fflags", "+genpts"]
    assert postopts[-len(expected_tail) :] == expected_tail
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args and "fps-mode-legacy" in c.args[0]]
    assert any("Moving fps-mode options from preopts" in w for w in warnings)
    assert all("\n" not in w for w in warnings)
    assert mp.settings.preopts == user_preopts

  @pytest.mark.parametrize(
    "user_preopts,kept_preopts,moved",
    [
      # '-vsync' is the attachment FILENAME operand of -dump_attachment:t; nothing moves.
      (["-dump_attachment:t", "-vsync", "-copyts"], ["-dump_attachment:t", "-vsync", "-copyts"], []),
      # A genuine -vsync after a no-argument option still migrates; its -1 operand is not a flag.
      (["-copyts", "-vsync", "-1"], ["-copyts"], ["-fps_mode", "auto"]),
      (["-nostdin", "-vsync", "-1", "-re"], ["-nostdin", "-re"], ["-fps_mode", "auto"]),
      # The operand of a value-taking option is skipped even when it looks like -fps_mode.
      (["-metadata", "-fps_mode", "-vsync", "0"], ["-metadata", "-fps_mode"], ["-fps_mode", "passthrough"]),
    ],
  )
  def test_preopts_split_only_moves_flags_in_option_position(self, tmp_yaml, make_media_info, user_preopts, kept_preopts, moved):
    mp = _gen_mp(tmp_yaml)
    mp.settings.preopts = list(user_preopts)
    mp.settings.postopts = []
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      _options, preopts, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=make_media_info(video_codec="h264"))
    assert preopts[-len(kept_preopts) :] == kept_preopts
    if moved:
      assert postopts[-len(moved) :] == moved
    else:
      assert "-copyts" not in postopts
      assert not [c for c in mp.log.warning.call_args_list if c.args and "fps-mode-legacy" in c.args[0]]

  def test_preopts_migration_and_max_fps_warnings_carry_no_operator_text(self, tmp_yaml, make_media_info):
    selector = "-fps_mode:m:comment:line1\nline2"
    mp = _gen_mp(tmp_yaml, video_max_fps=23.976)
    mp.settings.preopts = ["-vsync", "0", selector, "vfr"]
    mp.settings.postopts = ["-fps_mode:v", "bogus\nINJECT"]
    info = make_media_info(video_codec="h264")
    info.video.fps = 29.97
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      _options, preopts, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert not any(str(t).startswith(("-vsync", "-fps_mode")) for t in preopts + postopts)
    warnings = [c.args[0] for c in mp.log.warning.call_args_list if c.args]
    assert any("[fps-mode-legacy]" in w for w in warnings)
    assert any("[video-max-fps]" in w for w in warnings)
    for w in warnings:
      assert "\n" not in w
      assert "comment" not in w and "line1" not in w and "INJECT" not in w and "bogus" not in w

  def test_preopts_vsync_moved_then_dropped_under_the_max_fps_cap(self, tmp_yaml, make_media_info):
    mp = _gen_mp(tmp_yaml, video_max_fps=23.976)
    mp.settings.preopts = ["-vsync", "0"]
    info = make_media_info(video_codec="h264")
    info.video.fps = 29.97
    with patch("resources.mediaprocessor.Converter.encoder", return_value=None), patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      _options, preopts, postopts, *_ = mp.generateOptions("/fake/input.mkv", info=info)
    assert "-vsync" not in preopts
    assert "-fps_mode" not in postopts and "-vsync" not in postopts

  def test_qsv_codec_emits_the_rate(self):
    from converter.avcodecs import H265QSVCodec

    argv = H265QSVCodec().parse_options({"codec": "h265qsv", "map": 0, "fps": 24000 / 1001})
    assert float(argv[argv.index("-r:v") + 1]) == pytest.approx(24000 / 1001)


class TestOMXAliasSkipsHardwareInput:
  """h264_omx is a libx264 alias (FFmpeg 9 removed OpenMAX); it must never get GPU-resident frames."""

  def _mp(self, tmp_yaml, codec):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.readsettings import ReadSettings

      settings = ReadSettings(tmp_yaml({"base": {"video": {"gpu": "nvenc", "codec": [codec]}, "converter": {"fallback-policy": "hw_only"}}}))
    conv = MagicMock()
    conv.ffmpeg.codecs = {
      "h264": {"encoders": ["libx264", "h264_nvenc"], "decoders": ["h264", "h264_cuvid"]},
      "hevc": {"encoders": ["libx265", "hevc_nvenc"], "decoders": ["hevc", "hevc_cuvid"]},
      "aac": {"encoders": ["aac"], "decoders": ["aac"]},
    }
    conv.ffmpeg.pix_fmts = {"yuv420p": 8}
    conv.ffmpeg.hwaccels = ["cuda"]
    conv.ffmpeg.hwaccel_decoder = lambda codec, fmt: codec + "_cuvid"
    mp = MediaProcessor.__new__(MediaProcessor)
    mp.settings = settings
    mp.converter = conv
    mp.log = MagicMock()
    mp.deletesubs = set()
    from resources.subtitles import SubtitleProcessor

    mp.subtitles = SubtitleProcessor(mp)
    return mp

  def _command(self, mp, info, tmp_path):
    from converter import Converter

    src = tmp_path / "input.mkv"
    src.write_bytes(b"x")
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", side_effect=lambda c: c):
      options, preopts, postopts, *_ = mp.generateOptions(str(src), info=info)
    with patch("converter.FFMpeg"):
      real = Converter()
    return options, preopts, real.parse_options(options)

  def test_h264_omx_with_gpu_profile_and_hw_only_is_all_software(self, tmp_yaml, make_media_info, tmp_path):
    mp = self._mp(tmp_yaml, "h264_omx")
    assert mp.settings.fallback_policy.value == "hw_only"
    options, preopts, argv = self._command(mp, make_media_info(video_codec="hevc"), tmp_path)
    assert options["video"]["codec"] == "h264_omx"
    assert not [o for o in preopts if str(o).startswith(("-hwaccel", "-init_hw_device", "-filter_hw_device"))]
    assert "-vcodec" not in preopts
    assert argv[argv.index("-vcodec") + 1] == "libx264"
    assert not any("cuda" in str(a) or "nvenc" in str(a) for a in argv)
    infos = [c.args[0] for c in mp.log.info.call_args_list if c.args]
    assert any("[omx-removed]" in m and "\n" not in m for m in infos)

  def test_nvenc_encoder_still_gets_cuda_input(self, tmp_yaml, make_media_info, tmp_path):
    mp = self._mp(tmp_yaml, "h264")
    options, preopts, _argv = self._command(mp, make_media_info(video_codec="hevc"), tmp_path)
    assert options["video"]["codec"] == "h264_nvenc"
    assert preopts[preopts.index("-hwaccel") + 1] == "cuda"


@pytest.mark.parametrize(
  "tokens,expected",
  [
    (["-dump_attachment:t", "-vsync", "-copyts"], []),
    (["-vsync", "-1"], [0]),
    (["-itsoffset", "-5", "-vsync", "1"], [2]),
    (["-an:0", "-fps_mode:v", "cfr"], [1]),
    (["-nostdin", "-vsync", "0"], [1]),
    (["-movflags", "+faststart", "-fps_mode", "passthrough", "-r:v", "24"], [2]),
    (["-vsync"], []),
  ],
)
def test_fps_mode_flag_indices_walks_option_positions(tokens, expected):
  from resources.mediaprocessor import _fps_mode_flag_indices

  assert _fps_mode_flag_indices(tokens) == expected
