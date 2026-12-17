"""Fair sharing of the fleet between `fleet test` runs started at the same time.

Each run keeps a record of itself under <state>/test-runs/active/. A run's share of what the
workers have free is worked out from those records, max-min: a run that wants less than an equal
split keeps what it wants and the rest is split equally. Runs on this Mac alone never count.
"""

from __future__ import annotations

import json
import math
import os
import time

from . import config, lanes
from .place import Needs, _reject

COUNTED = ("waiting", "placing")  # a record in any other state ("local") takes nothing from the fleet


def _dir():
    return config.TEST_RUNS / "active"


def _write(run_id: str, data: dict) -> None:
    _dir().mkdir(parents=True, exist_ok=True)
    p = _dir() / f"{run_id}.json"
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data) + "\n")
    tmp.replace(p)


def write(run_id: str, state: str, locked: bool = False, **fields) -> None:
    """Create or update this run's record; `locked` when the caller already holds lanes.lock()."""
    def go() -> None:
        try:
            old = json.loads((_dir() / f"{run_id}.json").read_text())
        except (OSError, ValueError):
            old = {}
        _write(run_id, {**old, **fields, "run": run_id, "pid": os.getpid(), "state": state,
                        "ts": old.get("ts") or time.time()})

    if locked:
        go()
    else:
        with lanes.lock():
            go()


def remove(run_id: str) -> None:
    (_dir() / f"{run_id}.json").unlink(missing_ok=True)


def records() -> list[dict]:
    """Every live run's record, newest per process; records of dead processes are removed. Call under lanes.lock()."""
    by_pid: dict[int, dict] = {}
    try:
        files = sorted(_dir().glob("*.json"))
    except OSError:
        return []
    for f in files:
        try:
            r = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(r, dict) or not lanes._pid_alive(r.get("pid")):
            f.unlink(missing_ok=True)
            continue
        old = by_pid.get(r["pid"])
        if old is None or r.get("ts", 0) >= old.get("ts", 0):
            by_pid[r["pid"]] = r
    return list(by_pid.values())


def max_min(wants: dict[str, float], pool: float) -> dict[str, float]:
    """Each run gets what it wants or an equal split of what is left, whichever is less."""
    shares: dict[str, float] = {}
    left = float(pool)
    order = sorted(wants, key=lambda k: (wants[k], k))
    for i, k in enumerate(order):
        shares[k] = min(wants[k], left / (len(order) - i))
        left -= shares[k]
    return shares


def pool_slots(views: list[dict], needs: Needs, pending: dict[str, int], cpu_used: dict[str, int],
               held: dict[str, tuple[int, int]]) -> int:
    """Shards of this size placement would put on the workers if what counted runs hold (`held`: host ->
    (threads, lanes)) were free: asked of placement's own check, one more shard at a time, so a worker it
    refuses (short of memory, of threads, a misfit) adds nothing."""
    total = 0
    for v in views:
        ht, hl = held.get(v["name"], (0, 0))
        p, c = pending.get(v["name"], 0) - hl, cpu_used.get(v["name"], 0) - ht
        n = 0
        while n <= v.get("lanes_capacity", 0) + hl and _reject(v, needs, p + n, c + n * needs.cpus) is None:
            n += 1
        total += n
    return total


def held_by_run(runs: set[str]) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for lease in lanes.all_leases():
        if lease["state"] in lanes.ACTIVE and (lease.get("test") or {}).get("run") in runs:
            t, n = out.get(lease["host"], (0, 0))
            out[lease["host"]] = (t + lanes.lease_cpus(lease), n + 1)
    return out


def share_shards(recs: list[dict], me: str, pool: int) -> int:
    """My share of the pool in shards: max-min over the counted runs, at least 1. A run that has not
    planned yet counts as wanting an equal split."""
    counted = [r for r in recs if r.get("state") in COUNTED or r.get("run") == me]
    equal = pool / max(1, len(counted))
    wants = {r["run"]: float(r["shards"]) if r.get("shards") else equal for r in counted}
    wants.setdefault(me, equal)
    return max(1, math.floor(max_min(wants, pool)[me] + 1e-9))
