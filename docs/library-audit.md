# Library Audit

The library auditor finds problems in your media library that scheduled conversion runs cannot surface on
their own: corrupt files, orphan sidecars, leftover transcoder artifacts, leftover pre-conversion originals,
TMDB/TVDB-id duplicates, stretched (hybrid-aspect) outputs and files that carry streams SMA-NG never keeps.

The daemon audit stores its findings in PostgreSQL, with an ack/dismiss/resolve workflow, and spreads the probe
workload across every live cluster node. It therefore needs PostgreSQL cluster mode (`daemon.db-url`): on a
daemon that uses the local SQLite database, the scheduled audit does not run and `POST /library/audit` answers
`409`. The command-line audit (`manual.py --audit`) works everywhere.

## Finding kinds

| Kind | Trigger |
| --- | --- |
| `ffprobe_failed` | FFprobe cannot read the file (corrupt, truncated, empty, or zero-byte). |
| `orphan_sidecar` | A `.srt`/`.sub`/`.idx`/`.ass`/`.ssa`/`.vtt`/`.nfo`/`.jpg`/`.jpeg`/`.png` with no matching parent media file in the same directory. A sidecar matches a media file when its name starts with the media stem followed by `.` or `-`, so `Movie.en.forced.srt`, `Movie.eng.sdh.srt`, `Movie.nfo` and `Movie-poster.jpg` all match `Movie.mkv`. Folder-level artwork and nfo names (`poster`, `fanart`, `folder`, `banner`, `logo`, `clearart`, `landscape`, `thumb`, `backdrop`, `season01-poster`, `movie.nfo`, `tvshow.nfo`, `season.nfo`) are never orphans. |
| `leftover_tmp` | A `.tmp`/`.partial`/`.tag` file (reason `leftover_artifact`), or in-transit SMA output left by an interrupted conversion or repair: the configured `temp-extension` (`.sma` by default) or a `.smatmp` atomic-copy partial (reason `in_transit_leftover`). Every temporary file is only reported once older than `storage-janitor-max-age-seconds` (6 hours by default), so a file still being written or tagged is never flagged. Collision-numbered outputs such as `Movie.2.mp4` are ordinary media, not leftovers. |
| `preconv_original` | A non-MP4 video file (`.mkv`, `.avi`, `.mov`, `.m4v`, `.ts`, `.m2ts`, `.wmv`, `.flv`, `.webm`) sitting next to a same-stem `.mp4` that probes cleanly and whose duration is within 5 seconds (or 2%) of the original's. A shorter or unmeasurable `.mp4` never qualifies. The original was never deleted (for example `delete-original: false`). |
| `duplicate_id` | The same TMDB/TVDB id appears at two or more paths within the same audit run. |
| `stream_damage` | An `.mp4`/`.m4v`/`.mov`/`.mkv` carrying streams SMA never keeps: data streams (`tmcd`, stray `bin_data`), unknown streams, or artwork (attached pictures, cover art demoted to a real `mp4v` video track, image attachments); or an `.mp4`/`.m4v`/`.mov` HEVC source whose hvcC holds no parameter sets (in-band only), which would copy into a sample entry players can't initialise. The `repair` detail lists the affected stream indexes, as `repair.py -n` reports them. The MP4 chapter track is not damage. |
| `hybrid_aspect` | An MP4, M4V, MOV or MKV whose picture was stretched by the former QSV alignment bug (e.g. a 1080p source shipped as 1920x1088, or a max-width downscale as 1920x1072) and that carries no corrective display aspect ratio. Detection matches a fixed signature table (1920x1088/1072/1056, 3840x2176/2144, 1280x736/704) with a square pixel aspect (reason `stretched_dims`), so correctly repaired or genuinely anamorphic files are not flagged. A file that already carries a corrective pixel aspect is still flagged (reason `demoted_poster`) when an older repair remux turned its cover art into a real `mp4v` video track; re-running the repair drops that track. |

## Configuration (`sma-ng.yml`)

```yaml
daemon:
  audit:
    enabled: false              # master switch
    paths:                      # list of root directories to walk
      - path: /media/movies
        enabled: true
      - path: /media/tv
        enabled: true
    interval-seconds: 86400     # scheduled cycle (24h default)
    skip-dirs:                  # case-insensitive directory basenames to skip
                                # (an explicit list REPLACES these defaults —
                                # keep entries like Plex Versions when editing)
      - Extras
      - Featurettes
      - Behind The Scenes
      - Deleted Scenes
      - Interviews
      - Other
      - Plex Versions
      - Specials
      - Trailers
    concurrency: 2              # max ffprobe subprocesses per node
    batch-size: 50              # queue rows claimed per database round-trip
    claim-stale-seconds: 600    # release claims orphaned by killed nodes
    dry-run: true               # auto-fix is a no-op when true
    auto-fix:
      ffprobe-failed: false     # auto-queue conversion for unreadable files
      orphan-sidecar: false     # recycle orphaned subtitle/nfo/cover files
      leftover-tmp: false       # recycle leftover .tmp / .partial files
      preconv-original: false   # recycle pre-conversion originals once mp4 is good
      hybrid-aspect: false      # losslessly remux stretched outputs with a corrective display aspect
      stream-damage: false      # stream-copy away data, unknown and artwork streams (as repair.py)
```

`paths` is a separate list from `daemon.scan-paths`; the auditor and the conversion scanner can target different
roots. The auditor never walks a recycle-bin directory.

Findings use the snake_case kind names above (`ffprobe_failed`), while the `auto-fix` keys use kebab-case
(`ffprobe-failed`).

## Distributed workload

The auditor runs in two phases:

1. **Enumerate** — exactly one node at a time. The cluster acquires a
   PostgreSQL session-scoped advisory lock; the winner walks the configured
   paths and inserts one row per file into `library_audit_queue` with
   `status='pending'`. Other nodes skip enumeration on this cycle.
2. **Probe** — every live node runs a `LibraryAuditWorkerThread` that claims
   units in batches via `UPDATE … FOR UPDATE SKIP LOCKED` and writes findings.
   Faster nodes claim more units. There is no shard math — the queue
   self-balances as nodes join, leave, or slow down.

Recovery from node failure mid-run:

- Stale-claim sweep: claims older than `claim-stale-seconds` are reset to
  `pending` and become eligible for re-claim by any node.
- Startup sweep: when a worker thread starts, it requeues every claim that
  matches its own `node_id` from a previous process.

The run is marked `completed` automatically when zero `pending` or `claimed`
units remain (only the enumerator transitions runs). Duplicate-id findings
are written during the same transition by aggregating recorded media-ids
across paths.

## Triggers

### CLI

```bash
python manual.py --audit -i /path/to/library
```

Walks the path in-process, prints one line per finding, and exits non-zero
when any finding is produced that was not fixed in place. The CLI does not
touch the cluster tables — useful for ad-hoc one-shot inspections.

Two fix flags apply findings as the audit walks:

```bash
# Remux hybrid-aspect findings losslessly as they are found, and move any
# media that fails ffprobe into the configured recycle-bin.
python manual.py --audit --repair-hybrid --recycle-failed -i /path/to/library
```

- `--repair-hybrid` (remux mode only; `reencode` is rejected with `--audit`)
  stamps the corrective display aspect ratio into each hybrid finding.
  `stream_damage` findings are reported only; fix them with `repair.py`.
- `--recycle-failed` moves ffprobe-failed media to the `recycle-bin`
  configured in `sma-ng.yml` (atomic copy + unlink — never a plain delete).
  The flag errors at startup when no recycle-bin is configured.

Fixed findings print an `action=` column (`repaired`, `recycled`,
`repair_failed`, `recycle_failed`) and no longer count toward the non-zero
exit code: the audit exits 0 when every finding was fixed.

Hybrid-aspect findings can also be repaired directly from the CLI without
enabling the daemon auto-fix:

```bash
# Lossless: sweep a directory (or single file) and stamp the corrective
# display aspect ratio into every detected MP4 via stream-copy remux.
python manual.py --repair-hybrid -i /path/to/library

# Full rebuild: re-encode one file back to its true dimensions
# (e.g. 1920x1088 -> 1920x1080) through the normal conversion pipeline.
python manual.py --repair-hybrid reencode -i /path/to/file.mp4
```

Remux mode is the `repair.py` repair applied to detected hybrids: it uses the same in-transit
`output-directory`/`temp-extension`, verification and permissions, scopes the aspect fix to the
primary video stream, and drops cover art, data streams (e.g. `tmcd`, `bin_data`) and unknown
streams. Re-running it on a file it already repaired is safe. The fix is display-only; see
[Troubleshooting](troubleshooting.md) for when to re-encode instead.

Remux mode exits 0 when everything detected was repaired (or nothing was
detected), 1 when a repair failed. Reencode mode requires a single file and
exits 2 when the input is not a detected hybrid.

### REST

```bash
curl -X POST -H "X-API-Key: $KEY" \
  -d '{"paths":["/media/movies"]}' \
  http://localhost:8585/library/audit
# → 202 {"status":"queued","audit_id":42,"paths":["/media/movies"]}

curl -H "X-API-Key: $KEY" http://localhost:8585/library/audit/42
# → run details with per-node progress

curl -H "X-API-Key: $KEY" "http://localhost:8585/library/findings?status=open&kind=ffprobe_failed&limit=50"
# → paginated finding list

curl -X POST -H "X-API-Key: $KEY" http://localhost:8585/library/findings/123/ack
curl -X POST -H "X-API-Key: $KEY" http://localhost:8585/library/findings/123/dismiss
curl -X POST -H "X-API-Key: $KEY" http://localhost:8585/library/findings/123/resolve
```

The `POST /library/audit` endpoint returns `202` immediately and runs enumeration in a detached thread. Probing
is then performed by every node's worker thread. The request body is optional: `paths` defaults to the enabled
`daemon.audit.paths`, and the endpoint answers `400` when neither is set. See the daemon API reference in
[Daemon Mode](daemon.md) for the full endpoint list.

### Scheduled

When `daemon.audit.enabled` is `true` and `daemon.audit.paths` has at least one enabled entry, each node's
`LibraryAuditThread` wakes every `interval-seconds` (at least 60) and, if it wins the advisory lock and no run is
still in progress, starts a new run. Workers on every node, including the enumerator, drain the queue
concurrently. Changes to the `daemon.audit` block take effect on the next cycle after a config reload, without a
restart.

## Auto-fix safety semantics

Auto-fix is opt-in per finding kind (`daemon.audit.auto-fix.*`). While `dry-run` is `true`, which is the default,
the auditor records findings but changes no file. To let auto-fix act, set `dry-run: false` and enable the kinds
you want. A finding whose auto-fix fails or cannot run stays open. When enabled:

- `ffprobe-failed` → calls `add_job(...)` exactly like a webhook, so the
  per-path advisory lock and existing duplicate-suppression apply.
- `orphan-sidecar`, `leftover-tmp`, `preconv-original` → moved into the `base.converter.recycle-bin` of the config
  that routes the file's path (collision-safe with a `.2`, `.3`, ... suffix). On the same filesystem the file is
  renamed, so no data is copied; across filesystems it is atomically copied and the source removed. Files are never
  deleted directly.
- `hybrid-aspect` and `stream-damage` → the same lossless repair as
  `repair.py` (see [Troubleshooting](troubleshooting.md#repairing-damaged-media-without-transcoding)),
  using the settings the daemon would convert the file with (its routed
  profile): a stream-copy is written to `output-directory` under the
  `temp-extension`, verified against the original, and only then moved over
  it; any failure leaves the original untouched. Hybrid files get the true
  display aspect ratio stamped with `-aspect`; both kinds drop data,
  unknown and artwork streams. No re-encode occurs; storage dimensions stay
  as-is and players render the corrected geometry from the container
  aspect. To instead rebuild the video stream at its true dimensions, use
  `manual.py --repair-hybrid reencode` per file.

When `base.converter.recycle-bin` is empty, the cleanup actions are skipped. The finding stays open until you
handle it yourself or configure a recycle bin.

## Schema

| Table | Purpose |
| --- | --- |
| `library_audit_runs` | One row per audit invocation |
| `library_audit_queue` | Per-file work units; claim/done/error lifecycle |
| `library_findings` | Persistent findings with `(kind, path)` uniqueness |
| `library_audit_media_ids` | Scratch table used during a run to roll up duplicate-ids |

All four tables are created idempotently inside `_init_db()` — no separate
migration step required.

## Pitfalls

- TMDB/TVDB-id duplicate detection only sees files written by SMA-NG's
  current tagger (which writes dedicated `----:com.apple.iTunes:{TMDB,TVDB,IMDB}`
  atoms). Re-tag older files to bring them into duplicate-id scope.
- The auditor never traverses paths under any configured `base.converter.recycle-bin` directory, so files
  quarantined for review do not produce findings. Directories listed in `skip-dirs` (default `Extras`,
  `Plex Versions`, `Trailers` and similar) are skipped too, and an explicit `skip-dirs` list replaces the
  defaults.
- Audit work runs in addition to conversion work on every node. Tune
  `concurrency` so it does not starve real conversions on small machines —
  the default of `2` is conservative.
