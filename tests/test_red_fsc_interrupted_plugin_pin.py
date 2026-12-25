"""A plugin's put-back cut off halfway (the worker restarts): running it again works."""

import json
import subprocess

from fleet_lib import fix, versions
from test_fix import args, macs  # noqa: F401 - macs is the fixture

# An update installs what the marketplace's clone has checked out; `cut` ends the shell running it, as a restart does.
CLAUDE = r"""#!/usr/bin/env python3
import json, os, signal, sys
home = os.environ["HOME"]
d = json.load(open(home + "/claude.json"))
a = sys.argv[1:]
if a[:1] == ["--version"]:
    print("2.0.0 (Claude Code)")
elif a == ["plugin", "list", "--json"]:
    print(json.dumps(d["plugins"]))
elif a[:2] == ["plugin", "update"]:
    if os.path.exists(home + "/cut"):
        os.unlink(home + "/cut")
        os.kill(os.getppid(), signal.SIGKILL)
        sys.exit(1)
    d["plugins"][0]["version"] = json.load(open(d["clone"] + "/p/.claude-plugin/plugin.json"))["version"]
    json.dump(d, open(home + "/claude.json", "w"))
"""


def test_a_put_back_works_again_after_it_was_cut_off(macs, capsys):  # noqa: F811
    (macs.root / "bin" / "claude").write_text(CLAUDE)
    clone = macs.root / "clone"
    (clone / ".claude-plugin").mkdir(parents=True)
    (clone / "p" / ".claude-plugin").mkdir(parents=True)
    (clone / ".claude-plugin" / "marketplace.json").write_text(json.dumps({"plugins": [{"name": "fleet", "source": "./p"}]}))
    subprocess.run(["git", "init", "-q", "-b", "main", str(clone)], check=True)
    git = ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t"]
    for v in ("1.0.0", "2.0.0"):
        (clone / "p" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "fleet", "version": v}))
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", v], check=True)
    (macs.w1 / "claude.json").write_text(json.dumps({"clone": str(clone), "plugins": [
        {"id": versions.FLEET_PLUGIN, "version": "2.0.0", "scope": "user", "installPath": "/x", "enabled": True}]}))
    (macs.w1 / ".claude" / "plugins").mkdir(parents=True)
    (macs.w1 / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps(
        {"mac-fleet": {"source": {"source": "github", "repo": "o/r"}, "installLocation": str(clone)}}))

    (macs.w1 / "cut").write_text("")
    assert fix.run(args(fix=False, pin="fleet-plugin=1.0.0", only="w1"), up=None) == 1
    assert not (macs.w1 / "cut").exists()
    capsys.readouterr()
    rc = fix.run(args(fix=False, pin="fleet-plugin=1.0.0", only="w1"), up=None)
    assert rc == 0, f"the interrupted put-back can never be repeated: {capsys.readouterr().out}"
    assert json.loads((macs.w1 / "claude.json").read_text())["plugins"][0]["version"] == "1.0.0"
