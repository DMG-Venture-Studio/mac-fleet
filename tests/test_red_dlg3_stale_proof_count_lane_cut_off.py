"""Red: `tests/proof_stale_lanes.sh` interrupted during its last check leaves a lane on the worker.

The proof starts its sleeper in a session of its own, so a closed terminal or a kill of the process group cannot
end that start half-way. Its count check, an attached `fleet exec` on a real worker, is started plainly: the signal
ends `fleet exec` too, which only stops and cleans its lane on Ctrl-C, and the script's cleanup knows nothing of it.
"""

import json
import os
import signal

import pytest

from test_proof_detach_interrupted import _HEAD, _interrupt

LEASES = json.dumps([{"id": "job-sleeper", "state": "lost", "lost_why": "worker rebooted"},
                     {"id": "proof-unknown", "state": "lost", "lost_why": "lane missing on host"}])

# The attached exec writes `count ended` once it is over; one cut off by a signal never does.
FLEET = _HEAD + rf"""case "$*" in
  "status --json") echo '{{"workers": [{{"name": "w1", "online": true, "lanes_free": 3}}]}}' ;;
  "probe --json") echo '[{{"name": "w1", "boot_ts": 1700000000}}]' ;;
  "lanes --all --json") echo '{LEASES}' ;;
  "exec --detach"*) echo job-sleeper ;;
  *count.sh*)
    : >"$here/starting"
    HOLD
    echo 'count ended' >>"$here/calls"
    printf 'no-session 0\nalive 1\nstopped 1\n' ;;
esac
exit 0
"""


@pytest.mark.parametrize("sig", [signal.SIGHUP, signal.SIGTERM], ids=["terminal-closed", "group-term"])
def test_the_count_lane_is_ended_or_stopped(tmp_path, sig):
    state = tmp_path / "state"
    (state / "hosts").mkdir(parents=True)
    (state / "known.json").write_text("{}")
    (state / "hosts" / "w1.json").write_text("{}")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "uv").write_text(f"""#!/bin/sh
case "$*" in
  *config.STATE*) echo "{state}" ;;
  *cpus_by_host*) if [ -e "{tmp_path}/asked" ]; then echo 0; else : >"{tmp_path}/asked"; echo 2; fi ;;
esac
""")
    (bin_ / "uv").chmod(0o755)
    calls = _interrupt(tmp_path, "proof_stale_lanes.sh", FLEET, sig, True, PATH=f"{bin_}:{os.environ['PATH']}")
    assert any("count.sh" in c for c in calls), calls
    stopped = [c for c in calls if c.startswith("stop ") and c != "stop job-sleeper"]
    assert "count ended" in calls or stopped, f"the count's `fleet exec` was cut off and its lane never stopped: {calls}"
