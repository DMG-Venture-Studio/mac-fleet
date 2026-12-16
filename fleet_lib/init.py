"""fleet init: check the driver, create the admin key, optionally put `fleet` on PATH, print next steps."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from . import config, discover, mesh, probe

REPO = "DMG-Venture-Studio/mac-fleet"
BOOTSTRAP_URL = f"https://raw.githubusercontent.com/{REPO}/main/bootstrap.sh"
CMUX_PATHS = ("/Applications/cmux.app/Contents/Resources/bin/cmux", "/Applications/cmux.app/Contents/MacOS/cmux-cli")


def _check(name: str, ok: bool, detail: str, required: bool, fix: str = "") -> dict:
    return {"name": name, "ok": ok, "detail": detail, "required": required, "fix": "" if ok else fix}


def checks() -> list[dict]:
    out = [_check("python", sys.version_info >= (3, 11), sys.version.split()[0], True, "uv installs a recent Python for you")]
    for tool, fix in (("git", "xcode-select --install"), ("ssh", "xcode-select --install"),
                      ("ssh-keygen", "xcode-select --install"),
                      ("uv", "sudo port install uv" if platform.machine() == "x86_64" else "brew install uv")):
        path = shutil.which(tool)
        out.append(_check(tool, bool(path), path or "not found", True, fix))
    ts = probe._tailscale()
    logged_in, detail = False, "not installed"
    if ts:
        try:
            st = discover.tailscale_status()
            logged_in = st.get("BackendState") == "Running"
            detail = f"{st.get('BackendState')} as {(st.get('Self') or {}).get('HostName', '?')}"
        except (subprocess.CalledProcessError, ValueError, SystemExit, OSError) as e:
            detail = f"installed, status failed: {e}"
    out.append(_check("tailscale", logged_in, detail, True, "Install Tailscale and log in"))
    cmux = shutil.which("cmux") or next((p for p in CMUX_PATHS if os.access(p, os.X_OK)), None)
    for name, path, fix in (("docker cli", shutil.which("docker"), "Install OrbStack (includes it) or brew install docker"),
                            ("cmux", cmux, "Optional: the cmux view of lanes"),
                            ("claude", shutil.which("claude"), "Optional: the Claude Code plugin")):
        out.append(_check(name, bool(path), path or "not found", False, fix))
    try:
        config.load()
        out.append(_check("fleet.toml", True, os.environ.get("FLEET_CONFIG") or str(config.CONFIG), True))
    except Exception as e:  # noqa: BLE001
        out.append(_check("fleet.toml", False, str(e), True, "Fix the TOML syntax"))
    return out


def link_cli() -> dict:
    target_dir = Path.home() / ".local" / "bin"
    target_dir.mkdir(parents=True, exist_ok=True)
    link = target_dir / "fleet"
    if link.is_symlink() or not link.exists():
        if link.is_symlink():
            link.unlink()
        link.symlink_to(config.ROOT / "fleet")
        status = "linked"
    else:
        status = "exists (not a symlink; left alone)"
    on_path = str(target_dir) in os.environ.get("PATH", "").split(os.pathsep)
    fix = "" if on_path else 'Add to ~/.zshrc: export PATH="$HOME/.local/bin:$PATH"'
    if not (config.ROOT / ".git").exists():
        # The plugin's copy lives in a folder named after its version; a plugin update moves it.
        fix = (fix + ". " if fix else "") + "This links to the plugin's copy of fleet; run `fleet init --link` again after /plugin update"
    return {"path": str(link), "status": status, "on_path": on_path, "fix": fix}


def init(link: bool = False) -> dict:
    cfg = config.load()
    config.STATE.mkdir(parents=True, exist_ok=True)
    mesh.ensure_key(config.ADMIN_KEY, "fleet-admin")
    report = {"root": str(config.ROOT), "home": {"config": str(config.CONFIG), "state": str(config.STATE),
                                                 "mode": config.HOME.mode},
              "checks": checks(), "linked": link_cli() if link else None}
    found = []
    try:
        found = [p.name for p in discover.fleet_peers(discover.tailscale_status(), cfg.prefix)[0]]
    except (subprocess.CalledProcessError, ValueError, SystemExit, OSError):
        pass
    report["on_tailnet"] = found
    report["known"] = sorted(mesh.load_known())
    report["ready"] = all(c["ok"] for c in report["checks"] if c["required"])
    report["next"] = [
        f"On each Mac to add, in Terminal: curl -fsSL {BOOTSTRAP_URL} | bash -s -- <name>",
        "Back here: fleet up",
        "Then: fleet doctor",
        "Then: fleet roles  (paste it into each repo's CLAUDE.md so sessions know this Mac is the only seat)",
        "And: fleet roles --user  (paste it into ~/.claude/CLAUDE.md so every session knows when to reach for fleet exec)",
    ]
    if (config.ROOT / ".git").exists():
        report["next"].append(f"Optional, in Claude Code: /plugin marketplace add {REPO}  then  /plugin install fleet@mac-fleet")
    if config.HOME.mode == "checkout":
        report["next"].append("Move this checkout's state to the per-user home: fleet migrate-home --dry-run, then fleet migrate-home")
    return report
