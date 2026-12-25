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

COUNTED = ("waiting", "placing")  # a record in any other state ("local", "placed") takes nothing from the fleet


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
    updating = lanes.updating_hosts()
    for v in views:
        ht, hl = held.get(v["name"], (0, 0))
        p, c = pending.get(v["name"], 0) - hl, cpu_used.get(v["name"], 0) - ht
        n = 0
        while n <= v.get("lanes_capacity", 0) + hl and _reject(v, needs, p + n, c + n * needs.cpus, updating) is None:
            n += 1
        total += n
    return total


def held_by_run(runs: set[str]) -> tuple[dict[str, tuple[int, int]], dict[str, int]]:
    """What these runs hold: per host (threads, lanes), and per run its shard lanes (collection lanes not)."""
    by_host: dict[str, tuple[int, int]] = {}
    shards: dict[str, int] = {}
    for lease in lanes.all_leases():
        test = lease.get("test") or {}
        if lease["state"] in lanes.ACTIVE and test.get("run") in runs:
            t, n = by_host.get(lease["host"], (0, 0))
            by_host[lease["host"]] = (t + lanes.lease_cpus(lease), n + 1)
            if not test.get("collect"):
                shards[test["run"]] = shards.get(test["run"], 0) + 1
    return by_host, shards


def share_shards(recs: list[dict], me: str, pool: int, holding: dict[str, int] | None = None) -> int:
    """My share of the pool in lanes: max-min over the counted runs still to place, at least 1. A run
    wants its planned lanes, its serial shard's included, or an equal split before it has planned. A run
    holding shard lanes has placed (all at once, under the lock, and never again): it keeps what it holds,
    off the top."""
    holding = holding or {}
    counted = [r for r in recs if r.get("state") in COUNTED or r.get("run") == me]
    placed = [r for r in counted if r["run"] != me and holding.get(r["run"])]
    pool = max(0, pool - sum(holding[r["run"]] for r in placed))
    counted = [r for r in counted if r not in placed]
    equal = pool / max(1, len(counted))
    wants = {r["run"]: float(r.get("lanes") or r["shards"]) if r.get("shards") else equal for r in counted}
    wants.setdefault(me, equal)
    return max(1, math.floor(max_min(wants, pool)[me] + 1e-9))


def share_now(me: str, views: list[dict], needs: Needs, since_ts: float, pending: dict[str, int] | None = None) -> int:
    """This run's share in lanes for shards of this size, from every live record and lease; `pending` as placement
    counts it (default lanes.pending_by_host). Call under lanes.lock()."""
    recs = records()
    counted = {r["run"] for r in recs if r.get("state") in COUNTED} | {me}
    held, holding = held_by_run(counted)
    pending = lanes.pending_by_host(since_ts, views) if pending is None else pending
    pool = pool_slots(views, needs, pending, lanes.cpus_by_host(), held)
    return share_shards(recs, me, pool, holding)


def newcomer_share(recs: list[dict], pool: int, holding: dict[str, int] | None = None) -> tuple[int, int]:
    """(share, runs) for a caller that wants everything: max-min over the counted runs plus it, at most
    `pool`, 0 when nothing is free. Runs that already placed keep what they hold, off the top."""
    holding = holding or {}
    counted = [r for r in recs if r.get("state") in COUNTED]
    placed = [r for r in counted if holding.get(r["run"])]
    pool = max(0, pool - sum(holding[r["run"]] for r in placed))
    waiting = [r for r in counted if r not in placed]
    if pool < 1:
        return 0, len(counted)
    wants = {r["run"]: float(r.get("lanes") or r.get("shards") or pool) for r in waiting}
    wants["\0new"] = float(pool)
    return min(pool, max(1, math.floor(max_min(wants, pool)["\0new"] + 1e-9))), len(counted)
