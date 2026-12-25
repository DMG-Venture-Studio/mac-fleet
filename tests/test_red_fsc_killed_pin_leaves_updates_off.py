"""A `--pin` killed right after it turned automatic updates off: pinning again and unpinning turns them back on."""

import json
import shutil

from fleet_lib import fix
from test_fix import args, macs, make_mac  # noqa: F401 - macs is the fixture

# Runs the real perl; after the edit that turns updates off, kills the fix's child (this script's shell's parent), once.
PERL = """#!/bin/sh
"{perl}" "$@"
rc=$?
case "$*" in *noauto*)
  if [ -e "$HOME/kill-once" ]; then
    rm "$HOME/kill-once"
    kill -9 "$(/bin/ps -o ppid= -p "$PPID" | tr -d ' ')"
  fi ;;
esac
exit $rc
"""


def test_automatic_updates_come_back_after_an_interrupted_pin(macs):  # noqa: F811
    make_mac(macs.w1, version="2.0.0")
    perl = macs.root / "bin" / "perl"
    perl.write_text(PERL.format(perl=shutil.which("perl", path="/usr/bin:/bin:/usr/local/bin")))
    perl.chmod(0o755)
    (macs.w1 / "kill-once").write_text("")
    assert fix.run(args(fix=False, pin="claude-code=1.0.0", only="w1"), up=None) == 1  # killed midway
    assert not (macs.w1 / "kill-once").exists()

    assert fix.run(args(fix=False, pin="claude-code=1.0.0", only="w1"), up=None) == 0
    assert fix.run(args(fix=False, unpin="claude-code", only="w1"), up=None) == 0
    settings = json.loads((macs.w1 / ".claude" / "settings.json").read_text())
    assert not settings.get("env", {}).get("DISABLE_AUTOUPDATER"), \
        "nothing is pinned, but Claude Code's automatic updates stay off on w1 for good"
