"""Command surface of the in-image `sma` client.

argv mirrors what the user typed after ``sma``; argstat indexes refer to
positions in that argv (0 = first word). Global flags come before the
command. Messages for the user go to stderr; tool output and --json go to
stdout; a throwaway run's plan goes to ``<plan dir>/plan``.
"""

from __future__ import annotations

import json
import os
import sys

from resources.cli import clientconfig, daemonctl, hostfacts, manage, mounts, releases, remote, routing, throwaway
from resources.cli.errors import CliError, Unreachable, UsageError
from resources.version import get_commit, get_version

USAGE = """\
usage: sma [--target NAME] [--local] [--wait] [--json] [--mount PATH]... [-q] COMMAND [ARGS]

Commands (queued on the daemon when one answers, otherwise run in a throwaway
container that mounts the paths you name):
  convert PATH... [ARGS]   convert, tag and file media (manual.py -a)
  preview PATH [ARGS]      print the conversion plan only (manual.py -oo)
  repair PATH... [-n]      stream-copy repair of damaged media (repair.py)
  audit PATH [ARGS]        library audit report (manual.py --audit)
  rename PATH [ARGS]       rename with SMA naming templates (rename.py)
  codecs                   list supported codecs (throwaway container)
  shell [ARGS]             bash in a throwaway container, current directory mounted

Daemon jobs and settings:
  daemon up [--media PATH]... [--port N] | down | restart | status | logs | upgrade
  logs                     same as daemon logs
  jobs [list|show ID|logs ID [-f]|cancel ID]
  target add NAME URL [--api-key-stdin] | list | use NAME | rm NAME
  map add TARGET LOCAL REMOTE | list [TARGET] | rm TARGET LOCAL

  status                   same as daemon status: container, health, version, jobs
  upgrade [TAG]            update the image and this command
  version                  host command, image and daemon versions; flags a newer GitHub release
  help                     this text

Options:
  --target NAME            send to this daemon (default: default-target, else a local daemon if one answers)
  --local                  run in a throwaway container even when a daemon answers
  --wait                   follow daemon jobs until they finish (default: queue them and print the job ids)
  --no-wait                only queue the job; the default for every command except preview
  --json                   machine-readable output on stdout
  --mount PATH             also mount PATH in throwaway runs (repeatable; only if it exists)
  -q, --quiet              fewer messages from sma itself

Environment:
  SMA_DAEMON=HOST[:PORT]   send to the daemon at this address (default port 8585)
"""

MANAGE_COMMANDS = ("jobs", "target", "map", "daemon", "logs")
DAEMON_COMMANDS = set(remote.KINDS)


def _parse_globals(argv):
  """Return (options, index of the command word)."""
  opts = {"local": False, "quiet": False, "mounts": [], "target": None, "wait": None, "json": False}
  i = 0
  while i < len(argv):
    arg = argv[i]
    if arg == "--local":
      opts["local"] = True
    elif arg in ("-q", "--quiet"):
      opts["quiet"] = True
    elif arg in ("--wait", "--no-wait"):
      opts["wait"] = arg == "--wait"
    elif arg == "--json":
      opts["json"] = True
    elif arg in ("--mount", "--target"):
      if i + 1 >= len(argv):
        raise UsageError("sma: %s needs a value" % arg)
      if arg == "--mount":
        opts["mounts"].append(i + 1)
      else:
        opts["target"] = argv[i + 1]
      i += 1
    elif arg in ("-h", "--help"):
      return opts, None
    elif arg.startswith("-"):
      raise UsageError("sma: unknown option %s (see 'sma help')" % arg)
    else:
      return opts, i
    i += 1
  return opts, None


def _daemon_health(env, opts):
  """(target, /health document) of the daemon `sma` would use, or (None, None) when none answers."""
  try:
    cfg = clientconfig.load(env)
    facts = hostfacts.load(env)
    resolved = routing.resolve_target(cfg, opts.get("target"), env.get("SMA_TARGET"), env.get("SMA_DAEMON"))
    return resolved.target, routing.client_for(resolved.target, facts, timeout=2.0).health(timeout=2.0)
  except CliError:
    return None, None


def _refuse_container_commands(command, args, opts):
  """The client-only sma has no image or engine: it can only talk to a daemon."""
  if opts["local"] or command in ("codecs", "shell") or (command == "daemon" and args[:1] not in ([], ["status"])):
    what = "--local" if opts["local"] else " ".join([command, *args[:1]]) if command == "daemon" else command
    raise UsageError("sma: %s needs the SMA-NG image, and this is the client-only sma; run it on the daemon's host" % what)


def version(env, opts, out, check=None):
  """Image and daemon versions, and whether either is older than the latest GitHub release."""
  image_version, image_commit = get_version(), get_commit()
  target, health = _daemon_health(env, opts)
  latest, latest_error = None, None
  if env.get("SMA_NO_UPDATE_CHECK"):
    latest_error = "skipped (SMA_NO_UPDATE_CHECK)"
  else:
    try:
      latest = (check or releases.latest_release)(env.get("SMA_RELEASE_REPO"))
    except releases.ReleaseCheckError as exc:
      latest_error = "unknown (%s)" % exc
  latest_version = latest["version"] if latest else None
  daemon_version = (health or {}).get("version")
  image_outdated = releases.is_outdated(image_version, latest_version)
  daemon_outdated = releases.is_outdated(daemon_version, latest_version)
  if opts.get("json"):
    out.write(
      json.dumps(
        {
          "image": {"version": image_version, "commit": image_commit, "outdated": image_outdated},
          "daemon": {"url": target.url, "version": daemon_version, "commit": (health or {}).get("commit"), "outdated": daemon_outdated} if health and target else None,
          "latest": latest,
          "latest_error": latest_error,
        }
      )
      + "\n"
    )
    return 0
  out.write(("sma client: " if hostfacts.client_only(env) else "sma image: ") + "%s (commit %s)%s\n" % (image_version, image_commit, " - out of date" if image_outdated else ""))
  if health and target:
    commit = ((health.get("commit") or "")[:7]) or ("unavailable without API key" if "commit" not in health else "unknown")
    out.write("daemon:    %s (commit %s) at %s%s\n" % (daemon_version or "unknown", commit, target.url, " - out of date" if daemon_outdated else ""))
  if latest:
    out.write("latest:    %s%s\n" % (latest_version, " (released %s)" % latest["published"] if latest.get("published") else ""))
  else:
    out.write("latest:    %s\n" % latest_error)
  if image_outdated:
    out.write("sma: a newer release (%s) is available: %s\n" % (latest_version, "rerun install-smang.sh --client-only" if hostfacts.client_only(env) else "run sma upgrade"))
  if daemon_outdated:
    how = "upgrade it on its host" if hostfacts.client_only(env) else "run sma daemon upgrade"
    out.write("sma: the daemon runs %s; %s is available: %s\n" % (daemon_version, latest_version, how))
  if latest and image_outdated is False and daemon_outdated is not True:
    out.write("sma: up to date\n")
  return 0


def write_plan(plan, plan_dir):
  path = os.path.join(plan_dir, "plan")
  tmp = path + ".tmp"
  with open(tmp, "w", encoding="utf-8") as f:
    f.write(plan.serialize())
  os.replace(tmp, path)


def run(argv, env=None, out=None, err=None, stdin=None, client=None):
  env = os.environ if env is None else env
  out = out or sys.stdout
  err = err or sys.stderr
  opts, idx = _parse_globals(argv)
  if idx is None:
    out.write(USAGE)
    return 0 if ("-h" in argv or "--help" in argv) else 2
  command, args = argv[idx], argv[idx + 1 :]
  if command == "help":
    out.write(USAGE)
    return 0
  if command == "version":
    return version(env, opts, out)
  if command == "upgrade":
    raise UsageError("sma: to upgrade, rerun install-smang.sh%s" % (" --client-only" if hostfacts.client_only(env) else ""))
  if command == "_wait-health":
    # Runs inside the daemon container as the last step of `sma daemon up`.
    if len(args) != 2:
      raise UsageError("sma: _wait-health URL SECONDS")
    return daemonctl.wait_health(args[0], int(args[1]))
  if command == "logs":
    command, args, idx = "daemon", ["logs", *args], idx - 1
  if command == "status":
    command, args, idx = "daemon", ["status", *args], idx - 1
  if command not in throwaway.COMMANDS and command not in MANAGE_COMMANDS:
    raise UsageError("sma: unknown command %r (see 'sma help')" % command)
  if command in DAEMON_COMMANDS:
    for flag in ("--wait", "--no-wait"):
      if flag in args:
        raise UsageError("sma: %s goes before the command: sma %s %s ..." % (flag, flag, command))
  client_only = hostfacts.client_only(env)
  if client_only:
    _refuse_container_commands(command, args, opts)

  cfg = clientconfig.load(env)
  if command == "target":
    return manage.target(args, cfg, env, out, err, stdin=stdin or sys.stdin)
  if command == "map":
    return manage.mapping(args, cfg, env, out, err)

  facts = hostfacts.load(env, argv=argv)
  opts["env_target"] = env.get("SMA_TARGET")
  opts["env_daemon"] = env.get("SMA_DAEMON")
  if command == "jobs":
    return manage.jobs(args, cfg, facts, opts, out, err)
  if command == "daemon":
    verb = args[0] if args else "status"
    if verb == "status":
      target = routing.resolve_target(cfg, opts["target"], opts["env_target"], opts["env_daemon"]).target if client_only else None
      return daemonctl.status(facts, cfg, env, out, as_json=opts["json"], target=target)
    plan = daemonctl.build(verb, args[1:], idx + 2, facts, cfg, env)
    write_plan(plan, env.get("SMA_PLAN_DIR") or hostfacts.DEFAULT_PLAN_DIR)
    return 0

  if command in DAEMON_COMMANDS:
    resolved = routing.resolve_target(cfg, opts["target"], opts["env_target"], opts["env_daemon"])
    daemon = routing.decide(resolved, facts, local=opts["local"], warn=lambda m: err.write(m + "\n"), client=client)
    if daemon is not None:
      # A preview is only its output; every other command does its work in the queue.
      wait = command == "preview" if opts["wait"] is None else opts["wait"]
      return remote.run(command, args, idx + 1, facts, resolved, daemon, out, err, wait=wait, as_json=opts["json"], quiet=opts["quiet"])
    if client_only:
      raise Unreachable("sma: no daemon answers at %s; set SMA_DAEMON=HOST[:PORT], or use sma target add and sma target use" % resolved.target.url)

  extra = [facts.stat_for(i).abspath for i in opts["mounts"]] + list(cfg.extra_mounts)
  req = throwaway.Request(command=command, args=tuple(args), first_index=idx + 1, extra_mounts=tuple(extra))
  plan = throwaway.build_plan(req, facts, config_dirs=mounts.config_paths(env.get("SMA_CONFIG_DIR")))
  write_plan(plan, env.get("SMA_PLAN_DIR") or hostfacts.DEFAULT_PLAN_DIR)
  if command in DAEMON_COMMANDS and not opts["local"] and not opts["quiet"]:
    err.write("sma: no daemon answers at %s; running in a throwaway container, not the job queue (sma daemon up starts one)\n" % resolved.target.url)
  return 0


def main(argv=None, env=None):
  try:
    return run(sys.argv[1:] if argv is None else argv, env=env)
  except CliError as exc:
    sys.stderr.write("%s\n" % exc)
    return exc.exit_code
  except KeyboardInterrupt:
    sys.stderr.write("\n")
    return 130
