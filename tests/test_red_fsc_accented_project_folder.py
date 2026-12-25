"""A project folder with an accent in its name is updated like any other."""

import json

from fleet_lib import versions
from test_fix import doctor_fix, macs  # noqa: F401 - macs is the fixture


def test_a_plugin_in_an_accented_folder_is_updated(macs, capsys):  # noqa: F811
    project = macs.root / "caf\u00e9"
    project.mkdir()
    (macs.w1 / "claude.json").write_text(json.dumps({"version": "2.0.0", "market": "2.0.0", "plugins": [
        {"id": versions.SERIAL_PLUGIN, "version": "1.0.0", "scope": "project", "projectPath": str(project),
         "installPath": "/x"}]}))
    doctor_fix(only="w1")
    now = json.loads((macs.w1 / "claude.json").read_text())["plugins"][0]["version"]
    assert now == "2.0.0", f"serial-build there can't be updated:\n{capsys.readouterr().out}"
