"""fleet migrate-home: move a checkout's state/ and fleet.toml into the per-user home.

Before the plugin carried the CLI, fleet kept its state (keys, lanes, logs, known machines,
the queue) in the checkout's state/ and read the checkout's fleet.toml. Now both live in a
per-user home (see config.py). This moves them, once:

- state/ is renamed into place when both sides are on one filesystem; otherwise it is copied
  to a temporary folder next to the target (modes and times kept, symlinks as symlinks),
  renamed into place, and only then removed from the checkout. Key files are moved as files;
  nothing here opens them.
- fleet.toml is copied, not moved: it is tracked in git, so the checkout keeps its copy.
  An existing per-user fleet.toml is never overwritten.
- ~/.ssh/config.d/fleet names the admin key by path; that path is rewritten to the new one.

It is idempotent: a second run finds nothing to move and says so. --dry-run only reports.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from . import config


class MigrateError(Exception):
    pass


def _ssh_dir() -> Path:
    return Path(os.environ.get("FLEET_SSH_DIR", Path.home() / ".ssh"))


def _same_device(src: Path, dst_parent: Path) -> bool:
    try:
        return os.stat(src).st_dev == os.stat(dst_parent).st_dev
    except OSError:
        return False


def _move_tree(src: Path, dst: Path) -> str:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if _same_device(src, dst.parent):
        os.rename(src, dst)
        return "renamed"
    partial = dst.with_name(dst.name + ".partial")
    if partial.exists():  # left by an interrupted earlier run; the checkout still has everything
        shutil.rmtree(partial)
    shutil.copytree(src, partial, symlinks=True, copy_function=shutil.copy2)
    os.rename(partial, dst)
    shutil.rmtree(src)
    return "copied"


def _watcher_alive(pid_file: Path) -> bool:
    try:
        os.kill(int(pid_file.read_text()), 0)
        return True
    except (OSError, ValueError):
        return False


def plan(root: Path | None = None) -> dict:
    """What migrate() would do, without doing it."""
    root = root or config.ROOT
    dst = config.user_home()
    src_state, src_cfg = root / "state", root / "fleet.toml"
    if dst.state.resolve() == src_state.resolve():
        raise MigrateError(f"the per-user home is this checkout ({dst.state.parent}); unset FLEET_HOME "
                           "or point it somewhere else first")
    steps: list[dict] = []
    if not src_state.is_dir():
        steps.append({"what": "state", "action": "none", "why": f"no {src_state}; nothing to move",
                      "to": str(dst.state)})
    elif dst.state.exists() and any(dst.state.iterdir()):
        raise MigrateError(f"both {src_state} and {dst.state} have state. fleet won't merge them; "
                           f"keep one (move the other aside) and run this again")
    else:
        files = sum(1 for p in src_state.rglob("*") if p.is_file() or p.is_symlink())
        steps.append({"what": "state", "action": "move", "from": str(src_state), "to": str(dst.state), "files": files})
    if not src_cfg.exists():
        steps.append({"what": "fleet.toml", "action": "none", "why": f"no {src_cfg}", "to": str(dst.config)})
    elif not dst.config.exists():
        steps.append({"what": "fleet.toml", "action": "copy", "from": str(src_cfg), "to": str(dst.config)})
    elif dst.config.read_bytes() == src_cfg.read_bytes():
        steps.append({"what": "fleet.toml", "action": "none", "why": "already there, same content", "to": str(dst.config)})
    else:
        steps.append({"what": "fleet.toml", "action": "none", "to": str(dst.config),
                      "why": f"{dst.config} exists and differs; kept it. Compare: diff {src_cfg} {dst.config}"})
    ssh_cfg = _ssh_dir() / "config.d" / "fleet"
    old_key = str(src_state / "keys" / "admin")
    if ssh_cfg.exists() and f"IdentityFile {old_key}\n" in ssh_cfg.read_text():
        steps.append({"what": "ssh config", "action": "rewrite", "file": str(ssh_cfg), "from": old_key,
                      "to": str(dst.state / "keys" / "admin")})
    return {"root": str(root), "home": {"config": str(dst.config), "state": str(dst.state), "via": dst.mode},
            "steps": steps, "changes": any(s["action"] != "none" for s in steps)}


def migrate(root: Path | None = None, dry_run: bool = False) -> dict:
    root = root or config.ROOT
    report = plan(root)
    report["dry_run"] = dry_run
    if dry_run or not report["changes"]:
        return report
    if _watcher_alive(root / "state" / "watch.pid"):
        raise MigrateError("a `fleet watch` is running against the checkout's state (lanes are active). "
                           "Wait for them to finish, or stop it, then run this again")
    for s in report["steps"]:
        if s["action"] == "move":
            s["how"] = _move_tree(Path(s["from"]), Path(s["to"]))
        elif s["action"] == "copy":
            dst = Path(s["to"])
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s["from"], dst)
        elif s["action"] == "rewrite":
            f = Path(s["file"])
            mode = f.stat().st_mode & 0o777
            f.write_text(f.read_text().replace(f"IdentityFile {s['from']}\n", f"IdentityFile {s['to']}\n"))
            f.chmod(mode)
        s["done"] = s["action"] != "none"
    return report
