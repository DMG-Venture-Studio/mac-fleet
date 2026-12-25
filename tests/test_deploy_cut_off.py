"""A `fleet up` cut off in any of its file copies leaves each file on the worker whole: the old one or the new one.

Runs the real deploy.py through pyinfra's SSH connector with both ends replaced: commands run in a stand-in home here,
and the copy numbered CUT stops partway, as a full disk or a lost network stops it."""

import glob
import json
import os
import subprocess
import sys

from fleet_lib import config
from test_fleet import ROOT, _ensure_keys, _env, _toml

RUN = r"""
import json, os, runpy, subprocess, sys
from pyinfra.connectors import ssh
from pyinfra.connectors.util import CommandOutput, OutputLine, make_unix_command_for_host

HOME, PATH, CUT = os.environ["WORKER_HOME"], os.environ["WORKER_PATH"], int(os.environ["CUT"])
copies = []

def shell(self, command, print_output=False, print_input=False, **kw):
    for k in ("_get_pty", "_timeout", "_stdin", "_success_exit_codes"):
        kw.pop(k, None)
    raw = make_unix_command_for_host(self.state, self.host, command, **kw).get_raw_value()
    res = subprocess.run(["/bin/sh", "-c", raw], capture_output=True, text=True, cwd=HOME, stdin=subprocess.DEVNULL,
                         env={"HOME": HOME, "PATH": PATH, "USER": "worker"})
    lines = [OutputLine("stdout", x) for x in res.stdout.splitlines()] + [OutputLine("stderr", x) for x in res.stderr.splitlines()]
    return res.returncode == 0, CommandOutput(lines)

class Sftp:
    def putfo(self, f, remote, *a, **kw):
        data = f.read()
        data = data.encode() if isinstance(data, str) else data
        if remote not in copies:  # pyinfra tries a failed copy again
            copies.append(remote)
        with open(os.path.join(HOME, remote), "wb") as out:
            if copies.index(remote) == CUT:
                out.write(data[:len(data) // 2])
                raise OSError(28, "No space left on device")
            out.write(data)

ssh.SSHConnector.connect = lambda self: None
ssh.SSHConnector.disconnect = lambda self: None
ssh.SSHConnector.run_shell_command = shell
ssh.SSHConnector.get_file_transfer_connection = lambda self: Sftp()
sys.argv = ["pyinfra", "-y", "stand-in-worker", "deploy.py", "--data", "fleet_name=i9a", "--data", "fleet_hostname=fleet-i9a",
            "--data", "ssh_hostname=100.64.0.11"]
try:
    runpy.run_module("pyinfra", run_name="__main__")
finally:
    open(os.environ["COPIES"], "w").write(json.dumps(copies))
"""
FILES = [".fleet/env", ".fleet/bin/lane", ".ssh/fleet_ed25519", ".ssh/fleet_ed25519.pub", ".ssh/config.d/fleet"]


def test_a_deploy_cut_off_in_any_copy_leaves_every_file_whole(tmp_path):
    home, bin_ = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    bin_.mkdir()
    for name in ("brew", "sudo", "pmset", "open", "docker", "fdesetup"):  # nothing of this machine is touched
        (bin_ / name).write_text('#!/bin/sh\n[ "$1" = "--version" ] && echo "Homebrew 4.6.0"\nexit 0\n')
        (bin_ / name).chmod(0o755)
    toml = _toml(tmp_path)
    toml.write_text(toml.read_text().replace('package_manager = "auto"', 'package_manager = "brew"'))
    _ensure_keys()

    def deploy(cut: int) -> list[str]:
        res = subprocess.run([sys.executable, "-c", RUN], cwd=ROOT, capture_output=True, text=True, timeout=300, env={
            **_env(), "FLEET_CONFIG": str(toml), "FLEET_STATE": str(config.STATE), "HOME": str(tmp_path / "driver"),
            "WORKER_HOME": str(home), "WORKER_PATH": f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin", "CUT": str(cut),
            "COPIES": str(tmp_path / "copies.json")})
        assert (home / ".fleet").exists(), f"the deploy never got going:\n{(res.stdout + res.stderr)[-3000:]}"
        return json.loads((tmp_path / "copies.json").read_text())

    def read() -> dict:
        return {f: (home / f).read_bytes() for f in FILES}

    copies = len(deploy(-1))
    new = read()
    old = {f: b"# an older one\n" for f in FILES}
    assert copies == len(FILES), "deploy.py copies a file this test doesn't know"
    for cut in range(copies):
        for f in FILES:
            (home / f).write_bytes(old[f])
        assert len(deploy(cut)) == cut + 1  # it stopped there
        now = read()
        assert {f for f in FILES if now[f] not in (old[f], new[f])} == set(), f"broken by a cut in copy {cut}"
        assert glob.glob(f"{home}/.ssh/config.d/*") == [f"{home}/.ssh/config.d/fleet"]  # what ssh includes
    deploy(-1)
    assert read() == new and not list(home.rglob(".*.new"))
    assert os.access(home / ".fleet" / "bin" / "lane", os.X_OK)
    assert (home / ".ssh" / "fleet_ed25519").stat().st_mode & 0o777 == 0o600
    assert deploy(-1) == []  # nothing differs: nothing is copied again
