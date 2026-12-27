"""A pinned item whose installed version is no longer the pinned one: the doctor says which version was pinned."""

import json
from dataclasses import asdict

from fleet_lib import config, fix
from test_fix import args, macs, make_mac  # noqa: F401 - macs is the fixture


def test_a_pin_that_no_longer_holds_does_not_read_as_held(macs):  # noqa: F811
    make_mac(macs.w1, version="2.0.0")
    assert fix.run(args(fix=False, pin="claude-code=1.0.0", only="w1"), up=None) == 0
    state = macs.w1 / "claude.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "version": "3.0.0"}))  # `claude update` by hand there
    row = next(r for r in fix.current_rows(config.load(), {"w1"}) if r.item == "claude-code")
    assert row.version == "3.0.0"
    assert row.state != "pinned" or "1.0.0" in json.dumps(asdict(row)), \
        f"3.0.0 is shown as the pinned version; 1.0.0 was pinned: {asdict(row)}"
