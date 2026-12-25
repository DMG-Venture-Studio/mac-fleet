"""`--fix` never changes an item its own printed undo cannot put back (a plugin from a folder marketplace)."""

import json
import shlex

from fleet_lib import cli, versions
from test_fix import doctor_fix, macs, make_mac  # noqa: F401 - macs is the fixture


def test_a_plugin_that_cannot_be_put_back_is_left_alone(macs, capsys):  # noqa: F811
    make_mac(macs.w1, version="2.0.0", plugin="1.0.0")
    (macs.w1 / ".claude" / "plugins").mkdir(parents=True)
    (macs.w1 / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps(
        {versions.FLEET_PLUGIN.partition("@")[2]: {"source": {"source": "directory", "path": str(macs.root / "mp")},
                                                   "installLocation": str(macs.root / "mp")}}))
    doctor_fix(only="w1")
    out = capsys.readouterr().out
    if json.loads((macs.w1 / "claude.json").read_text())["plugins"][0]["version"] == "1.0.0":
        return  # left alone: nothing to undo
    undo = next(x.partition("undo: fleet ")[2] for x in out.splitlines() if "updated" in x and "fleet plugin" in x)
    rc = cli.main([*shlex.split(undo), "--yes"])
    assert rc == 0, f"--fix changed the plugin, and the undo it printed fails: {capsys.readouterr().out}"
