"""A project whose committed settings update serial-build by themselves (as this repository's do): the pin is refused,
because the next automatic update would undo it (decision pin-changes-claude-settings)."""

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


def test_a_pin_the_projects_own_settings_would_undo_is_refused(macs, capsys):  # noqa: F811
    (macs.root / "bin" / "claude").write_text(CLAUDE)
    clone = macs.root / "clone"
    # Inside the clone, so that where the put-back runs git makes no difference here: another test's subject.
    project = clone / "proj"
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

    source = {"source": "github", "repo": "o/serial-build-harness"}
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text(json.dumps(
        {"enabledPlugins": {versions.SERIAL_PLUGIN: True},
         "extraKnownMarketplaces": {"serial-build-harness": {"source": source, "autoUpdate": True}}}))
    (macs.main / "claude.json").write_text(json.dumps({"clone": str(clone), "plugins": [
        {"id": versions.SERIAL_PLUGIN, "version": "2.0.0", "scope": "project", "projectPath": str(project),
         "installPath": "/x", "enabled": True}]}))
    (macs.main / ".claude" / "plugins").mkdir(parents=True)
    (macs.main / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps(
        {"serial-build-harness": {"source": source, "installLocation": str(clone)}}))

    rc = fix.run(args(fix=False, pin="serial-build=1.0.0", only="this-mac"), up=None)
    out = capsys.readouterr().out
    assert rc == 1 and "autoUpdate" in out, f"accepted, though {project.name}'s settings update it again:\n{out}"
    assert json.loads((macs.main / "claude.json").read_text())["plugins"][0]["version"] == "2.0.0"
