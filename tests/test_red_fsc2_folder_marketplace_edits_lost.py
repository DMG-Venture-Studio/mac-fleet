"""A marketplace added from a folder is the user's own working folder: `--fix` never discards what they are writing there."""

import json
import subprocess

from fleet_lib import versions
from test_fix import doctor_fix, macs, make_mac  # noqa: F401 - macs is the fixture


def git(root, *a, ok=True):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=ok,
                          capture_output=True, text=True)


def test_uncommitted_work_in_a_folder_marketplace_survives_two_fixes(macs, capsys):  # noqa: F811
    folder = macs.root / "my-checkout"
    (folder / ".claude-plugin").mkdir(parents=True)
    (folder / "plugin" / ".claude-plugin").mkdir(parents=True)
    (folder / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": "fleet", "source": "./plugin"}]}))
    (folder / "plugin" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "fleet", "version": "2.0.0"}))
    notes = folder / "notes.txt"
    notes.write_text("start\n")
    subprocess.run(["git", "init", "-q", "-b", "main", str(folder)], check=True)
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "start")
    git(folder, "checkout", "-q", "-b", "topic")
    notes.write_text("topic\n")
    git(folder, "commit", "-qam", "topic")
    git(folder, "checkout", "-q", "main")
    notes.write_text("main\n")
    git(folder, "commit", "-qam", "main")

    make_mac(macs.main, version="2.0.0", plugin="1.0.0", lane=False)
    (macs.main / ".claude" / "plugins").mkdir(parents=True)
    (macs.main / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps({"mac-fleet": {
        "source": {"source": "directory", "path": str(folder)}, "installLocation": str(folder)}}))
    assert versions.read(versions.config.DRIVER).markets["mac-fleet"]["source"] == "directory"

    # The first fix runs while a merge there has a conflict to resolve.
    assert git(folder, "merge", "topic", ok=False).returncode != 0
    doctor_fix(only="this-mac")
    notes.write_text("both\n")
    git(folder, "commit", "-qam", "merged")

    # The second runs while the user has work they have not committed yet.
    notes.write_text("both, and an hour of new work\n")
    doctor_fix(only="this-mac")
    assert notes.read_text() == "both, and an hour of new work\n", capsys.readouterr().out
