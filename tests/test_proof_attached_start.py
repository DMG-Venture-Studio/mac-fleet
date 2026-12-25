"""A live proof interrupted during its attached start on a worker waits for that start to end, so it cleans its lane."""

import json
import os

import pytest

from test_proof_detach_interrupted import _HEAD, SENT, _interrupt

LEASES = json.dumps([{"id": "job-sleeper", "state": "lost", "lost_why": "worker rebooted"},
                     {"id": "proof-unknown", "state": "lost", "lost_why": "lane missing on host"}])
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


@pytest.mark.parametrize(**SENT)
def test_the_stale_lanes_count_is_never_cut_off(tmp_path, sig, group):
    state = tmp_path / "state"
    (state / "hosts").mkdir(parents=True)
    for f in (state / "known.json", state / "hosts" / "w1.json"):
        f.write_text("{}")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "uv").write_text(f"""#!/bin/sh
case "$*" in
  *config.STATE*) echo "{state}" ;;
  *cpus_by_host*) if [ -e "{tmp_path}/asked" ]; then echo 0; else : >"{tmp_path}/asked"; echo 2; fi ;;
esac
""")
    (bin_ / "uv").chmod(0o755)
    calls = _interrupt(tmp_path, "proof_stale_lanes.sh", FLEET, sig, group, PATH=f"{bin_}:{os.environ['PATH']}")
    assert "count ended" in calls and "stop job-sleeper" in calls, calls
