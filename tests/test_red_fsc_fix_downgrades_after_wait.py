"""Claude Code updates itself while `--fix` waits for a lane: the fix must not install the older version it planned."""

import json
import threading

from fleet_lib import lanes, versions
from test_fix import claude_version, doctor_fix, lease, macs  # noqa: F401 - macs is the fixture


def test_a_version_that_moved_on_during_the_wait_is_not_put_back(macs, monkeypatch, capsys):  # noqa: F811
    latest = ["2.0.0"]
    monkeypatch.setattr(versions, "claude_latest", lambda channel, timeout=8: (latest[0], ""))
    lease()

    def released_and_self_updated():
        latest[0] = "3.0.0"
        state = macs.w1 / "claude.json"
        state.write_text(json.dumps({**json.loads(state.read_text()), "version": "3.0.0"}))
        lanes._path("l1").unlink()

    t = threading.Timer(1.0, released_and_self_updated)
    t.start()
    doctor_fix(wait_max="60s", only="w1")
    t.join()
    assert claude_version(macs.w1) == "3.0.0", f"--fix installed an older Claude Code:\n{capsys.readouterr().out}"
