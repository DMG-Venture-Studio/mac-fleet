"""fleet drain: the orchestrator. Starts approved queue items as lanes, fairly across repos.

Machinery, not judgment: which work is worth doing is decided when it's proposed and
approved. Drain only decides order and placement, and logs one line per decision.

Order: the repo with the fewest running lanes per unit of priority goes next, then
higher priority, then oldest. A repo at its max_lanes waits. A job whose `touches`
overlap a running lane in the same repo waits. Drain probes once, then places each
job against that probe plus the lanes it has just started.
"""

from __future__ import annotations

from . import config, lanes, logs, probe, queue
from .place import Needs, place


def _prefix(glob: str) -> str:
    """Path up to the first wildcard: 'src/export/**' -> 'src/export/'."""
    cut = min((i for i, ch in enumerate(glob) if ch in "*?["), default=len(glob))
    return glob[:cut]


def overlaps(a: list[str], b: list[str]) -> list[str]:
    """Pairs of paths that could touch the same files. Empty lists never overlap (unknown scope)."""
    hits = []
    for x in a:
        for y in b:
            px, py = _prefix(x), _prefix(y)
            if px.startswith(py) or py.startswith(px):
                hits.append(f"{x} ~ {y}")
    return hits


def running_by_repo(leases: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in leases:
        if x["state"] in lanes.ACTIVE:
            out[x["repo_name"]] = out.get(x["repo_name"], 0) + 1
    return out


def pick_next(cfg: config.Config, approved: list[dict], leases: list[dict], skip: set[str]) -> tuple[dict | None, dict[str, str]]:
    """The next proposal to start, and why the others are held back."""
    running = running_by_repo(leases)
    held: dict[str, str] = {}
    ready = []
    for p in approved:
        if p["id"] in skip:
            continue
        repo = p["repo_name"]
        cap = cfg.repos.get(repo, {}).get("max_lanes")
        if cap is not None and running.get(repo, 0) >= int(cap):
            held[p["id"]] = f"{repo} is at max_lanes ({cap})"
            continue
        touches = p["job"].get("touches") or []
        clash = next(((x["id"], h) for x in leases if x["state"] in lanes.ACTIVE and x["repo_name"] == repo
                      for h in overlaps(touches, x.get("touches") or [])), None)
        if clash:
            held[p["id"]] = f"overlaps lane {clash[0]} ({clash[1]})"
            continue
        ready.append(p)
    if not ready:
        return None, held
    ready.sort(key=lambda p: (running.get(p["repo_name"], 0) / max(1, p["priority"]), -p["priority"], p["approved_ts"] or p["created_ts"]))
    return ready[0], held


def drain(cfg: config.Config, dry: bool = False, limit: int | None = None, views: list[dict] | None = None) -> dict:
    approved = queue.all_proposals(("approved",))
    report = {"dispatched": [], "held": {}, "skipped": {}, "dry": dry}
    if not approved:
        report["stopped"] = "queue empty"
        return report
    views = views if views is not None else probe.probe_all(cfg)
    import json as _json
    probe_ts = _json.loads(config.PROBE.read_text())["ts"] if config.PROBE.exists() else 0
    leases = lanes.all_leases()
    skip: set[str] = set()
    extra_pending: dict[str, int] = {}  # dry-run bookkeeping
    while limit is None or len(report["dispatched"]) < limit:
        p, held = pick_next(cfg, approved, leases, skip)
        report["held"].update(held)
        if p is None:
            report["stopped"] = "nothing else can start" if report["dispatched"] else "nothing can start"
            break
        skip.add(p["id"])
        job = dict(p["job"], proposal_id=p["id"])
        try:
            needs = Needs.from_dict(job.get("needs"))
        except ValueError as e:
            report["skipped"][p["id"]] = f"bad needs: {e}"
            queue.note(p, f"bad needs: {e}")
            continue
        needs.repo = needs.repo or p["repo_name"]
        needs.uses_claude = lanes.uses_claude(job)
        lid = job.get("id") or lanes.new_id()
        refused = None
        with lanes.lock():
            pending = lanes.pending_by_host(probe_ts, views)
            for h, n in extra_pending.items():
                pending[h] = pending.get(h, 0) + n
            cpu_used = lanes.cpus_by_host()
            for lz in leases:  # dry-run placements this pass, which aren't lease files
                if lz["id"].startswith("(dry)"):
                    cpu_used[lz["host"]] = cpu_used.get(lz["host"], 0) + lanes.lease_cpus(lz)
            d = place(needs, views, pending, cfg.local_below_min, cpu_used, lanes.updating_hosts())
            if not dry and d.host not in (None, "local"):
                try:
                    lanes.reserve(job, d.host, d.reason, lid)
                except lanes.LaneError as e:
                    refused = str(e)
        logs.placement({"source": "drain", "proposal": p["id"], "repo": p["repo_name"], "title": job["title"],
                        "host": d.host, "reason": d.reason, "rejected": d.rejected})
        if d.host in (None, "local"):
            why = d.reason if d.host == "local" else "no host fits: " + "; ".join(f"{h}: {r}" for h, r in list(d.rejected.items())[:3])
            report["skipped"][p["id"]] = why
            if not dry:
                queue.note(p, why)
            continue
        if dry:
            report["dispatched"].append({"proposal": p["id"], "repo": p["repo_name"], "host": d.host, "reason": d.reason})
            extra_pending[d.host] = extra_pending.get(d.host, 0) + 1
            leases.append({"id": f"(dry){p['id']}", "state": "starting", "repo_name": p["repo_name"],
                           "touches": job.get("touches") or [], "host": d.host, "needs": job.get("needs") or {}})
            continue
        try:
            if refused:
                raise lanes.LaneError(refused)
            lease = lanes.dispatch(cfg, job, d.host, d.reason, lid)
        except lanes.LaneError as e:
            lanes.release(lid)
            report["skipped"][p["id"]] = f"dispatch failed: {e}"
            queue.note(p, f"dispatch failed: {e}")
            continue
        queue.mark_dispatched(cfg, p, lease["id"], d.host)
        leases.append(lease)
        report["dispatched"].append({"proposal": p["id"], "lane": lease["id"], "repo": p["repo_name"], "host": d.host,
                                     "reason": d.reason})
    for pid, why in report["held"].items():
        logs.placement({"source": "drain", "proposal": pid, "held": why})
    if report["dispatched"] and not dry:
        lanes.ensure_watcher()
    return report
