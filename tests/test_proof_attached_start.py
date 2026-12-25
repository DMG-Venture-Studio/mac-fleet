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


RELEASED = json.dumps([{"id": f"job-{n}", "host": "w1", "state": "failed" if n == 2 else "done"} for n in (1, 2, 3)])
DETACH = _HEAD + rf"""case "$*" in
  "status --json") echo '{{"lanes_for_new_caller": {{"free": 9}}}}' ;;
  "lanes --json") echo '{RELEASED}' ;;
  "exec --detach"*) echo "job-$(grep -c '^exec --detach' "$here/calls")" ;;
  "wait --any --timeout 35m not-a-handle"*) echo 'unknown handle not-a-handle' >&2; echo short ;;
  "exec -q --remote-only --host w1"*touch*)
    n=$(grep -c '^exec -q --remote-only' "$here/calls")
    [ "$n" = "$HOLD_RELEASE" ] || exit 0
    : >"$here/starting"
    HOLD
    echo "release $n ended" >>"$here/calls" ;;
esac
exit 0
"""


@pytest.mark.parametrize(**SENT)
@pytest.mark.parametrize("n", [1, 2], ids=["medium", "long"])
def test_neither_release_of_the_detach_proof_is_cut_off(tmp_path, n, sig, group):
    calls = _interrupt(tmp_path, "proof_detach.sh", DETACH, sig, group, HOLD_RELEASE=str(n))
    assert f"release {n} ended" in calls and [f"stop job-{i}" for i in (1, 2, 3) if f"stop job-{i}" not in calls] == [], calls
