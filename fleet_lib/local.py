"""The main Mac's own load, and which repos have live agent sessions on it right now."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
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
    load1 = os.getloadavg()[0]
    cpus = os.cpu_count() or 1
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
