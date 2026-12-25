"""A pin or unpin killed at any point: what turned automatic updates off is written down, so the next run can undo it."""

import json
import os
import signal
import subprocess
import sys

import pytest

from fleet_lib import config, fix, versions
from test_fix import CLAUDE, args, macs, make_mac  # noqa: F401 - macs is the fixture
from test_put_back_git import HOME, in_place, plugin  # noqa: F401 - plugin is a fixture

# Runs one step in a process that is killed right after its call number CUT of anything that changes something (which is
# also right before the next).
CHILD = r"""
import json, os, signal, sys
from fleet_lib import fix
step, cut, count = json.loads(sys.argv[1]), int(sys.argv[2]), open(sys.argv[3], "w")
calls = 0

def wrap(name):
    real = getattr(fix, name)
    def call(*a, **kw):
        global calls
        n, calls = calls, calls + 1
        count.seek(0); count.write(str(calls)); count.flush()
        out = real(*a, **kw)
        if n == cut:
            os.kill(os.getpid(), signal.SIGKILL)
        return out
    setattr(fix, name, call)

for name in ("save_held", "edit_json", "claude_install", "on_clone", "lane_install", "record"):
    wrap(name)
sys.exit(fix.run_step(step, None)["status"] != "done")
"""


def step(m, do, row, cut=-1):
    want = {"claude-code": "1.0.0", "serial-build": "1.0.0"}.get(row.item, "")
    job = json.dumps({"do": do, "row": row.__dict__, "want": want, "held": versions.held().get(
        versions.held_key(row.mac, row.item, row.project), {})})
    res = subprocess.run([sys.executable, "-c", CHILD, job, str(cut), str(m.root / "calls")], capture_output=True,
                         text=True, env={**os.environ, "PYTHONPATH": str(config.ROOT)})
    return res, int((m.root / "calls").read_text())


def auto_on(m) -> dict:
    """Which automatic updates are on, on w1."""
    got = versions.read("w1")
    return {"claude-code": not got.noauto, "serial-build": got.markets["serial-build-harness"]["auto"]}


@pytest.mark.parametrize("again", ["pin", "unpin"])
@pytest.mark.parametrize("killed", ["pin", "unpin"])
@pytest.mark.parametrize("item", ["claude-code", "serial-build"])
def test_automatic_updates_come_back_whenever_a_run_was_killed(plugin, item, killed, again):  # noqa: F811
    known = plugin.w1 / ".claude" / "plugins" / "known_marketplaces.json"
    known.write_text(json.dumps({k: {**v, "autoUpdate": True} for k, v in json.loads(known.read_text()).items()}))
    if item == "claude-code":
        (plugin.root / "bin" / "claude").write_text(CLAUDE)
        make_mac(plugin.w1, version="2.0.0")
    row = versions.Row("w1", item, str(plugin.project) if item == "serial-build" else "", "2.0.0", "2.0.0", "current",
                       scope="project" if item == "serial-build" else "")
    before = auto_on(plugin)
    assert before[item]

    def installed_again():
        state = json.loads((plugin.w1 / "claude.json").read_text())
        state["version"] = "2.0.0"
        for p in state["plugins"]:
            p["version"] = "2.0.0"
        (plugin.w1 / "claude.json").write_text(json.dumps(state))

    def pin():
        res, calls = step(plugin, "pin", row)
        assert res.returncode == 0, res.stdout + res.stderr
        now = auto_on(plugin)
        assert not now.pop(item) and all(now.values()) and versions.held()
        return calls

    calls = pin()
    if killed == "unpin":
        calls = step(plugin, "unpin", row)[1]
    for cut in range(calls):
        if killed == "unpin":
            pin()
        else:
            step(plugin, "unpin", row)
            installed_again()
        assert step(plugin, killed, row, cut)[0].returncode == -signal.SIGKILL
        off = [k for k, on in auto_on(plugin).items() if not on]
        assert not off or versions.held(), f"cut {cut}: {off} is off and nothing says so"
        if again == "pin":
            pin()
        step(plugin, "unpin", row)
        assert auto_on(plugin) == before and versions.held() == {}, cut
    if item == "serial-build":
        assert in_place(plugin) == HOME


@pytest.mark.parametrize("earlier", [None, "1.0.0"])
def test_a_pin_that_fails_leaves_settings_and_record_as_they_were(macs, earlier):  # noqa: F811
    make_mac(macs.w1, version="2.0.0")
    if earlier:
        assert fix.run(args(fix=False, pin=f"claude-code={earlier}", only="w1"), up=None) == 0
    held, off = versions.held(), versions.read("w1").noauto
    (macs.w1 / "claude.die").write_text("")
    assert fix.run(args(fix=False, pin="claude-code=0.9.0", only="w1"), up=None) == 1
    assert (versions.held(), versions.read("w1").noauto) == (held, off) == (held, bool(earlier))


def test_a_pin_that_fails_with_the_mac_gone_keeps_the_record(macs, monkeypatch):  # noqa: F811
    make_mac(macs.w1, version="2.0.0")
    real, calls = fix.edit_json, []

    def once(*a):
        if calls:
            raise fix.Failed("no route to host")
        calls.append(a)
        real(*a)

    monkeypatch.setattr(fix, "edit_json", once)
    (macs.w1 / "claude.die").write_text("")
    row = versions.Row("w1", "claude-code", "", "2.0.0", "2.0.0", "current")
    assert fix.run_step({"do": "pin", "row": row.__dict__, "want": "1.0.0"}, None)["status"] == "failed"
    monkeypatch.setattr(fix, "edit_json", real)
    assert versions.read("w1").noauto
    assert fix.run(args(fix=False, unpin="claude-code", only="w1"), up=None) == 0
    assert not versions.read("w1").noauto and versions.held() == {}
