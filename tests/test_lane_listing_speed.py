"""A worker keeps a folder per finished lane. Listing and counting them starts no process per folder, and says what
judging each folder by itself says."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

LANE = Path(__file__).resolve().parent.parent / "worker" / "lane"
TOOLS = ("sed", "head", "cat", "basename", "grep", "awk", "ps", "tmux")


@pytest.fixture
def home(tmp_path):
    (tmp_path / ".fleet" / "lanes").mkdir(parents=True)
    (tmp_path / ".fleet" / "bin").mkdir()
    shutil.copy(LANE, tmp_path / ".fleet" / "bin" / "lane")  # the runner works on the folder it is installed in
    shims = tmp_path / "shims"
    shims.mkdir()
    for tool in TOOLS:  # each start of a tool leaves a line
        shim = shims / tool
        shim.write_text(f'#!/bin/sh\necho {tool} >> "{tmp_path}/calls"\n'
                        f'PATH="${{PATH#*:}}"; exec {tool} "$@"\n')
        shim.chmod(0o755)
    return tmp_path


def _lane(home, *argv, shims=False):
    env = {**os.environ, "HOME": str(home), "TMUX_TMPDIR": str(home)}
    if shims:
        env["PATH"] = f"{home}/shims:{env['PATH']}"
    res = subprocess.run([str(home / ".fleet" / "bin" / "lane"), *argv], env=env, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return res.stdout


def _folder(home, lane_id, status=None, token=None, pid=None):
    d = home / ".fleet" / "lanes" / lane_id
    d.mkdir()
    for name, text in (("status", status), ("token", token), ("start.pid", pid)):
        if text is not None:
            (d / name).write_text(text)


def _calls(home, *argv):
    (home / "calls").write_text("")
    _lane(home, *argv, shims=True)
    return len((home / "calls").read_text().splitlines())


@pytest.mark.parametrize("command", ["status", "count"])
def test_finished_folders_start_no_process_each(home, command):
    def add(first, last):
        for i in range(first, last):
            _folder(home, f"done-{i}", f"state=done\nrc=0\nbranch=lane/{i}\n", f"t{i}\n")
    add(0, 5)
    few = _calls(home, command)
    assert few  # the count sees the tools the runner starts
    add(5, 200)
    assert _calls(home, command) == few


def test_the_listing_reads_every_kind_of_folder(home):
    _folder(home, "a-passed", "state=done\nrc=0\nstarted=s\nended=e\nbranch=lane/a=b\nslot=3\nended_at=1.5\n", "tok\n")
    _folder(home, "b-no-token", "rc=1\nstate=failed\n")
    _folder(home, "c-no-status")
    _folder(home, "d-lost", "state=running\nstarted=s\n", "t\n")
    _folder(home, "e-old-start", "state=stopped\n", "t\n", pid="999999\n")
    rows = [line.split("\t") for line in _lane(home, "status").splitlines()]
    assert rows[0] == ["a-passed", "done", "0", "s", "e", "lane/a=b", "3", "1.5", "tok"]
    assert rows[1] == ["b-no-token", "failed", "1", "", "", "", "", "", ""]
    assert [r[:2] for r in rows[-2:]] == [["d-lost", "dead"], ["e-old-start", "stopped"]]
    assert all(len(r) == 9 for r in rows)
    one_by_one = "".join(_lane(home, "status", i) for i in ("a-passed", "b-no-token", "d-lost", "e-old-start"))
    assert "".join("\t".join(r) + "\n" for r in rows if r[0] != "c-no-status") == one_by_one


def test_count_and_status_with_no_lanes(home):
    assert _lane(home, "count") == "0\n"
    assert _lane(home, "status") == ""
    _folder(home, "r", "state=running\n")
    _folder(home, "s", "rc=\nstate=starting\n")
    _folder(home, "d", "state=done\n")
    assert _lane(home, "count") == "2\n"
