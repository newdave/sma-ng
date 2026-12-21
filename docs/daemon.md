# Daemon Mode

The daemon runs an HTTP server that accepts webhook requests to queue media conversions. Jobs are persisted to a
SQLite or PostgreSQL database, workers process them in the background, and a web dashboard provides real-time status.

## Starting

```bash
# Basic: listens on 127.0.0.1:8585 with the worker count from sma-ng.yml (default 4)
python daemon.py

# Production: all interfaces, multiple workers, API key
python daemon.py \
  --host 0.0.0.0 \
  --port 8585 \
  --workers 4 \
  --api-key YOUR_SECRET_KEY \
  --daemon-config config/sma-ng.yml \
  --logs-dir logs/ \
  --ffmpeg-dir /usr/local/bin
```

Each setting resolves in this order: CLI flag, then the `daemon:` section of `sma-ng.yml`, then the built-in default.
An explicit flag always wins, including `--job-timeout 0`. The daemon reads no `SMA_*` environment variables for its
runtime configuration; see [Environment Variables](#environment-variables). The database URL (`daemon.db-url`) is read
only from `sma-ng.yml` and has no CLI flag. The daemon refuses to start when no database URL is configured.

**Command-line flags:**

| Flag | Default | Description |
| ------------------------ | ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| `--host HOST` | `127.0.0.1` | Address to bind. Use `0.0.0.0` to listen on every interface. Command-line only; see the note below the table. |
| `--port PORT` | `8585` | TCP port to listen on. Command-line only; see the note below the table. |
| `--workers N` | `daemon.workers` (`4`) | Number of worker threads, which is also the number of conversions that can run at the same time. |
| `-d`, `--daemon-config PATH` | `config/sma-ng.yml` | Path to the `sma-ng.yml` file the daemon loads and watches. |
| `--logs-dir DIR` | `logs/` | Directory for the per-config log files. |
| `--ffmpeg-dir DIR` | `daemon.ffmpeg-dir` | Directory holding `ffmpeg` and `ffprobe`, prepended to `PATH` for each conversion. |
| `--api-key KEY` | `daemon.api-key` | API key that clients must send. Without a key (and without Basic credentials) authentication is disabled. |
| `--job-timeout SECONDS` | `daemon.job-timeout-seconds` (`7200`) | Kill a conversion's process tree after this many seconds and fail the job (`0` = no timeout). See [Job timeout](#job-timeout). |
| `--heartbeat-interval N` | `daemon.heartbeat-interval` (`30`) | Seconds between PostgreSQL cluster heartbeat updates. |
| `--stale-seconds N` | `daemon.stale-seconds` (`120`) | Seconds without a heartbeat before a node is declared stale and its running jobs are requeued. |
| `--smoke-test` | | Run a dry-run option-generation check against the loaded config, then exit with `0` (pass) or `1` (fail). |
| `--version` | | Print `sma-ng <version> (commit <sha>)` and exit. |

The `daemon.host` and `daemon.port` keys exist in the schema and in `setup/sma-ng.yml.sample`, but `daemon.py` does not
read them: the listen address always comes from `--host` and `--port`. The Docker image passes
`--host 0.0.0.0 --port 8585` in its `CMD`, so setting `daemon.host` or `daemon.port` in `sma-ng.yml` has no effect in
a container. To change the published port, set `PORT` in the compose environment (it maps host `${PORT:-8585}` to
container port `8585`); the container always listens on `8585`. Overriding the container's `CMD` to use another
internal port also needs a matching health check, because the image `HEALTHCHECK` probes port `8585`.

---

## Web Interface

The daemon serves four browser pages. Each is an HTML shell that loads its data from the authenticated API, so the
pages themselves are public and never contain the API key. Every page has a light/dark theme toggle that remembers your
choice in the browser.

| Page | Path | Purpose |
| --------- | -------------------- | ------------------------------------------------------------------------------ |
| Dashboard | `/` or `/dashboard` | Day-to-day view: submit jobs, watch the queue, read logs |
| Metrics | `/dashboard/metrics` | Cluster job metrics charts (PostgreSQL only) |
| Admin | `/admin` | Cluster node management, cluster logs, shared base config, destructive actions |
| Docs | `/docs` | The operator documentation, rendered from the files shipped in the image |

Opening `http://localhost:8585/` redirects to `/dashboard`.

### Dashboard

The dashboard refreshes itself every 5 seconds. From top to bottom it shows:

- **Header.** The running SMA-NG version (hover for the build commit), the node name, the uptime, a health indicator,
  and links to Metrics, Admin and Docs.
- **Submit Job.** A path field with autocomplete (configured routing and scan prefixes, recent job paths, and live
  directory and file suggestions from `/browse`), an optional field for extra `manual.py` arguments such as
  `-tmdb 603`, and toggle buttons for common flags (Force Convert, Force Re-encode, Same Ext, TV, Movie). The form
  reports the queued job or the reason the daemon refused the path.
- **Job Statistics.** Lifetime counts for Total, Pending, Running, Completed and Failed. Clicking a status filters the
  job table. The counts include jobs that retention or an admin action has deleted; see
  [Lifetime Job Totals](#lifetime-job-totals).
- **Metrics summary.** Throughput, average duration, failure rate and compression, with a link to the full Metrics
  page. It appears only when the daemon uses PostgreSQL.
- **Workers.** A Local tab with the busy workers and the jobs they are converting, plus the jobs queued behind each
  config. In cluster mode a Cluster tab lists every node with its status, threads, running and pending jobs, uptime and
  last-seen time, and offers Restart and Shutdown buttons for online nodes.
- **Configuration.** The loaded config with its default arguments, status and log, and the `daemon.routing` rules
  (match prefix, profile and notified services).
- **Recent Jobs.** A paged table (50 per page) with a path search, a profile filter, a sort selector (newest, oldest,
  queue priority, profile, status) and status filter buttons. Rows show the profile, status, priority, duration and
  error. Per-row actions raise or lower the priority of a pending job, requeue a failed job, and open that job's log.
  Check boxes select jobs for the bulk toolbar (Requeue, Cancel, Delete); Delete asks for confirmation.
  **Requeue All Failed** requeues every failed job.
- **Log viewer.** A drawer that opens from a job row or from the configuration table. It filters by minimum level and
  free text, shows only that job's entries when opened from a job row, and has a live mode that polls for new entries
  every 3 seconds.

### Metrics page

`/dashboard/metrics` shows throughput, average duration, failure rate and compression for a selectable window (24
hours, 7 days, 30 days or all time), a Jobs Over Time chart, a Status Distribution chart and per-node throughput. It
reads `GET /api/metrics`. On a SQLite daemon it shows "Cluster Metrics Unavailable" because metrics need PostgreSQL.

### Admin page

`/admin` manages a cluster. Everything except the destructive actions needs a PostgreSQL database.

- **Cluster Nodes.** Each node's host, version, status, approval state, last command and last-seen time, with Approve,
  Reject, Drain, Pause, Resume, Restart, Shutdown and Delete actions. See [Node Management](#node-management).
- **Cluster Logs.** A log table aggregated from every node, filterable by node and level and paged newest first.
- **Danger zone.** Remove all failed jobs, remove all offline hosts, or wipe the entire job database. Each action asks
  for confirmation first. The deleted jobs still count toward the lifetime totals.

### API key dialog

The pages never contain the API key. When the daemon has an API key (`daemon.api-key`) and a request returns `401`, the
page opens a single in-page dialog asking for the key.

- **Saved once.** The key is stored in the browser's `localStorage` under `sma_api_key` for the daemon's address and
  sent as `X-API-Key` on every request. Reloads and the other pages do not ask again.
- **Shared between tabs.** A key saved in another tab or page is picked up and reused without asking again.
- **Rejected keys.** A key that the daemon rejects is forgotten, and the dialog asks once more with a note that the key
  was rejected.
- **Cancel.** Cancel (or Escape) stops asking and shows an "API key required: enter key" button in the corner, which
  reopens the dialog.
- **No key configured.** When the daemon has no API key, or the browser is inside `daemon.trusted-networks`,
  the pages work without a dialog. Their actions still have to be same-origin, and, when `daemon.allowed-hosts` is
  set, reach the daemon by a listed name; see
  [Cross-site and DNS-rebinding protection](#cross-site-and-dns-rebinding-protection).

To forget a stored key, clear the site data for the daemon's address in your browser.

### Documentation pages

`/docs` renders the Markdown files from `docs/` live, so the pages always match the running version. The sidebar lists
Overview, Getting Started, Docker Quick Start, Configuration, Daemon Mode, Integrations, Hardware Acceleration,
Library Audit, Deployment, Cluster Operations, Metrics, Troubleshooting, Migration Guide, Architecture, Test
Coverage, API Reference, Mise Tasks and the Changelog (`/docs/changelog`). API Reference (`/docs/api-reference`) is
generated from `docs/openapi.yaml` and Mise Tasks (`/docs/mise-tasks`) from `.mise/tasks/`; when that source is
missing from the build, the page says it is not available. Open a page at `/docs/<slug>`, for example
`/docs/daemon`. Code blocks have a Copy button, and Mermaid diagrams are drawn in the browser. The footer shows the
running version. The docs pages are public and need no API key.

---

## API Endpoints

The full request and response schemas are in the [API Reference](openapi.yaml). This table lists every route.
**Auth** says whether credentials are required: `No` means the route is public, `Yes` means it needs the API key (or
Basic credentials when `daemon.username` and `daemon.password` are set), and `Partly` means the route is public but
returns more detail when credentials are supplied.

| Method | Path | Auth | Description |
| ------ | --------------------------------- | ------ | ------------------------------------------------------------------------------------ |
| `GET` | `/` | No | Redirects (301) to `/dashboard` |
| `GET` | `/dashboard` | No | Web dashboard (HTML shell) |
| `GET` | `/dashboard/metrics` | No | Metrics page (HTML shell; its data comes from keyed `/api/metrics`) |
| `GET` | `/admin` | No | Admin page (HTML shell) |
| `GET` | `/docs`, `/docs/<page>` | No | Rendered documentation; `/docs/changelog` shows the release changelog |
| `GET` | `/favicon.png` | No | Logo image |
| `GET` | `/health` | Partly | Public: `status`, `version`, `uptime_seconds`, job counts. With a key: node, jobs, GPU |
| `GET` | `/status` | Partly | Public: `status`, `version`, job counts. With a key: cluster-wide node detail |
| `GET` | `/metrics` | Yes | Prometheus text (`X-API-Key` or Bearer; Basic works when Basic credentials are set) |
| `GET` | `/api/metrics` | Yes | Metrics JSON. Query: `?window=24h\|7d\|30d\|all` (PostgreSQL only, else `503`) |
| `GET` | `/stats` | Yes | Lifetime job counts by status (live plus archived; see Job Retention) |
| `GET` | `/jobs` | Yes | List jobs. Query: `status`, `config`, `search`, `profile`, `sort`, `limit`, `offset` |
| `GET` | `/jobs/<id>` | Yes | One job (includes `kind`, and `progress` while running) |
| `GET` | `/jobs/<id>/output` | Yes | Captured tool output as text. Query: `?offset=<bytes>` (see Job Kinds) |
| `GET` | `/jobs/<id>/ffmpeg-stderr` | Yes | Stored ffmpeg stderr of a failed conversion, as text |
| `GET` | `/paths` | Yes | Path roots this daemon serves (routing, scan, audit and path-rewrite sources) |
| `GET` | `/configs` | Yes | Loaded config, default arguments, routing rules and job status |
| `GET` | `/browse` | Yes | List directories and media files inside configured roots. Query: `path`, `limit`, `offset` |
| `GET` | `/scan` | Yes | Filter unscanned paths. Query: `?path=/a.mkv&path=/b.mkv` |
| `GET` | `/logs` | Yes | List log files with metadata |
| `GET` | `/logs/<name>` | Yes | Log content. Query: `lines`, `level`, `job_id`, `offset` |
| `GET` | `/logs/<name>/tail` | Yes | Entries after a byte offset. Query: `?offset=<bytes>` (required) |
| `GET` | `/cluster/logs` | Yes | Aggregated cluster logs. Query: `node_id`, `level`, `limit`, `offset` (PostgreSQL only) |
| `GET` | `/library/audit` | Yes | List recent audit runs. Query: `?limit=50&offset=0` |
| `GET` | `/library/audit/<id>` | Yes | One audit run with per-node progress |
| `GET` | `/library/findings` | Yes | List findings. Query: `status`, `kind`, `path`, `limit`, `offset` |
| `GET` | `/library/findings/<id>` | Yes | One finding |
| `POST` | `/jobs` | Yes | Submit a job of any kind (convert, preview, repair, audit, rename) |
| `POST` | `/webhook/generic` | Yes | Submit a conversion job (file or directory path) |
| `POST` | `/convert`, `/` | Yes | Aliases of `/webhook/generic` |
| `POST` | `/webhook/sonarr` | Yes | Native Sonarr webhook. `Download` queues; other events go to Autoscan |
| `POST` | `/webhook/radarr` | Yes | Native Radarr webhook. `Download` queues; other events go to Autoscan |
| `POST` | `/jobs/<id>/requeue` | Yes | Requeue one failed job |
| `POST` | `/jobs/<id>/cancel` | Yes | Cancel a pending or running job |
| `POST` | `/jobs/<id>/priority` | Yes | Set a pending job's priority. Body: `{"priority": 10}` |
| `POST` | `/jobs/requeue` | Yes | Requeue all failed jobs. Query: `?config=...` to limit to one config |
| `POST` | `/jobs/bulk` | Yes | Requeue, cancel or delete many jobs. Body: `{"action": "cancel", "ids": [1, 2]}` |
| `POST` | `/cleanup` | Yes | Delete finished jobs older than `?days=N` (required; `400` without it) |
| `POST` | `/stats/archive` | Yes | Add a baseline to the lifetime job totals. Body: `{"completed": N, "failed": M, "cancelled": K}` |
| `POST` | `/reload` | Yes | Reload `sma-ng.yml` without restarting |
| `POST` | `/restart` | Yes | Graceful restart. Query: `?node=<id>` targets one node (PostgreSQL) |
| `POST` | `/shutdown` | Yes | Graceful shutdown. Query: `?node=<id>` targets one node (PostgreSQL) |
| `POST` | `/scan/filter` | Yes | Filter unscanned paths for large lists. Body: `{"paths": [...]}` (strings; anything else is 400) |
| `POST` | `/scan/record` | Yes | Mark paths as scanned. Body: `{"paths": [...]}` (strings; anything else is 400) |
| `POST` | `/admin/nodes/<node_id>/<action>` | Yes | Node action: `approve`, `reject`, `drain`, `pause`, `resume`, `restart`, `shutdown`, `delete` |
| `POST` | `/admin/delete-failed` | Yes | Delete every failed job |
| `POST` | `/admin/delete-offline-nodes` | Yes | Delete every node that is not online |
| `POST` | `/admin/delete-all-jobs` | Yes | Cancel running jobs, then delete every job |
| `POST` | `/library/audit` | Yes | Trigger an audit. Body: `{"paths": [...]}` (optional; default `daemon.audit.paths`) |
| `POST` | `/library/findings/<id>/ack` | Yes | Acknowledge a finding |
| `POST` | `/library/findings/<id>/dismiss` | Yes | Dismiss a finding |
| `POST` | `/library/findings/<id>/resolve` | Yes | Mark a finding resolved |

Any other path returns `404 {"error": "Not found"}`.

See [Library Audit](library-audit.md) for the distributed-workload model, finding kinds, configuration knobs, and
auto-fix safety semantics. The library audit endpoints need the PostgreSQL backend: on SQLite the two `GET` list
endpoints answer `200` with `"available": false`, and the `POST` endpoints answer `409`.

`POST /library/audit` reads only `paths` from its body. A `dry_run` field is accepted but ignored: whether findings
are auto-fixed is set by `daemon.audit.dry_run` (default `true`).

The node actions are described under [Node Management](#node-management). The `delete-*` admin routes and
`/jobs/bulk` count the deleted finished jobs toward the lifetime totals. Node commands and admin writes record the
caller from the optional `X-Actor` request header (default `admin-ui` or `api`).

**`GET /jobs` parameters:** `status` is one of `pending`, `running`, `completed`, `failed` or `cancelled`. `search`
matches part of the path, case-insensitively and literally (`%` and `_` are not wildcards); it ignores `offset` and returns at least 200 rows. `profile` (alias
`library`) matches the routing profile that queued the job. `sort` is `created` (default, newest first), `created_asc`, `priority`, `profile`
or `status`; an unknown value falls back to `created`. Rows use an explicit column list that omits `ffmpeg_stderr` and
the captured `output` (up to 1 MiB each per job). Read them with `GET /jobs/<id>/ffmpeg-stderr` and
`GET /jobs/<id>/output`. `limit` defaults to `100`, and values above `500` are clamped to `500`.

**Job file sizes:** convert jobs record the source size (`input_size_bytes`) when they start, and the output size
(`output_size_bytes`) when they complete. Failed jobs keep the source size. `GET /jobs` and `GET /jobs/<id>` also return
`size_delta_bytes` (output minus source) and `size_change` (`shrunk`, `grew` or `unchanged`); both are `null` until
the job has both sizes. Other job kinds (preview, repair, audit, rename) record no sizes. The dashboard job table
shows both sizes in its Size column, with a green ▼ when the file shrank and a red ▲ when it grew.

---

## Webhook Request Formats

```bash
# Plain text body
curl -X POST http://localhost:8585/webhook/generic \
  -H "X-API-Key: SECRET" \
  -d "/path/to/movie.mkv"

# JSON body
curl -X POST http://localhost:8585/webhook/generic \
  -H "X-API-Key: SECRET" \
  -H "Content-Type: application/json" \
  -d '{"path": "/path/to/movie.mkv"}'

# JSON with extra manual.py arguments
curl -X POST http://localhost:8585/webhook/generic \
  -H "X-API-Key: SECRET" \
  -H "Content-Type: application/json" \
  -d '{"path": "/path/to/movie.mkv", "args": ["-tmdb", "603"]}'

# JSON naming the daemon's own config (bypasses path matching)
curl -X POST http://localhost:8585/webhook/generic \
  -H "X-API-Key: SECRET" \
  -H "Content-Type: application/json" \
  -d '{"path": "/path/to/movie.mkv", "config": "/config/sma-ng.yml"}'
```

The generic webhook validates its JSON body the same way as `POST /jobs` and answers `400` with a one-line error
for any of these:

- `args` is not a list of strings (or one string, which is split like a shell).
- `args` contains `-c`, `--config`, `-i`, `--input` or `--job-id`, written in any form argparse accepts: `--config=...`,
  attached values (`-c/x`), bundles with `manual.py`'s value-less `-a` (`-ac`) or abbreviations (`--conf`, `--job`).
  The daemon sets these itself. `manual.py` options such as `-nc` and `-cl` are their own flags and are allowed.
- `path` is present but not a string.
- `config` is not a string, or is not the daemon's loaded config file (compared by resolved path). Any other path is
  refused, so a caller cannot point the daemon at an arbitrary file.

A rejected request queues nothing; the daemon logs one line without the rejected value.

Submitted paths (`POST /jobs` and every `/webhook/*` endpoint) are resolved with `realpath` and must lie inside a
configured media root: a `daemon.routing` match, a scan path, or either end of a path rewrite. A path outside every
root, including one that reaches outside through `..` or a symlink, is refused with `403`
`Path is outside configured media roots` and queues nothing. A daemon with no roots configured accepts any path.
Symlinks inside a root that point outside it are therefore refused; submit the real path or add its root.

The JSON body may name the path as `path`, `file` or `input`, and may add `max_retries` (an integer
from 0 to 10; a smaller value counts as 0 and a larger one as 10). A directory path queues one job per media file. An optional `X-SMA-Request-Source` header labels the request in the Prometheus job
counters; an unrecognised value is recorded as `webhook` (`cli` for `POST /jobs`).

**Responses.** The generic webhook, `/convert` and `POST /jobs` (for `convert`) answer with these status codes:

| Code | Meaning |
| ---- | ------- |
| `202` | Queued. A file returns `job_id`, `path`, `config`, `profile`, `log_file`, `config_busy` and `pending_jobs`. A directory returns the `queued`, `duplicates` and `skipped` lists with their counts; `skipped` lists at most 1000 entries (`skipped_truncated` is `true` when more were skipped, and `skipped_count` stays exact). |
| `200` | Not queued: `{"status": "duplicate"}` (already pending or running), `{"status": "skipped", "reason": ...}` (`same_as_output_extension`, `recycle_bin` or `recently_completed`), or `{"status": "empty"}` (a directory without media files). |
| `400` | Invalid body, a forbidden argument, a path that does not exist or lies in a recycle bin, a `config` that is not the daemon's own, or `reason: no_routing_match` under `strict-routing`. |
| `401` | Missing or invalid credentials. |
| `403` | The path is outside every configured media root. |
| `413` | The request body is larger than 1 MiB. |
| `500` | An unexpected error, such as a failing routing-profile lookup. Sonarr and Radarr retry on it. |

The native `/webhook/sonarr` and `/webhook/radarr` endpoints use the same codes. They also answer `200` to a `Test`
event, and they forward every event other than `Download` to the matching `services.autoscan` instances (`200` with
`status` `forwarded` or `ignored`, or `502` when every forward failed). A series or movie tag named
`sma-profile-<name>` selects the profile `<name>` for that title.

---

## Job Kinds

`POST /jobs` queues any of SMA-NG's tools, not only conversions. The `sma` command uses it when it talks to a
daemon (see [Docker Quick Start](docker-quickstart.md#the-sma-host-command)).

```bash
curl -X POST http://localhost:8585/jobs \
  -H "X-API-Key: SECRET" \
  -H "Content-Type: application/json" \
  -d '{"kind": "repair", "path": "/mnt/media/TV/Show", "args": ["-n"]}'
```

| Field | Default | Meaning |
| ----- | ------- | ------- |
| `path` | required | File or directory, as the daemon sees it |
| `kind` | `convert` | `convert`, `preview`, `repair`, `audit` or `rename` |
| `args` | `[]` | Extra tool arguments (list, or one string split like a shell) |
| `profile` | routing | Profile for `convert` and `preview`; otherwise chosen by path routing. Must be defined under `profiles:`, else `400` with the known `profiles` list |
| `priority` | `0` (`preview`: `100`) | Queue priority |

| Kind | Runs | Directory | Success |
| ---- | ---- | --------- | ------- |
| `convert` | `manual.py -a -i PATH` | Expanded to one job per file | exit `0` |
| `preview` | `manual.py -a -i PATH -oo` | Refused (file only) | exit `0` |
| `repair` | `repair.py PATH` | One job for the directory | exit `0` |
| `audit` | `manual.py --audit -i PATH` | One job for the directory | exit `0` or `1` (`1` = problems found) |
| `rename` | `rename.py PATH` | One job for the directory | exit `0` |

Every kind runs with the daemon's config (`-c`), chosen by path routing when the job is queued. `-c`, `--config`,
`-i`, `--input` and `--job-id` are set by the daemon and rejected in `args` (400), including attached values (`-c/x`),
abbreviations (`--conf`, `--inp=x`, `--job`) and bundles with the tool's own value-less short flags. Bundling is
checked per kind: `-ac` for `manual.py` kinds (`convert`, `preview`, `audit`), `-nc`, `-vc` or `-nvc` for `repair`,
and `-vc` for `rename`. `-nc` stays allowed for `manual.py` kinds, where it is its own option.
`convert` behaves exactly like `POST /webhook/generic`: default args, the same-extension skip and per-file expansion
apply only to it. A path and kind that are already pending or running return `200 {"status": "duplicate"}`; a new
job returns `202 {"status": "queued", "job_id": ..., "kind": ...}`. A preview defaults to priority `100`, so it
starts before other pending jobs as soon as a worker is free.

**Telemetry.** Before converting, `manual.py` logs a single-line `sma.job.summary` JSON event with the source video and
audio facts and duration; after converting it logs one for the output. Each is also sent to the worker as an
[event frame](#child-events). The worker stores them on the job as
`source_*` and `dest_*` columns (video codec, width, height, audio codec, channels, HDR class) plus
`source_duration_seconds`, on success and on failure (source side only if the conversion failed). The HDR class is one
of `sdr`, `hdr10`, `hdr10plus`, `dolby_vision` or `hlg`. Dolby Vision is detected from the container's DOVI
configuration record or Dolby Vision frame side data, HDR10+ from SMPTE 2094-40 dynamic-metadata frame side data; when
the probe does not expose that data the stream is reported as plain `hdr10`. The `ffmpeg.attempts` event also carries
`encoder_name` and `encoder_backend`, stored on success. A job that ran no video encoder (stream copy or a bypassed
conversion) stores `copy` for both. The source duration drives the `progress` percent of a running job. All fields
appear in `GET /jobs/<id>`.

**Output.** The daemon stores each job's tool output (without FFmpeg progress lines), keeping the newest 1 MiB, and
deletes it with the job. Read it while the job runs:

```bash
curl -H "X-API-Key: SECRET" "http://localhost:8585/jobs/42/output?offset=0"
```

The body is `text/plain`. `X-Next-Offset` is the byte offset to pass next time; `X-Output-Dropped` is how many bytes
were discarded from the start. An offset older than that starts at the oldest byte still stored. `GET /jobs` and
`GET /jobs/<id>` never include the output.

**Clusters.** Every node must run a version that knows job kinds; an older node would run a repair as a conversion.
Nodes advertise the `job-kinds-v1` capability in their heartbeat. While any node seen in the last two minutes lacks
it, `POST /jobs` with a kind other than `convert` returns `409` naming the node: upgrade all nodes first.

**Path roots.** `GET /paths` returns `{"roots": [...]}`: the `daemon.routing` match prefixes, `scan-paths`,
`audit.paths` and `path-rewrites` sources. Clients use it to reject paths the daemon cannot see.

---

## Authentication

The daemon resolves the API key in this order:

1. The `--api-key` CLI argument.
2. `daemon.api-key` in `sma-ng.yml`.
3. No key: authentication is disabled (suitable behind a reverse proxy).

Alternatively, set `daemon.username` and `daemon.password` to accept HTTP Basic credentials. Basic credentials are
accepted on every route that accepts the API key. When both are configured, either one authenticates a request.

```mermaid
flowchart LR
    A["--api-key\nCLI flag"] -->|highest priority| V["Resolved\nAPI Key"]
    C["api-key\n`daemon:` section in `sma-ng.yml`"] --> V
    D["none\nauth disabled"] -->|lowest priority| V
    A -.->|overrides| C -.->|overrides| D
```

Send the key via header:

```bash
# X-API-Key (recommended)
curl -H "X-API-Key: SECRET" ...

# Authorization Bearer
curl -H "Authorization: Bearer SECRET" ...
```

Public endpoints (no credentials needed): `/`, `/dashboard`, `/dashboard/metrics`, `/admin`, `/docs` and `/docs/*`,
`/favicon.png`, `/health` and `/status`. Every other route needs credentials and answers `401` without them. The HTML
pages are public because they hold no data; see [API key dialog](#api-key-dialog) for how the browser pages ask for the
key.

`/health` and `/status` are public but minimal for callers without valid credentials. A request with no key, or with a
wrong key, receives the minimal view and not a `401`, so a Docker `HEALTHCHECK` can probe them keylessly:

- `/health` returns `status`, `version`, `uptime_seconds` and aggregate `jobs` counts.
- `/status` returns `status`, `version` and aggregate `jobs` counts.

Node ids, hosts, `commit`, worker counts, active and waiting jobs, media paths and hardware details are returned only
with a valid API key (or Basic credentials). `/metrics` needs the same credentials because its series carry the node id.

Trusted networks: `daemon.trusted-networks` lists client networks (CIDR or single address, IPv4 or IPv6) whose
requests pass authentication without a key or Basic credentials. The check uses the TCP peer address only;
`X-Forwarded-For` is ignored, so put a reverse proxy outside the trusted range or terminate auth at the proxy. With
the LAN listed, the web UI never shows the API key dialog on that LAN and `/status` returns the full payload.
Everyone outside the list still needs the key. A `/0` entry (`0.0.0.0/0`, `::/0`) is rejected at config load because it
would disable authentication for every client. The effective set is logged at startup. The default is an empty list. Write IPv4 ranges in IPv4 form; an
IPv4 client is matched against IPv4 entries only.

```yaml
daemon:
  api-key: SECRET            # still required from the internet / other networks
  trusted-networks:
    - 10.30.0.0/16           # home LAN
```

Trust comes with three caveats:

- A browser on a trusted network could be driven by a hostile page. Requests that are allowed only because of the
  network therefore must be same-origin; see [Cross-site and DNS-rebinding protection](#cross-site-and-dns-rebinding-protection).
- Inside Docker with `ports:` publishing (the bundled compose file), connections that pass through docker-proxy,
  such as host-loopback and IPv6 clients when the daemon binds IPv4, arrive with the bridge gateway (for example
  `172.17.0.1`) as the peer address. Trusting that address or `172.16.0.0/12` trusts every such client, and
  `127.0.0.1` never matches. List real LAN ranges only, or run with `network_mode: host`.
- `0.0.0.0/0` or `::/0` turns authentication off for everyone. The daemon start log shows how many trusted
  networks are exempt.

`/browse` pages its listing, directories first and then files: `limit` defaults to `5000` (maximum `20000`) and
`offset` to `0`. The response carries `total`, `offset`, `limit` and `has_more`; request the next page with
`offset` set to the number of entries already received.

`/browse` only lists paths inside the configured routing and scan roots (symlinks are resolved first). A path outside
them returns `403`. Parent directories of a root can be listed to navigate down, but show only the entries leading to a
root.

Request limits: bodies larger than 1 MiB are rejected with `413`; non-integer or negative `limit`, `offset`, `days`,
`lines`, or `Content-Length` values return `400` with a JSON error. So does a body that is not valid UTF-8, or that
is not a JSON object where an endpoint expects one (for example a list or a bare number). An unexpected server error
is logged as one line, `HTTP request from <address> failed: <exception class>`, without the request content.

Connection limits: a client that sends nothing for 30 seconds (idle, a stalled header or a stalled body) is
disconnected without a response, and a single response write that takes longer than 30 seconds is abandoned. A slow
client that keeps sending, such as a 1 MiB upload over a poor link, is not cut off. The daemon serves at most 64 connections at once; a connection beyond that gets an immediate
`503 Service Unavailable` with `Retry-After: 1` and is closed, and the log shows `HTTP connection limit (64) reached`
at most once a minute. Clients that poll (`sma`, the dashboard, log tails) open a new connection per request, so
they retry on the next poll.

### Cross-site and DNS-rebinding protection

A request that needs no key, because no API key or Basic credentials are configured or because the client is in
`daemon.trusted-networks`, passes two extra checks. Requests that carry a valid key or Basic credentials skip both.

- **Cross-site requests.** A `POST`, `PUT`, `PATCH` or `DELETE` that a browser sent on behalf of another site gets
  `403 Cross-origin request rejected`. The daemon treats a request as cross-site when the browser's `Sec-Fetch-Site`
  header says `cross-site`, or, without that header, when the `Origin` header names a host other than `Host` or
  `X-Forwarded-Host` (or is `null`). `Sec-Fetch-Site: same-origin` is accepted even when a reverse proxy rewrites
  `Host`. `curl`, `sma`, Sonarr, Radarr and the trigger scripts send no `Origin`, so they are not affected. `GET`
  requests are not checked. This check alone does not stop DNS rebinding: a rebound page is same-origin to the
  browser.
- **Unknown host names.** A hostile page can point its own DNS name at your daemon (DNS rebinding) and then read and
  write through the browser as if it were same-origin. To block that, list the names you reach the daemon by in
  `daemon.allowed-hosts`. A keyless request whose `Host` header names anything else gets `403 Host not allowed`, and
  keyless `/health` and `/status` calls get the minimal view. IP addresses, `localhost` and requests without a `Host`
  header always pass. Names are matched exactly (no wildcards), without the port and case-insensitively;
  internationalised names are stored in their ASCII (`xn--`) form.

The Host check applies to every keyless request, browser or not, because a rebinding `GET` looks exactly like `curl`.
So list every name your clients use, not only the one you type into the browser: the Docker service or container name
(`sma-ng`) that Sonarr, Radarr, the trigger scripts and the `sma` command call, any DNS names, and the name a reverse
proxy forwards. A client that reaches the daemon by an unlisted name without the key gets `403 Host not allowed`.

```yaml
daemon:
  trusted-networks:
    - 10.30.0.0/16
  allowed-hosts:
    - sma.example.lan
    - sma-ng
```

The default `allowed-hosts: []` checks no `Host`. Without it, a keyless daemon is open to DNS rebinding from any page
a browser on the network visits; set `allowed-hosts`, or require an API key and leave `trusted-networks` empty. At
start the daemon logs `Host allow-list: N name(s)`, or, when keyless access is possible and the list is empty, the
warning `Keyless access is open to DNS rebinding: set daemon.allowed-hosts ...`.

**Behind a reverse proxy.** A plain-HTTP proxy that rewrites `Host` (nginx's default `proxy_pass` behaviour) gives
the daemon its upstream address as `Host`, and browsers send no `Sec-Fetch-Site` on plain HTTP, so dashboard actions
look cross-site unless the proxy passes the public name. Either keep the original `Host` or add `X-Forwarded-Host`
(browsers cannot set that header on a cross-site request, and the daemon answers no CORS preflight):

```nginx
location / {
  proxy_pass http://sma-ng:8585;
  proxy_set_header Host $http_host;              # or keep Host and add:
  proxy_set_header X-Forwarded-Host $http_host;
}
```

With `proxy_set_header Host`, add the public name to `allowed-hosts` when the list is set.

---

## Path Routing

The daemon resolves each inbound file's path through `daemon.routing`
to pick a profile (overlaid onto `base`) and a list of services to
notify after conversion. The whole `daemon` block lives at the top
level of `config/sma-ng.yml`:

```yaml
daemon:
  api-key: your_secret_key
  db-url: null
  ffmpeg-dir: null
  media-extensions: [.mkv, .m4v, .avi, .mov, .ts]
  path-rewrites:
    - from: /mnt/local/Media
      to: /mnt/unionfs/Media
    # Docker: the compose files no longer mount /downloads; keep webhooks from
    # download-client containers that report /downloads/... working
    - from: /downloads
      to: /mnt/unionfs/downloads
  scan-paths:
    - path: /mnt/local/Media
      interval: 3600
      rewrite-from: /mnt/local/Media
      rewrite-to: /mnt/unionfs/Media
      enabled: true
  default-args: []
  routing:
    - match: /mnt/unionfs/Media/TV
      profile: rq
      services: [sonarr.main]
    - match: /mnt/unionfs/Media/TV/Kids
      profile: lq
      services: [sonarr.kids]
    - match: /mnt/unionfs/Media/Movies
      profile: rq
      services: [radarr.main, plex.main]
```

### Resolution semantics

1. `path-rewrites` are applied longest-prefix-first to normalise the
   incoming path (e.g. `/mnt/local/...` → `/mnt/unionfs/...`).
2. `routing` rules are scanned **longest-match-first** against the
   normalised path. The first matching rule wins —
   `/mnt/unionfs/Media/TV/Kids/show.mkv` picks the `TV/Kids` rule, not `TV`.
3. The matched rule's `profile` is deep-merged onto `base` (per the
   profile semantics in [configuration.md](configuration.md#profiles)).
4. The matched rule's `services` list is parsed as
   `<type>.<instance>` references and the corresponding instances under
   `services.sonarr` / `services.radarr` / `services.plex` are notified
   after conversion.
5. **No matching rule** → behaviour depends on `daemon.strict-routing`:
   - `false` (default): conversion runs against bare `base` with no
     profile and no service notification, and the daemon emits a
     `[routing-miss]` WARNING so silent passthroughs surface in the log.
   - `true`: the daemon refuses the job. Webhook submissions get
     HTTP 400 with `reason: no_routing_match`; the background scanner
     skips the file. Use this to guarantee every ingest path has an
     explicit rule.

`services:` is optional on a routing rule — omitting it converts
matching files but skips notifications.

`profile:` is optional too — a rule that names only `match` and
`services` keeps the default `base` settings while still notifying the
listed instances.

Validation: every `<type>.<instance>` ref must resolve to a defined
instance in `services.<type>.<instance>`, and every named `profile:`
must exist under `profiles:`. Both are checked at startup; typos fail
fast.

`manual.py` reuses the same routing engine for input paths, so the same
auto-profile selection happens for one-shot conversions. Pass
`--profile <name>` to override.

### Top-Level `daemon` Keys

Every key uses kebab-case in `sma-ng.yml`. Each daemon setting resolves as CLI flag, then `sma-ng.yml`, then the default
shown here.

| Key | Description |
| ---------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `host` / `port` / `workers` | HTTP listen address and worker pool size. `workers` defaults to `4` and the `--workers` flag overrides it. The daemon does not read `host` and `port`; use `--host` and `--port` (see [Starting](#starting)). |
| `api-key` | API authentication key (default: none, authentication disabled). The `--api-key` flag overrides it. |
| `username` / `password` | Optional HTTP Basic credentials, accepted on the same routes as the API key (default: empty). |
| `db-url` | SQLite (`sqlite:////data/sma-ng.db`) or PostgreSQL URL for job persistence. Required; the daemon refuses to start without it. It is read only from `sma-ng.yml`. |
| `trusted-networks` | Client networks (CIDR or address) exempt from the API key, by TCP peer address (default: `[]`). See [Authentication](#authentication) |
| `allowed-hosts` | Host names allowed in the `Host` header of keyless requests; IP addresses and `localhost` always pass (default: `[]`, no check). See [Authentication](#authentication) |
| `ffmpeg-dir` | Directory containing `ffmpeg`/`ffprobe` binaries, prepended to PATH for each conversion |
| `node-id` | Stable identity in cluster mode (auto-generated UUID on first start; override for human-readable identity) |
| `media-extensions` | File extensions treated as media for directory submission, scanning and `/browse` (default: `.mkv`, `.m4v`, `.avi`, `.mov`, `.wmv`, `.ts`, `.flv`, `.webm`) |
| `path-rewrites` | Prefix substitutions applied to incoming webhook paths before routing; overlapping rewrites are matched longest-prefix-first |
| `scan-paths` | Directories for scheduled background scanning |
| `routing` | Path-to-profile / path-to-services mapping (see above) |
| `strict-routing` | Refuse jobs whose paths don't match any `routing` rule (default `false`; webhook gets HTTP 400, scanner skips the file) |
| `default-args` | Args prepended to every conversion regardless of which routing rule matched |
| `smoke-test` | Run an option-generation dry run against the loaded config at startup, then continue (default `true`). The daemon exits with status 1 when it fails. |
| `job-timeout-seconds` | Maximum seconds a conversion may run before its process tree is killed and the job failed (0 = no timeout). CLI `--job-timeout` overrides. |
| `shutdown-grace-seconds` | Longest wait for in-flight jobs on shutdown or restart before they are killed and requeued (default `100`; `0` = job timeout + 5 minutes, or 24 hours with no job timeout). Under Docker keep it below `STOP_GRACE_PERIOD` (2m); `docker stop` drains for the smaller of the two. `POST /shutdown`, `POST /restart` and SIGHUP wait the full grace. |
| `heartbeat-interval` | Seconds between cluster heartbeat updates (PostgreSQL only, default `30`). CLI `--heartbeat-interval` overrides. |
| `stale-seconds` | Seconds without a heartbeat before a node is declared stale and its running jobs requeued (PostgreSQL only, default `120`). CLI `--stale-seconds` overrides. |
| `progress-log-interval` | Seconds between progress log lines for in-flight conversions (default `30`) |
| `recycle-bin-max-age-days` | Opt-in: delete recycle-bin media files older than this many days (default: `0` = keep forever) |
| `recycle-bin-min-free-gb` | Delete oldest recycle-bin files when free space on the mount drops below this many GiB (default: `0` = disabled) |
| `recycle-bin-interval-seconds` | Seconds between recycle-bin cleanup sweeps (default: `300`, minimum `60`) |
| `job-dedupe-window-seconds` | Skip a path whose job completed within this many seconds, for the scanner and webhooks alike (default: `21600`, `0` = disabled). See [Duplicate Suppression](#duplicate-suppression). |
| `job-retention-days` | Opt-in: delete completed, failed and cancelled jobs older than this many days (default: `0` = keep forever; a positive value permanently deletes job rows; lifetime `/stats` totals are kept) |
| `log-ttl-days` | Cluster mode: delete PostgreSQL log entries older than this many days (default `0` = keep forever) |
| `node-expiry-days` | Cluster mode: hard-delete offline nodes after this many days (default `0` = keep forever) |
| `log-archive-dir` | Cluster mode: directory for the gzipped JSONL archive of cluster logs (default: empty, archiving disabled) |
| `log-archive-after-days` | Cluster mode: move logs older than this many days from the database to `log-archive-dir` (default `7`; `0` = disabled) |
| `log-delete-after-days` | Cluster mode: delete archived log files older than this many days (default `0` = keep forever) |
| `concurrency-budget` | Per-node encoder-capacity budget summed over running jobs' `concurrency-cost` (default: `workers`; see [Configuration](configuration.md#profilesnameconcurrency-cost--daemonconcurrency-budget)) |
| `storage-janitor-interval-seconds` | Seconds between storage-janitor sweeps of leftover `*.sma` / `*.smatmp` / zero-byte `*.mp4` in `output-directory` (default: `900`; `<=0` or `null` disables) |
| `storage-janitor-max-age-seconds` | Minimum age in seconds before the janitor deletes a leftover file (default: `21600`; `<=0` or `null` disables) |
| `storage-clear-on-start` | Remove leftover SMA temp files from `output-directory` at daemon startup (default: `false`; see [Storage management](#storage-management--output-directory-clear-on-start)) |
| `config-watch` | Config-file watcher: `enabled` (`true`), `interval-seconds` (`5`), `debounce-seconds` (`2`); see [Auto-reload](#auto-reload-on-file-change) |
| `audit` | Library audit settings (`enabled`, `paths`, `interval-seconds`, `skip-dirs`, `auto-fix.*`, ...); see [Library Audit](library-audit.md) |

The `default-args` list is global only — there is no per-routing-rule
override. Per-rule customisation is expressed by selecting a different
`profile` for that rule.

---

## Concurrency

`--workers` controls how many conversions run at the same time.

- Jobs run up to `--workers` at a time; excess jobs queue
- Resolution order: `--workers` CLI flag > `daemon.workers` in `sma-ng.yml` > schema default (4)
- In Docker, the `SMA_WORKERS` env var is translated to `--workers` by the image's CMD shim,
  so containers can be retuned via `daemon.env` without editing the mounted `sma-ng.yml`

```text
Job 1: /TV/show1.mkv     -> sma-ng.yml profile rq [starts immediately]
Job 2: /Movies/film1.mkv -> sma-ng.yml profile lq [starts immediately]
Job 3: /TV/show2.mkv     -> sma-ng.yml profile rq [waits for an available worker]
```

Check active/waiting jobs: `curl -H "X-API-Key: SECRET" http://localhost:8585/health`

Without credentials, `/health` returns only a minimal liveness view: `status`, `version`, `uptime_seconds` and
`jobs` (counts by status). The node id, `commit`, `active`/`waiting` job lists (media paths and job ids), worker
count and hardware fields need a valid key. When no API key or basic auth is configured every caller is
authenticated and gets the full view. `/metrics` requires the same credentials because its series carry the node
id; point Prometheus at it with `authorization` (Bearer) in the scrape config, or `basic_auth` when
`daemon.username` and `daemon.password` are configured (an API-key-only daemon accepts only Bearer or `X-API-Key`).

Both `/health` (with a key) and `/status` report the running build in two top-level fields:

- `version` — the SMA-NG release version (from package metadata, e.g. `3.1.0`).
- `commit` — the git commit the running image was built from, baked in at
  image build time via the `SMA_GIT_SHA` build-arg. It reads `unknown` on
  bare-metal/source runs that don't set it. Because the semver alone cannot
  distinguish commits within a release, use `commit` to confirm whether a
  specific fix is actually deployed on a node. On `/status`, these fields
  describe the local node answering the request; per-node build info for other
  cluster members is carried in each `cluster[]` entry.

`/health` also returns three additive top-level fields covering hardware
acceleration and fallback metrics — see
[`docs/hardware-acceleration.md`](hardware-acceleration.md#phase-1-observability-health-fallback-policy-capability-probe)
for the full schema. Consumers MUST ignore unknown keys; the daemon
will continue to add additive fields without bumping the API version.

---

## Per-Config Logging

Each config gets a separate rotating log file in `logs/` named after the config file stem:

| Config | Log File |
| ------------------- | ----------------- |
| `config/sma-ng.yml` | `logs/sma-ng.log` |

Rotation: 10MB max, 5 backups. Use `--logs-dir` to change the directory.

### Child log levels

When the daemon runs a conversion, `manual.py --job-id` prefixes each child log record with the token
`SMA_LEVEL=<LEVEL>` and a space (for example `SMA_LEVEL=WARNING`). The worker strips the token and writes the line
to the per-config log at that level. Traceback continuation lines (starting with a pipe and a space) inherit the
level of the record before them. Raw FFmpeg output has no token and stays at `INFO`. As a result,
`GET /logs/<name>?level=WARNING` and `?level=ERROR` return conversion warnings and errors instead of only
daemon-level records. The token is only added with `--job-id`; manual runs print unchanged output.

### Child events

With `--job-id`, `manual.py` also reports job facts to the worker as event frames on its stdout. A frame is one line:
`SMA_EVENT` and a space, then a compact JSON object whose `type` field names the event. The worker reads job facts only
from frames. It never writes a frame to the per-config log or to the job's stored output, and it ignores event types it
does not know.

| `type` | Sent by | Carries | Worker uses it for |
| --- | --- | --- | --- |
| `sma.job.summary` | `manual.py`, before and after converting | source/output media facts, duration, copy encoder | telemetry columns, progress percent |
| `ffmpeg.attempts` | `MediaProcessor`, once per ladder run | tiers, failure classes, encoder | `/health` fallback counters, failure cause, encoder |
| `output.verify` | `MediaProcessor`, when output verification fails | failure class, short reason | failure cause and reason |
| `ffmpeg.progress` | `MediaProcessor`, per FFmpeg stats line | `time_seconds`, `fps`, `speed`, `bitrate_kbps` | the running job's `progress` |
| `sma.final_output` | `manual.py`, after a successful conversion | final output `path` after renames | the "completed successfully" log line |

The human log lines are unchanged: the `ffmpeg.attempts`, `output.verify` and `sma.job.summary` JSON records and the
`SMA_FINAL_OUTPUT: <path>` line are still logged, so log searches and dashboards keep working. Only the raw FFmpeg
stats lines are replaced by `ffmpeg.progress` frames; the throttled `Progress:` log line is unchanged. Without
`--job-id` no frames are printed, and a non-terminal run prints the raw stats lines as before.

The worker always runs the `manual.py` of its own install, so a daemon never runs an older child. After an in-place
update of a non-Docker install (for example `git pull`) while the daemon runs, the old daemon process runs the new
child until it restarts. That daemon does not know `ffmpeg.progress` frames: it writes each one (about two a second)
as an `INFO` line to the per-config log and the job's stored output, and `GET /jobs/<id>` shows no `progress`. Job
facts are not counted twice. Restart the daemon after an in-place update. Docker images ship the daemon and child
together and are not affected.

### FFmpeg Failure Sidecars

When a transcode fails, SMA writes the **complete** ffmpeg stderr (the multi-KB
diagnostic that the daemon log truncates per-line) to a deterministic location:

```text
logs/ffmpeg-stderr/ffmpeg.job<id>.<YYYYMMDD-HHMMSS>.stderr.log
```

The file has two sections: `# ffmpeg cmd:` followed by `# ffmpeg stderr:`.
Each failed conversion also logs the absolute path of the sidecar at `ERROR`
level so it is easy to find. The directory is created on demand and exists
regardless of whether the daemon log goes to a file or stdout (Docker).

The `<id>` comes from the `--job-id` flag the worker passes to the
`manual.py` subprocess. After the job is marked failed, the worker ingests
every matching sidecar into the job's `ffmpeg_stderr` database column and
deletes the files — so query the API rather than scraping the directory:

```bash
curl -H "X-API-Key: SECRET" http://localhost:8585/jobs/123/ffmpeg-stderr
```

Returns the stored stderr as `text/plain`, or 404 if the job doesn't exist
or has no stored stderr (e.g. it failed before ffmpeg ran).

---

## Log Viewer API

Log files can be read programmatically via the API or browsed in the dashboard's log viewer drawer. A log name is
matched against the `.log` files in the logs directory. An unknown name, or a file that resolves outside the logs
directory, returns `404 {"error": "Log not found"}`.

### List log files

```bash
curl -H "X-API-Key: SECRET" http://localhost:8585/logs
```

Returns an array of log file objects:

```json
[
  {"name": "sma-ng", "file": "/app/logs/sma-ng.log", "size": 102400, "mtime": "2024-04-19T12:34:56-04:00"}
]
```

`mtime` is emitted in the daemon host's local timezone and includes the UTC offset.

### Get log content

```bash
# Last 200 lines
curl -H "X-API-Key: SECRET" "http://localhost:8585/logs/sma-ng?lines=200"

# Filter by log level
curl -H "X-API-Key: SECRET" "http://localhost:8585/logs/sma-ng?level=ERROR"

# Filter by job ID
curl -H "X-API-Key: SECRET" "http://localhost:8585/logs/sma-ng?job_id=42"

# Read from byte offset (for polling)
curl -H "X-API-Key: SECRET" "http://localhost:8585/logs/sma-ng?offset=51200"
```

Returns:

```json
{
  "entries": [
    {"timestamp": "2024-04-19T12:00:00-04:00", "level": "INFO", "message": "Starting conversion", "job_id": 42}
  ],
  "file_size": 102400
}
```

Structured timestamps returned by the daemon API use the daemon host's local timezone and include the UTC offset.

**Query parameters:**

| Parameter | Default | Description |
| --------- | ------- | --------------------------------------------------------------------------- |
| `lines` | `500` | Maximum lines to return (newest; max 2000) |
| `level` | — | Minimum log level filter: `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `job_id` | — | Filter entries to a specific job; scans the live file and rotated backups |
| `offset` | — | Return content from this byte offset, at most 2 MiB per request (auto-resets on log rotation) |

With `job_id`, the daemon streams the live log and its rotated backups (`<log>.1` to `<log>.5`, at most 10 MB each)
instead of only the last lines, so jobs that scrolled out of the tail still return their entries (oldest first, newest
`lines` kept). Entries older than the oldest backup are gone. `/tail` and `offset` reads are unchanged.

### Poll for new entries (live tail)

```bash
curl -H "X-API-Key: SECRET" "http://localhost:8585/logs/sma-ng/tail?offset=51200"
```

Use `next_offset` from each response as the `offset` for the next request (it is absent only on a plain tail read; fall
back to `file_size` then). A single poll reads at most 2 MiB, cut at the last complete line, so a large backlog arrives
over several polls and `next_offset` can be smaller than `file_size`. The `offset` parameter is required; a
request without it returns `400`. If the offset is larger than the file (the log rotated), reading restarts at the
beginning. The dashboard log viewer uses this automatically in live mode.

---

## Job Priority

Jobs are dequeued highest-priority-first (default priority is 0). Set priority via the dashboard or API:

```bash
curl -X POST http://localhost:8585/jobs/42/priority \
  -H "X-API-Key: SECRET" \
  -H "Content-Type: application/json" \
  -d '{"priority": 10}'
```

Higher numbers run sooner. Only pending jobs can change priority; any other job returns `409`, and a missing `priority`
or a non-integer value returns `400`. The dashboard has buttons that raise or lower a pending job's priority.

---

## Scheduled Directory Scanning

The daemon can periodically scan directories for new media files and queue them automatically:

```yaml
daemon:
  scan-paths:
    - path: /mnt/local/Media
      interval: 3600
      rewrite-from: /mnt/local/Media
      rewrite-to: /mnt/unionfs/Media
      enabled: true
```

| Field | Description |
| -------------- | ---------------------------------------------------- |
| `path` | Directory to scan |
| `interval` | Scan interval in seconds |
| `rewrite-from` | Path prefix to replace before submitting jobs |
| `rewrite-to` | Replacement prefix |
| `enabled` | Set to `false` to disable without removing the entry |

Files already in the `scanned_files` database table are skipped on subsequent scans; job cleanup and retention
never prune that table. A file is recorded there when it is queued, already has a pending or running job, or had a
job complete within `job-dedupe-window-seconds` (`recently_completed`). Files skipped for `strict-routing`, because
they already match the output extension, because they sit in a recycle bin, or because their routing-profile lookup
failed stay unrecorded and are re-checked on
every scan, so a later config or routing change picks them up. The one exception: the running scanner remembers
files it skipped because they already match the output extension and passes over them until the config is reloaded
or the daemon restarts, so an already-converted library is not re-evaluated file by file on every scan. A reload or
shutdown stops a scan in progress at the next directory. Any file whose extension matches `media-extensions`
is eligible for submission. `.mp4` is excluded from the default list to avoid re-processing already-converted
output; add it explicitly if you want scanning to pick it up.

**Manual batch scan script:**

```bash
# Submit all unscanned media files in a directory
bash scripts/sma-scan.sh /mnt/unionfs/Media/Movies

# Force resubmit everything
bash scripts/sma-scan.sh /mnt/unionfs/Media/Movies --reset

# Dry-run
bash scripts/sma-scan.sh /mnt/unionfs/Media/Movies --dry-run
```

---

## Duplicate Suppression

The scanner, the webhooks (`/webhook/generic`, `/convert`, `/webhook/sonarr`, `/webhook/radarr`) and `POST /jobs` with
kind `convert` share one queue path, so a file is judged the same way however it arrives. `POST /jobs` with another
kind only normalises the path and skips a pending or running job of the same kind; it ignores the completion window and
the skip rules below:

- Paths are normalised (repeated separators, `.` and `..` segments, trailing slash) before the duplicate check, so
  `/media//tv/./ep1.mkv` and `/media/tv/ep1.mkv` are the same file.
- A path with a pending or running job of the same kind is not queued again. A webhook gets
  `200 {"status": "duplicate"}`; the scanner counts the file as handled.
- A path whose job completed within `job-dedupe-window-seconds` (default `21600`, six hours; `0` disables) is not
  queued again either, for every source (this also stops a download client re-grab loop). Failed and cancelled jobs
  never block a retry. A single-file request gets `200 {"status": "skipped", "reason": "recently_completed",
  "job_id": <completed job id>}`; a directory request lists the file under `skipped` with the same `reason` and
  `job_id` (not under `duplicates`); the scanner logs one INFO line `Scanner skipped <path> (recently_completed, job
  <id>)`. `duplicates` is only for pending or running jobs. Conversions queued by the library audit
  (`resources/library_audit`) do not apply the completion window.
- Files that already match the output extension (unless `process-same-extensions` or `force-convert` is set) and
  files inside a configured recycle bin are skipped by the scanner too, as they already are for webhooks. Webhooks
  report `reason: same_as_output_extension` or `reason: recycle_bin`.
- Scanner jobs receive `daemon.default-args` like webhook jobs. A `--profile` or `-p` in `default-args` suppresses
  the routing profile.
- If the routing-profile lookup fails, a webhook or `/jobs` request gets `500` so Sonarr or Radarr retries. The
  scanner logs one WARNING `Profile lookup failed for <path>; skipping until next scan [routing-miss]` and leaves the
  file unrecorded.

The jobs table has no episode or movie identity, so a newer job for a different path of the same episode does not
replace an older pending job; only the same normalised path is deduplicated.

## Recycle Bin Cleanup

The daemon automatically purges old media files from every `recycle-bin` directory configured in any `sma-ng.yml`,
including the global `base.converter.recycle-bin` and any per-rule `daemon.routing[].recycle-bin` override (see
[Configuration Reference](configuration.md#four-bucket-layout)) — for example letting the `/mnt/unionfs/Media/Movies`
and `/mnt/unionfs/Media/TV` library roots each recycle into their own bin (e.g. on a separate NFS share) instead of
sharing one. Two independent eviction triggers run every
`recycle-bin-interval-seconds` (default 5 minutes):

| Trigger | Key | Default | Behaviour |
| -------------- | -------------------------- | ------- | ------------------------------------------------------------------------------- |
| Age | `recycle-bin-max-age-days` | `0` | Delete files recycled more than N days ago (`0` = never delete by age) |
| Space pressure | `recycle-bin-min-free-gb` | `0` | Delete the oldest files first until free space on the mount point exceeds N GiB (`0` = never) |

Both triggers are opt-in and off by default. Set either key to `0` to disable that trigger independently.

```yaml
daemon:
  recycle-bin-max-age-days: 90  # opt in; the default 0 keeps media forever
  recycle-bin-min-free-gb: 50  # opt in; the default 0 never deletes for space
  recycle-bin-interval-seconds: 300
```

### Sharing a bin with Radarr or Sonarr

Point a library's `recycle-bin` at the folder Radarr or Sonarr uses to keep one bin per library. SMA-NG dates each file
when it recycles it, so the Radarr/Sonarr "Recycling Bin Cleanup" age counts from that moment and also purges SMA-NG's
originals. SMA-NG's own triggers then apply to the shared bin too, but only to files directly inside it, not to the
subfolders Radarr and Sonarr create.

Only recognised media file extensions are deleted (`.mp4`, `.mkv`, `.avi`, `.mov`, `.ts`, `.m4v`, `.m2ts`, `.wmv`, `.flv`, `.webm`). NFO files, artwork, and other non-media files are never touched.

The free-space check uses `statvfs` and is mount-point-aware, so it works correctly with CephFS, NFS, and other network filesystems.

---

## Storage management — preflight capacity gate

Before invoking the conversion subprocess, every worker checks that the configured `output-directory` filesystem has
enough free space to hold the converted file. The gate compares `os.path.getsize(input) * output-directory-space-ratio`
against `shutil.disk_usage(output_dir).free`. On shortfall the job is **deferred** (returned to `pending` with a short
`next_attempt_at` backoff) instead of failed — no retry slot is consumed, and the worker frees up to pick the next job.

Behaviour notes:

- The schema default for `output-directory-space-ratio` is `0.0`. Inside the daemon preflight only, a falsy ratio is
  clamped to `1.0` so an operator who forgot to set the ratio still gets a sane "output must fit input" gate. The CLI
  and direct `MediaProcessor` paths keep the original no-op semantics when the ratio is `0.0`.
- An unreachable `output-directory` (ENOENT / permission error) **fails open** — the gate never wedges the queue on a
  misconfigured path; the misconfiguration will surface later when ffmpeg actually tries to write.
- A deferred job is logged as a single-line structured event:
  `{"event":"worker.preflight","result":"deferred","cause":"disk_pressure", "input_path":..., "free_bytes":..., "needed_bytes":...}`.
- The Prometheus counter `sma_failures_total{failure_category="disk", failure_cause="disk_pressure"}` increments on
  every deferral so capacity pressure is alertable.
- CLI users (`manual.py`) get a loud failure instead of a deferral: the new `InsufficientOutputSpace` exception exits
  with status `75` (sysexits `EX_TEMPFAIL`).

## Storage management — janitor

While the daemon runs, a storage janitor periodically sweeps `base.converter.output-directory` for leftovers of
interrupted conversions: files with the configured temporary extension (`.sma`), `*.smatmp` atomic-copy partials and
zero-byte `*.mp4` files. It deletes only files older than `storage-janitor-max-age-seconds` and logs a single-line
summary of what it freed.

| Key | Default | Meaning |
| ---------------------------------- | ------- | ------------------------------------------------------------------ |
| `storage-janitor-interval-seconds` | `900` | Seconds between sweeps. `0`, a negative number or `null` disables the janitor. |
| `storage-janitor-max-age-seconds` | `21600` | Minimum file age before deletion. `0`, a negative number or `null` disables the janitor. |

A configuration reload restarts the janitor with the new values. The output-directory capacity gauges are exported
whether or not the janitor runs; see [Metrics](metrics.md).

## Storage management — output-directory clear on start

When `daemon.storage-clear-on-start: true` (opt-in; the default is `false`), the daemon removes leftover SMA temporary
files from `base.converter.output-directory` once at startup, before the worker pool starts: `*.<temp-extension>`
(default `.sma`), `*.smatmp` and zero-byte `*.mp4`, each only when older than one minute so another node's active
output in a shared directory survives. Final outputs, other files and sub-directories are never deleted. SMA-NG has no
transcode-resume across restarts, so these leftovers are dead weight; the periodic storage janitor removes them as well.

The result is logged as a single-line `{"event":"storage.clear_on_start","output_dir":...,"freed_bytes":N}`.

## Profile concurrency caps and the claim-time advisory lock

When any profile carries `max-concurrent: N` **or** `max-concurrent-per-node: N` **or** `concurrency-cost > 1`
(weighted-budget scheduler active) **or** `priority-weight ≠ 0` (priority-bias ordering active), `claim_next_job`
takes a Postgres transaction-scoped `pg_advisory_xact_lock` before counting running jobs per profile, summing their
costs, and computing the priority-weighted ORDER BY. Without the lock two workers calling claim concurrently both
see "0 running" and both claim a capped job — exactly the race that broke the `hq` cap on sma-master before this
guard landed. The lock is cluster-wide, so claims from different nodes queue behind it too. SQLite does not need the
lock because its connection serialises writers via a process-wide threading lock.

### Weighted-budget scheduler

`profiles.<name>.concurrency-cost` (default `1`) and `daemon.concurrency-budget` (default `daemon.workers`) layer
a *shared* per-node encoder-capacity ceiling on top of the per-profile `max-concurrent` cap. Every job running on
the claiming node contributes its `concurrency-cost`; jobs on other nodes do not count. A candidate claim is refused
when that node's sum + the candidate's cost would exceed the budget. Both gates compose — the tighter wins — so an
operator can keep `hq.max-concurrent: 1` (output-disk saturation reason) alongside `hq.concurrency-cost: 6`
(encoder-bandwidth reason) without redundancy.

`max-concurrent` counts running jobs across every node. `profiles.<name>.max-concurrent-per-node` counts only the
jobs running on the claiming node, so `max-concurrent-per-node: 1` lets each node run one job of that profile. Rows
with no recorded node count for every node. Nodes that predate `max-concurrent-per-node` warn about the unknown key
and ignore it, and during a rolling upgrade they still sum the budget cluster-wide, which only makes them stricter.

`docs/configuration.md` carries the full key reference and a worked sma-master example. Misconfiguration where any
profile's `concurrency-cost` exceeds the effective budget is rejected at config-validation time so a queue can't
silently stall.

### Priority-weighted claim ordering

`profiles.<name>.priority-weight` (default `0`) is added to each row's `jobs.priority` column at the claim
`ORDER BY` step. Effective ordering is `(jobs.priority + profile_weight) DESC, created_at ASC`. The expression is
built from a parameterised `CASE WHEN ? THEN ?` clause whenever at least one weight is non-zero; when every weight
is `0` the emitted SQL is byte-identical to the pre-weighting `ORDER BY priority DESC, created_at ASC` so a
zero-config install sees no behavior change.

Weight composes with ordering only. A high-weighted profile that is at-cap or over-budget is still skipped.

## Job Lifecycle

```mermaid
stateDiagram-v2
    [*] --> pending : webhook received\nor scan match
    pending --> running : worker picks up
    running --> done : conversion succeeded
    running --> failed : error or timeout
    pending --> cancelled : /jobs/id/cancel
    running --> cancelled : /jobs/id/cancel
    failed --> pending : /jobs/requeue
    done --> [*]
    cancelled --> [*]
```

A worker only records `done`/`failed` while the row is still `running` and claimed by its own
node. If the job was cancelled, requeued by stale-node recovery, or claimed elsewhere in the
meantime, the worker's result is discarded and the daemon log shows
`Job N completion discarded: job is no longer running on this node (cancelled or requeued)`.

### Job timeout

Each conversion runs `manual.py` (and the `ffmpeg` it spawns) in its own process group, watched
by a per-job watchdog thread. When `job-timeout-seconds` (or `--job-timeout`) elapses, the
watchdog sends `SIGTERM` to the whole process group, then `SIGKILL` after 5 seconds, and the job
is failed with error `Job timed out after Ns` and failure cause `timeout`. The daemon log records
a single line: `Job N timed out after Ns; killed conversion process tree: <path>`. This works even
when a hung `ffmpeg` keeps the output pipe open. Set the value to `0` to disable the timeout.

Cancelling a running job (`POST /jobs/<id>/cancel`) kills its process tree the same way. The
watchdog also re-reads the job row every 10 seconds, so a cancel or requeue issued from another
node, or from the admin UI on a different node, stops the local conversion within about 10 seconds.

---

## Job Persistence

Jobs are stored in the SQLite or PostgreSQL database configured by `db-url` in the `daemon:` section in `sma-ng.yml`. The database provides restart recovery, job history, cluster coordination, and deduplication across nodes.

```bash
curl -H "X-API-Key: SECRET" http://localhost:8585/stats
# Returns: {"pending": 3, "running": 1, "completed": 150, "failed": 2, "cancelled": 0, "total": 156}

curl -H "X-API-Key: SECRET" "http://localhost:8585/jobs?status=pending"
curl -H "X-API-Key: SECRET" -X POST "http://localhost:8585/cleanup?days=7"
```

Job rows older than the retention window are not deleted unless you opt in; see [Job Retention](#job-retention).
A job is identified by its normalised path: submitting the same path again while a job for it is pending or running
returns the existing job instead of queuing a second one (see [Duplicate Suppression](#duplicate-suppression)).

### Job Retention

Job history is kept forever by default (`daemon.job-retention-days: 0`); nothing prunes jobs automatically.
Retention is opt-in. Set `job-retention-days` to a positive number and every node deletes finished jobs
(status `completed`, `failed` or `cancelled`) whose `completed_at` is older than that many days, on the first
heartbeat after startup and then at most once an hour, on SQLite and PostgreSQL alike. `scanned_files` is
never pruned.

**Warning:** a positive value permanently deletes job rows (paths, errors, timings, sizes). It cannot be undone.
Leave it at `0` unless you want that.

A job completed within `job-dedupe-window-seconds` is never deleted, so retention (and `POST /cleanup?days=0`)
cannot reopen the duplicate-suppression window. `POST /cleanup?days=N` runs the same pass on demand; `days` is required and the request returns 400 without it.

### Lifetime Job Totals

Job counts survive job deletion. Every path that deletes jobs (retention, `POST /cleanup`, the admin
"delete failed" and "delete all" actions, and bulk delete via `POST /jobs/bulk`) adds the deleted
`completed`, `failed` and `cancelled` rows, per status, to the `job_stats_archive` table in the same
transaction as the delete. Deleted `pending` and `running` jobs are not counted: they never finished.

- `GET /stats` and the `/health` and `/status` job counts report live rows plus the archive, per status
  and in `total`.
- `GET /api/metrics?window=all` adds the archive to `kpis.completed`, `kpis.failed`, `kpis.cancelled`,
  `kpis.total` and `kpis.failure_rate_pct`.
- The `24h`, `7d` and `30d` windows, and the duration, size, encoder and per-node figures, use live rows
  only: archived counts carry no timestamps or sizes.

Jobs deleted before this table existed are gone for good. To restore the headline numbers, seed a
baseline once with `POST /stats/archive` (same API key as other admin calls). Counts are added, not
replaced, so send each baseline once. Values must be non-negative integers; anything else returns 400.

```bash
curl -X POST http://localhost:8585/stats/archive \
  -H "X-API-Key: $SMA_API_KEY" -H "Content-Type: application/json" \
  -d '{"completed": 19000, "failed": 120, "cancelled": 15}'
# Returns: {"added": {...}, "stats": {"completed": ..., "total": ...}}
```

**Database tables:** the daemon creates and migrates these tables itself.

| Table | Holds |
| ------------------- | ------------------------------------------------------------------------------------ |
| `jobs` | Every job with its kind, status, priority, timings, telemetry and captured output |
| `scanned_files` | Paths the scheduled scanner has handled; never pruned |
| `job_stats_archive` | Per-status counts of deleted finished jobs (lifetime totals) |
| `cluster_nodes` | Node registry, approval state and heartbeats (PostgreSQL) |
| `node_commands` | Audit trail of drain, pause, restart and shutdown commands (PostgreSQL) |
| `logs` | Cluster-wide log entries (PostgreSQL) |

---

## PostgreSQL (Distributed / Multi-Node)

For multi-node deployments, configure a shared PostgreSQL database so no two nodes ever process the same file.

**Configure:**

Set `daemon.db-url` in `sma-ng.yml`. Database connection details are not read from environment variables.

```yaml
daemon:
  db-url: postgresql://sma:password@db-host:5432/sma
```

**Cluster-specific options:**

- `--heartbeat-interval N` / `daemon.heartbeat-interval` — seconds between node heartbeat updates (default: 30)
- `--stale-seconds N` / `daemon.stale-seconds` — seconds without a heartbeat before a node's running jobs
  are requeued (default: 120)

Stale-node recovery locks the stale `cluster_nodes` rows (`FOR UPDATE SKIP LOCKED`), requeues their
running jobs and marks them offline in a single transaction, so concurrent nodes never recover the same
node twice.

A node recovers other nodes only after its own heartbeats have succeeded for `stale-seconds` without a break. After a
database outage every node looks stale to the first one that reconnects, although its jobs are still running; the wait
lets the others report again and keep their jobs. A failed heartbeat and a start of the daemon are breaks, and so is
too long a gap between two successful heartbeats: more than half of `stale-seconds` or 1.5 times `heartbeat-interval`,
whichever is larger (60 seconds with the defaults). The node logs one line when recovery goes on hold and one when it
resumes. Heartbeats, node commands, the orphan sweep and maintenance do not wait. A node with no break recovers a dead
node after `stale-seconds`, as before.

**Cluster status:** The authenticated `/status` endpoint returns all nodes with their active jobs, worker count, uptime, and last-seen time. The dashboard shows this as a Cluster Nodes panel.

### Node approval

Node approval is enforced in distributed mode:

- New nodes start as `pending` and do not claim jobs.
- Operators can approve or reject nodes from the admin page or with `POST /admin/nodes/<node_id>/approve` and `reject`.
- Rejected and pending nodes continue heartbeating but cannot process media.
- Approved nodes can receive queued drain, pause, resume, restart and shutdown commands, recorded with request metadata.

```mermaid
graph LR
    subgraph NodeA["Node A (sma-ng-host1)"]
        W1["WorkerPool\n4 workers"]
        H1["HeartbeatThread"]
    end
    subgraph NodeB["Node B (sma-ng-host2)"]
        W2["WorkerPool\n2 workers"]
        H2["HeartbeatThread"]
    end
    PG[("PostgreSQL\njobs · scanned_files\nheartbeat")]
    W1 <-->|claim / complete jobs| PG
    W2 <-->|claim / complete jobs| PG
    H1 -->|heartbeat every 30s| PG
    H2 -->|heartbeat every 30s| PG
    PG -->|stale detection → requeue orphaned jobs| W1
    PG -->|stale detection → requeue orphaned jobs| W2
```

**Remote restart/shutdown:** Use the dashboard buttons or API with `?node=<id>`:

```bash
# Restart a specific node
curl -X POST "http://localhost:8585/restart?node=media-server-2" -H "X-API-Key: SECRET"

# Shutdown all nodes
curl -X POST http://localhost:8585/shutdown -H "X-API-Key: SECRET"
```

---

## Config Reload

Reload daemon config without restarting the daemon or interrupting active conversions:

```bash
curl -X POST http://localhost:8585/reload -H "X-API-Key: SECRET"
```

The endpoint answers `200 {"status": "reloading"}` at once and reloads in the background.

Reloaded immediately: `routing`, `path-rewrites`, `scan-paths`, `api-key`, `username`, `password`, `media-extensions`,
`default-args`, `strict-routing`, `ffmpeg-dir`, `job-timeout-seconds`, `progress-log-interval`, the recycle-bin
settings, the storage janitor settings and the `audit` block. A key that you set with a CLI flag (`--api-key`,
`--ffmpeg-dir`) keeps the flag's value.

Not reloaded (require a full restart): `--host`, `--port`, `--workers`, `db-url`, and the heartbeat and stale
intervals.

### Auto-reload on file change

The daemon also watches `sma-ng.yml` and triggers the same reload when the file changes. Editor saves, `mise run deploy:config` deploys, and rsync updates all take effect within `interval-seconds + debounce-seconds` (default 7s) with no operator action.

| Key | Type | Default | Description |
| -------------------------------------- | ---- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `daemon.config-watch.enabled` | bool | `true` | Set to `false` to disable the watcher and require manual `POST /reload` |
| `daemon.config-watch.interval-seconds` | int | `5` | Polling interval. Set to `0` to disable. The watcher uses `os.stat()` once per tick — negligible overhead |
| `daemon.config-watch.debounce-seconds` | int | `2` | After a change is detected, wait this long with no further changes before reloading. Coalesces editor-save bursts and atomic rewrites into a single reload |

The auto-watcher and `POST /reload` share a lock so they cannot race on the scanner / recycle-cleaner thread reassignment that happens during reload. A failed reload (validation error) keeps the previous in-memory settings and waits for the next file change before retrying — no busy-loop on a known-broken config.

---

## Graceful Shutdown / Restart

Both operations drain in-progress conversions before stopping or re-execing. The drain is bounded:
it waits up to `shutdown-grace-seconds` (default `100`, deliberately below the compose
`stop_grace_period` of 2 minutes so the requeue happens before Docker's SIGKILL). Set it to `0` to wait up to the
job timeout plus 5 minutes instead (24 hours when `job-timeout-seconds` is `0`). At that deadline any conversion
still running is killed and its job is returned to `pending` (no retry used, no failure recorded); `jobs.error`
keeps the reason, for example `Interrupted by SIGTERM (exit code -15); requeued`. In-flight jobs are
therefore cut at the grace period and requeued. `POST /shutdown`,
`POST /restart` and SIGHUP wait the full grace; under `docker stop` the drain also ends at Docker's
`STOP_GRACE_PERIOD`, whichever comes first. A conversion that dies from SIGTERM or SIGINT (exit code `-15` or `-2`,
or `143` or `130` when `manual.py` exits on the signal itself), or ends while the worker is stopping, is requeued
the same way. Any other signal death on a
running daemon (SIGKILL/OOM, SIGSEGV) is a normal failure with retry/backoff, for example
`Conversion process failed: killed by signal 9 (exit code -9)`. If the requeue write
fails the row stays `running` and is requeued by `mark_node_offline` in cluster mode, or on the next start for
SQLite. The cluster heartbeat keeps running during the drain so other nodes do not requeue live jobs.
The killed `manual.py` handles `SIGTERM` by stopping ffmpeg, writing the ffmpeg stderr sidecar and removing the
partial output, so the retry starts clean. A real failure records its exit code, for example
`Conversion process failed (exit code 1)`.

```bash
# Shutdown (waits for all active jobs to finish)
curl -X POST http://localhost:8585/shutdown -H "X-API-Key: SECRET"

# Restart (drains then re-execs with same args)
curl -X POST http://localhost:8585/restart -H "X-API-Key: SECRET"

# Restart via signal
kill -HUP $(pgrep -f "python daemon.py")
```

All CLI flags (`--host`, `--port`, `--workers`, etc.) are preserved across restart. No running jobs are reset to
pending.

---

## Environment Variables

The daemon process itself reads no `SMA_*` environment variables for runtime configuration. Use CLI flags for
process-level options and `sma-ng.yml` for persistent daemon settings.

The one exception lives in the Docker image, not the daemon: the image's CMD shim translates `SMA_WORKERS` into the `--workers` flag (see [Concurrency](#concurrency) and `setup/daemon.env.sample`). `SMA_GIT_SHA` is a build-time label only. Everything else is configured in `sma-ng.yml`.

---

## Cluster Mode

Cluster mode adds unique node identity, coordinated fleet management, and aggregated log
visibility on top of the daemon's PostgreSQL backend. PostgreSQL is mandatory regardless of
node count, so any deployment can opt in by simply pointing additional daemons at the same
`db-url`. Single-node deployments operate as a one-node cluster.

### Node Identity

The daemon resolves its identity in this priority order on every startup:

1. `daemon.node-id` already persisted in `sma-ng.yml`. Preserves any UUID an earlier daemon generated so existing approved rows in `cluster_nodes` stay attached to this node.
2. A fresh UUID, generated on the spot and persisted to `sma-ng.yml`. If the persist fails (read-only config dir, wrong uid), the daemon logs a warning and keeps the in-memory UUID for that run; the next restart will generate a new one.

On startup a SQLite daemon requeues every `running` job, whatever node id claimed it, so a changed id never
leaves jobs stuck. A PostgreSQL daemon requeues only its own node id's running jobs; stale-node recovery requeues
the rows of an id that stopped sending heartbeats.

```yaml
daemon:
  # Optional: pin a human-readable identity.
  node-id: media-server-prod-1
```

Whichever value is resolved is used as the cluster identity.

### Shared Work Queue

All nodes pointing at the same PostgreSQL instance share a single job queue. Workers claim
jobs using `SELECT FOR UPDATE SKIP LOCKED`, which prevents two nodes from ever processing
the same file simultaneously.

### Balancing between nodes

With PostgreSQL, a node that is already running a job leaves a pending job to an idle node that could take it, and
claims any other job as usual, in the normal order. The decision is made per job. A node with no running job never
leaves a job for another, so a single node fills all its workers.

Another node counts as idle for a job when all of these hold:

- it is `online`, approved, has workers, has no running job and sent a heartbeat within `daemon.stale-seconds`;
- one of its workers tried to claim within the last 30 seconds (`last_claim_attempt` in the authenticated `/status`
  `cluster[]` entries);
- it can run the job: it does not report the job's media root missing, it has not already handed the job back, and it
  advertises the backend the job's profile requires.

A node that is paused, draining or waiting for approval holds nothing back, and one whose workers have stopped trying to
claim holds work back for at most 30 seconds. Workers poll about every 5 seconds, and a node writes its attempt at most
once every 5 seconds. A node that has not tried to claim yet shows the Unix epoch (1970-01-01 UTC) and does not count as
idle.

The 30 seconds do not limit two kinds of idle node:

- A node on the previous version leaves the field `null` and always counts as claiming, as before.
- A node that keeps trying, but whose own config refuses the job, can hold it back until the busy node has finished its
  running jobs. See [Keep the job limits the same](cluster-operations.md#keep-the-job-limits-the-same).

### Files a node cannot see

Each node checks, on a background thread every 30 seconds, that every media root it serves is a directory: the
enabled `daemon.scan-paths` entries and the `daemon.routing[].match` prefixes, as this node sees them. The `from`
side of `daemon.path-rewrites` is never checked, because it is the remote spelling of a path. When the set of
missing roots changes, the node logs one line, `Media roots missing on this node: [...]` or
`All media roots are visible on this node again`. The heartbeat writes the missing roots to the node's
`missing_roots` field, which the authenticated `/status` shows in `cluster[]`; the unauthenticated view never does.
A hung mount (a network share that stops answering) blocks the check itself: the node keeps using the last known
answer and logs nothing until the mount answers or fails.

With PostgreSQL, a node whose file is missing hands the job to another node instead of failing it. Another node counts
as able to take the job (an "eligible peer") when all of these hold:

- it is approved, has workers and has not already tried the job;
- it did not report the job's root missing in its last heartbeat, and it advertises the backend the job's profile
  requires;
- it sent a heartbeat within the last 15 minutes. Its status does not matter: a node that is restarting shows as
  `offline` for a while. A node whose row was deleted never counts.

While stale-node recovery is on hold on this node (after a start, a database outage or a suspend; see `stale-seconds`
above), the 15 minutes do not apply. An outage longer than that therefore does not fail the queue on the first node that
reconnects.

- A pending job under a root that is missing on this node is not claimed here while there is an eligible peer. A root
  missing on every node is claimed and fails as before. Roots match on path boundaries: `/media` does not cover
  `/media2`.
- When a node claims a job whose file is missing anyway (a deleted file, or a root it does not serve), it records
  itself in the job's `unavailable_nodes` (once) and returns the job to pending, keeping its place in the queue. This
  is not a retry: the retry count does not change. The node skips that job while an eligible peer has not tried it.
  The job shows the note `Path not visible on a node; handed to another node` in its error field while it waits;
  the next node to claim it clears that note, and any other error text is left alone.
- While the only eligible peer is paused, draining or restarting, the job stays pending until that node claims again:
  this is intended, so a bad mount cannot fail the queue while the healthy node is being paused, drained or upgraded.
- When a node leaves for good, the jobs that only it could run wait up to 15 minutes after its last heartbeat. Deleting
  the node ends the wait at once.
- When no eligible peer is left, any node may claim the job again. The worker runs it if the file has appeared, or
  fails it with `Path does not exist`. A file missing on every node therefore fails once, after each node has tried
  it, and never loops.
- Requeueing failed jobs from the admin page or API clears `unavailable_nodes`; automatic retries and stale-node
  recovery keep it.
- A single node and SQLite fail a missing file at once, as before. A node still on the previous version ignores the
  new columns and fails a missing file as before, so during a rolling upgrade the handover applies only between
  upgraded nodes.

### Hardware matching

After startup the daemon reads `sma-ng.yml` through the config loader and test-encodes every hardware backend the
config uses. Base uses a backend through `video.gpu` or a hardware codec name in `video.codec` (for example
`h265_nvenc`). A profile uses it through `requires-gpu`, or through those same settings in the profile merged onto
base, so a profile that inherits `gpu: qsv` from base uses QSV too.

Each user is tested with its own settings, because conversions apply a profile's overrides: the ffmpeg binary
(`converter.ffmpeg`, with `--ffmpeg-dir` first on the `PATH`) and the device (`converter.hwdevices`) of its merged
config. Without a configured device QSV uses `/dev/dri/renderD128`, VAAPI uses the same render node conversions
pick, Vulkan uses device `0`, and NVENC and VideoToolbox use none. Users that end up with the same binary and device
share one test, so a profile that changes neither costs nothing. A backend is advertised only when every distinct
binary and device pair passed. A failed pair logs one warning that names the backend, the profiles that use it and
the first line of ffmpeg's error; the node then does not advertise the backend. A config that cannot be loaded logs
one warning and the node advertises nothing. A profile that cannot be merged logs one warning that names it, the
other profiles are still tested, and a backend that profile requires through `requires-gpu` is not advertised.

A configuration reload checks again in the background: a backend that failed is tried again, a backend that passed
is not tested again unless one of its binaries, devices or the `--ffmpeg-dir` changed, and a backend newly used by a
profile is tested for the first time. The check reads the configuration after any check still running has finished,
so a reload never leaves an older result in place of a newer one. Until a new result arrives the previous one
stands, and a backend never tested is not advertised, so the jobs that need it stay pending. The workers are woken
when a check finishes, and a check that crashes logs one warning and leaves the node advertising nothing new.

The node's heartbeat reports the passing backends (`hwaccel_backends` in `cluster[]`; `hwaccel` shows them
comma-joined). Until the first check finishes the value is `null`, meaning unknown, and an older node that never
reports it stays `null`: neither counts as capable. With PostgreSQL a node never claims a pending job whose profile
sets `requires-gpu` for a backend it does not advertise, and the handover above counts only peers that can run the
job's backend, so a job is never handed to a node that cannot claim it. If no peer can run it, the node fails the
job as before. A node on the previous version ignores the requirement and may claim such a job during a rolling
upgrade. SQLite uses the single node's own result.

The authenticated `/status` reports `pending_unrunnable`: the pending jobs that no `online`, approved node with
workers can run. They stay pending; a capable node that is offline, paused or draining leaves them pending and is
not counted as able to run them.

**Startup cost:** the check runs on a background thread, so the daemon serves and handles signals at once. Until it
finishes the node's backends are unknown (`hwaccel_backends` is `null`): it claims jobs of profiles that name no
hardware as usual and nothing that requires hardware, and it wakes its workers when the check ends. Each distinct
binary and device pair of a backend takes one ffmpeg run with a 15 second timeout. A node whose config gives one
backend and one pair knows its result within about 15 seconds; every further backend or pair can add up to about 15
seconds when its probe hangs. A shutdown during the check stops it before its next probe.

### Node Management

Open any node's admin page (`/admin`) to manage all nodes from the Cluster Nodes table.

**Node grid columns:**

| Column | Description |
| ------------ | ------------------------------------------------------------------------------------- |
| Node | Node name and node id |
| Host | Address the node reported |
| Version | Installed `sma-ng` package version |
| Status | Current node status (see below) |
| Approval | `pending`, `approved` or `rejected` (see [Node approval](#node-approval)) |
| Last Command | The most recent command sent to the node |
| Last Seen | Time of the most recent heartbeat |

**Node status values:**

| Status | Meaning |
| ---------- | -------------------------------------------------------- |
| `online` | Node is running and accepting jobs normally |
| `idle` | Node is running but has no active workers |
| `draining` | Node finished active jobs and stopped accepting new ones |
| `paused` | Workers are frozen; no new jobs are picked up |
| `offline` | Node has not sent a heartbeat within the stale threshold |

**Available actions per node:**

| Action | Behaviour |
| ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Drain** | Node finishes all active jobs, then stops accepting new ones. Stays registered and online but idle. Use this before scheduled maintenance to let work complete gracefully. |
| **Pause** | Workers immediately stop picking up new jobs. Active conversions continue to completion. The node stays registered. |
| **Resume** | Clears a `drain` or `pause` state. Workers resume normal job pickup on the next heartbeat cycle. |
| **Restart** | Graceful restart — drains active jobs, then re-execs with the same arguments. |
| **Shutdown** | Graceful shutdown — drains active jobs, then exits. |

Command dispatch is poll-based. Each node checks for pending commands on every heartbeat tick.
The default heartbeat interval is 30 seconds (`--heartbeat-interval`). Commands are acknowledged
and their status (`pending` → `executing` → `done` / `failed`) is recorded in the `node_commands`
table for auditability.

Remote commands can also be issued via the API. The `approve`, `reject` and `delete` actions work the
same way:

```bash
# Drain a specific node
curl -X POST "http://localhost:8585/admin/nodes/media-server-2/drain" -H "X-API-Key: SECRET"

# Pause a node
curl -X POST "http://localhost:8585/admin/nodes/media-server-2/pause" -H "X-API-Key: SECRET"

# Resume a node
curl -X POST "http://localhost:8585/admin/nodes/media-server-2/resume" -H "X-API-Key: SECRET"
```

`approve` and `reject` accept an optional JSON body `{"note": "..."}` and answer `200`. `drain`, `pause`, `resume`,
`restart` and `shutdown` answer `202` with `{"status": "<action>_requested", "nodes": [...]}`. `delete` answers `200`.
An unknown node returns `404` and an unknown action returns `404`.

Or, from your operator workstation, via mise wrappers that target each
host's local daemon (uses the host key as `node_id`):

```bash
HOST=media-server-2 mise run cluster -- drain
HOST=media-server-2 mise run cluster -- pause
HOST=media-server-2 mise run cluster -- resume
mise run cluster -- upgrade        # rolling drain + deploy:remote, all hosts
```

For runbooks combining these — bootstrap, add a node, roll a config,
zero-loss upgrade, recover a stale node — see
[Cluster Operations](cluster-operations.md).

### Cluster Log Viewer

All nodes write log entries to the shared `logs` PostgreSQL table. The Cluster Logs section of the admin page
aggregates entries from every node.

Each node writes its records from a background thread in batches of 50, or every 5 seconds when fewer are
waiting, so a record appears in the table within about 5 seconds. Pending records are written when the daemon
shuts down or restarts. A slow or unavailable database never blocks logging: if the in-memory queue fills
(10,000 records) further records are dropped, and failed inserts are reported at most once a minute as a
`Could not store N log record(s) in the database` warning in the node's local log. Each stored message is one
line: line breaks, including those in exception tracebacks, appear as ` ⏎ `.

Filter controls:

- **Node** — show logs from one node or all nodes
- **Level** — minimum severity (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`)

Logs are paginated and ordered newest-first.

**API access:**

```bash
# All nodes, last 100 entries
curl -H "X-API-Key: SECRET" "http://localhost:8585/cluster/logs"

# Filter to one node and level
curl -H "X-API-Key: SECRET" "http://localhost:8585/cluster/logs?node_id=media-server-2&level=ERROR"

# Paginate
curl -H "X-API-Key: SECRET" "http://localhost:8585/cluster/logs?limit=50&offset=100"
```

The response is `{"logs": [...], "total": N}` with `total` the number of entries returned. `limit` defaults to `100`
and is capped at `500`. On a SQLite daemon the endpoint answers `503`.

**Log retention:**

Log entries older than `daemon.log-ttl-days` are deleted automatically. Cleanup runs on the first
heartbeat after startup and then at most once an hour per node, and is idempotent — multiple nodes running cleanup concurrently produce no
duplicate deletions.

Cleanup is off by default (`log-ttl-days: 0` keeps logs forever); set a positive number of days to opt in.

When log archival is active (`log-archive-dir` set and `log-archive-after-days` above `0`, see Log Archival),
`log-ttl-days` does not delete anything. The archiver is then the only thing that removes log rows, and it deletes
only rows it has written to an archive file, so no log is lost before it is archived. Rows that could not be
archived stay in the database and are retried every hour.

### Config Is Per Node

Each node reads its own `sma-ng.yml`; the daemon never merges config from the database. `mise run deploy:config`
builds and pushes that file to every host. There is no shared cluster config: the former `/admin/config` and
`/admin/nodes/<node_id>/push-config` endpoints were removed and return `404`. Existing PostgreSQL databases keep
their unused `cluster_config` table; new databases do not create it, and it is safe to drop by hand.

### Node Expiry

Offline nodes remain in the `cluster_nodes` table until explicitly deleted or until the
automatic expiry TTL elapses. Expiry is useful for long-running clusters where decommissioned
nodes accumulate over time.

Configure the expiry threshold in `sma-ng.yml`:

```yaml
daemon:
  # Days after which offline nodes are hard-deleted from the registry (default 0).
  # 0 keeps node records forever; set a positive number to opt in.
  node-expiry-days: 30
```

When a node's `last_seen` timestamp is older than `node-expiry-days`, the node row and all
its pending `node_commands` rows are deleted by the next hourly maintenance pass of any running node.

Only nodes in `offline` status are eligible for expiry. Online, paused, draining, and idle
nodes are never expired automatically regardless of the threshold.

### Log Archival

By default, log rows older than `log-ttl-days` are deleted from PostgreSQL. Log archival
provides an alternative: while archival is active, `log-ttl-days` is not applied (so a short TTL cannot delete
rows before they are archived) and aged rows are moved to compressed JSONL files on the local filesystem
before being removed from the database.

Configure archival in `sma-ng.yml`:

```yaml
daemon:
  # Directory for archived cluster log files (gzipped JSONL, per node and day).
  # Set to null to disable log archival.
  log-archive-dir: /mnt/logs/sma-archive

  # Move cluster logs older than this many days from DB to log-archive-dir.
  # Set to 0 to disable archival (logs are deleted per log-ttl-days instead).
  log-archive-after-days: 7

  # Delete archived log files older than this many days from log-archive-dir.
  # 0 (the default) keeps archive files forever; set a positive number to opt in.
  log-delete-after-days: 90
```

**Archive layout:**

```text
log_archive_dir/
  <node_id>/
    2025-01-14.20250121T090012Z-3f9c1a2b.jsonl.gz   # <log day>.<run time>-<random>
    2025-01-14.20250121T100015Z-81d0e7c4.jsonl.gz   # a later run, same log day
    2025-01-15.20250122T090010Z-5a2e44f0.jsonl.gz
  <other-node-id>/
    2025-01-14.20250121T090013Z-c07b9e11.jsonl.gz
```

The cutoff rolls forward every hour, so one log day reaches the archive over several runs. Each run writes new
files and never replaces an earlier one; read every file whose name starts with the day to get all its records.
Each `.jsonl.gz` file contains newline-delimited JSON records with fields `id`, `node_id`, `level`, `logger`,
`message`, and `timestamp`.

**Archival guarantees:**

- Files are written atomically (a uniquely named temporary file, then `os.replace`). A partial write never
  leaves a truncated archive.
- A DB row is deleted only after the file holding it has been written, and only that exact row (by id). If a
  file fails to write, its rows stay in the DB and the next run retries them.
- Rows that pass the cutoff while a run is writing are left for the next run, never deleted unarchived.
- Pruning old archive files (`log-delete-after-days`) runs independently of archival.

Archival runs on the first heartbeat after startup and then at most once an hour on every node. Each run locks the
rows it archives (`FOR UPDATE SKIP LOCKED`), so nodes archiving at the same time never write the same row twice.

### Cluster Configuration Reference

Add these fields to the `daemon:` section of `sma-ng.yml`:

| Setting | Default | Description |
| ------------------------------- | ----------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `daemon.node-id` | *(auto-generated UUID)* | Unique node identity. Generated on first start and persisted. Set this field explicitly for a human-readable stable identity. |
| `daemon.heartbeat-interval` | `30` | Seconds between heartbeat updates. CLI `--heartbeat-interval` overrides. |
| `daemon.stale-seconds` | `120` | Seconds without a heartbeat before a node is declared stale and its jobs requeued. CLI `--stale-seconds` overrides. |
| `daemon.log-ttl-days` | `0` | Delete cluster log entries in PostgreSQL older than this many days. `0` keeps them forever. |
| `daemon.node-expiry-days` | `0` | Days after which offline nodes are hard-deleted. `0` keeps node records forever. |
| `daemon.log-archive-dir` | `""` (disabled) | Filesystem path for gzipped JSONL log archives. Leave it empty to disable archival. |
| `daemon.log-archive-after-days` | `7` | Move DB log rows older than this many days to `log-archive-dir`. Set to `0` to disable archival. |
| `daemon.log-delete-after-days` | `0` | Delete archive files older than this many days from `log-archive-dir`. `0` keeps archives forever. |

```yaml
daemon:
  # node-id is auto-generated as a UUID on first start and persisted here.
  # Override only if you need a human-readable cluster identity.
  node-id: null
  # Days to retain cluster log entries in PostgreSQL. 0 (default) keeps them forever.
  log-ttl-days: 0
  # Days after which offline nodes are hard-deleted from the registry.
  # 0 (default) keeps node records forever.
  node-expiry-days: 0
  # Directory for archived cluster log files (gzipped JSONL, per node and day).
  # Leave empty to disable log archival.
  log-archive-dir: ''
  # Move cluster logs older than this many days from DB to log-archive-dir.
  # Set to 0 to disable archival (logs are deleted per log-ttl-days instead).
  log-archive-after-days: 7
  # Delete archived log files older than this many days from log-archive-dir.
  # 0 (default) keeps archive files forever.
  log-delete-after-days: 0
```
