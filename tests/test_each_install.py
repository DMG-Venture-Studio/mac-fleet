"""One plugin can be installed several times on a Mac, once per scope: a plan, a result, an undo and a pin are about one."""

import itertools
import json
import shlex

import pytest

from fleet_lib import cli, config, fix, versions
from test_fix import ME, doctor_fix, macs  # noqa: F401 - macs is the fixture
from test_pin_holds import install, pin, two  # noqa: F401 - two is a fixture

SCOPES = ("user", "managed", "project", "local")
SETS = [s for n in (2, 4) for s in itertools.combinations(SCOPES, n)]


def put(m, mac, scopes, behind):
    """serial-build once per scope, the project's ones in one folder; 1.0.0 where `behind`, else 2.0.0."""
    install(m, mac, "user")
    state = m.homes[mac] / "claude.json"
    d = json.loads(state.read_text())
    d["plugins"] = [{"id": versions.SERIAL_PLUGIN, "version": "1.0.0" if s in behind else "2.0.0", "installPath": "/x",
                     "scope": s, **({"projectPath": str(m.a)} if s in ("project", "local") else {})} for s in scopes]
    state.write_text(json.dumps(d))


def there(m, mac) -> dict:
    return {p["scope"]: p["version"] for p in json.loads((m.homes[mac] / "claude.json").read_text())["plugins"]}


@pytest.mark.parametrize("mac,scopes", [(ME, SETS[0]), (ME, SCOPES), *(("w1", s) for s in SETS)])
def test_every_install_that_is_behind_gets_its_own_line_and_result(two, capsys, mac, scopes):  # noqa: F811
    put(two, mac, scopes, scopes)
    assert doctor_fix(only="this-mac" if mac == ME else mac) == 0
    out = capsys.readouterr().out
    assert there(two, mac) == dict.fromkeys(scopes, "2.0.0"), out
    planned = [x for x in out.splitlines() if "serial-build" in x and x.endswith("1.0.0 → 2.0.0")]
    done = [x for x in out.splitlines() if x.startswith("  updated  serial-build")]
    assert len(set(planned)) == len(set(done)) == len(scopes), out


@pytest.mark.parametrize("scope", SCOPES)
def test_a_pin_holds_its_own_install_only(two, scope):  # noqa: F811
    """Each install's pin, read back from held.json and let go, is that install's alone."""
    put(two, "w1", SCOPES, ())
    rows = {r.scope: r for r in fix.current_rows(config.load(), {"w1"}) if r.item == "serial-build"}
    row = rows[scope]
    assert versions.key_parts(versions.row_key(row))[3] == scope and len({versions.row_key(r) for r in rows.values()}) == 4
    assert fix.run_step({"do": "pin", "row": row.__dict__, "want": "1.0.0"}, None)["status"] == "done"
    want = {**dict.fromkeys(SCOPES, "2.0.0"), scope: "1.0.0"}
    assert there(two, "w1") == want
    doctor_fix(only="w1")
    assert there(two, "w1") == want
    states = {r.scope: r.state for r in fix.current_rows(config.load(), {"w1"}) if r.item == "serial-build"}
    assert states == {s: "pinned" if s == scope else "current" for s in SCOPES}
    assert pin("w1", unpin="serial-build") == 0 and versions.held() == {}


@pytest.mark.parametrize("mac,scopes,behind", [
    *((ME, SCOPES, (s,)) for s in ("user", "local")), *(("w1", SCOPES, (s,)) for s in SCOPES), (ME, SCOPES, SCOPES),
    *(("w1", s, s) for s in SETS)])
def test_each_undo_and_its_unpin_name_one_install(two, capsys, mac, scopes, behind):  # noqa: F811
    put(two, mac, scopes, behind)
    assert doctor_fix(only="this-mac" if mac == ME else mac) == 0
    undos = [x.partition("undo: fleet ")[2] for x in capsys.readouterr().out.splitlines() if "--pin serial-build=" in x]
    assert len(undos) == len(behind)
    now = there(two, mac)
    for line in undos:
        assert cli.main([*shlex.split(line), "--yes"]) == 0, line
        after = there(two, mac)
        moved = [s for s in after if after[s] != now[s]]
        assert len(moved) == 1 and after[moved[0]] == "1.0.0", line
        now = after
    assert now == {s: "1.0.0" if s in behind else "2.0.0" for s in scopes}
    for n, line in enumerate(undos, 1):  # the same options let just that one go
        assert cli.main(["doctor", "--unpin", "serial-build", *shlex.split(line)[3:]]) == 0
        assert len(versions.held()) == len(behind) - n, line
