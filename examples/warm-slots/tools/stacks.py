#!/usr/bin/env python3
"""One Docker Compose stack per checkout, named and ported from the checkout's path.

The pattern Prove Land's tools/stacks.py uses: hash the checkout path into a compose project name
and a block of host ports, so two checkouts (two git worktrees, two fleet lanes) never collide.
On a fleet worker the checkout is a warm slot, ~/.fleet/slots/<repo>/<n>, whose path is the
same from one lane to the next: the same project name and ports every time, so the stack the
previous lane left running is reused instead of a new one being started (and leaked).

    python3 tools/stacks.py up      # docker compose up -d --wait (a no-op when it is already up)
    python3 tools/stacks.py down    # docker compose down -v
    python3 tools/stacks.py env     # the variables, for `eval "$(python3 tools/stacks.py env)"`
"""

from __future__ import annotations

import hashlib
import os
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = "app"  # your repo's name: compose project names are app-<hash of the checkout path>
PORT_BASE, PORT_BLOCKS, BLOCK = 20000, 400, 10  # ports 20000-23999, ten per checkout


def identity(root: Path = ROOT) -> dict[str, str]:
    digest = hashlib.sha256(str(root).encode()).hexdigest()
    base = PORT_BASE + int(digest[:8], 16) % PORT_BLOCKS * BLOCK
    return {
        "COMPOSE_PROJECT_NAME": f"{APP}-{digest[:10]}",
        "DB_PORT": str(base),
        "API_PORT": str(base + 1),
    }


def compose(*args: str) -> int:
    env = {**os.environ, **identity()}
    return subprocess.call(["docker", "compose", *args], cwd=ROOT, env=env)


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "env"
    if cmd == "up":
        return compose("up", "-d", "--wait")
    if cmd == "down":
        return compose("down", "-v", "--remove-orphans")
    if cmd == "env":
        print("\n".join(f"export {k}={shlex.quote(v)}" for k, v in identity().items()))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
