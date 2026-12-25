"""A pin is accepted only where it will hold, is one per install, and says so when it no longer holds."""

import json
import subprocess

import pytest

from fleet_lib import config, fix, versions
from fleet_lib import worker_setup as ws
from test_fix import ME, args, doctor_fix, macs  # noqa: F401 - macs is the fixture

# Each install is its own record; a project's shows as enabled in its folder, the account's wherever `on` says.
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
elif a[:2] == ["plugin", "update"]:
    v = json.load(open(d["clone"] + "/p/.claude-plugin/plugin.json"))["version"]
    for p in d["plugins"]:
        if p["scope"] == a[4] and mine(p):
            p["version"] = v
    json.dump(d, open(state, "w"))
"""
MP = "serial-build-harness"


@pytest.fixture
def two(macs, monkeypatch):  # noqa: F811
    """Two projects on the main Mac and on w1, and a marketplace with 1.0.0 in its history."""
    (macs.root / "bin" / "claude").write_text(CLAUDE)
    clone = macs.clone = macs.root / "clone"
    (clone / ".claude-plugin").mkdir(parents=True)
    (clone / "p" / ".claude-plugin").mkdir(parents=True)
    (clone / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": "serial-build", "source": "./p"}]}))
    subprocess.run(["git", "init", "-q", "-b", "main", str(clone)], check=True)
    git = ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t"]
    for v in ("1.0.0", "2.0.0"):
        (clone / "p" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "serial-build", "version": v}))
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", v], check=True)
    macs.a, macs.b = macs.root / "a", macs.root / "b"
    macs.a.mkdir()
    macs.b.mkdir()
    monkeypatch.setattr(ws, "configured", lambda cfg: [ws.Repo(p.name, p, False) for p in (macs.a, macs.b)])
    macs.homes = {ME: macs.main, "w1": macs.w1}
    return macs


def install(m, mac, scope, auto=False):
    """serial-build 2.0.0 in both projects, or once for the account."""
    one = {"id": versions.SERIAL_PLUGIN, "version": "2.0.0", "installPath": "/x"}
    plugins = [{**one, "scope": "user"}] if scope == "user" else \
        [{**one, "scope": scope, "projectPath": str(p)} for p in (m.a, m.b)]
    home = m.homes[mac]
    (home / "claude.json").write_text(json.dumps({"version": "2.0.0", "clone": str(m.clone), "plugins": plugins}))
    (home / ".claude" / "plugins").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps(
        {MP: {"source": {"source": "github", "repo": "o/r"}, "installLocation": str(m.clone), "autoUpdate": auto}}))


def installed(m, mac) -> list[str]:
    return [p["version"] for p in json.loads((m.homes[mac] / "claude.json").read_text())["plugins"]]


def settings(folder, name, auto):
    (folder / ".claude").mkdir(exist_ok=True)
    (folder / ".claude" / name).write_text(json.dumps({"extraKnownMarketplaces": {MP: {"autoUpdate": auto}}}))


def pin(mac, **kw):
    return fix.run(args(fix=False, only="this-mac" if mac == ME else mac, **kw), up=None)


@pytest.mark.parametrize("mac", [ME, "w1"])
@pytest.mark.parametrize("scope", ["project", "local"])
@pytest.mark.parametrize("files,holds", [
    ({}, True), ({"settings.json": True}, False), ({"settings.local.json": True}, False), ({"settings.json": False}, True),
    ({"settings.json": True, "settings.local.json": False}, True),
    ({"settings.json": False, "settings.local.json": True}, False)])
def test_a_pin_is_refused_where_a_projects_settings_would_undo_it(two, mac, scope, files, holds):
    install(two, mac, scope)
    for name, auto in files.items():
        settings(two.b, name, auto)
    rc = pin(mac, pin="serial-build=1.0.0")
    assert (rc == 0) is holds and installed(two, mac) == (["1.0.0"] * 2 if holds else ["2.0.0"] * 2)
    assert bool(versions.held()) is holds


@pytest.mark.parametrize("where", ["settings at the repository's root", "the account's own"])
def test_settings_outside_the_projects_folder_count_too(two, where):
    install(two, ME, "project", auto=where == "the account's own")
    if where != "the account's own":
        subprocess.run(["git", "init", "-q", str(two.root)], check=True)
        settings(two.root, "settings.json", True)
    assert pin(ME, pin="serial-build=1.0.0") == 1
    assert installed(two, ME) == ["2.0.0"] * 2 and versions.held() == {}


@pytest.mark.parametrize("shown_in", [0, 1, 2])
@pytest.mark.parametrize("later", [0, 1, 2])
def test_an_account_wide_pin_holds_whichever_projects_show_it(two, monkeypatch, shown_in, later):
    install(two, ME, "user")
    repos = [ws.Repo(p.name, p, False) for p in (two.a, two.b)]
    monkeypatch.setattr(ws, "configured", lambda cfg: repos[:shown_in])
    assert pin(ME, pin="serial-build=1.0.0") == 0
    monkeypatch.setattr(ws, "configured", lambda cfg: repos[:later])
    doctor_fix(only="this-mac")
    assert installed(two, ME) == ["1.0.0"] and len(versions.held()) == 1
    rows = [r for r in fix.current_rows(config.load(), {ME}) if r.item == "serial-build"]
    assert rows and {(r.state, r.reason) for r in rows} == {("pinned", versions.PINNED)}
    assert pin(ME, unpin="serial-build") == 0 and versions.held() == {}


def test_an_account_wide_install_is_updated_once(two, capsys):
    install(two, ME, "user")
    state = json.loads((two.main / "claude.json").read_text())
    state["plugins"][0]["version"] = "1.0.0"
    (two.main / "claude.json").write_text(json.dumps(state))
    assert doctor_fix(only="this-mac") == 0
    assert installed(two, ME) == ["2.0.0"] and len(fix.history()) == 1


@pytest.mark.parametrize("first", [0, 1])
def test_letting_one_project_go_keeps_updates_off_for_the_other(two, first):
    install(two, "w1", "project", auto=True)
    assert pin("w1", pin="serial-build=1.0.0") == 0
    rows = [r for r in fix.current_rows(config.load(), {"w1"}) if r.item == "serial-build"]
    assert len(rows) == 2 and not versions.read("w1").markets[MP]["auto"]
    for row, auto in ((rows[first], False), (rows[1 - first], True)):
        assert fix.run_step({"do": "unpin", "row": row.__dict__}, None)["status"] == "done"
        assert versions.read("w1").markets[MP]["auto"] is auto
    assert versions.held() == {}


@pytest.mark.parametrize("item,pinned,there", [
    ("claude-code", "1.0.0", "3.0.0"), ("claude-code", "1.0.0", "1.0.0-rc.1"), ("claude-code", "1.0.0", ""),
    ("fleet-plugin", "1.0.0", "2.0.0"), ("serial-build", "1.0.0", "0.9.0"), ("fleet", "1.0.0", "2.0.0"),
    ("lane-runner", "a" * 64, "b" * 12)])
def test_a_pin_that_no_longer_holds_names_what_was_pinned(item, pinned, there):
    def shown(version):
        row = versions.Row("w1", item, "", version, "9.9.9", "behind")
        return versions.show_pins([row], {versions.row_key(row): {"version": pinned}})[0]

    broken, held = shown(there), shown(pinned[:12])
    assert held.reason == versions.PINNED and broken.reason != versions.PINNED
    assert pinned[:12] in broken.reason and there in broken.reason
