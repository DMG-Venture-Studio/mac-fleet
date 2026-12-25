"""Red: an interrupted `tests/proof_detach.sh` cuts off the attached `fleet exec` that releases a held job.

The proof lets its long and medium jobs go with an attached `fleet exec ... touch <file>` on their worker. That start
is not run apart and nothing waits for it, so a closed terminal, Ctrl-C or a kill of the process group ends it with
its lane started and never cleaned, and the cleanup does not know that lane. The stale-lanes proof had the same start
and now runs it apart.
"""

import json

import pytest

from test_proof_detach_interrupted import _HEAD, SENT, _interrupt

LANES = json.dumps([{"id": f"job-{n}", "host": "w1", "state": "running"} for n in (1, 2, 3)])
FLEET = _HEAD + rf"""case "$*" in
  "status --json") echo '{{"lanes_for_new_caller": {{"free": 9}}}}' ;;
  "lanes --json") echo '{LANES}' ;;
  "exec --detach"*) echo "job-$(grep -c '^exec --detach' "$here/calls")" ;;
  "wait --any --timeout 35m not-a-handle"*) echo 'unknown handle not-a-handle' >&2; echo short ;;
  "exec -q --remote-only --host w1"*touch*)
    : >"$here/starting"
    HOLD
    echo 'release ended' >>"$here/calls" ;;
esac
exit 0
"""


@pytest.mark.parametrize(**SENT)
def test_the_detach_proofs_release_is_never_cut_off(tmp_path, sig, group):
    calls = _interrupt(tmp_path, "proof_detach.sh", FLEET, sig, group)
    assert "release ended" in calls, f"the release's `fleet exec` was cut off, so its lane is never cleaned: {calls}"
