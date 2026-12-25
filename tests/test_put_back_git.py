"""Putting a version back moves git only where it says, and a run cut off at any point is repaired by the next one."""

import json
import os
import shutil
import subprocess

import pytest

from fleet_lib import config, fix, versions
from test_fix import ME, args, doctor_fix, macs  # noqa: F401 - macs is the fixture

# Installs what the marketplace's clone has checked out; `claude plugin marketplace update` needs that clone on a branch.
CLAUDE = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
state = os.environ["HOME"] + "/claude.json"
d = json.load(open(state))
a = sys.argv[1:]
if a[:1] == ["--version"]:
    print("2.0.0 (Claude Code)")
elif a == ["plugin", "list", "--json"]:
    print(json.dumps(d["plugins"]))
elif a[:3] == ["plugin", "marketplace", "update"]:
    sys.exit(subprocess.run(["git", "-C", d["clone"], "symbolic-ref", "-q", "HEAD"], stdout=subprocess.DEVNULL).returncode)
elif a[:2] == ["plugin", "update"]:
    d["plugins"][0]["version"] = json.load(open(d["clone"] + "/p/.claude-plugin/plugin.json"))["version"]
    json.dump(d, open(state, "w"))
"""
# Counts the calls of the wrapped commands and ends the whole session at call number $CUT, as a restart of the Mac does.
WRAP = r"""#!/bin/sh
n=$(cat "$COUNT"); echo $((n + 1)) >"$COUNT"
if [ "$n" = "$CUT" ]; then
  case "$HOW $*" in
    before*) ;;
    "during "*checkout*) : >"$CLONE/.git/index.lock"; echo half >"$CLONE/p/.claude-plugin/plugin.json" ;;
    *) "{real}" "$@" ;;
  esac
  kill -9 0
fi
exec "{real}" "$@"
"""


def git(root, *a):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def plugin(macs):  # noqa: F811
    """serial-build 2.0.0 in a project on w1 that is on a topic branch, from a marketplace with 1.0.0 in its history."""
    (macs.root / "bin" / "claude").write_text(CLAUDE)
    macs.clone, macs.project = macs.root / "clone", macs.root / "proj"
    (macs.clone / ".claude-plugin").mkdir(parents=True)
    (macs.clone / "p" / ".claude-plugin").mkdir(parents=True)
    (macs.clone / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": "serial-build", "source": "./p"}]}))
    subprocess.run(["git", "init", "-q", "-b", "main", str(macs.clone)], check=True)
    for v in ("1.0.0", "2.0.0"):
        (macs.clone / "p" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "serial-build", "version": v}))
        git(macs.clone, "add", "-A")
        git(macs.clone, "commit", "-qm", v)
    subprocess.run(["git", "init", "-q", "-b", "main", str(macs.project)], check=True)
    git(macs.project, "commit", "-q", "--allow-empty", "-m", "start")
    git(macs.project, "checkout", "-q", "-b", "topic")
    (macs.w1 / "claude.json").write_text(json.dumps({"clone": str(macs.clone), "plugins": [
        {"id": versions.SERIAL_PLUGIN, "version": "2.0.0", "scope": "project", "projectPath": str(macs.project),
         "installPath": "/x", "enabled": True}]}))
    (macs.w1 / ".claude" / "plugins").mkdir(parents=True)
    (macs.w1 / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps(
        {"serial-build-harness": {"source": {"source": "github", "repo": "o/r"}, "installLocation": str(macs.clone)}}))
    return macs


def script(m, mode, want="1.0.0", cut=-1, how="before"):
    """CLONE_SH as fix.py runs it on w1, cut off at the given call of git, claude or mv."""
    bin_ = m.root / "cut-bin"
    bin_.mkdir(exist_ok=True)
    for name in ("git", "claude", "mv"):
        (bin_ / name).write_text(WRAP.replace("{real}", shutil.which(name)))
        (bin_ / name).chmod(0o755)
    (m.root / "count").write_text("0")
    env = {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "HOME": str(m.w1), "MODE": mode, "WANT": want,
           "CLONE": str(m.clone), "NAME": "serial-build", "ID": versions.SERIAL_PLUGIN, "SCOPE": "project",
           "PROJECT": str(m.project), "COUNT": str(m.root / "count"), "CUT": str(cut), "HOW": how}
    res = subprocess.run(["sh", "-s"], input=fix.CLONE_SH.encode(), env=env, cwd=m.w1, capture_output=True,
                         start_new_session=True)
    return res, int((m.root / "count").read_text())


def installed(m):
    return json.loads((m.w1 / "claude.json").read_text())["plugins"][0]["version"]


def in_place(m):
    return (git(m.clone, "rev-parse", "--abbrev-ref", "HEAD"), git(m.clone, "status", "--porcelain"),
            git(m.project, "rev-parse", "--abbrev-ref", "HEAD"), os.path.exists(m.clone / ".git" / "fleet-put-back"))


HOME = ("main", "", "topic", False)


@pytest.mark.parametrize("how", ["during", "after"])  # after one call is before the next
@pytest.mark.parametrize("again", ["put", "restore"])
def test_a_put_back_cut_off_at_any_call_is_repaired_by_the_next(plugin, how, again):
    res, calls = script(plugin, "put")
    assert res.returncode == 0 and installed(plugin) == "1.0.0" and in_place(plugin) == HOME
    for cut in range(calls):
        res, _ = script(plugin, "put", cut=cut, how=how)
        assert res.returncode == -9
        res, _ = script(plugin, again)
        assert res.returncode == 0, (cut, res.stderr)
        assert in_place(plugin) == HOME, cut
        if again == "put":
            assert installed(plugin) == "1.0.0"


@pytest.mark.parametrize("next_", ["pin", "unpin", "fix"])
def test_every_command_repairs_a_put_back_that_was_cut_off(plugin, next_):
    _, calls = script(plugin, "put")
    script(plugin, "put", want="2.0.0")
    for cut in range(calls):  # up to the first cut that leaves the clone off its branch
        script(plugin, "put", cut=cut)
        if in_place(plugin)[0] != "main":
            break
    assert in_place(plugin)[0] == "HEAD"
    if next_ == "unpin":
        fix.save_held({f"w1|serial-build|{plugin.project}": {"version": "1.0.0"}})
    if next_ == "fix":
        state = json.loads((plugin.w1 / "claude.json").read_text())
        state["plugins"][0]["version"] = "1.0.0"
        (plugin.w1 / "claude.json").write_text(json.dumps(state))
    how = {"pin": {"fix": False, "pin": "serial-build=1.0.0"}, "unpin": {"fix": False, "unpin": "serial-build"}, "fix": {}}
    assert fix.run(args(only="w1", **how[next_]), up=None) == 0
    assert in_place(plugin) == HOME
    assert next_ == "unpin" or installed(plugin) == {"pin": "1.0.0", "fix": "2.0.0"}[next_]


@pytest.mark.parametrize("trouble", ["no such version", "not a git folder", "a git folder around it", "not listed"])
def test_a_put_back_that_cannot_work_moves_nothing(plugin, trouble):
    want = "9.9.9" if trouble == "no such version" else "1.0.0"
    if trouble in ("not a git folder", "a git folder around it"):
        shutil.move(plugin.clone / ".git", plugin.root / "gone")
    if trouble == "a git folder around it":  # a home folder kept in git, say
        subprocess.run(["git", "init", "-q", "-b", "main", str(plugin.root)], check=True)
        git(plugin.root, "add", "clone")
        git(plugin.root, "commit", "-qm", "everything")
        git(plugin.root, "checkout", "-q", "-b", "mine")
    if trouble == "not listed":
        (plugin.clone / ".claude-plugin" / "marketplace.json").write_text('{"plugins": []}')
        git(plugin.clone, "commit", "-qam", "dropped")
    res, _ = script(plugin, "put", want=want)
    assert res.returncode != 0 and installed(plugin) == "2.0.0"
    if trouble == "a git folder around it":
        assert git(plugin.root, "rev-parse", "--abbrev-ref", "HEAD") == "mine"
    elif trouble != "not a git folder":
        assert in_place(plugin) == HOME


def test_a_clone_on_no_branch_goes_back_to_its_commit(plugin):
    git(plugin.clone, "checkout", "-q", "--detach")
    at = git(plugin.clone, "rev-parse", "HEAD")
    assert script(plugin, "put")[0].returncode == 0
    assert installed(plugin) == "1.0.0" and git(plugin.clone, "rev-parse", "HEAD") == at


@pytest.mark.parametrize("state,moved", [("clean main", True), ("topic branch", False), ("no branch", False),
                                         ("own commit on main", False), ("no upstream", False), ("uncommitted", False)])
def test_fleets_checkout_is_put_back_only_from_a_clean_main_its_upstream_has(macs, monkeypatch, capsys, state, moved):  # noqa: F811
    origin, checkout = macs.root / "origin", macs.root / "checkout"
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)

    def commit(root, text):
        (root / "file").write_text(text)
        git(root, "add", "-A")
        git(root, "commit", "-qm", text)

    commit(origin, "1.0.0")
    subprocess.run(["git", "clone", "-q", str(origin), str(checkout)], check=True)
    commit(origin, "2.0.0")
    monkeypatch.setattr(config, "ROOT", checkout)
    row = versions.Row(ME, "fleet", "", "1.0.0", "2.0.0", "behind")
    old = git(checkout, "rev-parse", "HEAD")
    assert fix.pull_fleet(row)["status"] == "done"
    if state == "topic branch":
        git(checkout, "checkout", "-q", "-b", "topic")
    elif state == "no branch":
        git(checkout, "checkout", "-q", "--detach")
    elif state == "own commit on main":
        commit(checkout, "mine")
    elif state == "no upstream":
        git(checkout, "branch", "--unset-upstream")
    elif state == "uncommitted":
        (checkout / "file").write_text("half done")
    before = git(checkout, "rev-parse", "HEAD")
    monkeypatch.setattr(versions, "checkout_row", lambda: versions.Row(ME, "fleet", "", "2.0.0", "2.0.0", "current"))
    rc = fix.run(args(fix=False, pin="fleet=1.0.0", only="this-mac"), up=None)
    assert git(checkout, "rev-parse", "HEAD") == (old if moved else before), capsys.readouterr().out
    assert rc == (0 if moved else 1) and bool(versions.held()) is moved
    assert (checkout / "file").read_text() == {"clean main": "1.0.0", "own commit on main": "mine",
                                               "uncommitted": "half done"}.get(state, "2.0.0")
