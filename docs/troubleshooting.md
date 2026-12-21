# Troubleshooting

## Logs

The daemon writes rotating log files to `logs/daemon.log` and per-config log files in `logs/`. Under Docker, the
container output is also available through `docker compose logs`. Under systemd, follow the journal:

```bash
docker compose logs -f sma-intel   # use the service name of your profile, for example sma-software
journalctl -u sma-daemon -f
```

The daemon also writes per-config rotating log files in `logs/`:

| Config | Log File |
| --- | --- |
| `config/sma-ng.yml` | `logs/sma-ng.log` |

### How log lines render

Every application log record is exactly one line. Useful invariants when grepping or scripting against the logs:

- Newlines inside an application message are rendered as a visible `⏎` marker (`first ⏎ second`) so a single record stays on a single line.
- JSON-shaped substrings are compacted (no whitespace, no `indent=`). A long `daemon` block in a config dump renders as `{"daemon":{"host":"0.0.0.0",...}}` on one line.
- Records longer than the built-in 1024 character width cap are truncated with a `…+N` tail marker so you can see how much was dropped. The PostgreSQL `logs` table stores the full untruncated record.
- Tracebacks from `log.exception(...)` are emitted on subsequent lines, each prefixed with two spaces + `|`. Filter them with `grep '^  |'` to isolate the trace, or `grep -v '^  |'` to drop them.
- Secrets (`api_key`, `db_url`, `username`, `password`, `node_id`, `apikey`, `token`) are replaced with `***` before the record is written. Add new secret-bearing fields to `resources/daemon/constants.py` so every redaction site picks them up.

The width cap is a per-record format guard, not a database column limit.

You can also view and filter logs through the dashboard log viewer or via the API:

```bash
# List all log files
curl -H "X-API-Key: SECRET" http://localhost:8585/logs

# Last 100 lines of a log
curl -H "X-API-Key: SECRET" "http://localhost:8585/logs/sma-ng?lines=100"

# Filter by job ID
curl -H "X-API-Key: SECRET" "http://localhost:8585/logs/sma-ng?job_id=42"

# Filter by level
curl -H "X-API-Key: SECRET" "http://localhost:8585/logs/sma-ng?level=ERROR"
```

---

## Common Issues

### Daemon refuses to start: "Config validation failed" for a URL or trusted network

Config validation is strict for two settings that used to be accepted and then misbehaved. The error names the key
path (pydantic prints it on the line before the message) and the corrected form.

| Error text | Cause | Fix |
| ---------- | ----- | --- |
| `services.sonarr.main.url` ... `service url 'sonarr:8989' must look like http(s)://host[:port][/path]; use http://sonarr:8989` | The `url` has no `http://` or `https://` scheme, so every API call went to `http://:80`. The same check covers radarr, plex, emby, jellyfin and autoscan. | Add the scheme: `url: http://sonarr:8989`. |
| `service url ... has port 0` or `... must not carry credentials, a query string or a fragment` | The URL is rebuilt from host, port and path only, so userinfo, `?query` and `#fragment` would be dropped. | Use the real port, move the key to `apikey` / `token`, and keep only `scheme://host[:port][/path]`. |
| `daemon.trusted-networks` ... `trusted-networks entry '0.0.0.0/0' (/0) would trust every client and disable API-key auth` | A `/0` entry (`0.0.0.0/0`, `::/0`) trusts every client. | List the real networks, for example `trusted-networks: [192.168.1.0/24]`, or remove the key to require the API key for everyone. |

See [Breaking changes](configuration.md#breaking-changes--upgrade-notes).

### "File ... is not valid" (a file is skipped as an invalid source)

The log shows `File /path/to/file is not valid` at INFO level, and the reason at DEBUG level: `Invalid source, no
video stream detected`, `no audio stream detected`, `no data returned` or `below minimum size threshold
[minimum-size]`.

- The file may be corrupt or not a media file.
- Check that `base.converter.ffprobe` (or `daemon.ffmpeg-dir`) points to a working `ffprobe`.
- Run `ffprobe /path/to/file` manually to diagnose.
- For `[minimum-size]`, lower `base.converter.minimum-size` (in MB) or the `-ms` flag.
- `ffprobe timed out after 600s`: ffprobe is killed after 10 minutes without output (a stalled NFS or SMB mount
  is the usual cause), and the file is skipped. Check the mount, then resubmit the file.

### `hevc_qsv` fails mid-encode with `Invalid FrameType:0` / exit 183

A small fraction of Main10 SDR sources with deep look-ahead and adaptive B
(`bf 8 + adaptive_b 1 + look_ahead_depth 40 + p010le`) trip a transient
bug in the QSV encoder where it emits `Invalid FrameType:0` partway through
the file and exits 183. The decoder side is healthy — only the encoder
chokes.

Set `base.converter.fallback-policy` so the `hw_alt` tier can recover by
swapping `hevc_qsv` for `hevc_vaapi` on the same iGPU while preserving the
working QSV decoder:

```yaml
base:
  converter:
    fallback-policy: hw_alt      # try hw → hw_alt; stop before software
    # fallback-policy: aggressive  # full 4-tier ladder (hw → hw_alt → sw_decode → full_sw)
```

`hw_alt` keeps recovery on the iGPU and avoids the 10–20× wall-clock cost
of falling all the way to libx265 software. See
[Hardware Acceleration](hardware-acceleration.md#fallback-policy-replaces-the-deprecated-boolean-software-fallback)
for the full policy table, and watch for the structured `ffmpeg.attempts`
log line. A successful recovery shows `[{tier: hw, failure_class: ...}, {tier: hw_alt, failure_class: null}]` with
`result: ok`.

### XviD / MPEG-4 ASP source fails immediately with `decoder_init_failed`

Legacy `.avi` content (XviD / DivX, ffprobe codec `mpeg4`, advanced-simple
profile) and some VC-1 sources cannot be decoded by Intel QSV at all. Both
the `hw` and `hw_alt` tiers reuse the QSV decoder, so they fail back to back
— the `ffmpeg.attempts` line shows two failed attempts ending in
`failure_class: decoder_init_failed`, and the job is surfaced as failed under
`fallback-policy: hw_alt` or `hw_only`.

SMA-NG recovers from this case automatically: a `decoder_init_failed` **or**
`filter_init_failed` under `hw_alt` or `hw_only` triggers one extra
**software-decode + hardware-encode** retry (`tier: sw_decode_hw_encode`). The
source is decoded on the CPU while the QSV encoder is kept, so the expensive
encode stays on the GPU. The recovery log line reads `Decode-side hardware
failure (cause=…); retrying with software decode + hardware encode …
[decode-side-rescue]`, followed by an `ffmpeg.attempts` entry with
`{tier: sw_decode_hw_encode, failure_class: null}` and `result: ok`.

The `filter_init_failed` class covers a hardware filter graph that aborts
before the encoder ever opens — ffmpeg logs `[vf#0:0 …] Task finished with
error code: …` followed by `Could not open encoder before EOF`. Moving decode
to system memory rewrites every GPU filter (`vpp_qsv`, `scale_qsv`,
`scale_vaapi`, the `hwmap` bridge) into a plain `scale`/`format` chain, which
cures graph-level faults the same way it cures decoder faults.

No configuration change is required. If even the software decode fails (a
genuinely corrupt source), switch to `fallback-policy: aggressive` to add the
full software encode tier (`full_sw`) as a last resort.

The ladder stops early, with no further tiers, when a retry could not help.
That covers an ffmpeg killed or cancelled by SIGTERM, SIGINT, SIGKILL or SIGHUP
(a negative or 128+N exit code, or exit 255 with `received signal N` in the
error output) and output-side filesystem failures: disk full,
quota exceeded or read-only filesystem anywhere in the ffmpeg error output, and
permission denied or an I/O error only on a line naming the output file or a
write, trailer or muxing step. A permission error opening a hardware device
(`/dev/dri`, `/dev/nvidia*`, `init_hw_device`) or reading the source still
climbs, because the software tiers do not need the device. A disk-full or
cancelled job no longer retries on the CPU; the log shows
`[attempt-ladder] stop: signal SIGTERM` or `stop: filesystem enospc`. Free the
space or fix the mount, then requeue the job. Every other failure class still
climbs the ladder, including a crash signal such as SIGSEGV or SIGABRT from a
hardware driver, because a software tier may still succeed.

### 7.1 source fails immediately with `encoder_init_failed` / `audio_channel_layout_mismatch`

A source with a 7.1 (8-channel) audio track that is re-encoded to `eac3`, `ac3` or
`dts` would die at encoder init within milliseconds. The
`ffmpeg.failure_diagnosis` line reports
`cause: audio_channel_layout_mismatch` with the ffmpeg signal
`Specified channel layout '7.1' is not supported by the eac3 encoder`.
The native ffmpeg AC-3/E-AC-3/DTS encoders top out at 5.1 (6 channels), and a
profile with `max-channels: 0` (unlimited — as `rq`/`hq` use) otherwise passes
all 8 source channels straight through.

SMA-NG recovers from this case automatically: before the encode it downmixes the output
to the encoder's ceiling (6 channels) and logs
`Encoder eac3 caps channels at 6; downmixing from 8 [adaptive-audio-channel-cap]`.
No configuration change is required. Copy passthrough and higher-capacity
encoders (`aac`, `libfdk_aac`, `flac`) are unaffected. To keep the full 7.1
layout instead of downmixing, set the profile's `audio.codec` to a 7.1-capable
encoder or let the source stream copy through.

### Source fails immediately with `encoder_init_failed` (profile bit-depth mismatch)

A re-encode can die at encoder init within about 100 ms when the target profile's
bit-depth class disagrees with the output surface. The `ffmpeg.failure_diagnosis`
line reports `failure_class: encoder_init_failed` with a `profile` and an output
filter that don't agree on bit depth. This happens because the profile fallback
picks the first entry of `video.profile` whenever the source's own profile name
isn't in the list — and for any cross-codec transcode (H.264 source → HEVC) it
never is. Two mismatches result:

- **10-bit profile on 8-bit output** — `profile: main10` with `format=nv12`
  (an 8-bit DVD/x264 source, no 10-bit `pix-fmt` selected). Common trigger:
  `profile: [main10, main]` ordering (main10 first).
- **8-bit profile on 10-bit output** — `profile: main` with a `p010le` surface
  (a 10-bit SDR x265 source, `profile: [main, main10]` ordering).

Either way `hevc_qsv`/`hevc_vaapi` (and the H.264 encoders) reject the surface
at init.

SMA-NG recovers from both cases automatically: before the encode it aligns the profile to
the output depth — downgrading (`main10` → `main`, `high10` → `high`) for 8-bit
output, or upgrading (`main` → `main10`, `high` → `high10`) for 10-bit output —
and logs e.g. `Profile main10 requires 10-bit input but output is 8-bit;
downgrading to main to avoid encoder_init_failed [adaptive-profile-bit-depth]`.
The upgrade direction is only taken when the chosen encoder actually supports
10-bit. It reuses your own spelling from `video.profile` when present. No
configuration change is required. To pin the output bit depth explicitly, set
the profile's `video.pix-fmt` (e.g. `p010le` for 10-bit, `nv12` for 8-bit).

### Output dims differ slightly from `max-width` on QSV jobs

On the QSV full-GPU pipeline an operator downscale (`video.max-width`) is
folded into the single implicit `vpp_qsv` filter — chaining a second QSV
scaler aborts graph init on ffmpeg 8.x/iHD. The configured width is floored
to the nearest even value (it is a cap, never rounded up) and the height is
derived from the source aspect ratio, so the picture is never stretched. The
fold is logged as
`Folding operator downscale into vpp_qsv w=W:h=H … [adaptive-qsv-downscale]`.
QSV drivers handle surface alignment internally without rescaling the picture. Output that an older release
stretched to 1920x1088 or 1920x1072 is handled in the next section.

### Repairing previously stretched ("hybrid") outputs

Files that an older release transcoded may still carry stretched geometry
(1920x1088, 1920x1072, 1920x1056, 3840x2176, 3840x2144, 1280x736, 1280x704).
Two repair paths exist:

- **Full rebuild (recommended):** `python manual.py --repair-hybrid reencode -i file.mp4`
  re-encodes one file back to its true dimensions through the normal
  pipeline (logged as `[video-dims-override]`); costs an encode generation.
  Re-downloading and re-encoding from the original source is better still.
- **Lossless (display-only):** `python manual.py --repair-hybrid -i /path`
  sweeps a file or directory and remuxes each detected MP4 with a corrective
  display aspect ratio on the primary video stream (`-c copy -aspect:v:0 W:H`),
  also written into the H.264/HEVC/MPEG-2 bitstream with the `h264_metadata`,
  `hevc_metadata` or `mpeg2_metadata` bitstream filter so players that read
  the codec's aspect ratio rather than the container's get it too.
  It is instant but does not remove the resampled rows: players that ignore
  the sample aspect ratio altogether (some TVs and Plex clients) still
  show a slightly tall picture, and non-square pixels make a Plex transcode
  more likely. This is the `repair.py` repair (below), so cover art, data and
  unknown streams are dropped too. The library audit can do the same
  automatically via `daemon.audit.auto-fix.hybrid-aspect: true` (see
  [Library Audit](library-audit.md)).

Detection is signature-based and skips files already carrying a non-square
pixel aspect ratio, so re-running the repair is safe and idempotent. The one
exception is files damaged by the remux in older releases: it mapped
every stream (`-map 0`) and applied `-aspect` to all video streams, turning
the cover art into a second real `mp4v` video track. Those files are reported
with reason `demoted_poster`, and running the lossless repair again removes
the stray track. If the log shows `Hybrid-aspect file detected: ... demoted_poster`,
that is the fix being applied.

### Repairing damaged media without transcoding

`repair.py` fixes stream-level damage by remuxing with `-c copy`; it never re-encodes. It accepts any mix of files
and directories (`.mp4`, `.m4v`, `.mov`, `.mkv`; directories are walked recursively, hidden files and folders are
skipped) and leaves files that probe as normal alone.

```bash
python repair.py -n /mnt/unionfs/Media/TV          # dry run: report what would change
python repair.py /path/to/file.mp4 /path/to/dir     # repair in place
mise run media:repair -- /path/to/file-or-dir       # same via mise; `sma repair PATH` inside Docker
```

| Flag | Effect |
| ----------------- | -------------------------------------------------------------- |
| `-n`, `--dry-run` | Report what would be repaired; change nothing |
| `-c`, `--config` | Alternate `sma-ng.yml` path (disables per-path routing) |
| `--no-plex` | Skip the Plex refresh after repairs |
| `-v`, `--verbose` | Debug logging |

Each file scanned gets one log line with its FFprobe summary, followed by its result (`Normal, skipped`,
`Would repair`, `Repaired` or `Repair failed`). The summary shows the container, duration, size and overall
bitrate, and then every stream by index. For video, it shows dimensions, a non-square SAR, frame rate, pixel format,
HDR transfer (`HDR10/PQ`, `HLG`) and `attached_pic`. For audio, it shows channels. For data and attachment streams,
it shows the codec tag, filename and MIME type. Audio and subtitle streams show their language and `default`/`forced`
flags. A file that fails to probe gets no summary line:

```text
Probed /mnt/media/TV/Show/S01E01.mkv: matroska,webm 0:42:10 3.1 GiB 10.4 Mb/s | #0 video/hevc 3840x2160 23.976fps yuv420p10le HDR10/PQ | #1 audio/eac3 6ch eng default | #2 subtitle/subrip eng
Normal, skipped: /mnt/media/TV/Show/S01E01.mkv
```

What it fixes:

| Damage | Detected as | Fix |
| ------------ | ----------------------------------------------------------------------------------------------- | -------------------------------------- |
| Data streams | `tmcd` timecode tracks, stray `bin_data` | Dropped (`-write_tmcd 0` on MP4) |
| Unknown | Streams FFprobe cannot classify or identify a codec for (`unknown`/`none`) | Dropped |
| Artwork | Attached pictures, cover art demoted to a real `mp4v` video track, image attachments in MKV | Dropped; font attachments are kept |
| Aspect ratio | Stretched hybrid dims (see above) with square pixels | Corrective display ratio (container and bitstream) |
| Empty hvcC | An HEVC `.mp4`/`.m4v`/`.mov` source whose hvcC holds no parameter sets (in-band only) | `hevc_mp4toannexb` rebuilds the hvcC so the repaired copy probes |

The MP4 chapter text track (`bin_data` tagged `text`, written whenever a file has chapters) is not damage and is
kept. The
aspect fix is display-only, as described above; use `manual.py --repair-hybrid reencode` to remove the
resampled rows.

The remux uses the same `-strict` levels as a conversion: `-strict experimental` when an MP4 keeps TrueHD audio,
and `-strict unofficial` when the video carries a Dolby Vision configuration record, so the MP4 muxer keeps the
`dvcC`/`dvvC` box. Without it, Dolby Vision players lose the signalling and profile 5 files show green/purple
colours.

FFmpeg/FFprobe paths, in-transit output settings and output permissions (`chmod`, `uid`, `gid`) come from
`sma-ng.yml`, exactly as for a conversion: without `-c`, each file is routed to the profile the daemon would
convert it with, so per-service `output-directory` and permissions apply. Each repair writes
`<name>.<temp-extension>` (`<name>.sma` when unset) into `output-directory` (e.g. `/transcode`), or next to the
original when no output directory is set. When
`output-directory-space-ratio` is set and the output directory is short of space, the file fails with
`insufficient free space in output directory` rather than falling back to the source directory. The copy is
re-probed and only moved back over the original (a rename, or a copy via `<name>.smatmp` across filesystems) when
all of these hold:

- the kept streams match: codec, dimensions, channels, language, default/forced flags and Dolby Vision profile
- the duration of the kept streams matches within 1 second, so a dropped data track that runs longer is ignored
- the number of chapters (`ffprobe -show_chapters`) matches
- the copy is no smaller than the source, less the estimated size of the dropped streams, minus 10% and 16 MiB
- the copy probes as normal

Otherwise the copy is deleted and the original is untouched. Chapters are compared by count, not by chapter
track: the MP4 muxer writes a fresh chapter text track from the chapter list, also when the source stored its
chapters elsewhere (a Nero `chpl` atom, or a `tx3g` track FFprobe reports as a subtitle).

A hardlinked original (for example a Sonarr/Radarr import that is still seeding) is not replaced, because that would
split it from its other links: they would keep the damage and the file would use twice the space. Once the copy
is verified, it is written back into the original file instead, so every link sees the repair (logged as
`has N hardlinks, rewriting it in place`). That write is not atomic. If it fails part-way, the result says
`in-place rewrite failed, original may be damaged, verified copy kept at PATH`; copy that file over the original
by hand.
A leftover from an interrupted run is safe to delete; the library audit reports it as `leftover_tmp` once it is
older than `storage-janitor-max-age-seconds`. MP4 output gets
`+faststart`. After the run, each directory with a repaired file gets one Plex refresh when Plex refresh is
configured (skip with `--no-plex`). The exit code is 0 when nothing failed and 1 when any path is missing, any
repair failed, or the settings could not be loaded.

The library audit reports the same damage as `stream_damage` findings and can repair them automatically with
`daemon.audit.auto-fix.stream-damage: true` (see [Library Audit](library-audit.md)).

### Source rejected: "only audio streams are unknown to FFprobe"

A conversion never copies streams FFprobe cannot classify or identify a codec for; each one is logged as
`Dropping unknown ... stream ... [unknown-stream]`. When every audio stream in the source is unknown, the file is
rejected as an invalid source with `Invalid source, its only audio streams are unknown to FFprobe and cannot be
converted [unknown-stream]` instead of producing video-only output. Check the file with `ffprobe -show_streams`;
usually the FFmpeg build lacks the decoder, or the source is damaged and needs re-downloading.

### Jobs stay pending: "pending_unrunnable" in /status

The authenticated `/status` shows `pending_unrunnable`, the pending jobs of a profile with `requires-gpu` that no
`online`, approved node with workers can run. They are not failed.

- Check `hwaccel_backends` in the `cluster[]` entries of `/status`. `null` means the node has not finished its startup
  check or runs a previous version; an empty list means no backend passed.
- Look in the node's log for `Hardware encoder '...' does not appear to be available`. It names the profiles that
  use the backend and quotes the first line of ffmpeg's error. A profile can override `converter.ffmpeg` and
  `converter.hwdevices`, and each distinct pair is tested: one failing pair means the node does not advertise the
  backend. Fix the driver or the device mount, or set `converter.hwdevices` to the right device.
- Look for `Hardware check: profile '...' could not be merged`: the backend that profile requires is not advertised.
- A capable node that is offline, paused or draining does not count: resume it, or bring it back online.
- The check runs in the background after startup and the node reports `null` until it ends (up to about 15
  seconds for each distinct binary and device pair of each backend). A configuration reload (`POST /reload`) tries a
  failed backend again, so after fixing the GPU or the device reload the config; no restart is needed.
- A node still on the previous version ignores `requires-gpu` and may run the job.

### A busy node runs one job while others wait

A node that is running a job leaves a pending job to an idle node that could take it. Look at the idle node's
`cluster[]` entry in the authenticated `/status`:

- `last_claim_attempt` is recent: the node is claiming and should take the job within about 5 seconds. If it does not,
  a concurrency cap may be holding the job back, or a check result in `/status` may be a heartbeat old. The nodes'
  configs may also differ: see [Keep the job limits the same](cluster-operations.md#keep-the-job-limits-the-same).
- `last_claim_attempt` is older than 30 seconds: the node no longer holds jobs back, and busy nodes fill their workers.
- `last_claim_attempt` is the Unix epoch (1970-01-01 UTC): the node has never tried to claim and holds nothing back.
- `last_claim_attempt` is `null`: the node runs the previous version and counts as claiming. Upgrade it, or pause or
  drain it to let the other nodes take the work.

### Log says "Stale-node recovery is on hold"

The node has just started, or its heartbeats failed or stalled (a database outage, a blocked connection, or a host that
was suspended). It does not requeue the jobs of other nodes until its own heartbeats have succeeded for
`daemon.stale-seconds` without a break, then logs `Stale-node recovery has resumed on this node`. This keeps jobs
running on nodes that are still reconnecting; nothing needs to be done.

A suspend is noticed on Linux and macOS when the operating system itself goes to sleep. A virtual machine paused from
outside, by its hypervisor, may not notice the pause, because its own clock can stop too.

While recovery is on hold, jobs whose files this node cannot see also stay pending if another node, however long it has
been away, last reported their media root as present.

If recovery never resumes, check the log for repeated `Heartbeat error` lines.

### Hardware acceleration not working

- Set `base.video.gpu` (`qsv`, `vaapi`, `nvenc` or `videotoolbox`). It fills `hwaccels`, `hwaccel-decoders`,
  `hwdevices` and `hwaccel-output-format` for you. If you set those by hand, `hwdevices` and
  `hwaccel-output-format` are maps keyed by the hwaccel name, for example `hwdevices: {qsv: /dev/dri/renderD128}`
  and `hwaccel-output-format: {qsv: qsv}`.
- Check that the FFmpeg build supports the hwaccel: `ffmpeg -hwaccels`
- Check that the render device exists: `ls /dev/dri/renderD128`
- Check the startup log for `Hardware encoder '...' does not appear to be available` (one warning per failed backend; the node then does not advertise it), and `GET /health` for
  `gpu_status` (see [Hardware Acceleration](hardware-acceleration.md))
- On Intel SR-IOV guests, verify the guest exposes the Intel VF as a matching `card*` and `renderD*` pair under `/dev/dri`
- If `vainfo` still fails, verify the container has both the host `render` and `video` group IDs
- On Linux, ensure the service user is in the `render` or `video` group: `usermod -aG render <user>`

### Hardware encode failed and the job finished on the CPU

- With `fallback-policy: aggressive`, a hardware encoder failure on QSV, VAAPI, NVENC or VideoToolbox ends
  in the `full_sw` rung: the job is re-run with `libx264`/`libx265`/`libsvtav1` and every hardware filter,
  device and decode flag removed. The warning `falling back to full software pipeline` lists the swaps.
- The job succeeds but runs slower. Fix the hardware issue (see below) to get GPU speed back, or set
  `fallback-policy: hw_only` while you diagnose it.

### Output is missing subtitles: `[subtitle-drop-retry]`

- An embedded subtitle stream that ffmpeg cannot decode or encode (corrupt text track, bad character set) fails
  the encode. SMA-NG then retries once with the original options and no embedded subtitles, and logs
  `Conversion failed on a subtitle stream; retrying once without embedded subtitles [subtitle-drop-retry]`.
- The job succeeds, but the output has none of the embedded subtitles. The `ffmpeg.attempts` log line carries
  `"subtitle_drop": true`, and the original failure is in the job's ffmpeg stderr sidecar.
- Only errors that name a subtitle stream trigger the retry; signal exits and output filesystem errors do not.
  Jobs with external subtitle files are not retried this way.

### NVENC fails with `Driver does not support the required nvenc API version`

The host NVIDIA driver is older than the NVENC API that the image's FFmpeg was built against. The Docker image uses
Video Codec SDK 13.0 headers, which need driver 570.0 or newer.

- Check the host driver version: `nvidia-smi --query-gpu=driver_version --format=csv,noheader`
- Update the host driver to 570.0 or newer, then restart the container.
- Until then, `fallback-policy: aggressive` finishes these jobs on the CPU.

### Output written as `name.2.mp4`

SMA-NG never overwrites an existing file. When the output name is taken, the new output gets a number instead.

- A file already existed at the output name, so SMA-NG kept it and numbered the new output
  (`[output-collision]` warning). Remove or rename the old file and re-run if you want the plain name.
- With `output-directory` and `delete-original: false`, a source that has the same name as the output
  (`movie.mp4` to `movie.mp4`) is kept and the new file is restored as `movie.2.mp4`. Set
  `delete-original: true` to replace the source instead.
- When a file needs no conversion and `output-directory` is set, it is copied there. If that name is taken, the copy
  is numbered (`movie.2.mp4`, `[output-collision]` warning) instead of overwriting the existing file. A stale
  `movie.mkv` left in `output-directory` from an earlier run therefore makes the bypassed file come back as
  `movie.2.mkv`, so the tracked path changes; remove the stale file and re-run to keep the plain name.
- With `delete-original: true`, an earlier SMA-NG output of the same episode or movie (encoder tag `SMA-NG:`
  and matching TMDB/TVDB/IMDB id, plus season and episode for TV) at that name is recycled and replaced instead
  of numbered, even when the source file name differs. This covers both the plain conversion path and the
  `output-directory`-restore path. When it is numbered anyway, the INFO line `[output-collision-reason]` gives
  the cause: `no SMA marker`, `identity not comparable` or `different episode`.
- Replacement requires tagging on (`tagfile`) and metadata found; otherwise outputs are numbered. Numbering from
  `move-to` and the bypass-copy-into-`output-directory` path above is not covered. Existing `name.2.mp4`
  duplicates from before this behavior are not cleaned up automatically; remove them by hand.

### Webhook or API submit rejected with 403 "Path is outside configured media roots"

The daemon accepts a path only when its real location (symlinks and `..` resolved) lies under a configured media
root: a `daemon.routing[].match` prefix, a `daemon.scan-paths` entry, or either side of a `daemon.path-rewrites`
rule. Otherwise the request fails with `403`, the log shows `Rejected path outside configured media roots`, and
nothing is queued. A path that does not exist fails with `400` (`Path does not exist`).

- Add a routing rule or scan path that covers the media directory, or add a `path-rewrites` entry if the caller
  sends container paths (for example `/tv`) that differ from the daemon's paths.
- Check for a symlink that leads outside the root: the check uses the target of the link.
- A daemon with no routing, scan paths or rewrites at all accepts any path.

### Node log says "Media roots missing on this node"

A node cannot see a scan path or routing match prefix, usually an unmounted or stale network share. The same roots
appear in `missing_roots` for that node in the authenticated `/status` `cluster[]` list. With PostgreSQL, the node
leaves jobs under a missing root to a node that has it, and hands back any job whose file it cannot open, so other
nodes pick them up instead of failing them. The job is not retried: its retry count stays the same.

- Remount the share on the node. It logs `All media roots are visible on this node again` and resumes those jobs.
- A job that fails with `Path does not exist` after being handed over is missing on every eligible node:
  check the mount on each node, then requeue the job.
- A job that stays pending waits for a node that could take it and has not tried it. While that node is paused or
  draining the job waits for it to resume, which is intended. A node that is offline may only be restarting, so the job
  waits up to 15 minutes after its last heartbeat. Bring that node back or mount the root here. If the node is gone for
  good, delete it to end the wait; any node may then claim the job, and it fails with `Path does not exist` where the
  file is not visible.
- A handed-over job shows the error `Path not visible on a node; handed to another node` while it waits as pending.
  The next node that claims the job clears the text, so a job another node completes ends with no error. If it fails
  there, the failure text replaces it.
- A hung mount (a share that stops answering instead of failing) blocks the root check. The node keeps using the last
  known answer and logs nothing, so the log and `missing_roots` can lag behind a share that has just hung. Restore or
  unmount the share on that node.
- A node still on the previous version does not hand jobs over and fails a missing file as before.

### Sonarr webhook rejected with 400 "this looks like a Sonarr match error"

A Sonarr `Download` webhook's `episodes` array is supposed to list only the episode(s) in the file
that was just imported. If Sonarr's own release-name matching mismatches a single normal episode
file against a whole season (or another implausibly large block), SMA-NG does not rename or tag that
one file as if it genuinely spanned every episode: a webhook listing more than 4 episodes for one
file is rejected with `400`, nothing is queued, and the file is left untouched.

- Fix the match in Sonarr first (Series → season → episode history, or a manual import), then let
  Sonarr re-fire the webhook, or re-run `triggers/cli/scan.sh` once the file is correctly matched.
- A genuine multi-episode file (a double-length episode, an anime OVA bundle) stays under the cap and
  is unaffected.

### Original kept: "Failed to copy original to recycle bin ... keeping original"

When `delete-original` is on and `base.converter.recycle-bin` is set, SMA-NG copies the original to the recycle bin
before it removes it. If that copy fails (the bin is full, read-only or not mounted), the log shows
`Failed to copy original to recycle bin <dir>, keeping original: <error>` and then
`Not deleting <path>: recycle bin copy failed.` The converted output is kept and the original stays in place,
together with its subtitle files, so no data is lost. Fix the recycle-bin mount or free space, then delete the
original yourself, or re-run the conversion. A name that already exists in the bin gets a `.2`, `.3`, ... suffix
instead of being overwritten.

### Job failed with `[output-verify]` (output does not match the source)

- FFmpeg exited 0, but the output failed the post-conversion check, so SMA-NG treated the job as failed
  (exit code 1). In the daemon the job fails with category `system`, cause `output_verify_failed` and the reason in
  its error text: `duration Xs vs Ys`, `video streams N vs 1`, `no output duration vs Ys` or
  `output could not be probed`.
- The source is kept (not deleted or recycled). The bad output is renamed to `<output name>.failed`
  (for example `movie.mp4.failed`, or `movie.mp4.failed.2` when that name exists), so Plex, Sonarr and Radarr
  do not scan it. Nothing is tagged, moved or sent to Sonarr/Radarr/Plex for that job. The warning names the
  `.failed` path; keep it for inspection and delete it yourself when done.
- When the output has the source's own name (`movie.mp4` to `movie.mp4`), the source was renamed to
  `movie.mp4.original` for the encode; it is renamed back. If something now holds `movie.mp4`, the source stays at
  `movie.mp4.original` and a warning names both paths. Subtitle files ripped for that job are removed; existing
  subtitle files are kept.
- The duration may differ by 2% (at least 1 second). Cover art and unknown or data streams are not counted, and a
  duration is only compared when the source reports one.
- Some Matroska sources state a container duration longer than their streams. A shorter output still passes when it
  matches the `DURATION` tags recorded on the source's video and audio streams. A source without those tags is
  compared with the container duration only, because a damaged file looks the same.
- Usual causes are a full output disk, a damaged source or a killed encoder. Fix that and re-run. If the output
  plays correctly, report the file; the check is not configurable.
- Some Matroska HEVC sources carry a bare 23-byte `hvcC` with no VPS/SPS/PPS; the parameter sets are only in the
  bitstream. A plain stream copy of such a source into MP4 gave `output could not be probed`. SMA-NG now detects
  this (ffprobe `extradata_size` from 1 to 23 bytes) and adds `-bsf:v hevc_mp4toannexb` to the copy, which
  rebuilds the `hvcC`. Other HEVC copies are unchanged. If an older release failed such a file, re-run it.
  A source with no `hvcC` at all (`extradata_size` 0) fails to probe, so it never reaches the copy.

### `[dolby-vision]` warning on re-encode

- The source carries Dolby Vision metadata, but the video stream is being re-encoded. The encoders can't
  carry the Dolby Vision RPU, so the output plays as its HDR10 (or SDR) base layer. To keep Dolby Vision,
  allow the source codec in the video codec pool so the stream can be copied.
- This applies to profiles 7 and 8, whose base layer is HDR10 (8.4: HLG, 8.2: SDR). Profile 5 is handled
  differently, see below.

### `[dolby-vision-p5]` warning: video copied instead of re-encoded

- The source is Dolby Vision profile 5 (common in streaming WEB-DLs), detected from the container's DOVI
  configuration record. Profile 5 has no HDR10 or SDR base layer: its picture only looks right once a player
  applies the Dolby Vision metadata, so a re-encode would bake in a green/purple picture.
- SMA therefore copies the video stream whatever asked for the re-encode (codec, `max-bitrate`, `max-width`,
  `force-reencode`, a filter or the analyzer). The log names the reason it overrode. Audio and subtitles are
  processed as usual, but subtitles are never burned in, because that needs a re-encode.
- The output keeps Dolby Vision (MP4 output is tagged `dvh1` and muxed with `-strict unofficial`, so players
  engage Dolby Vision and the `dvcC` box survives), plays correctly on Dolby Vision devices and keeps the
  source's size. Devices without Dolby Vision show the
  same wrong colours they would show for the source.
- With `strip-dolby-vision: true` a profile 5 source still keeps Dolby Vision, because there is no base layer to
  keep. The log line then starts `strip-dolby-vision is on but the source is Dolby Vision profile 5`.

### `[strip-dolby-vision]`: Dolby Vision removed

- `video.strip-dolby-vision: true` is set and the container's DOVI configuration record names a profile other
  than 5 (for example 7 or 8). SMA-NG adds `-bsf:v dovi_rpu=strip=1` to HEVC and AV1 output, on copy and on re-encode. This drops the RPU and
  the DOVI configuration record. For HEVC it also drops the profile 7 enhancement layer (NAL type 63).
- The output plays as its base layer: HDR10 for profiles 7 and 8.1, HLG for 8.4, SDR for 8.2. MP4 output is
  tagged `hvc1` and is not muxed with `-strict unofficial`.
- H.264 output never carries Dolby Vision, so no filter is added there. Set the option to `false` (the default)
  to keep Dolby Vision whenever the video stream is copied.
- Dolby Vision is kept, with a `[strip-dolby-vision]` warning, in three cases. First, the FFmpeg build has no
  `dovi_rpu` bitstream filter (it needs FFmpeg 7.1 or newer; the Docker image ships a newer one). Second, the
  source has Dolby Vision frame metadata but no DOVI configuration record. The profile is then unknown, and it
  could be profile 5. Third, the video is copied and is neither HEVC nor AV1 (for example H.264 Dolby Vision
  profile 9), which `dovi_rpu` cannot strip. The job is not failed in any of these cases.

### "QT FastStart failed" warning

- Moving the `moov` atom to the start of the file (`relocate-moov`) failed, usually because of an I/O
  error. The converted file is kept as is (it still plays, but may start more slowly when streamed) and
  the partial `*.QTFS` temp file is removed.

### Job failed with "Job timed out after Ns"

The conversion ran longer than `daemon.job-timeout-seconds` (or `--job-timeout`), so the worker killed the whole
conversion process tree and failed the job with cause `timeout` (category `system`). The log shows
`Job N timed out after Ns; killed conversion process tree: <path>`. Check whether ffmpeg was stalled (NFS or
unionfs reads, a hung GPU) or the encode is genuinely slow (4K software encode); raise the timeout or set it to `0`
to disable it. See [Job timeout](daemon.md#job-timeout).

### Job returned to pending with "Interrupted by SIGTERM (exit code -15); requeued"

The conversion was killed by SIGTERM or SIGINT, usually the daemon's own shutdown during a deploy restart, so the job
was requeued instead of failed and runs again on the next start. When `manual.py` exits on the signal itself the
message reads `Interrupted by daemon shutdown (exit code 143); requeued` (`130` for SIGINT) and is handled the same
way. Raise `daemon.shutdown-grace-seconds` (and the compose
`STOP_GRACE_PERIOD`) to let long conversions finish before the restart, or run `cluster drain` first. If a job
keeps coming back with this message without a restart, an operator or another process is sending SIGTERM to ffmpeg.
Deaths from other signals (the OOM killer's SIGKILL, a SIGSEGV crash) are not requeued: the job fails with
`Conversion process failed: killed by signal 9 (exit code -9)` and goes through the normal retry/backoff; check
`dmesg` and the container memory limit.

### "Job N completion discarded: job is no longer running on this node"

The same message appears with `failure` or `requeue` in place of `completion`, followed by
`(cancelled or requeued)`. The job finished, but its row had already been cancelled, requeued by stale-node recovery, or claimed by another
node, so this node's result was dropped instead of overwriting the newer state. This is expected after a cancel
or a network partition. A cancelled job's output may still exist on disk if ffmpeg finished before the kill landed.

### Job returned to pending with "Interrupted by ErrorName before the job started; requeued"

The database failed between claiming the job and starting the conversion, so the worker freed its slot and put the
job back to pending without burning a retry. The write is retried with backoff. If it still fails, the log shows
`Job N requeue write failed after 4 attempts` and the worker retries it after each job and on every loop pass, even
while the node is paused or draining (`Job N pending requeue still failing`). Fix the database connection (see the
surrounding error) rather than the job.

A job is requeued this way at most 3 times in a row. If its start fails a fourth time, the log shows
`Job N start failed 4 times in a row (ErrorName); failing it instead of requeuing` and the job goes through the
normal failure path (it fails, or retries with backoff if it has retries left). Its error reads
`Job start failed 4 times in a row (ErrorName: detail); giving up`. A successful start resets the count.

### "Job N completion write failed after 4 attempts"

The conversion ended, but the database refused the write that records the result (`completion`, `failure`,
`timeout failure` or `requeue`). The worker retried it with backoff, then parked it and retries it after each job and on every
loop pass (`Job N pending completion still failing`). Until the write lands the row stays `running`. The job is not
re-run, and its result is not replaced by the database error: a finished conversion still ends `completed`, and a
failed one keeps its own failure cause and exit code. Fix the database connection (see the surrounding error).

### "PostgreSQL connection pool exhausted: no connection free after 30s"

Every pooled PostgreSQL connection on this node stayed busy for 30 seconds, so the database call gave up. Each
daemon's pool holds `2 × workers + 8` connections (see
[Shared PostgreSQL](cluster-operations.md#shared-postgresql)). Repeated lines usually mean slow or blocked queries
on the server: check the server for long-running transactions and locks. A single line during a burst of API calls
is harmless; the caller fails and the next call retries. Also check `PostgreSQL rollback failed, discarding the
connection` lines, which show connections dropped by the server.

### Job returned to pending with "Running on this node with no live worker; requeued by orphan sweep"

Every heartbeat interval each node (SQLite and PostgreSQL) checks its own running rows. A row is requeued when it
has been running for more than 120 seconds and no local worker, ffmpeg process or parked write holds it, for
example after a lost write during a database outage. The log shows
`Job N was running on this node with no live worker; orphan sweep requeued it`. The sweep never touches another
node's rows (stale-node recovery handles those) or a row re-claimed since it was checked. One such line after a
database outage is expected; repeated lines without an outage point to a worker bug worth reporting.

### Conversion produces larger output file

When a video re-encode comes out larger than its source, SMA-NG logs `[output-larger-than-input]` with both sizes.
If the re-encode was optional, it re-runs the job with the video stream copied (audio and subtitle handling are
unchanged) and keeps whichever of the copy and the re-encode is smaller, under the same output name. A re-encode is
optional when it was only chasing bitrate (`max-bitrate`, `crf-profiles`), the source codec is in `video-codec`, and
the bit depth does not change.

The fallback does not fire, and the larger re-encode is kept, when:

- the re-encode is required: a burned-in subtitle, `max-width` downscale, forced filter or HDR filter, `max-fps`,
  profile, level or pix-fmt limit, `force-reencode`, or an analyzer filter;
- the source codec is not in `video-codec` (for example XviD or AV1 converted to H.264);
- the source codec cannot be stream-copied into MP4 (VC-1/WMV, MS-MPEG4, RealVideo, Theora, FLV, or any AVI source).

If the copy run fails or is interrupted (including by SIGTERM), the larger re-encode is kept so the job still
produces an output. Only the copy run's own partial output is removed, and only a file written since the copy run
started. When the copy run writes to a different name (an in-place MP4 copy writes `name.mp4.mp4`), a file that
appears at the output name meanwhile is left alone. Such a file is not overwritten: the re-encode is restored under
a numbered name instead (for example `name.2.mp4`) and the log line names it. A failed copy run's stderr sidecar is
removed, because the job still succeeds.

If the copy turns out larger than the re-encode, the re-encode is kept and the copy is removed.

Both outputs pass the `[output-verify]` check. The re-encode is verified first; a re-encode that fails it fails the
job and no copy run starts. A copy output that fails the check is renamed to `<output name>.failed` and the verified
larger re-encode is kept. Same-family re-encodes (for
example HEVC to `hevc_qsv`) are also capped at the source bitrate estimate.

To make re-encodes smaller:

- Raise the quality number: `global-quality` on QSV, VAAPI and NVENC. A higher value gives a smaller file.
- Add a `max-bitrate` cap in `base.video`.
- Use `bitrate-ratio` to scale the target by source codec.
- Use `crf-profiles` for tiered targets based on the source bitrate.

### Subtitles show as "English (MOV_TEXT)" in Plex

- This is Plex reading the raw codec name. SMA-NG sets a title on subtitle streams — this is cosmetic.

### External .srt skipped with "no appropriate codecs found or embed disabled"

- For a text sidecar this usually meant the file is not UTF-8 (CP1252/UTF-16 are
  common); FFmpeg's decode failure made the image/text probe classify it as
  image-based, and with `codec-image-based` empty the file was dropped.
- SMA-NG now auto-detects sidecar encodings and passes `-sub_charenc`
  (log line `[sub-encoding-detect]`), so this skip should only appear for
  genuinely image-based or corrupt files. Re-queue the affected items to pick
  the subtitles up.

### Sonarr/Radarr not rescanning after a conversion

- Verify that the instance is referenced from a `daemon.routing[].services` rule whose `match` is a parent of the
  output file's directory (for example `services: [sonarr.main]`)
- Verify that `apikey` is correct and `rescan` is `true` on the `services.sonarr.<name>` instance
- Verify that the output file path starts with the `match` prefix of that rule
- A slow rescan no longer blocks the import: SMA waits up to 5 minutes (polling with backoff), logs the last
  command status (`failed`, `aborted`, `cancelled` and `orphaned` stop the wait early) and then still issues the
  import.
- When the rescan fails or times out, SMA logs `rescan command did not complete; retrying in 15s`, waits and
  issues one fresh rescan. The usual cause is several jobs on the same series or movie at once: Sonarr/Radarr
  merge their rescans into one command, and it fails with `FileNotFoundException` when another job moves a file
  during the scan. The retry normally succeeds once that move has finished.
- The log line `rescan command did not complete after retry; importing anyway` means the retry also failed.
  Check the Sonarr/Radarr log for the command's exception. A later rescan usually fixes the library record.
- `rescan_via_arr: Sonarr could not resolve series for <file> (tvdbId=...)` means none of the three lookups
  matched: the TVDB/TMDB id the trigger passed (`-tvdb` / `-tmdb`), Sonarr/Radarr's title parser on the file's
  basename, and the series/movie whose library `path` contains the file. Check that the file sits inside the
  series folder Sonarr/Radarr knows and that `base.path-mapping` is not needed. When this lookup fails Sonarr/Radarr
  keeps pointing at the pre-conversion file, deletes nothing on the next quality upgrade and the old converted file
  stays behind as a duplicate in Plex.

### Docker: "Read-only file system" errors

- Verify that every path FFmpeg writes to (output dir, temp dir, media mounts) is bind-mounted
  read-write into your SMA service in `docker/docker-compose.yml`
- The bundled compose file mounts `/opt/sma/config`, `/opt/sma/logs`, `/opt/sma/data`, `/mnt`, `/transcode` and
  `/recycle` by default. Extend `volumes:` for any additional paths your setup needs.
- FFmpeg ends with this error on the output side, so the fallback ladder stops at once instead of retrying (see
  [Hardware Acceleration](hardware-acceleration.md#when-the-ladder-stops)).

### Daemon doesn't start after restart

- Check `docker compose logs <service> --no-color | tail -50` for the error (the service is `sma-software`,
  `sma-intel`, `sma-nvidia` or the `-pg` variant of your profile)
- Verify that `config/sma-ng.yml` exists and is valid YAML
- Run `python daemon.py --smoke-test` to see which config fails to load

### "Janitor swept N files" — what does it mean?

If `logs/daemon.log` shows a recurring single-line JSON event like:

```json
{"event":"storage.janitor","swept_sma":3,"swept_smatmp":1,"swept_empty_mp4":0,"freed_bytes":4823040}
```

the storage janitor removed leftover transcode artefacts from
`base.converter.output-directory`. A small non-zero count is normal —
the janitor exists to reclaim space when ffmpeg or the daemon were
killed mid-job. A sustained high `swept_sma` / `swept_smatmp` rate
indicates the worker is crashing or being OOM-killed mid-transcode.

Counter-mirror: `sma_output_orphan_files_swept_total{node_id,kind}` —
plot `rate(sma_output_orphan_files_swept_total[1h])` per kind. The free-space
gauge `sma_output_dir_free_bytes` and its companion alerts are documented in
[`docs/metrics.md`](metrics.md#storage-instruments).

To disable the janitor (not recommended on hosts with active output
directories), set `daemon.storage-janitor-interval-seconds: 0` in
`sma-ng.yml`.

### Smoke test fails at startup

If `daemon.smoke-test: true` is set in `sma-ng.yml` (the default) or `--smoke-test` is passed:

- Check `logs/daemon.log` for `[FAIL]` lines showing which config raised an exception
- Common cause: a value with the wrong type or a typo (for example `force-rename: Truee`). Fix the value in the
  config.
- Run manually to see the output: `python daemon.py --smoke-test`
- Missing configs are skipped with `[SKIP]`. Create them with `mise run config:generate` or `mise run deploy:config`.

### `sma convert` says the daemon container is running but does not answer

`sma: the daemon container is running but does not answer at http://127.0.0.1:8585, so nothing was queued` (exit
`3`) means the `sma-ng` container is up but `/health` did not answer within 10 seconds. `sma` refuses to convert in
a throwaway container beside a running daemon, so the job queue stays the only place work runs.

- Run `sma daemon status` and `sma daemon logs` to see why the daemon is not answering.
- If the daemon listens on another port, run `sma daemon up --port N` once so `sma` remembers it.
- To convert anyway without the queue, pass `--local`; it competes with the daemon for the GPU and files.

---

## Config inspection and validation

If a job isn't behaving as expected and you want to know exactly what
config the daemon would resolve for it:

```bash
mise run config:show -- --profile rq --section video --diff
```

renders the effective `video` section after the `rq` profile overlay,
showing only the fields that differ from `base`. Useful for confirming a
profile carries only the deltas you expect.

For an even more concrete preview — the actual ffmpeg command line that
would run for a specific file — pass `--input`:

```bash
mise run config:show -- --profile rq --input /mnt/unionfs/Media/TV/.../episode.mkv
```

This probes the file, runs the same `generateOptions` path the daemon
uses, and prints the assembled ffmpeg command without transcoding.
Delegates to `manual.py -oo` so the output is byte-identical to what a
real job would invoke.

```bash
mise run config:validate
```

runs schema validation plus operator-facing checks: unknown config keys
(typo detection), encoder-only flag tokens leaking into encoder-agnostic
`codec-parameters` strings, routing references to undefined profiles or
services, missing service credentials, and per-encoder subblock alignment
warnings. Add `--strict` to fail on warnings (CI-friendly) or `--quiet`
for a summary-only line.

---

## Environment Variables

The daemon no longer reads `SMA_*` environment variables for runtime configuration. Use CLI flags for process-level options and `sma-ng.yml` for persistent daemon settings.
