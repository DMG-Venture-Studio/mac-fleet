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
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import config, events, exec_, lanes, local, wait

TREE = "tree" + config.NOINDEX  # the job's checkout: Spotlight skips folders named so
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
        rec = json.loads((_dir(handle) / "record.json").read_text())
    except (OSError, ValueError):
        return None
    if rec.get("kind") == "waiting" and not rec.get("placer_pid"):
        with contextlib.suppress(OSError, ValueError):
            rec["placer_pid"] = int((_dir(handle) / "placer.pid").read_text())
    return rec


def _write_record(handle: str, rec: dict) -> None:
    """Only the process the job is with now writes its record: the caller until it starts the placer or wrapper,
    then the placer until it starts the wrapper, then the wrapper."""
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


def record_lane(handle: str, job: dict, host: str, keep: bool, held: bool = False) -> None:
    """The record of a job handed to a worker, written once the lane exists. `held`: the placer of a
    waiting record calls it, and keeps that record's folder and lock."""
    if not held:
        _claim(handle)
    ex = job.get("exec") or {}
    _write_record(handle, {"handle": handle, "kind": "lane", "command": ex.get("command"),
                           "snapshot": ex.get("snapshot"), "host": host, "keep": bool(keep),
                           "created": events.now_iso()})


def forget(handle: str) -> None:
    """The record of a start that was interrupted, whose job has been ended."""
    shutil.rmtree(_dir(handle), ignore_errors=True)


# ---------- the job that runs here ----------

def _checkout(repo: str, sha: str, tree: Path, scratch: Path) -> None:
    """The snapshot's files in `tree`. Not `git archive`, which drops export-ignore paths."""
    env = {**os.environ, "GIT_INDEX_FILE": str(scratch / "index")}
    for args in (["read-tree", sha], ["checkout-index", "-a", f"--prefix={tree}/"]):
        res = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env)
        if res.returncode != 0:
            raise lanes.LaneError(f"git {args[0]}: {res.stderr.strip()}")


def _spawn_wrapper(d: Path, fd: int) -> None:
    code = "import sys; from fleet_lib import detach; detach.wrapper(sys.argv[1])"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(Path(__file__).resolve().parent.parent),
                                                                      os.environ.get("PYTHONPATH")]))}
    proc = subprocess.Popen([sys.executable, "-c", code, str(d)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True, pass_fds=[fd],
                            env=env, cwd=str(d))
    local.hand_over_local_run(proc.pid)  # the caller exits now; the load check must go on counting the job


def start_local(handle: str, job: dict, repo: str, sha: str, keep: bool, held_fd: int | None = None) -> None:
    """Run the job here in the background, on the snapshot `sha`. Returns at once.

    The lock is taken before the wrapper starts and inherited by it, so a waiter never sees a job
    that has started but not yet locked as lost. `held_fd`: the placer of a waiting record passes the
    lock it already holds, and the record's folder stays.
    """
    d = _dir(handle)
    if held_fd is None:
        _claim(handle)
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
    else:
        config.remove_noindexed(d / TREE)
    _checkout(repo, sha, d / TREE, d)
    (d / "index").unlink(missing_ok=True)
    rec = {"handle": handle, "kind": "local", "command": (job.get("exec") or {}).get("command") or job["command"],
           "run": job["command"], "snapshot": sha, "host": "local", "keep": bool(keep),
           "cpus": lanes.lease_cpus(job), "created": events.now_iso(), "started_ts": time.time()}
    _write_record(handle, rec)
    if held_fd is not None:
        _spawn_wrapper(d, held_fd)
        return
    with open(d / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _spawn_wrapper(d, lock.fileno())


# ---------- the job that waits for a lane ----------

def start_waiting(handle: str, job: dict, keep: bool, wait_max_s: float, fresh: bool, interval: float,
                  remote_only: bool = False) -> None:
    """Write a `waiting` record and start the placer, which waits for a lane (or this Mac's load) in the
    background and then turns the record into a `lane` or `local` one. Returns at once.

    From its start on the record is the placer's, so its pid goes in a file of its own. The placer starts with the
    stop signals blocked and takes them once it can act on them: a stop that comes sooner waits, it is not lost."""
    _claim(handle)
    d = _dir(handle)
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    (d / "job.json").write_text(json.dumps({"job": job, "keep": bool(keep), "wait_max_s": wait_max_s, "fresh": fresh,
                                            "interval": interval, "remote_only": remote_only}))
    rec = {"handle": handle, "kind": "waiting", "command": (job.get("exec") or {}).get("command") or job["command"],
           "run": job["command"], "snapshot": (job.get("exec") or {}).get("snapshot"), "host": None, "keep": bool(keep),
           "why": "", "created": events.now_iso(), "started_ts": time.time()}
    with open(d / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _write_record(handle, rec)
        code = "import sys; from fleet_lib import detach; detach.placer(sys.argv[1], int(sys.argv[2]))"
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(Path(__file__).resolve().parent.parent),
                                                                          os.environ.get("PYTHONPATH")]))}
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, _STOP_SIGNALS)
        try:
            proc = subprocess.Popen([sys.executable, "-c", code, str(d), str(lock.fileno())], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                                    close_fds=True, pass_fds=[lock.fileno()], env=env, cwd=str(d))
            tmp = d / "placer.tmp"
            tmp.write_text(str(proc.pid))
            tmp.replace(d / "placer.pid")
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)


_STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)
PID_WAIT_S = 60.0  # for a process just started to say its id: Python starts slowly on a busy Mac


def _running(handle: str) -> bool:
    """Whether a process of the job still holds its lock. Free: the job is over, and the ids in its record may
    belong to anyone by now."""
    with open(_dir(handle) / "lock", "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
    return False


def signal_job(rec: dict) -> bool:
    """SIGTERM the process a job is with now: a waiting handle's placer, a local handle's wrapper. False when there
    is none to signal: the job is over, or it has become a lane.

    The record is read again after the signal. A placer writes what the job became before its last look for a stop,
    so a signal too late for that look finds the record changed here, and goes to whom the job is with now."""
    handle, deadline = rec["handle"], time.time() + PID_WAIT_S
    while _running(handle) and time.time() < deadline:
        rec = record(handle) or rec
        key = {"waiting": "placer_pid", "local": "wrapper_pid"}.get(rec.get("kind"))
        if key is None:
            return False
        if rec.get(key):
            with contextlib.suppress(OSError):
                os.kill(int(rec[key]), signal.SIGTERM)
                if (record(handle) or rec).get("kind") == rec["kind"]:
                    return True
                continue
        time.sleep(0.05)  # handed over just now: the next process has not said its id yet
    return False


def _set_why(handle: str, why: str) -> None:
    rec = record(handle)
    if rec and rec.get("kind") == "waiting":
        _write_record(handle, {**rec, "why": why})


def _end_waiting(d: Path, code: int, state: str, text: str) -> None:
    """The placer's last word when it never started the job: its exit code and FLEET-ERROR line, as the result."""
    tmp = d / "rc.tmp"
    tmp.write_text(json.dumps({"rc": code, "state": state, "error": text, "ended": events.now_iso(),
                               "ended_at": time.time()}))
    tmp.replace(d / "rc")


def _stop_handed_off(cfg, handle: str, job: dict, host: str, keep: bool, never_started, token: str | None) -> None:
    """A stop that came during the hand-off to a worker, however it ended. A lane that is there, or may be
    (a start with no clear answer), is stopped; with none, `never_started` says the job is stopped.
    `token` names a start that was sent and that the worker did not know of."""
    try:
        lease = lanes.get(handle)
    except lanes.LaneError:
        lease = None
    if not lease or lease["state"] == "reserved" or lease["state"] not in lanes.ACTIVE:
        lanes.release(handle)
        never_started()
        if token:
            lanes.end_start(host, handle, token)  # it may still be on its way
        return
    lease["exec"] = job["exec"]
    lanes.save(lease)
    record_lane(handle, job, host, keep, held=True)  # first: an unreachable worker leaves a handle that works
    with contextlib.suppress(lanes.LaneError, OSError, subprocess.SubprocessError):
        lanes.stop(cfg, handle)


def placer(dir_: str, fd: int) -> None:
    """The background process of a waiting job. Holds the record's lock (`fd`) until it has written what the
    job became: a lane, a local job (its wrapper inherits the lock), or an rc file saying why it never ran.

    A stop before the hand-off ends it at once. From the hand-off on, a stop only sets a flag, which is acted
    on when the hand-off has ended, so no lane or job is left that nothing tracks."""
    from . import cli, loadguard, probe, waitroom

    d = Path(dir_)
    handle = d.name
    handing_off: list[bool] = []  # non-empty once the job is being handed over
    asked: list[int] = []  # the stop signals that came since

    def end_stopped(why: str) -> None:
        _end_waiting(d, wait.STOPPED, "stopped", f"FLEET-ERROR {wait.STOPPED} stopped: {why}")

    def stop(sig, _frame):
        if handing_off:
            asked.append(sig)  # no lock, no SSH: the code this interrupts may hold either
            return
        lanes.release(handle)
        end_stopped("stopped while waiting for a lane")
        os._exit(0)

    def stop_asked() -> bool:
        """The last look at the flag: from here to the exit both signals are blocked, so a later `fleet stop`
        finds this process gone and stops the job itself. One that came in between is still pending."""
        signal.pthread_sigmask(signal.SIG_BLOCK, _STOP_SIGNALS)
        return bool(asked) or bool(signal.sigpending() & set(_STOP_SIGNALS))

    for s in _STOP_SIGNALS:
        signal.signal(s, stop)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, _STOP_SIGNALS)  # blocked since before this process existed
    spec = json.loads((d / "job.json").read_text())
    job, keep, budget = spec["job"], spec["keep"], float(spec["wait_max_s"])
    t0 = time.time()
    text = f"{budget / 60:g}m" if budget >= 60 else f"{budget:g}s"

    cfg = config.load()
    note = lambda msg: _set_why(handle, msg.removeprefix("waiting for a lane (").removesuffix(")"))  # noqa: E731

    patience = waitroom.Patience(waiting=True)  # this process only exists because the job waits

    def attempt(fresh: bool):
        try:
            dec = cli._decide(cfg, job, fresh, reserve=handle, fast=True)
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            return "here", (None, f"couldn't check the workers ({e})"), False
        if dec.host not in (None, "local"):
            return "ok", (dec, None), False
        how, why = ("here", dec.reason) if dec.host == "local" else patience.judge(dec)
        return how, (dec, why), "stale_probe" in dec.rejected_kinds.values()

    try:
        res, _ = waitroom.until_room(lambda f: ("wait", res_[1][1], res_[2]) if (res_ := attempt(f))[0] == "wait" else res_,
                                     budget, float(spec["interval"]), bool(spec["fresh"]), note)
    except waitroom.NoRoom as e:
        _end_waiting(d, wait.NOTHING_FITS, "nothing_fits",
                     f"FLEET-ERROR {wait.NOTHING_FITS} nothing_fits: no lane came free within {text} ({e.why})")
        return
    dec = res[1][0]
    why_here = res[1][1]
    code, state = wait.NOTHING_FITS, "nothing_fits"
    if res[0] == "ok":
        handing_off.append(True)
        error = None
        try:
            lease = lanes.dispatch(cfg, job, dec.host, dec.reason, handle)
            lease["exec"] = job["exec"]
            lanes.save(lease)
            record_lane(handle, job, dec.host, keep, held=True)
        except (lanes.LaneError, OSError, subprocess.SubprocessError) as e:
            error = e
        if stop_asked():
            _stop_handed_off(cfg, handle, job, dec.host, keep, lambda: end_stopped("stopped during the hand-off"),
                             getattr(error, "token", None))
            return
        if not error:
            return
        lanes.release(handle)
        code, state, why_here = wait.DISPATCH_ERROR, "dispatch_error", str(error)
        if not isinstance(error, lanes.HandoffError) or error.started is None:
            _end_waiting(d, code, state, f"FLEET-ERROR {code} {state}: {error}")
            return
        # It certainly never started there: this Mac takes it, as for a run that did not wait. Back to waiting, now
        # for this Mac's load, so a stop acts at once again; one that came since the look above is still pending.
        probe.mark_unreachable(dec.host, why_here)
        handing_off.clear()
        signal.pthread_sigmask(signal.SIG_UNBLOCK, _STOP_SIGNALS)
    if spec.get("remote_only"):
        _end_waiting(d, code, state, f"FLEET-ERROR {code} {state}: {why_here}")
        return
    try:
        run_record = loadguard.admit(lanes.lease_cpus(job), budget - (time.time() - t0), note, float(spec["interval"]), cfg)
    except loadguard.MainMacBusy as e:
        _end_waiting(d, wait.NOTHING_FITS, "main_mac_busy", f"FLEET-ERROR {wait.NOTHING_FITS} main_mac_busy: {e}")
        return
    handing_off.append(True)
    error = None
    try:
        start_local(handle, job, job["repo"], job["exec"]["snapshot"], keep, held_fd=fd)
    except (lanes.LaneError, OSError, subprocess.SubprocessError) as e:
        error = e
        local.end_local_run(run_record)  # the job never started here
    stopped = stop_asked()
    if stopped and not error:
        signal_job(record(handle) or {"handle": handle})  # its wrapper ends the job and writes the result
    elif stopped:
        end_stopped("stopped during the hand-off")
    elif error:
        _end_waiting(d, wait.DISPATCH_ERROR, "dispatch_error", f"FLEET-ERROR {wait.DISPATCH_ERROR} dispatch_error: {error}")


def wrapper(dir_: str) -> None:
    """The background process of a local job: run it in its own process group, then write its exit code. Holds
    the lock throughout. SIGTERM or SIGINT signals the job's group, waits 10 s, then kills it (143 or 130)."""
    d = Path(dir_)
    asked: list[tuple[int, float]] = []
    proc = None
    for s in _STOP_SIGNALS:  # before the pid is published: whoever reads it may signal at once
        signal.signal(s, lambda sig, _f: asked.append((sig, time.time())) or (proc and _signal_group(proc, sig)))
    rec = json.loads((d / "record.json").read_text())
    _write_record(d.name, {**rec, "wrapper_pid": os.getpid()})
    tree = d / TREE
    env = {**os.environ, "FLEET_LOCAL": "1", "FLEET_WORKTREE": str(tree),
           "FLEET_CPUS": str(min(int(rec.get("cpus") or 1), os.cpu_count() or 1))}
    # A cold lane: no .git, no ignored files, so the repo's own setup runs first, as on a worker.
    # Each step is its own line: joined with `&&`, a job like `a & b` made bash run `cd tree && a` in a background
    # subshell, so `b` ran outside the tree (zsh runs the cd in front, so only Linux showed it).
    pre = ". ./.fleet/lane-pre.sh || exit $?\n" if (tree / ".fleet" / "lane-pre.sh").exists() else ""
    line = f"{wait.SHELL_PRELUDE}cd {shlex.quote(str(tree))} || exit 1\n{pre}{rec['run']}"
    with open(d / "log", "wb") as log:
        try:
            proc = subprocess.Popen([wait.login_shell(), "-lc", line], env=env, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, process_group=0)
            if asked:  # a signal that came before the job existed
                _signal_group(proc, asked[0][0])
            while True:
                try:
                    rc = proc.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if asked and time.time() - asked[0][1] > 10:
                        _signal_group(proc, signal.SIGKILL)
        except OSError as e:
            log.write(f"fleet: could not start the job: {e}\n".encode())
            rc = 127
    local.end_own_runs()  # the job has stopped: it no longer weighs on this Mac's next load check
    if rc < 0:
        rc = 128 - rc
    if asked:
        rc = 130 if asked[0][0] == signal.SIGINT else 143
    tmp = d / "rc.tmp"
    tmp.write_text(json.dumps({"rc": rc, "ended": events.now_iso(), "ended_at": time.time()}))
    tmp.replace(d / "rc")


def _signal_group(proc: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass  # the group is already gone


def _local_state(handle: str) -> dict | None:
    """None while the job runs; else {"state", "rc", "ended"}. Lost: lock free and no exit-code file."""
    d = _dir(handle)
    if _running(handle):
        return None  # the wrapper writes the exit code before it lets go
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


@contextlib.contextmanager
def _tidy_lock(handle: str):
    with open(_dir(handle) / "tidy.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _lane_log(handle: str, lease: dict, note) -> tuple[bytes, bool]:
    """The output and whether it is all of it; if not, a line says so and the lane must not be cleaned."""
    try:
        with _tidy_lock(handle):  # two waiters fetch once, and neither cleans while the other fetches
            saved = lanes.ensure_log(lease)
        if saved:
            return saved.read_bytes(), True
        part = lanes.saved_log(lease)
        what = "to its end; what is printed here is only a part" if part else ""
        note(f"could not fetch the output of {handle} from {lease['host']} {what}".rstrip()
             + f"; `fleet wait {handle}` tries again")
        return part.read_bytes() if part else b"", False
    except lanes.LogGone:
        note(f"the output of {handle} is gone: {lease['host']} no longer has the lane")
    return b"", False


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
        data, had = _lane_log(handle, lease, note)
        if had:
            _tidy_lane(cfg, handle, rec, lease, note)
        return res, data
    if rec["kind"] == "waiting":
        st = _waiting_state(handle)
        return {**st, "host": "here", "fleet_error": True}, b""
    st = _local_state(handle)
    data = (_dir(handle) / "log").read_bytes() if (_dir(handle) / "log").exists() else b""
    with _tidy_lock(handle):
        config.remove_noindexed(_dir(handle) / TREE)
    code = wait.LOST if st["state"] == "lost" else st["rc"]
    return {**st, "exit": code, "host": "here", "fleet_error": st["state"] == "lost"}, data


def _waiting_state(handle: str) -> dict | None:
    """None while the placer holds the lock (and until the record has turned into a lane or local one); else
    why the job never ran, from the placer's rc file."""
    d = _dir(handle)
    if _running(handle):
        return None
    cur = record(handle)
    if cur and cur.get("kind") != "waiting":
        return None  # became a lane or a local job after the lock was let go: the next poll reads it as that
    try:
        data = json.loads((d / "rc").read_text())
    except (OSError, ValueError):
        return {"state": "lost", "rc": None, "exit": wait.LOST, "ended": events.now_iso(), "ended_at": time.time(),
                "error": f"FLEET-ERROR {wait.LOST} lost: {handle} stopped waiting without a result"}
    return {"state": data["state"], "rc": data["rc"], "exit": data["rc"], "ended": data.get("ended", ""),
            "ended_at": ended_at(data), "error": data.get("error", "")}


def _poll_once(cfg, handle: str, rec: dict) -> dict | None:
    if rec["kind"] == "waiting":
        return _waiting_state(handle)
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
    said: set[str] = set()
    while True:
        for h in pending:  # a waiting job may have become a lane or a local job since the last look
            if seen[h]["kind"] == "waiting" and (cur := record(h)):
                seen[h] = cur
            if seen[h]["kind"] == "waiting" and h not in said:
                said.add(h)
                note(f"{h} waiting for a lane" + (f" ({seen[h]['why']})" if seen[h].get("why") else ""))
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
                note(res.get("error") or f"FLEET-ERROR {res['exit']} {res['state']}: lane {h} {res['state']} on {res['host']}")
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
