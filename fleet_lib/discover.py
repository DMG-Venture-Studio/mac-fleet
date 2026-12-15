"""Find fleet machines on the tailnet."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


@dataclass
class Peer:
    name: str  # short name, e.g. "i9a"
    hostname: str  # tailnet hostname, e.g. "fleet-i9a"
    ip: str  # Tailscale IPv4; traffic takes the direct LAN path when both ends are local
    online: bool
    os: str

    def to_dict(self) -> dict:
        return asdict(self)


def tailscale_status() -> dict:
    fixture = os.environ.get("FLEET_TAILSCALE_JSON")
    if fixture:
        return json.loads(Path(fixture).read_text())
    exe = shutil.which("tailscale") or (APP_CLI if os.path.exists(APP_CLI) else None)
    if not exe:
        raise SystemExit("tailscale CLI not found on this machine. Install Tailscale and log in first.")
    out = subprocess.run([exe, "status", "--json"], check=True, capture_output=True, text=True)
    return json.loads(out.stdout)


def fleet_peers(status: dict, prefix: str) -> tuple[list[Peer], list[str]]:
    """Return (macOS fleet peers, notes about skipped devices)."""
    peers: list[Peer] = []
    notes: list[str] = []
    for p in (status.get("Peer") or {}).values():
        host = (p.get("HostName") or "").lower()
        if not host.startswith(prefix):
            continue
        if p.get("OS") != "macOS":
            notes.append(f"{host}: skipped, OS is {p.get('OS') or 'unknown'} (only macOS is provisioned)")
            continue
        ips = [ip for ip in p.get("TailscaleIPs") or [] if ":" not in ip]
        if not ips:
            notes.append(f"{host}: skipped, no Tailscale IPv4 address")
            continue
        peers.append(
            Peer(
                name=host[len(prefix):],
                hostname=host,
                ip=ips[0],
                online=bool(p.get("Online")),
                os=p["OS"],
            )
        )
    return sorted(peers, key=lambda x: x.name), notes
