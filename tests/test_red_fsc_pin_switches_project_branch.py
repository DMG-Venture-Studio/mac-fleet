"""Putting a project's serial-build back leaves that project's checkout on its branch, and the marketplace on its own."""

import json
import subprocess

from fleet_lib import fix, versions
from test_fix import args, macs  # noqa: F401 - macs is the fixture

CLAUDE = r"""#!/usr/bin/env python3
import json, os, sys
state = os.environ["HOME"] + "/claude.json"
d = json.load(open(state))
a = sys.argv[1:]
if a[:1] == ["--version"]:
    print("2.0.0 (Claude Code)")
elif a == ["plugin", "list", "--json"]:
    print(json.dumps(d["plugins"]))
elif a[:2] == ["plugin", "update"]:
    d["plugins"][0]["version"] = json.load(open(d["clone"] + "/p/.claude-plugin/plugin.json"))["version"]
    json.dump(d, open(state, "w"))
"""


def git(root, *a):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                          capture_output=True, text=True).stdout.strip()


def test_a_project_stays_on_its_branch_when_its_plugin_is_put_back(macs, capsys):  # noqa: F811
    (macs.root / "bin" / "claude").write_text(CLAUDE)
    clone, project = macs.root / "clone", macs.root / "proj"
    (clone / ".claude-plugin").mkdir(parents=True)
    (clone / "p" / ".claude-plugin").mkdir(parents=True)
    (clone / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": "serial-build", "source": "./p"}]}))
    subprocess.run(["git", "init", "-q", "-b", "main", str(clone)], check=True)
    for v in ("1.0.0", "2.0.0"):
        (clone / "p" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "serial-build", "version": v}))
        git(clone, "add", "-A")
        git(clone, "commit", "-qm", v)
    subprocess.run(["git", "init", "-q", "-b", "main", str(project)], check=True)
    git(project, "commit", "-q", "--allow-empty", "-m", "start")
    git(project, "checkout", "-q", "-b", "topic")
    (macs.w1 / "claude.json").write_text(json.dumps({"clone": str(clone), "plugins": [
        {"id": versions.SERIAL_PLUGIN, "version": "2.0.0", "scope": "project", "projectPath": str(project),
         "installPath": "/x", "enabled": True}]}))
    (macs.w1 / ".claude" / "plugins").mkdir(parents=True)
    (macs.w1 / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps(
        {"serial-build-harness": {"source": {"source": "github", "repo": "o/r"}, "installLocation": str(clone)}}))

    fix.run(args(fix=False, pin="serial-build=1.0.0", only="w1"), up=None)
    on = {"project": git(project, "rev-parse", "--abbrev-ref", "HEAD"),
          "marketplace": git(clone, "rev-parse", "--abbrev-ref", "HEAD")}
    assert on == {"project": "topic", "marketplace": "main"}, capsys.readouterr().out
