"""fleet preflight: can each worker actually take a job right now? A few seconds, before a big fan-out.

One SSH call per worker, all in parallel, each with a short timeout. Each call checks that the
lane runner is there, free disk, whether Docker answers, how many lanes run, and, when this repo
commits a .fleet/worker-setup.sh, whether that setup ran on the worker and succeeded.

It reuses an SSH ControlMaster connection when one is open (ControlMaster=no still uses an
existing ControlPath socket) and never starts a new master, whose background process would keep
the output pipe open. It reads and writes no state: it doesn't replace `fleet probe`.
"""

from __future__ import annotations

import os
import re
import subprocess
import time

from . import place, remote, status
from .specs import parse_kv

NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
MIN_DISK_GB = 10

SCRIPT = r"""
L=.fleet/bin/lane
if [ -x "$L" ]; then echo lane_runner=1; echo "lanes_running=$($L count 2>/dev/null)"; else echo lane_runner=0; fi
set -- $(df -k / | tail -n 1); echo "disk_free_kb=$4"
case " $("$L" features 2>/dev/null </dev/null) " in
  *" docker-check "*) "$L" docker-check 2>/dev/null </dev/null | grep '^docker' ;;   # what `fleet probe` reads
  *) S=; for s in "$HOME/.orbstack/run/docker.sock" /var/run/docker.sock; do if [ -S "$s" ]; then S=$s; break; fi; done
     if [ -n "$S" ] && curl -s -m 1 --unix-socket "$S" http://localhost/_ping 2>/dev/null | grep -q OK; then echo docker=1
     elif [ -n "$S" ]; then echo docker=0; echo docker_sock=1; else echo docker=0; fi ;;
esac
echo "load1=$( (sysctl -n vm.loadavg 2>/dev/null | awk '{print $2}') || cut -d' ' -f1 /proc/loadavg 2>/dev/null)"
R=__REPO__
if [ -n "$R" ]; then
  if [ -f ".fleet/setup/$R/last.rc" ]; then echo "setup_rc=$(cut -d' ' -f1 ".fleet/setup/$R/last.rc")"; else echo setup_rc=missing; fi
fi
echo preflight=1
"""


def _ssh(host: str, script: str, timeout: float) -> subprocess.CompletedProcess:
    if remote._local():
        home = remote.fake_home(host)
        return subprocess.run(["sh", "-s"], input=script.encode(), capture_output=True, timeout=timeout,
                              cwd=home, env={**os.environ, "HOME": str(home)})
    connect = max(1, int(timeout) - 1)
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={connect}", "-o", "ControlMaster=no",
         "-o", "ServerAliveInterval=2", "-o", "ServerAliveCountMax=1", host, "sh -s"],
        input=script.encode(), capture_output=True, timeout=timeout,
    )


def repo_setup(cwd: str | None = None) -> str | None:
    """This repo's name if it commits a .fleet/worker-setup.sh at HEAD (so workers must have run it)."""
    root = status._repo_root(cwd)
    if root is None or not (root / ".fleet" / "worker-setup.sh").exists():
        return None
    res = subprocess.run(["git", "-C", str(root), "cat-file", "-e", "HEAD:.fleet/worker-setup.sh"], capture_output=True)
    if res.returncode != 0:
        return None
    name = re.sub(r"[^A-Za-z0-9._-]", "-", root.name)
    return name if NAME_RE.match(name) else None


def check(host: str, repo: str | None, need_docker: bool, timeout: float) -> dict:
    out: dict = {"name": host, "ok": False, "reachable": False, "why": ""}
    started = time.monotonic()
    try:
        res = _ssh(host, SCRIPT.replace("__REPO__", repo or ""), timeout)
    except (subprocess.TimeoutExpired, OSError) as e:
        out.update(why=f"no answer within {timeout:g}s" if isinstance(e, subprocess.TimeoutExpired) else str(e),
                   ms=round((time.monotonic() - started) * 1000))
        return out
    out["ms"] = round((time.monotonic() - started) * 1000)
    d = parse_kv(res.stdout.decode(errors="replace"))
    if res.returncode != 0 or d.get("preflight") != "1":
        err = (res.stderr.decode(errors="replace").strip().splitlines() or [f"exit {res.returncode}"])[-1]
        out["why"] = f"unreachable: {err[:120]}"
        return out
    try:
        disk = int(d.get("disk_free_kb") or 0) // (1024 * 1024)
    except ValueError:
        disk = 0
    out.update(reachable=True, lane_runner=d.get("lane_runner") == "1", disk_free_gb=disk,
               docker=d.get("docker") == "1", docker_why=d.get("docker_why", ""), lanes_running=int(d.get("lanes_running") or 0) if (d.get("lanes_running") or "").isdigit() else 0,
               load1=d.get("load1") or "")
    if repo:
        rc = d.get("setup_rc", "missing")
        out["setup"] = "ok" if rc == "0" else "missing" if rc == "missing" else f"failed (exit {rc})"
    problems = []
    if not out["lane_runner"]:
        problems.append("no lane runner (fleet up)")
    if disk < MIN_DISK_GB:
        problems.append(f"only {disk} GB disk free")
    if need_docker and not out["docker"]:
        why = place.docker_reason(out)
        problems.append(f"Docker down: {why}" if why else
                        "Docker isn't answering" + (" (socket there, engine asleep?)" if d.get("docker_sock") else ""))
    if repo and out.get("setup") != "ok":
        problems.append(f"{repo} worker setup {out['setup']} (fleet up)")
    out["ok"] = not problems
    out["why"] = "; ".join(problems) or "ready"
    return out


def run(hosts: list[str] | None = None, need_docker: bool = False, timeout: float = 2.5, cwd: str | None = None) -> dict:
    s = status.summary(cwd)
    if s["state"] in ("not_set_up", "worker"):
        return {"state": s["state"], "ok": [], "workers": [], "verdict": s["verdict"]}
    names = [w["name"] for w in s["workers"]]
    if hosts:
        unknown = [h for h in hosts if h not in names]
        if unknown:
            raise ValueError(f"not known workers: {', '.join(unknown)}")
        names = hosts
    repo = repo_setup(cwd)
    started = time.monotonic()
    views = remote.parallel(lambda n: check(n, repo, need_docker, timeout), names, workers=16)
    ok = [v["name"] for v in views if v["ok"]]
    verdict = (f"{len(ok)}/{len(views)} workers can take a job" + (f": {', '.join(ok)}" if ok else "; run locally"))
    return {"state": "ready" if ok else "none", "ok": ok, "workers": views, "verdict": verdict, "repo_setup": repo,
            "secs": round(time.monotonic() - started, 2)}


def render(r: dict) -> str:
    lines = [r["verdict"]]
    for v in r["workers"]:
        extra = ""
        if v.get("reachable"):
            extra = (f"  disk {v['disk_free_gb']}G, docker {'up' if v['docker'] else 'down'}, "
                     f"{v['lanes_running']} lane(s) running, load {v['load1'] or '?'}"
                     + (f", setup {v['setup']}" if "setup" in v else "") + f", {v.get('ms', 0)} ms")
        lines.append(f"  {'ok ' if v['ok'] else 'no '} {v['name']}: {v['why']}{extra}")
    return "\n".join(lines)

