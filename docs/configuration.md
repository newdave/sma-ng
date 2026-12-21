# Configuration Reference

Configuration lives in `config/sma-ng.yml` (YAML). Copy from
`setup/sma-ng.yml.sample` or generate it with
`mise run config:generate`. Use command-specific `-c/--config` flags where
available to load a different file.

INI-format configs and flat-shape YAML (top-level `converter:`, `video:` and so on) are not supported. Pointing
SMA-NG at either one fails at startup with an error that refers to this document. If you are coming from the
original sickbeard_mp4_automator, see the [Migration Guide](migration.md).

## Four-bucket layout

`sma-ng.yml` has exactly four top-level keys:

```yaml
daemon:    # daemon-only runtime settings (host, port, db-url, routing, ...)
base:      # default media-conversion settings (converter, video, audio, ...)
profiles:  # named per-section overlays applied on top of base
services:  # Sonarr, Radarr, Plex, Emby, Jellyfin and Autoscan instances, keyed by name
```

`manual.py` reads only `base`, `profiles` and `services`, and ignores the `daemon` block. The daemon reads
everything. All keys use kebab-case.

The daemon routes each job by its file path. Rules under `daemon.routing` map a path prefix to a profile name and to
the service instances to notify; the full semantics are in the [Daemon Mode reference](daemon.md#path-routing).
Example:

```yaml
daemon:
  routing:
    - match: /mnt/unionfs/Media/TV
      profile: rq
      services: [sonarr.main]
      recycle-bin: /mnt/nfs/Media/TV/.recycle
    - match: /mnt/unionfs/Media/TV/Kids
      profile: lq
      services: [sonarr.kids]
      recycle-bin: /mnt/nfs/Media/TV/.recycle
    - match: /mnt/unionfs/Media/Movies
      profile: rq
      services: [radarr.main]
      recycle-bin: /mnt/nfs/Media/Movies/.recycle
```

The longest matching prefix wins. A path that matches no rule falls through to `base` with no profile and no service
notification, unless `daemon.strict-routing` is set, in which case the job is refused.

A rule's `recycle-bin` overrides `base.converter.recycle-bin` (and any profile's override of it) for files under
`match`, so two library roots — Movies and TV above — keep separate recycle-bin directories even though they
share the `rq` profile. A rule that omits `recycle-bin` keeps whatever the resolved profile/base sets. The library
auditor recycles into the same per-path bin. A rule can share Radarr's or Sonarr's own recycle bin; see
[Recycle Bin Cleanup](daemon.md#recycle-bin-cleanup).

`daemon.routing` is the only place the daemon reads routes from. Service instances carry no `path` or `profile`
field in `sma-ng.yml`. If you deploy with `mise run deploy:config`, you instead declare `path` and `profile` (or a
`routes` list) on each service instance in `setup/local.yml`, and the task generates `daemon.routing` for you; a
`daemon.routing` block written in `setup/local.yml` only adds rules for plain folders that no service manages. See
the [deployment configuration reference](deployment.md#configuration).

The schema in `resources/config_schema.py` is the single source of truth for defaults and types, and pydantic
validates every key at load. Unknown keys are accepted but logged as `WARNING Unknown config key: <dotted.path>`, so
typos surface immediately; `mise run config:validate` reports them as well. `mise run config:sample` regenerates
`setup/sma-ng.yml.sample` from the schema, and the `config-sample-consistency` CI job keeps the committed sample in
step with it.

The daemon never reads `SMA_*` environment variables for runtime configuration. Daemon settings resolve from a CLI
flag, then `sma-ng.yml`, then the default.

Downloader integrations (SABnzbd, NZBGet, Deluge, qBittorrent, uTorrent) have no configuration block. They are shell
triggers under `triggers/`; see [Integrations](integrations.md).

---

## daemon

Daemon-only runtime settings. `manual.py` ignores this block. Resolution order is CLI flag, then `sma-ng.yml`,
then the default below. The daemon reads no `SMA_*` environment variables; the only exception is in the Docker
image, whose CMD shim maps `SMA_WORKERS` to `--workers` (see [Daemon Mode](daemon.md#environment-variables)). The full behavioural reference is in
[Daemon Mode](daemon.md).

| Option | Type | Default | Description |
| ---------------------------------- | -------------- | ----------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `host` | string | `0.0.0.0` | HTTP listen address |
| `port` | int | `8585` | HTTP listen port. Must be `1`-`65535`; other values fail validation |
| `workers` | int | `4` | Concurrent conversions per node. Must be `>= 1`; `0` or negative fails validation |
| `api-key` | string | unset | API authentication key |
| `username` / `password` | string | empty | Optional HTTP-basic credentials for the dashboard |
| `trusted-networks` | list | `[]` | Client networks (CIDR or single address, IPv4 or IPv6) that may call every endpoint without the API key or Basic credentials, judged by the TCP peer address. Lets browsers on a home LAN use the web UI without the key dialog. Empty keeps the key required for everyone. A `/0` prefix (`0.0.0.0/0`, `::/0`) is rejected at config load because it would trust every client. The effective set is logged at startup. See [Daemon Mode](daemon.md#authentication) for the Docker and cross-origin caveats |
| `allowed-hosts` | list | `[]` | Host names (no scheme, port, wildcard or IP address) that clients use to reach the daemon, such as `sma.example.lan` and the Docker service name `sma-ng` that Sonarr, Radarr, triggers and `sma` call. When set, a request allowed without a key (no auth configured, or a trusted network) must carry one of these, an IP address or `localhost` in its `Host` header, or it gets `403 Host not allowed`. Blocks DNS-rebinding attacks. Empty checks no `Host`. See [Daemon Mode](daemon.md#authentication) |
| `db-url` | string | unset | SQLite or PostgreSQL URL for job persistence (cluster mode requires PostgreSQL) |
| `ffmpeg-dir` | path | unset | Directory holding `ffmpeg`/`ffprobe`, prepended to `PATH` for each conversion |
| `node-id` | string | auto UUID | Stable cluster identity |
| `job-timeout-seconds` | int | `7200` | Kill the conversion's process tree after this many seconds and fail the job (`0` = no timeout); CLI `--job-timeout` overrides |
| `shutdown-grace-seconds` | int | `100` | Longest wait for in-flight jobs on shutdown or restart before they are killed and requeued (`0` = job timeout + 5 minutes, or 24 hours with no job timeout). Under Docker keep it below `STOP_GRACE_PERIOD` (default 2m): the effective drain on `docker stop` is the smaller of the two; `POST /shutdown`, `POST /restart` and SIGHUP wait the full grace |
| `heartbeat-interval` | int | `30` | Cluster (PostgreSQL) heartbeat cadence in seconds; CLI `--heartbeat-interval` overrides |
| `stale-seconds` | int | `120` | Seconds without a heartbeat before a node is declared stale and its running jobs requeued; CLI `--stale-seconds` overrides |
| `progress-log-interval` | int | `30` | Seconds between progress log lines (minimum `1`) |
| `smoke-test` | bool | `true` | Dry-run option generation against the loaded config at startup; exits `1` on failure |
| `recycle-bin-max-age-days` | int | `0` | Opt-in: delete recycle-bin media older than this many days. `0` (the default) never deletes by age |
| `recycle-bin-min-free-gb` | int | `0` | Opt-in: delete oldest recycle-bin media when free space drops below this many GiB. `0` (the default) never deletes for space pressure |
| `recycle-bin-interval-seconds` | int | `300` | Seconds between recycle-bin cleanup sweeps (minimum `60`) |
| `job-dedupe-window-seconds` | int | `21600` | Skip a path whose job completed within this many seconds (`0` = disabled); pending and running duplicates are always skipped |
| `job-retention-days` | int | `0` | Opt-in: delete finished jobs older than this many days, checked hourly. `0` (the default) keeps job history forever. A positive value permanently deletes job rows, but the lifetime job totals reported by `/stats` are kept; jobs inside the dedupe window are never deleted |
| `log-ttl-days` | int | `0` | Opt-in, cluster mode: delete log rows in PostgreSQL older than this many days. `0` (the default) keeps them forever. Ignored while log archiving is active (`log-archive-dir` set and `log-archive-after-days` above `0`); the archiver then removes rows |
| `node-expiry-days` | int | `0` | Opt-in, cluster mode: hard-delete offline nodes after this many days. `0` (the default) keeps node records forever |
| `log-archive-dir` | path | empty | Cluster mode: directory for gzipped JSONL log archives (empty = archival disabled) |
| `log-archive-after-days` | int | `7` | Cluster mode: move log rows older than this to `log-archive-dir` |
| `log-delete-after-days` | int | `0` | Opt-in, cluster mode: prune archive files older than this many days. `0` (the default) keeps archives forever |
| `storage-janitor-interval-seconds` | int \| null | `900` | Seconds between sweeps of leftover `*.sma` / `*.smatmp` / zero-byte `*.mp4` in `converter.output-directory`; `<=0`/`null` disables |
| `storage-janitor-max-age-seconds` | int \| null | `21600` | Minimum age before the janitor deletes a leftover file; `<=0`/`null` disables |
| `storage-clear-on-start` | bool | `false` | Opt-in: at startup remove leftover SMA temp files (`*.sma`, `*.smatmp`, zero-byte `*.mp4`, older than a minute) from `converter.output-directory`. Other files and sub-directories are never touched |
| `concurrency-budget` | int \| null | `workers` | Per-node capacity budget for `profiles.<name>.concurrency-cost` |
| `default-args` | list \| string | `[]` | Args prepended to every conversion |
| `media-extensions` | list | `.mkv .m4v .avi .mov .wmv .ts .flv .webm` | Extensions treated as media by scanning and `/browse` |
| `strict-routing` | bool | `false` | Refuse jobs whose path matches no `routing` rule |
| `scan-paths` | list | `[]` | Scheduled scans. Entries: `path`, `interval` (seconds, must be `>= 1`, default `3600`), `enabled`, `rewrite-from`, `rewrite-to` |
| `path-rewrites` | list | `[]` | Prefix substitutions (`from`, `to`) applied before routing. A prefix matches only at a directory boundary (`/mnt/tv` rewrites `/mnt/tv/x` but not `/mnt/tvshows/x`) |
| `routing` | list | `[]` | Path rules (`match`, `profile`, `services`, `recycle-bin`). `match` must not be empty or `/` (it would match every path and defeat `strict-routing`); an explicit glob catch-all such as `**` is still accepted. Every `profile` and every `<type>.<instance>` in `services` must exist, or the daemon refuses to start. `recycle-bin` overrides `base.converter.recycle-bin` for files under `match` (see [base.converter](#baseconverter) and [recycle-bin cleanup](daemon.md#recycle-bin-cleanup)). Routing rules, scan paths and path-rewrite targets also define the media roots (see below) |
| `config-watch.enabled` | bool | `true` | Reload the config automatically when the file changes |
| `config-watch.interval-seconds` | int | `5` | Polling interval (`0` disables the watcher) |
| `config-watch.debounce-seconds` | int | `2` | Quiet period after a change before reloading |
| `audit.*` | block | disabled | Library audit: `enabled`, `paths`, `interval-seconds`, `skip-dirs`, `concurrency`, `batch-size`, `claim-stale-seconds` (`batch-size` and `claim-stale-seconds` at least `1`), `dry-run`, `auto-fix.*`. See [Library Audit](library-audit.md#configuration-sma-ngyml) |

Values outside the documented ranges are rejected at load with a validation error naming the offending key.

**Media roots.** The daemon accepts a submitted path (`POST /jobs` and every `/webhook/*` endpoint) only when its
real path lies inside a configured media root: a `routing` match, a `scan-paths` entry, or either end of a
`path-rewrites` entry. A request for a path outside every root, including one that escapes through `..` or a symlink,
is refused with HTTP `403` and `Path is outside configured media roots`. A daemon with no roots configured accepts
any path. See [Daemon Mode](daemon.md) for details.

**Lifetime totals.** Deleting finished jobs (retention, `POST /cleanup`, or the dashboard) does not reset the job
counts: deleted `completed`, `failed` and `cancelled` rows are added to an archive that `/stats`, `/health` and the
`all` metrics window include.

---

## base.converter

| Option | Type | Default | Description |
| ------------------------------ | ------- | ----------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ffmpeg` | path | `ffmpeg` | Path to FFmpeg binary |
| `ffprobe` | path | `ffprobe` | Path to FFprobe binary |
| `threads` | int | `0` | FFmpeg threads (0 = auto) |
| `hwaccels` | list | `[]` | FFmpeg `-hwaccel` backends to enable (e.g. `qsv`, `cuda`). Auto-populated from `video.gpu` when empty |
| `hwaccel-decoders` | list | `[]` | Hardware decoders eligible for decoding (e.g. `hevc_qsv`). Auto-populated from `video.gpu` when empty |
| `hwdevices` | dict | `{}` | Device path per backend, e.g. `qsv: /dev/dri/renderD128`. Auto-populated from `video.gpu` when empty |
| `hwaccel-output-format` | dict | `{}` | `-hwaccel_output_format` per backend, e.g. `qsv: qsv`. Auto-populated from `video.gpu` when empty |
| `output-directory` | path | | Temporary output location (files moved back after) |
| `output-directory-space-ratio` | float | `0.0` | Required free space on `output-directory` as a multiple of the source size before a job starts (`0` = no gate; see [Daemon Mode](daemon.md#storage-management--output-directory-clear-on-start)) |
| `output-format` | string | `mp4` | Container format: `mp4`, `mkv`, `mov` |
| `output-extension` | string | `mp4` | Output file extension |
| `temp-extension` | string | | Temporary file extension during conversion |
| `minimum-size` | int | `0` | Minimum source file size in MB (0 = disabled) |
| `ignored-extensions` | list | `[nfo, ds_store]` | Extensions to skip |
| `copy-to` | path(s) | | Copy output to additional directories |
| `move-to` | path | | Move output to final destination |
| `delete-original` | bool | `true` | Delete source file after successful conversion |
| `recycle-bin` | path | | Copy original here before deleting (only when `delete-original = True`). Often a different mount than the source (e.g. an NFS share, so recycled media doesn't consume space inside a unionfs/mergerfs pool) — the copy is a plain `shutil.copy` dated when it was recycled (bins expire files by modification time), not a temp-file-then-rename, since nothing reads the destination concurrently and some filesystems/mounts don't reliably support a rename-into-place across them. If the copy fails, the original and its subtitle files are kept and a warning is logged. Overridable per library root via `daemon.routing[].recycle-bin` (see [Four-bucket layout](#four-bucket-layout)) |
| `process-same-extensions` | bool | `false` | Reprocess files already in output format |
| `bypass-if-copying-all` | bool | `false` | Skip conversion if all streams can be copied |
| `force-convert` | bool | `false` | Force conversion even if codec matches |
| `force-reencode` | bool | `false` | Re-encode the video stream instead of copying it, even when the codec is accepted (rebuilds GOP/keyframes); implies `process-same-extensions` |
| `post-process` | bool | `false` | Run post-process scripts |
| `wait-post-process` | bool | `false` | Wait for post-process scripts to finish |
| `detailed-progress` | bool | `false` | Append the raw FFmpeg progress line to the interactive (TTY) progress bar |
| `fallback-policy` | enum | `aggressive` | Recovery ladder when hardware transcoding fails. `aggressive` (default) walks `hw → hw_alt → sw_decode → full_sw`, so a HW failure always falls back through software decode *and* software encode before the job is surfaced as failed. `sw_decode_only` stops before the SW encoder swap; `hw_alt` stops before any SW step; `hw_only` surfaces the original FFmpeg error immediately with no retries. **Decode-side carve-out:** under `hw_alt` and `hw_only`, a failure classified `decoder_init_failed` (the hardware decoder can't handle the source codec — common with MPEG-4 ASP / XviD on Intel QSV) or `filter_init_failed` (the hardware filter graph aborts before the encoder opens) still earns one software-decode + hardware-encode retry, because that keeps the expensive encode on the GPU without violating the "no software encode" intent. The deprecated boolean `software-fallback` is auto-migrated (`true → aggressive`, `false → hw_only`). |
| `preopts` | list | | Extra FFmpeg options before input |
| `postopts` | list | | Extra FFmpeg options after codec options |
| `regex-directory-replace` | string | `[^\w\-_\. ]` | Regex of characters replaced when sanitising directory names; loaded for compatibility and not currently consumed by the pipeline |

FFmpeg 9.1 removed the global `-vsync` option and rejects numeric `-fps_mode` values: it accepts only `passthrough`,
`cfr`, `vfr` and `auto`. Write `postopts: [-fps_mode, passthrough]` (formerly `-vsync 0`), `cfr` (1), `vfr` (2) or
`auto` (-1). Existing configs keep working. SMA-NG rewrites them and logs a single-line `[fps-mode-legacy]` warning:

- `-vsync N` and numeric `-fps_mode N` become the named mode, and `-vsync cfr` becomes `-fps_mode cfr`.
- `drop` (discard timestamps) has no FFmpeg 9.1 equivalent and becomes `auto`, as does any unrecognised value.
- A `-vsync` or `-fps_mode` pair in `preopts` is invalid before the input. SMA-NG moves it to the output options ahead
  of `postopts`, so an explicit `postopts` value still wins, and applies the same rewrite and the `max-fps` rule.

Unquoted YAML numbers in `preopts` and `postopts` (`postopts: [-vsync, 0]`) are read as strings.

### Output naming and overwrite safety

SMA-NG never overwrites an existing file that is not the input it is replacing:

- If a file already exists at the final output name (for example `movie.mp4` next to a `movie.mkv` source) and it
  is not provably an earlier SMA-NG output of the same episode or movie (see below), the new output is numbered
  `movie.2.mp4` and a `[output-collision]` warning is logged. This applies with or without `temp-extension`. A
  leftover `temp-extension` file from an interrupted run is still removed when `delete-original` is on.
- With `delete-original: true` and an existing file at the final output name that is provably an earlier SMA-NG
  output of the same episode or movie, that file is replaced instead of numbered (`[output-replace-stale]` info
  line): an MP4 whose encoder tag (`©too`) starts with `SMA-NG:` and whose TMDB (or TVDB/IMDB) id atom matches the
  new output, plus season and episode for TV. The source file name does not matter, so a re-grab with a different
  release name still replaces the earlier output instead of growing a `name.N.mp4` trail. The old file is copied
  to `recycle-bin` first (if set); when that copy fails it is kept and the new output is numbered instead.
  Otherwise the new output is numbered and an INFO line `[output-collision-reason]` says why (`no SMA marker`,
  `identity not comparable`, `different episode`).
- With `output-directory` set and no `move-to`, the output is moved back next to the source. When the
  source has the same name (`movie.mp4` to `movie.mp4`) it is replaced only when `delete-original` is
  `true`, and only after a `recycle-bin` copy of the source succeeds (a no-op when `recycle-bin` is not
  set). A failed recycle copy keeps the source and restores the output as `movie.2.mp4` instead, with the
  INFO line `Not replacing input ...: recycle bin copy failed.`. With `delete-original: false` the
  original is kept and the output is restored as `movie.2.mp4`. An existing file at the restore name that
  is not the source follows the same earlier-SMA-NG-output replacement rule described above.
- Replacement needs tagging on (`tagfile`) and metadata found for the new output; without them the identity
  cannot be compared and outputs are numbered. Numbering done by `move-to` and by the bypass-copy-into-
  `output-directory` path is not covered by this replacement.

### Full-software fallback

Under `fallback-policy: aggressive`, the last `full_sw` rung swaps any hardware encoder for its software
equivalent: QSV, VAAPI, NVENC, VideoToolbox and V4L2 H.264/HEVC encoders become `libx264`/`libx265`, and
AV1 hardware encoders become `libsvtav1`. Hardware decode flags, device options (`-hwaccel*`,
`-init_hw_device`, `-filter_hw_device`, `-qsv_device`, `-vaapi_device`) and hardware filters are removed.
Hardware scalers (`vpp_qsv`, `scale_qsv`, `scale_vaapi`, `scale_cuda`, `scale_npp`) become `scale=W:H`,
hardware deinterlacers become `yadif`/`bwdif`, and other hardware-only filters are dropped. Hardware-only
`codec-parameters` (for example `-low_power 1`), NVENC presets/tunes and `global-quality` are not carried
over, so the software encoder uses its own defaults for those. The log line lists every rewrite. When the
source was decoded in software (no hardware decoder to strip), the ladder goes straight from the failed
hardware tier to `full_sw`.

---

## base.video

| Option | Type | Default | Description |
| --------------------------- | ------------ | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `codec` | list | `h265` | Video codecs in priority order. First is used for encoding, rest are copy-eligible |
| `gpu` | string | | Hardware acceleration backend: `qsv`, `vaapi`, `nvenc`, `vulkan`, `videotoolbox`, or empty for software |
| `max-bitrate` | int | `0` | Maximum video bitrate in kbps (0 = unlimited) |
| `min-bitrate` | int | `0` | Floor in kbps for computed VBR targets on streams being re-encoded. Prevents `bitrate-ratio` scaling from re-starving an already low-bitrate source. `0` disables. No effect on copied streams or on re-encodes using `global-quality` rate control. |
| `bitrate-ratio` | dict | | Scale source bitrate per codec: `hevc:1.0, h264:0.65` |
| `crf-profiles` | string | | Tiered bitrate targets by source bitrate. Format: `source_kbps:quality:target:maxrate` (comma-separated). Example: `0:22:3M:6M,8000:22:5M:10M`. Leave blank to use `bitrate-ratio` + `max-bitrate` instead. |
| `crf-profiles-hd` | string | | Same format as `crf-profiles`, applied to sources above 1080p height. Falls back to `crf-profiles` when empty. |
| `crf-profiles-uhd` | string | | Same format as `crf-profiles`, applied to 4K/UHD sources. Falls back to `crf-profiles-hd`, then `crf-profiles`, when empty. Malformed entries are skipped with a WARNING |
| `preset` | string | | Encoder preset: `ultrafast` to `veryslow` |
| `profile` | list | | Approved video profiles, e.g. `main`, `high`, `main10`. On a re-encode the first listed profile valid for the target codec family (H.264 or HEVC) and output bit depth wins; for an 8-bit output the direct sibling (`high10` -> `high`) is preferred. Names are emitted lowercase without spaces (`Main 10` -> `main10`); `constrained *` names are never emitted. No listed profile fits: no `-profile:v` is set. |
| `max-level` | float | | Maximum H.264/H.265 level (e.g., `5.2`) |
| `max-width` | int | `0` | Maximum output width (0 = no limit). On the QSV full-GPU pipeline the downscale is folded into the single `vpp_qsv` filter: the width is floored to even (it is a cap, never rounded up) and the height is derived from the source aspect ratio, so the picture is never stretched. Logged as `[adaptive-qsv-downscale]`. |
| `max-fps` | float | `0` | Highest output frame rate (0 = keep the source rate). A source more than 0.2 % faster is re-encoded at a standard rate of its own family that fits under the cap, frames dropped evenly by ffmpeg (`-r:v`), logged as `[video-max-fps]`. With `max-fps: 25`: 23.976, 24 and 25 fps are kept; 50 becomes 25; 29.97, 47.95 and 59.94 become 23.976 (24000/1001); 30, 48 and 60 become 24. Halving (50 to 25, 47.95 to 23.976) is clean; 29.97 or 59.94 to 23.976 drops frames unevenly, which can judder on motion, and telecined content is not inverse-telecined. Dolby Vision profile 5 is never re-encoded, so it keeps its rate. A non-CFR `-fps_mode`/`-vsync` in `postopts` contradicts the cap and is dropped with a warning. |
| `strip-dolby-vision` | bool | `false` | Remove Dolby Vision and keep the base layer (HDR10, HLG or SDR). Adds `-bsf:v dovi_rpu=strip=1` to HEVC and AV1 output, on copy and re-encode, which drops the RPU and the DOVI configuration record; HEVC also drops the profile 7 enhancement layer. Logged as `[strip-dolby-vision]`. Profile 5 (no base layer), a source without a DOVI configuration record, a copied stream that is neither HEVC nor AV1, or an FFmpeg without `dovi_rpu` (needs 7.1 or newer) keeps Dolby Vision with a warning. See [Troubleshooting](troubleshooting.md#strip-dolby-vision-dolby-vision-removed). |
| `pix-fmt` | list | | Pixel format whitelist |
| `dynamic-parameters` | bool | `false` | Pass HDR/color metadata to encoder |
| `prioritize-source-pix-fmt` | bool | `true` | Keep source pix_fmt if in whitelist |
| `filter` | string | | Custom FFmpeg video filter |
| `force-filter` | bool | `false` | Force re-encode when filter is set |
| `codec-parameters` | string\|list | | Encoder-agnostic FFmpeg flags (e.g. `-x265-params <opts>` for libx265, free-form fallback flags). Accepts a YAML list of flag fragments for readability; the schema joins entries with spaces. Encoder-specific flags belong under `base.video.qsv.codec-parameters` or `base.video.vaapi.codec-parameters` — anything QSV- or VAAPI-specific written here is automatically lifted into the right subblock by the migration shim. |
| `look-ahead-depth` | int | `0` | Look-ahead frames for rate control (QSV: `la_depth`). `0` = encoder default. SMA-NG auto-sizes `-extra_hw_frames` to `look-ahead-depth + 4` (floor `20`, cap `100`) to keep the device frame pool from running dry. |
| `extra-hw-frames` | int | `0` | QSV `-extra_hw_frames` pool size (input/device scope). `0` = auto: derived from `look-ahead-depth`. Any positive value overrides the auto-derived pool, clamped to ffmpeg's QSV ceiling of `100`. Profiles can override per path (`profiles.<name>.video.extra-hw-frames`). Only emitted when `gpu: qsv`. |
| `global-quality` | int | `0` | ICQ quality target for QSV encodes (lower = better, typical `21-25` for 1080p HEVC). `0` = codec default. Replaces the computed bitrate target when a re-encode is not bitrate-driven (see Bitrate Calculation); bitrate-driven re-encodes keep their VBR target and ignore this. `av1_vaapi` scales it ×5 onto the AV1 0-255 qindex (see the VAAPI bullet in Bitrate Calculation). |
| `b-frames` | int | `-1` | Number of B-frames. `-1` = encoder default. |
| `ref-frames` | int | `-1` | Number of reference frames. `-1` = encoder default. |

> **Encoder-flag safety:** When the active encoder is QSV, only `base.video.qsv.*` (plus the encoder-agnostic `codec-parameters`) is emitted to ffmpeg. When the active encoder is VAAPI (typically the `hw_alt` fallback tier), only `base.video.vaapi.*` is emitted. The other subblock is silently ignored. This means a QSV-only flag misplaced under `vaapi:` can never leak onto a `hevc_vaapi` command line — run `mise run config:validate` to catch the leak before it ships.
>
> **QSV preset:** `h264_qsv`, `hevc_qsv`, `vp9_qsv`, and `av1_qsv` accept the standard FFmpeg QSV preset names (`veryfast`, `faster`, `fast`, `medium`, `slow`, `slower`, `veryslow`). Earlier releases silently dropped any preset on these encoders; SMA-NG now passes them through. `slower` is the recommended QSV default — it costs little speed on Intel iGPUs and meaningfully improves quality.
>
> **GOP tuning for seeking / trick-play:** the keyframe interval (`-g`) is the
> dominant control over how precisely players can seek and how smoothly
> `4×`/`8×` fast-forward scans, because both jump keyframe-to-keyframe. `-g` is
> measured in *frames*, so the seek grid in seconds ≈ `g ÷ source-fps`. Anchor
> the value to your dominant source frame rate: for a film/TV library
> (≈24 fps), `-g 72` gives a ~3 s grid and `-g 144` a ~6 s grid; pick the
> frame count one tier *finer* than your target so higher-fps content stays at
> or below the target. A short closed GOP costs a few percent in size — a fair
> trade for responsive scrubbing on a media-server library. Do **not** add
> `-idr_interval begin_only`: it makes only the first I-frame a true IDR (the
> rest open-GOP CRA), which trims ~2–4 % size but leaves most GOP boundaries
> non-seekable on players that random-access only to IDR frames. Leaving it
> unset keeps QSV's default — every I-frame is a closed IDR random-access
> point. A short GOP does not hurt the B-pyramid: a 72-frame GOP still holds
> many `b-frames`-deep mini-GoPs. Because `codec-parameters` is a flat key,
> a profile that overrides it **replaces** the base string wholesale — restate
> every flag (e.g. `-strict -1`) you still want, not just `-g`.

---

## base.video.qsv

Per-encoder typed overlay for Intel QSV encoders (`hevc_qsv`, `h264_qsv`,
`av1_qsv`). The runtime reads from this block only when the active encoder
is QSV; the parallel `base.video.vaapi` block is ignored on the QSV path,
and vice versa. This is the "never pass wrong options to ffmpeg" guarantee:
a QSV-only flag in this block can never leak onto a `hevc_vaapi` command
line.

Use this for QSV-specific knobs (`extbrc`, `rdo`, ...) or to tune shared knobs (`low-power`,
`async-depth`) independently of VAAPI. Operators can also write per-encoder
overrides for the shared fields (`preset`, `b-frames`, etc.) here; unset
values inherit from `base.video.*` at runtime.

| Option | Type | Default | Description |
| ------------------ | ------ | ------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `preset` | string | `''` | Override `base.video.preset` for the QSV path. `''` inherits. |
| `codec-parameters` | string | `''` | Free-form QSV-only flag string appended to the assembled command line. Use for flags not exposed as typed fields below. |
| `low-power` | int | `-1` | `-low_power` flag value (`0` = VDENC quality path, `1` = fixed-function low-power). `-1` = don't emit (encoder default fires). |
| `async-depth` | int | `0` | `-async_depth` pipeline depth. `0` = don't emit. VDENC sweet spot is `4`; higher values can starve look-ahead. |
| `extbrc` | int | `-1` | `-extbrc` extended BRC toggle (`0`/`1`). `-1` = don't emit. `1` also applies to ICQ encodes (`global-quality`, no bitrate target); it is what makes `look-ahead-depth` work on `hevc_qsv`. Bitrate-target encodes always get `-extbrc 1`. |
| `b-strategy` | int | `-1` | `-b_strategy` adaptive B-frame strategy (`0`/`1`). `-1` = don't emit. |
| `adaptive-i` | int | `-1` | `-adaptive_i` (`0`/`1`). `-1` = don't emit. |
| `adaptive-b` | int | `-1` | `-adaptive_b` (`0`/`1`). `-1` = don't emit. |
| `p-strategy` | int | `-1` | `-p_strategy` (`0`/`1`). `-1` = don't emit. |
| `rdo` | int | `-1` | `-rdo` rate-distortion optimization (`0`/`1`). `-1` = don't emit. Quality win on slow presets; small perf cost. |
| `look-ahead-depth` | int | `0` | Override `base.video.look-ahead-depth` for QSV. `0` = inherit. |
| `extra-hw-frames` | int | `0` | Override `base.video.extra-hw-frames` (QSV surface-pool size) for the QSV path. `0` = inherit. |
| `global-quality` | int | `0` | Override `base.video.global-quality` (QSV ICQ target). `0` = inherit. |
| `b-frames` | int | `-1` | Override `base.video.b-frames` for QSV. `-1` = inherit. |
| `ref-frames` | int | `-1` | Override `base.video.ref-frames` for QSV. `-1` = inherit. |

> **Migration:** if you have a legacy `base.video.codec-parameters` string
> with QSV-only flags in it, the schema's migration validator automatically
> lifts those tokens into `base.video.qsv.codec-parameters` on load. The
> shape is value-preserving; operators are encouraged to write the typed
> shape directly going forward.

---

## base.video.vaapi

Per-encoder typed overlay for VAAPI encoders (`hevc_vaapi`, `h264_vaapi`,
`av1_vaapi`) used by the `hw_alt` fallback tier (see
`base.converter.fallback-policy`). When QSV encoding fails and the policy
permits `hw_alt`, SMA-NG swaps `hevc_qsv`/`h264_qsv`/`av1_qsv` for the same-vendor
VAAPI encoder while preserving the (working) QSV decoder via a zero-copy
`hwmap=derive_device=vaapi` bridge.

On that swap, QSV-only flags are dropped, and so are the QSV-tuned `-low_power` and `-async_depth` values, because
the same number can mean something different to the VAAPI encoder. Only the typed `video.vaapi.low-power` and
`video.vaapi.async-depth` fields (or the HDR equivalents) send those two flags to the VAAPI encoder. When the
configured encoder is VAAPI from the start (`gpu: vaapi`), `-low_power` and `-async_depth` in the encoder-agnostic
`codec-parameters` are kept.

Same operator promise as the QSV block: a VAAPI-only flag in this block
can never leak onto a non-VAAPI command line. Unset fields inherit from
`base.video.*` at runtime.

| Option | Type | Default | Description |
| ------------------- | ------ | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `preset` | string | `''` | Encoder preset override for the VAAPI tier. `''` inherits `base.video.preset`. |
| `codec-parameters` | string | `''` | Free-form VAAPI-only flag string appended to the assembled command line. |
| `rc-mode` | string | `''` | VAAPI rate-control mode (`VBR`, `CBR`, `CQP`). `''` = inherit from `codec-parameters` if `-rc_mode` is set there, otherwise the encoder default fires. |
| `compression-level` | int | `0` | `-compression_level` (VAAPI-specific quality/speed tuning). `0` = don't emit. |
| `low-power` | int | `-1` | `-low_power` for VAAPI (semantics differ from QSV's flag of the same name). `-1` = don't emit. |
| `async-depth` | int | `0` | `-async_depth` pipeline depth for VAAPI. `0` = don't emit. |
| `look-ahead-depth` | int | `0` | Override `base.video.look-ahead-depth` for VAAPI. `0` = inherit. Mapped to VAAPI's own look-ahead control where supported. |
| `global-quality` | int | `0` | Quality target for VAAPI. `0` = inherit. Translated to `-rc_mode CQP -qp <N>` because VAAPI has no direct equivalent of QSV's ICQ `-global_quality`; `av1_vaapi` gets `-rc_mode CQP -global_quality <N×5>` instead of `-qp`. |
| `b-frames` | int | `-1` | B-frame override. `-1` = inherit from `base.video.b-frames`. |
| `ref-frames` | int | `-1` | Reference frame override. `-1` = inherit from `base.video.ref-frames`. |
| `max-level` | float | `0.0` | Profile level cap override. `0.0` = inherit from `base.video.max-level`. |

`av1_vaapi` has no `-qp` option, so for it `global-quality` becomes `-rc_mode CQP -global_quality <N x 5>` on the
AV1 0-255 qindex scale instead.

> **VAAPI vs QSV flags.** `-low_power`, `-async_depth` and `-global_quality` are valid on both encoders.
> QSV takes quality as ICQ `-global_quality`. On `hevc_vaapi` / `h264_vaapi` use
> `-rc_mode CQP -qp <N>` for quality-targeted; `av1_vaapi` has no `-qp` and takes
> `-rc_mode CQP -global_quality <N x 5>` (0-255 qindex scale). For capped-VBR use `-rc_mode VBR
> -b:v <rate> -maxrate <max>`. Either write the encoder
> tunings as typed fields here and let the runtime translate, or stuff
> them into `codec-parameters` verbatim.

---

## base.hdr

Override video settings for HDR content (detected automatically).

| Option | Type | Description |
| ------------------ | ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `codec` | list | Video codec for HDR content |
| `pix-fmt` | list | Pixel format for HDR (e.g., `p010le`) |
| `space` | list | Color space. Default: `[bt2020nc]` |
| `transfer` | list | Transfer function. Default: `[smpte2084]` |
| `primaries` | list | Color primaries. Default: `[bt2020]` |
| `preset` | string | Encoder preset override for HDR |
| `profile` | string | Profile override for HDR |
| `codec-parameters` | string | Extra params for HDR encoding |
| `filter` | string | Video filter for HDR content |
| `force-filter` | bool | Force re-encode for HDR filter |
| `look-ahead-depth` | int | Look-ahead depth override for HDR encoding (default: `0`) |
| `extra-hw-frames` | int | QSV pool override for HDR encoding (default: `0` = inherit from `base.video.extra-hw-frames`). The larger of the two values wins so neither pipeline starves. |
| `global-quality` | int | ICQ quality target for HDR encodes (default: `0` = inherit from `base.video.global-quality`) |
| `b-frames` | int | B-frames override for HDR encoding (default: `-1` = encoder default) |
| `ref-frames` | int | Reference frames override for HDR encoding (default: `-1` = encoder default) |
| `max-bitrate` | int | HDR-only override of `base.video.max-bitrate` in kbps. `-1` (default) inherits the SDR cap; `0` disables the cap entirely so HDR remuxes copy through; positive values cap HDR independently. |

When the output is HDR (10-bit pix_fmt and `space`/`transfer`/`primaries` set), SMA-NG emits the configured first values as FFmpeg output flags so HDR-aware players (Plex, Apple TV, etc.) tag the stream correctly:

```text
-color_primaries <hdr.primaries[0]>   # e.g. bt2020
-color_trc       <hdr.transfer[0]>    # e.g. smpte2084 for HDR10, arib-std-b67 for HLG
-colorspace      <hdr.space[0]>       # e.g. bt2020nc
```

For HLG sources, set `transfer: [arib-std-b67]`. The flags are emitted regardless of encoder (qsv / vaapi / nvenc / software) and only on HDR output — HDR→SDR transcodes do not carry the tags forward.

---

## base.hdr.qsv

HDR-specific QSV overlay. Same field shape and semantics as
[`base.video.qsv`](#basevideoqsv) but unset values inherit from
`base.hdr.*` (not `base.video.*`). Use this to tune the QSV encoder
differently for HDR content (e.g. higher `look-ahead-depth`, different
`rdo` setting) without affecting SDR encodes.

---

## base.hdr.vaapi

HDR-specific overlay for the `hw_alt` fallback tier. Same field shape and
semantics as [`base.video.vaapi`](#basevideovaapi) but unset values inherit
from `base.hdr.*` (not `base.video.*`).

| Option | Type | Default | Description |
| ------------------- | ------ | ------- | ---------------------------------------------------------------------------------------------------- |
| `preset` | string | `''` | Encoder preset override for HDR VAAPI encodes. `''` inherits `base.hdr.preset`. |
| `codec-parameters` | string | `''` | Free-form VAAPI-only flag string appended to the assembled command line (HDR side). |
| `rc-mode` | string | `''` | VAAPI rate-control mode for HDR encodes (`VBR`, `CBR`, `CQP`). |
| `compression-level` | int | `0` | `-compression_level` for HDR. `0` = don't emit. |
| `low-power` | int | `-1` | `-low_power` for HDR VAAPI. `-1` = don't emit. |
| `async-depth` | int | `0` | `-async_depth` for HDR VAAPI. `0` = don't emit. |
| `look-ahead-depth` | int | `0` | HDR look-ahead override. `0` = inherit from `base.hdr.look-ahead-depth`. |
| `global-quality` | int | `0` | HDR quality target. `0` = inherit. Mapped to `-rc_mode CQP -qp <N>`; `av1_vaapi` gets `-rc_mode CQP -global_quality <N×5>` instead of `-qp`. |
| `b-frames` | int | `-1` | HDR B-frame override. `-1` = inherit. |
| `ref-frames` | int | `-1` | HDR reference frame override. `-1` = inherit. |
| `max-level` | float | `0.0` | HDR profile level cap override. `0.0` = inherit. |

---

## base.analyzer

Optional per-job planning layer for analyzer-assisted transcoding decisions.

It does **not** replace FFmpeg encoding or hardware acceleration. Instead, it provides the config, planner hooks, and preview surfaces that an analyzer backend can use before FFmpeg runs.

Current implementation scope:

- backend selection for analyzer runtime
- OpenVINO device selection including `CPU`, `GPU`, `NPU`, and composite selectors such as `AUTO:NPU,CPU`
- bounded recommendation plumbing in the planner for codec ordering, bitrate ceilings, presets, filters, and force-reencode decisions
- preview output integration via `manual.py -oo`

Current backend status:

- the OpenVINO backend currently validates runtime availability and requested device selection
- the current OpenVINO backend returns placeholder observations, so analyzer-driven recommendation payloads will usually be empty until richer model-backed inference is added
- `model-dir`, `cache-dir`, `max-frames`, and `target-width` are forward-compatible analyzer settings; they are reserved for richer model-backed inference as the backend grows
- if the backend is unavailable or a requested device such as `NPU` is missing, SMA-NG logs a warning and falls back to normal planning

| Option | Type | Default | Description |
| --------------------------- | ------ | ---------- | ------------------------------------------------------------------------------------------------------------- |
| `enabled` | bool | `false` | Enable analyzer-assisted planning |
| `backend` | string | `openvino` | Analyzer backend runtime. Current supported value: `openvino` |
| `device` | string | `AUTO` | OpenVINO target device selector. Valid examples: `AUTO`, `CPU`, `GPU`, `NPU`, `AUTO:NPU,CPU`, `MULTI:NPU,GPU` |
| `model-dir` | path | | Optional directory containing analyzer models (reserved for richer future inference) |
| `cache-dir` | path | | Optional cache directory for compiled analyzer artifacts |
| `max-frames` | int | `12` | Reserved sampling limit for future model-backed inference |
| `target-width` | int | `960` | Reserved downscale width for future model-backed inference |
| `allow-codec-reorder` | bool | `true` | Allow analyzer to reorder the configured video codec pool |
| `allow-bitrate-adjustments` | bool | `true` | Allow analyzer to change bitrate multipliers / ceilings |
| `allow-preset-adjustments` | bool | `true` | Allow analyzer to override encoder preset |
| `allow-filter-adjustments` | bool | `true` | Allow analyzer to add bounded FFmpeg filters such as deinterlace/crop/denoise |
| `allow-force-reencode` | bool | `true` | Allow analyzer to force re-encode when copy would otherwise be selected |

Example:

```yaml
base:
  analyzer:
    enabled: true
    backend: openvino
    device: AUTO:NPU,CPU
    model-dir: ""
    cache-dir: /var/cache/sma-openvino
    max-frames: 12
    target-width: 960
    allow-codec-reorder: true
    allow-bitrate-adjustments: true
    allow-preset-adjustments: true
    allow-filter-adjustments: true
    allow-force-reencode: true
```

### OpenVINO notes

- Install the optional runtime with `pip install -r setup/requirements-openvino.txt` or `pip install .[openvino]`
- If `device = NPU` (or `AUTO:NPU,...`) is configured and the runtime reports no NPU, SMA-NG logs a warning and falls back to normal planning instead of failing the entire job
- Analyzer recommendations are intentionally bounded and local to the current job; they do not mutate your saved `sma-ng.yml`

---

## base.audio

| Option | Type | Default | Description |
| --------------------------- | --------- | ---------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `codec` | list | `ac3` | Audio codecs in priority order. Matching streams are copied; others re-encoded to first |
| `languages` | list | | Language whitelist (ISO 639-3, e.g., `eng`). Empty = all |
| `default-language` | string | | Language assumed for unlabeled streams and preferred when choosing the default stream. Empty = none (falls back to the original language when known) |
| `first-stream-of-language` | bool | `false` | Keep only first stream per language |
| `include-original-language` | bool | `true` | Include original media language even if not in whitelist |
| `channel-bitrate` | int | `128` | Bitrate per channel in kbps (0 = auto) |
| `variable-bitrate` | int | `0` | VBR quality level (0 = disabled/CBR) |
| `max-bitrate` | int | `0` | Maximum audio bitrate in kbps |
| `max-channels` | int | `0` | Maximum audio channels (0 = unlimited, 6 = 5.1) |
| `filter` | string | | Custom FFmpeg audio filter |
| `force-filter` | bool | `false` | Force re-encode when `filter` is set |
| `profile` | string | | Audio codec profile (e.g. `aac_low`) |
| `sample-rates` | list[int] | `[]` | Allowed sample rates in Hz. A stream outside the list is re-encoded at the first entry. Empty = keep source |
| `sample-format` | string | | Force an FFmpeg sample format (e.g. `fltp`). Empty = encoder default |
| `copy-original` | bool | `false` | Copy original audio stream in addition to transcoded |
| `aac-adtstoasc` | bool | `false` | Apply AAC ADTS to ASC bitstream filter |
| `ignored-dispositions` | list | | Skip streams with these dispositions: `comment`, `hearing_impaired` |
| `unique-dispositions` | bool | `false` | One stream per disposition per language |
| `stream-codec-combinations` | list | | Identify duplicate streams by codec combo |
| `atmos-force-copy` | bool | `false` | Always copy Atmos tracks. In MP4 output a TrueHD Atmos track (unplayable in MP4 on most clients) is converted as usual and the TrueHD Atmos is copied directly after it, never as the default track; EAC3 Atmos is copied as-is |
| `force-default` | bool | `false` | Override source default stream |
| `universal-audio` | bool | unset | Shortcut for `universal.enabled`. When set it overrides `universal.enabled`, including inside a profile (`profiles.<name>.audio.universal-audio: false` turns the extra stream off for that profile) |
| `channel-filters` | dict | `6-2: pan=stereo\|...` | FFmpeg audio filter applied when downmixing, keyed `<in-channels>-<out-channels>` (e.g. `6-2`). A key not of that form logs a WARNING and is ignored |

### base.audio.sorting

| Option | Type | Description |
| ----------------- | ---- | -------------------------------------------------- |
| `sorting` | list | Sort order. Default: `[language, d.comment, map]` |
| `default-sorting` | list | Sort order for default stream selection. Default: `[d.comment, map]` |
| `codecs` | list | Codec priority for sorting. Default: empty |

Sort keys are listed in priority order: the first key decides the order and later keys only break ties.
With the default `[language, d.comment, map]`, streams in `languages` come first, in list order; within a language,
commentary goes last and the rest keep source order.

### base.audio.universal

Generates an additional stereo stream for device compatibility. Disabled unless `enabled: true` (or the
`audio.universal-audio: true` shortcut) is set.

| Option | Type | Default | Description |
| ------------------- | ------ | ------- | ------------------------------------------------------ |
| `codec` | list | `[aac]` | Codec(s) for the universal stream |
| `enabled` | bool | `false` | Create the extra universal stream |
| `variable-bitrate` | int | `0` | VBR quality level (`0` = CBR via `channel-bitrate`) |
| `filter` | string | | Custom FFmpeg filter for the universal stream |
| `profile` | string | | Codec profile for the universal stream |
| `force-filter` | bool | `false` | Force re-encode when `filter` is set |
| `channel-bitrate` | int | `128` | Bitrate per channel in kbps |
| `first-stream-only` | bool | `false` | Only add a universal stream for the first audio stream |

---

## base.subtitle

| Option | Type | Default | Description |
| --------------------------- | ------ | ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `codec` | list | `mov_text` | Subtitle codec for text-based subs. `mov_text` is MP4-only; if `converter.output-format` is `mkv` / `webm` and `codec` is left at the default, it is auto-substituted with `[srt]` at startup with a WARNING. Set the field explicitly to silence the substitution. |
| `codec-image-based` | list | | Codec for image-based subs (PGS, VobSub) |
| `languages` | list | | Language whitelist (ISO 639-3) |
| `default-language` | string | | Default for unlabeled subs (empty = none) |
| `first-stream-of-language` | bool | `false` | One subtitle per language |
| `burn-subtitles` | bool | `false` | Burn subtitles into video |
| `burn-dispositions` | list | `[]` | Only burn subs with these dispositions (empty = no disposition filter) |
| `embed-subs` | bool | `true` | Embed subtitle streams in output |
| `embed-image-subs` | bool | `false` | Embed image-based subs |
| `embed-only-internal-subs` | bool | `false` | Only embed subs from source (no external files) |
| `filename-dispositions` | string | `forced` | Comma-separated dispositions recognised in external subtitle filenames (e.g. `movie.en.forced.srt`) |
| `ignore-embedded-subs` | bool | `false` | Ignore subtitle streams already in the source: they are not copied and external-subtitle downloads treat the file as having none |
| `force-default` | bool | `false` | Override the source default subtitle stream |
| `unique-dispositions` | bool | `false` | One subtitle stream per disposition per language |
| `ignored-dispositions` | list | | Skip subs with these dispositions. `hearing_impaired` drops an SDH track only when the same language has a plain track that is kept (see below) |
| `encoding` | string | | Manual character-set override passed to FFmpeg as `-sub_charenc` for every subtitle source. Rarely needed: external sidecar files have their encoding auto-detected per file (see below), and the detected value wins over this global setting for that file. |
| `remove-bitstream-subs` | bool | `false` | Remove bitstream subtitle formats |
| `include-original-language` | bool | `false` | Include original language subs |
| `attachment-codec` | list | | Attachment codecs (e.g. `ttf` fonts) to copy into the output. Only honored on containers that support attachments (never MP4); empty (the default) drops all attachment streams. Image attachments (cover art) are always dropped. |

Only whitelisted stream types reach the output: the selected video stream, the
selected audio streams, and embedded subtitle streams. Everything else is
removed during conversion — data streams (timecode, `bin_data`), streams FFprobe
cannot classify or identify a codec for, cover-art / poster image streams
(`attached_pic`, or a still-image track an older repair demoted to a real
`mp4v` video stream), and attachment streams not selected by
`attachment-codec`. MP4/MOV output is written with `-write_tmcd 0`, so the
muxer never synthesises a timecode track either. Image-based subtitle streams are only embedded when
`embed-image-subs` is enabled and their codec is listed in `codec-image-based`;
otherwise they are dropped from the output (they may still be ripped to
external files or burned in, per the rip/burn settings). Cover art does not
count as a video stream: an audio-only file whose only "video" is an
`attached_pic` poster is rejected as an invalid source rather than transcoded.

External text sidecars (`.srt` and friends) are not always UTF-8 — release
groups commonly ship CP1252 or UTF-16 files. FFmpeg's subtitle decoder rejects
those ("Invalid UTF-8 in decoded subtitles text"), which previously made the
image/text probe misclassify the file as image-based and silently drop it.
SMA-NG now detects the encoding of each external subtitle file (UTF-8, UTF-16
BOM, CP1252/latin-1 fallback) and passes `-sub_charenc` for that source
automatically, logging `[sub-encoding-detect]` when a non-UTF-8 file is found.

**MP4 container filtering:** with `output-format: mp4`, embedded subtitles are limited to codecs the MP4
muxer can hold (`mov_text`, `dvd_subtitle`). Pool entries that can't be muxed (`srt`, `ass`, `webvtt`,
PGS, DVB) are skipped in favour of the next entry. Text subtitles with no usable entry are converted to
`mov_text`. Image subtitles with no usable entry are not embedded (they can't become text without OCR).
Look for `[adaptive-subtitle-container]` in the log.

### base.subtitle.sorting

| Option | Type | Default | Description |
| -------------- | ---- | ------- | -------------------------------------------------------------- |
| `sorting` | list | `[language, d.forced.d, d.default.d, d.comment]` | Sort order for selecting subtitle streams |
| `burn-sorting` | list | `[d.forced.d, d.default.d, d.comment, language]` | Sort order used to pick the stream to burn in |
| `codecs` | list | `[]` | Codec priority for sorting |

As for audio, the first sort key has the highest priority and later keys only break ties.

With `hearing_impaired` in `ignored-dispositions`, an SDH (hearing-impaired) track is kept when it is the only
subtitle in its language. It also counts as that language being present, so it does not relax `languages` to
"all languages". A plain image track counts as an alternative only when `embed-image-subs` keeps it.

`languages` is relaxed to "all languages" only when no subtitle in a listed language exists. A sidecar file next to
the input (for example `movie.en.srt`) counts, unless `embed-only-internal-subs` is set. So a file with only French
embedded subtitles and an English sidecar keeps English only, with English first.

### base.subtitle.cleanit

| Option | Type | Description |
| ------------- | ---- | ------------------------------------- |
| `enabled` | bool | Enable subtitle cleaning via cleanit |
| `config-path` | path | Custom cleanit config |
| `tags` | list | Cleanit tag sets: `default, no-style` |

### base.subtitle.ffsubsync

| Option | Type | Description |
| --------- | ---- | ---------------------------------- |
| `enabled` | bool | Enable subtitle sync via ffsubsync |

### base.subtitle.subliminal

| Option | Type | Description |
| ----------------------------------------- | ------ | ------------------------------------------------------------ |
| `download-subs` | bool | Download missing subtitles |
| `providers` | list | Subtitle providers: `opensubtitles` |
| `download-forced-subs` | bool | Download forced subtitle variants |
| `include-hearing-impaired-subs` | bool | Include HI subs in downloads |
| `auth.opensubtitles` / `auth.tvsubtitles` | string | `user:password` credentials per provider (empty = anonymous) |

---

## base.metadata

| Option | Type | Default | Description |
| ---------------------- | ------------ | ------- | ------------------------------------------------------------------------------------------------ |
| `relocate-moov` | bool | `true` | Move moov atom to file start (streaming optimization) |
| `full-path-guess` | bool | `true` | Use full file path for guessit metadata matching |
| `tag` | bool | `true` | Enable TMDB metadata tagging |
| `tag-language` | string | `eng` | Language for TMDB metadata |
| `sanitize-disposition` | string\|list | | Dispositions (e.g. `comment`, `default`) cleared on every stream; comma-separated string or list |
| `strip-metadata` | bool | `false` | Remove existing metadata before tagging |
| `keep-titles` | bool | `false` | Preserve original stream titles |

Cover art is always stripped. SMA never embeds artwork, and every conversion, tag and repair pass removes existing
cover art (MP4 `covr` atoms, attached-picture streams, still-image tracks that an older repair demoted to a real
`mp4v` video stream, and image attachments such as `cover.jpg` in MKV). A still-image stream is only treated as the
picture when the file has no other video. Data streams and unknown streams are dropped by the same passes. Font
attachments selected by `attachment-codec` are kept. `download-artwork` has been removed; if it is still in your
config it is ignored and reported as an unknown key.

To strip cover art from media already in a library, run a tag-only pass over it:

```bash
python manual.py -i /path/to/library -a -to
```

Files with a metadata match are re-tagged without artwork. Files without a match are remuxed only if they contain
cover art, and their other tags are left unchanged.

---

## base.naming

| Option | Type | Default | Description |
| --------------------- | ------ | ------------------- | -------------------------------------------------------------- |
| `enabled` | bool | `false` | Rename output files using the templates below after conversion |
| `tv-template` | string | TRaSH Sonarr `default` standard format | Template for standard (weekly) TV episodes |
| `tv-airdate-template` | string | TRaSH Sonarr `default` daily format | Template for air-date (daily) TV episodes |
| `movie-template` | string | TRaSH Radarr `plex-tmdb` format | Template for movies; keeps `{tmdb-N}` and `{edition-X}` tags |

The defaults are the TRaSH Guides formats that Recyclarr's `media_naming` presets (Sonarr `default`, Radarr
`plex-tmdb`) sync to the arrs, so a file SMA renames gets the name Sonarr/Radarr would give it:

```text
Deadpool 2 (2018) {tmdb-383498} - [Bluray-2160p][EAC3 Atmos 7.1][HDR10][x265]-hallowed.mp4
The Bear (2022) - S01E01 - System [WEBDL-1080p][EAC3 5.1][h264]-NTb.mp4
```

If the arrs use another naming preset, copy their episode and movie formats (Settings > Media Management) into
these keys. Templates use the arr token syntax: text between `{` and the token name, or between the name and `}`,
is written only when the token has a value, so `{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}` renders
`[EAC3 7.1]` or nothing. `{[Custom Formats]}` and `{[MediaInfo 3D]}` always render empty.

Naming data comes from the matching Sonarr/Radarr instance's parse API when
the file path falls under a configured `services.*` path, with FFprobe,
guessit, and TMDB as fallbacks. `{Quality Full}` is the arr quality name (`Bluray-2160p`, `WEBDL-1080p`).
`{MediaInfo VideoDynamicRangeType}` comes from the probed output: `HDR10`, `HDR10Plus`, `HLG`, `DV`, `DV HDR10` or
`DV HLG`. When the arr API does not supply them, the release source and release group come
from the input (or original) filename via guessit, spelled like the arr quality names (`Bluray`, `WEBDL`, `2160p`).
The video codec token written in that name (for example
`h264`) is kept only when the video stream is copied; a re-encode is named `x264`/`x265`.

Movie templates may use the Plex/Radarr tags `{tmdb-{TmdbId}}` and `{edition-{Edition Tags}}`. They render as
`{tmdb-693}` and `{edition-Remastered}`, and vanish when the id or edition is unknown. The TMDB id comes from the
TMDB tag data or Radarr; the edition comes from Radarr or the release name via guessit. A custom `movie-template`
that lacks these tags drops them from renamed files.
A title that already ends in its own year is not given the year twice, and a year in the title is kept when the
year field is missing or differs.

`tv-airdate-template` is used instead of `tv-template` when the episode is
air-date based: the episode number is 0, Sonarr reports the series type as
`daily`, the episode number had to be recovered by air-date matching, or —
only when the series type is unknown — TMDB has no episode at the
arr-supplied number and the source filename carries an air date. Series that
Sonarr affirms as `standard` or `anime` always keep `tv-template`, even when
an episode is genuinely titled "Episode N". Daily shows (late-night, news) use per-season episode
numbers that differ between Sonarr and TMDB, so SxxExx names would not be
matchable on re-import; the air date is the only identifier both sides agree
on. Air dates are recognized in filenames with `-`, `.`, `_`, or space
separators (for example `2026-09-16` or `Show.2026.09.16`). Air-date
recovery searches the arr-supplied season first and then the TMDB season
whose date range contains the air date, so tags and titles resolve even
when Sonarr and TMDB disagree on the season number (common late in a
daily show's broadcast year).

---

## base.permissions

| Option | Type | Default | Description |
| ------- | ----- | ------- | --------------------------- |
| `chmod` | octal string | `0664` | File permissions for output. Three or four octal digits; `mode` is accepted as an alias. A bare YAML integer such as `664` is read as those octal digits. An invalid string logs a warning and falls back to `0664` |
| `uid` | int | `-1` | Owner UID (-1 = no change) |
| `gid` | int | `-1` | Group GID (-1 = no change) |

---

## profiles

Named overlays applied on top of `base` (deep-merged; see below). Sections the
profile does not mention pass through unchanged. Profiles are applied
either via `manual.py --profile <name>` or auto-resolved from a
`daemon.routing[].profile` field for a given input path.

```yaml
profiles:
  rq:
    video:
      codec: [h265]
      max-bitrate: 8000
    audio:
      codec: [ac3, aac]
  lq:
    video:
      codec: [h264]
      max-bitrate: 3000
      preset: fast
    audio:
      codec: [aac]
      max-channels: 2
```

Profiles deep-merge nested blocks. Only the keys a profile sets are applied, at every depth: a profile that
sets just `video.qsv.low-power` keeps `async-depth` and `codec-parameters` from `base.video.qsv`; the same
holds for `video.vaapi`, `hdr.qsv`, `hdr.vaapi`, `audio.sorting`, `audio.universal`,
`subtitle.subliminal.auth`, and dict-valued keys such as `audio.channel-filters` and `video.bitrate-ratio`
(a profile's `6-2` entry replaces base's `6-2` but keeps base's other pairs). Scalars and lists replace the
base value wholesale, so a profile that sets `video.codec-parameters` (a plain string) or `video.codec` (a list)
must restate everything it wants to keep. Sections the profile omits inherit from `base` untouched.

The `audio.universal-audio` shortcut works inside a profile: `profiles.<name>.audio.universal-audio: false`
disables the extra stream for that profile even when `base.audio.universal.enabled` is `true`.

### profiles.\<name\>.max-concurrent and max-concurrent-per-node

Optional caps on the number of jobs with this profile that may run
simultaneously. Enforced at claim time by the daemon's `claim_next_job`
against the live `jobs` table — when a cap is reached a pending job with
this profile is skipped until a running peer finishes.

| Key | Type | Default | Notes |
| ---------------- | ---- | ----------- | ---------------------------------------------------------------------- |
| `max-concurrent` | int | unlimited | `null` or `<=0` disables the cap. Counted across every daemon node. |
| `max-concurrent-per-node` | int | unlimited | `null` or `<=0` disables the cap. Counted only among the jobs running on the claiming node. |

With `max-concurrent: 1` one job of the profile runs across the whole
cluster; with `max-concurrent-per-node: 1` each node runs one. Both caps
compose — the tighter wins.

Typical use is the 4K HDR profile (`hq`), where running multiple
transcodes in parallel saturates the GPU encoder and chews through the
output filesystem faster than the storage janitor can sweep it:

```yaml
profiles:
  hq:
    max-concurrent: 1
    video:
      max-bitrate: 18000
```

### profiles.\<name\>.requires-gpu

Optional hardware requirement for a profile. It names one backend (`nvenc`, `qsv`, `vaapi`, `vulkan` or
`videotoolbox`) and an unknown name is rejected when the config loads. Unset (the default) means any node.

```yaml
profiles:
  hq:
    requires-gpu: qsv
```

A node claims a job of this profile only when its startup check of that backend passed, so `hq` jobs never run on a
node without a working QSV encoder. The requirement is never inferred from `video.gpu`: a profile that names no
hardware keeps its software fallback and runs on every node. The job's profile is its request profile, or the
`--profile` in its arguments for jobs queued before that column existed.

A pending job that no `online`, approved node with workers can run stays pending: it is not failed, and the
authenticated `/status` counts it in `pending_unrunnable`. A capable node that is offline, paused or draining leaves
the job pending and does not count as able to run it. See [Hardware matching](daemon.md#hardware-matching) and
[Hardware acceleration](hardware-acceleration.md).

### profiles.\<name\>.concurrency-cost + daemon.concurrency-budget

`max-concurrent` and `max-concurrent-per-node` enforce a hard per-profile
slot count. Pair them (or replace them) with the **weighted-budget scheduler** when you want
profiles to share a single per-node encoder-capacity ceiling:

| Key | Where | Type | Default | Notes |
| ---------------------------- | ------------ | ---- | ---------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `concurrency-cost` | per profile | int | `1` | Weight this profile carries against the budget. `<=0` is treated as `1`. |
| `daemon.concurrency-budget` | per node | int | `daemon.workers` | Per-node ceiling. `null` / `<=0` resolves to `workers` so a zero-config install behaves identically to a no-budget deployment. |

Semantics: the `concurrency-cost` of every job running **on the claiming
node** is summed; jobs on other nodes do not count, so every node has the
full budget. A new claim is refused when `sum + this_job.cost > budget`. The advisory
lock that serialises per-profile cap counting (see
`docs/daemon.md` → "Profile concurrency caps") also serialises the
cost-sum, so two concurrent claims can't both pass the budget check
on the same available slot.

Both gates compose — the tighter wins. Use `max-concurrent` (cluster-wide)
or `max-concurrent-per-node` for caps that are *not* encoder-driven (e.g. "never two hq because the
output-disk janitor can't keep up"); use `concurrency-cost` +
`concurrency-budget` for the encoder-bandwidth share. They live side by
side on the same profile.

Example for a 3-worker Meteor Lake node where one 4K transcode equals
the encoder load of three 1080p HEVC slower-preset transcodes or six
1080p VDENC speed-first transcodes:

```yaml
daemon:
  workers: 3
  concurrency-budget: 6        # per-node encoder-capacity ceiling

profiles:
  hq:
    max-concurrent: 1          # hard secondary ceiling
    concurrency-cost: 6        # 1 hq saturates the budget
  rq:
    concurrency-cost: 2        # 3 rq fills the budget
  lq:
    concurrency-cost: 1        # 6 lq fills the budget (capped at workers=3)
```

Misconfiguration is caught at startup: if any profile's
`concurrency-cost` exceeds the effective budget, the daemon refuses
to start with a structured error naming the offending profile and
both values (`profiles.<name>.concurrency-cost=<N> exceeds the
effective daemon concurrency budget (<M>)`).

### profiles.\<name\>.priority-weight

`max-concurrent`, `max-concurrent-per-node` and `concurrency-cost`
decide *which* jobs are claimable. `priority-weight` decides *what order* the claimable ones
get picked up in. Defaults to `0` (no bias); positive values pull a
profile forward in the queue, negative values push it back.

| Key | Type | Default | Notes |
| ----------------- | ---- | ------- | --------------------------------------------------------------------------- |
| `priority-weight` | int | `0` | Added to the per-row `jobs.priority` column at claim ORDER BY time. |

The composition rule is:

```text
effective claim ordering =
  (jobs.priority + profiles.<name>.priority-weight) DESC, created_at ASC
```

Worked example for sma-master where the operator wants kids content
to drain ahead of regular-quality content, and 4K rips to wait until
last:

```yaml
profiles:
  hq:
    priority-weight: -10        # push 4K to the back of the queue
  lq:
    priority-weight: 5          # claim kids content first
```

With these settings AND three pending jobs (one per profile, all
default `jobs.priority=0`), the claim order is `lq` (effective 5) →
`rq` (effective 0) → `hq` (effective -10).

The per-row `jobs.priority` column (adjustable via the dashboard's
▲/▼ buttons or `POST /jobs/<id>/priority`) is a *finer* override.
With `hq.priority-weight: -10`, a single hq job whose row-priority
was bumped to `+20` lands an effective priority of `+10` — beating
every default-weight peer regardless of profile.

Weight composes only with ordering, never with eligibility. A
high-weighted profile that is at-cap (`max-concurrent` or
`max-concurrent-per-node`) or over-budget
(`concurrency-cost > budget - Σ running on this node`) is still
skipped until a running peer finishes.

---

## services

Every service type is a map keyed by instance name. Instances have no `path` or `profile` field: the path and
profile come from the `daemon.routing` rules that reference `<type>.<instance>`.

### Shared defaults (`_defaults`)

Each service type accepts a reserved `_defaults` entry whose keys are merged under every sibling instance
(per-instance values win). `_defaults` is consumed at load and never appears as an instance:

```yaml
services:
  sonarr:
    _defaults:
      rescan: true
      force-rename: false
    main:
      url: http://sonarr.example.com:8989
      apikey: abc123
    kids:
      url: http://sonarr-kids.example.com:8989
      apikey: def456
      rescan: false
```

---

## services.sonarr / services.radarr

Each service type is a map keyed by instance name. The instance name is
referenced from `daemon.routing[].services` as `<type>.<instance>`, for example
`sonarr.kids` or `radarr.4k`. The path an instance serves comes from the routing
rules that reference it. One instance can serve any number of routing rules, so
several library paths (each with its own profile) can point at the same
Sonarr or Radarr server without duplicating the instance.
When deploying via `mise run deploy:config`, declare those paths as a
`routes:` list on the instance in `setup/local.yml` and the rules are
generated for you (see the
[deployment configuration reference](deployment.md#configuration)).

| Option | Type | Default | Description |
| ------------------- | ------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `url` | string | required | Full base URL including scheme and port (e.g. `http://sonarr.local:8989`). Must be `http://` or `https://` with a host (`sonarr:8989` is rejected); keep IPv6 hosts in brackets. A missing port falls back to the scheme default, `80` or `443` |
| `apikey` | string | | API key |
| `path-mapping` | string | | Map SMA-NG paths to the paths Sonarr/Radarr sees (`local=remote`, comma-separated); used to find the series and file record for the rescan and `--arr-rename` |
| `force-rename` | bool | `false` | After import, trigger Sonarr/Radarr's own RenameFiles command. When enabled, SMA's naming templates are skipped and the arr instance applies its configured naming format instead. Requires `rescan = true`. |
| `rescan` | bool | `true` | Trigger library rescan after processing |
| `block-reprocess` | bool | `false` | Prevent reprocessing same-extension files |
| `in-progress-check` | bool | `true` | Wait for in-progress scans before rescanning |

```yaml
services:
  sonarr:
    main:
      url: http://sonarr.example.com:8989
      apikey: abc123
    kids:
      url: http://sonarr-kids.example.com:8989
      apikey: def456
  radarr:
    main:
      url: http://radarr.example.com:7878
      apikey: ghi789
    4k:
      url: http://radarr-4k.example.com:7878
      apikey: jkl012
```

Hook each instance into routing:

```yaml
daemon:
  routing:
    - match: /mnt/unionfs/Media/TV
      services: [sonarr.main]
    - match: /mnt/unionfs/Media/TV-Kids
      services: [sonarr.kids]
    - match: /mnt/unionfs/Media/Movies
      services: [radarr.main]
    - match: /mnt/unionfs/Media/Movies/4K
      services: [radarr.4k]
```

A service instance that no routing rule references is still loaded, but it has no path, so it is never selected by
a path match and receives no automatic notification.

Validation: every `<type>.<instance>` reference in routing must resolve
to an existing entry in `services.<type>.<instance>`. A typo
(`sonarr.kid` vs `sonarr.kids`) fails fast at startup.

---

## services.plex

Plex instances follow the same map-by-name shape. Every instance with `refresh` or `plexmatch` enabled is
used after a conversion. Plex instances are not selected by routing path. Instances with both options off are
ignored.

| Option | Type | Default | Description |
| ------------------------- | ------ | -------- | ------------------------------------------------------------------------------ |
| `url` | string | required | Full base URL including scheme and port (e.g. `http://plex.local:32400`). Must be `http://` or `https://` with a host; a missing port falls back to `32400` |
| `token` | string | | Plex authentication token |
| `refresh` | bool | `false` | Trigger library refresh after processing |
| `ignore-certs` | bool | `false` | Skip SSL certificate verification |
| `path-mapping` | string | | Map SMA-NG paths to Plex library paths (`local=remote`, comma-separated) |
| `plexmatch` | bool | `true` | Write `.plexmatch` files for matched media |
| `username` / `servername` | string | | Legacy username/password auth fields, kept so older configs load without warnings |

```yaml
services:
  plex:
    main:
      url: http://plex.example.com:32400
      token: xxxxxxxxxxxxxxxxxxxx
      refresh: true
```

---

## services.emby / services.jellyfin

Media-server refresh after conversion (`POST /Library/Media/Updated`).

| Option | Type | Default | Description |
| -------------- | ------ | -------- | ---------------------------------------------------------------------------------------- |
| `url` | string | required | Full base URL including scheme and port. Must be `http://` or `https://` with a host; a missing port falls back to `8096` |
| `apikey` | string | | API key (`token` is accepted as an alias on Jellyfin) |
| `refresh` | bool | `false` | Trigger a library refresh after processing |
| `ignore-certs` | bool | `false` | Skip SSL certificate verification |
| `path-mapping` | string | | Map SMA-NG paths to server library paths (`local=remote`, comma-separated) |
| `enabled` | bool | `true` | Set `false` to keep the instance defined but inactive |

---

## services.autoscan

Notifies an [Autoscan](https://github.com/Cloudbox/autoscan) instance, including forwarding Sonarr/Radarr webhooks.

| Option | Type | Default | Description |
| --------------- | ------ | -------- | ---------------------------------------------------------------------------------------- |
| `url` | string | required | Full base URL of Autoscan. Must be `http://` or `https://` with a host; a missing port falls back to `3030` |
| `username` | string | | HTTP basic-auth user |
| `password` | string | | HTTP basic-auth password |
| `path-mapping` | string | | Map SMA-NG paths to Autoscan paths (`local=remote`, comma-separated) |
| `ignore-certs` | bool | `false` | Skip SSL certificate verification |
| `enabled` | bool | `true` | Set `false` to skip this instance |
| `sonarr-trigger` | string | `sonarr` | Autoscan trigger name Sonarr webhooks are forwarded to (`/triggers/<name>`) |
| `radarr-trigger` | string | `radarr` | Autoscan trigger name Radarr webhooks are forwarded to |

---

## Downloader integrations

Downloader integration (SABnzbd, NZBGet, Deluge, qBittorrent and uTorrent) works only through the shell scripts
under `triggers/`. There is no corresponding block in `sma-ng.yml`. See [Integrations](integrations.md) for the
trigger setup.

---

## Processing Pipeline

### Video Decision Tree

1. Source codec in allowed list → **copy** (unless overridden by bitrate/width/level/profile/filter)
2. Bitrate exceeds `max-bitrate` (after `bitrate-ratio` scaling) → **re-encode**
3. Width exceeds `max-width` → **re-encode + downscale**; frame rate exceeds `max-fps` → **re-encode at `max-fps`**
4. Level exceeds `max-level` → **re-encode**
5. Profile not in whitelist → **re-encode**
6. Burn subtitles enabled → **re-encode**
7. Otherwise → **copy**

### Bitrate Calculation

1. `estimateVideoBitrate()` computes source video bitrate from container total minus audio
2. `bitrate-ratio` scales the estimate per source codec (e.g., H.264 at 0.65x for HEVC target)
3. `crf-profiles` selects CRF/maxrate/bufsize tier based on scaled bitrate. A matched tier only forces a re-encode
   when its target is below the source estimate; otherwise it is ignored.
   A same-codec-family re-encode is capped at the source estimate.
4. `max-bitrate` caps the final result. When the source exceeded it (the cap forced the re-encode), the cap
   becomes the average target and the VBV `maxrate` is 1.5x the cap (`bufsize` 2x that), so complex scenes can
   peak above it. When the re-encode happened for another reason, `max-bitrate` stays the `maxrate` ceiling.
   With `max-level` set, an HEVC encode's `maxrate` and `bufsize` are clamped to that level's Main-tier limit
   (e.g. 60000k at 5.2, 20000k at 4.1), never below the bitrate target (`[video-level-vbv]`).
5. Rate-control selection: if the re-encode was **not** bitrate-driven (steps 2–4 did not force it) and
   `global-quality` is set, the bitrate target — and the VBV `maxrate`/`bufsize`, which would otherwise
   flip QSV into QVBR with no target — are dropped in favour of ICQ (`[icq-rate-control]`);
   otherwise `min-bitrate` (if set) raises any remaining VBR target to the floor, lifting `maxrate`/
   `bufsize` with it (`[video-min-bitrate]`). On the software-encoder tier (libx264/libx265) the ICQ
   path falls back to the encoder's default CRF since `global-quality` is a hardware-encoder option.
6. Unknown source bitrate: when neither the container nor the video stream reports a usable bitrate (missing, or
   negative after subtracting assumed audio), steps 1-4, `crf-profiles` and the same-family clamp are skipped. No
   bitrate target is set and the encode runs at constant quality instead of failing. `video.debug` gains
   `.bitrate-unknown` (`[video-bitrate-unknown]`); the marker never blocks the copy fallback. Per encoder family:
   - Capped CRF (only libx264, libx265 and VideoToolbox on Apple Silicon): `max-bitrate`, `hdr.max-bitrate` and the
     analyzer ceiling still apply as VBV `maxrate`/`bufsize`. libx264/libx265 use their default CRF; VideoToolbox
     uses constant quality `-q:v 65`.
   - Every other encoder drops VBV, so these caps do **not** apply. libvpx-vp9 and libaom-av1 reject `maxrate`
     without a bitrate at encoder init; QSV picks QVBR and fails init; NVENC, VAAPI and SVT-AV1 ignore it.
   - Software VP9/AV1 (libvpx-vp9, libaom-av1, SVT-AV1, rav1e): the encoder's default CRF.
   - QSV (`-global_quality`): ICQ at `global-quality` (or the encoder default).
   - NVENC and VAAPI: constant QP (`-qp`). H.264/HEVC default 23 (0-51 scale). `av1_nvenc` defaults to 110 on the
     AV1 0-255 qindex scale (about CRF 25-30). `av1_vaapi` has no `-qp`: it gets `-rc_mode CQP -global_quality`,
     with `global-quality` multiplied by 5 onto the qindex scale (22 becomes 110), or 110 when unset.
   - Encoders with no usable quality mode: `h264_v4l2m2m`, `hevc_v4l2m2m`, `mpeg4` (divx), `libtheora`, `h263`,
     `flv`, `mpeg1video`, `mpeg2video`, and VideoToolbox on Intel (x86_64 FFmpeg has no `-q:v`). They get a
     fallback bitrate by output height (2160p 20000k, 1440p 10000k, 1080p 6000k, 720p 3000k, smaller 1500k). The
     fallback never exceeds `max-bitrate` (`[video-bitrate-fallback]`), and `min-bitrate` still raises it to the
     floor (`[video-min-bitrate]`).

When `base.analyzer` is enabled, the analyzer may additionally:

1. reorder the configured codec pool before copy/transcode selection
2. scale the planned bitrate with `bitrate_ratio_multiplier`
3. apply a stricter bitrate ceiling than `base.video.max-bitrate`
4. append bounded filters and force re-encode when those filters require it

### Preview Output (`manual.py -oo`)

The JSON preview includes an `analyzer` object. It may be empty when the analyzer is disabled or produces no bounded recommendations. When populated, it lets you inspect proposed codec ordering, filters, presets, and force-reencode decisions before any conversion runs.

### Audio Decision Tree

1. Filter by `languages` whitelist + `include-original-language`
2. Filter by `ignored-dispositions`
3. Source codec in allowed list → **copy**; otherwise → **re-encode** to first codec
4. Apply channel limits (`max-channels`), bitrate limits (`max-bitrate`)
5. Sort by the `base.audio.sorting` rules
6. Select default stream
7. Optionally generate Universal Audio stream (stereo compatibility)

## Breaking changes / upgrade notes

- **Service URLs are validated.** Every `services.<type>.<name>.url` must be `http://` or `https://` followed by a
  host, with an optional port and path. `sonarr:8989` is rejected (use `http://sonarr:8989`), as are port `0`,
  credentials, a query string and a fragment. The daemon refuses to start and prints the key path and the corrected
  form; see [Troubleshooting](troubleshooting.md#daemon-refuses-to-start-config-validation-failed-for-a-url-or-trusted-network).
- **`trusted-networks` rejects `/0`.** `0.0.0.0/0` and `::/0` would disable API-key authentication for everyone. List
  the real networks instead.
- **Retention defaults keep data.** `recycle-bin-max-age-days`, `recycle-bin-min-free-gb`, `log-ttl-days`,
  `node-expiry-days` and `log-delete-after-days` now default to `0` (never delete), and `storage-clear-on-start` to
  `false`. Set a positive value to restore the old cleanup.
- **Integer bounds.** `progress-log-interval`, `audit.batch-size` and `audit.claim-stale-seconds` must be at least `1`;
  negative values are rejected for the other integer settings. `audit.interval-seconds` and `audit.concurrency` accept
  `0` and are clamped at run time.
- **Without a config file** the daemon now starts from the schema defaults: `workers` 4 (was 1),
  `progress-log-interval` 30 (was 60), `job-timeout-seconds` 7200 (was 0), the schema's `media-extensions`.
  `smoke-test` stays off unless `--smoke-test` is passed.
