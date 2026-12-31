"""`fleet gc`: find what lanes left behind on workers, and remove it only when asked.

Per worker, `lane gc-scan` lists lane directories, lane/<id> branches in the bare repos, and
Docker Compose projects whose working_dir label points into ~/.fleet/work or ~/.fleet/slots at
a directory that no longer exists (a removed worktree, a slot that was deleted). This module
decides what is safe to remove:

- compose: every such project. The runner checks again before removing it, and refuses any
  project with a container from outside ~/.fleet, so stacks you run yourself are never touched.
- lane: a lane directory (its worktree, or its hold on a slot) older than --days whose lease on
  this driver is collected or cleaned. A lane this driver has no lease for may belong to another
  driver: it is listed, never removed.
- branch: a lane/<id> branch (and its base ref) older than --days whose lease is collected or
  cleaned, once its lane directory is gone.

Dry run by default; --yes removes. Slots are not in it: the runner removes one by itself once no lane
has used it for a few days (`lane gc-slots`).
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime

from . import config, lanes, mesh, remote

DEFAULT_DAYS = 7


@dataclass
class Item:
    host: str
    kind: str  # compose | lane | branch
    target: str  # project name, lane id, or "<repo> <branch>"
    detail: str
    remove: bool  # safe to remove with --yes
    why: str = ""  # why it's kept, when remove is False
    result: str = ""  # after --yes: "removed" or the error

    def argv(self) -> list[list[str]]:
        if self.kind == "compose":
            return [[config.LANE_BIN, "gc-compose", self.target]]
        if self.kind == "lane":
            return []  # run() removes it with lanes.clean_on_worker
        repo, branch = self.target.split(" ", 1)
        return [[config.LANE_BIN, "gc-branch", repo, branch]]


def parse_scan(text: str) -> dict:
    out: dict = {"lanes": [], "branches": [], "compose": []}
    for line in text.splitlines():
        p = line.split("\t")
        if p[0] == "lane" and len(p) >= 8:
            out["lanes"].append({"id": p[1], "state": p[2], "created": p[3], "ended": p[4], "repo": p[5],
                                 "branch": p[6], "slot": p[7]})
        elif p[0] == "branch" and len(p) >= 3:
            out["branches"].append({"repo": p[1], "branch": p[2]})
        elif p[0] == "compose" and len(p) >= 3:
            out["compose"].append({"project": p[1], "working_dir": p[2]})
    return out


def _ts(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _finished_age_days(lease: dict, now: float) -> float | None:
    """Days since the lane was last touched here (collected, cleaned or ended), or None if unknown."""
    stamps: list[float] = []
    for keys in (("collected", "cleaned"), ("ended",), ("updated",)):
        stamps = [s for s in (_ts(lease.get(k)) for k in keys) if s]
        if stamps:
            break
    return (now - max(stamps)) / 86400 if stamps else None


def _lease_gate(lease: dict | None, days: float, now: float) -> str | None:
    """Why this lane's leftovers must stay, or None when they may go."""
    if lease is None:
        return "no lease on this driver (another driver's lane?)"
    if lease["state"] != "collected" and not lease.get("cleaned"):
        return f"lease is {lease['state']}, not collected or cleaned"
    age = _finished_age_days(lease, now)
    if age is None or age < days:
        return f"finished {age:.1f} day(s) ago, under {days:g}" if age is not None else "no end time on the lease"
    return None


def plan(host: str, scan: dict, leases: dict[str, dict], days: float = DEFAULT_DAYS, now: float | None = None) -> list[Item]:
    now = now or time.time()
    items: list[Item] = []
    for c in scan["compose"]:
        items.append(Item(host, "compose", c["project"], f"working_dir {c['working_dir']} is gone", True))
    for ln in scan["lanes"]:
        if ln["state"] in ("running", "starting"):
            continue  # never a live lane
        lease = leases.get(ln["id"])
        where = f"slot {ln['slot']} of {ln['repo']}" if ln["slot"] else f"worktree ~/.fleet/work/{ln['id']}"
        why = _lease_gate(lease, days, now)
        items.append(Item(host, "lane", ln["id"], f"{ln['state']} lane, {where}", why is None, why or ""))
    for b in scan["branches"]:
        lid = b["branch"][len("lane/"):] if b["branch"].startswith("lane/") else ""
        if not lid:
            continue
        # Same rule as its lane directory, which --yes removes first when it's still there.
        why = _lease_gate(leases.get(lid), days, now)
        items.append(Item(host, "branch", f"{b['repo']} {b['branch']}", f"branch {b['branch']} in {b['repo']}",
                          why is None, why or ""))
    return items


def scan_host(host: str, timeout: float = 30) -> dict | None:
    """The worker's `lane gc-scan`, or None if it can't be read (unreachable, or a runner older than gc)."""
    try:
        res = remote.run(host, [config.LANE_BIN, "gc-scan"], timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode != 0:
        return None
    return parse_scan(res.stdout.decode(errors="replace"))


def run(cfg: config.Config, hosts: list[str] | None = None, days: float = DEFAULT_DAYS, yes: bool = False,
        timeout: float = 30) -> dict:
    names = hosts or sorted(mesh.load_known())
    leases = {x["id"]: x for x in lanes.all_leases()}
    scans = dict(remote.parallel(lambda h: (h, scan_host(h, timeout)), names))
    report: dict = {"dry_run": not yes, "days": days, "unreadable": [h for h in names if scans.get(h) is None], "items": []}
    for host in names:
        scan = scans.get(host)
        if scan is None:
            continue
        items = plan(host, scan, leases, days)
        if yes:
            # Lanes before branches: a branch can only go once no worktree or slot has it checked out.
            for it in sorted((i for i in items if i.remove), key=lambda i: ("compose", "lane", "branch").index(i.kind)):
                errs = []
                if it.kind == "lane":  # a lane collected without --clean may never have had its output saved
                    try:
                        lanes.clean_on_worker(leases[it.target], timeout=120)
                    except (lanes.LaneError, subprocess.TimeoutExpired, OSError) as e:
                        errs.append(str(e))
                for argv in it.argv():
                    try:
                        res = remote.run(host, argv, timeout=120)
                    except (subprocess.TimeoutExpired, OSError) as e:
                        errs.append(str(e))
                        continue
                    if res.returncode != 0:
                        errs.append((res.stderr or res.stdout or b"").decode(errors="replace").strip() or f"exit {res.returncode}")
                it.result = "; ".join(errs) if errs else "removed"
                if it.kind == "lane" and not errs and it.target in leases:
                    with lanes.lock():
                        lease = lanes.get(it.target)
                        lease.setdefault("cleaned", lease.get("collected") or lease.get("updated"))
                        lanes.save(lease)
        report["items"] += [asdict(i) for i in items]
    return report


def render(r: dict) -> list[str]:
    items = r["items"]
    gone = [i for i in items if i["remove"]]
    kept = [i for i in items if not i["remove"]]
    head = "Dry run (nothing removed; --yes removes)" if r["dry_run"] else "Removed"
    lines = [f"{head}: {len(gone)} item(s) left behind by lanes; {len(kept)} kept (older than {r['days']:g} day(s) "
             "with a collected or cleaned lease is the rule for lanes and branches)"]
    for i in gone:
        state = "" if r["dry_run"] else f"  [{i['result']}]"
        lines.append(f"  {i['host']:<10} {i['kind']:<8} {i['target']}: {i['detail']}{state}")
    if kept:
        lines.append("Kept:")
        for i in kept[:20]:
            lines.append(f"  {i['host']:<10} {i['kind']:<8} {i['target']}: {i['why']}")
        if len(kept) > 20:
            lines.append(f"  ... and {len(kept) - 20} more (--json lists them all)")
    for h in r["unreadable"]:
        lines.append(f"  {h}: couldn't scan (unreachable, or its lane runner predates gc; run `fleet up --only {h}`)")
    return lines
