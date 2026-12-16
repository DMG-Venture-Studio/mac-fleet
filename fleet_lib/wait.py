"""`fleet run --wait`: dispatch a job, follow its lane to the end, exit with the job's status.

A Makefile target can wrap it (`check-remote: ; fleet run --wait .fleet/check.toml`) and
behave like the local command: the lane's output streams to stdout and the exit code is
the job's own. Outcomes that aren't the job's own status get codes of their own, kept
out of the range jobs normally use (see EXIT below and the README).
"""

from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config, lanes, remote

# Fleet-side outcomes. The job's own exit code is passed through unchanged otherwise.
NOTHING_FITS = 120  # no worker has room; nothing was started
STOPPED = 121  # the lane was stopped by someone else (`fleet stop`, the board)
LOST = 122  # the worker stopped answering past the lease, or the lane vanished (reboot, crash)
TIMEOUT = 124  # --timeout passed; the lane keeps running
DISPATCH_ERROR = 125  # bad job file, unknown host, hand-off or start failed
INTERRUPTED = 130  # Ctrl-C; the lane was stopped on the worker

EXIT = {
    "nothing_fits": NOTHING_FITS,
    "stopped": STOPPED,
    "lost": LOST,
    "timeout": TIMEOUT,
    "dispatch_error": DISPATCH_ERROR,
    "interrupted": INTERRUPTED,
}

_CHUNK = 4_000_000  # most log bytes fetched per poll


def parse_duration(text: str) -> float:
    """'90', '90s', '30m', '2h' -> seconds."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", text or "")
    if not m:
        raise ValueError(f"bad duration {text!r}; use e.g. 90, 90s, 30m or 2h")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)]


def job_rc(lease: dict) -> int:
    try:
        return int(lease.get("rc"))
    except (TypeError, ValueError):
        return 1


def _log_since(lease: dict, offset: int) -> bytes | None:
    """Bytes of the lane's log on the worker past `offset`, or None if the worker can't be read."""
    path = f'"$HOME/.fleet/lanes/{lease["id"]}/log"'
    script = f'f={path}; [ -f "$f" ] || exit 0; tail -c +{offset + 1} "$f" | head -c {_CHUNK}\n'
    try:
        res = remote.run_script(lease["host"], script, timeout=30)
    except subprocess.TimeoutExpired:
        return None
    return res.stdout if res.returncode == 0 else None


class _Stream:
    """Copies new lane output to `sink`, whole lines only, so a poll never splits a line or a character."""

    def __init__(self, sink):
        self.sink, self.offset, self.pending = sink, 0, b""

    def pull(self, lease: dict, final: bool = False) -> bool:
        if not self.sink:
            return True
        while True:
            data = _log_since(lease, self.offset)
            if data is None:
                return False
            self.offset += len(data)
            self.pending += data
            cut = len(self.pending) if final else self.pending.rfind(b"\n") + 1
            if cut:
                self.sink(self.pending[:cut].decode(errors="replace"))
            self.pending = self.pending[cut:]
            if len(data) < _CHUNK:
                return True


def local_log_path(lane_id: str) -> Path:
    return config.LANE_LOGS / f"{lane_id}.log"


def follow(cfg: config.Config, lane_id: str, sink=None, note=None, timeout: float | None = None,
           interval: float = 3.0) -> dict:
    """Wait for a lane to end. Streams its log to `sink` (str -> None) if given.

    Returns {"state", "exit", "lane", "log"}; `exit` is the code `fleet run --wait` exits with.
    Ctrl-C stops the lane on the worker and returns `interrupted`.
    """
    note = note or (lambda s: None)
    stream = _Stream(sink)
    deadline = time.time() + timeout if timeout else None
    try:
        while True:
            lanes.reconcile(cfg)
            lease = lanes.get(lane_id)
            if lease["state"] not in lanes.ACTIVE:
                break
            stream.pull(lease)
            if deadline and time.time() >= deadline:
                return {"state": "timeout", "exit": TIMEOUT, "lane": lease, "log": None}
            time.sleep(interval)
    except KeyboardInterrupt:
        note(f"interrupted; stopping lane {lane_id} on {lanes.get(lane_id)['host']}")
        # A second Ctrl-C while stopping shouldn't leave the lane running unseen.
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            lease = lanes.stop(cfg, lane_id)
        except (lanes.LaneError, subprocess.TimeoutExpired) as e:
            note(f"could not stop lane {lane_id}: {e}. Run `fleet stop {lane_id}`.")
            lease = lanes.get(lane_id)
        finally:
            signal.signal(signal.SIGINT, old)
        stream.pull(lease, final=True)
        return {"state": "interrupted", "exit": INTERRUPTED, "lane": lease, "log": _log_path(lease)}

    # The lane ended: print what's left. If the worker is gone, fall back to the copy saved locally.
    if not stream.pull(lease, final=True) and sink:
        local = local_log_path(lane_id)
        if local.exists():
            raw = local.read_bytes()
            if len(raw) > stream.offset:
                sink(raw[stream.offset:].decode(errors="replace"))
    state = lease["state"]
    if state == "collected":  # someone collected it between polls
        state = lease.get("outcome", "done")
    code = {"stopped": STOPPED, "lost": LOST}.get(state, job_rc(lease) if state in ("done", "failed") else 1)
    return {"state": state, "exit": code, "lane": lease, "log": _log_path(lease)}


def _log_path(lease: dict) -> str | None:
    p = lease.get("log") or str(local_log_path(lease["id"]))
    return p if Path(p).exists() else None


def run_local(job: dict, out=sys.stdout) -> int:
    """Run a job's command here, in its repo, the way a lane would (login shell, repo root)."""
    repo, _ = lanes.repo_info(job.get("repo"))
    env = {**os.environ, "FLEET_LOCAL": "1", "FLEET_WORKTREE": repo}
    if job.get("brief"):
        env["FLEET_BRIEF"] = job["brief"]
    sh = "/bin/zsh" if os.path.exists("/bin/zsh") else "/bin/bash"
    proc = subprocess.Popen([sh, "-lc", f"cd {shlex.quote(repo)} && {job['command']}"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for line in iter(proc.stdout.readline, b""):
            out.write(line.decode(errors="replace"))
            out.flush()
        return proc.wait()
    except KeyboardInterrupt:
        proc.wait()  # the child got the same Ctrl-C from the terminal
        return INTERRUPTED
