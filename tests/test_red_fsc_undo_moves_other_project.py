"""The undo `--fix` prints for one project's serial-build puts that project back, and leaves the other project alone."""

import json
import shlex
import subprocess

from fleet_lib import cli, versions
from test_fix import doctor_fix, macs  # noqa: F401 - macs is the fixture

# Installs are per project, and an update installs what the marketplace's clone has checked out.
CLAUDE = r"""#!/usr/bin/env python3
import json, os, sys
state = os.environ["HOME"] + "/claude.json"
d = json.load(open(state))
a = sys.argv[1:]
here = os.path.realpath(os.getcwd())
if a[:1] == ["--version"]:
    print(d["version"] + " (Claude Code)")
elif a == ["plugin", "list", "--json"]:
    print(json.dumps([{**p, "enabled": os.path.realpath(p["projectPath"]) == here} for p in d["plugins"]]))
elif a[:2] == ["plugin", "update"]:
    v = json.load(open(d["clone"] + "/p/.claude-plugin/plugin.json"))["version"]
    for p in d["plugins"]:
        if os.path.realpath(p["projectPath"]) == here:
            p["version"] = v
    json.dump(d, open(state, "w"))
"""


def marketplace(root):
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
    (root / ".claude-plugin").mkdir(parents=True)
    (root / "p" / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": "serial-build-harness", "plugins": [{"name": "serial-build", "source": "./p"}]}))
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    for v in ("1.0.0", "1.5.0", "2.0.0"):
        (root / "p" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "serial-build", "version": v}))
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", v], check=True)


def test_the_undo_for_one_project_leaves_the_other_alone(macs, capsys):  # noqa: F811
    (macs.root / "bin" / "claude").write_text(CLAUDE)
    clone = macs.root / "clone"
    # Inside the clone, so that where the put-back runs git makes no difference here: another test's subject.
    a, b = clone / "proj-a", clone / "proj-b"
    marketplace(clone)
    a.mkdir()
    b.mkdir()
    (macs.w1 / "claude.json").write_text(json.dumps({"version": "2.0.0", "clone": str(clone), "plugins": [
        {"id": versions.SERIAL_PLUGIN, "version": v, "scope": "project", "projectPath": str(p), "installPath": "/x"}
        for p, v in ((a, "1.0.0"), (b, "1.5.0"))]}))
    (macs.w1 / ".claude" / "plugins").mkdir(parents=True)
    (macs.w1 / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps(
        {"serial-build-harness": {"source": {"source": "github", "repo": "o/r"}, "installLocation": str(clone)}}))

    def installed():
        return [p["version"] for p in json.loads((macs.w1 / "claude.json").read_text())["plugins"]]

    assert doctor_fix(only="w1") == 0
    out = capsys.readouterr().out
    assert installed() == ["2.0.0", "2.0.0"]
    undo = next(x.partition("undo: fleet ")[2] for x in out.splitlines() if "updated" in x and f"in {a} " in x)
    rc = cli.main([*shlex.split(undo), "--yes"])
    assert installed() == ["1.0.0", "2.0.0"], f"`fleet {undo}` was printed for {a.name} only"
    assert rc == 0
