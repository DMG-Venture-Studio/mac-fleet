"""Red: after Ctrl-C during a start, the same `fleet exec --id` can no longer start on that worker.

Ending the start removes the lane but not the branch `lane start` had made for it, and this Mac keeps no lease, so
the id is free to give again; the next start then fails on the branch that is already there.
"""

import pytest

from fleet_lib import cli, remote
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)
from test_stop_before_start_arrives import cut_off  # noqa: F401  (fixture)


@needs_tmux
@pytest.mark.parametrize("step", ["unpacking the payload", "opening the session"])
def test_an_id_interrupted_during_its_start_can_be_given_again(cut_off, tmp_path, monkeypatch, step):  # noqa: F811
    arm, finish = cut_off
    run = remote.run
    lid, ran = f"red5id{len(step)}", tmp_path / "ran"

    def interrupt():
        raise KeyboardInterrupt

    arm(step, lid, interrupt, True)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", lid, "--", "true"]) == 130
    assert finish() == 1
    monkeypatch.setattr(remote, "run", run)
    rc = cli.main(["exec", "-q", "--interval", "0.2", "--host", "w1", "--id", lid, "--",
                   f'printf %s "$FLEET_LANE" >{ran}'])
    assert rc == 0
    assert ran.read_text() == lid, "the job did not run in a lane on the worker"
