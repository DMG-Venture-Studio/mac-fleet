"""Local logs on the driver, so `fleet doctor` can explain what happened without asking the workers.

state/logs/
  fleet.jsonl      one line per CLI command: argv, exit code, duration, error
  probe.jsonl      every probe, trimmed to the fields doctor trends on
  up-<ts>.log      full pyinfra output of each `fleet up`
  lanes/<id>.log   each lane's output, pulled when the lane ends
  workers/<name>.txt   latest worker snapshot from `fleet doctor --collect`
  notify.log, watch.log, cmux.log
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from . import config

MAX_BYTES = 5 * 1024 * 1024


def _append(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > MAX_BYTES:
        lines = path.read_text().splitlines()
        path.write_text("\n".join(lines[len(lines) // 2:]) + "\n")  # keep the newer half
    with path.open("a") as f:
        f.write(json.dumps(obj, default=str) + "\n")


def command(argv: list[str], rc: int, secs: float, error: str | None = None) -> None:
    _append(config.CMD_LOG, {"ts": int(time.time()), "argv": argv, "rc": rc, "secs": round(secs, 2), "error": error})


def probe(views: list[dict], driver: dict | None = None, queue: dict | None = None) -> None:
    """One row per probe. `driver` is the main Mac; `queue` counts approved work waiting, per repo."""
    keep = ("name", "reachable", "error", "lanes_running", "lanes_capacity", "mem_free_pct", "load1",
            "cpu_speed_limit", "on_ac", "docker", "disk_free_gb")
    row = {
        "ts": int(time.time()),
        "hosts": [{**{k: v.get(k) for k in keep}, "link": (v.get("link") or {}).get("class")} for v in views],
    }
    if driver:
        row["driver"] = {k: driver.get(k) for k in ("load_ratio", "mem_free_pct", "sessions_by_repo")}
    if queue is not None:
        row["queue"] = queue
    _append(config.PROBE_HISTORY, row)


def placement(record: dict) -> None:
    _append(config.PLACEMENTS, {"ts": int(time.time()), **record})


def read_jsonl(path: Path, since: float = 0) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        ts = row.get("ts")
        if isinstance(ts, (int, float)) and ts < since:
            continue
        out.append(row)
    return out


def lane_log_path(lane_id: str) -> Path:
    return config.LANE_LOGS / f"{lane_id}.log"


def write_lane_log_temp(lane_id: str, data: bytes | str) -> Path:
    """The whole log in a temp file beside the saved copy; the caller renames it into place or deletes it."""
    config.LANE_LOGS.mkdir(parents=True, exist_ok=True)
    p = lane_log_path(lane_id)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # threads pull one log too
    tmp.write_bytes(data.encode() if isinstance(data, str) else data)
    return tmp


def save_lane_log(lane_id: str, data: bytes | str) -> Path:
    p = lane_log_path(lane_id)
    write_lane_log_temp(lane_id, data).replace(p)  # a reader never sees half a log
    return p


def up_log_path() -> Path:
    config.LOGS.mkdir(parents=True, exist_ok=True)
    return config.LOGS / f"up-{time.strftime('%Y%m%d-%H%M%S')}.log"
