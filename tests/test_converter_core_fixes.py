"""SMANG-72/73: converter option indexes, .tag naming, stream repr with None fields."""

from unittest.mock import patch

import pytest

from converter import Converter
from converter.ffmpeg import MediaStreamInfo


def _converter():
  with patch("os.path.exists", return_value=True):
    return Converter(ffmpeg_path="/usr/bin/ffmpeg", ffprobe_path="/usr/bin/ffprobe")


def test_duplicate_audio_streams_get_distinct_indexes(tmp_path):
  src = tmp_path / "a.mkv"
  src.write_bytes(b"x")
  stream = {"codec": "aac", "map": 1, "channels": 2}
  opts = _converter().parse_options({"format": "mp4", "source": [str(src)], "audio": [dict(stream), dict(stream)]})
  assert "-c:a:0" in opts
  assert "-c:a:1" in opts


def test_duplicate_source_paths_get_distinct_indexes(tmp_path):
  src = tmp_path / "a.mkv"
  src.write_bytes(b"x")
  opts = _converter().parse_options(
    {
      "format": "mp4",
      "source": [str(src), str(src)],
      "audio": [{"codec": "aac", "map": 1}],
      "subtitle": [{"codec": "mov_text", "map": 0, "source": 1, "encoding": "cp1252"}],
    }
  )
  # The subtitle belongs to source 1, so -sub_charenc sits before the second -i only.
  charenc = opts.index("-sub_charenc")
  first_i = opts.index("-i")
  assert first_i < charenc < opts.index("-i", first_i + 1)


def test_unknown_format_logs_and_does_not_raise(tmp_path, caplog):
  src = tmp_path / "a.mkv"
  src.write_bytes(b"x")
  with caplog.at_level("WARNING"):
    opts = _converter().parse_options({"format": "nope", "source": [str(src)], "audio": [{"codec": "aac", "map": 1}]})
  assert "-f" not in opts
  assert "Unknown output format" in caplog.text


def test_format_lookup_does_not_swallow_keyboard_interrupt(tmp_path):
  src = tmp_path / "a.mkv"
  src.write_bytes(b"x")
  c = _converter()
  with patch.dict(c.formats, {"boom": lambda: (_ for _ in ()).throw(KeyboardInterrupt())}):
    with pytest.raises(KeyboardInterrupt):
      c.parse_options({"format": "boom", "source": [str(src)], "audio": [{"codec": "aac", "map": 1}]})


def test_tag_collision_names_built_from_base(tmp_path):
  c = _converter()
  f = tmp_path / "movie.mp4"
  f.write_bytes(b"d")
  (tmp_path / "movie.mp4.tag").write_bytes(b"x")
  (tmp_path / "movie.mp4.tag.2").write_bytes(b"x")
  renames = []

  def fake_rename(a, b):
    renames.append((a, b))
    raise RuntimeError("stop")

  with patch("os.rename", side_effect=fake_rename):
    with pytest.raises(RuntimeError):
      list(c.tag(str(f)))
  assert renames[0][1] == str(tmp_path / "movie.mp4.tag.3")


def test_parse_options_without_format_key(tmp_path):
  src = tmp_path / "a.mkv"
  src.write_bytes(b"x")
  opts = _converter().parse_options({"source": [str(src)], "video": {"codec": "copy"}})
  assert "-f" not in opts
  assert "-i" in opts


def test_stream_repr_with_none_fields():
  for kind in ("audio", "video", "subtitle"):
    s = MediaStreamInfo()
    s.type = kind
    s.codec = "x"
    assert "MediaStreamInfo(" in repr(s)
  s = MediaStreamInfo()
  s.type = "video"
  s.bitrate = None
  assert "width=None" in repr(s)
