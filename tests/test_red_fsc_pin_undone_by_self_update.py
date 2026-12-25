"""Claude Code updates itself while `--pin` puts an older version back: the pinned version is the one that stays."""

from test_fix import CLAUDE, args, claude_version, macs, make_mac  # noqa: F401 - macs is the fixture

from fleet_lib import fix

# While automatic updates are on, the background updater moves an older version on right after anyone has looked.
UPDATER = r"""
if a[:1] == ["--version"]:
    try:
        off = json.load(open(home + "/.claude/settings.json"))["env"]["DISABLE_AUTOUPDATER"]
    except (OSError, KeyError, ValueError):
        off = ""
    if not off:
        d["version"] = "2.0.0"
        save()
"""


def test_the_pinned_version_is_the_one_left_installed(macs, capsys):  # noqa: F811
    make_mac(macs.w1, version="2.0.0")
    (macs.root / "bin" / "claude").write_text(CLAUDE + UPDATER)
    rc = fix.run(args(fix=False, pin="claude-code=1.0.0", only="w1"), up=None)
    out = capsys.readouterr().out
    assert rc != 0 or claude_version(macs.w1) == "1.0.0", \
        f"reported pinned to 1.0.0, but {claude_version(macs.w1)} is installed:\n{out}"
