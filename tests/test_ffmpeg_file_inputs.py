"""SMANG-118: -nostdin and file: inputs for ffmpeg/ffprobe."""

import os
import stat

import pytest

from converter.ffmpeg import FFMpeg, file_url
from resources.media_repair import RepairPlan, build_opts


def _ffmpeg(tmp_path):
  for name in ("ffmpeg", "ffprobe"):
    f = tmp_path / name
    f.write_text("#!/bin/sh\nexit 0\n")
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
  return FFMpeg(ffmpeg_path=str(tmp_path / "ffmpeg"), ffprobe_path=str(tmp_path / "ffprobe"))


@pytest.mark.parametrize("name", ["Movie: Part 1.mkv", "-dash.mkv", "concat:a.mkv"])
def test_generate_commands_wraps_awkward_names(tmp_path, name):
  ff = _ffmpeg(tmp_path)
  src = tmp_path / name
  src.write_bytes(b"x")
  cmds = ff.generateCommands(str(tmp_path / "out.mp4"), ["-i", str(src), "-c", "copy"])
  assert cmds[:2] == [str(tmp_path / "ffmpeg"), "-nostdin"]
  assert cmds[cmds.index("-i") + 1] == "file:" + str(src)


def test_relative_dash_name_becomes_absolute(tmp_path, monkeypatch):
  monkeypatch.chdir(tmp_path)
  assert file_url("-x.mkv") == "file:" + str(tmp_path / "-x.mkv")


def test_file_url_is_idempotent():
  assert file_url("file:/a/b.mkv") == "file:/a/b.mkv"


def test_convert_accepts_file_prefixed_input(tmp_path):
  ff = _ffmpeg(tmp_path)
  src = tmp_path / "a:b.mkv"
  src.write_bytes(b"x")
  gen = ff.convert(str(tmp_path / "o.mp4"), ["-i", file_url(src)])
  assert next(gen)[0] == 0  # existence check passed on the stripped path


def test_probe_passes_file_url(tmp_path):
  ff = _ffmpeg(tmp_path)
  src = tmp_path / "-weird:name.mkv"
  src.write_bytes(b"x")
  seen = []
  ff._get_stdout = lambda cmds, **kw: seen.append(cmds) or ""
  ff.probe(str(src), framedata=False)
  assert seen[0][-1] == "file:" + os.path.abspath(str(src))


def test_repair_opts_go_through_file_url(tmp_path):
  ff = _ffmpeg(tmp_path)
  src = tmp_path / "-r:x.mp4"
  src.write_bytes(b"x")
  plan = RepairPlan(path=str(src)) if "path" in RepairPlan.__dataclass_fields__ else None
  assert plan is not None
  cmds = ff.generateCommands(str(tmp_path / "o.mp4"), build_opts(plan, str(src)))
  assert cmds[cmds.index("-i") + 1] == "file:" + str(src)


@pytest.mark.parametrize("name", ["concat:x.mp4", "http:y.mp4", "-lead.mp4"])
def test_output_path_is_file_url(tmp_path, name):
  ff = _ffmpeg(tmp_path)
  src = tmp_path / "in.mkv"
  src.write_bytes(b"x")
  cmds = ff.generateCommands(str(tmp_path / name), ["-i", str(src)])
  assert cmds[-2:] == ["-y", "file:" + str(tmp_path / name)]


def test_null_sink_output_unchanged(tmp_path):
  ff = _ffmpeg(tmp_path)
  assert ff.generateCommands(None, ["-i", "/x"])[-3:] == ["-f", "null", "-"]
