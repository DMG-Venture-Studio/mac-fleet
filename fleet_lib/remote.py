"""How the driver talks to workers: SSH by default.

FLEET_TRANSPORT=local runs everything on this machine with HOME pointed at
$FLEET_FAKE_HOME/<host>. Tests use it to drive the real lane runner without SSH.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config


# The lane runner's steps that must end once begun: each gets a session of its own, so a Ctrl-C or a closed
# terminal, which signals every process of the command, does not cut the call off halfway.
_TO_THE_END = {"start", "stop", "clean"}


def _local() -> bool:
    return os.environ.get("FLEET_TRANSPORT") == "local"


def fake_home(host: str) -> Path:
    p = Path(os.environ["FLEET_FAKE_HOME"]) / host
    p.mkdir(parents=True, exist_ok=True)
    return p


def run(host: str, argv: list[str], stdin: bytes | None = None, timeout: float = 30) -> subprocess.CompletedProcess:
    """Run argv on the host. argv[0] may be a path relative to the worker's home."""
    apart = argv[0] == config.LANE_BIN and argv[1:2] != [] and argv[1] in _TO_THE_END
    if _local():
        home = fake_home(host)
        exe = str(home / argv[0]) if not argv[0].startswith("/") else argv[0]
        return subprocess.run(
            [exe, *argv[1:]], input=stdin, capture_output=True, timeout=timeout, start_new_session=apart,
            cwd=home, env={**os.environ, "HOME": str(home)},
        )
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", host, shlex.join(argv)],
        input=stdin, capture_output=True, timeout=timeout, start_new_session=apart,
    )


def run_script(host: str, script: str, timeout: float = 20, connect_timeout: int = 6) -> subprocess.CompletedProcess:
    """Pipe a POSIX sh script to the host. No quoting games."""
    if _local():
        home = fake_home(host)
        return subprocess.run(
            ["sh", "-s"], input=script.encode(), capture_output=True, timeout=timeout,
            cwd=home, env={**os.environ, "HOME": str(home)},
        )
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={connect_timeout}", host, "sh -s"],
        input=script.encode(), capture_output=True, timeout=timeout,
    )


def interactive(host: str, argv: list[str]) -> int:
    """Hand the terminal to a command on the host (attach, logs)."""
    if _local():
        home = fake_home(host)
        return subprocess.call([str(home / argv[0]), *argv[1:]], cwd=home, env={**os.environ, "HOME": str(home)})
    return subprocess.call(["ssh", "-t", host, shlex.join(argv)])


def repo_url(host: str, repo: str) -> str:
    if _local():
        return str(fake_home(host) / ".fleet" / "repos" / f"{repo}.git")
    return f"ssh://{host}/~/.fleet/repos/{repo}.git"


def parallel(fn, items, workers: int = 8):
    items = list(items)
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(workers, len(items))) as ex:
        return list(ex.map(fn, items))
