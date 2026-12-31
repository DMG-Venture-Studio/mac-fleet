"""fleet: provision your Macs and offload work to whichever one has room."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import audit as audit_mod
from . import board as board_mod
from . import config, discover, doctor, drain, engines, events, insights, lanes, loadguard, logs, mesh, probe, queue, wait, waitroom
from . import local as localmac
from . import init as init_mod
from . import out
from . import roles as roles_mod
from . import worker_setup as ws
from .config import ADMIN_KEY, HOSTS, KEYS, RETIRED, ROOT, STATE, TARGETS
from .exec_ import DEFAULT_EXEC_CPUS
from .place import Needs, place


def _ssh_dir() -> Path:
    return Path(os.environ.get("FLEET_SSH_DIR", Path.home() / ".ssh"))


def _ssh_base(user: str, ip: str) -> list[str]:
    return [
        "ssh",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=8",
        f"{user}@{ip}",
    ]


def authorize(t: dict) -> bool:
    """Make sure the admin key works on the target; ask for its password once if not."""
    key_ok = subprocess.run(
        ["ssh", "-i", str(ADMIN_KEY), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes"]
        + _ssh_base(t["user"], t["ip"])[1:]
        + ["true"],
        capture_output=True,
    )
    if key_ok.returncode == 0:
        return True
    print(f"\n{t['hostname']}: first contact. Enter the macOS password for {t['user']} on that Mac.")
    remote = "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
    res = subprocess.run(
        ["ssh", "-o", "PubkeyAuthentication=no"] + _ssh_base(t["user"], t["ip"])[1:] + [remote],
        input=mesh.pub(ADMIN_KEY) + "\n",
        text=True,
    )
    if res.returncode != 0:
        print(f"{t['hostname']}: could not install the key. Is Remote Login on, and is {t['user']} the right account?")
        return False
    return True


def _load_hosts() -> list[dict]:
    if not HOSTS.exists():
        return []
    return [json.loads(p.read_text()) for p in sorted(HOSTS.glob("*.json"))]


def sync_driver(known: dict[str, dict]) -> list[str]:
    """Write ssh config and docker contexts on this machine, and state/fleet.json."""
    notes: list[str] = []
    ssh_dir = _ssh_dir()
    mesh.ensure_include_local(ssh_dir)
    ssh_cfg = ssh_dir / "config.d" / "fleet"
    ssh_cfg.write_text(mesh.render_config(known, str(ADMIN_KEY)))
    ssh_cfg.chmod(0o600)

    hosts = _load_hosts()
    docker = shutil.which("docker")
    wants_ctx = False
    summary = []
    for h in hosts:
        prof = h.get("profile") or {}
        ctx = None
        if "orbstack" in prof.get("casks", []):
            wants_ctx = True
            ctx = h["hostname"]
            if docker:
                exists = subprocess.run([docker, "context", "inspect", ctx], capture_output=True).returncode == 0
                desc = f"fleet {prof['role']} ({h['specs']['ram_gb']} GB, {prof['lanes']} lanes)"
                subprocess.run(
                    [docker, "context", "update" if exists else "create", ctx,
                     "--docker", f"host=ssh://{h['name']}", "--description", desc],
                    capture_output=True,
                )
        summary.append(
            {
                "name": h["name"],
                "ssh": h["name"],
                "docker_context": ctx if docker else None,
                "role": prof.get("role"),
                "lanes": prof.get("lanes", 0),
                "ram_gb": h["specs"]["ram_gb"],
                "arch": h["specs"]["arch"],
                "x86": prof.get("x86", False),
                "error": h.get("error"),
            }
        )
    if wants_ctx and not docker:
        notes.append("No docker CLI here, so no Docker contexts were created. Install OrbStack (it includes the CLI) or `brew install docker`, then rerun.")
    (STATE / "fleet.json").write_text(
        json.dumps(
            {
                "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "total_lanes": sum(s["lanes"] or 0 for s in summary if not s["error"]),
                "hosts": summary,
            },
            indent=2,
        )
        + "\n"
    )
    return notes


def print_table() -> None:
    hosts = _load_hosts()
    if not hosts:
        print("No machines provisioned yet. Run `fleet up`.")
        return
    rows = [("NAME", "ROLE", "CPU", "C/T", "RAM", "LANES", "MACOS", "POWER", "DOCKER")]
    for h in hosts:
        s, p, hl = h["specs"], h.get("profile") or {}, h.get("health") or {}
        rows.append(
            (
                h["name"],
                p.get("role", "-") if not h.get("error") else "ERROR",
                s["cpu"][:28],
                f"{s['cores']}/{s['threads']}",
                f"{s['ram_gb']}G",
                str(p.get("lanes", "-")),
                s["macos"],
                "battery" if s["laptop"] else "AC",
                hl.get("docker", "-"),
            )
        )
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
    total = sum((h.get("profile") or {}).get("lanes", 0) for h in hosts if not h.get("error"))
    print(f"\nTotal lane capacity: {total}")
    for h in hosts:
        p = h.get("profile") or {}
        items = ([h["error"]] if h.get("error") else []) + p.get("warnings", []) + p.get("manual", [])
        setup = [ws.summary_lines(r) for r in p.get("setup", [])]
        if items or setup:
            print(f"\n{h['name']}:")
            for i in items:
                print(f"  - {i}")
            for lines in setup:
                print(f"  - {lines[0]}")
                for x in lines[1:]:
                    print(f"  {x}")


def _setup_plan(cfg: config.Config) -> None:
    """Print which repos' .fleet/worker-setup.sh `fleet up` will run on each worker."""
    repos = ws.setup_repos(cfg)
    if repos:
        print("\nWorker setup (each repo's committed .fleet/worker-setup.sh, run on every worker):")
    for r in repos:
        try:
            sha, _ = ws.read_script(r)
            print(f"  {r.name:<16} @{sha[:7]}  from {r.raw_path}")
        except ws.SetupError as e:
            print(f"  {r.name:<16} skipped: {e}")


def cmd_up(args: argparse.Namespace) -> int:
    cfg = config.load()
    peers, notes = discover.fleet_peers(discover.tailscale_status(), cfg.prefix)
    known = mesh.load_known()
    mesh.ensure_key(ADMIN_KEY, "fleet-admin")
    for p in peers:
        over = cfg.machines.get(p.name, {})
        known[p.name] = {"hostname": p.hostname, "ip": p.ip, "user": over.get("ssh_user", cfg.ssh_user)}
        mesh.ensure_key(KEYS / p.name, p.hostname)
    mesh.save_known(known)

    seen = {p.name for p in peers}
    print("Fleet on the tailnet:")
    for p in peers:
        print(f"  {p.name:<12} {p.ip:<16} {'online' if p.online else 'offline'}")
    for name in sorted(set(known) - seen):
        print(f"  {name:<12} {known[name]['ip']:<16} not on tailnet (run `fleet rm {name}` to retire)")
    for n in notes:
        print(f"  note: {n}")

    online = [p for p in peers if p.online]
    if args.only:
        wanted = {x.strip() for x in args.only.split(",")}
        online = [p for p in online if p.name in wanted]
    if not online:
        print("\nNothing online to provision. On a new Mac, run: bash bootstrap.sh <name>")
        return 1

    targets = [{"name": p.name, "hostname": p.hostname, "ip": p.ip, "user": known[p.name]["user"]} for p in online]
    TARGETS.write_text(json.dumps(targets, indent=2) + "\n")
    from . import versions
    for t in targets:
        pin = versions.held().get(versions.held_key(t["name"], "lane-runner"))
        if pin:
            print(f"  note: {t['name']}'s lane runner is {versions.PINNED} at {pin['version'][:12]}; that one is installed")
    _setup_plan(cfg)
    if args.plan:
        print(f"\nPlan: provision {', '.join(t['name'] for t in targets)}. Wrote {TARGETS}.")
        return 0

    targets = [t for t in targets if authorize(t)]
    TARGETS.write_text(json.dumps(targets, indent=2) + "\n")
    if not targets:
        return 1

    # --dry shows pyinfra's change table; -y would skip it.
    cmd = [sys.executable, "-m", "pyinfra", "inventory.py", "deploy.py"]
    cmd += ["--dry"] if args.dry else ["-y"]
    log_path = logs.up_log_path()
    held = os.environ.get("FLEET_UPDATE_FD")  # `doctor --fix`: pyinfra keeps the worker's update lock while it runs
    with log_path.open("w") as log, subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                                     pass_fds=[int(held)] if held else []) as proc:
        for line in proc.stdout:
            sys.stdout.write(line)
            log.write(line)
    rc = proc.returncode
    print(f"(full output saved to {log_path})")
    for n in sync_driver(known):
        print(f"note: {n}")
    print()
    print_table()
    return rc



def _json(obj) -> None:
    out.emit_json(obj)


def _table(rows: list[tuple]) -> None:
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip())


def cmd_status(args: argparse.Namespace) -> int:
    from . import status
    return status.run(args.brief, args.json, args.hook, not args.no_refresh, can_start_only=args.can_start)


def cmd_preflight(args: argparse.Namespace) -> int:
    from . import preflight
    r = preflight.run(args.hosts or None, args.docker, args.timeout)
    if args.json:
        _json(r)
    else:
        print(r["verdict"] if not r["workers"] else preflight.render(r))
    return 0 if r["ok"] else (2 if r["state"] in ("not_set_up", "worker") else 1)


def cmd_ls(args: argparse.Namespace) -> int:
    if args.json:
        fleet_json = STATE / "fleet.json"
        _json({"fleet": json.loads(fleet_json.read_text()) if fleet_json.exists() else None, "hosts": _load_hosts()})
        return 0
    print_table()
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    cfg = config.load()
    views = probe.probe_all(cfg, args.hosts or None)
    if args.json:
        _json(views)
        return 0
    if not views:
        print("No machines known yet. Run `fleet up`.")
        return 1
    rows = [("NAME", "UP", "ARCH", "LANES", "MEM FREE", "LOAD", "POWER", "CPU", "ORBSTACK", "LINK", "TOOLS")]
    for v in views:
        if not v.get("reachable"):
            rows.append((v["name"], "no", "-", "-", "-", "-", "-", "-", "-", "-", v.get("error", "")[:40]))
            continue
        link = v.get("link", {})
        rows.append((
            v["name"], "yes", v["arch"], f"{v['lanes_running']}/{v['lanes_capacity']}",
            f"{v['mem_free_pct']:.0f}% of {v['mem_total_gb']:.0f}G", f"{v['load1']:.1f}",
            "AC" if v["on_ac"] else "battery", f"{v['cpu_speed_limit']:.0f}%", "up" if v["docker"] else "down",
            f"{link.get('class')}" + (f" {link['ms']:g}ms" if link.get("ms") is not None else ""),
            ",".join(t for t, ok in v.get("tools", {}).items() if ok) or "-",
        ))
    _table(rows)
    return 0


def _views(cfg: config.Config, fresh: bool, secrets: list[str] | None = None, fast: bool = False) -> tuple[list[dict], float]:
    views = None if fresh else probe.cached(cfg)
    if views is not None and secrets:
        # A cached probe that didn't check one of these secret names can't answer for it.
        if any(v.get("reachable") and any(s not in (v.get("secrets") or {}) for s in secrets) for v in views):
            views = None
    if views is None:
        views = probe.probe_all(cfg, secrets=secrets, fast=fast)
    ts = json.loads(config.PROBE.read_text())["ts"] if config.PROBE.exists() else 0
    return views, ts


def _job_needs(job: dict) -> Needs:
    needs = Needs.from_dict(job.get("needs"))
    needs.scoped_secrets = lanes.scoped(job)
    needs.uses_claude = lanes.uses_claude(job)
    if needs.repo is None:
        try:
            needs.repo = lanes.repo_info(job.get("repo"))[1]
        except lanes.LaneError:
            pass
    return needs


def _decide(cfg: config.Config, job: dict, fresh: bool, reserve: str | None = None, fast: bool = False):
    """Place the job. With `reserve` (a lane id), a chosen worker is held for it before this returns:
    placement and the reservation happen under one lock, so parallel execs see each other."""
    needs = _job_needs(job)
    views, ts = _views(cfg, fresh, needs.secrets, fast)
    with lanes.lock():
        d = place(needs, views, lanes.pending_by_host(ts, views), cfg.local_below_min, lanes.cpus_by_host(),
                  lanes.updating_hosts())
        if reserve and d.host not in (None, "local"):
            lanes.reserve(job, d.host, d.reason, reserve)
    _log_placement(needs, job, d)
    return d


def _log_placement(needs: Needs, job: dict, d) -> None:
    logs.placement({"source": "place", "repo": needs.repo, "title": job.get("title") or job["command"][:60],
                    "host": d.host, "reason": d.reason, "rejected": d.rejected})


def _job_from_args(args: argparse.Namespace) -> dict:
    if args.job:
        return lanes.load_job(args.job)
    return {"command": "true", "needs": json.loads(args.needs or "{}")}


def cmd_place(args: argparse.Namespace) -> int:
    cfg = config.load()
    d = _decide(cfg, _job_from_args(args), args.fresh)
    if args.json:
        _json(d.to_dict())
    else:
        print(f"→ {d.host or 'nowhere'}: {d.reason}")
        for r in d.ranked[1:]:
            print(f"  also {r['host']} (score {r['score']}): {r['why']}")
        for h, why in d.rejected.items():
            print(f"  not {h}: {why}")
    return 0 if d.host else 2


def cmd_run(args: argparse.Namespace) -> int:
    if args.wait:
        return _run_wait(args)
    if args.timeout:
        raise ValueError("--timeout only applies with --wait")
    if args.here:
        raise ValueError("--here only applies with --wait")
    cfg = config.load()
    job = lanes.load_job(args.job)
    lid = args.id or job.get("id") or lanes.new_id()
    if args.host:
        host, reason = args.host, "host chosen by caller"
        if host not in mesh.load_known():
            print(f"{host} is not in the fleet.", file=sys.stderr)
            return 1
        with lanes.lock():
            lanes.reserve(job, host, reason, lid)
    else:
        d = _decide(cfg, job, args.fresh, reserve=lid)
        if d.host in (None, "local"):
            if args.json:
                _json({"dispatched": False, **d.to_dict()})
            else:
                print(f"Not offloaded: {d.reason}")
                for h, why in d.rejected.items():
                    print(f"  not {h}: {why}")
            return 3 if d.host == "local" else 2
        host, reason = d.host, d.reason
    try:
        lease = lanes.dispatch(cfg, job, host, reason, lid)
    except BaseException:
        lanes.release(lid)  # only ever drops a reservation that never became a lane
        raise
    lanes.ensure_watcher()
    if args.json:
        _json({"dispatched": True, "lane": lease})
    else:
        print(f"lane {lease['id']} → {host} ({reason})")
        if lease["dirty_at_dispatch"]:
            print("  note: you have uncommitted changes; the lane got the last commit only")
        print(f"  fleet lanes · fleet attach {lease['id']} · fleet logs {lease['id']} · fleet collect {lease['id']}")
    return 0


def _note(msg: str) -> None:
    print(f"fleet: {msg}", file=sys.stderr, flush=True)


def _here_conflict(args: argparse.Namespace) -> bool:
    """--here runs at once on this Mac, so it can't also be sent to a worker; says so and returns True."""
    if getattr(args, "here", False) and (getattr(args, "remote_only", False) or args.host):
        print("fleet: --here can't be used with --remote-only or --host: it runs on this Mac, those send it to a worker",
              file=sys.stderr)
        return True
    return False


def _run_wait(args: argparse.Namespace) -> int:
    """`fleet run --wait`: block until the job ends and exit with its status (codes in fleet_lib/wait.py)."""
    if _here_conflict(args):
        return 2
    return _blocking(args, lambda cfg: lanes.load_job(args.job))


def _why_nothing(d) -> str:
    """One short reason no worker took the job, for the fallback line."""
    if not d.rejected:
        return "no workers set up" if not d.ranked else d.reason
    if all(d.rejected_kinds.get(h) == "unreachable" for h in d.rejected):
        return "no worker reachable"
    return "no worker fits (" + "; ".join(f"{h}: {r}" for h, r in list(d.rejected.items())[:3]) + ")"


def _can_run_here(job: dict) -> str | None:
    """Why this job must not fall back to running on this machine, or None if it may."""
    if job.get("agent"):
        return "an [agent] job edits its checkout; it doesn't run in yours"
    if (job.get("needs") or {}).get("image"):
        return "a container job (needs.image) runs on a worker only"
    return None


def _blocking(args: argparse.Namespace, make_job, prepare=None, after=None) -> int:
    admitted: list = []
    try:
        return _blocking_admitted(args, make_job, prepare, after, admitted)
    finally:
        for record in admitted:  # the run here has stopped (a detached job's record went to its wrapper)
            localmac.end_local_run(record)


def _blocking_admitted(args: argparse.Namespace, make_job, prepare, after, admitted: list) -> int:
    """Place, dispatch and follow one job; exit with its status. Shared by `run --wait` and `exec`.

    make_job(cfg) -> job. prepare(job) runs once a worker is chosen, before the hand-off (exec
    snapshots the working tree there). after(result) may add to the result once the lane ended.

    Never a hard dependency: when no worker fits or answers, or the hand-off fails before the
    command started, the job runs here (in your directory, for exec) and says so on one stderr
    line. --remote-only exits 120 / 125 instead. Once a command may have started on a worker it
    never runs here as well.
    """
    note = _note
    remote_only = getattr(args, "remote_only", False)

    def done(result: dict) -> int:
        if result["state"] in wait.FLEET_FAILURES:
            # One fixed line, so a caller can tell the fleet failing from the command exiting 120-125 itself.
            why = result.get("why") or result.get("error") or result.get("reason") or result["state"]
            lane = result.get("lane")
            if isinstance(lane, dict) and result["state"] in ("timeout", "stopped", "lost"):
                why = f"lane {lane['id']} {result['state']} on {lane['host']}"
            first = str(why).strip().splitlines()[0] if str(why).strip() else result["state"]
            print(f"fleet: FLEET-ERROR {result['exit']} {result['state']}: {first}", file=sys.stderr, flush=True)
            result["fleet_error"] = True
        if args.json:
            _json(result)
        return result["exit"]

    def busy_refusal(job: dict) -> int | None:
        """Wait for this Mac to be free of load before a run starts here; None when it may go."""
        if getattr(args, "here", False):
            return None
        if getattr(args, "detach", False):
            load = localmac.read_load()
            if load and localmac.load_verdict(*load, cfg_.load_max_per_core, localmac.recent_local_threads())["safe"] is False:
                queued = queue_detached(job)
                if queued is not None:
                    return queued
        try:
            admitted.append(loadguard.admit(lanes.lease_cpus(job), wait_left(), note, getattr(args, "interval", 3.0), cfg_))
        except loadguard.MainMacBusy as e:
            return done({"dispatched": False, "state": "main_mac_busy", "exit": wait.NOTHING_FITS, "why": str(e)})
        return None

    def wait_max_s() -> float:
        return wait.parse_duration(getattr(args, "wait_max", None) or "30m")

    def wait_left() -> float:
        """What is left of --wait-max: one limit for the whole call, the wait for a lane and for this Mac together."""
        return max(0.0, wait_max_s() - waited)

    def queue_detached(job: dict) -> int | None:
        """A detached job that must wait (full fleet, busy Mac): a placer waits for it, and the handle is
        printed now. None when --wait-max is 0: the caller refuses instead, before any handle."""
        if wait_max_s() <= 0:
            return None
        from . import detach
        try:
            if prepare:
                prepare(job)
            detach.start_waiting(lid, job, args.keep, wait_left(), args.fresh, getattr(args, "interval", 3.0), remote_only)
        except (lanes.LaneError, OSError, subprocess.SubprocessError) as e:
            note(f"dispatch failed: {e}")
            return done({"dispatched": False, "state": "dispatch_error", "exit": wait.DISPATCH_ERROR, "error": str(e)})
        out.info(f"waiting for a lane in the background; fleet wait {lid}")
        return detached(lid, "waiting")

    def here(job: dict, d, why: str | None = None, checked: bool = False) -> int:
        refused = None if checked else busy_refusal(job)
        if refused is not None:
            return refused
        if getattr(args, "detach", False):
            return detached_here(job)
        local = job.get("local") or {}
        rc = wait.run_local(job, out=sys.stderr if args.json else sys.stdout, cwd=local.get("cwd"),
                            command=local.get("command"))
        extra = {"fallback": why} if why else {}
        return done({"dispatched": False, "state": "local", "exit": rc, "rc": rc, **extra,
                     **(d.to_dict() if d else {})})

    def fall_back(job: dict, d, why: str, state: str, code: int, **extra) -> int:
        blocked = _can_run_here(job)
        if remote_only or blocked:
            note(why + (f"; not running it here: {blocked}" if blocked and not remote_only else ""))
            if d is not None:
                for h, r in d.rejected.items():
                    note(f"  not {h}: {r}")
            return done({"dispatched": False, "state": state, "exit": code, "why": why, **extra,
                         **(d.to_dict() if d else {})})
        refused = busy_refusal(job)
        if refused is not None:
            note(why)
            return refused
        note(f"{why}; running here instead")
        return here(job, d, why, checked=True)

    def detached(handle: str, where: str, **extra) -> int:
        if args.json:
            _json({"dispatched": where != "here", "state": "detached", "exit": 0, "handle": handle, **extra})
        else:
            print(handle, flush=True)
        return 0

    def detached_here(job: dict) -> int:
        from . import detach
        try:
            sha, _ = exec_snapshot(job)
            detach.start_local(lid, job, job["repo"], sha, args.keep)
        except (lanes.LaneError, OSError, subprocess.SubprocessError) as e:
            note(f"dispatch failed: {e}")
            return done({"dispatched": False, "state": "dispatch_error", "exit": wait.DISPATCH_ERROR, "error": str(e)})
        out.info(f"running {lid} here in the background on a copy of your working tree as it is now")
        return detached(lid, "here")

    def exec_snapshot(job: dict):
        from . import exec_
        return exec_.snapshot(job["repo"], f"fleet exec snapshot: {job['title']}")

    lid = None
    cfg_ = None
    waited = 0.0  # seconds of --wait-max already spent
    try:
        timeout = wait.parse_duration(args.timeout) if args.timeout else None
        cfg = cfg_ = config.load()
        job = make_job(cfg)
        lid = args.id or job.get("id") or lanes.new_id()
        d = None
        if args.host:
            host, reason = args.host, "host chosen by caller"
            if host not in mesh.load_known():
                raise lanes.LaneError(f"{host} is not in the fleet")
            with lanes.lock():
                lanes.reserve(job, host, reason, lid)
        elif getattr(args, "here", False):
            note("running here: asked to with --here")
            return here(job, None, "asked to with --here")
        else:
            patience = waitroom.Patience()

            def attempt(fresh: bool):
                try:
                    d = _decide(cfg, job, fresh, reserve=lid, fast=True)
                except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as e:
                    return "error", e, False
                if d.host is not None:
                    return "ok", (d, None), False
                how, why = patience.judge(d)
                return how, (d, why), "stale_probe" in d.rejected_kinds.values()

            def waiting(res):
                return ("wait", res[1][1], res[2]) if res[0] == "wait" else res

            try:
                first = waiting(attempt(args.fresh)) if getattr(args, "detach", False) else None
                if first and first[0] == "wait" and wait_max_s() > 0:
                    lanes.release(lid)
                    return queue_detached(job)
                res, waited = (first, 0.0) if first and first[0] != "wait" else waitroom.until_room(
                    lambda fresh: waiting(attempt(fresh)), wait_max_s(), getattr(args, "interval", 3.0), args.fresh, note)
            except waitroom.NoRoom as e:
                return done({"dispatched": False, "state": "nothing_fits", "exit": wait.NOTHING_FITS,
                             "why": f"no lane came free within {getattr(args, 'wait_max', None) or '30m'} ({e.why})"})
            if res[0] == "error":
                return fall_back(job, None, f"couldn't check the workers ({res[1]})", "nothing_fits", wait.NOTHING_FITS)
            d = res[1][0]
            if d.host is None:
                return fall_back(job, d, _why_nothing(d), "nothing_fits", wait.NOTHING_FITS)
            if d.host == "local":
                note(f"running here: {d.reason}. This runs your working tree, uncommitted changes included; "
                     "use --host to send it to a worker anyway.")
                return here(job, d)
            host, reason = d.host, d.reason
    except KeyboardInterrupt:
        if lid:
            lanes.release(lid)
        note("interrupted before the lane started")
        return done({"dispatched": False, "state": "interrupted", "exit": wait.INTERRUPTED})
    except (lanes.LaneError, ValueError, OSError, subprocess.SubprocessError) as e:
        if lid:
            lanes.release(lid)
        note(f"dispatch failed: {e}")
        return done({"dispatched": False, "state": "dispatch_error", "exit": wait.DISPATCH_ERROR, "error": str(e)})

    recorded: list = []  # the error, or None, of writing a detached job's record

    def started(lease: dict) -> None:
        """Still inside the start: an interrupt until this has returned ends the job, and leaves no record of it."""
        if job.get("exec"):
            lease["exec"] = job["exec"]
            lanes.save(lease)
        if getattr(args, "detach", False):
            from . import detach
            try:
                detach.record_lane(lid, job, host, args.keep)
                recorded.append(None)
            except (lanes.LaneError, OSError) as e:
                recorded.append(e)

    try:
        if prepare:
            prepare(job)
        lease = lanes.dispatch(cfg, job, host, reason, lid, started=started)
    except KeyboardInterrupt:
        lanes.release(lid)
        if recorded == [None]:
            from . import detach
            detach.forget(lid)
        note("interrupted while the lane was starting")
        return done({"dispatched": False, "state": "interrupted", "exit": wait.INTERRUPTED})
    except lanes.HandoffError as e:
        lanes.release(lid)
        if e.started is None:
            note(f"dispatch failed: {e}. Not running it here too: see `fleet lanes`, `fleet logs {lid}`")
            return done({"dispatched": False, "state": "dispatch_error", "exit": wait.DISPATCH_ERROR, "error": str(e),
                         "lane": lid})
        if not isinstance(e, lanes.ClaudeLimitError):
            probe.mark_unreachable(host, str(e))
        first = str(e).strip().splitlines()[0] if str(e).strip() else "no answer"
        return fall_back(job, d, f"hand-off to {host} failed ({first[:160]})", "dispatch_error",
                         wait.DISPATCH_ERROR, error=str(e))
    except (lanes.LaneError, ValueError, OSError, subprocess.SubprocessError) as e:
        lanes.release(lid)
        note(f"dispatch failed: {e}")
        return done({"dispatched": False, "state": "dispatch_error", "exit": wait.DISPATCH_ERROR, "error": str(e)})

    lanes.ensure_watcher()  # keeps lane events flowing if this process dies
    lid = lease["id"]
    if getattr(args, "detach", False):
        e = recorded[0]
        if e:
            note(f"lane {lid} started on {host} but its handle could not be written: {e}. `fleet stop {lid}` ends it")
            return done({"dispatched": True, "state": "dispatch_error", "exit": wait.DISPATCH_ERROR, "error": str(e)})
        out.info(f"lane {lid} → {host} ({reason}); detached: fleet wait {lid}")
        return detached(lid, "worker", host=host)
    out.info(f"lane {lid} → {host} ({reason}); waiting" + (f" up to {args.timeout}" if timeout else ""))
    if lease["dirty_at_dispatch"] and not job.get("exec"):
        note("you have uncommitted changes; the lane got the last commit only")
    sink = None if args.json else (lambda text: (sys.stdout.write(text), sys.stdout.flush()))
    r = wait.follow(cfg, lid, sink=sink, note=note, timeout=timeout, interval=args.interval)
    lane = r["lane"]
    if r["state"] == "timeout":
        note(f"timed out; lane {lid} is still {lane['state']} on {lane['host']}. "
             f"fleet logs {lid} · fleet attach {lid} · fleet stop {lid}")
    elif r["state"] in ("done", "failed") and job.get("exec"):
        # exec says what became of the lane (cleaned up, or kept and why) once after() has run
        out.info(f"lane {lid} {r['state']} on {lane['host']} rc={lane.get('rc')}")
    elif r["state"] in ("done", "failed"):
        note(f"lane {lid} {r['state']} on {lane['host']} rc={lane.get('rc')}; result on branch {lane['branch']} "
             f"(fleet collect {lid})")
    elif r["state"] == "lost":
        note(f"lane {lid} lost on {lane['host']}; see the fleet-doctor skill or `fleet doctor`")
    elif r["state"] == "stopped":
        note(f"lane {lid} was stopped on {lane['host']}")
    if r["log"]:
        (out.info if r["state"] == "done" else note)(f"log: {r['log']}")
    result = {"dispatched": True, "state": r["state"], "exit": r["exit"], "rc": lane.get("rc"), "lane": lane,
              "log": r["log"]}
    if args.json and r["log"]:
        result["log_tail"] = Path(r["log"]).read_text(errors="replace").splitlines()[-50:]
    if after:
        after(cfg, result)
    return done(result)


def cmd_exec(args: argparse.Namespace) -> int:
    """`fleet exec -- <command...>`: run a command on a worker against the working tree, exit with its status."""
    from . import exec_

    if _here_conflict(args):
        return 2
    if args.detach:
        for flag, on in (("--pull", args.pull), ("--timeout", args.timeout)):
            if on:
                raise ValueError(f"--detach can't be used with {flag}: it needs someone waiting. "
                                 "Use `fleet wait <handle>` to collect the result")

    def make_job(cfg: config.Config) -> dict:
        job = exec_.build_job(args.command, secrets=args.secret, cpus=args.cpus, docker=args.docker)
        if args.id:
            job["id"] = args.id
        return job

    def prepare(job: dict) -> None:
        warning = exec_.big_untracked_warning(job["repo"])
        if warning:
            _note(warning)
        sha, changed = exec_.snapshot(job["repo"], f"fleet exec snapshot: {job['title']}")
        job["ref"] = sha
        job["exec"] = {"command": job["exec_command"], "snapshot": sha, "head": exec_.head_sha(job["repo"]),
                       "uncommitted": changed}
        if changed:
            out.info(f"sending your working tree as {sha[:12]} (uncommitted and untracked files included; "
                  "nothing in your repo changes)")

    def pull(cfg: config.Config, result: dict) -> None:
        lid = result["lane"]["id"]
        if result["state"] != "done":
            _note(f"--pull: the lane didn't succeed ({result['state']}), so nothing was pulled")
            result["pull"] = {"pulled": "skipped", "why": result["state"]}
            return
        try:
            p = exec_.pull(cfg, result["lane"])
        except (lanes.LaneError, subprocess.SubprocessError, OSError) as e:
            _note(f"--pull failed: {e}. The lane's branch is still on the worker: fleet collect {lid}")
            result["pull"] = {"pulled": "error", "error": str(e)}
            return
        result["pull"] = p
        if p["pulled"] == "applied":
            _note(f"--pull: applied the lane's changes to your working tree ({len(p['files'])} file(s), not staged)")
        elif p["pulled"] == "nothing":
            _note("--pull: the lane changed nothing")
        else:
            _note(f"--pull: the lane's changes don't apply cleanly to your working tree (it changed since the "
                  f"snapshot); left them on branch {p['branch']}. Review: {p['review']}")

    def tidy(cfg: config.Config, result: dict) -> None:
        """Remove the lane from the worker unless there's something to inspect, or --keep."""
        lid = result["lane"]["id"]
        state = result["state"]
        if state in ("timeout", "lost"):
            return  # still running, or the worker isn't answering
        keep = None
        if args.keep:
            keep = "--keep"
        elif state == "failed":
            keep = "the command failed"
        elif (result.get("pull") or {}).get("pulled") in ("branch", "error"):
            keep = "its changes didn't come back cleanly"
        if keep:
            result["kept"] = keep
            _note(f"kept lane {lid} on {result['lane']['host']} ({keep}): fleet attach {lid} · "
                  f"fleet collect {lid} · fleet collect {lid} --clean when done")
            return
        try:
            exec_.clean(cfg, lid)
            result["cleaned"] = True
            out.info(f"cleaned up lane {lid} on {result['lane']['host']}; nothing left there to collect")
        except (lanes.LaneError, subprocess.SubprocessError, OSError) as e:
            _note(f"couldn't clean up lane {lid} on the worker: {e}. Later: fleet collect {lid} --clean")
            result["cleaned"] = False

    def after(cfg: config.Config, result: dict) -> None:
        if args.pull:
            pull(cfg, result)
        tidy(cfg, result)
        result["lane"] = lanes.get(result["lane"]["id"])

    return _blocking(args, make_job, prepare=prepare, after=after)


def cmd_wait(args: argparse.Namespace) -> int:
    """`fleet wait <handle>...`: collect detached jobs."""
    from . import detach
    timeout = wait.parse_duration(args.timeout) if args.timeout else None
    return detach.wait_main(args.handles, any_=args.any, timeout=timeout, interval=args.interval)


def cmd_test(args: argparse.Namespace) -> int:
    """`fleet test -- <pytest args>`: one pytest suite sharded by test id across every free lane."""
    from . import testrun
    return testrun.main(args)


def cmd_lanes(args: argparse.Namespace) -> int:
    cfg = config.load()
    lanes.reconcile(cfg)
    rows = lanes.all_leases()
    if not args.all:
        rows = [r for r in rows if r["state"] in lanes.ACTIVE or r["state"] in lanes.TERMINAL]
    if args.json:
        _json(rows)
        return 0
    if not rows:
        print("No lanes.")
        return 0
    table = [("ID", "HOST", "STATE", "RC", "STARTED", "TITLE")]
    for r in rows:
        table.append((r["id"], r["host"], r["state"], r.get("rc") or "", (r.get("started") or "")[5:16], r["title"][:50]))
    _table(table)
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    lanes.watch(config.load(), forever=args.forever, interval=args.interval, out=lambda s: print(s, flush=True))
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    res = lanes.collect(config.load(), args.id, clean=args.clean)
    if args.json:
        _json(res)
        return 0
    print(f"{res['branch']} fetched into {res['repo']} ({res['state']})")
    print(f"  {len(res['commits'])} commit(s){', ' + res['diffstat'] if res['diffstat'] else ''}")
    for c in res["commits"][:10]:
        print(f"  {c}")
    print(f"  review: {res['review']}")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    from . import detach
    for _ in range(2):  # a waiting job may become a lane or a local one just as its placer is signalled
        rec = detach.record(args.id)
        if rec and rec.get("kind") in ("waiting", "local") and detach.signal_job(rec):
            print(f"{args.id}: stopping")
            return 0
    lease = lanes.stop(config.load(), args.id)
    print(f"lane {lease['id']}: {lease['state']}")
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    print(lanes.lane_log(args.id, args.lines))
    return 0


def cmd_attach(args: argparse.Namespace) -> int:
    return lanes.attach(args.id)


def cmd_events(args: argparse.Namespace) -> int:
    evs = events.tail(args.n)
    if args.json:
        _json(evs)
    else:
        for e in evs:
            print(f"{e['ts']} {e['text']}")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    r = init_mod.init(link=args.link)
    if args.json:
        _json(r)
        return 0 if r["ready"] else 1
    for c in r["checks"]:
        mark = "ok  " if c["ok"] else ("MISS" if c["required"] else "--  ")
        print(f"{mark} {c['name']:<11} {c['detail']}" + (f"   → {c['fix']}" if c["fix"] else ""))
    if r["linked"]:
        lk = r["linked"]
        print(f"\nfleet command: {lk['path']} ({lk['status']})" + (f"\n  {lk['fix']}" if lk["fix"] else ""))
    if r["on_tailnet"]:
        print(f"\nFleet Macs already on your tailnet: {', '.join(r['on_tailnet'])}")
    print("\nReady." if r["ready"] else "\nFix the MISS items first.")
    print("Next:")
    for step in r["next"]:
        print(f"  {step}")
    return 0 if r["ready"] else 1


def cmd_roles(args: argparse.Namespace) -> int:
    cfg = config.load()
    r = roles_mod.report(cfg, user=args.user)
    pol = None if args.user else roles_mod.policy_report(cfg)
    if args.json:
        _json({**r, "policy": pol["policy"] if pol else None, "policy_status": pol})
        return 0
    if not args.policy:
        print(r["plain" if args.plain else "markdown"], end="")
    if pol is not None and not args.user:
        text = roles_mod.policy_text(pol)
        if args.policy or args.plain:
            print(("\n" if not args.policy else "") + text, end="")
        else:
            print(f"\n## Agent lanes in this repo\n\n```text\n{text}```\n", end="")
    return 0


def cmd_migrate_home(args: argparse.Namespace) -> int:
    from . import home
    try:
        r = home.migrate(dry_run=args.dry_run)
    except (home.MigrateError, OSError) as e:
        print(f"fleet migrate-home: {e}", file=sys.stderr)
        return 1
    if args.json:
        _json(r)
        return 0
    verb = "Would" if args.dry_run else "Did"
    print(f"Per-user home ({r['home']['via']}): config {r['home']['config']}, state {r['home']['state']}")
    for s in r["steps"]:
        if s["action"] == "none":
            print(f"  {s['what']}: nothing to do ({s['why']})")
        elif s["action"] == "move":
            print(f"  {s['what']}: {verb.lower()} move {s['from']} -> {s['to']} ({s['files']} files"
                  + (f", {s['how']})" if s.get("how") else ")"))
        elif s["action"] == "copy":
            print(f"  {s['what']}: {verb.lower()} copy {s['from']} -> {s['to']} (the checkout keeps its copy)")
        else:
            print(f"  {s['what']}: {verb.lower()} point {s['file']} at {s['to']}")
    if not r["changes"]:
        print("Nothing to migrate.")
    elif args.dry_run:
        print("Dry run: nothing changed. Run without --dry-run to do it.")
    else:
        print("Done. `fleet doctor` should come back clean; the plugin's `fleet` and this checkout now share this home.")
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    r = audit_mod.audit(args.path, issues=args.issues, use_gh=not args.no_gh)
    cached = probe.cached(config.load(), 3600) or []
    free = sum(max(0, v.get("lanes_capacity", 0) - v.get("lanes_running", 0)) for v in cached if v.get("reachable"))
    r["capacity"] = {"free_lanes": free, "probe_age_ok": bool(cached)}
    if args.write:
        r["written"] = [str(p) for p in audit_mod.write_jobs(r, Path(args.write))]
    if args.propose:
        verdicts = ("good", "maybe") if args.include_maybe else ("good",)
        cfg = config.load()
        r["proposed"] = []
        for c in r["candidates"]:
            if c["verdict"] in verdicts and c["kind"] != "agent-task":
                prop, created = queue.propose(cfg, queue.job_from_candidate(c, r["root"]), source=f"audit:{c['id']}",
                                              approve=args.approve, proposed_by=args.by)
                r["proposed"].append({"id": prop["id"], "title": c["title"], "state": prop["state"], "new": created})
    if args.json:
        _json(r)
        return 0
    print(f"{r['repo']} @ {r['head']}{' (uncommitted changes: lanes get the last commit)' if r['dirty'] else ''}")
    s = r["summary"]
    print(f"{s['good']} good, {s['maybe']} maybe, {s['no']} not offloadable · {free} free lanes on the fleet" +
          ("" if cached else " (run `fleet probe` for capacity)"))
    rows = [("VERDICT", "SCORE", "KIND", "EST", "WHAT", "FROM")]
    for c in r["candidates"]:
        est = "-" if c.get("est_min") is None else f"{'~' if c.get('est_guess') else ''}{c['est_min']:g}m"
        rows.append((c["verdict"], str(c["score"]), c["kind"], est, c["title"][:44], c["source"][:40]))
    if len(rows) > 1:
        print()
        _table(rows)
        if any(c.get("est_guess") for c in r["candidates"]):
            print("~ = guessed from GitHub Actions timings (a CI runner, not a fleet worker); fleet lanes replace it once one runs.")
    if s.get("skipped_unexpanded"):
        print(f"\nLeft out {s['skipped_unexpanded']} CI job(s) whose commands still hold ${{{{ ... }}}} values only GitHub "
              "knows (see `skipped` in --json).")
    for c in r["candidates"]:
        if c["blockers"] and c["verdict"] != "no":
            print(f"\n{c['title']}:")
            for b in c["blockers"]:
                print(f"  - {b}")
    pol = r.get("agent_policy") or {}
    if pol.get("error"):
        print(f"\n.fleet/agents.toml: {pol['error']}")
    elif pol.get("draft"):
        print("\nNo .fleet/agents.toml in this repo: headless agent lanes here have no model, budget or permission policy. "
              f"Proposed policy (offer it; write it to {pol['path']} and commit it only with the user's OK, in this repo):\n")
        print(pol["draft"], end="")
    if r.get("written"):
        print(f"\nWrote {len(r['written'])} job file(s) to {args.write}. Review them, then `fleet run <file>`.")
    if r.get("proposed") is not None:
        new_n = sum(p["new"] for p in r["proposed"])
        print(f"\nQueued {new_n} new proposal(s) ({len(r['proposed']) - new_n} already queued). See `fleet board`; "
              + ("they're approved, `fleet drain` starts them." if args.approve else "approve with `fleet approve --repo " + r["repo"] + "`."))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    if args.fix or args.pin or args.unpin:
        if args.json:
            raise ValueError("--json isn't for --fix, --pin or --unpin")
        if args.fix and (args.project or args.scope):
            raise ValueError("--project and --scope only apply with --pin or --unpin")
        from . import fix
        return fix.run(args, up=cmd_up)
    if args.only or args.wait_max or args.yes or args.project or args.scope:
        raise ValueError("--only, --wait-max, --yes, --project and --scope only apply with --fix, --pin or --unpin")
    cfg = config.load()
    collected = doctor.collect_workers() if args.collect else None
    jobs = []
    for path in args.job or []:
        j = lanes.load_job(path)
        j["_path"] = path
        jobs.append(j)
    r = doctor.run(cfg, hours=args.hours, fresh=not args.no_probe, engines_check=not args.no_engines,
                   jobs=jobs, reboot_check=not args.no_reboot)
    if collected:
        r["worker_snapshots"] = collected
    if args.bundle:
        r["bundle"] = str(doctor.bundle())
    if args.json:
        _json(r)
    else:
        print("\n".join(doctor.render(r)))
        if collected:
            print(f"\nWorker snapshots: {', '.join(collected.values())}")
        if r.get("bundle"):
            print(f"\nBundle (no keys; lane logs may contain secrets, read before sharing): {r['bundle']}")
        print(f"\nLogs: {config.LOGS}")
    return 1 if r["counts"]["error"] else 0


def cmd_gc(args: argparse.Namespace) -> int:
    """`fleet gc`: list (and with --yes remove) compose projects, worktrees and branches lanes left on workers."""
    from . import gc
    if args.days < 0:
        raise ValueError("--days must be 0 or more")
    hosts = [h.strip() for h in args.host.split(",") if h.strip()] if args.host else None
    r = gc.run(config.load(), hosts=hosts, days=args.days, yes=args.yes and not args.dry_run)
    if args.json:
        _json(r)
    else:
        print("\n".join(gc.render(r)))
    failed = [i for i in r["items"] if i["remove"] and i["result"] not in ("", "removed")]
    return 1 if failed else 0


def cmd_update(args: argparse.Namespace) -> int:
    from . import update
    return update.run(args, up=cmd_up)


def cmd_propose(args: argparse.Namespace) -> int:
    cfg = config.load()
    job = lanes.load_job(args.job)
    job["touches"] = queue.valid_touches(job.get("touches"))
    p, created = queue.propose(cfg, job, priority=args.priority, proposed_by=args.by, approve=args.approve)
    if args.json:
        _json({"created": created, "proposal": p})
    else:
        print(f"{'queued' if created else 'already queued'} {p['id']} ({p['state']}) in {p['repo_name']}: {p['job']['title']}")
    return 0


def _queue_rows(ps: list[dict]) -> None:
    rows = [("ID", "REPO", "STATE", "PRI", "AGE", "BY", "WHAT")]
    now = time.time()
    for p in ps:
        rows.append((p["id"], p["repo_name"], p["state"], str(p["priority"]), f"{int((now - p['created_ts']) / 60)}m",
                     p["proposed_by"][:14], p["job"]["title"][:50] + (f"  [{p['note'][:40]}]" if p.get("note") else "")))
    _table(rows)


def cmd_queue(args: argparse.Namespace) -> int:
    ps = queue.all_proposals(None if args.all else queue.OPEN)
    if args.repo:
        ps = [p for p in ps if p["repo_name"] == args.repo]
    if args.json:
        _json(ps)
    elif ps:
        _queue_rows(ps)
    else:
        print("Queue is empty.")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    if not args.ids and not args.all and not args.repo:
        print("fleet approve: name proposals, or use --all or --repo\n  fix: `fleet queue` lists the proposal ids",
              file=sys.stderr)
        return 1
    done = queue.approve_ids(config.load(), args.ids or None, args.repo)
    print(f"approved {len(done)}: {', '.join(p['id'] for p in done) or '-'}")
    return 0


def cmd_reject(args: argparse.Namespace) -> int:
    p = queue.reject(config.load(), args.id, args.reason or "")
    print(f"rejected {p['id']}")
    return 0


def cmd_drain(args: argparse.Namespace) -> int:
    cfg = config.load()
    if args.watch:
        print("draining as lanes free up; Ctrl-C to stop", flush=True)
        try:
            while True:
                lanes.reconcile(cfg)
                rep = drain.drain(cfg)
                for d in rep["dispatched"]:
                    print(f"{events.now_iso()} {d['proposal']} → lane {d['lane']} on {d['host']} ({d['reason']})", flush=True)
                time.sleep(args.interval or cfg.watch_interval_s)
        except KeyboardInterrupt:
            return 0
    rep = drain.drain(cfg, dry=args.dry, limit=args.limit)
    if args.json:
        _json(rep)
        return 0
    verb = "would start" if args.dry else "started"
    print(f"{verb} {len(rep['dispatched'])} lane(s)" + (f"; {rep.get('stopped')}" if rep.get("stopped") else ""))
    for d in rep["dispatched"]:
        print(f"  {d['proposal']} [{d['repo']}] → {d['host']}" + (f" as lane {d['lane']}" if d.get("lane") else "") + f": {d['reason']}")
    for pid, why in {**rep["held"], **rep["skipped"]}.items():
        print(f"  waiting {pid}: {why}")
    return 0


def cmd_board(args: argparse.Namespace) -> int:
    snap = board_mod.snapshot(config.load(), fresh=args.fresh, with_insights=not args.no_insights)
    if args.json:
        _json(snap)
        return 0
    from . import top
    if out.plain():
        print(top.plain(snap))
        return 0
    from rich.console import Console
    Console(no_color=out.no_color() or None).print(top.render(snap, auto=snap["auto_drain"]))
    return 0


def cmd_top(args: argparse.Namespace) -> int:
    from . import top
    return top.run(config.load(), once=args.once, interval=args.interval)


def cmd_insights(args: argparse.Namespace) -> int:
    found = insights.analyze(config.load(), args.hours)
    if args.json:
        _json(found)
        return 0
    if not found:
        print("Not enough history yet. Insights come from probes, placements, lanes and the queue; keep using fleet and check back.")
        return 0
    for i in found:
        print(f"{'WARN' if i['severity'] == 'warn' else 'info'}  {i['title']}\n      {i['evidence']}\n      → {i['suggestion']}\n")
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    from . import usage
    if args.action == "record":  # the status line command: whatever comes in, never an error in someone's session
        try:
            print(usage.status_line(usage.record(json.loads(sys.stdin.read()), args.account or "me")))
        except (ValueError, OSError) as e:
            out.note(f"usage not kept: {e}")
        return 0
    found = usage.report(args.account)
    if args.json:
        _json(found)
    elif not found:
        print("No readings yet. Claude Code hands plan limits to its status line only, so set this as the status line\n"
              "command in ~/.claude/settings.json, then send a message in any session:\n"
              '  "statusLine": {"type": "command", "command": "fleet usage record"}')
    else:
        print(usage.text(found))
    return 0


def _engine_line(s: dict) -> str:
    if not s.get("reachable"):
        return f"{s['host']:<8} unreachable: {s.get('error', '')[:60]}"
    d, o = s["desktop"], s["orbstack"]
    on_desktop = [st for st in s["stacks"] if st["engine"] == "desktop"]
    return (f"{s['host']:<8} {s['verdict']:<36} context={s['context'] or '-':<14} "
            f"Docker Desktop: {len(on_desktop)} stack(s), {d['volumes']} vol, {d['images']} img · "
            f"OrbStack: {'up' if o['running'] else 'down'}" + (f" · migration: {s['phase']}" if s.get("phase") else ""))


def cmd_engines(args: argparse.Namespace) -> int:
    cfg = config.load()
    host = args.host or config.DRIVER
    act = args.action
    if act == "status":
        hosts = [config.DRIVER] + sorted(mesh.load_known()) if args.all else [host]
        res = [engines.status(h) for h in hosts]
        if args.json:
            _json(res)
            return 0
        for s in res:
            print(_engine_line(s))
            for st in s.get("stacks", []):
                if st["engine"] == "desktop":
                    print(f"    {st['key']:<28} repo={st['repo'] or '-':<18} {st['running']}/{len(st['containers'])} running"
                          + (f"  {st['working_dir']}" if st["working_dir"] else ""))
        return 0
    if act in ("handoff", "resume") and not args.target:
        print(f"fleet engines {act} needs a repo or compose project name\n  fix: `fleet engines plan` lists them",
              file=sys.stderr)
        return 1
    if act == "plan":
        res = engines.plan(cfg, host)
    elif act == "handoff":
        res = {"stopped": engines.handoff(cfg, host, args.target, args.by), "state": engines.load(host)}
    elif act == "migrate":
        res = engines.migrate(cfg, host, force=args.force)
    elif act == "resume":
        res = {"resumed": engines.resume(cfg, host, args.target), "state": engines.load(host)}
    else:
        res = engines.retire(cfg, host, force=args.force)
    if args.json:
        _json(res)
        return 0
    state = res.get("state", res)
    print(f"{host}: migration phase {state.get('phase')}")
    for k, v in (state.get("stacks") or {}).items():
        print(f"  {k:<28} {v.get('repo') or '-':<18} {v['status']}" + (f" (by {v['by']})" if v.get("by") else ""))
    for m in res.get("manual", []):
        print(f"  manual: {m}")
    return 0


def cmd_rm(args: argparse.Namespace) -> int:
    name = args.name
    known = mesh.load_known()
    if name not in known:
        print(f"fleet: {name} is not in the fleet\n  fix: `fleet ls` lists the machines", file=sys.stderr)
        return 1
    RETIRED.mkdir(parents=True, exist_ok=True)
    for suffix in ("", ".pub"):
        src = KEYS / f"{name}{suffix}"
        if src.exists():
            src.replace(RETIRED / f"{name}{suffix}")
    hostname = known.pop(name)["hostname"]
    mesh.save_known(known)
    (HOSTS / f"{name}.json").unlink(missing_ok=True)
    if docker := shutil.which("docker"):
        subprocess.run([docker, "context", "rm", "-f", hostname], capture_output=True)
    sync_driver(known)
    print(f"Retired {name}. Run `fleet up` to revoke its key on the other machines.")
    return 0


def _migrate_hint(cmd: str) -> None:
    """Running from a checkout that still keeps its own state/: say once how to move it."""
    if config.HOME.mode != "checkout" or cmd in ("watch", "attach", "top"):
        return
    marker = STATE / ".migrate-hint-shown"
    if marker.exists():
        return
    home = config.user_home()
    _note(f"this checkout keeps its own state ({STATE}). fleet now keeps state in {home.state} and config in "
          f"{home.config}, so the plugin works without a checkout. To move it: fleet migrate-home --dry-run, "
          "then fleet migrate-home. (Shown once.)")
    try:
        marker.touch()
    except OSError:
        pass


# ---------- help: examples, exit codes, `fleet help`, completion ----------

# What `fleet <cmd> --help` and `fleet help <cmd>` show under the flags. Keep each example runnable.
EXAMPLES: dict[str, list[tuple[str, str]]] = {
    "init": [("fleet init", "check this Mac and print the next steps"),
             ("fleet init --json", "the same as data (ready, checks, next)")],
    "status": [("fleet status --brief", "verdict and one line of capacity, from cached state (no SSH)"),
               ("fleet status --json --fields state,verdict,totals.lanes_free", "just what a script needs")],
    "preflight": [("fleet preflight", "can each worker take a job now (a few seconds)"),
                  ("fleet preflight --docker --json", "only workers with a running Docker engine count")],
    "exec": [("fleet exec -- make test", "run it on a free worker against your working tree; exit with its status"),
             ("fleet exec -q -- uv run pytest -x", "the same without fleet's progress lines on stderr"),
             ("fleet exec --docker -- make check", "a worker with a Docker engine"),
             ("fleet exec --pull -- ./scripts/codegen.sh", "bring what the command changed back into your working tree"),
             ("fleet exec --json --fields exit,state,log_tail -- make lint", "a short result for a script"),
             ("h=$(fleet exec --detach -q -- make test)", "start it and keep going; the handle is all it prints"),
             ("fleet wait --any $h1 $h2", "the first of them to end: its output, then its exit status")],
    "wait": [("fleet wait $h", "wait for one detached job; its output, then its exit status"),
             ("fleet wait --any $h1 $h2 $h3", "return as each ends; call again on the rest"),
             ("fleet wait --timeout 10m $h", "stop waiting after ten minutes (exit 124); the job keeps running")],
    "test": [("fleet test -- -x tests/", "shard the suite by test id across every free lane; one summary back"),
             ("fleet test --rerun-failed", "only what failed in this repo's last run"),
             ("fleet test --docker --secret DATABASE_URL -- tests/integration", "workers with Docker and that secret"),
             ("fleet test --json --fields exit,counts,failures -- -q", "counts and failures only")],
    "run": [("fleet run job.toml", "start the job as a lane and return (see examples/job.toml)"),
            ("fleet run --wait --timeout 30m job.toml", "follow it, stream its log, exit with its status")],
    "place": [("fleet place job.toml", "which Mac would take it, and why the others wouldn't"),
              ("fleet place --needs '{\"ram_gb\": 6, \"docker\": true}'", "without a job file")],
    "lanes": [("fleet lanes", "running and finished lanes"),
              ("fleet lanes --json --fields id,host,state,rc", "a compact list for a script"),
              ("fleet lanes --all", "collected ones too")],
    "collect": [("fleet collect <id>", "fetch the lane's branch into your repo and show its commits"),
                ("fleet collect <id> --clean", "and release its slot on the worker")],
    "logs": [("fleet logs <id> -n 50", "the last 50 lines of a lane's output")],
    "stop": [("fleet stop <id>", "stop a running lane (`fleet lanes` lists ids)")],
    "attach": [("fleet attach <id>", "the lane's live terminal (needs a terminal)")],
    "board": [("fleet board", "one view across repos; plain text when piped"),
              ("fleet board --json --fields totals,workers", "capacity only")],
    "top": [("fleet top", "the live board (needs a terminal)"), ("fleet top --once", "one frame and exit")],
    "doctor": [("fleet doctor", "what's wrong and how to fix it"),
               ("fleet doctor --fix", "update what is behind on every Mac (asks first)"),
               ("fleet doctor --pin claude-code=2.1.353 --only i9a", "put an older version back and hold it"),
               ("fleet doctor --no-probe --json --fields counts,findings", "from the last probe, as data"),
               ("fleet doctor --bundle", "a tarball of logs and state to share (no keys)")],
    "audit": [("fleet audit", "what in this repo could run on another Mac"),
              ("fleet audit --propose", "queue the good candidates")],
    "propose": [("fleet propose job.toml", "add a job to the shared queue")],
    "queue": [("fleet queue", "open proposals across repos"), ("fleet queue --json --fields id,repo_name,state", "compact")],
    "approve": [("fleet approve <id>", "approve one proposal"), ("fleet approve --repo web-app", "everything queued for a repo")],
    "reject": [("fleet reject <id> --reason 'covered by CI'", "drop a proposal")],
    "drain": [("fleet drain --dry", "what would start and why the rest waits"), ("fleet drain", "start approved work")],
    "gc": [("fleet gc", "list what lanes left on workers (dry run)"), ("fleet gc --yes", "remove what the list marks safe")],
    "update": [("fleet update --check", "report only: version, rollout, pending steps"), ("fleet update", "roll out and walk through")],
    "up": [("fleet up --plan", "discover workers, connect to nothing"), ("fleet up --only i9a", "provision one Mac")],
    "roles": [("fleet roles", "a paragraph for this repo's CLAUDE.md"), ("fleet roles --user", "for ~/.claude/CLAUDE.md"),
              ("fleet roles --policy", "this repo's agent policy")],
    "engines": [("fleet engines status --all", "Docker Desktop vs OrbStack on every Mac"),
                ("fleet engines plan", "what the move would do here")],
    "events": [("fleet events -n 5 --json", "the last five lane events")],
    "completion": [("eval \"$(fleet completion zsh)\"", "in ~/.zshrc"),
                   ("fleet completion bash > ~/.local/share/bash-completion/completions/fleet", "bash")],
}

_FLEET_CODES = ("fleet's own failures also print one stderr line `fleet: FLEET-ERROR <code> <state>: <why>`: "
                "120 nothing fits (--remote-only), 121 stopped, 122 lost, 124 --timeout, 125 hand-off failed; "
                "130 Ctrl-C. Without that line, the code is the command's.")
EXIT_CODES: dict[str, str] = {
    "exec": "the command's own status; " + _FLEET_CODES,
    "run": "without --wait: 0 started, 1 error, 2 nothing fits, 3 it should stay on this Mac. "
           "With --wait: the job's own status; " + _FLEET_CODES,
    "wait": "the job's own status (the first non-zero one when waiting for several); 125 FLEET-ERROR when no handle is "
            "known; 121, 122, 124 as for exec. " + "Each ended job also prints `fleet: <handle> <state> rc=<n>`.",
    "test": "0 all passed, 1 test failures, pytest's own 2-5 when a shard's pytest couldn't run; "
            "120 no lane came free within --wait-max (nothing ran here), 121, 122, 124, 125 with a "
            "`fleet: FLEET-ERROR` line; 130 Ctrl-C.",
    "place": "0 placed, 2 nothing fits.",
    "preflight": "0 some worker can take a job, 1 none can, 2 not set up (or this Mac is a worker).",
    "doctor": "0 no errors (warnings are fine), 1 at least one error.",
    "init": "0 ready, 1 something required is missing.",
    "gc": "0 fine, 1 a removal failed.",
}

TOP_EPILOG = """\
start here:
  fleet status --brief            is the fleet there, and how much room it has (cached, no SSH)
  fleet exec -- make test         run a long command on a free worker; exit with its status
  fleet test -- -x tests/         a pytest suite sharded across every free lane
  fleet doctor                    what's wrong and how to fix it

  fleet help <command>            a command's flags, examples and exit codes
  fleet completion zsh|bash       shell completion

output: commands with --json also take --fields a,b (keep only those keys) and --envelope ({schema_version,
command, ok, exit, data}). Progress goes to stderr; -q / FLEET_QUIET=1 drops it on exec, run and test.
Off a terminal (pipes, agents) output is plain text; NO_COLOR is honoured.
exit codes: 0 ok, 1 error, 2 bad usage; exec, run --wait and test exit with the command's own status
(`fleet help exec`)."""


def _epilog(name: str) -> str | None:
    parts = []
    if name in EXAMPLES:
        w = max(len(c) for c, _ in EXAMPLES[name])
        parts.append("examples:\n" + "\n".join(
            f"  {c}" + (f"\n      {d}" if w > 46 else f"{' ' * (w - len(c) + 2)}{d}") for c, d in EXAMPLES[name]))
    if name in EXIT_CODES:
        import textwrap
        parts.append("exit codes:\n" + textwrap.fill(EXIT_CODES[name], 96, initial_indent="  ", subsequent_indent="  "))
    return "\n\n".join(parts) or None


class _Version(argparse.Action):
    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS, help=None):
        super().__init__(option_strings, dest=dest, default=default, nargs=0, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        from . import update
        print(f"fleet {update.running_version() or 'unknown'}")
        parser.exit()


class _Parser(argparse.ArgumentParser):
    """argparse, with short errors: what went wrong and the command that fixes it, not a 600-character usage line."""

    commands: list[str] = []

    def error(self, message: str):
        import difflib
        import re
        cmd = out.command()
        if self.prog != "fleet":
            fix = f"`{self.prog} --help`"
        elif cmd in self.commands:
            fix = f"`fleet {cmd} --help`"
        else:
            fix = "`fleet --help` lists commands"
        m = re.match(r"argument (?:cmd|<command>): invalid choice: '([^']*)'", message)
        if self.prog == "fleet" and m:
            close = difflib.get_close_matches(m.group(1), self.commands, n=3, cutoff=0.5)
            message = f"unknown command '{m.group(1)}'" + (f"; did you mean {' or '.join(close)}?" if close else "")
        elif self.prog == "fleet" and ("required: cmd" in message or "required: <command>" in message):
            message = "a command is needed"
            fix = "`fleet --help` lists commands; `fleet help <command>` shows one with examples"
        if self.prog != "fleet":
            self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}\n  fix: {fix}", file=sys.stderr)
        if out.wants_json():
            out.error_json(2, "USAGE", message, fix.replace("`", ""))
        self.exit(2)


def completion_script(parsers: dict[str, argparse.ArgumentParser], shell: str) -> str:
    """A bash completion function for every subcommand and flag; zsh loads it through bashcompinit."""
    cases = []
    for name, p in sorted(parsers.items()):
        opts = sorted({o for a in p._actions for o in a.option_strings if a.help != argparse.SUPPRESS})
        choices = sorted(parsers) if name == "help" else sorted(
            {str(c) for a in p._actions if not a.option_strings and a.choices for c in a.choices})
        cases.append(f'    {name}) opts="{" ".join(opts)}"; words="{" ".join(choices)}" ;;')
    body = f"""_fleet() {{
  local cur="${{COMP_WORDS[COMP_CWORD]}}" opts="" words="" w i
  COMPREPLY=()
  if [ "$COMP_CWORD" -le 1 ]; then
    opts="--help --version"; words="{" ".join(sorted(parsers))}"
  else
    for ((i = 2; i < COMP_CWORD; i++)); do
      [ "${{COMP_WORDS[i]}}" = "--" ] && return 0  # the command after -- completes as files
    done
    case "${{COMP_WORDS[1]}}" in
{chr(10).join(cases)}
    esac
  fi
  case "$cur" in -*) words="$opts" ;; esac
  while IFS= read -r w; do [ -n "$w" ] && COMPREPLY+=("$w"); done < <(compgen -W "$words" -- "$cur")
  return 0
}}
complete -o default -o bashdefault -F _fleet fleet
"""
    if shell == "zsh":
        return ("# fleet completion for zsh: add `eval \"$(fleet completion zsh)\"` to ~/.zshrc\n"
                "(( $+functions[compdef] )) || { autoload -U +X compinit && compinit -u; }\n"
                "autoload -U +X bashcompinit && bashcompinit\n" + body)
    return ("# fleet completion for bash: save as ~/.local/share/bash-completion/completions/fleet,\n"
            "# or add `eval \"$(fleet completion bash)\"` to ~/.bashrc\n" + body)


def _explain(cmd: str, e: BaseException) -> tuple[str, str, str | None]:
    """(code, message, fix) for an error that stopped a command."""
    msg = str(e)
    if isinstance(e, FileNotFoundError):
        msg = f"{e.filename}: no such file" if e.filename else msg
        fix = ("check the path; examples/job.toml shows a job file" if cmd in ("run", "place", "propose", "doctor")
               else "check the path")
        return "NOT_FOUND", msg, fix
    if isinstance(e, PermissionError):
        return "PERMISSION_DENIED", msg, "check the file's owner and mode"
    if isinstance(e, OSError):
        return "IO_ERROR", msg, f"fleet doctor; or `fleet help {cmd}`"
    if msg.startswith("no lane ") or msg.startswith("bad lane id"):
        return "NOT_FOUND", msg, "`fleet lanes --all` lists lane ids"
    if msg.startswith("no proposal "):
        return "NOT_FOUND", msg, "`fleet queue --all` lists proposal ids"
    if msg.endswith(" is not in the fleet"):
        return "NOT_FOUND", msg, "`fleet ls` lists the machines"
    code = "INVALID_INPUT" if isinstance(e, ValueError) else "LANE_ERROR"
    says_how = "`fleet " in msg or "run `" in msg.lower() or "fleet up" in msg
    return code, msg, None if says_how else f"`fleet help {cmd}` shows its flags and examples"


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    own = argv[:argv.index("--")] if "--" in argv else argv  # not the words of a command after --
    out.configure(next((a for a in own if not a.startswith("-")), None), wants_json=any(
        a in ("--json", "--envelope") or a.startswith("--fields") for a in own))
    ap = _Parser(prog="fleet", description=__doc__, epilog=TOP_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action=_Version, help="print fleet's version and exit")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="<command>")
    parsers: dict[str, argparse.ArgumentParser] = {}

    def add(name: str, fn, help: str, json_flag: bool = False) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help, description=help[:1].upper() + help[1:] + ".", epilog=_epilog(name),
                           formatter_class=argparse.RawDescriptionHelpFormatter)
        if json_flag:
            out.add_json_args(p)
        p.set_defaults(fn=fn)
        parsers[name] = p
        return p

    def cmd_help(args: argparse.Namespace) -> int:
        if not args.command:
            ap.print_help()
            return 0
        if args.command not in parsers:
            ap.error(f"argument <command>: invalid choice: '{args.command}'")
        parsers[args.command].print_help()
        return 0

    def cmd_completion(args: argparse.Namespace) -> int:
        sys.stdout.write(completion_script(parsers, args.shell))
        return 0

    it = add("init", cmd_init, "check this Mac, create the admin key, print next steps", True)
    it.add_argument("--link", action="store_true", help="symlink fleet into ~/.local/bin")
    ro = add("roles", cmd_roles, "print a roles paragraph for a repo's CLAUDE.md: the driver is the only seat", True)
    ro.add_argument("--plain", action="store_true", help="plain text instead of Markdown")
    ro.add_argument("--markdown", action="store_true", help="Markdown with a heading (the default)")
    ro.add_argument("--policy", action="store_true",
                    help="only the agent policy in effect for this repo (.fleet/agents.toml): model, permissions, "
                    "budget and secrets per role")
    ro.add_argument("--user", action="store_true",
                    help="for ~/.claude/CLAUDE.md: when any session should reach for `fleet exec` and when to stay local")
    mh = add("migrate-home", cmd_migrate_home,
             "move this checkout's state/ and fleet.toml into the per-user home (~/.local/share/fleet, ~/.config/fleet)",
             True)
    mh.add_argument("--dry-run", action="store_true", help="say what would move; change nothing")
    au = add("audit", cmd_audit, "find work in a repo that could run on another Mac", True)
    au.add_argument("path", nargs="?", help="repo (default: current)")
    au.add_argument("--issues", nargs="?", const=True, metavar="LABEL", help="include open GitHub issues as agent tasks")
    au.add_argument("--no-gh", action="store_true", help="skip GitHub Actions durations and issues")
    au.add_argument("--write", metavar="DIR", help="write a job file per good candidate")
    au.add_argument("--propose", action="store_true", help="add good candidates to the shared queue")
    au.add_argument("--include-maybe", action="store_true", help="with --propose, also queue 'maybe' candidates")
    au.add_argument("--approve", action="store_true", help="with --propose, approve them too")
    au.add_argument("--by", help="who is proposing (default: $FLEET_PROPOSER or 'manual')")
    bo = add("board", cmd_board, "one view across repos: this Mac, workers, lanes, queue, insights", True)
    bo.add_argument("--fresh", action="store_true", help="probe now")
    bo.add_argument("--no-insights", action="store_true")
    tp = add("top", cmd_top, "live interactive board (keys: enter, a, d, A, c, x, q)")
    tp.add_argument("--once", action="store_true", help="print one frame and exit")
    tp.add_argument("--interval", type=float, default=5)
    pr_ = add("propose", cmd_propose, "add a job to the shared queue", True)
    pr_.add_argument("job")
    pr_.add_argument("--priority", type=int)
    pr_.add_argument("--approve", action="store_true")
    pr_.add_argument("--by", help="who is proposing (default: $FLEET_PROPOSER or 'manual')")
    qu = add("queue", cmd_queue, "list proposals across repos", True)
    qu.add_argument("--repo")
    qu.add_argument("--all", action="store_true", help="include dispatched and rejected")
    ap_ = add("approve", cmd_approve, "approve proposals so drain can start them")
    ap_.add_argument("ids", nargs="*")
    ap_.add_argument("--all", action="store_true")
    ap_.add_argument("--repo")
    rj = add("reject", cmd_reject, "drop a proposal")
    rj.add_argument("id")
    rj.add_argument("--reason")
    dn = add("drain", cmd_drain, "start approved work fairly across repos as lanes free up", True)
    dn.add_argument("--dry", action="store_true", help="show what would start and why the rest waits")
    dn.add_argument("--limit", type=int)
    dn.add_argument("--watch", action="store_true", help="keep draining until Ctrl-C")
    dn.add_argument("--interval", type=int)
    en = add("engines", cmd_engines, "Docker Desktop → OrbStack: status, plan, handoff, migrate, resume, retire", True)
    en.add_argument("action", choices=["status", "plan", "handoff", "migrate", "resume", "retire"])
    en.add_argument("target", nargs="?", help="repo or compose project (handoff, resume)")
    en.add_argument("--host", help=f"machine (default: {config.DRIVER}, this Mac)")
    en.add_argument("--all", action="store_true", help="status for this Mac and every worker")
    en.add_argument("--by", help="who is handing off (session label)")
    en.add_argument("--force", action="store_true", help="migrate or retire even with stacks not handed off or resumed")
    ins = add("insights", cmd_insights, "where parallelism is being lost, from the logs", True)
    ins.add_argument("--hours", type=float, default=24 * 7)
    us = add("usage", cmd_usage, "how much of your Claude plan's weekly and 5-hour limits is used, and the pace", True)
    us.add_argument("action", nargs="?", choices=["show", "record"], default="show",
                    help="record: keep the reading in the status line JSON on stdin (Claude Code's statusLine command)")
    us.add_argument("--account", metavar="NAME", help="whose plan (default: show all, record as 'me')")
    dr = add("doctor", cmd_doctor, "check the driver, workers, lanes and logs; say what to fix", True)
    change = dr.add_mutually_exclusive_group()
    change.add_argument("--fix", action="store_true", help="update what is behind on every Mac, without disturbing running "
                        "work: shows the plan and asks")
    change.add_argument("--pin", metavar="ITEM=VERSION", help="put an older version back and hold it: lane=<sha>, "
                        "claude-code=, fleet-plugin=, serial-build=, fleet=")
    change.add_argument("--unpin", metavar="ITEM", help="stop holding it (undoes any setting --pin changed)")
    dr.add_argument("--only", metavar="MAC,...", help="with --fix/--pin: only these Macs (this-mac is the main one)")
    dr.add_argument("--project", metavar="PATH", help="with --pin/--unpin: only the plugin installed for this project folder")
    dr.add_argument("--scope", metavar="SCOPE", help="with --pin/--unpin: only the plugin installed in this scope: user (the "
                    "whole account), project, local or managed")
    dr.add_argument("--wait-max", help="with --fix/--pin: wait up to this long for a worker's lanes to end")
    dr.add_argument("--yes", action="store_true", help="with --fix/--pin: don't ask")
    dr.add_argument("--collect", action="store_true", help="pull a snapshot from each worker into state/logs/workers")
    dr.add_argument("--bundle", action="store_true", help="write a shareable tarball of logs and state (no keys)")
    dr.add_argument("--hours", type=float, default=24 * 7, help="history window (default 168)")
    dr.add_argument("--no-probe", action="store_true", help="use the last probe instead of probing now")
    dr.add_argument("--no-engines", action="store_true", help="skip the Docker Desktop / OrbStack checks")
    dr.add_argument("--no-reboot", action="store_true", help="skip the unattended-reboot check (FileVault, Tailscale daemon)")
    dr.add_argument("--job", action="append", help="also check this job file's needs.secrets on every worker (repeatable)")
    gcp = add("gc", cmd_gc, "find compose projects, worktrees and lane branches lanes left on workers; "
              "--yes removes them (dry run by default)", True)
    gcp.add_argument("--dry-run", action="store_true", help="list only (the default; wins over --yes)")
    gcp.add_argument("--yes", action="store_true", help="remove what the list marks as safe")
    gcp.add_argument("--days", type=float, default=7,
                     help="lanes and branches go once their lease was collected or cleaned this many days ago (default 7)")
    gcp.add_argument("--host", help="comma-separated workers (default: all)")
    up = add("up", cmd_up, "discover, onboard and provision every online fleet Mac")
    up.add_argument("--only", help="comma-separated short names to provision")
    up.add_argument("--plan", action="store_true", help="discover and write targets, but don't connect")
    up.add_argument("--dry", action="store_true", help="show what would change without changing it")
    upd = add("update", cmd_update,
              "after any change: check the version, roll out to every worker (fleet up), then walk through "
              "the hands-on steps doctor lists")
    upd.add_argument("--check", action="store_true", help="report only: version, what would roll out, pending steps")
    upd.add_argument("--only", help="comma-separated short names (rollout and steps)")
    upd.add_argument("--yes", action="store_true",
                     help="accept the safe prompts (git pull in a checkout); never the password, token or FileVault steps")
    upd.add_argument("--no-pull", action="store_true", help=argparse.SUPPRESS)
    add("ls", cmd_ls, "specs, roles and lane capacity from the last `up`", True)
    from .status import add_arguments as status_args
    st = add("status", cmd_status, "what the fleet can take now, from cached state only (no SSH; under a second)", True)
    status_args(st)
    pf = add("preflight", cmd_preflight, "quick check (a few seconds) that each worker can take a job: reachable, "
             "disk, Docker, this repo's worker setup", True)
    pf.add_argument("hosts", nargs="*")
    pf.add_argument("--docker", action="store_true", help="require a running Docker engine")
    pf.add_argument("--timeout", type=float, default=2.5, help="seconds per worker (default 2.5)")
    rm = add("rm", cmd_rm, "retire a machine; the next `up` revokes its key everywhere")
    rm.add_argument("name")

    pr = add("probe", cmd_probe, "live load, memory, power, link and tools on each machine", True)
    pr.add_argument("hosts", nargs="*")
    for name, fn, help in (("place", cmd_place, "pick a machine for a job without starting it"),
                           ("run", cmd_run, "place a job and start it as a lane")):
        p = add(name, fn, help, True)
        p.add_argument("job", nargs="?" if name == "place" else None, help="job.toml")
        p.add_argument("--fresh", action="store_true", help="probe now instead of using a recent probe")
        if name == "place":
            p.add_argument("--needs", help='JSON instead of a job file, e.g. \'{"ram_gb": 6, "docker": true}\'')
        else:
            p.add_argument("--host", help="skip placement and use this machine")
            p.add_argument("--id", help="lane id (default: generated)")
            p.add_argument("--wait", action="store_true",
                           help="follow the lane, stream its log, exit with the job's status (see README for codes)")
            p.add_argument("--timeout", metavar="DURATION", help="with --wait: stop waiting after e.g. 90s, 30m, 2h (exit 124)")
            p.add_argument("--remote-only", action="store_true",
                           help="with --wait: exit 120/125 instead of running here when no worker can take it")
            p.add_argument("--here", action="store_true",
                           help="with --wait: run it on this Mac at once, without asking the workers or the load")
            p.add_argument("--interval", type=float, default=3.0, help=argparse.SUPPRESS)
            p.add_argument("--wait-max", default="30m", metavar="DURATION",
                           help="when this Mac is busy or every worker is full, wait up to this long (default 30m; 0 = don't "
                           "wait), then exit 120 with nothing run here")
            p.add_argument("-q", "--quiet", action="store_true",
                           help="with --wait: drop fleet's progress lines on stderr (FLEET_QUIET=1 too)")
    ex = add("exec", cmd_exec, "run a command on a worker against your working tree; exit with its status", True)
    ex.add_argument("--host", help="skip placement and use this machine")
    ex.add_argument("--pull", action="store_true",
                    help="on success, apply the lane's changes to your working tree (or keep them as lane/<id>)")
    ex.add_argument("--timeout", metavar="DURATION", help="stop waiting after e.g. 90s, 30m, 2h (exit 124)")
    ex.add_argument("--remote-only", action="store_true",
                    help="never run it here: exit 120 when no worker fits or answers, 125 when the hand-off fails")
    ex.add_argument("--here", action="store_true",
                    help="run it on this Mac at once, without asking the workers or checking this Mac's load")
    ex.add_argument("--local-ok", action="store_true", help=argparse.SUPPRESS)  # the default now; kept so old calls work
    ex.add_argument("--cpus", type=int, metavar="N",
                    help=f"CPU threads the command uses (default {DEFAULT_EXEC_CPUS}); exported as $FLEET_CPUS")
    ex.add_argument("--secret", action="append", metavar="NAME",
                    help="env var the command needs from the worker's secrets (repeatable; sets needs.secrets)")
    ex.add_argument("--docker", action="store_true",
                    help="the command needs a Docker engine (set by itself when the command names docker, "
                    "compose or buildx)")
    ex.add_argument("--keep", action="store_true",
                    help="keep the lane's checkout on the worker (by default it's released unless the command failed)")
    ex.add_argument("--detach", action="store_true",
                    help="start it and return at once, printing a handle for `fleet wait` (not with --pull or --timeout)")
    ex.add_argument("--fresh", action="store_true", help="probe now instead of using a recent probe")
    ex.add_argument("-q", "--quiet", action="store_true",
                    help="drop fleet's progress lines on stderr (FLEET_QUIET=1 too); warnings, fallbacks and "
                    "FLEET-ERROR lines stay")
    ex.add_argument("--id", help=argparse.SUPPRESS)
    ex.add_argument("--interval", type=float, default=3.0, help=argparse.SUPPRESS)
    ex.add_argument("--wait-max", default="30m", metavar="DURATION",
                    help="when this Mac is busy or every worker is full, wait up to this long (default 30m; 0 = don't "
                    "wait), then exit 120 with nothing run here")
    ex.add_argument("command", nargs=argparse.REMAINDER, help="-- then the command, e.g. -- make test")
    wt = add("wait", cmd_wait, "wait for detached jobs by handle; print each one's output and exit with its status")
    wt.add_argument("handles", nargs="+", metavar="HANDLE", help="what `fleet exec --detach` printed")
    wt.add_argument("--any", action="store_true", help="return as soon as the first one ends; the rest stay waitable")
    wt.add_argument("--timeout", metavar="DURATION", help="stop waiting after e.g. 90s, 30m, 2h (exit 124); jobs keep running")
    wt.add_argument("--interval", type=float, default=3.0, help=argparse.SUPPRESS)
    te = add("test", cmd_test, "run a pytest suite sharded by test id across every free lane; one result back", True)
    te.add_argument("--shards", default="auto", metavar="N|auto",
                    help="shards to split into (default auto: enough that the slowest shard is about the slowest "
                    "test, bounded by what the workers have free)")
    te.add_argument("--cpus", type=int, metavar="N",
                    help=f"CPU threads per shard, pytest -n $FLEET_CPUS with xdist (default {DEFAULT_EXEC_CPUS} "
                    "with pytest-xdist, else 1)")
    te.add_argument("--timeout", metavar="DURATION", help="give up after e.g. 90s, 30m, 2h: stop the shards, exit 124")
    te.add_argument("--wait-max", default="30m", metavar="DURATION",
                    help="when every worker is busy, wait up to this long for a lane (default 30m; 0 = don't wait), "
                    "then exit 120 with nothing run here")
    te.add_argument("--here", action="store_true",
                    help="run the suite on this Mac, split across local processes, without asking the workers")
    te.add_argument("--remote-only", action="store_true",
                    help="never run it here: exit 120 when no worker is reachable or fits, 125 when the hand-off fails")
    te.add_argument("--rerun-failed", action="store_true", help="run only what failed in this repo's last run")
    te.add_argument("--summary-lines", type=int, default=20, metavar="K",
                    help="at most this many lines of failures in the summary (default 20)")
    te.add_argument("--junitxml", metavar="PATH",
                    help="write the merged junit here (default <state>/test-runs/<run>/junit.xml)")
    te.add_argument("--recollect", action="store_true",
                    help="collect the test ids afresh even if the last collection still matches, and store it")
    te.add_argument("--collect-local", action="store_true", help="collect the test ids here instead of in a lane")
    te.add_argument("--runner", metavar="CMD",
                    help="how pytest starts, e.g. \"uv run --group dev pytest\" (default: [repos.<repo>] test_runner, "
                    "[test] runner, or a guess from the lock file)")
    te.add_argument("--by", choices=["id", "file"], default="id",
                    help="balance by test id (default) or keep files whole (to compare)")
    te.add_argument("--docker", action="store_true",
                    help="the suite needs a Docker engine on the worker (or set [repos.<repo>] test_needs)")
    te.add_argument("--secret", action="append", metavar="NAME",
                    help="env var the suite needs from the worker's secrets (repeatable; adds to "
                    "[repos.<repo>] test_needs secrets)")
    te.add_argument("--keep", action="store_true", help="keep each shard's checkout on its worker")
    te.add_argument("--fresh", action="store_true", help="probe now instead of using a recent probe")
    te.add_argument("-q", "--quiet", action="store_true",
                    help="drop fleet's progress lines on stderr (FLEET_QUIET=1 too); warnings, fallbacks and "
                    "FLEET-ERROR lines stay")
    te.add_argument("--interval", type=float, default=2.0, help=argparse.SUPPRESS)
    te.add_argument("pytest_args", nargs=argparse.REMAINDER, help="-- then pytest arguments, e.g. -- -x -m 'not slow' tests/")
    ln = add("lanes", cmd_lanes, "refresh and list lanes", True)
    ln.add_argument("--all", action="store_true", help="include collected lanes")
    w = add("watch", cmd_watch, "poll lanes and emit events until none are active")
    w.add_argument("--forever", action="store_true")
    w.add_argument("--interval", type=int)
    c = add("collect", cmd_collect, "fetch a lane's branch into your repo", True)
    c.add_argument("id")
    c.add_argument("--clean", action="store_true", help="also release the lane's slot (or remove its worktree) on the worker")
    for name, fn, help in (("stop", cmd_stop, "stop a running lane"), ("attach", cmd_attach, "open the lane's live terminal"),
                           ("logs", cmd_logs, "print a lane's output")):
        p = add(name, fn, help)
        p.add_argument("id")
        if name == "logs":
            p.add_argument("-n", "--lines", type=int, default=200)
    ev = add("events", cmd_events, "recent lane events", True)
    ev.add_argument("-n", type=int, default=20)

    hp = add("help", cmd_help, "a command's flags, examples and exit codes (fleet help exec)")
    hp.add_argument("command", nargs="?", metavar="<command>")
    co = add("completion", cmd_completion, "print shell completion for zsh or bash")
    co.add_argument("shell", choices=["zsh", "bash"])
    _Parser.commands = sorted(parsers)

    args = ap.parse_args(argv)
    out.setup_from_args(args, args.cmd)
    if args.cmd in ("status", "help", "completion"):  # read-only and quiet: no state folder, no migrate hint, no command log
        rc = args.fn(args)
        out.finish(rc)
        return rc
    if args.cmd != "migrate-home":
        STATE.mkdir(parents=True, exist_ok=True)
        _migrate_hint(args.cmd)
    started, error, rc = time.time(), None, 1
    try:
        rc = args.fn(args)
        out.finish(rc)
        return rc
    except KeyboardInterrupt:
        error, rc = "interrupted", wait.INTERRUPTED
        print("fleet: interrupted", file=sys.stderr)
        return rc
    except BrokenPipeError:  # the reader went away (| head): not an error worth a word
        error, rc = "broken pipe", 141
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return rc
    except (lanes.LaneError, ValueError, OSError) as e:
        code, msg, fix = _explain(args.cmd, e)
        error, rc = msg, 1
        print(f"fleet: {msg}" + (f"\n  fix: {fix}" if fix else ""), file=sys.stderr)
        if getattr(args, "json", False):
            out.error_json(rc, code, msg, fix.replace("`", "") if fix else None)
        return rc
    finally:
        if args.cmd not in ("watch", "attach", "top", "migrate-home"):
            logs.command(argv, rc, time.time() - started, error)
