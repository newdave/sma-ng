"""pad/crop must follow the scale; software filters must precede the hardware upload."""

import pytest

from converter.avcodecs import H264Codec, H264QSVCodec, H264VAAPICodec, NVEncH264Codec

ALL = [H264Codec, H264VAAPICodec, H264QSVCodec, NVEncH264Codec]


def _vf(codec, mode, src, dst=(1280, 720)):
  opts = codec.parse_options({"codec": codec.codec_name, "mode": mode, "src_width": src[0], "src_height": src[1], "width": dst[0], "height": dst[1]})
  return opts[opts.index("-vf") + 1].split(",")


@pytest.mark.parametrize("cls", ALL)
def test_pad_scales_before_padding(cls):
  vf = _vf(cls(), "pad", (1920, 800))
  assert vf[0] == "scale=1280:533"
  assert vf[1] == "pad=1280:720:0:93"


@pytest.mark.parametrize("cls", ALL)
def test_crop_scales_before_cropping(cls):
  vf = _vf(cls(), "crop", (640, 480))
  assert vf[0] == "scale=1280:960"
  assert vf[1] == "crop=1280:720:0:120"


def test_vaapi_software_filters_precede_hwupload():
  vf = _vf(H264VAAPICodec(), "pad", (1920, 800))
  assert vf.index("pad=1280:720:0:93") < vf.index("hwupload")


def test_qsv_software_filters_precede_scale_qsv():
  vf = _vf(H264QSVCodec(), "crop", (640, 480))
  assert vf.index("crop=1280:720:0:120") < next(i for i, x in enumerate(vf) if x.startswith("scale_qsv"))


def test_unknown_mode_falls_back_to_stretch():
  assert H264Codec()._aspect_corrections(1920, 1080, 800, 600, "bogus") == (800, 600, None)


def test_crop_geometry_that_does_not_fit_stretches_instead_of_raising():
  # int() truncation makes the scaled height equal the target: nothing to crop.
  assert H264Codec()._aspect_corrections(1999, 1000, 1000, 500, "crop") == (1000, 500, None)
