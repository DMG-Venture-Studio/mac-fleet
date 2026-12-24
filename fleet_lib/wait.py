"""`fleet run --wait`: dispatch a job, follow its lane to the end, exit with the job's status.

A Makefile target can wrap it (`check-remote: ; fleet run --wait .fleet/check.toml`) and
behave like the local command: the lane's output streams to stdout and the exit code is
the job's own. Outcomes that aren't the job's own status get codes of their own, kept
out of the range jobs normally use (see EXIT below and the README).
"""

from __future__ import annotations

import codecs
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

# States whose exit code is the fleet's, not the command's. `fleet exec` and `run --wait` print
# `fleet: FLEET-ERROR <code> <state>: <why>` on stderr for these (a command can exit 124 itself).
FLEET_FAILURES = ("nothing_fits", "main_mac_busy", "stopped", "lost", "timeout", "dispatch_error")

EXIT = {
    "nothing_fits": NOTHING_FITS,
    "main_mac_busy": NOTHING_FITS,
    "stopped": STOPPED,
    "lost": LOST,
    "timeout": TIMEOUT,
    "dispatch_error": DISPATCH_ERROR,
    "interrupted": INTERRUPTED,
}

_CHUNK = 4_000_000  # most log bytes fetched per poll
FIRST_POLL = 0.3  # seconds before the first status check; each wait after grows 1.6x up to --interval
HEARTBEAT_S = 600.0  # a followed lane silent this long gets one line, -q or not, so a hung job is never silent


def minutes(seconds: float) -> str:
    m = int(seconds // 60)
    return f"{m // 60}h {m % 60}m" if m >= 60 else f"{m}m"


def heartbeat_line(lane_id: str, host: str, ran_s: float, silent_s: float) -> str:
    return (f"lane {lane_id} still running on {host} after {minutes(ran_s)}, no new output for {minutes(silent_s)}; "
            f"fleet logs {lane_id} · fleet stop {lane_id}")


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
    """Bytes of the lane's log on the worker past `offset`, or None if the worker or the lane can't be read."""
    d = f'"$HOME/.fleet/lanes/{lease["id"]}"'
    script = f'[ -d {d} ] || exit 96\nf={d}/log; [ -f "$f" ] || exit 0; tail -c +{offset + 1} "$f" | head -c {_CHUNK}\n'
    try:
        res = remote.run_script(lease["host"], script, timeout=30)
    except subprocess.TimeoutExpired:
        return None
    return res.stdout if res.returncode == 0 else None


_MARK = b"\x1efleet-log\x1e\n"


def _poll(lease: dict, offset: int | None) -> tuple[str | None, bytes | None]:
    """One SSH call per poll: the lane's status row, then its log past `offset` (skipped when None).

    Returns (status, log bytes); (None, None) when the worker can't be read. The bytes are None, never empty,
    when the worker has no such lane (another process cleaned it)."""
    lid = shlex.quote(lease["id"])
    script = f'"$HOME/{config.LANE_BIN}" status {lid} || exit 97\n'
    if offset is not None:
        script += (f'[ -d "$HOME/.fleet/lanes/"{lid} ] || exit 0\n'
                   f"printf '\\036fleet-log\\036\\n'\n"
                   f'f="$HOME/.fleet/lanes/"{lid}/log; [ -f "$f" ] || exit 0; tail -c +{offset + 1} "$f" | head -c {_CHUNK}\n')
    try:
        res = remote.run_script(lease["host"], script, timeout=30)
    except (subprocess.TimeoutExpired, OSError):
        return None, None
    if res.returncode != 0:
        return None, None
    out = res.stdout or b""
    if offset is None:
        return out.decode(errors="replace"), None
    status, mark, data = out.partition(_MARK)
    return status.decode(errors="replace"), (data if mark else None)


class _Stream:
    """Copies new lane output to `sink`, whole lines only, so a poll never splits a line or a character."""

    def __init__(self, sink):
        self.sink, self.offset, self.pending = sink, 0, b""

    def feed(self, data: bytes, final: bool = False) -> None:
        self.offset += len(data)
        self.pending += data
        cut = len(self.pending) if final else self.pending.rfind(b"\n") + 1
        if cut:
            self.sink(self.pending[:cut].decode(errors="replace"))
        self.pending = self.pending[cut:]

    def pull(self, lease: dict, final: bool = False) -> bool:
        if not self.sink:
            return True
        while True:
            data = _log_since(lease, self.offset)
            if data is None:
                return False
            self.feed(data, final)
            if len(data) < _CHUNK:
                return True


def _hand_over_rest(lease: dict, stream: _Stream, note) -> None:
    """The lane ended: give the sink the rest of its output, from the saved whole copy whenever there is one."""
    saved = None
    if lease["state"] not in lanes.ACTIVE and lease["state"] != "lost":
        try:
            saved = lanes.ensure_log(lease)
            if saved is None:
                note(f"could not fetch all the output of lane {lease['id']} from {lease['host']}")
        except lanes.LogGone as e:
            note(f"{e}; its output is gone")
    if not stream.sink:
        return
    if saved is None:
        if stream.pull(lease, final=True):
            return
        saved = lanes.saved_log(lease)  # the worker can't be read: whatever part was saved here
        if saved:
            lanes.say_if_part(lease, f"lane {lease['id']} can't be read on {lease['host']}")
    stream.feed(saved.read_bytes()[stream.offset:] if saved else b"", final=True)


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
    started = heard = beat = time.time()  # heard: the last new output; beat: the last heartbeat line
    try:
        # Poll quickly at first (short commands finish in a second or two), then back off to `interval`.
        delay = min(FIRST_POLL, interval)
        while True:
            lease = lanes.get(lane_id)
            if lease["state"] not in lanes.ACTIVE:
                break
            # Status and new output in one SSH call; only this lane is reconciled.
            status, data = _poll(lease, stream.offset if sink else None)
            lanes.reconcile_one(cfg, lane_id, status)
            now = time.time()
            if data:
                heard = now
                stream.feed(data)
                if len(data) >= _CHUNK:
                    stream.pull(lease)
            lease = lanes.get(lane_id)
            if lease["state"] not in lanes.ACTIVE:
                break
            if deadline and time.time() >= deadline:
                return {"state": "timeout", "exit": TIMEOUT, "lane": lease, "log": None}
            if now - max(heard, beat) >= HEARTBEAT_S:
                note(heartbeat_line(lane_id, lease["host"], now - started, now - heard))
                beat = now
            time.sleep(delay)
            delay = min(interval, delay * 1.6)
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
        _hand_over_rest(lease, stream, note)
        return {"state": "interrupted", "exit": INTERRUPTED, "lane": lease, "log": _log_path(lease)}

    _hand_over_rest(lease, stream, note)
    state = lease["state"]
    if state == "collected":  # someone collected it between polls
        state = lease.get("outcome", "done")
    code = {"stopped": STOPPED, "lost": LOST}.get(state, job_rc(lease) if state in ("done", "failed") else 1)
    return {"state": state, "exit": code, "lane": lease, "log": _log_path(lease)}


def _log_path(lease: dict) -> str | None:
    p = lease.get("log") or str(local_log_path(lease["id"]))
    return p if Path(p).exists() else None


# What a lane's login shell runs before the command (worker/lane does the same): ~/.local/bin ahead of
# MacPorts and Homebrew, and under zsh, sh rules (unquoted $var word-splits, a glob that matches
# nothing stays literal) so a command written for sh or bash means the same thing here.
SHELL_PRELUDE = ('if [ -d "$HOME/.local/bin" ]; then PATH="$HOME/.local/bin:$PATH"; export PATH; fi; '
                 'if [ -n "${ZSH_VERSION:-}" ]; then emulate sh; fi; ')


def login_shell() -> str:
    return "/bin/zsh" if os.path.exists("/bin/zsh") else "/bin/bash"


def run_local(job: dict, out=sys.stdout, cwd: str | None = None, command: str | None = None) -> int:
    """Run a job's command here the way a lane would (login shell, sh word-splitting, FLEET_* set).

    By default in the job's repo root with its `command`; `fleet exec` passes your directory and
    the command as you typed it."""
    repo, _ = lanes.repo_info(job.get("repo"))
    cpus = lanes.lease_cpus(job)
    env = {**os.environ, "FLEET_LOCAL": "1", "FLEET_WORKTREE": repo, "FLEET_CPUS": str(min(cpus, os.cpu_count() or cpus))}
    if job.get("brief"):
        env["FLEET_BRIEF"] = job["brief"]
    line = f"{SHELL_PRELUDE}cd {shlex.quote(cwd or repo)} && {command or job['command']}"
    proc = subprocess.Popen([login_shell(), "-lc", line], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    decode = codecs.getincrementaldecoder("utf-8")(errors="replace").decode
    try:
        while True:
            chunk = os.read(proc.stdout.fileno(), 65536)
            out.write(decode(chunk, final=not chunk))
            out.flush()
            if not chunk:
                break
        return proc.wait()
    except KeyboardInterrupt:
        proc.wait()  # the child got the same Ctrl-C from the terminal
        return INTERRUPTED
