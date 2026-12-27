"""A project can hold two installs of one plugin, the committed one and a person's own: `--fix` updates both."""

import json

from fleet_lib import versions
from test_fix import doctor_fix, macs  # noqa: F401 - macs is the fixture
from test_pin_holds import install, installed, two  # noqa: F401 - two is a fixture


def test_both_installs_in_one_project_are_updated(two, capsys):  # noqa: F811
    install(two, "w1", "project")
    state = two.w1 / "claude.json"
    d = json.loads(state.read_text())
    d["plugins"] = [{"id": versions.SERIAL_PLUGIN, "version": "1.0.0", "installPath": "/x", "scope": scope,
                     "projectPath": str(two.a)} for scope in ("project", "local")]
    state.write_text(json.dumps(d))
    doctor_fix(only="w1")
    out = capsys.readouterr().out
    assert installed(two, "w1") == ["2.0.0", "2.0.0"], out
