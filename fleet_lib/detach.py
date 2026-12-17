"""`fleet exec --detach` and `fleet wait`: start work, keep going, collect it later by handle.

A handle is the lane id `fleet exec` made. It is known only when it has a detach record under
<state>/detached/, so `fleet wait` never touches a `fleet run` lane or a test shard. A job that ran
on a worker is a lane; one that no worker could take runs here, in the background, on a checkout of
the snapshot (never the live tree). See docs/tech/architecture.md for where each file lives and why.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import config, events, exec_, lanes, wait

HANDLE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")


def root() -> Path:
    return config.STATE / "detached"


def valid(handle: str) -> bool:
    return bool(HANDLE_RE.fullmatch(handle or ""))


def _dir(handle: str) -> Path:
    return root() / handle


def record(handle: str) -> dict | None:
    """The detach record of a handle, or None when it is not one (invalid text, no record)."""
    if not valid(handle):
        return None
    try:
        return json.loads((_dir(handle) / "record.json").read_text())
    except (OSError, ValueError):
        return None


def _write_record(handle: str, rec: dict) -> None:
    d = _dir(handle)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "record.tmp"
    tmp.write_text(json.dumps(rec, indent=2) + "\n")
    tmp.replace(d / "record.json")


def _claim(handle: str) -> None:
    if not valid(handle):
        raise lanes.LaneError(f"bad handle {handle!r}")
    if (_dir(handle) / "record.json").exists():
        raise lanes.LaneError(f"handle {handle} is already in use")


def record_lane(handle: str, job: dict, host: str, keep: bool) -> None:
    """The record of a job handed to a worker, written once the lane exists."""
    _claim(handle)
    ex = job.get("exec") or {}
    _write_record(handle, {"handle": handle, "kind": "lane", "command": ex.get("command"),
                           "snapshot": ex.get("snapshot"), "host": host, "keep": bool(keep),
                           "created": events.now_iso()})


# ---------- the job that runs here ----------

def _checkout(repo: str, sha: str, tree: Path, scratch: Path) -> None:
    """The snapshot's files in `tree`. Not `git archive`, which drops export-ignore paths."""
    env = {**os.environ, "GIT_INDEX_FILE": str(scratch / "index")}
    for args in (["read-tree", sha], ["checkout-index", "-a", f"--prefix={tree}/"]):
        res = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env)
        if res.returncode != 0:
            raise lanes.LaneError(f"git {args[0]}: {res.stderr.strip()}")


def start_local(handle: str, job: dict, repo: str, sha: str, keep: bool) -> None:
    """Run the job here in the background, on the snapshot `sha`. Returns at once.

    The lock is taken before the wrapper starts and inherited by it, so a waiter never sees a job
    that has started but not yet locked as lost.
    """
    _claim(handle)
    d = _dir(handle)
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    _checkout(repo, sha, d / "tree", d)
    (d / "index").unlink(missing_ok=True)
    rec = {"handle": handle, "kind": "local", "command": (job.get("exec") or {}).get("command") or job["command"],
           "run": job["command"], "snapshot": sha, "host": "local", "keep": bool(keep),
           "cpus": lanes.lease_cpus(job), "created": events.now_iso(), "started_ts": time.time()}
    _write_record(handle, rec)
    with open(d / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code = "import sys; from fleet_lib import detach; detach.wrapper(sys.argv[1])"
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(Path(__file__).resolve().parent.parent),
                                                                          os.environ.get("PYTHONPATH")]))}
        subprocess.Popen([sys.executable, "-c", code, str(d)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True, pass_fds=[lock.fileno()],
                         env=env, cwd=str(d))


def wrapper(dir_: str) -> None:
    """The background process of a local job: run it, then write its exit code. Holds the lock throughout."""
    d = Path(dir_)
    rec = json.loads((d / "record.json").read_text())
    tree = d / "tree"
    env = {**os.environ, "FLEET_LOCAL": "1", "FLEET_WORKTREE": str(tree),
           "FLEET_CPUS": str(min(int(rec.get("cpus") or 1), os.cpu_count() or 1))}
    # A cold lane: no .git, no ignored files, so the repo's own setup runs first, as on a worker.
    pre = ". ./.fleet/lane-pre.sh && " if (tree / ".fleet" / "lane-pre.sh").exists() else ""
    line = f"{wait.SHELL_PRELUDE}cd {shlex.quote(str(tree))} && {pre}{rec['run']}"
    with open(d / "log", "wb") as log:
        try:
            rc = subprocess.run([wait.login_shell(), "-lc", line], env=env, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT).returncode
        except OSError as e:
            log.write(f"fleet: could not start the job: {e}\n".encode())
            rc = 127
    if rc < 0:
        rc = 128 - rc
    tmp = d / "rc.tmp"
    tmp.write_text(json.dumps({"rc": rc, "ended": events.now_iso(), "ended_at": time.time()}))
    tmp.replace(d / "rc")


def _local_state(handle: str) -> dict | None:
    """None while the job runs; else {"state", "rc", "ended"}. Lost: lock free and no exit-code file."""
    d = _dir(handle)
    probe = open(d / "lock", "a")
    try:
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None  # held: still running (the wrapper writes the exit code before it lets go)
        fcntl.flock(probe, fcntl.LOCK_UN)
    finally:
        probe.close()
    try:
        data = json.loads((d / "rc").read_text())
    except (OSError, ValueError):
        return {"state": "lost", "rc": None, "ended": events.now_iso(), "ended_at": time.time()}
    return {"state": "done" if data["rc"] == 0 else "failed", "rc": data["rc"], "ended": data.get("ended", ""),
            "ended_at": ended_at(data)}


# ---------- fleet wait ----------

def ended_at(rec: dict) -> float:
    """When a job ended, in epoch seconds: the sub-second `ended_at` when it was written (a local job, a lane
    on a current runner), else the whole-second `ended`. `fleet wait --any` orders finished jobs by it."""
    try:
        return float(rec["ended_at"])
    except (KeyError, TypeError, ValueError):
        pass
    try:
        return datetime.strptime(rec.get("ended") or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return float("inf")


def _lane_log(lease: dict) -> bytes:
    """The whole output, from the copy kept here; fetched once from the worker only when there is none."""
    for p in (lease.get("log"), wait.local_log_path(lease["id"])):
        if p and Path(p).exists():
            return Path(p).read_bytes()
    got = lanes._pull_log(lease)
    return Path(got).read_bytes() if got else b""


@contextlib.contextmanager
def _tidy_lock(handle: str):
    with open(_dir(handle) / "tidy.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _tidy_lane(cfg, handle: str, rec: dict, lease: dict, note) -> None:
    """Clean the lane as a blocking `fleet exec` does: unless it failed, was kept, or the worker is silent."""
    with _tidy_lock(handle):
        lease = lanes.get(handle)
        if lease["state"] not in lanes.TERMINAL or lease["state"] == "lost":
            return
        keep = "--keep" if rec.get("keep") else "the command failed" if lease["state"] == "failed" else None
        if keep:
            note(f"kept lane {handle} on {lease['host']} ({keep}): fleet collect {handle} --clean when done")
            return
        try:
            exec_.clean(cfg, handle)
        except (lanes.LaneError, subprocess.SubprocessError, OSError) as e:
            note(f"couldn't clean up lane {handle} on the worker: {e}. Later: fleet collect {handle} --clean")


def _check_lane(cfg, handle: str, rec: dict) -> dict | None:
    """One poll of a handle's lane: None while it runs, else its outcome."""
    lease = lanes.get(handle)
    if lease["state"] in lanes.ACTIVE:
        status, _ = wait._poll(lease, None)
        lanes.reconcile_one(cfg, handle, status)
        lease = lanes.get(handle)
        if lease["state"] in lanes.ACTIVE:
            return None
    state = lease["state"]
    if state == "collected":
        state = lease.get("outcome", "done")
    code = {"stopped": wait.STOPPED, "lost": wait.LOST}.get(state, wait.job_rc(lease) if state in ("done", "failed") else 1)
    return {"state": state, "exit": code, "rc": lease.get("rc"), "ended": lease.get("ended") or "",
            "ended_at": ended_at(lease) if lease.get("ended") or lease.get("ended_at") else time.time(),
            "host": lease["host"], "fleet_error": state in ("stopped", "lost")}


def _finish(cfg, handle: str, rec: dict, note) -> tuple[dict, bytes]:
    """Output and tidying for an ended handle. The output is read before anything is removed."""
    if rec["kind"] == "lane":
        res = _check_lane(cfg, handle, rec)
        lease = lanes.get(handle)
        data = _lane_log(lease)
        _tidy_lane(cfg, handle, rec, lease, note)
        return res, data
    st = _local_state(handle)
    data = (_dir(handle) / "log").read_bytes() if (_dir(handle) / "log").exists() else b""
    with _tidy_lock(handle):
        shutil.rmtree(_dir(handle) / "tree", ignore_errors=True)
    code = wait.LOST if st["state"] == "lost" else st["rc"]
    return {**st, "exit": code, "host": "here", "fleet_error": st["state"] == "lost"}, data


def _poll_once(cfg, handle: str, rec: dict) -> dict | None:
    if rec["kind"] == "lane":
        return _check_lane(cfg, handle, rec)
    return _local_state(handle)


def _clean(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


def wait_main(handles: list[str], any_: bool = False, timeout: float | None = None, interval: float = 3.0) -> int:
    """Wait for handles; print each one's output and `fleet: <handle> <state> rc=<n>` as it ends."""
    note = lambda msg: print(f"fleet: {msg}", file=sys.stderr, flush=True)  # noqa: E731
    cfg = config.load()
    seen: dict[str, dict] = {}
    unknown = []
    for h in dict.fromkeys(handles):
        rec = record(h)
        if rec:
            seen[h] = rec
        else:
            unknown.append(h)
    for h in unknown:
        note(f"unknown handle {_clean(h)}")
    if not seen:
        note(f"FLEET-ERROR {wait.DISPATCH_ERROR} dispatch_error: unknown handle {_clean(unknown[0]) if unknown else ''}")
        return wait.DISPATCH_ERROR
    deadline = time.time() + timeout if timeout else None
    pending, first_bad, delay = list(seen), 0, min(wait.FIRST_POLL, interval)
    while True:
        ended: dict[str, float] = {}
        found = True
        while found and len(ended) < len(pending):
            # A handle seen running may end before one polled after it is seen ended: look again until a
            # whole round finds no new end, so every job still running ended after all of these.
            found = False
            for h in pending:
                if h not in ended and (r := _poll_once(cfg, h, seen[h])):
                    ended[h], found = r["ended_at"], True
        for h in sorted(ended, key=ended.__getitem__):  # earliest finisher first, to the microsecond
            res, data = _finish(cfg, h, seen[h], note)
            sys.stdout.write(data.decode(errors="replace"))
            sys.stdout.flush()
            rc = "" if res.get("rc") in (None, "") else f" rc={res['rc']}"
            note(f"{h} {res['state']}{rc}")
            if res["fleet_error"]:
                note(f"FLEET-ERROR {res['exit']} {res['state']}: lane {h} {res['state']} on {res['host']}")
            pending.remove(h)
            if any_:
                return res["exit"]
            first_bad = first_bad or res["exit"]
        if not pending:
            return first_bad
        if deadline and time.time() >= deadline:
            note(f"FLEET-ERROR {wait.TIMEOUT} timeout: still running: {' '.join(pending)}")
            return wait.TIMEOUT
        time.sleep(delay)
        delay = min(interval, delay * 1.6)
