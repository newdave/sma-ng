"""Real ffmpeg/ffprobe checks for awkward file names, odd pad geometry and output names.

Skipped when ffmpeg or ffprobe is not installed.
"""

import shutil
import subprocess

import pytest

from converter.ffmpeg import FFMpeg

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg/ffprobe not installed")

NAMES = ["plain.mkv", "Show: Part 1.mkv", "-dash.mkv", "with space.mkv", "[brackets] (x).mkv", "concat:x.mkv", "http:y.mkv", "ünïcødé 日本.mkv"]


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
  path = tmp_path_factory.mktemp("clip") / "src.mkv"
  subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=1", "-pix_fmt", "yuv420p", "-c:v", "libx264", str(path)], check=True)
  return path


@pytest.fixture
def ff():
  return FFMpeg(ffmpeg_path=shutil.which("ffmpeg"), ffprobe_path=shutil.which("ffprobe"))


def _drain(gen):
  for _ in gen:
    pass


@pytest.mark.parametrize("name", NAMES)
def test_probe_and_copy_convert_awkward_names(ff, clip, tmp_path, name):
  src = tmp_path / name
  shutil.copy(clip, src)
  info = ff.probe(str(src), framedata=False)
  assert info is not None and info.video is not None
  out = tmp_path / ("out-" + name.replace(".mkv", ".mp4"))
  _drain(ff.convert(str(out), ["-i", str(src), "-map", "0:v:0", "-c", "copy"]))
  assert out.exists() and out.stat().st_size > 0
  assert ff.probe(str(out), framedata=False).video.codec == "h264"


def test_odd_pad_target_encodes(ff, clip, tmp_path):
  from converter.avcodecs import H264Codec

  opts = H264Codec().parse_options({"codec": "h264", "mode": "pad", "src_width": 320, "src_height": 180, "width": 203, "height": 150})
  out = tmp_path / "odd.mp4"
  _drain(ff.convert(str(out), ["-i", str(clip), "-map", "0:v:0"] + opts))
  info = ff.probe(str(out), framedata=False)
  assert info.video.video_width % 2 == 0 and info.video.video_height % 2 == 0


def test_probe_chapters_counts_real_chapters(ff, clip, tmp_path):
  meta = tmp_path / "chapters.txt"
  meta.write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=500\ntitle=One\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=500\nEND=1000\ntitle=Two\n")
  out = tmp_path / "chaptered.mkv"
  subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(clip), "-i", str(meta), "-map_metadata", "1", "-map_chapters", "1", "-c", "copy", str(out)], check=True)
  assert ff.probe(str(out), framedata=False, chapters=True).chapters == 2


def test_probe_chapters_defaults_to_none(ff, clip):
  assert ff.probe(str(clip), framedata=False).chapters is None
