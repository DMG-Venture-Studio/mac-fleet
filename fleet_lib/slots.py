"""Warm slots: where on a worker a lane runs, and what survives between lanes.

A slot is a git worktree of the worker's bare repo at ~/.fleet/slots/<repo>/<n> that outlives
the lane. The runner (worker/lane) takes a free one, resets it to the handed-off commit with
`git checkout -f --detach` and `git clean -ffdx`, leaving the keep list alone, and runs the
command there. So a second job on the same repo finds .venv, node_modules or target/ where the
first left them and skips its setup, and tools that key Docker Compose project names or port
blocks off the checkout path see the same path every time.

The driver decides how many slots and what to keep; it sends both in the payload's lane.conf.
A runner that predates slots ignores lane.conf and uses a fresh worktree, as before.
"""

from __future__ import annotations

import json

from . import config

# Build and tool caches a slot keeps by default. Patterns follow .gitignore rules (no slash: any depth).
DEFAULT_KEEP = [".venv", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache", "target"]
DEFAULT_CAPACITY = 4  # slots when the worker's lane capacity isn't known yet (no `fleet up` record)
MAX_EXPLICIT = 64


class SlotError(ValueError):
    pass


def _capacity(host: str) -> int:
    p = config.HOSTS / f"{host}.json"
    try:
        return int(((json.loads(p.read_text()).get("profile")) or {}).get("lanes", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def keep_list(cfg: config.Config, repo: str) -> list[str]:
    """The default keep list plus [repos.<repo>] keep. The repo's own .fleet/keep is read on the worker."""
    extra = (cfg.repos.get(repo) or {}).get("keep") or []
    if not isinstance(extra, list) or not all(isinstance(k, str) and k.strip() and "\n" not in k for k in extra):
        raise SlotError(f"[repos.{repo}] keep must be a list of paths or .gitignore patterns, e.g. [\"data/cache\"]")
    return list(dict.fromkeys(DEFAULT_KEEP + [k.strip() for k in extra]))


def count(cfg: config.Config, repo: str, host: str) -> int:
    """Slots for `repo` on `host`: 0 (fresh worktrees), [repos.<repo>] slots = N, or the host's lane capacity
    capped at [lanes] max_slots."""
    setting = (cfg.repos.get(repo) or {}).get("slots", cfg.slots)
    if setting is False or setting is None:
        return 0
    if setting is True:
        cap = _capacity(host) or DEFAULT_CAPACITY
        return max(0, min(cfg.max_slots, cap))
    if isinstance(setting, int) and 0 <= setting <= MAX_EXPLICIT:
        return setting
    raise SlotError(f"[repos.{repo}] slots must be true, false or a number of slots up to {MAX_EXPLICIT}, not {setting!r}")


def lane_conf(cfg: config.Config, repo: str, host: str, cpus: int) -> str:
    """The payload's lane.conf: key=value lines the runner reads (cpus, slots, one keep= per pattern)."""
    n = count(cfg, repo, host)
    lines = [f"cpus={int(cpus)}", f"slots={n}"]
    if n:
        lines += [f"keep={k}" for k in keep_list(cfg, repo)]
    return "\n".join(lines) + "\n"
