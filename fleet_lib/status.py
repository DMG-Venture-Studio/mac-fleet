"""fleet status: what the fleet can take right now, from local cached state only.

Answers in well under a second: it reads known.json, hosts/*.json, probe.json, the probe
history and the lane leases on this Mac, and never opens an SSH connection. It is what the
plugin's SessionStart hook runs, so a session knows about the extra capacity without anyone
saying so, and what `fleet status --brief` prints for a person.

When the last probe is older than [status] refresh_after_min (default 10), it starts one
detached background `fleet probe` (single-flight through a lock file, with its own time limit),
so the next call is fresh. The call that starts it doesn't wait for it.

Verdicts: "fleet ready: ...", "fleet busy: ...", "fleet stale (last probe 3h ago)",
"fleet offline: run locally", "not set up". On a worker Mac the state is "worker".
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from . import config, semver

ACTIVE = {"dispatched", "starting", "running"}  # lane states that hold a lane (same as lanes.ACTIVE)
REFRESH_AFTER_MIN = 10.0  # probe older than this: refresh in the background
STALE_AFTER_MIN = 60.0  # probe older than this: the verdict says stale
REFRESH_COOLDOWN_S = 120  # don't start another background refresh within this many seconds of the last
REFRESH_TIMEOUT_S = 90  # a background refresh gives up after this long
HISTORY_TAIL_BYTES = 256 * 1024  # how much of probe.jsonl to read for "last seen"
REFRESH_LOCK = "probe.refresh.lock"


# ---------- reading cached state ----------

def _read_json(p: Path, default=None):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def _settings() -> dict:
    """[status] and [offload] numbers from fleet.toml, without creating it or printing anything."""
    out = {"refresh_after_min": REFRESH_AFTER_MIN, "stale_after_min": STALE_AFTER_MIN, "local_below_min": 3.0}
    try:
        raw = tomllib.loads(config.CONFIG.read_text()) if config.CONFIG.exists() else {}
    except (OSError, tomllib.TOMLDecodeError):
        raw = {}
    st, off = raw.get("status") or {}, raw.get("offload") or {}
    for key, src in (("refresh_after_min", st), ("stale_after_min", st), ("local_below_min", off)):
        try:
            if key in src:
                out[key] = float(src[key])
        except (TypeError, ValueError):
            pass
    return out


def _is_worker() -> bool:
    """This Mac runs lanes for some other driver (same test as the plugin's bin/fleet)."""
    if (Path.home() / config.LANE_BIN).exists():
        return True
    prefix = os.environ.get("FLEET_PREFIX", "fleet-").lower()
    name = os.environ.get("FLEET_HOSTNAME_OVERRIDE")  # tests
    if name is None:
        import socket
        name = socket.gethostname().split(".")[0]
    return name.lower().startswith(prefix)


def _workers(known: dict) -> list[str]:
    """Known machines that run lanes: a provisioned profile with lanes, or no profile yet (default role worker)."""
    out = []
    for name in sorted(known):
        prof = (_read_json(config.HOSTS / f"{name}.json", {}) or {}).get("profile") or {}
        if "lanes" in prof and not prof["lanes"]:
            continue
        out.append(name)
    return out


def _last_seen(names: list[str]) -> dict[str, int]:
    """When each machine last answered a probe, from the tail of the probe history."""
    seen: dict[str, int] = {}
    p = config.PROBE_HISTORY
    try:
        with p.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - HISTORY_TAIL_BYTES))
            tail = f.read().decode(errors="replace").splitlines()
    except OSError:
        return seen
    for line in reversed(tail):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        for h in row.get("hosts") or []:
            n = h.get("name")
            if n in names and n not in seen and h.get("reachable"):
                seen[n] = int(row.get("ts") or 0)
        if len(seen) == len(names):
            break
    return seen


def _leases() -> list[dict]:
    if not config.LANES.exists():
        return []
    out = []
    for p in config.LANES.glob("*.json"):
        lease = _read_json(p)
        if isinstance(lease, dict):
            out.append(lease)
    return out


def main_mac(now: float | None = None) -> dict:
    """This Mac's load against its limit (`[local] load_max_per_core`), from the load reading and files only."""
    from . import local
    try:
        limit = config.load_unwritten().load_max_per_core
    except (OSError, ValueError) as e:  # every run refuses this fleet.toml, so the answer is that error, never a default
        out = local.load_verdict(None, None, config.DEFAULT_LOAD_MAX_PER_CORE)
        first = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        return {**out, "threshold": None, "config_error": first, "why": f"fleet.toml: {first}"}
    load = local.read_load()
    own = local.recent_local_threads(now) if load else 0
    return local.load_verdict(*(load or (None, None)), limit, own)


def lane_figure(views: list[dict], ts: float | None) -> dict:
    """Lanes a new caller may take: what placement would put on the online workers (lanes and CPU threads free),
    and the caller's max-min share beside the fleet test runs now counted."""
    from . import fairshare, lanes
    from .place import Needs
    with lanes.lock():
        pending = lanes.pending_by_host(ts or 0, views)
        recs = fairshare.records()
        counted = {r["run"] for r in recs if r.get("state") in fairshare.COUNTED}
        held, holding = fairshare.held_by_run(counted)
        free = fairshare.pool_slots(views, Needs(), pending, lanes.cpus_by_host(), {})
        pool = fairshare.pool_slots(views, Needs(), pending, lanes.cpus_by_host(), held)
    share, runs = fairshare.newcomer_share(recs, pool, holding)
    return {"free": free, "share": min(share, free), "runs": runs}


def main_mac_line(m: dict) -> str:
    if m.get("config_error"):
        return f"this Mac: {m['why']}: fleet runs nothing until fleet.toml is fixed"
    if m["safe"] is None:
        return f"this Mac: load unreadable ({m['why']}): a local run goes ahead"
    head = f"this Mac: load {m['load1']:.1f} on {m['cpus']} cores ({m['load_per_core']:g} per core, limit {m['threshold']:g})"
    return f"{head}: safe to start another local driver or stack: " + ("yes" if m["safe"] else f"no: {m['why']}")


def lanes_line(f: dict) -> str:
    return (f"a new caller may take {f['share']} of {f['free']} free lanes "
            f"(fair share beside {f['runs']} run{'s' if f['runs'] != 1 else ''})")


def _repo_root(cwd: str | None) -> Path | None:
    """The enclosing git work tree, found without running git."""
    p = Path(cwd or os.getcwd()).resolve()
    for d in (p, *p.parents):
        if (d / ".git").exists():
            return d
    return None


def _age(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    s = max(0, int(seconds))
    if s < 90:
        return f"{s}s"
    if s < 90 * 60:
        return f"{round(s / 60)}m"
    if s < 48 * 3600:
        return f"{round(s / 3600)}h"
    return f"{round(s / 86400)}d"


# ---------- the summary ----------

def summary(cwd: str | None = None, now: float | None = None) -> dict:
    """Everything `fleet status` knows, from files on this Mac. Never touches the network."""
    now = time.time() if now is None else now
    st = _settings()
    out: dict = {"state": "", "verdict": "", "local_below_min": st["local_below_min"],
                 "probe": {"ts": None, "age_s": None, "refreshing": False}, "workers": [], "totals": {}, "repo": None}
    out["main_mac"] = main_mac(now)
    if _is_worker():
        out.update(state="worker", verdict="this Mac is a fleet worker; workers don't drive the fleet")
        return out
    known = _read_json(config.KNOWN, {}) or {}
    names = _workers(known) if isinstance(known, dict) else []
    if not names:
        out.update(state="not_set_up", verdict="not set up")
        return out

    data = _read_json(config.PROBE, {}) or {}
    ts = data.get("ts")
    age = (now - ts) if ts else None
    out["probe"].update(ts=ts, age_s=round(age) if age is not None else None)
    views = {v.get("name"): v for v in data.get("hosts") or [] if isinstance(v, dict)}
    from . import lanes
    leases = _leases()
    pending = lanes.pending_by_host(ts, list(views.values())) if ts else {}  # as placement counts them
    history = _last_seen([n for n in names if not (views.get(n) or {}).get("reachable")])

    workers = []
    for n in names:
        v = views.get(n) or {}
        prof_file = _read_json(config.HOSTS / f"{n}.json", {}) or {}
        specs, prof = prof_file.get("specs") or {}, prof_file.get("profile") or {}
        online = bool(v.get("reachable"))
        cap = int(v.get("lanes_capacity", prof.get("lanes", 0)) or 0)
        running = int(v.get("lanes_running", 0) or 0) + pending.get(n, 0)
        ram = float(v.get("mem_total_gb") or specs.get("ram_gb") or 0)
        seen = int(ts) if online and ts else history.get(n)
        workers.append({
            "name": n,
            "online": online,
            "last_seen_ts": seen,
            "last_seen_age_s": round(now - seen) if seen else None,
            "provisioned": bool(prof) or bool(v.get("provisioned")),
            "arch": v.get("arch") or specs.get("arch") or "",
            "cpu_threads": int(v.get("cpus") or specs.get("threads") or 0),
            "ram_gb": round(ram, 1),
            "ram_free_gb": round(ram * float(v.get("mem_free_pct") or 0) / 100, 1) if online else 0.0,
            "lanes_capacity": cap,
            "lanes_running": running,
            "lanes_free": max(0, cap - running) if online and v.get("lane_runner", True) and v.get("on_ac", True) else 0,
            "docker": bool(v.get("docker")) if online else False,
            "docker_why": (v.get("docker_why") or None) if online and not v.get("docker") else None,
            "disk_free_gb": v.get("disk_free_gb"),
            "tools": sorted(t for t, ok in (v.get("tools") or {}).items() if ok) if online else [],
            "error": v.get("error") if not online else None,
        })
    out["workers"] = workers

    on = [w for w in workers if w["online"]]
    archs = sorted({w["arch"] for w in on if w["arch"]})
    tools = sorted({t for w in on for t in w["tools"]})
    out["totals"] = {
        "workers": len(workers),
        "online": len(on),
        "lanes_capacity": sum(w["lanes_capacity"] for w in on),
        "lanes_running": sum(w["lanes_running"] for w in on),
        "lanes_free": sum(w["lanes_free"] for w in on),
        "cpu_threads": sum(w["cpu_threads"] for w in on),
        "ram_gb": round(sum(w["ram_gb"] for w in on), 1),
        "ram_free_gb": round(sum(w["ram_free_gb"] for w in on), 1),
        "docker": any(w["docker"] for w in on),
        "archs": archs,
        "tools": tools,
    }

    out["lanes_for_new_caller"] = lane_figure(
        [{**views[w["name"]], "provisioned": w["provisioned"]} for w in workers if w["online"]], ts)

    root = _repo_root(cwd)
    if root is not None:
        mine = [lease for lease in leases if lease.get("state") in ACTIVE
                and (lease.get("repo_path") == str(root) or (not lease.get("repo_path") and lease.get("repo_name") == root.name))]
        out["repo"] = {"name": root.name, "path": str(root),
                       "lanes_running": [{"id": x.get("id"), "host": x.get("host"), "title": x.get("title")}
                                         for x in sorted(mine, key=lambda x: x.get("created_ts") or 0)]}

    t = out["totals"]
    feats = ", ".join((["docker"] if t["docker"] else []) + archs)
    feats = f" ({feats})" if feats else ""
    plural = "s" if t["online"] != 1 else ""
    if age is None:
        out.update(state="stale", verdict="fleet stale (never probed)")
    elif not on:
        out.update(state="offline", verdict="fleet offline: run locally")
    elif age > st["stale_after_min"] * 60:
        out.update(state="stale", verdict=f"fleet stale (last probe {_age(age)} ago)")
    elif t["lanes_free"] < 1:
        out.update(state="busy", verdict=f"fleet busy: {t['online']} worker{plural}, 0 lanes free{feats}")
    else:
        out.update(state="ready",
                   verdict=f"fleet ready: {t['online']} worker{plural}, {t['lanes_free']} lane{'s' if t['lanes_free'] != 1 else ''} free{feats}")
    return out


def capacity_line(s: dict) -> str:
    """One line of capacity: online workers, CPU threads, RAM, tools, probe age."""
    t = s.get("totals") or {}
    if not t:
        return ""
    if not t["online"]:
        seen = ", ".join(f"{w['name']} {_age(w['last_seen_age_s'])} ago" if w["last_seen_age_s"] is not None
                         else f"{w['name']} never" for w in s["workers"])
        return f"0/{t['workers']} workers online; last seen: {seen}"
    bits = [f"{t['online']}/{t['workers']} workers online", f"{t['lanes_free']}/{t['lanes_capacity']} lanes free",
            f"{t['cpu_threads']} CPU threads", f"{t['ram_free_gb']:g} of {t['ram_gb']:g} GB RAM free"]
    if t.get("tools"):
        bits.append("tools: " + ", ".join(t["tools"]))
    bits.append(f"probed {_age(s['probe']['age_s'])} ago" if s["probe"]["age_s"] is not None else "never probed")
    return ", ".join(bits)


def brief(s: dict) -> str:
    lines = [s["verdict"]]
    if s["state"] in ("ready", "busy", "stale", "offline") and s["totals"].get("workers"):
        lines.append(capacity_line(s))
    repo = s.get("repo") or {}
    if repo.get("lanes_running"):
        ids = ", ".join(f"{x['id']} on {x['host']}" for x in repo["lanes_running"])
        lines.append(f"{repo['name']}: {len(repo['lanes_running'])} lane(s) running ({ids})")
    if s.get("main_mac"):
        lines.append(main_mac_line(s["main_mac"]))
    if s.get("lanes_for_new_caller") and s["state"] in ("ready", "busy", "stale"):
        lines.append(lanes_line(s["lanes_for_new_caller"]))
    if s["probe"].get("refreshing"):
        lines.append("refreshing the probe in the background")
    return "\n".join(x for x in lines if x)


def _hook_capacity(s: dict, age: bool = True) -> str:
    t = s["totals"]
    bits = [f"{t['cpu_threads']} CPU threads", f"{t['ram_free_gb']:.0f} GB RAM free"]
    if t.get("tools"):
        bits.append("tools " + ", ".join(t["tools"]))
    off = t["workers"] - t["online"]
    if off:
        bits.append(f"{off} of {t['workers']} workers offline")
    if age:
        a = s["probe"]["age_s"]
        bits.append(f"probed {_age(a)} ago" if a is not None else "never probed")
    return "; ".join(bits)


# ---------- news for a new session: local files only ----------

NEWS_STALE_S = 10  # a claim never marked `.shown` after this long was from a hook that timed out


def _plugin_version(plugin_root: Path) -> str | None:
    return json.loads((plugin_root / ".claude-plugin" / "plugin.json").read_text()).get("version")


def _fleet_version() -> str | None:
    for root in (config.ROOT / "plugin", config.ROOT.parent):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            return _plugin_version(root)
    return None


def changelog_line(version: str, text: str) -> str:
    """The first line under `## <version>` in the changelog, or "" when it has no such entry."""
    entry = re.search(rf"^## {re.escape(version)}(?![\w.]).*?\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    first = next((x.strip() for x in entry.group(1).splitlines() if x.strip()), "") if entry else ""
    return f"fleet is now {version}: {first[:300]}" if first else ""


def claim_news(marker: Path, now: float) -> bool:
    """Whether this run is the one that says the news: the marker is an exclusive create, so of two sessions in one
    second only one does. The hook writes `<marker>.shown` once the line is out. A lapsed claim is taken over by
    renewing its time under a lock on the marker, never by removing it: whoever looks next sees a fresh claim."""
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        return True
    except FileExistsError:
        pass
    with open(marker, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        if Path(f"{marker}.shown").exists() or now - os.fstat(f.fileno()).st_mtime < NEWS_STALE_S:
            return False
        os.utime(marker, (now, now))
        return True


def restart_line() -> str:
    """Said when this session loaded an older fleet plugin than the one now installed."""
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if not root:
        return ""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    installs = json.loads((home / "plugins" / "installed_plugins.json").read_text())["plugins"]["fleet@mac-fleet"]
    installed = next(x["version"] for x in installs if x.get("scope") == "user")
    loaded = _plugin_version(Path(root))
    return f"restart to pick up fleet {installed}" if semver.compare(loaded, installed) == -1 else ""


def news() -> tuple[str, str]:
    """(changelog line, restart line), each "" when there is nothing to say or its files can't be read."""
    changed = restart = ""
    with contextlib.suppress(Exception):  # damaged files say nothing and never fail the hook
        version = _fleet_version()
        line = changelog_line(version, (config.ROOT / "CHANGELOG.md").read_text()) if version else ""
        marker = config.STATE / "announced" / str(version)
        if line and claim_news(marker, time.time()):
            changed = line
            if os.environ.get("FLEET_HOOK_CLAIM"):
                Path(os.environ["FLEET_HOOK_CLAIM"]).write_text(str(marker))
    with contextlib.suppress(Exception):
        restart = restart_line()
    return changed, restart


def hook_text(s: dict, changed: str = "", restart: str = "") -> str:
    """What the SessionStart hook adds to a session's context: nothing, one line, or at most six."""
    state = s.get("state")
    if state not in ("ready", "busy", "stale", "offline"):
        return ""  # not set up, a worker Mac, or unknown: say nothing
    extra = [x for x in (changed, restart) if x]
    if state == "offline":
        off = f"fleet offline: run locally (no worker answered the last probe, {_age(s['probe']['age_s'])} ago)."
        return "\n".join([off, *extra]) + "\n"
    t = s["totals"]
    mins = f"{s.get('local_below_min', 3):g}"
    head = f"{s['verdict']}; {_hook_capacity(s)}."
    if state == "stale":
        then = f"{t['online']} worker{'s' if t['online'] != 1 else ''}, {t['lanes_free']} lanes free"
        head = (f"{s['verdict']}: then {then}; {_hook_capacity(s, age=False)}. "
                "fleet exec probes again before placing, so it may still work.")
    lines = [head]
    if state == "busy":
        lines.append(f"Every lane is taken; `fleet exec -q -- <cmd>` still works for jobs over {mins} min "
                     "(it runs here when no worker can take it).")
    else:
        lines.append(f"Without asking, run work likely to take over {mins} min (full test suites, docker/compose builds, "
                     "long builds) as `fleet exec -q -- <cmd>`: it sends the working tree, streams output, exits with the "
                     "command's status, and runs it here instead if no worker can take it.")
        if t.get("lanes_free", 0) > 1:
            lines.append(f"pytest suites: `fleet test -q -- <pytest args>` shards by test id across up to {t['lanes_free']} "
                         "free lanes and gives back one short summary (exit 0 passed, 1 failures; don't hand-shard pytest). "
                         "Other splittable work: parallel `fleet exec` calls, one per shard (`fleet preflight` first). "
                         "Keep quick checks, single tests and interactive commands local.")
    lines.append("Only a stderr line starting `fleet: FLEET-ERROR` means the fleet failed (any exit code alone is the "
                 "command's): then run it locally, don't ask the user to fix the fleet, mention it once at the end. "
                 "More: fleet-offload skill.")
    lines += extra
    repo = s.get("repo") or {}
    if repo.get("lanes_running"):
        ids = ", ".join(x["id"] for x in repo["lanes_running"][:4])
        lines.append(f"This repo already has {len(repo['lanes_running'])} lane(s) running: {ids} (`fleet lanes --json`).")
    return "\n".join(lines[:6]) + "\n"


# ---------- background refresh ----------

def _lock_path() -> Path:
    return config.STATE / REFRESH_LOCK


def maybe_refresh(s: dict, now: float | None = None) -> bool:
    """Start one detached `fleet probe` if the probe is old. Never waits for it; never raises."""
    if os.environ.get("FLEET_STATUS_REFRESH", "1") == "0" or os.environ.get("FLEET_LANE"):
        return False
    if s.get("state") not in ("ready", "busy", "stale", "offline"):
        return False
    now = time.time() if now is None else now
    age = s["probe"]["age_s"]
    if age is not None and age < _settings()["refresh_after_min"] * 60:
        return False
    lock = _lock_path()
    try:
        if lock.exists() and now - lock.stat().st_mtime < REFRESH_COOLDOWN_S:
            return False  # tried recently (maybe the workers are just off); don't hammer them every session
        lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False  # one is running
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()} {int(now)}\n".encode())
        os.utime(lock, None)
        env = {**os.environ,
               "PYTHONPATH": str(config.ROOT) + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")}
        subprocess.Popen(
            [sys.executable, "-m", "fleet_lib.status", "--refresh"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd=str(config.ROOT), env=env, pass_fds=(fd,), start_new_session=True, close_fds=True,
        )
        return True  # the child holds the lock (same open file) until it exits
    except OSError:
        return False
    finally:
        os.close(fd)


def refresh_main() -> int:
    """The detached child: probe every known machine, give up after REFRESH_TIMEOUT_S."""
    signal.signal(signal.SIGALRM, lambda *_: os._exit(124))
    signal.alarm(REFRESH_TIMEOUT_S)
    if os.environ.get("FLEET_STATUS_REFRESH_CMD"):  # tests: stand-in for the probe
        return subprocess.call(os.environ["FLEET_STATUS_REFRESH_CMD"], shell=True)
    if not config.CONFIG.exists():
        return 0
    from . import probe
    probe.probe_all(config.load(config.CONFIG))
    return 0


# ---------- CLI ----------

def _docker_cell(w: dict) -> str:
    if not w["online"]:
        return "-"
    if w["docker"]:
        return "up"
    return f"down ({w['docker_why']})" if w.get("docker_why") else "down"


def table(s: dict) -> str:
    rows = [("NAME", "ONLINE", "SEEN", "ARCH", "LANES FREE", "THREADS", "RAM FREE", "DOCKER", "DISK", "TOOLS")]
    for w in s["workers"]:
        rows.append((w["name"], "yes" if w["online"] else "no", _age(w["last_seen_age_s"]) if w["last_seen_age_s"] is not None else "never",
                     w["arch"] or "-", f"{w['lanes_free']}/{w['lanes_capacity']}", str(w["cpu_threads"] or "-"),
                     f"{w['ram_free_gb']:g}/{w['ram_gb']:g}G" if w["online"] else "-",
                     _docker_cell(w),
                     f"{w['disk_free_gb']}G" if w["online"] and w["disk_free_gb"] is not None else "-",
                     ",".join(w["tools"]) or (w["error"] or "-")[:40]))
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip() for r in rows)


CONFIG_ERROR = 125  # as `fleet exec` refusing the same fleet.toml


def can_start() -> int:
    m = main_mac()
    print(main_mac_line(m))
    if m.get("config_error"):
        return CONFIG_ERROR
    return 2 if m["safe"] is None else (0 if m["safe"] else 1)


def run(brief_only: bool = False, as_json: bool = False, hook: bool = False, refresh: bool = True,
        cwd: str | None = None, can_start_only: bool = False) -> int:
    if can_start_only:
        return can_start()
    s = summary(cwd)
    if refresh:
        s["probe"]["refreshing"] = maybe_refresh(s)
    if hook:
        said = hook_text(s) and os.environ.get("FLEET_HOOK_NEWS") == "1"  # only the hook's own foreground call
        sys.stdout.write(hook_text(s, *news()) if said else hook_text(s))
        return 0
    if as_json:
        from . import out
        out.emit_json(s)
        return 0
    print(brief(s))
    if not brief_only and s["workers"]:
        print()
        print(table(s))
        print("\nFrom cached state; `fleet probe` checks live, `fleet preflight` checks workers can take a job now.")
    return 0


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--brief", action="store_true", help="verdict and one line of capacity")
    p.add_argument("--hook", action="store_true", help=argparse.SUPPRESS)  # the plugin's SessionStart text
    p.add_argument("--can-start", action="store_true",
                   help="one line, exit 0 if this Mac may start another local driver or stack, 1 if not, 2 if unreadable, "
                   "125 if fleet.toml is invalid")
    p.add_argument("--no-refresh", action="store_true", help="don't start a background probe even if the last one is old")


def main(argv: list[str] | None = None) -> int:
    """`python -m fleet_lib status ...` fast path (skips importing the rest of the CLI) and the refresh child."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--refresh"]:
        return refresh_main()
    from . import out
    ap = argparse.ArgumentParser(prog="fleet status", description=__doc__.split("\n\n")[0])
    out.add_json_args(ap)
    add_arguments(ap)
    a = ap.parse_args(argv)
    out.setup_from_args(a, "status")
    try:
        rc = run(a.brief, a.json, a.hook, not a.no_refresh, can_start_only=a.can_start)
    except Exception as e:  # noqa: BLE001 - status must never crash a session start
        if a.hook:
            return 0
        print(f"fleet status: {e}", file=sys.stderr)
        if a.json:
            out.error_json(1, "STATUS_ERROR", str(e), "fleet doctor")
        return 1
    out.finish(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
