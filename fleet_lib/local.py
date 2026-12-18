"""The main Mac's own load, and which repos have live agent sessions on it right now."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from functools import lru_cache
from pathlib import Path

from . import config


def _mem_free_pct() -> float:
    try:
        out = subprocess.run(["memory_pressure", "-Q"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"free percentage:\s*(\d+)", out)
        if m:
            return float(m.group(1))
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        info = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
        total = float(info["MemTotal"].split()[0])
        return round(float(info["MemAvailable"].split()[0]) * 100 / total, 1)
    except (OSError, KeyError, ValueError):
        return 0.0


def _ps() -> str:
    return subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True, timeout=5).stdout


def _cwd(pid: int) -> str | None:
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fn"], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        for line in out.splitlines():
            if line.startswith("n"):
                return line[1:]
        return None
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return None


@lru_cache(maxsize=256)
def repo_of(path: str) -> tuple[str, str] | None:
    """(repo name, repo root) for a directory inside a git repo."""
    try:
        root = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if root.returncode != 0:
        return None
    top = root.stdout.strip()
    return re.sub(r"[^A-Za-z0-9._-]", "-", Path(top).name), top


def agent_processes(ps_text: str, agents: list[str]) -> list[tuple[int, str]]:
    """(pid, agent) for processes whose command or script is one of the agent CLIs. Skips fleet itself."""
    found = []
    names = set(agents)
    me = os.getpid()
    for line in ps_text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        pid, args = int(parts[0]), parts[1]
        if pid == me or "fleet_lib" in args:
            continue
        tokens = args.split()[:3]  # the binary, or `node /path/to/claude`
        hit = next((Path(t).name for t in tokens if Path(t).name in names), None)
        if hit:
            found.append((pid, hit))
    return found


def probe_driver(cfg: config.Config) -> dict:
    load1, cpus = read_load() or (0.0, os.cpu_count() or 1)
    sessions = []
    try:
        procs = agent_processes(_ps(), cfg.agents)
    except (OSError, subprocess.TimeoutExpired):
        procs = []
    for pid, agent in procs:
        cwd = _cwd(pid)
        repo = repo_of(cwd) if cwd else None
        sessions.append({"pid": pid, "agent": agent, "cwd": cwd, "repo": repo[0] if repo else None,
                         "repo_path": repo[1] if repo else None})
    by_repo: dict[str, int] = {}
    for s in sessions:
        key = s["repo"] or "(no repo)"
        by_repo[key] = by_repo.get(key, 0) + 1
    return {
        "name": config.DRIVER, "ts": int(time.time()), "reachable": True,
        "load1": round(load1, 2), "cpus": cpus, "load_ratio": round(load1 / cpus, 2),
        "mem_free_pct": _mem_free_pct(), "sessions": sessions, "sessions_by_repo": by_repo,
    }


def read_load() -> tuple[float, int] | None:
    """(load1, cpu count) of this Mac, or None when unreadable. FLEET_TEST_LOAD=<load1>/<cpus> fakes it."""
    fake = os.environ.get("FLEET_TEST_LOAD")
    try:
        if fake:
            a, b = fake.split("/")
            load1, cpus = float(a), int(b)
        else:
            load1, cpus = os.getloadavg()[0], os.cpu_count() or 0
    except (OSError, ValueError):
        return None
    if not (load1 >= 0 and load1 != float("inf")) or cpus < 1:  # negative, NaN, infinite, no cores
        return None
    return load1, cpus


def load_verdict(load1: float | None, cpus: int | None, threshold: float, own_threads: int = 0) -> dict:
    """Is this Mac free to start another local driver or stack?

    own_threads: CPU threads of fleet's own local runs started in the last 60 s; load1 does not show
    them yet, so they count on top. `safe` is None when the load could not be read."""
    out = {"safe": None, "load1": load1, "cpus": cpus, "load_per_core": None, "threshold": threshold, "why": ""}
    if load1 is None or not cpus or cpus < 1 or not (load1 >= 0) or load1 == float("inf"):
        out["why"] = "the load could not be read"
        return out
    eff = load1 + max(0, own_threads)
    limit = threshold * cpus
    out["load_per_core"] = round(eff / cpus, 2)
    out["safe"] = eff <= limit
    shown = f"{eff:.1f}"
    out["why"] = (f"load {shown} is within {limit:.1f}" if out["safe"] else f"load {shown} is over {limit:.1f}")
    return out


RECENT_S = 60  # a local run's CPU threads count on top of load1 this long: load1 has not caught up with them


def _jobs_dir() -> Path:
    return config.STATE / "local-jobs"


def _pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False
    return True


def recent_local_threads(now: float | None = None) -> int:
    """CPU threads of fleet's own local runs started in the last RECENT_S seconds that have not stopped.

    A run's record goes when the run stops (`end_local_run`), or counts for nothing once its process is dead.
    This process's own records count too: a run that starts several here (a test run's shards, one by one)
    must see the ones it has just started, as any other caller would."""
    now = time.time() if now is None else now
    total = 0
    try:
        files = list(_jobs_dir().glob("*.json"))
    except OSError:
        return 0
    for f in files:
        try:
            r = json.loads(f.read_text())
            if now - float(r["started_ts"]) <= RECENT_S and _pid_alive(r["pid"]):
                total += max(1, int(r.get("cpus") or 1))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return total


def _read_run(p: Path) -> dict | None:
    try:
        r = json.loads(p.read_text())
        return r if isinstance(r, dict) else None
    except (OSError, ValueError):
        return None


def _write_run(pid: int, cpus: int, started_ts: float) -> Path:
    _jobs_dir().mkdir(parents=True, exist_ok=True)
    p = _jobs_dir() / f"{pid}.{uuid.uuid4().hex[:12]}.json"
    tmp = p.with_name(f".{p.name}.tmp")
    tmp.write_text(json.dumps({"cpus": max(1, int(cpus)), "started_ts": started_ts, "pid": pid}) + "\n")
    tmp.replace(p)
    return p


def _own_runs(pid: int) -> list[Path]:
    try:  # `<pid>.json` is the one-record-per-process name of earlier versions
        return [*_jobs_dir().glob(f"{pid}.*.json"), *_jobs_dir().glob(f"{pid}.json")]
    except OSError:
        return []


def _prune_dead() -> None:
    try:
        files = list(_jobs_dir().glob("*.json"))
    except OSError:
        return
    for f in files:
        r = _read_run(f)
        if r is not None and not _pid_alive(r.get("pid")):
            f.unlink(missing_ok=True)


def record_local_run(cpus: int, pid: int | None = None) -> Path:
    """Write one run's record so the next caller's load check counts it; returns it for `end_local_run`.
    Call under lanes.lock(). Each run started here has its own record, ended when that run stops."""
    _prune_dead()
    return _write_run(os.getpid() if pid is None else pid, cpus, time.time())


def end_local_run(record: Path | None) -> None:
    """The run of `record` has stopped: it no longer counts. Takes no lock, so a stop handler may call it."""
    if record is not None:
        record.unlink(missing_ok=True)


def end_own_runs() -> None:
    """Every run this process holds a record for has stopped (a detached job's wrapper, as it exits)."""
    for f in _own_runs(os.getpid()):
        f.unlink(missing_ok=True)


def hand_over_local_run(pid: int) -> None:
    """The run this process was admitted for now lives in `pid` (a detached job's wrapper): its record goes there,
    so it still counts once this process exits. Nothing to do when this process has no record (`--here`)."""
    from . import lanes
    with lanes.lock():
        for own in _own_runs(os.getpid()):
            r = _read_run(own)
            try:
                if r:
                    _write_run(pid, int(r.get("cpus") or 1), float(r["started_ts"]))
            except (KeyError, TypeError, ValueError):
                continue
            own.unlink(missing_ok=True)
