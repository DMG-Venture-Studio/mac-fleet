"""Provision one fleet Mac. Run it through `./fleet up`, which picks the targets and keys."""

import hashlib
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pyinfra import host, logger  # noqa: E402
from pyinfra.api import operation  # noqa: E402
from pyinfra.facts.files import Sha256File  # noqa: E402
from pyinfra.facts.server import Command  # noqa: E402
from pyinfra.operations import brew, files, python, server  # noqa: E402

from fleet_lib import apps, config, mesh, versions  # noqa: E402
from fleet_lib import worker_setup as ws  # noqa: E402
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


@operation()
def put_whole(src, dest, mode):
    """Every file this deploy copies: in full beside the old one, then renamed over it, so a copy that stops midway (a full
    disk, a lost network) leaves the old file. The dot keeps a leftover out of `Include config.d/*`."""
    data = src.getvalue().encode() if isinstance(src, StringIO) else Path(src).read_bytes()
    if host.get_fact(Sha256File, path=dest) == hashlib.sha256(data).hexdigest():
        yield from files.put._inner(src=src, dest=dest, mode=mode)  # only the mode can differ
        return
    folder, _, base = dest.rpartition("/")
    new = f"{folder}/.{base}.new"
    yield from files.put._inner(src=src, dest=new, mode=mode, force=True)
    yield f"mv -f {shlex.quote(new)} {shlex.quote(dest)}"


PM = sp.package_manager(s, cfg, name)
NO_PM = {
    "brew": "Homebrew not found; run bootstrap.sh on this Mac",
    "macports": "MacPorts not found; run bootstrap.sh on this Mac (Intel Macs use MacPorts: Homebrew is Tier 3 on Intel)",
}


def macports(p: sp.Profile, home: str) -> None:
    """Command-line packages with MacPorts; apps from their signed DMGs. Installing ports needs root."""
    good = [x for x in p.packages if sp.PKG_RE.match(x)]
    for bad in sorted(set(p.packages) - set(good)):
        p.warnings.append(f"Skipped package name {bad!r}: only letters, digits and . _ + @ - are allowed.")
    missing = []
    if good:
        out = host.get_fact(Command, command=(
            f"for x in {' '.join(good)}; do {s.port} -q installed $x 2>/dev/null | grep -q active || echo $x; done; true"))
        missing = (out or "").split()
    if missing:
        can_sudo = (host.get_fact(Command, command=f"sudo -n -l {s.port} >/dev/null 2>&1 && echo yes || echo no") or "").strip()
        install = f"{s.port} -N install {' '.join(missing)}"
        if can_sudo == "yes":
            server.shell(name="MacPorts packages", commands=[f"sudo -n {install}"])
        else:
            logger.warning(f"{name}: missing ports {', '.join(missing)}; installing them needs your password")
            p.manual.append(f"Install ports (asks for your password): ssh -t {name} sudo {install} ; then rerun `fleet up`.")

    for cask in p.casks:
        pin = cfg.apps.get(cask)
        app = apps.app_name(cask, pin)
        if app and (host.get_fact(Command, command=f'test -d "/Applications/{app}" && echo yes || echo no') or "").strip() == "yes":
            continue
        try:
            spec = apps.resolve(cask, s.arch, s.macos, pin)
        except apps.AppError as e:
            logger.error(f"{name}: {e}")
            p.manual.append(f"Install {cask} by hand: {e}")
            continue
        if not app and (host.get_fact(Command, command=f'test -d "/Applications/{spec["app"]}" && echo yes || echo no') or "").strip() == "yes":
            continue
        script = f"{home}/.fleet/install-{cask}.sh"
        put_whole(name=f"Installer for {spec['app']}", src=StringIO(apps.install_script(spec)), dest=script, mode="700")
        server.shell(name=f"App {spec['app']} (checksum-verified DMG)", commands=[f"sh {script}; rc=$?; rm -f {script}; exit $rc"])


if (PM == "brew" and not s.has_brew) or (PM == "macports" and not s.has_port):
    logger.error(f"{name}: {NO_PM[PM]}")
    python.call(name="Record state on driver", function=write_state, data={**record, "error": NO_PM[PM]})
else:
    p = sp.build_profile(name, s, cfg)
    home = s.home

    # PATH for non-interactive SSH (pyinfra, docker contexts)
    files.directory(name="~/.fleet", path=f"{home}/.fleet", mode="700")
    put_whole(name="~/.fleet/env", src=StringIO(sp.ENV_FILE), dest=f"{home}/.fleet/env", mode="644")
    files.line(
        name="Source ~/.fleet/env from ~/.zshenv",
        path=f"{home}/.zshenv",
        line="source ~/.fleet/env",
        escape_regex_characters=True,
    )

    # Packages: Homebrew on Apple Silicon, MacPorts on Intel (see fleet.toml [fleet] package_manager)
    if p.pm == "brew":
        brew.packages(name="Homebrew packages", packages=p.packages)
        if p.casks:
            brew.casks(name="Homebrew casks", casks=p.casks)
    else:
        if s.has_brew:
            p.warnings.append("Homebrew is also installed here. Intel Macs now use MacPorts (Homebrew is Tier 3 on Intel); "
                              "fleet leaves that Homebrew alone and puts MacPorts first on PATH.")
        macports(p, home)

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
    put_whole(
        name="Lane runner ~/.fleet/bin/lane",
        src=str(versions.lane_source(name)),
        dest=f"{home}/.fleet/bin/lane",
        mode="755",
    )

    # Power: stay awake on AC. bootstrap.sh allows passwordless /usr/bin/pmset only.
    server.shell(name=f"pmset {p.pmset}", commands=[f"sudo -n /usr/bin/pmset {p.pmset}"])
    for more in p.pmset_more:
        server.shell(name=f"pmset {more}", commands=[f"sudo -n /usr/bin/pmset {more}"])

    # SSH mesh: every machine can reach every other by short name.
    files.directory(name="~/.ssh", path=f"{home}/.ssh", mode="700")
    files.directory(name="~/.ssh/config.d", path=f"{home}/.ssh/config.d", mode="700")
    put_whole(name="Machine key", src=str(config.KEYS / name), dest=f"{home}/.ssh/fleet_ed25519", mode="600")
    put_whole(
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
    put_whole(
        name="Peer hosts in ~/.ssh/config.d/fleet",
        src=StringIO(mesh.render_config(known, "~/.ssh/fleet_ed25519", exclude=name)),
        dest=f"{home}/.ssh/config.d/fleet",
        mode="600",
    )
    server.shell(name="Include ~/.ssh/config.d in ~/.ssh/config", commands=[mesh.include_sh(home)])

    # Per-repo setup: each [repos.<name>] with setup = true ships its committed .fleet/worker-setup.sh
    # and runs it here as this user, with a clean env and the lanes' login shell. Never with sudo.
    setups = []
    for repo in ws.setup_repos(cfg):
        try:
            sha, text = ws.read_script(repo)
        except ws.SetupError as e:
            logger.warning(f"{name}: {e}")
            p.setup.append({"repo": repo.name, "sha": "", "rc": None, "ok": False, "error": str(e), "output": []})
            continue
        d = ws.remote_dir(home, repo.name)
        files.directory(name=f"~/.fleet/setup/{repo.name}", path=d, mode="700")
        put_whole(name=f"Setup script for {repo.name} @{sha[:7]}", src=StringIO(text), dest=f"{d}/worker-setup.sh", mode="700")
        # Timeout enforced here on the driver (pyinfra's per-command timeout); a failure or timeout
        # is recorded, not fatal, so the rest of this Mac's provisioning still runs.
        op = server.shell(name=f"Worker setup for {repo.name}",
                          commands=[ws.run_command(home, s.user or host.data.ssh_user, repo.name, name, sha)],
                          _timeout=repo.setup_timeout, _ignore_errors=True)
        setups.append((repo.name, sha, op, repo.setup_timeout))

    # Health, then record everything on the driver.
    health = server.shell(name="Health check", commands=[sp.HEALTH_SCRIPT])

    def record_state() -> None:
        h = sp.parse_kv(health.stdout)
        for repo_name, sha, op, timeout in setups:
            try:
                out = op.stdout
            except Exception:  # timed out: pyinfra keeps no output for the command
                out = ""
            rec = ws.record(repo_name, sha, out, name, timeout=timeout)
            if not rec["ok"]:
                logger.warning(f"{name}: " + ws.summary_lines(rec)[0] + f"; see {rec['log']}")
            p.setup.append(rec)
        profile = sp.to_dict(p)
        if "orbstack" in p.casks and h.get("docker", "none") == "none":
            profile["manual"].append("Open OrbStack once on this Mac to finish its setup, then rerun `fleet up`.")
        write_state({**record, "profile": profile, "health": h})

    python.call(name="Record state on driver", function=record_state)
