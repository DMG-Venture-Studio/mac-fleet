"""Lane events: appended to state/events.jsonl and piped to each notifier command.

The core knows nothing about cmux or any harness. A notifier is any executable that
reads one event as JSON on stdin. Schema (v1):

  {"v": 1, "type": "lane.dispatched|lane.starting|lane.running|lane.done|lane.failed|
                    lane.stopped|lane.lost|lane.collected",
   "ts": "2026-12-15T19:40:02Z", "host": "i9a", "text": "one human line",
   "lane": {...the lease record...}}
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from datetime import datetime, timezone

from . import config


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve(cmd: str) -> list[str]:
    argv = shlex.split(cmd)
    if argv and not os.path.isabs(argv[0]) and (config.ROOT / argv[0]).exists():
        argv[0] = str(config.ROOT / argv[0])
    return argv


def emit(cfg: config.Config, type_: str, lane: dict, text: str) -> dict:
    ev = {"v": 1, "type": type_, "ts": now_iso(), "host": lane.get("host"), "text": text, "lane": lane}
    config.EVENTS.parent.mkdir(parents=True, exist_ok=True)
    with config.EVENTS.open("a") as f:
        f.write(json.dumps(ev) + "\n")
    if os.environ.get("FLEET_NOTIFY") == "0":
        return ev
    env = {
        **os.environ,
        "FLEET_ROOT": str(config.ROOT),
        "FLEET_BIN": str(config.ROOT / "fleet"),
        "FLEET_STATE": str(config.STATE),
    }
    for cmd in cfg.notify:
        argv = _resolve(cmd)
        try:
            res = subprocess.run(argv, input=json.dumps(ev).encode(), capture_output=True, timeout=20, env=env)
            failed = res.returncode != 0
            detail = res.stderr.decode(errors="replace").strip()
        except (OSError, subprocess.TimeoutExpired) as e:
            failed, detail = True, str(e)
        if failed:
            config.LOGS.mkdir(parents=True, exist_ok=True)
            with config.NOTIFY_LOG.open("a") as f:
                f.write(f"{ev['ts']} {type_} {cmd}: {detail}\n")
    return ev


def tail(n: int = 20) -> list[dict]:
    if not config.EVENTS.exists():
        return []
    lines = config.EVENTS.read_text().splitlines()[-n:]
    return [json.loads(line) for line in lines if line.strip()]
