"""SSH keys and config shared across the fleet.

The driver holds every key under state/keys/ (gitignored):
  admin            driver -> every machine (pyinfra, docker contexts, your ssh)
  <name>           that machine -> every other machine
Retiring a machine moves its keys to state/retired/; the next `fleet up` removes
its public key from every authorized_keys.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .config import ADMIN_KEY, KEYS, KNOWN, RETIRED

INCLUDE = "Include ~/.ssh/config.d/*"
CONTROL_PATH = "~/.ssh/fleet-%C"
SOCKET_MAX = 104  # sun_path on macOS, NUL included
HEADER = "# Managed by fleet. Regenerated on every `fleet up`; edits here are overwritten.\n"


def ensure_key(path: Path, comment: str) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(path)],
        check=True,
    )


def load_known() -> dict[str, dict]:
    return json.loads(KNOWN.read_text()) if KNOWN.exists() else {}


def save_known(known: dict[str, dict]) -> None:
    KNOWN.parent.mkdir(parents=True, exist_ok=True)
    KNOWN.write_text(json.dumps(dict(sorted(known.items())), indent=2) + "\n")


def pub(path: Path) -> str:
    return Path(f"{path}.pub").read_text().strip()


def authorized_pubs(known: dict[str, dict]) -> list[str]:
    keys = [pub(ADMIN_KEY)]
    keys += [pub(KEYS / name) for name in sorted(known) if Path(f"{KEYS / name}.pub").exists()]
    return keys


def retired_pubs() -> list[str]:
    if not RETIRED.exists():
        return []
    return sorted(p.read_text().strip() for p in RETIRED.glob("*.pub"))


def host_block(name: str, hostname: str, ip: str, user: str, identity: str) -> str:
    return (
        f"Host {name} {hostname}\n"
        f"  HostName {ip}\n"
        f"  User {user}\n"
        f"  IdentityFile {identity}\n"
        "  IdentitiesOnly yes\n"
        "  StrictHostKeyChecking accept-new\n"
        "  ServerAliveInterval 15\n"
        "  ServerAliveCountMax 2\n"
        # One TCP+auth handshake per worker, reused by every fleet call for 10 minutes. %C is a 40-char
        # hash, so the socket path stays well under the 104-byte limit for unix sockets on macOS.
        "  ControlMaster auto\n"
        f"  ControlPath {CONTROL_PATH}\n"
        "  ControlPersist 10m\n"
    )


def render_config(known: dict[str, dict], identity: str, exclude: str | None = None) -> str:
    blocks = [
        host_block(name, k["hostname"], k["ip"], k["user"], identity)
        for name, k in sorted(known.items())
        if name != exclude
    ]
    return HEADER + "\n" + "\n".join(blocks)


def include_sh(home: str) -> str:
    """POSIX sh that puts the Include line at the top of ~/.ssh/config, once."""
    cfg = f"{home}/.ssh/config"
    return (
        f'touch "{cfg}" && '
        f'if ! grep -qxF "{INCLUDE}" "{cfg}"; then '
        f'{{ printf "%s\\n\\n" "{INCLUDE}"; cat "{cfg}"; }} > "{cfg}.fleet-tmp" && mv "{cfg}.fleet-tmp" "{cfg}"; fi && '
        f'chmod 600 "{cfg}"'
    )


def ensure_include_local(ssh_dir: Path) -> None:
    """Same as include_sh, for the driver. Backs up ~/.ssh/config once."""
    ssh_dir.mkdir(mode=0o700, exist_ok=True)
    (ssh_dir / "config.d").mkdir(mode=0o700, exist_ok=True)
    cfg = ssh_dir / "config"
    text = cfg.read_text() if cfg.exists() else ""
    if INCLUDE in text.splitlines():
        return
    if text:
        backup = ssh_dir / "config.pre-fleet"
        if not backup.exists():
            backup.write_text(text)
    cfg.write_text(f"{INCLUDE}\n\n{text}")
    cfg.chmod(0o600)
