"""Detached jobs the tests start on this Mac never outlive the suite.

Each job that waits on a file uses hold(), so it ends by itself: when the file appears, when the
file's folder is gone, or after HOLD_LIMIT_S, even if pytest was killed before any cleanup ran.
reap() is the backstop at the suite's end; process listing is blocked in some sandboxes, and it says so."""

import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

HOLD_LIMIT_S = 300
REAP_LIMIT_S = 10


def hold(go: Path, step: float = 0.01) -> str:
    """A shell line that waits for `go` to exist, at most HOLD_LIMIT_S, then goes on."""
    f, d = shlex.quote(str(go)), shlex.quote(str(go.parent))
    return (f"_end=$(($(date +%s)+{HOLD_LIMIT_S})); while [ ! -e {f} ] && [ -d {d} ] && [ $(date +%s) -lt $_end ]; "
            f"do sleep {step}; done; ")


def detached_root() -> str:
    return os.path.join(os.environ["FLEET_STATE"], "detached") + os.sep


def running() -> list[str] | None:
    """Command lines of this process's detached jobs still running (the wrapper and its shell both name
    the job's folder, under this process's own throwaway FLEET_STATE); None when processes can't be listed."""
    r = subprocess.run(["pgrep", "-fl", re.escape(detached_root())], capture_output=True, text=True)
    if r.returncode not in (0, 1) or "annot" in r.stderr:
        return None
    return [line for line in r.stdout.splitlines() if line.strip()]


def reap() -> None:
    """Kill and list again until nothing is left: a wrapper can start its shell after pkill made its list."""
    end = time.time() + REAP_LIMIT_S
    while True:
        r = subprocess.run(["pkill", "-KILL", "-f", re.escape(detached_root())], capture_output=True, text=True)
        if r.returncode not in (0, 1) or r.stderr.strip():
            print(f"reap: could not stop this run's detached jobs ({r.stderr.strip() or r.returncode}); "
                  "each ends by itself within its hold limit", file=sys.stderr)
            return
        left = running()
        if not left:  # nothing, or (None) processes can't be listed: pkill has had its go
            return
        if time.time() >= end:
            print(f"reap: still running after {REAP_LIMIT_S} s: {left}", file=sys.stderr)
            return
        time.sleep(0.05)
