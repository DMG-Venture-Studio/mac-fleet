"""Fleet runs git only in a marketplace clone Claude Code made: any other folder is the user's, and stays byte for byte."""

import json
import subprocess

import pytest

from fleet_lib import fix
from test_fix import ME, args, macs  # noqa: F401 - macs is the fixture
from test_undo_just_that import git, markets, old  # noqa: F401 - old is a fixture

RUNS = {"fix": {}, "pin": {"fix": False, "pin": "serial-build=1.0.0"}, "unpin": {"fix": False, "unpin": "serial-build"}}


def everything(folder) -> dict:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.mark.parametrize("mac,source", [(ME, "directory"), ("w1", "directory"), ("w1", "file"), (ME, "url"), (ME, "")])
@pytest.mark.parametrize("run", RUNS)
def test_a_folder_claude_code_did_not_clone_is_never_touched(old, mac, source, run):  # noqa: F811
    folder, plugin_json = old.clone, old.clone / "p" / ".claude-plugin" / "plugin.json"
    one = {"source": {"source": source, "path": str(folder)}, "installLocation": str(folder)}
    markets(old.homes[mac], {"mac-fleet": one, "serial-build-harness": one})
    git(folder, "checkout", "-q", "-b", "topic", "HEAD~1")
    git(folder, "commit", "-q", "--allow-empty", "-m", "topic")
    (folder / "notes.txt").write_text("topic\n")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "notes")
    git(folder, "checkout", "-q", "main")
    (folder / "notes.txt").write_text("main\n")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "notes")

    def untouched(why):
        before = everything(folder)
        for _ in range(2):  # the second run is the one that would repair what the first left
            if run == "unpin":
                fix.save_held({f"{mac}|serial-build|{old.a}": {"version": "1.0.0"}})
            fix.run(args(only="this-mac" if mac == ME else mac, **RUNS[run]), up=None)
            assert everything(folder) == before, why

    untouched("clean")
    plugin_json.write_text('{"version": "3.0.0"}')
    untouched("uncommitted work")
    (folder / ".git" / "fleet-put-back").write_text("main\n")
    untouched("uncommitted work and the note of a run cut off")
    (folder / ".git" / "fleet-put-back").unlink()
    git(folder, "checkout", "-q", "--", ".")
    assert subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", "merge", "topic"],
                          capture_output=True).returncode != 0
    untouched("a merge with a conflict")
