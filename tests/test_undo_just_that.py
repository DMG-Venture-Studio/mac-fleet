"""The undo `--fix` prints puts back just the item it is printed for, and an item with no undo is never changed."""

import json
import shlex
import shutil
import subprocess

import pytest

from fleet_lib import cli, versions
from fleet_lib import worker_setup as ws
from test_fix import ME, OLD_LANE, doctor_fix, macs  # noqa: F401 - macs is the fixture

CLAUDE = r"""#!/usr/bin/env python3
import json, os, sys
state = os.environ["HOME"] + "/claude.json"
d = json.load(open(state))
a = sys.argv[1:]
here = os.path.realpath(os.getcwd())
def mine(p):
    return "projectPath" not in p or os.path.realpath(p["projectPath"]) == here
if a[:1] == ["--version"]:
    print(d["version"] + " (Claude Code)")
elif a == ["plugin", "list", "--json"]:
    print(json.dumps([{**p, "enabled": mine(p)} for p in d["plugins"]]))
elif a[:1] == ["install"]:
    d["version"] = a[1]
elif a[:2] == ["plugin", "update"]:
    v = json.load(open(d["clone"] + "/p/.claude-plugin/plugin.json"))["version"]
    for p in d["plugins"]:
        if (p["id"], p["scope"]) == (a[2], a[4]) and mine(p):
            p["version"] = v
json.dump(d, open(state, "w"))
"""
ODD = "1.5.0-rc.1+b.7"


def git(root, *a):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)


@pytest.fixture
def old(macs, monkeypatch):  # noqa: F811
    """Everything behind on both Macs: Claude Code, the fleet plugin, serial-build in two projects, w1's lane runner."""
    (macs.root / "bin" / "claude").write_text(CLAUDE)
    clone = macs.clone = macs.root / "clone"
    (clone / ".claude-plugin").mkdir(parents=True)
    (clone / "p" / ".claude-plugin").mkdir(parents=True)
    (clone / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": n, "source": "./p"} for n in ("fleet", "serial-build")]}))
    subprocess.run(["git", "init", "-q", "-b", "main", str(clone)], check=True)
    for v in ("1.0.0", ODD, "2.0.0"):
        (clone / "p" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": v}))
        git(clone, "add", "-A")
        git(clone, "commit", "-qm", v)
    macs.a, macs.b = macs.root / "a", macs.root / "it's b \u00e9"
    macs.homes = {ME: macs.main, "w1": macs.w1}
    for p in (macs.a, macs.b):
        p.mkdir()
    for home in macs.homes.values():
        (home / "claude.json").write_text(json.dumps({"version": "1.0.0", "clone": str(clone), "plugins": [
            {"id": versions.FLEET_PLUGIN, "version": "1.0.0", "scope": "user", "installPath": "/x"},
            {"id": versions.SERIAL_PLUGIN, "version": "1.0.0", "scope": "project", "projectPath": str(macs.a), "installPath": "/x"},
            {"id": versions.SERIAL_PLUGIN, "version": ODD, "scope": "local", "projectPath": str(macs.b), "installPath": "/x"}]}))
        (home / ".claude" / "plugins").mkdir(parents=True)
        source = {"source": {"source": "github", "repo": "o/r"}, "installLocation": str(clone)}
        markets(home, {"mac-fleet": source, "serial-build-harness": source})
        (home / ".claude" / "settings.json").write_text(json.dumps({"env": {"DISABLE_AUTOUPDATER": "1"}}))
    monkeypatch.setattr(ws, "configured", lambda cfg: [ws.Repo(p.name, p, False) for p in (macs.a, macs.b)])
    return macs


def markets(home, d):
    (home / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps(d))


def state(m) -> dict:
    out = {}
    for mac, home in m.homes.items():
        d = json.loads((home / "claude.json").read_text())
        out[mac, "claude-code", ""] = d["version"]
        for p in d["plugins"]:
            out[mac, versions.PLUGIN_ITEMS[p["id"]], p.get("projectPath", "")] = p["version"]
    out["w1", "lane-runner", ""] = (m.w1 / ".fleet" / "bin" / "lane").read_text()
    return out


def test_every_undo_puts_back_its_own_item_only(old, capsys):
    before = state(old)
    assert doctor_fix() == 0
    undos = [x.partition("undo: fleet ")[2] for x in capsys.readouterr().out.splitlines() if "undo: fleet " in x]
    now = state(old)
    assert all(now[k] != before[k] for k in before) and len(undos) == len(before) == 9
    for line in undos:
        assert cli.main([*shlex.split(line), "--yes"]) == 0, line
        after = state(old)
        put_back = [k for k in after if after[k] != now[k]]
        assert len(put_back) == 1 and after[put_back[0]] == before[put_back[0]], line
        now = after
    assert now == before and now["w1", "lane-runner", ""] == OLD_LANE
    # Letting one project go leaves the other's pin alone.
    held = versions.held()
    assert cli.main(["doctor", "--unpin", "serial-build", "--only", "w1", "--project", str(old.b)]) == 0
    assert set(held) - set(versions.held()) == {f"w1|serial-build|local:{old.b}"}


@pytest.mark.parametrize("trouble", ["folder", "git url gone", "no git history", "version not in its history", "not listed"])
def test_an_item_with_no_undo_is_left_alone(old, trouble):
    """The plugins stay as they are; Claude Code and the lane runner, which can be put back, are updated."""
    for home in old.homes.values():
        source = {"source": "directory", "path": str(old.clone)} if trouble == "folder" else {"source": "github", "repo": "o/r"}
        clone = old.root / "gone" if trouble == "git url gone" else old.clone
        one = {"source": source, "installLocation": str(clone)}
        markets(home, {"mac-fleet": one, "serial-build-harness": one})
    if trouble == "no git history":
        shutil.rmtree(old.clone / ".git")
    if trouble == "version not in its history":
        for home in old.homes.values():
            d = json.loads((home / "claude.json").read_text())
            for p in d["plugins"]:
                p["version"] = "0.5.0"
            (home / "claude.json").write_text(json.dumps(d))
    if trouble == "not listed":
        (old.clone / ".claude-plugin" / "marketplace.json").write_text('{"plugins": []}')
        git(old.clone, "commit", "-qam", "dropped")
    before = state(old)
    assert doctor_fix() == 0
    after = state(old)
    assert {k for k in after if after[k] != before[k]} == {(ME, "claude-code", ""), ("w1", "claude-code", ""),
                                                            ("w1", "lane-runner", "")}


@pytest.mark.parametrize("item,setting", [("claude-code", "DISABLE_AUTOUPDATER"), ("fleet-plugin", "autoUpdate"),
                                          ("serial-build", "autoUpdate")])
def test_an_undo_that_needs_a_setting_first_names_it(old, capsys, item, setting):
    """On the main Mac fleet changes no setting: the update goes ahead, and the undo says what to turn off."""
    (old.main / ".claude" / "settings.json").write_text("{}" if item == "claude-code" else json.dumps(
        {"env": {"DISABLE_AUTOUPDATER": "1"}}))
    if item != "claude-code":
        name = "mac-fleet" if item == "fleet-plugin" else "serial-build-harness"
        known = json.loads((old.main / ".claude" / "plugins" / "known_marketplaces.json").read_text())
        known[name]["autoUpdate"] = True
        markets(old.main, known)
    assert doctor_fix(only="this-mac") == 0
    lines = capsys.readouterr().out.splitlines()
    for n, line in enumerate(lines):
        if "undo: fleet " in line:
            asked = "undo: fleet " not in lines[n + 1] and setting in lines[n + 1] if n + 1 < len(lines) else False
            assert asked is (f"--pin {item}=" in line), line
