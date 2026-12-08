"""Tests for MediaProcessor hardware acceleration: setAcceleration, QSV and VAAPI preopt rewriting."""

from unittest.mock import MagicMock, patch

from tests.mediaprocessor.helpers import _make_mp


class TestSetAcceleration:
  def _make_mp_with_hwaccel(self, hwaccels_available, settings_hwaccels, pix_fmts=None, codecs=None, hwdevices=None, hwoutputfmt=None, hwaccel_decoders=None):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.converter.ffmpeg.hwaccels = hwaccels_available
    mp.converter.ffmpeg.pix_fmts = pix_fmts or {"yuv420p": 8}
    mp.converter.ffmpeg.codecs = codecs or {"h264": {"decoders": [], "encoders": []}}
    mp.settings.hwaccels = settings_hwaccels
    mp.settings.hwdevices = hwdevices or {}
    mp.settings.hwoutputfmt = hwoutputfmt or {}
    mp.settings.hwaccel_decoders = hwaccel_decoders or []
    # MagicMock auto-creates attrs as child Mocks (truthy), so the QSV
    # `-extra_hw_frames` override path needs an explicit 0 to mean "auto".
    mp.settings.extra_hw_frames = 0
    return mp

  def test_no_hwaccel_match_returns_empty_opts(self):
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["cuda"],
      settings_hwaccels=["videotoolbox"],
    )
    opts, device = mp.setAcceleration("h264", "yuv420p")
    assert opts == []
    assert device is None

  def test_matching_hwaccel_adds_flag(self):
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["cuda", "videotoolbox"],
      settings_hwaccels=["videotoolbox"],
    )
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_videotoolbox")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert "-hwaccel" in opts
    assert "videotoolbox" in opts

  def test_unknown_codec_keeps_hwaccel_preopts(self):
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["cuda"],
      settings_hwaccels=["cuda"],
      hwaccel_decoders=["foo_cuvid"],
    )
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="foo_cuvid")
    opts, _ = mp.setAcceleration("foo", "yuv420p")
    assert opts[:2] == ["-hwaccel", "cuda"]
    assert "-vcodec" not in opts

  def test_mpeg2video_selects_mpeg2_cuvid_via_synonym(self):
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["cuda"],
      settings_hwaccels=["cuda"],
      hwoutputfmt={"cuda": "nv12"},
      codecs={"mpeg2video": {"decoders": ["mpeg2video", "mpeg2_cuvid"], "encoders": []}},
      hwaccel_decoders=["mpeg2_cuvid"],
    )
    # force the fallback loop (no hwaccel_decoder pairing match)
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="nomatch")
    with patch("resources.mediaprocessor.Converter.decoder") as dec:
      dec.return_value.supportsBitDepth.return_value = True
      opts, _ = mp.setAcceleration("mpeg2video", "yuv420p")
    assert opts[opts.index("-vcodec") + 1] == "mpeg2_cuvid"

  def test_hwdevice_appended_when_configured(self):
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["vaapi"],
      settings_hwaccels=["vaapi"],
      hwdevices={"vaapi": "/dev/dri/renderD128"},
    )
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_vaapi")
    opts, device = mp.setAcceleration("h264", "yuv420p")
    assert device == "/dev/dri/renderD128"
    assert "-init_hw_device" in opts

  def test_empty_hwaccels_settings_returns_empty(self):
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["cuda"],
      settings_hwaccels=[],
    )
    opts, device = mp.setAcceleration("h264", "yuv420p")
    assert opts == []
    assert device is None

  def test_qsv_extra_hw_frames_default_pool_when_no_look_ahead(self):
    """Without look-ahead, the input-scope `-extra_hw_frames` keeps its
    historical default of 20 frames."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 0
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert "-extra_hw_frames" in opts
    assert opts[opts.index("-extra_hw_frames") + 1] == "20"

  def test_qsv_extra_hw_frames_grows_with_look_ahead_depth(self):
    """With look_ahead_depth=40 the input-scope pool becomes 44 (=depth+4),
    matching what the old encoder-scope `-extra_hw_frames` computed."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 40
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    # Single -extra_hw_frames flag at input scope, value = depth + 4.
    assert opts.count("-extra_hw_frames") == 1
    assert opts[opts.index("-extra_hw_frames") + 1] == "44"

  def test_qsv_extra_hw_frames_uses_max_of_video_and_hdr_depth(self):
    """When base.video and base.hdr both configure a look-ahead, the pool
    sizes for whichever is larger so neither pipeline starves."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 8
    mp.settings.hdr = {"look_ahead_depth": 40}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "44"

  def test_qsv_extra_hw_frames_floor_at_20(self):
    """A small look_ahead_depth (e.g. 4) should not shrink the pool below
    the historical default of 20."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 4
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "20"

  def test_qsv_extra_hw_frames_capped_at_100(self):
    """ffmpeg rejects QSV `extra_hw_frames` above 100 (device-init failure),
    so SMA must clamp to that ceiling regardless of look_ahead_depth."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 200
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "100"

  def test_qsv_extra_hw_frames_yaml_override_used_when_positive(self):
    """`base.converter.extra-hw-frames: N` overrides the auto-derived pool."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 0
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.settings.extra_hw_frames = 64
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "64"

  def test_qsv_extra_hw_frames_yaml_override_capped_at_100(self):
    """Operator-supplied override is still bounded by ffmpeg's 100 ceiling."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 40
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.settings.extra_hw_frames = 250
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "100"

  def test_qsv_extra_hw_frames_zero_override_falls_back_to_auto(self):
    """`extra-hw-frames: 0` (the schema default) means auto — derive from
    look_ahead_depth, NOT a literal 0 (which would disable the pool)."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 40
    mp.settings.hdr = {"look_ahead_depth": 0}
    mp.settings.extra_hw_frames = 0
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "44"

  def test_qsv_extra_hw_frames_hdr_override_used(self):
    """`base.hdr.extra-hw-frames` (or the matching profile overlay) is
    consulted alongside `base.video.extra-hw-frames`; the larger of the
    two wins so neither path starves the QSV pool."""
    mp = self._make_mp_with_hwaccel(
      hwaccels_available=["qsv"],
      settings_hwaccels=["qsv"],
    )
    mp.settings.look_ahead_depth = 0
    mp.settings.extra_hw_frames = 0
    mp.settings.hdr = {"look_ahead_depth": 0, "extra_hw_frames": 72}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value="h264_qsv")
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert opts[opts.index("-extra_hw_frames") + 1] == "72"


class TestStripHwDecoderFromPreopts:
  """`_strip_hw_decoder_from_preopts` removes the input-side hardware
  decoder so the conversion can be retried with software decode when
  the GPU's QSV decoder fails to init at runtime (e.g. av1_qsv on
  pre-Arc Intel iGPUs that list the decoder but can't actually use it)."""

  def test_returns_none_for_empty(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(None) is None
    assert f([]) is None

  def test_returns_none_when_no_decoder(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(["-hwaccel", "qsv", "-extra_hw_frames", "40"]) is None

  def test_strips_vcodec_pair(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    result = f(["-extra_hw_frames", "40", "-vcodec", "av1_qsv", "-hwaccel", "qsv"])
    assert result == ["-extra_hw_frames", "40", "-hwaccel", "qsv"]

  def test_strips_c_v_pair(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(["-c:v", "av1_qsv", "-i", "x"]) == ["-i", "x"]

  def test_only_strips_first_occurrence(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(["-vcodec", "av1_qsv", "-vcodec", "h264_qsv"]) == ["-vcodec", "h264_qsv"]


class TestStripQsvInputPipelineFromPreopts:
  """`_strip_qsv_input_pipeline_from_preopts` removes the QSV input
  pipeline (-hwaccel, -hwaccel_output_format, -extra_hw_frames,
  -init_hw_device, etc.) for the second-tier full-software fallback."""

  def test_returns_none_for_empty(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(None) is None
    assert f([]) is None

  def test_returns_none_when_no_pipeline(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(["-fix_sub_duration"]) is None

  def test_strips_full_qsv_pipeline(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    preopts = [
      "-init_hw_device",
      "qsv=hw,child_device=/dev/dri/renderD128",
      "-hwaccel",
      "qsv",
      "-hwaccel_output_format",
      "qsv",
      "-extra_hw_frames",
      "40",
      "-fix_sub_duration",
      "-vcodec",
      "hevc_qsv",
    ]
    assert f(preopts) == ["-fix_sub_duration"]

  def test_strips_partial_pipeline(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(["-hwaccel", "qsv", "-fix_sub_duration"]) == ["-fix_sub_duration"]

  def test_does_not_mutate_input(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    original = ["-hwaccel", "qsv", "-fix_sub_duration"]
    f(original)
    assert original == ["-hwaccel", "qsv", "-fix_sub_duration"]

  def test_strips_qsv_device_global(self):
    """`-qsv_device` must be stripped on the software fallback. ffmpeg
    parses globals before opening any input, so a stale
    `-qsv_device /dev/dri/renderD128` makes the SW fallback abort with
    'Error parsing global options: Input/output error' whenever the
    render device init itself is failing on the host."""
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    preopts = [
      "-qsv_device",
      "/dev/dri/renderD128",
      "-extra_hw_frames",
      "40",
      "-hwaccel",
      "qsv",
      "-hwaccel_output_format",
      "qsv",
      "-vcodec",
      "h264_qsv",
      "-fix_sub_duration",
    ]
    assert f(preopts) == ["-fix_sub_duration"]

  def test_strips_qsv_device_alone(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(["-qsv_device", "/dev/dri/renderD128", "-fix_sub_duration"]) == ["-fix_sub_duration"]


class TestQsvVppPassthroughInjection:
  """`_build_preopts_postopts` injects a `vpp_qsv` passthrough filter when
  the QSV full-GPU pipeline (`-hwaccel_output_format qsv`) is active and no
  explicit `-vf` is configured. Without it FFmpeg 8.x inserts auto_scale
  between decoder and `hevc_qsv` encoder and filter negotiation fails."""

  def _mp(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.settings.hwdevices = {}
    mp.settings.preopts = []
    mp.settings.postopts = []
    return mp

  def _info(self):
    info = MagicMock()
    info.video.codec = "hevc"
    info.video.pix_fmt = "yuv420p10le"
    info.video.framedata = {}
    return info

  def test_injects_vpp_qsv_when_full_gpu_qsv_and_no_filter(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    preopts, _ = mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], self._info(), {}, {}, options, [])
    # Source is 10-bit by default in _info(); passthrough must pin output format.
    assert options["video"]["filter"] == "vpp_qsv=format=p010le"
    assert "-hwaccel_output_format" in preopts

  def test_misaligned_height_is_never_stretched(self):
    # Regression (hybrid-aspect outputs): a 1920x872 source used to be
    # scaled to 1920x880 "for encoder alignment" — but vpp_qsv w/h SCALES
    # (doesn't pad), so the picture shipped vertically stretched. QSV
    # encoders accept any even dims (the driver handles surface alignment
    # via conformance cropping), so only the format pin is emitted.
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = 1920
    info.video.video_height = 872
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p"}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    assert options["video"]["filter"] == "vpp_qsv=format=nv12"

  def test_10bit_1080p_is_never_stretched(self):
    # Regression (hybrid-aspect outputs): 1920x1080 10-bit used to be
    # stretched to 1920x1088 by the former mod-32 alignment pre-scale.
    # Dimensions must pass through untouched.
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.video_width = 1920
    info.video.video_height = 1080
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "p010le"}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    assert options["video"]["filter"] == "vpp_qsv=format=p010le"

  def test_8bit_source_dims_pass_through(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = 1920
    info.video.video_height = 1088
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p"}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    # No resize requested — only the format pin is needed.
    assert options["video"]["filter"] == "vpp_qsv=format=nv12"

  def test_operator_downscale_folds_into_single_vpp_qsv(self):
    # Regression (auditor finding on job 22893): width/height on the
    # stream used to leave the codec free to append its own scale_qsv
    # after the injected vpp_qsv — two chained QSV VPP sessions abort
    # graph init on ffmpeg 8.x/iHD. The downscale must ride the single
    # vpp_qsv and the stream keys must be consumed.
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = 3840
    info.video.video_height = 2160
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p", "width": 1920, "height": None}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    # 1920 -> height derived from the source aspect ratio = 1080, exactly.
    # No mod-16 flooring: that used to ship 1920x1072, a vertically
    # stretched ("hybrid" aspect) picture.
    assert options["video"]["filter"] == "vpp_qsv=w=1920:h=1080:format=nv12"
    assert "width" not in options["video"] and "height" not in options["video"]

  def test_operator_height_only_target_folds(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = 3840
    info.video.video_height = 2160
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p", "width": None, "height": 1080}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    # Width derived from aspect (1920); the explicit 1080 target is kept
    # as-is (even already) so the aspect ratio is preserved.
    assert options["video"]["filter"] == "vpp_qsv=w=1920:h=1080:format=nv12"
    assert "width" not in options["video"] and "height" not in options["video"]

  def test_odd_width_target_floors_to_even_and_rederives_height(self):
    # An odd max-width floors to even (a cap is never rounded up) and the
    # height is re-derived from the source aspect AFTER the floor so the
    # output stays aspect-exact: 1279 -> 1278, 1278 * 2160/3840 = 718.875
    # -> even-rounded 718.
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = 3840
    info.video.video_height = 2160
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p", "width": 1279, "height": None}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    assert options["video"]["filter"] == "vpp_qsv=w=1278:h=718:format=nv12"
    assert "width" not in options["video"] and "height" not in options["video"]

  def test_unresolvable_single_target_keeps_stream_keys(self):
    # Source dims unprobeable + single-dimension target: the fold can't
    # derive the missing dimension, so width must STAY on the stream for
    # the codec's expression-based scale path instead of being silently
    # dropped (output would ship at source resolution).
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p"
    info.video.video_width = None
    info.video.video_height = None
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p", "width": 1280, "height": None}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    assert options["video"]["filter"] == "vpp_qsv=format=nv12"
    assert options["video"]["width"] == 1280

  def test_aligned_dims_uses_plain_vpp_qsv(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.video_width = 1920
    info.video.video_height = 1088
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    # Source is 10-bit in _info() — format pinned to p010le.
    assert options["video"]["filter"] == "vpp_qsv=format=p010le"

  def test_10bit_to_8bit_pipeline_pins_nv12_to_prevent_pink_frames(self):
    # Regression: SDR coerce downgrades 10-bit source to 8-bit output but
    # vpp_qsv was being emitted without an explicit format token. The
    # encoder then received a P010 surface while expecting NV12, producing
    # pink/magenta-tinted output frames. Always pin format=nv12.
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    info = self._info()
    info.video.pix_fmt = "yuv420p10le"
    info.video.video_width = 1920
    info.video.video_height = 1080
    options = {"format": "mp4", "audio": [], "video": {"filter": None, "pix_fmt": "yuv420p"}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], info, {}, {}, options, [])
    assert "format=nv12" in options["video"]["filter"]

  def test_does_not_overwrite_existing_filter(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    options = {"format": "mp4", "audio": [], "video": {"filter": "scale=1280:720"}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], self._info(), {}, {}, options, [])
    assert options["video"]["filter"] == "scale=1280:720"

  def test_skipped_when_hwaccel_output_format_is_nv12(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "qsv", "-hwaccel_output_format", "nv12"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    mp._build_preopts_postopts("hevc_qsv", ["hevc_qsv"], self._info(), {}, {}, options, [])
    assert not options["video"]["filter"]

  def test_skipped_when_encoder_is_not_qsv(self):
    mp = self._mp()
    mp.setAcceleration = MagicMock(return_value=(["-hwaccel", "vaapi", "-hwaccel_output_format", "vaapi"], "/dev/dri/renderD128"))
    mp.isDolbyVision = MagicMock(return_value=False)
    options = {"format": "mp4", "audio": [], "video": {"filter": None}}
    mp._build_preopts_postopts("hevc_vaapi", ["hevc_vaapi"], self._info(), {}, {}, options, [])
    assert not options["video"]["filter"]


class TestSwapQsvCodecToSw:
  """`_swap_hw_codec_to_sw` swaps QSV encoders in the options dict to
  their software counterparts for the second-tier full-software fallback."""

  def test_returns_none_for_no_video(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    assert f({}) is None
    assert f({"video": None}) is None
    assert f({"video": {}}) is None

  def test_returns_none_for_non_qsv_codec(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "h265"}}
    assert f(options) is None
    assert options["video"]["codec"] == "h265"

  def test_swaps_hevc_qsv_to_h265(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "hevc_qsv", "qsv_pix_fmt": "p010le"}}
    assert f(options) == "hevc_qsv"
    assert options["video"]["codec"] == "h265"
    assert "qsv_pix_fmt" not in options["video"]

  def test_swaps_h264qsv_to_h264(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "h264qsv"}}
    assert f(options) == "h264qsv"
    assert options["video"]["codec"] == "h264"

  def test_swaps_av1qsv_to_svtav1(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": "av1qsv"}}
    assert f(options) == "av1qsv"
    assert options["video"]["codec"] == "svtav1"

  def test_swaps_first_entry_in_codec_list(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    options = {"video": {"codec": ["hevc_qsv", "h265"]}}
    assert f(options) == "hevc_qsv"
    assert options["video"]["codec"] == ["h265", "h265"]


# ---------------------------------------------------------------------------
# _strip_qsv_decode_keep_encoder() / _rewrite_qsv_filter_for_sw_decode()
# ---------------------------------------------------------------------------


class TestStripQsvDecodeKeepEncoder:
  """`_strip_qsv_decode_keep_encoder` drops the QSV decode pipeline but keeps
  the encoder's `-qsv_device`, enabling software-decode + hardware-encode."""

  def test_strips_hwaccel_keeps_qsv_device(self):
    from resources.mediaprocessor import _strip_qsv_decode_keep_encoder as f

    pre = ["-qsv_device", "/dev/dri/renderD128", "-extra_hw_frames", "48", "-hwaccel", "qsv", "-hwaccel_output_format", "qsv"]
    assert f(pre) == ["-qsv_device", "/dev/dri/renderD128"]

  def test_strips_input_decoder_vcodec(self):
    from resources.mediaprocessor import _strip_qsv_decode_keep_encoder as f

    pre = ["-qsv_device", "/dev/dri/renderD128", "-hwaccel", "qsv", "-vcodec", "hevc_qsv"]
    assert f(pre) == ["-qsv_device", "/dev/dri/renderD128"]

  def test_returns_none_when_nothing_to_strip(self):
    from resources.mediaprocessor import _strip_qsv_decode_keep_encoder as f

    assert f(["-qsv_device", "/dev/dri/renderD128"]) is None
    assert f([]) is None
    assert f(None) is None


class TestRewriteQsvFilterForSwDecode:
  """`_rewrite_qsv_filter_for_sw_decode` turns the GPU `vpp_qsv` filter into a
  system-memory `scale`/`format` chain the QSV encoder can auto-upload."""

  def test_vpp_qsv_with_alignment_becomes_scale_format(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "filter": "vpp_qsv=w=608:h=464:format=nv12"}}
    f(o)
    assert o["video"]["filter"] == "scale=608:464,format=nv12"

  def test_vpp_qsv_format_only_becomes_format(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "filter": "vpp_qsv=format=nv12"}}
    f(o)
    assert o["video"]["filter"] == "format=nv12"

  def test_hwmap_bridge_is_dropped(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "filter": "hwmap=derive_device=vaapi,vpp_qsv=format=nv12"}}
    f(o)
    assert o["video"]["filter"] == "format=nv12"

  def test_scale_qsv_segment_is_absorbed(self):
    # scale_qsv has the same system-memory problem as vpp_qsv and must be
    # harvested, not passed through into the software chain.
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "filter": "scale_qsv=w=1280:h=720:format=p010le"}}
    f(o)
    assert o["video"]["filter"] == "scale=1280:720,format=p010le"

  def test_scale_vaapi_segment_is_absorbed(self):
    # The hw_alt tier's rewritten chain (hwmap + scale_vaapi) must collapse
    # to a pure software chain when the rescue runs off hw_alt options.
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_vaapi", "filter": "hwmap=derive_device=vaapi,scale_vaapi=w=3840:h=2080:format=p010le"}}
    f(o)
    assert o["video"]["filter"] == "scale=3840:2080,format=p010le"

  def test_absent_filter_gets_format_nv12(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv"}}
    f(o)
    assert o["video"]["filter"] == "format=nv12"

  def test_unrelated_filter_segments_preserved(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "filter": "vpp_qsv=format=nv12,subtitles=subs.srt"}}
    f(o)
    assert o["video"]["filter"] == "format=nv12,subtitles=subs.srt"

  def test_pix_fmt_and_dims_popped_to_block_scale_qsv(self):
    """`pix_fmt`/`width`/`height` must be stripped — the QSV codec turns them
    back into a hardware `scale_qsv` filter that has no device in the
    software-decode pipeline."""
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "pix_fmt": "yuv420p", "width": 1920, "height": 1080, "filter": "vpp_qsv=format=nv12"}}
    f(o)
    v = o["video"]
    assert "pix_fmt" not in v and "width" not in v and "height" not in v

  def test_10bit_pix_fmt_default_format_preserved(self):
    """With no filter format token, the surface format is derived from the
    encoder pix_fmt so a 10-bit source isn't silently downconverted to nv12."""
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "pix_fmt": "yuv420p10le"}}
    f(o)
    assert o["video"]["filter"] == "format=p010le"

  def test_explicit_width_becomes_software_scale(self):
    """Encoder-side width/height scaling (no vpp_qsv) is translated to a
    software `scale` so the configured resize is preserved on the CPU."""
    from resources.mediaprocessor import _rewrite_qsv_filter_for_sw_decode as f

    o = {"video": {"codec": "hevc_qsv", "width": 1280, "height": 720, "pix_fmt": "yuv420p"}}
    f(o)
    assert o["video"]["filter"] == "scale=1280:720,format=nv12"


# ---------------------------------------------------------------------------
# _init_hw_device_opts() static method
# ---------------------------------------------------------------------------


class TestInitHwDeviceOpts:
  def test_qsv_uses_qsv_device_flag(self):
    from resources.mediaprocessor import MediaProcessor

    opts = MediaProcessor._init_hw_device_opts("qsv", "sma", "/dev/dri/renderD128")
    assert opts == ["-qsv_device", "/dev/dri/renderD128"]

  def test_non_qsv_uses_init_hw_device(self):
    from resources.mediaprocessor import MediaProcessor

    opts = MediaProcessor._init_hw_device_opts("vaapi", "sma", "/dev/dri/renderD128")
    assert "-init_hw_device" in opts
    assert "vaapi=sma:/dev/dri/renderD128" in opts


# ---------------------------------------------------------------------------
# setAcceleration() - hwaccel with output format
# ---------------------------------------------------------------------------


class TestSetAccelerationExtended:
  def test_qsv_device_uses_qsv_flag(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.converter.ffmpeg.hwaccels = ["qsv"]
    mp.converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mp.converter.ffmpeg.codecs = {"h264": {"decoders": [], "encoders": []}}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value=None)
    mp.settings.hwaccels = ["qsv"]
    mp.settings.hwdevices = {"qsv": "/dev/dri/renderD128"}
    mp.settings.hwoutputfmt = {}
    mp.settings.hwaccel_decoders = []
    opts, device = mp.setAcceleration("h264", "yuv420p")
    assert "-qsv_device" in opts
    assert "/dev/dri/renderD128" in opts
    assert device == "/dev/dri/renderD128"

  def test_hwaccel_output_format_added(self):
    mp = _make_mp()
    mp.converter = MagicMock()
    mp.converter.ffmpeg.hwaccels = ["videotoolbox"]
    mp.converter.ffmpeg.pix_fmts = {"yuv420p": 8}
    mp.converter.ffmpeg.codecs = {"h264": {"decoders": [], "encoders": []}}
    mp.converter.ffmpeg.hwaccel_decoder = MagicMock(return_value=None)
    mp.settings.hwaccels = ["videotoolbox"]
    mp.settings.hwdevices = {}
    mp.settings.hwoutputfmt = {"videotoolbox": "videotoolbox_vld"}
    mp.settings.hwaccel_decoders = []
    opts, _ = mp.setAcceleration("h264", "yuv420p")
    assert "-hwaccel_output_format" in opts
    assert "videotoolbox_vld" in opts


# ---------------------------------------------------------------------------
# _warn_unsupported_encoders() - warning branches
# ---------------------------------------------------------------------------


class TestWarnUnsupportedEncoders:
  def _make_mp(self):
    mp = _make_mp()
    return mp

  def test_undefined_codec_logs_warning(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    mp.converter.codec_name_to_ffmpeg_codec_name.return_value = None
    stream_options = [{"codec": "unknown_codec_xyz"}]
    mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_called()

  def test_unsupported_by_ffmpeg_logs_warning(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    mp.converter.codec_name_to_ffmpeg_codec_name.return_value = "libnvenc_h264"
    with patch("resources.mediaprocessor.Converter.codec_name_to_ffprobe_codec_name", return_value="h264"):
      stream_options = [{"codec": "h264_nvenc"}]
      mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_called()

  def test_copy_codec_skipped(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    stream_options = [{"codec": "copy"}]
    mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_not_called()

  def test_no_codec_key_skipped(self):
    mp = self._make_mp()
    codecs = {"h264": {"encoders": ["libx264"]}}
    stream_options = [{}]  # no 'codec' key
    mp._warn_unsupported_encoders(codecs, stream_options)
    mp.log.warning.assert_not_called()


# ---------------------------------------------------------------------------
# QSV → VAAPI swap-helper micro-tests (Task 3 of qsv-vaapi-fallback PRP).
# ---------------------------------------------------------------------------


class TestStripQsvOnlyFlags:
  def test_strips_qsv_only_flag_and_value(self):
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("-extbrc 1 -global_quality 23 -preset slow") == "-preset slow"

  def test_strips_qsv_tuned_low_power_and_async_depth(self):
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("-low_power 1 -async_depth 4 -extbrc 1 -preset slow") == "-preset slow"

  def test_flag_followed_by_flag_keeps_second(self):
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("-extbrc -preset slow") == "-preset slow"
    assert f("-preset slow -extbrc") == "-preset slow"

  def test_preserves_non_qsv_flags(self):
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("-rc_mode VBR -qp 22 -b:v 4000k") == "-rc_mode VBR -qp 22 -b:v 4000k"

  def test_empty_returns_empty(self):
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("") == ""
    assert f(None) == ""

  def test_strips_all_known_qsv_only_flags(self):
    from resources.mediaprocessor import _QSV_ONLY_CODEC_FLAGS, _strip_qsv_only_flags

    parts = []
    for flag in _QSV_ONLY_CODEC_FLAGS:
      parts.extend([flag, "1"])
    parts.extend(["-preset", "slow"])
    assert _strip_qsv_only_flags(" ".join(parts)) == "-preset slow"

  def test_strips_rdo(self):
    # Behaviour change (SMANG-32): the hw_alt strip list had drifted from
    # converter.avcodecs and kept `-rdo`. The VAAPI codec's hw_forbidden_flags
    # already filtered it (with a WARNING), so ffmpeg never saw it; stripping it
    # here is defence in depth and avoids that warning.
    from resources.mediaprocessor import _strip_qsv_only_flags as f

    assert f("-rdo 1 -preset slow") == "-preset slow"

  def test_strip_list_is_the_shared_qsv_set_plus_global_quality(self):
    # -global_quality is valid on av1_vaapi, so it is not in the shared
    # QSV-only set; the hw_alt swap strips it because it re-maps quality itself.
    from converter.avcodecs import QSV_ONLY_HW_FLAGS
    from resources.mediaprocessor import _QSV_ONLY_CODEC_FLAGS

    assert QSV_ONLY_HW_FLAGS == _QSV_ONLY_CODEC_FLAGS - {"-global_quality", "-low_power", "-async_depth"}
    assert "-global_quality" in _QSV_ONLY_CODEC_FLAGS
    assert "-global_quality" not in QSV_ONLY_HW_FLAGS


class TestSwapQsvCodecToVaapi:
  def test_swap_without_vaapi_config_drops_qsv_low_power_and_async_depth(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "params": "-low_power 1 -async_depth 4 -extbrc 1"}}
    f(opts, {})
    assert not opts["video"]["params"]

  def test_swap_vaapi_overlay_sets_single_low_power(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "params": "-low_power 1 -async_depth 4 -extbrc 1"}}
    f(opts, {"codec_parameters": "-low_power 0 -async_depth 2"})
    assert opts["video"]["params"] == "-low_power 0 -async_depth 2"
    assert opts["video"]["params"].count("-low_power") == 1

  def test_basic_codec_swap(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv"}}
    original = f(opts, {})
    assert original == "hevc_qsv"
    assert opts["video"]["codec"] == "hevc_vaapi"

  def test_list_variant_head_replacement(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": ["hevc_qsv", "libx265"]}}
    original = f(opts, {})
    assert original == "hevc_qsv"
    assert opts["video"]["codec"] == ["hevc_vaapi", "libx265"]

  def test_unknown_codec_returns_none(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "libx264"}}
    assert f(opts, {}) is None
    assert opts["video"]["codec"] == "libx264"

  def test_no_video_block_returns_none(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    assert f({}, {}) is None
    assert f({"video": {}}, {}) is None
    assert f({"video": "not a dict"}, {}) is None

  def test_strips_qsv_only_flags_from_params(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "params": "-extbrc 1 -preset slow"}}
    f(opts, {})
    assert "-extbrc" not in opts["video"]["params"]
    assert "-preset slow" in opts["video"]["params"]

  def test_pops_qsv_pix_fmt(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "qsv_pix_fmt": "nv12"}}
    f(opts, {})
    assert "qsv_pix_fmt" not in opts["video"]

  def test_global_quality_maps_to_rc_mode_cqp(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "global_quality": 23}}
    f(opts, {})
    assert "global_quality" not in opts["video"]
    assert "-rc_mode CQP" in opts["video"]["params"]
    assert "-qp 23" in opts["video"]["params"]

  def test_global_quality_maps_when_bitrate_is_none(self):
    # generateOptions always sets video["bitrate"]; None (ICQ / unknown source
    # bitrate) must still map the operator's global-quality onto CQP.
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "global_quality": 21, "bitrate": None}}
    f(opts, {})
    assert "-rc_mode CQP -qp 21" in opts["video"]["params"]

  def test_av1_global_quality_maps_to_cqp_global_quality(self):
    # av1_vaapi has no -qp option: the swap hands global-quality to the
    # encoder, which emits -rc_mode CQP -global_quality <qindex>.
    from converter.avcodecs import AV1VAAPICodec
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "av1qsv", "global_quality": 23, "bitrate": None}}
    f(opts, {})
    assert "-qp" not in (opts["video"].get("params") or "")
    args = AV1VAAPICodec().parse_options(dict(opts["video"], codec="av1vaapi"))
    assert "-qp" not in args
    assert args.count("-rc_mode") == 1 and args[args.index("-rc_mode") + 1] == "CQP"
    assert args.count("-global_quality") == 1 and args[args.index("-global_quality") + 1] == "115"

  def test_global_quality_skipped_when_bitrate_set(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "global_quality": 23, "bitrate": 4000}}
    f(opts, {})
    params = opts["video"].get("params") or ""
    assert "-rc_mode CQP" not in params

  def test_overlay_codec_parameters_appended(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "params": "-preset slow"}}
    f(opts, {"codec_parameters": "-rc_mode VBR -compression_level 4"})
    assert "-preset slow" in opts["video"]["params"]
    assert "-rc_mode VBR -compression_level 4" in opts["video"]["params"]

  def test_overlay_scalar_fields_applied_when_set(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv"}}
    f(opts, {"preset": "p4", "b_frames": 4, "ref_frames": 3, "look_ahead_depth": 20})
    assert opts["video"]["preset"] == "p4"
    assert opts["video"]["b_frames"] == 4
    assert opts["video"]["ref_frames"] == 3
    assert opts["video"]["look_ahead_depth"] == 20

  def test_overlay_sentinel_fields_skipped(self):
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv", "preset": "slow", "b_frames": 8}}
    f(opts, {"preset": "", "b_frames": -1, "ref_frames": -1, "look_ahead_depth": 0})
    # Sentinel overlay values must NOT overwrite parent values.
    assert opts["video"]["preset"] == "slow"
    assert opts["video"]["b_frames"] == 8

  def test_points_encoder_at_preinited_vaapi_device(self):
    # Regression: the hw_alt preopts already init the VAAPI device (name
    # vaapi0). The swapped encoder must reference that device via
    # `-filter_hw_device vaapi0`, NOT re-init it — a second
    # `-init_hw_device vaapi=vaapi0:...` makes ffmpeg abort with
    # "named device already exists".
    from resources.mediaprocessor import _VAAPI_HWMAP_DEVICE_NAME
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv"}}
    f(opts, {})
    assert opts["video"]["device"] == _VAAPI_HWMAP_DEVICE_NAME

  def test_swapped_encoder_does_not_duplicate_init_hw_device(self):
    # End-to-end guard at the codec layer: rendering the swapped VAAPI codec
    # options must emit `-filter_hw_device vaapi0` and no `-init_hw_device`,
    # so the combined command carries exactly one device init (from preopts).
    from converter.avcodecs import H265VAAPICodec
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as f

    opts = {"video": {"codec": "hevc_qsv"}}
    f(opts, {})
    rendered = H265VAAPICodec().parse_options({"codec": "h265vaapi", "device": opts["video"]["device"]})
    assert "-init_hw_device" not in rendered
    assert "-filter_hw_device" in rendered
    assert rendered[rendered.index("-filter_hw_device") + 1] == "vaapi0"


class TestRewriteQsvPreoptsForVaapi:
  def test_appends_vaapi_device_init(self):
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as f

    preopts = ["-hwaccel", "qsv", "-qsv_device", "/dev/dri/renderD128", "-vcodec", "hevc_qsv", "-i", "in.mkv"]
    out = f(preopts)
    assert "-init_hw_device" in out
    idx = out.index("-init_hw_device")
    assert out[idx + 1] == "vaapi=vaapi0:/dev/dri/renderD128"
    # Must NOT emit -filter_hw_device: the swapped encoder owns that single
    # global slot (see test_combined_command_has_single_filter_hw_device).
    assert "-filter_hw_device" not in out
    # Preserves all original QSV decode flags.
    assert "-hwaccel" in out and "qsv" in out
    assert "-qsv_device" in out
    assert "-vcodec" in out and "hevc_qsv" in out

  def test_uses_qsv_device_value(self):
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as f

    out = f(["-qsv_device", "/dev/dri/renderD129"])
    idx = out.index("-init_hw_device")
    assert out[idx + 1] == "vaapi=vaapi0:/dev/dri/renderD129"

  def test_default_device_when_no_qsv_device(self):
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as f

    out = f(["-hwaccel", "qsv"])
    idx = out.index("-init_hw_device")
    assert out[idx + 1] == "vaapi=vaapi0:/dev/dri/renderD128"

  def test_idempotent(self):
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as f

    once = f(["-qsv_device", "/dev/dri/renderD128"])
    twice = f(once)
    assert once == twice

  def test_empty_preopts_returns_passthrough(self):
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as f

    assert f(None) is None
    assert f([]) == []

  def test_combined_command_has_single_filter_hw_device(self):
    # Regression: `-filter_hw_device` is a single global slot; ffmpeg aborts
    # with "Only one filter device can be used" if it appears twice. The
    # preopts must NOT emit it (the swapped encoder owns it via device=vaapi0),
    # so the combined preopts + encoder command carries exactly one.
    from converter.avcodecs import H265VAAPICodec
    from resources.mediaprocessor import _rewrite_qsv_preopts_for_vaapi_encode as rewrite
    from resources.mediaprocessor import _swap_qsv_codec_to_vaapi as swap

    preopts = rewrite(["-hwaccel", "qsv", "-qsv_device", "/dev/dri/renderD128", "-vcodec", "hevc_qsv"])
    opts = {"video": {"codec": "hevc_qsv"}}
    swap(opts, {})
    encoder = H265VAAPICodec().parse_options({"codec": "h265vaapi", "device": opts["video"]["device"]})
    combined = list(preopts) + list(encoder)
    assert combined.count("-filter_hw_device") == 1
    assert combined.count("-init_hw_device") == 1


class TestRewriteQsvFilterForVaapiEncode:
  """hw_alt hybrid tier filter rewrite: QSV segments are translated to
  scale_vaapi AFTER the hwmap bridge — a QSV filter downstream of the
  bridge receives VAAPI frames and aborts graph init (job 22893)."""

  def test_translates_qsv_scale_to_scale_vaapi_after_bridge(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "scale_qsv=w=1920:h=1080"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=1920:h=1080"

  def test_translates_vpp_qsv_alignment_and_format_pin(self):
    # The exact job-22893 shape: 4K HDR alignment pad + p010le pin.
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "vpp_qsv=w=3840:h=2080:format=p010le", "pix_fmt": "yuv420p10le"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=3840:h=2080:format=p010le"
    assert "vpp_qsv" not in opts["video"]["filter"]
    # pix_fmt is consumed so the VAAPI codec can't re-emit an upload chain.
    assert "pix_fmt" not in opts["video"]

  def test_pix_fmt_folds_into_format_when_no_pin(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"pix_fmt": "yuv420p10le"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=format=p010le"

  def test_creates_filter_when_absent(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi"

  def test_non_qsv_segments_pass_through(self):
    # Non-QSV segments are preserved verbatim (software filters downstream
    # of the bridge will still fail on hardware frames — this documents
    # placement, not graph validity; the ladder falls through as before).
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "vpp_qsv=format=nv12,hflip"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=format=nv12,hflip"

  def test_operator_downscale_folds_into_scale_vaapi(self):
    # width/height on the stream (video.max-width projection) must land in
    # the scale_vaapi target: the VAAPI codec's own scale path is
    # suppressed by the hwmap bridge, so leaving them on the stream would
    # silently ship the output at source resolution.
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "vpp_qsv=w=3840:h=2080:format=p010le", "width": 1920, "height": 1040}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=1920:h=1040:format=p010le"
    assert "width" not in opts["video"] and "height" not in opts["video"]

  def test_operator_width_only_downscale_preserves_aspect(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"width": 1920, "pix_fmt": "yuv420p"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=1920:h=trunc(ow/a/2)*2:format=nv12"

  def test_operator_height_only_downscale_preserves_aspect(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"height": 1080, "pix_fmt": "yuv420p"}}
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=trunc((oh*a)/2)*2:h=1080:format=nv12"

  def test_idempotent(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "scale_qsv=w=1920:h=1080"}}
    f(opts)
    f(opts)
    assert opts["video"]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=1920:h=1080"

  def test_preexisting_hwmap_bridge_leaves_stream_keys_alone(self):
    # When the chain already carries the bridge, nothing may be consumed:
    # popping pix_fmt without folding it anywhere would lose the pin.
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    opts = {"video": {"filter": "hwmap=derive_device=vaapi", "pix_fmt": "yuv420p10le", "width": 1920}}
    f(opts)
    assert opts["video"]["pix_fmt"] == "yuv420p10le"
    assert opts["video"]["width"] == 1920

  def test_no_video_block_noop(self):
    from resources.mediaprocessor import _rewrite_qsv_filter_for_vaapi_encode as f

    f({})  # should not raise
    f({"video": "not a dict"})
