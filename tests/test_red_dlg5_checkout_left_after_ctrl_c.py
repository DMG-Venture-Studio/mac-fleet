"""Red: Ctrl-C while the worker makes a fresh checkout leaves that checkout on the worker for good.

Ending the start removes the lane's folder before `lane start` has written where its checkout is, so nothing removes
the checkout `git worktree add` then finishes. `fleet gc` lists lane folders and branches, never this folder.
"""

from fleet_lib import cli, remote, slots
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)
from test_stop_before_start_arrives import cut_off  # noqa: F401  (fixture)

LID = "red5left"


@needs_tmux
def test_an_interrupted_start_leaves_no_checkout_behind(cut_off, monkeypatch):  # noqa: F811
    arm, finish = cut_off
    monkeypatch.setattr(slots, "lane_conf", lambda *a, **k: "slots=0\n")  # `[lanes] slots = false`: a fresh checkout each

    def interrupt():
        raise KeyboardInterrupt

    arm("making the checkout", LID, interrupt, True)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", LID, "--", "true"]) == 130
    assert finish() == 1
    fleet = remote.fake_home("w1") / ".fleet"
    assert not (fleet / "lanes" / LID).exists()
    assert not (fleet / "work" / LID).exists(), "the interrupted job's checkout is still on the worker"
