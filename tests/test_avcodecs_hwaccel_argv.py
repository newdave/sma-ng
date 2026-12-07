"""Argv-level tests for hardware-acceleration option generation in converter/avcodecs.py."""

import pytest

from converter import avcodecs
from converter.avcodecs import (
  H264QSVCodec,
  H264VAAPICodec,
  H265QSVCodec,
  H265VAAPICodec,
  NVEncAV1Codec,
  NVEncH264Codec,
  NVEncH265Codec,
)


def _vf(opts):
  assert opts.count("-vf") == 1, opts
  return opts[opts.index("-vf") + 1]


class TestVAAPISurfaceFormat:
  def test_h265_10bit_uses_p010le(self):
    opts = H265VAAPICodec().parse_options({"codec": "h265vaapi", "pix_fmt": "yuv420p10le"})
    assert _vf(opts) == "format=p010le|vaapi,hwupload,scale_vaapi=format=p010le"
    assert "-pix_fmt" not in opts

  def test_h265_8bit_uses_nv12(self):
    opts = H265VAAPICodec().parse_options({"codec": "h265vaapi", "pix_fmt": "yuv420p"})
    assert _vf(opts) == "format=nv12|vaapi,hwupload,scale_vaapi=format=nv12"

  def test_h264_10bit_with_scale(self):
    opts = H264VAAPICodec().parse_options({"codec": "h264vaapi", "pix_fmt": "yuv420p10le", "width": 1280})
    assert _vf(opts) == "format=p010le|vaapi,hwupload,scale_vaapi=w=1280:h=trunc(ow/a/2)*2:format=p010le"

  def test_no_pix_fmt_defaults_nv12(self):
    opts = H265VAAPICodec().parse_options({"codec": "h265vaapi"})
    assert _vf(opts) == "format=nv12|vaapi,hwupload"


class TestNVEncH264:
  def test_scale_and_pix_fmt_single_filter(self):
    opts = NVEncH264Codec().parse_options({"codec": "h264_nvenc", "pix_fmt": "yuv420p", "width": 1280, "height": 720})
    assert "-pix_fmt" not in opts
    assert _vf(opts) == "scale_cuda=w=1280:h=720:format=yuv420p"

  def test_pix_fmt_only(self):
    opts = NVEncH264Codec().parse_options({"codec": "h264_nvenc", "pix_fmt": "yuv420p"})
    assert "-pix_fmt" not in opts
    assert _vf(opts) == "scale_cuda=format=yuv420p"

  def test_matches_h265_behaviour(self):
    src = {"codec": "CODEC", "pix_fmt": "yuv420p", "width": 1280, "height": 720}
    assert _vf(NVEncH264Codec().parse_options({**src, "codec": "h264_nvenc"})) == _vf(NVEncH265Codec().parse_options({**src, "codec": "h265_nvenc"}))


class TestNVEncScaleCuda10Bit:
  @pytest.mark.parametrize("cls", [NVEncH264Codec, NVEncH265Codec])
  def test_10bit_pix_fmt_folds_into_scale_cuda_as_p010le(self, cls):
    # FFmpeg 9.1 NVENC takes P010 for 10-bit 4:2:0, not planar yuv420p10le.
    opts = cls().parse_options({"codec": cls.codec_name, "pix_fmt": "yuv420p10le", "width": 1280})
    assert _vf(opts) == "scale_cuda=w=1280:h=trunc(ow/a/2)*2:format=p010le"
    assert "yuv420p10le" not in " ".join(opts)
    assert "scale_npp" not in " ".join(opts)
    assert "-pix_fmt" not in opts

  @pytest.mark.parametrize("cls", [NVEncH264Codec, NVEncH265Codec])
  def test_10bit_pix_fmt_only_emits_p010le_surface(self, cls):
    opts = cls().parse_options({"codec": cls.codec_name, "pix_fmt": "yuv420p10le"})
    assert _vf(opts) == "scale_cuda=format=p010le"

  def test_8bit_yuv420p_unchanged(self):
    # NVENC accepts planar yuv420p directly, so 8-bit stays as configured.
    opts = NVEncH265Codec().parse_options({"codec": "h265_nvenc", "pix_fmt": "yuv420p"})
    assert _vf(opts) == "scale_cuda=format=yuv420p"


class TestNVEncPresetCompatibility:
  @pytest.mark.parametrize("cls", [NVEncH264Codec, NVEncH265Codec])
  @pytest.mark.parametrize(
    "preset,expected_preset,expected_tune",
    [
      ("default", "p4", None),
      ("0", "p4", None),
      ("hp", "p1", None),
      ("4", "p1", None),
      ("hq", "p7", None),
      ("5", "p7", None),
      ("bd", "p5", None),
      ("6", "p5", None),
      ("ll", "p4", "ll"),
      ("7", "p4", "ll"),
      ("llhq", "p7", "ll"),
      ("8", "p7", "ll"),
      ("llhp", "p1", "ll"),
      ("9", "p1", "ll"),
      ("lossless", "p4", "lossless"),
      ("10", "p4", "lossless"),
      ("losslesshp", "p1", "lossless"),
      ("11", "p1", "lossless"),
      # FFmpeg 9 removed slow/medium/fast: they map to p7/p4/p1; 12-18 are p1-p7.
      ("1", "p7", None),
      ("2", "p4", None),
      ("3", "p1", None),
      ("slow", "p7", None),
      ("medium", "p4", None),
      ("fast", "p1", None),
      ("12", "p1", None),
      ("18", "p7", None),
      ("p5", "p5", None),
      # Unknown names are repaired to p4 instead of reaching FFmpeg 9.
      ("bogus", "p4", None),
    ],
  )
  def test_legacy_preset_name_and_number_keep_ffmpeg8_mapping(self, cls, preset, expected_preset, expected_tune):
    opts = cls().parse_options({"codec": cls.codec_name, "preset": preset})

    assert opts[opts.index("-preset") + 1] == expected_preset
    if expected_tune is None:
      assert "-tune" not in opts
    else:
      assert opts[opts.index("-tune") + 1] == expected_tune

  @pytest.mark.parametrize("tune", ["lossless", "4"])
  def test_lossless_tune_takes_precedence_over_low_latency_preset(self, tune):
    opts = NVEncH265Codec().parse_options({"codec": "h265_nvenc", "preset": "llhq", "tune": tune})
    assert opts[opts.index("-preset") + 1] == "p7"
    assert opts[opts.index("-tune") + 1] == tune

  @pytest.mark.parametrize("preset", ["hp", "4"])
  def test_explicit_tune_survives_legacy_preset_without_tune(self, preset):
    opts = NVEncH264Codec().parse_options({"codec": "h264_nvenc", "preset": preset, "tune": "ull"})

    assert opts[opts.index("-preset") + 1] == "p1"
    assert opts[opts.index("-tune") + 1] == "ull"


@pytest.mark.parametrize(
  "preset,expected_preset,expected_tune",
  [(13, "p2", None), (9, "p1", "ll")],
)
def test_nvenc_av1_legacy_numeric_preset_mapping(preset, expected_preset, expected_tune):
  opts = NVEncAV1Codec().parse_options({"codec": "av1nvenc", "preset": preset})

  assert opts[opts.index("-preset") + 1] == expected_preset
  if expected_tune is None:
    assert "-tune" not in opts
  else:
    assert opts[opts.index("-tune") + 1] == expected_tune


@pytest.mark.parametrize("preset,tune,expected_preset,expected_tune", [("hq", None, "p7", None), ("p5", None, "p5", None), ("p5", "ll", "p5", "ll"), ("llhq", None, "p7", "ll")])
def test_nvenc_av1_string_preset_and_tune_survive(preset, tune, expected_preset, expected_tune):
  src = {"codec": "av1nvenc", "preset": preset}
  if tune:
    src["tune"] = tune
  opts = NVEncAV1Codec().parse_options(src)

  assert opts[opts.index("-preset") + 1] == expected_preset
  if expected_tune is None:
    assert "-tune" not in opts
  else:
    assert opts[opts.index("-tune") + 1] == expected_tune


def test_svtav1_keeps_integer_preset():
  from converter.avcodecs import SVTAV1Codec

  opts = SVTAV1Codec().parse_options({"codec": "svtav1", "preset": 6})
  assert opts[opts.index("-preset") + 1] == "6"


class TestScaleCudaNeedsCudaFrames:
  def _cmd(self, preopts):
    from converter.ffmpeg import FFMpeg

    class M:
      ffmpeg_path = "ffmpeg"
      minstrict = FFMpeg.minstrict
      generateCommands = FFMpeg.generateCommands

    opts = NVEncH264Codec().parse_options({"codec": "h264_nvenc", "pix_fmt": "yuv420p"})
    return M().generateCommands("out.mp4", ["-i", "in.mkv", *opts], preopts=preopts)

  def test_software_decode_uploads_frames_first(self):
    cmd = self._cmd(["-hwaccel", "cuda"])
    assert cmd[cmd.index("-vf") + 1] == "hwupload_cuda,scale_cuda=format=yuv420p"

  def test_no_hwaccel_uploads_frames_first(self):
    cmd = self._cmd([])
    assert cmd[cmd.index("-vf") + 1].startswith("hwupload_cuda,scale_cuda")

  def test_cuda_frames_left_untouched(self):
    cmd = self._cmd(["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"])
    assert cmd[cmd.index("-vf") + 1] == "scale_cuda=format=yuv420p"


class TestQSVSingleScaleFilter:
  @pytest.mark.parametrize("cls", [H264QSVCodec, H265QSVCodec])
  def test_width_and_10bit_fold_into_one_filter(self, cls):
    opts = cls().parse_options({"codec": cls.codec_name, "pix_fmt": "yuv420p10le", "width": 1280})
    vf = _vf(opts)
    assert vf == "scale_qsv=w=1280:h=trunc(ow/a/2)*2:format=p010le"
    assert vf.count("scale_qsv") == 1
    assert "-pix_fmt" not in opts

  @pytest.mark.parametrize("cls", [H264QSVCodec, H265QSVCodec])
  def test_width_height_8bit(self, cls):
    opts = cls().parse_options({"codec": cls.codec_name, "pix_fmt": "yuv420p", "width": 1280, "height": 720})
    assert _vf(opts) == "scale_qsv=w=1280:h=720:format=nv12"

  @pytest.mark.parametrize("cls", [H264QSVCodec, H265QSVCodec])
  def test_format_only(self, cls):
    opts = cls().parse_options({"codec": cls.codec_name, "pix_fmt": "yuv420p10le"})
    assert _vf(opts) == "scale_qsv=format=p010le"


class TestVAAPIDefaultRenderNode:
  def test_prefers_renderd128_when_present(self, monkeypatch):
    monkeypatch.setattr(avcodecs.os.path, "exists", lambda p: True)
    monkeypatch.setattr(avcodecs.glob, "glob", lambda p: ["/dev/dri/renderD129"])
    assert avcodecs._default_vaapi_render_node() == "/dev/dri/renderD128"

  def test_first_existing_node_when_128_missing(self, monkeypatch):
    monkeypatch.setattr(avcodecs.os.path, "exists", lambda p: False)
    monkeypatch.setattr(avcodecs.glob, "glob", lambda p: ["/dev/dri/renderD130", "/dev/dri/renderD129"])
    assert avcodecs._default_vaapi_render_node() == "/dev/dri/renderD129"

  def test_falls_back_to_128_when_none(self, monkeypatch):
    monkeypatch.setattr(avcodecs.os.path, "exists", lambda p: False)
    monkeypatch.setattr(avcodecs.glob, "glob", lambda p: [])
    assert avcodecs._default_vaapi_render_node() == "/dev/dri/renderD128"

  def test_fallback_node_in_argv(self, monkeypatch):
    monkeypatch.setattr(avcodecs, "_default_vaapi_render_node", lambda: "/dev/dri/renderD129")
    opts = H265VAAPICodec().parse_options({"codec": "h265vaapi"})
    assert "vaapi=vaapi0:/dev/dri/renderD129" in opts

  def test_configured_device_wins(self):
    opts = H265VAAPICodec().parse_options({"codec": "h265vaapi", "device": "sma"})
    assert "-init_hw_device" not in opts
    assert opts[opts.index("-filter_hw_device") + 1] == "sma"
