"""Tests for MediaProcessor._attempt_ladder fallback tiers.

Builds a minimal MediaProcessor via ``__new__`` so we don't need a real
config; injects a ``run_fn`` stub that raises FFMpegConvertError on the
chosen tiers and asserts which tier the ladder lands on for each
fallback-policy setting.
"""

import json
import os
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from converter import FFMpegConvertError
from resources.config_schema import FallbackPolicy
from resources.mediaprocessor import MediaProcessor


def _make_mp(policy):
  """Build a MediaProcessor bare enough for _attempt_ladder."""
  mp = MediaProcessor.__new__(MediaProcessor)
  mp.settings = MagicMock()
  mp.settings.fallback_policy = policy
  mp.log = MagicMock()
  # The ladder calls removeFile on outputfile if it exists; stub it.
  mp.removeFile = MagicMock()
  return mp


def _err(msg="boom", output="unknown decoder error"):
  return FFMpegConvertError(msg, "ffmpeg", output)


class TestAttemptLadderTier1Success:
  def test_hw_success_only_records_one_tier(self):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    calls = []

    def run_fn(preopts, _options=None):
      calls.append(list(preopts))
      return None

    preopts = ["-vcodec", "hevc_qsv", "-hwaccel", "qsv"]
    options = {"video": {"codec": "h265qsv"}}
    mp._attempt_ladder(preopts, options, None, run_fn)
    # Exactly one run, with the original preopts.
    assert len(calls) == 1
    assert calls[0] == preopts
    # Original options dict unchanged.
    assert options["video"]["codec"] == "h265qsv"


class TestAttemptLadderTier2SoftwareDecode:
  def test_hw_fails_sw_decode_succeeds(self):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    attempts = []

    def run_fn(preopts, options=None):
      attempts.append((list(preopts), options))
      # tier 1 fails; tier 2 (hw_alt) gets a deep-copied options whose
      # codec was rewritten to hevc_vaapi — fail that one too so we land
      # at tier 3 (sw_decode).
      vcodec = (options or {}).get("video", {}).get("codec")
      if vcodec == "hevc_vaapi":
        raise _err("hw_alt fail")
      if len(attempts) == 1:
        raise _err("hw fail")
      return None

    preopts = ["-vcodec", "hevc_qsv", "-hwaccel", "qsv", "-i", "in.mkv"]
    options = {"video": {"codec": "h265qsv"}}
    mp._attempt_ladder(preopts, options, None, run_fn)
    # tier 1 (hw) + tier 2 (hw_alt) + tier 3 (sw_decode succeeds).
    assert len(attempts) == 3
    sw_preopts = attempts[2][0]
    # sw_decode tier strips -vcodec hevc_qsv pair from preopts.
    assert "-vcodec" not in sw_preopts
    assert "hevc_qsv" not in sw_preopts
    # -hwaccel should still be present (only sw decode, hw encode kept).
    assert "-hwaccel" in sw_preopts
    # Outer options codec must NOT have been swapped (hw_alt deep-copied).
    assert options["video"]["codec"] == "h265qsv"

  def test_hw_only_policy_does_not_descend(self):
    mp = _make_mp(FallbackPolicy.HW_ONLY)

    def run_fn(_preopts, _options=None):
      raise _err("hw fail")

    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder(["-vcodec", "hevc_qsv"], {"video": {"codec": "h265qsv"}}, None, run_fn)

  def test_sw_decode_fails_with_no_vcodec_preopts_raises_first_err(self):
    """If there's no `-vcodec` in preopts to strip, tier 3 (sw_decode) can't be
    constructed and the most recent error should be re-raised."""
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)

    def run_fn(_preopts, _options=None):
      raise _err("fail with no vcodec present")

    # No -vcodec/-c:v in preopts -> _strip_hw_decoder_from_preopts returns None
    # codec is a non-QSV one so hw_alt is also skipped.
    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder(["-hwaccel", "qsv"], {"video": {"codec": "libx264"}}, None, run_fn)


class TestAttemptLadderTier3FullSoftware:
  def test_full_sw_success(self):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    attempts = []

    def run_fn(preopts, options=None):
      attempts.append((list(preopts), (options or {}).get("video", {}).get("codec")))
      # Fail all but the last tier (full_sw).
      if len(attempts) < 4:
        raise _err("tier %d fail" % len(attempts))
      return None

    preopts = [
      "-vcodec",
      "hevc_qsv",
      "-hwaccel",
      "qsv",
      "-hwaccel_output_format",
      "qsv",
      "-i",
      "in.mkv",
    ]
    options = {"video": {"codec": "h265qsv"}}
    mp._attempt_ladder(preopts, options, None, run_fn)
    # hw, hw_alt, sw_decode, full_sw
    assert len(attempts) == 4
    # Final tier strips QSV pipeline flags entirely.
    final_preopts = attempts[-1][0]
    for flag in ("-vcodec", "-hwaccel", "-hwaccel_output_format"):
      assert flag not in final_preopts
    # And swaps the encoder to software on the outer options.
    assert options["video"]["codec"] == "h265"

  def test_sw_decode_only_policy_stops_after_sw_decode(self):
    mp = _make_mp(FallbackPolicy.SW_DECODE_ONLY)
    attempts = []

    def run_fn(preopts, options=None):
      attempts.append(list(preopts))
      raise _err("tier %d fail" % len(attempts))

    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder(
        ["-vcodec", "hevc_qsv", "-hwaccel", "qsv"],
        {"video": {"codec": "h265qsv"}},
        None,
        run_fn,
      )
    # hw, hw_alt, sw_decode — no full_sw under SW_DECODE_ONLY.
    assert len(attempts) == 3

  def test_full_sw_unmappable_codec_raises_sw_decode_err(self):
    """If options['video']['codec'] isn't a known QSV codec the swap
    fails and the most recent error should be re-raised."""
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)

    def run_fn(_preopts, _options=None):
      raise _err("fail")

    preopts = ["-vcodec", "hevc_qsv", "-hwaccel", "qsv"]
    # Encoder is some non-QSV name -> _swap_hw_codec_to_sw and
    # _swap_qsv_codec_to_vaapi both return None.
    options = {"video": {"codec": "libx264"}}
    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder(preopts, options, None, run_fn)
    # Codec not rewritten.
    assert options["video"]["codec"] == "libx264"


class TestStripHelpers:
  def test_strip_hw_decoder_handles_c_v_alias(self):
    from resources.mediaprocessor import _strip_hw_decoder_from_preopts as f

    assert f(["-c:v", "h264_qsv", "-i", "x"]) == ["-i", "x"]

  def test_strip_qsv_input_pipeline_returns_none_when_nothing_stripped(self):
    from resources.mediaprocessor import _strip_qsv_input_pipeline_from_preopts as f

    assert f(["-i", "x"]) is None
    assert f([]) is None
    assert f(None) is None

  def test_swap_qsv_codec_list_variant(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    opts = {"video": {"codec": ["hevc_qsv", "libx265"]}}
    original = f(opts)
    assert original == "hevc_qsv"
    # Only first entry rewritten; rest of the fallback chain preserved.
    assert opts["video"]["codec"] == ["h265", "libx265"]

  def test_swap_qsv_codec_no_video_block(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    assert f({}) is None
    assert f({"video": {}}) is None
    assert f({"video": "not a dict"}) is None

  def test_swap_qsv_codec_unknown_codec(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    opts = {"video": {"codec": "libx264"}}
    assert f(opts) is None
    # Untouched.
    assert opts["video"]["codec"] == "libx264"

  def test_swap_qsv_codec_removes_qsv_pix_fmt(self):
    from resources.mediaprocessor import _swap_hw_codec_to_sw as f

    opts = {"video": {"codec": "hevc_qsv", "qsv_pix_fmt": "nv12"}}
    f(opts)
    assert "qsv_pix_fmt" not in opts["video"]


class TestAttemptLadderTier2HwAlt:
  """The hw_alt tier swaps the QSV encoder for hevc_vaapi (or h264_vaapi
  etc.) while preserving the QSV decoder. Sits between hw and sw_decode."""

  def _preopts(self):
    return [
      "-vcodec",
      "hevc_qsv",
      "-hwaccel",
      "qsv",
      "-hwaccel_output_format",
      "qsv",
      "-qsv_device",
      "/dev/dri/renderD128",
      "-i",
      "in.mkv",
    ]

  def test_success_on_hw_alt_records_two_tiers(self):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    attempts = []

    def run_fn(preopts, options=None):
      vcodec = (options or {}).get("video", {}).get("codec")
      attempts.append((list(preopts), vcodec))
      if vcodec == "h265qsv":
        raise _err("hw fail")
      return None

    options = {"video": {"codec": "h265qsv"}}
    mp._attempt_ladder(self._preopts(), options, None, run_fn)
    assert len(attempts) == 2
    assert attempts[0][1] == "h265qsv"
    assert attempts[1][1] == "hevc_vaapi"
    # hw_alt preserves QSV decode preopts and appends VAAPI device init.
    alt_preopts = attempts[1][0]
    assert "-hwaccel" in alt_preopts and "qsv" in alt_preopts
    assert "-init_hw_device" in alt_preopts
    assert "vaapi=vaapi0:/dev/dri/renderD128" in alt_preopts
    # Outer options dict is NOT mutated by hw_alt (deep copy).
    assert options["video"]["codec"] == "h265qsv"

  def test_skip_hw_alt_when_source_not_qsv(self):
    """Non-QSV source codec must skip the hw_alt tier and fall through
    to sw_decode."""
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    attempts = []

    def run_fn(preopts, options=None):
      vcodec = (options or {}).get("video", {}).get("codec")
      attempts.append(vcodec)
      if len(attempts) < 2:
        raise _err("hw fail")
      return None

    options = {"video": {"codec": "libx264"}}
    mp._attempt_ladder(["-vcodec", "h264", "-i", "in.mkv"], options, None, run_fn)
    # hw fails, hw_alt skipped (no QSV mapping), sw_decode runs and succeeds.
    assert len(attempts) == 2
    # All attempts saw the same (non-rewritten) codec — no hw_alt swap occurred.
    assert all(c == "libx264" for c in attempts)

  def test_hw_alt_policy_stops_after_hw_alt_failure(self):
    mp = _make_mp(FallbackPolicy.HW_ALT)
    attempts = []

    def run_fn(preopts, options=None):
      attempts.append((options or {}).get("video", {}).get("codec"))
      # Non-decode-side failure so the decode-side rescue carve-out does
      # not apply — this isolates the hw_alt policy gate.
      raise _err("everything fails", output="generic runtime failure")

    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder(self._preopts(), {"video": {"codec": "h265qsv"}}, None, run_fn)
    # Exactly two tiers attempted: hw, hw_alt.
    assert attempts == ["h265qsv", "hevc_vaapi"]

  def test_aggressive_continues_to_sw_decode_after_hw_alt_failure(self):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    attempts = []

    def run_fn(preopts, options=None):
      vcodec = (options or {}).get("video", {}).get("codec")
      attempts.append(vcodec)
      # Succeed on sw_decode (third call sees outer codec h265qsv with
      # -vcodec stripped from preopts).
      if len(attempts) >= 3:
        return None
      raise _err("fail %d" % len(attempts))

    options = {"video": {"codec": "h265qsv"}}
    mp._attempt_ladder(self._preopts(), options, None, run_fn)
    # hw (h265qsv) -> hw_alt (hevc_vaapi, deep-copied) -> sw_decode (h265qsv).
    assert attempts == ["h265qsv", "hevc_vaapi", "h265qsv"]

  def test_hw_only_policy_raises_before_hw_alt(self):
    mp = _make_mp(FallbackPolicy.HW_ONLY)
    attempts = []

    def run_fn(preopts, options=None):
      attempts.append((options or {}).get("video", {}).get("codec"))
      # Non-decode-side failure so the decode-side rescue carve-out does
      # not apply — this isolates the hw_only policy gate.
      raise _err("hw fail", output="generic runtime failure")

    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder(self._preopts(), {"video": {"codec": "h265qsv"}}, None, run_fn)
    assert attempts == ["h265qsv"]

  def test_hw_only_decode_side_failure_rescued_with_sw_decode_hw_encode(self):
    """A decode-side (DECODER_INIT_FAILED) failure is rescued with software
    decode + hardware encode even under hw_only — the carve-out added in the
    decode-side-rescue feature. Verifies the rescue runs and succeeds."""
    mp = _make_mp(FallbackPolicy.HW_ONLY)
    attempts = []

    def run_fn(preopts, options=None):
      codec = (options or {}).get("video", {}).get("codec")
      attempts.append({"codec": codec, "hwaccel": "-hwaccel" in preopts, "qsv_device": "-qsv_device" in preopts})
      if len(attempts) == 1:
        raise _err("decode fail", output="Unknown decoder")  # DECODER_INIT_FAILED
      return None  # rescue succeeds

    mp._attempt_ladder(self._preopts(), {"video": {"codec": "h265qsv"}}, None, run_fn)
    # hw (full QSV) then the sw-decode+hw-encode rescue: same encoder codec,
    # hw decode dropped from preopts, encoder device preserved.
    assert len(attempts) == 2
    assert attempts[0] == {"codec": "h265qsv", "hwaccel": True, "qsv_device": True}
    assert attempts[1] == {"codec": "h265qsv", "hwaccel": False, "qsv_device": True}

  def test_hw_only_decode_side_rescue_failure_surfaces(self):
    """When the decode-side rescue itself fails under hw_only, the original
    hardware error is surfaced (no descent to hw_alt / software encode)."""
    mp = _make_mp(FallbackPolicy.HW_ONLY)
    attempts = []

    def run_fn(preopts, options=None):
      attempts.append((options or {}).get("video", {}).get("codec"))
      raise _err("decode fail", output="Unknown decoder")  # DECODER_INIT_FAILED throughout

    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder(self._preopts(), {"video": {"codec": "h265qsv"}}, None, run_fn)
    # hw attempt + one rescue attempt, then surface — never reaches hw_alt.
    assert attempts == ["h265qsv", "h265qsv"]

  def test_hw_alt_filter_init_failure_rescued_with_sw_decode_hw_encode(self):
    """Regression (job 22893): a hardware filter graph that dies at init
    ("[vf#0:0] Task finished with error code" then "Could not open encoder
    before EOF") classifies FILTER_INIT_FAILED and must earn the software
    decode + hardware encode rescue under the hw_alt policy instead of
    surfacing after two sub-second graph aborts."""
    mp = _make_mp(FallbackPolicy.HW_ALT)
    vf_death = (
      "[vf#0:0 @ 0x5fe18a5cfe40] Task finished with error code: -17 (File exists)\n"
      "[vost#0:0/hevc_vaapi @ 0x5fe18a690b00] [enc:hevc_vaapi @ 0x5fe18a380bc0] Could not open encoder before EOF\n"
      "Conversion failed!\n"
    )
    attempts = []

    def run_fn(preopts, options=None):
      codec = (options or {}).get("video", {}).get("codec")
      attempts.append({"codec": codec, "hwaccel": "-hwaccel" in preopts, "filter": (options or {}).get("video", {}).get("filter")})
      if len(attempts) <= 2:
        raise _err("graph abort", output=vf_death)
      return None  # sw-decode rescue succeeds

    options = {"video": {"codec": "h265qsv", "filter": "vpp_qsv=w=3840:h=2080:format=p010le", "pix_fmt": "yuv420p10le"}}
    mp._attempt_ladder(self._preopts(), options, None, run_fn)
    assert [a["codec"] for a in attempts] == ["h265qsv", "hevc_vaapi", "h265qsv"]
    # hw_alt tier rewrote the chain: bridge first, QSV scaler translated.
    assert attempts[1]["filter"] == "hwmap=derive_device=vaapi,scale_vaapi=w=3840:h=2080:format=p010le"
    # Rescue tier: hw decode dropped, GPU filter rewritten to system memory.
    assert attempts[2]["hwaccel"] is False
    assert attempts[2]["filter"] == "scale=3840:2080,format=p010le"


class TestFirstAttemptTierLabel:
  """The first ladder rung is labelled copy / sw / hw from the options it runs."""

  @staticmethod
  def _first_tier(preopts, options):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    mp._attempt_ladder(preopts, options, None, lambda *_a, **_k: None)
    payloads = [json.loads(c.args[0]) for c in mp.log.info.call_args_list if c.args and str(c.args[0]).startswith("{")]
    assert payloads[-1]["event"] == "ffmpeg.attempts"
    return payloads[-1]["attempts"][0]["tier"]

  def test_remux_reports_copy(self):
    assert self._first_tier([], {"video": {"codec": "copy"}}) == "copy"

  def test_software_encode_reports_sw(self):
    assert self._first_tier([], {"video": {"codec": "h265"}}) == "sw"

  def test_software_encode_codec_chain_reports_sw(self):
    assert self._first_tier([], {"video": {"codec": ["h264", "copy"]}}) == "sw"

  def test_hardware_encode_reports_hw(self):
    assert self._first_tier(["-hwaccel", "qsv"], {"video": {"codec": "h265qsv"}}) == "hw"

  def test_hardware_encoder_without_hwaccel_reports_hw(self):
    assert self._first_tier([], {"video": {"codec": "h265qsv"}}) == "hw"

  def test_software_encode_with_hw_decode_reports_hw(self):
    assert self._first_tier(["-hwaccel", "cuda"], {"video": {"codec": "h265"}}) == "hw"

  def test_failed_remux_records_copy_tier(self):
    mp = _make_mp(FallbackPolicy.HW_ONLY)

    def run_fn(*_a, **_k):
      raise _err()

    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder([], {"video": {"codec": "copy"}}, None, run_fn)
    payload = json.loads(mp.log.info.call_args_list[-1].args[0])
    assert payload["attempts"][0]["tier"] == "copy"
    assert payload["result"] == "failed"


class TestAttemptLadderStopRules:
  """A signal exit or filesystem failure repeats on every tier: no further tier runs."""

  PREOPTS = ["-vcodec", "hevc_qsv", "-hwaccel", "qsv", "-i", "in.mkv"]

  def _run(self, first_err):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    attempts = []

    def run_fn(preopts, options=None):
      attempts.append(list(preopts))
      raise first_err

    options = {"video": {"codec": "h265qsv"}}
    with pytest.raises(FFMpegConvertError) as exc:
      mp._attempt_ladder(list(self.PREOPTS), options, None, run_fn)
    assert exc.value is first_err
    return mp, attempts

  @staticmethod
  def _rc_err(rc, output="Conversion failed!"):
    # No returncode= kwarg: the ladder parses the code from the message, so
    # these cases exercise behaviour on any FFMpegConvertError signature.
    return FFMpegConvertError("Exited with code %d" % rc, "ffmpeg", output)

  def _logged(self, mp):
    return [c.args[0] for c in mp.log.warning.call_args_list if "[attempt-ladder] stop" in c.args[0]]

  def test_negative_returncode_stops(self):
    mp, attempts = self._run(self._rc_err(-15))
    assert len(attempts) == 1
    assert self._logged(mp) == ["[attempt-ladder] stop: signal SIGTERM; no further tiers"]

  @pytest.mark.parametrize("rc,name", [(143, "SIGTERM"), (130, "SIGINT"), (137, "SIGKILL"), (129, "SIGHUP")])
  def test_shell_style_returncode_stops(self, rc, name):
    mp, attempts = self._run(self._rc_err(rc))
    assert len(attempts) == 1
    assert "stop: signal %s" % name in self._logged(mp)[0]

  @pytest.mark.parametrize("rc", [-11, -6])
  def test_crash_signal_climbs_to_next_tier(self, rc):
    # A hw driver segfault/abort is not a cancel: the next tier must run.
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    attempts = []

    def run_fn(preopts, options=None):
      attempts.append(list(preopts))
      if len(attempts) == 1:
        raise self._rc_err(rc, "Segmentation fault")
      return None

    mp._attempt_ladder(list(self.PREOPTS), {"video": {"codec": "h265qsv"}}, None, run_fn)
    assert len(attempts) == 2
    assert self._logged(mp) == []

  def test_ffmpeg_trapped_sigterm_exit_255_stops(self):
    mp, attempts = self._run(self._rc_err(255, "Exiting normally, received signal 15."))
    assert len(attempts) == 1
    assert "stop: signal SIGTERM;" in self._logged(mp)[0]

  def test_returncode_parsed_from_message_when_attribute_missing(self):
    mp, attempts = self._run(FFMpegConvertError("Exited with code -9", "ffmpeg", "x"))
    assert len(attempts) == 1
    assert "signal SIGKILL" in self._logged(mp)[0]

  @pytest.mark.parametrize(
    "stderr,reason",
    [
      ("av_interleaved_write_frame(): No space left on device", "filesystem enospc"),
      ("Error writing trailer: Disk quota exceeded", "filesystem edquota"),
      ("Could not write header: Read-only file system", "filesystem erofs"),
      ("Could not write header: Permission denied", "filesystem permission_denied"),
      ("av_interleaved_write_frame(): Input/output error", "filesystem eio"),
    ],
  )
  def test_filesystem_failure_stops(self, stderr, reason):
    mp, attempts = self._run(self._rc_err(1, stderr))
    assert len(attempts) == 1
    assert "stop: %s;" % reason in self._logged(mp)[0]

  def test_stop_on_later_tier_runs_no_more_tiers(self):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    attempts = []

    def run_fn(preopts, options=None):
      attempts.append(options["video"]["codec"])
      if len(attempts) == 1:
        raise _err("hw fail")
      raise self._rc_err(1, "No space left on device")

    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder(list(self.PREOPTS), {"video": {"codec": "h265qsv"}}, None, run_fn)
    assert len(attempts) == 2

  def test_runtime_error_still_climbs(self):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    attempts = []

    def run_fn(preopts, options=None):
      attempts.append(list(preopts))
      if len(attempts) < 4:
        raise self._rc_err(1, "Error muxing a packet")
      return None

    mp._attempt_ladder(list(self.PREOPTS), {"video": {"codec": "h265qsv"}}, None, run_fn)
    assert len(attempts) == 4
    assert self._logged(mp) == []


def _attempt_payloads(mp):
  return [json.loads(c.args[0]) for c in mp.log.info.call_args_list if '"ffmpeg.attempts"' in c.args[0]]


def _stop_lines(mp):
  return [c.args[0] for c in mp.log.warning.call_args_list if "[attempt-ladder] stop" in c.args[0]]


QSV_PREOPTS = ["-vcodec", "hevc_qsv", "-hwaccel", "qsv", "-hwaccel_output_format", "qsv", "-qsv_device", "/dev/dri/renderD128", "-i", "in.mkv"]
CLIMB = "generic runtime failure"
HDR_DUMP = "Stream #0:0: Video: hevc (Main 10), yuv420p10le(tv, bt2020nc/bt2020/smpte2084), 3840x2160\n"
LAYOUT_WARN = "[aac @ 0x1] Guessed Channel Layout for Input Stream #0.1 : 7.1\n"


def _ladder(policy, stderrs, outputfile=None, cmd="ffmpeg"):
  """Run the ladder; attempt N raises with stderrs[N] (rc 1) or succeeds past the list."""
  mp = _make_mp(policy)
  tiers = []

  def run_fn(preopts, options=None):
    n = len(tiers)
    tiers.append(n)
    if n < len(stderrs):
      raise FFMpegConvertError("Exited with code 1", cmd, stderrs[n])

  try:
    mp._attempt_ladder(list(QSV_PREOPTS), {"video": {"codec": "h265qsv"}}, outputfile, run_fn)
    raised = False
  except FFMpegConvertError:
    raised = True
  return mp, len(tiers), raised


class TestAttemptLadderStopAcrossPolicies:
  """Each stop point under every policy that reaches it: one attempts record, result failed."""

  ENOSPC = "av_interleaved_write_frame(): No space left on device"

  @pytest.mark.parametrize("policy", [FallbackPolicy.HW_ONLY, FallbackPolicy.HW_ALT, FallbackPolicy.SW_DECODE_ONLY, FallbackPolicy.AGGRESSIVE])
  def test_stop_at_first_tier(self, policy):
    mp, n, raised = _ladder(policy, [self.ENOSPC])
    assert raised and n == 1
    payloads = _attempt_payloads(mp)
    assert len(payloads) == 1
    assert payloads[0]["result"] == "failed"
    assert [a["tier"] for a in payloads[0]["attempts"]] == ["hw"]
    assert _stop_lines(mp) == ["[attempt-ladder] stop: filesystem enospc; no further tiers"]

  @pytest.mark.parametrize("policy", [FallbackPolicy.HW_ALT, FallbackPolicy.SW_DECODE_ONLY, FallbackPolicy.AGGRESSIVE])
  def test_stop_at_hw_alt(self, policy):
    mp, n, raised = _ladder(policy, [CLIMB, HDR_DUMP + "Error writing trailer: Read-only file system"])
    assert raised and n == 2
    payloads = _attempt_payloads(mp)
    assert len(payloads) == 1
    assert payloads[0]["result"] == "failed"
    assert [a["tier"] for a in payloads[0]["attempts"]] == ["hw", "hw_alt"]
    assert _stop_lines(mp) == ["[attempt-ladder] stop: filesystem erofs; no further tiers"]

  @pytest.mark.parametrize("policy", [FallbackPolicy.SW_DECODE_ONLY, FallbackPolicy.AGGRESSIVE])
  def test_stop_at_sw_decode(self, policy):
    mp, n, raised = _ladder(policy, [CLIMB, CLIMB, LAYOUT_WARN + self.ENOSPC])
    assert raised and n == 3
    payloads = _attempt_payloads(mp)
    assert len(payloads) == 1
    assert payloads[0]["result"] == "failed"
    assert [a["tier"] for a in payloads[0]["attempts"]] == ["hw", "hw_alt", "sw_decode"]
    assert _stop_lines(mp) == ["[attempt-ladder] stop: filesystem enospc; no further tiers"]


class TestAttemptLadderFalseStops:
  """Failures a later tier can rescue keep climbing."""

  def test_hw_device_permission_denied_climbs_to_sw_decode(self):
    eacces = (
      "[AVHWDeviceContext @ 0x1] Failed to open /dev/dri/renderD128: Permission denied\n"
      "Failed to set value 'vaapi=va:/dev/dri/renderD128' for option 'init_hw_device': Permission denied\n"
      "Error parsing global options: Permission denied"
    )
    mp, n, raised = _ladder(FallbackPolicy.AGGRESSIVE, [eacces, eacces], outputfile="/out/movie.mp4")
    assert not raised and n == 3
    payload = _attempt_payloads(mp)[-1]
    assert payload["result"] == "ok"
    assert [a["tier"] for a in payload["attempts"]] == ["hw", "hw_alt", "sw_decode"]
    assert _stop_lines(mp) == []

  def test_eio_inside_a_filename_climbs(self):
    stderr = "[in#0 @ 0x1] Error opening input: /media/O Torneio (2020).mkv\nError while decoding stream #0:0: Invalid data found when processing input"
    mp, n, raised = _ladder(FallbackPolicy.AGGRESSIVE, [stderr], outputfile="/out/O Torneio (2020).mp4")
    assert not raised and n == 2
    assert _stop_lines(mp) == []

  def test_input_side_permission_denied_climbs(self):
    stderr = "/media/in.mkv: Permission denied"
    mp, n, raised = _ladder(FallbackPolicy.AGGRESSIVE, [stderr], outputfile="/out/movie.mp4")
    assert not raised and n == 2


class TestAttemptLadderOutputSideStops:
  def test_permission_denied_on_outputfile_stops(self):
    mp, n, raised = _ladder(FallbackPolicy.AGGRESSIVE, ["/out/movie.mp4: Permission denied"], outputfile="/out/movie.mp4")
    assert raised and n == 1
    assert _stop_lines(mp) == ["[attempt-ladder] stop: filesystem permission_denied; no further tiers"]

  def test_eio_on_output_from_cmd_last_arg_stops(self):
    cmd = ["ffmpeg", "-i", "in.mkv", "/out/movie.mp4"]
    mp, n, raised = _ladder(FallbackPolicy.AGGRESSIVE, ["/out/movie.mp4: Input/output error"], cmd=cmd)
    assert raised and n == 1
    assert _stop_lines(mp) == ["[attempt-ladder] stop: filesystem eio; no further tiers"]


class TestAttemptTierRunner:
  """The shared per-tier runner records one attempt per tier and one final event."""

  def test_failed_tier_then_success_records_both_tiers_in_one_event(self):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)
    runs = []

    def run_fn(preopts, _options=None):
      runs.append(list(preopts))
      if len(runs) == 1:
        raise _err()

    mp._attempt_ladder(["-vcodec", "h264_qsv", "-hwaccel", "qsv"], {"video": {"codec": "h264qsv"}}, None, run_fn)
    events = [json.loads(c.args[0]) for c in mp.log.info.call_args_list if c.args and '"ffmpeg.attempts"' in str(c.args[0])]
    assert len(events) == 1
    assert events[0]["result"] == "ok"
    assert [a["failure_class"] is None for a in events[0]["attempts"]] == [False, True]
    assert len(runs) == 2

  def test_exhausted_tiers_emit_failed_event_and_reraise(self):
    mp = _make_mp(FallbackPolicy.AGGRESSIVE)

    def run_fn(_preopts, _options=None):
      raise _err()

    with pytest.raises(FFMpegConvertError):
      mp._attempt_ladder(["-vcodec", "h264_qsv", "-hwaccel", "qsv"], {"video": {"codec": "h264qsv"}}, None, run_fn)
    events = [json.loads(c.args[0]) for c in mp.log.info.call_args_list if c.args and '"ffmpeg.attempts"' in str(c.args[0])]
    assert len(events) == 1
    assert events[0]["result"] == "failed"
    assert all(a["failure_class"] is not None for a in events[0]["attempts"])
