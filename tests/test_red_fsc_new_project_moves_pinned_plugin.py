"""serial-build installed for the whole account and pinned: adding a project to fleet.toml must not let `--fix` move it."""

import json
import subprocess

from fleet_lib import fix, versions
from fleet_lib import worker_setup as ws
from test_fix import args, doctor_fix, macs  # noqa: F401 - macs is the fixture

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


def test_a_pinned_account_wide_plugin_stays_put_when_a_project_is_added(macs, monkeypatch, capsys):  # noqa: F811
    (macs.root / "bin" / "claude").write_text(CLAUDE)
    clone, new = macs.root / "clone", macs.root / "new-project"
    new.mkdir()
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
    (macs.main / "claude.json").write_text(json.dumps({"clone": str(clone), "plugins": [
        {"id": versions.SERIAL_PLUGIN, "version": "2.0.0", "scope": "user", "installPath": "/x", "enabled": True}]}))
    (macs.main / ".claude" / "plugins").mkdir(parents=True)
    (macs.main / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps(
        {"serial-build-harness": {"source": {"source": "github", "repo": "o/r"}, "installLocation": str(clone)}}))

    def installed():
        return json.loads((macs.main / "claude.json").read_text())["plugins"][0]["version"]

    projects: list[ws.Repo] = []
    monkeypatch.setattr(ws, "configured", lambda cfg: list(projects))
    assert fix.run(args(fix=False, pin="serial-build=1.0.0", only="this-mac"), up=None) == 0
    assert installed() == "1.0.0"
    projects.append(ws.Repo("new", new, False))
    doctor_fix(only="this-mac")
    assert installed() == "1.0.0", f"--fix moved a pinned plugin:\n{capsys.readouterr().out}"
