"""The disk fills (or the network goes) while `fleet up` copies the lane runner: the old one there must still work.

Runs the real deploy.py through pyinfra's own SSH connector, with its two ends replaced: commands run in a stand-in
home here, and the SFTP copy of the lane runner stops after 1000 bytes, as a full disk stops it."""

import os
import subprocess
import sys

from fleet_lib import config
from test_fix import OLD_LANE
from test_fleet import ROOT, _ensure_keys, _env, _toml

RUN = r"""
import os, runpy, subprocess, sys
from pyinfra.connectors import ssh
from pyinfra.connectors.util import CommandOutput, OutputLine, make_unix_command_for_host

HOME, PATH = os.environ["WORKER_HOME"], os.environ["WORKER_PATH"]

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
        with open(os.path.join(HOME, remote), "wb") as out:
            if b"\nFEATURES=" in data:
                out.write(data[:1000])
                raise OSError(28, "No space left on device")
            out.write(data)

ssh.SSHConnector.connect = lambda self: None
ssh.SSHConnector.disconnect = lambda self: None
ssh.SSHConnector.run_shell_command = shell
ssh.SSHConnector.get_file_transfer_connection = lambda self: Sftp()
sys.argv = ["pyinfra", "-y", "stand-in-worker", "deploy.py", "--data", "fleet_name=i9a", "--data", "fleet_hostname=fleet-i9a",
            "--data", "ssh_hostname=100.64.0.11"]
runpy.run_module("pyinfra", run_name="__main__")
"""


def test_the_old_lane_runner_survives_a_copy_that_stops_midway(tmp_path):
    home, bin_ = tmp_path / "home", tmp_path / "bin"
    lane = home / ".fleet" / "bin" / "lane"
    lane.parent.mkdir(parents=True)
    lane.write_text(OLD_LANE)
    lane.chmod(0o755)
    bin_.mkdir()
    for name in ("brew", "sudo", "pmset", "open", "docker", "fdesetup"):  # nothing of this machine is touched
        (bin_ / name).write_text('#!/bin/sh\n[ "$1" = "--version" ] && echo "Homebrew 4.6.0"\nexit 0\n')
        (bin_ / name).chmod(0o755)
    toml = _toml(tmp_path)
    toml.write_text(toml.read_text().replace('package_manager = "auto"', 'package_manager = "brew"'))
    _ensure_keys()
    res = subprocess.run([sys.executable, "-c", RUN], cwd=ROOT, capture_output=True, text=True, timeout=300, env={
        **_env(), "FLEET_CONFIG": str(toml), "FLEET_STATE": str(config.STATE), "HOME": str(tmp_path / "driver"),
        "WORKER_HOME": str(home), "WORKER_PATH": f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin"})
    out = res.stdout + res.stderr
    assert (home / ".fleet" / "env").exists(), f"the deploy never got going:\n{out[-3000:]}"
    works = subprocess.run([str(lane), "features"], capture_output=True, text=True)
    assert works.stdout.strip() == "scoped-secrets", \
        f"the worker has no working lane runner: {lane.stat().st_size} bytes of it are there\n{out[-1500:]}"
