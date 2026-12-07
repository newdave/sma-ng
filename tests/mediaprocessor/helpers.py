"""Shared helpers for the mediaprocessor test modules."""

from unittest.mock import MagicMock, patch


def _make_mp():
  """Shared helper: build a MediaProcessor with mocked converter and settings."""
  with patch("resources.mediaprocessor.Converter"):
    with patch("resources.readsettings.ReadSettings._validate_binaries"):
      from resources.mediaprocessor import MediaProcessor
      from resources.subtitles import SubtitleProcessor

      mp = MediaProcessor.__new__(MediaProcessor)
      mp.settings = MagicMock()
      mp.log = MagicMock()
      mp.converter = MagicMock()
      mp.subtitles = SubtitleProcessor(mp)
      return mp


def _build_mp_with_real_settings(tmp_yaml_factory):
  """Build a MediaProcessor with real ReadSettings and a mocked Converter."""
  with patch("resources.readsettings.ReadSettings._validate_binaries"):
    from resources.mediaprocessor import MediaProcessor
    from resources.readsettings import ReadSettings
    from resources.subtitles import SubtitleProcessor

    settings = ReadSettings(tmp_yaml_factory())

  mock_converter = MagicMock()
  mock_converter.ffmpeg.codecs = {
    "h264": {"encoders": ["libx264"], "decoders": []},
    "hevc": {"encoders": ["libx265"], "decoders": []},
    "aac": {"encoders": ["aac"], "decoders": []},
    "mov_text": {"encoders": ["mov_text"], "decoders": []},
  }
  mock_converter.ffmpeg.pix_fmts = {"yuv420p": 8, "yuv420p10le": 10}
  mock_converter.ffmpeg.hwaccels = []
  mock_converter.codec_name_to_ffmpeg_codec_name.side_effect = lambda c: c
  mock_converter.ffmpeg.hwaccel_decoder = MagicMock(return_value=None)

  mp = MediaProcessor.__new__(MediaProcessor)
  mp.settings = settings
  mp.converter = mock_converter
  mp.log = MagicMock()
  mp.deletesubs = set()
  mp.subtitles = SubtitleProcessor(mp)
  return mp
