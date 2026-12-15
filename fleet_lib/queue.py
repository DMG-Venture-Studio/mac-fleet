"""The shared queue: work proposed from any repo or session, waiting for approval and capacity.

One queue per driver, not per repo, so every session sees what every other session
has proposed. A proposal is durable state on disk; nothing waits in memory.

States: proposed -> approved -> dispatched (lane started), or rejected.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import time
from datetime import datetime
from pathlib import Path

from . import config, events, lanes

OPEN = ("proposed", "approved")


def _path(pid: str) -> Path:
    return config.QUEUE / f"{pid}.json"


def save(p: dict) -> None:
    config.QUEUE.mkdir(parents=True, exist_ok=True)
    p["updated"] = events.now_iso()
    tmp = _path(p["id"]).with_suffix(".tmp")
    tmp.write_text(json.dumps(p, indent=2) + "\n")
    tmp.replace(_path(p["id"]))


def get(pid: str) -> dict:
    if not _path(pid).exists():
        raise lanes.LaneError(f"no proposal {pid}")
    return json.loads(_path(pid).read_text())


def all_proposals(states: tuple[str, ...] | None = None) -> list[dict]:
    if not config.QUEUE.exists():
        return []
    ps = [json.loads(p.read_text()) for p in config.QUEUE.glob("*.json")]
    if states:
        ps = [p for p in ps if p["state"] in states]
    return sorted(ps, key=lambda p: p["created_ts"])


def _priority(cfg: config.Config, repo: str, explicit: int | None) -> int:
    if explicit is not None:
        return int(explicit)
    return int(cfg.repos.get(repo, {}).get("priority", 1))


def _event(cfg: config.Config, kind: str, p: dict, text: str) -> None:
    events.emit(cfg, f"queue.{kind}", {"id": p["id"], "host": None, "title": p["job"]["title"],
                                       "repo_name": p["repo_name"], "proposal": p}, text)


def propose(cfg: config.Config, job: dict, priority: int | None = None, proposed_by: str | None = None,
            source: str = "manual", approve: bool = False) -> tuple[dict, bool]:
    """Add a job to the queue. Returns (proposal, created). An identical open proposal is reused."""
    repo, name = lanes.repo_info(job.get("repo"))
    for p in all_proposals(OPEN):
        if (p["repo_path"] == repo and p["job"]["command"] == job["command"]
                and p["job"].get("title") == (job.get("title") or job["command"][:60])):
            return p, False
    pid = f"p{datetime.now():%m%d}-{secrets.token_hex(2)}"
    now = time.time()
    stored = {k: v for k, v in job.items() if k != "brief"}
    stored["repo"] = repo
    stored.setdefault("title", job["command"][:60])
    if job.get("brief"):
        config.QUEUE.mkdir(parents=True, exist_ok=True)
        dest = config.QUEUE / f"{pid}.brief.md"
        shutil.copy(job["brief"], dest)
        stored["brief"] = str(dest)
    p = {
        "id": pid, "state": "proposed", "repo_path": repo, "repo_name": name, "job": stored,
        "priority": _priority(cfg, name, priority),
        "proposed_by": proposed_by or os.environ.get("FLEET_PROPOSER") or "manual",
        "source": source, "created": events.now_iso(), "created_ts": now,
        "approved_ts": None, "dispatched_ts": None, "lane_id": None, "note": "",
    }
    save(p)
    _event(cfg, "proposed", p, f"proposed {pid} in {name}: {stored['title']}")
    if approve:
        approve_ids(cfg, [pid])
        p = get(pid)
    return p, True


def approve_ids(cfg: config.Config, ids: list[str] | None = None, repo: str | None = None) -> list[dict]:
    """Approve the given proposals, or every proposed one (optionally in one repo)."""
    targets = [get(i) for i in ids] if ids else [p for p in all_proposals(("proposed",)) if not repo or p["repo_name"] == repo]
    done = []
    for p in targets:
        if p["state"] != "proposed":
            continue
        p["state"], p["approved_ts"] = "approved", time.time()
        save(p)
        _event(cfg, "approved", p, f"approved {p['id']} in {p['repo_name']}: {p['job']['title']}")
        done.append(p)
    return done


def reject(cfg: config.Config, pid: str, reason: str = "") -> dict:
    p = get(pid)
    if p["state"] not in OPEN:
        raise lanes.LaneError(f"{pid} is {p['state']}")
    p["state"], p["note"] = "rejected", reason
    save(p)
    _event(cfg, "rejected", p, f"rejected {pid}: {p['job']['title']}" + (f" ({reason})" if reason else ""))
    return p


def mark_dispatched(cfg: config.Config, p: dict, lane_id: str, host: str) -> None:
    p["state"], p["dispatched_ts"], p["lane_id"], p["note"] = "dispatched", time.time(), lane_id, f"→ {host}"
    save(p)
    _event(cfg, "dispatched", p, f"{p['id']} started as lane {lane_id} on {host}")


def note(p: dict, text: str) -> None:
    p["note"] = text
    save(p)


def waiting_by_repo() -> dict[str, int]:
    out: dict[str, int] = {}
    for p in all_proposals(("approved",)):
        out[p["repo_name"]] = out.get(p["repo_name"], 0) + 1
    return out


def job_from_candidate(c: dict, repo_root: str) -> dict:
    """Turn a `fleet audit` candidate into a job dict."""
    needs = {"ram_gb": c["ram_gb"], "tools": c["tools"], "docker": c["docker"]}
    if c.get("est_min") is not None:
        needs["est_min"] = c["est_min"]
    return {"title": c["title"], "command": c["command"], "repo": repo_root, "needs": needs,
            "touches": c.get("touches", [])}


def valid_touches(touches) -> list[str]:
    if not touches:
        return []
    if not isinstance(touches, list) or not all(isinstance(t, str) and t and not re.search(r"\.\./", t) for t in touches):
        raise ValueError("touches must be a list of repo-relative paths or globs")
    return touches
