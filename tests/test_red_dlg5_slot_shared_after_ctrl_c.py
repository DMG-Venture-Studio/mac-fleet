"""Red: Ctrl-C during a start, then the next job, puts two starts in one warm slot, and the next job's work is lost.

Ending the interrupted start cleans its lane, which gives the slot back while `lane start` is still at work in it on
the worker. The next job takes that slot; the old start then switches the checkout to its own branch, so the files
the new job wrote are committed there and `--pull` brings nothing back.
"""

import threading
import time

import reap
import test_stop_before_start_arrives as sbs
from fleet_lib import cli, remote
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)
from test_stop_before_start_arrives import cut_off  # noqa: F401  (fixture)


@needs_tmux
def test_the_job_after_an_interrupted_start_keeps_its_work(cut_off, worker, tmp_path, monkeypatch):  # noqa: F811
    arm, finish = cut_off
    run = remote.run
    monkeypatch.setitem(sbs.STEPS, "naming its branch", ("git", '*" checkout -q -b lane/{lid} "*'))

    def interrupt():
        raise KeyboardInterrupt

    arm("naming its branch", "red5old", interrupt, True)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", "red5old", "--", "true"]) == 130
    monkeypatch.setattr(remote, "run", run)

    running, go = tmp_path / "running", tmp_path / "go-new"

    def old_start_goes_on():
        end = time.time() + 60
        while not running.exists() and time.time() < end:
            time.sleep(0.05)
        finish()
        go.touch()

    t = threading.Thread(target=old_start_goes_on)
    t.start()
    try:
        rc = cli.main(["exec", "-q", "--interval", "0.2", "--pull", "--host", "w1", "--id", "red5new", "--",
                       f": >{running}; {reap.hold(go, 0.05)} echo result >out.txt"])
    finally:
        running.touch()
        t.join(90)
    assert rc == 0
    assert (worker / "out.txt").exists(), "the job exited 0 and --pull brought back none of its work"
    assert (worker / "out.txt").read_text() == "result\n"
