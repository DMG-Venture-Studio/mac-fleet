"""fleet board: one machine-wide view across every repo.

This Mac's load and live agent sessions, every worker's capacity, every running lane,
and every queued proposal, rolled up per repo. Sessions in different repos read this
instead of guessing what the others are doing.
"""

from __future__ import annotations

import time

from . import config, engines, insights, lanes, local, probe, queue


def snapshot(cfg: config.Config, fresh: bool = False, with_insights: bool = True, reconcile: bool = True) -> dict:
    if reconcile:
        lanes.reconcile(cfg)
    views = None if fresh else probe.cached(cfg)
    if views is None:
        views = probe.probe_all(cfg)
    driver = local.probe_driver(cfg)
    leases = lanes.all_leases()
    now = time.time()
    active = [x for x in leases if x["state"] in lanes.ACTIVE]
    recent = [x for x in leases if x["state"] not in lanes.ACTIVE and now - x["created_ts"] < 86400][-12:]
    props = queue.all_proposals(queue.OPEN)

    # Lanes started since the probe aren't in it yet; count them the way placement does.
    pending = lanes.pending_by_host(probe.cached_ts() or 0, views)
    workers = []
    for v in views:
        capacity, running = v.get("lanes_capacity", 0), v.get("lanes_running", 0) + pending.get(v["name"], 0)
        workers.append({
            "name": v["name"], "reachable": v.get("reachable", False), "error": v.get("error"),
            "lanes_running": running, "lanes_capacity": capacity, "free": max(0, capacity - running) if v.get("reachable") else 0,
            "mem_free_pct": v.get("mem_free_pct"), "load1": v.get("load1"), "cpus": v.get("cpus"),
            "on_ac": v.get("on_ac"), "cpu_speed_limit": v.get("cpu_speed_limit"), "docker": v.get("docker"),
            "link": (v.get("link") or {}).get("class"), "arch": v.get("arch"),
        })

    repos: dict[str, dict] = {}

    def repo(name: str) -> dict:
        if name not in repos:
            rc = cfg.repos.get(name, {})
            repos[name] = {"repo": name, "sessions_here": 0, "lanes_running": 0, "approved": 0, "proposed": 0,
                           "max_lanes": rc.get("max_lanes"), "priority": rc.get("priority", 1)}
        return repos[name]

    for name, n in driver["sessions_by_repo"].items():
        if name != "(no repo)":
            repo(name)["sessions_here"] = n
    for x in active:
        repo(x["repo_name"])["lanes_running"] += 1
    for p in props:
        repo(p["repo_name"])[p["state"]] += 1

    total_cap = sum(w["lanes_capacity"] for w in workers if w["reachable"])
    total_run = sum(w["lanes_running"] for w in workers if w["reachable"])
    return {
        "ts": int(now),
        "probe_ts": probe.cached_ts(),
        "driver": driver,
        "workers": workers,
        "lanes": active,
        "recent": recent,
        "queue": props,
        "repos": sorted(repos.values(), key=lambda r: (-(r["lanes_running"] + r["sessions_here"] + r["approved"]), r["repo"])),
        "totals": {"capacity": total_cap, "running": total_run, "free": max(0, total_cap - total_run),
                   "approved": sum(p["state"] == "approved" for p in props),
                   "proposed": sum(p["state"] == "proposed" for p in props),
                   "sessions_here": sum(n for r, n in driver["sessions_by_repo"].items() if r != "(no repo)")},
        "engines": [
            {"host": e["host"], "phase": e.get("phase"),
             "waiting_handoff": [v.get("repo") or k for k, v in e.get("stacks", {}).items() if v["status"] == "pending"],
             "waiting_resume": [v.get("repo") or k for k, v in e.get("stacks", {}).items()
                                if e.get("phase") in ("migrated", "retired") and v["status"] != "resumed" and v.get("was_running")]}
            for e in engines.all_states() if e.get("phase") != "retired"
        ],
        "auto_drain": cfg.auto_drain,
        "watcher": lanes.watcher_alive(),
        "insights": insights.analyze(cfg, 24)[:5] if with_insights else [],
    }
