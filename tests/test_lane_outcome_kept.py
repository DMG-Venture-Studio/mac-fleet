"""How a job ended is kept, whichever commands collect or clean its lane at once.

Every command that marks a lane collected, held at its slow step (after it read the lease) while another one
collects and cleans the same lane, times every way a job can end. A later `fleet wait` must still say how."""

import pytest

from fleet_lib import config, exec_, lanes, remote, wait
from test_detach import _wait
from test_lane_log_whole import _apply, _ended
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)

ENDS = {"done": ("0", 0), "failed": ("3", 3), "stopped": ("130", wait.STOPPED), "lost": ("", wait.LOST)}
# command -> (what it runs, the slow step to hold: a function's module and name)
SLOW = {"collect": (lambda h: lanes.collect(config.load(), h), (remote, "repo_url")),
        "collect-clean": (lambda h: lanes.collect(config.load(), h, clean=True), (remote, "repo_url")),
        "collect-log": (lambda h: lanes.collect(config.load(), h, clean=True), (lanes, "require_log")),
        "pull": (lambda h: exec_.pull(config.load(), lanes.get(h)), (remote, "repo_url")),
        "clean": (lambda h: exec_.clean(config.load(), h), (lanes, "clean_on_worker"))}


@needs_tmux
@pytest.mark.parametrize("slow", SLOW)
def test_the_outcome_survives_two_commands_at_once(worker, monkeypatch, capsys, slow):  # noqa: F811
    run, (module, name) = SLOW[slow]
    for state, (rc, code) in ENDS.items():
        h = f"lo-{slow}-{state}"
        _ended(worker, monkeypatch, capsys, h)
        _apply(h)
        lanes.save({**lanes.get(h), "state": state, "rc": rc})
        real, meanwhile = getattr(module, name), []

        def held(*args, **kw):
            if not meanwhile:
                meanwhile.append(h)
                exec_.clean(config.load(), h)
            return real(*args, **kw)

        with monkeypatch.context() as m:
            m.setattr(module, name, held)
            try:
                run(h)
            except lanes.LaneError:
                pass  # the lane is gone from the worker by now: the command may say so
        assert meanwhile and lanes.get(h)["state"] == "collected"
        assert (lanes.get(h)["outcome"], _wait(h, capsys=capsys)[:2]) == (state, (code, "first\nlast\n"))
