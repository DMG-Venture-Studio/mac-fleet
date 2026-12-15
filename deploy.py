"""Provision one fleet Mac. Run it through `./fleet up`, which picks the targets and keys."""

import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from io import StringIO

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pyinfra import host, logger  # noqa: E402
from pyinfra.facts.server import Command  # noqa: E402
from pyinfra.operations import brew, files, python, server  # noqa: E402

from fleet_lib import config, mesh  # noqa: E402
from fleet_lib import specs as sp  # noqa: E402

cfg = config.load()
name = host.data.fleet_name
known = mesh.load_known()
s = sp.parse(host.get_fact(Command, command=sp.SPEC_SCRIPT))

record = {
    "name": name,
    "hostname": host.data.fleet_hostname,
    "ip": host.data.ssh_hostname,
    "provisioned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    "specs": sp.to_dict(s),
}


def write_state(data: dict) -> None:
    config.HOSTS.mkdir(parents=True, exist_ok=True)
    (config.HOSTS / f"{name}.json").write_text(json.dumps(data, indent=2) + "\n")


if not s.has_brew:
    logger.error(f"{name}: Homebrew not found. Run bootstrap.sh on that Mac first.")
    python.call(
        name="Record state on driver",
        function=write_state,
        data={**record, "error": "Homebrew not found; run bootstrap.sh on this Mac"},
    )
else:
    p = sp.build_profile(name, s, cfg)
    home = s.home

    # Packages
    brew.packages(name="Homebrew packages", packages=p.brew)
    if p.casks:
        brew.casks(name="Homebrew casks", casks=p.casks)

    # PATH for non-interactive SSH (pyinfra, docker contexts)
    files.directory(name="~/.fleet", path=f"{home}/.fleet", mode="700")
    files.put(name="~/.fleet/env", src=StringIO(sp.ENV_FILE), dest=f"{home}/.fleet/env", mode="644")
    files.line(
        name="Source ~/.fleet/env from ~/.zshenv",
        path=f"{home}/.zshenv",
        line="source ~/.fleet/env",
        escape_regex_characters=True,
    )

    # Git identity for lane commits: copy the driver's, only where the worker has none.
    for key in ("user.name", "user.email"):
        val = subprocess.run(["git", "config", "--global", key], capture_output=True, text=True).stdout.strip()
        if val:
            server.shell(
                name=f"git {key} (if unset)",
                commands=[f"git config --global {key} >/dev/null || git config --global {key} {shlex.quote(val)}"],
            )

    # Lane runner and its folders
    for sub in ("bin", "lanes", "repos", "work"):
        files.directory(name=f"~/.fleet/{sub}", path=f"{home}/.fleet/{sub}", mode="700")
    files.put(
        name="Lane runner ~/.fleet/bin/lane",
        src=str(config.ROOT / "worker" / "lane"),
        dest=f"{home}/.fleet/bin/lane",
        mode="755",
    )

    # Power: stay awake on AC. bootstrap.sh allows passwordless /usr/bin/pmset only.
    server.shell(name=f"pmset {p.pmset}", commands=[f"sudo -n /usr/bin/pmset {p.pmset}"])

    # SSH mesh: every machine can reach every other by short name.
    files.directory(name="~/.ssh", path=f"{home}/.ssh", mode="700")
    files.directory(name="~/.ssh/config.d", path=f"{home}/.ssh/config.d", mode="700")
    files.put(name="Machine key", src=str(config.KEYS / name), dest=f"{home}/.ssh/fleet_ed25519", mode="600")
    files.put(
        name="Machine key (public)",
        src=str(config.KEYS / f"{name}.pub"),
        dest=f"{home}/.ssh/fleet_ed25519.pub",
        mode="644",
    )
    for key in mesh.authorized_pubs(known):
        files.line(
            name=f"Authorize {key.split()[-1]}",
            path=f"{home}/.ssh/authorized_keys",
            line=key,
            escape_regex_characters=True,
        )
    for key in mesh.retired_pubs():
        files.line(
            name=f"Revoke retired {key.split()[-1]}",
            path=f"{home}/.ssh/authorized_keys",
            line=key,
            present=False,
            escape_regex_characters=True,
        )
    files.put(
        name="Peer hosts in ~/.ssh/config.d/fleet",
        src=StringIO(mesh.render_config(known, "~/.ssh/fleet_ed25519", exclude=name)),
        dest=f"{home}/.ssh/config.d/fleet",
        mode="600",
    )
    server.shell(name="Include ~/.ssh/config.d in ~/.ssh/config", commands=[mesh.include_sh(home)])

    # Health, then record everything on the driver.
    health = server.shell(name="Health check", commands=[sp.HEALTH_SCRIPT])

    def record_state() -> None:
        h = sp.parse_kv(health.stdout)
        profile = sp.to_dict(p)
        if "orbstack" in p.casks and h.get("docker", "none") == "none":
            profile["manual"].append("Open OrbStack once on this Mac to finish its setup, then rerun `fleet up`.")
        write_state({**record, "profile": profile, "health": h})

    python.call(name="Record state on driver", function=record_state)
