"""pad/crop must follow the scale; software filters must precede the hardware upload."""

import pytest

from converter.avcodecs import H264Codec, H264QSVCodec, H264VAAPICodec, NVEncH264Codec

ALL = [H264Codec, H264VAAPICodec, H264QSVCodec, NVEncH264Codec]


def _vf(codec, mode, src, dst=(1280, 720)):
  opts = codec.parse_options({"codec": codec.codec_name, "mode": mode, "src_width": src[0], "src_height": src[1], "width": dst[0], "height": dst[1]})
  return opts[opts.index("-vf") + 1].split(",")


SOFTWARE_GEOMETRY = [H264Codec, H264VAAPICodec]
HW_FRAMES = [H264QSVCodec, NVEncH264Codec]


@pytest.mark.parametrize("cls", SOFTWARE_GEOMETRY)
def test_pad_scales_before_padding(cls):
  vf = _vf(cls(), "pad", (1920, 800))
  assert vf[0] == "scale=1280:532"
  assert vf[1] == "pad=1280:720:0:94"


@pytest.mark.parametrize("cls", SOFTWARE_GEOMETRY)
def test_crop_scales_before_cropping(cls):
  vf = _vf(cls(), "crop", (640, 480))
  assert vf[0] == "scale=1280:960"
  assert vf[1] == "crop=1280:720:0:120"


def test_vaapi_software_filters_precede_hwupload():
  vf = _vf(H264VAAPICodec(), "pad", (1920, 800))
  assert vf.index("pad=1280:720:0:94") < vf.index("hwupload")


@pytest.mark.parametrize("cls", HW_FRAMES)
@pytest.mark.parametrize("mode", ["pad", "crop"])
@pytest.mark.parametrize("extra", [{}, {"decode_device": "qsv0", "device": "qsv0"}])
def test_hw_frame_codecs_stretch_instead_of_software_geometry(cls, mode, extra):
  """QSV/NVENC chains run on GPU surfaces; software pad/crop would break them."""
  codec = cls()
  opts = codec.parse_options({"codec": codec.codec_name, "mode": mode, "src_width": 1920, "src_height": 800, "width": 1280, "height": 720, **extra})
  vf = opts[opts.index("-vf") + 1]
  assert "pad=" not in vf and "crop=" not in vf
  assert vf.split(",")[-1].startswith(("scale_qsv", "scale_cuda"))


@pytest.mark.parametrize("mode", ["pad", "crop"])
def test_odd_target_dims_are_rounded_to_even(mode):
  vf = _vf(H264Codec(), mode, (320, 180), (203, 150))
  chain = ",".join(vf)
  for token in chain.replace(":", ",").replace("=", ",").split(","):
    if token.isdigit():
      assert int(token) % 2 == 0, chain


def test_unknown_mode_falls_back_to_stretch():
  assert H264Codec()._aspect_corrections(1920, 1080, 800, 600, "bogus") == (800, 600, None)


def test_crop_geometry_that_does_not_fit_stretches_instead_of_raising():
  # int() truncation makes the scaled height equal the target: nothing to crop.
  assert H264Codec()._aspect_corrections(1999, 1000, 1000, 500, "crop") == (1000, 500, None)
