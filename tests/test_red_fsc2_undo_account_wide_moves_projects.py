"""The undo printed for an account-wide serial-build puts that install back, and leaves a project's own install alone."""

import json
import shlex

from fleet_lib import cli, versions
from test_fix import doctor_fix, macs  # noqa: F401 - macs is the fixture
from test_pin_holds import install, installed, two  # noqa: F401 - two is a fixture


def test_the_undo_for_the_account_leaves_a_projects_own_install_alone(two, capsys):  # noqa: F811
    install(two, "w1", "user")
    state = two.w1 / "claude.json"
    d = json.loads(state.read_text())
    d["plugins"] = [
        {"id": versions.SERIAL_PLUGIN, "version": "1.0.0", "installPath": "/x", "scope": "user"},
        {"id": versions.SERIAL_PLUGIN, "version": "2.0.0", "installPath": "/x", "scope": "project", "projectPath": str(two.a)}]
    state.write_text(json.dumps(d))
    assert doctor_fix(only="w1") == 0
    assert installed(two, "w1") == ["2.0.0", "2.0.0"]
    undos = [x.partition("undo: fleet ")[2] for x in capsys.readouterr().out.splitlines()
             if "undo: fleet " in x and "--pin serial-build=" in x]
    assert len(undos) == 1  # only the account's install was behind
    assert cli.main([*shlex.split(undos[0]), "--yes"]) == 0
    assert installed(two, "w1") == ["1.0.0", "2.0.0"], f"`fleet {undos[0]}` was printed for the account's install only"
