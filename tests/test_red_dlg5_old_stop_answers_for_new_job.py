"""Red: an old stop's mark is read as the state of a later job with the same id, which then never runs anywhere.

A stop that finds no lane leaves a mark on the worker for an hour. `lane start` compares when each was asked for, so
the id can be given again; `lane status` does not. When the later job's start never reaches the worker, the driver
asks, is told `stopped`, takes that for a lane that is there, and so does not run the job here as it should.
"""

import subprocess

import pytest

from fleet_lib import config, exec_, lanes, remote
from test_offload import worker  # noqa: F401  (fixture)

LID = "red5again"


@pytest.mark.parametrize("stopped_before", [False, True], ids=["new id", "id stopped before"])
def test_a_start_that_never_arrived_is_known_not_to_have_started(worker, monkeypatch, stopped_before):  # noqa: F811
    monkeypatch.chdir(worker)
    if stopped_before:
        lanes.end_start("w1", LID)  # what Ctrl-C during an earlier `fleet exec --id` does
    run = remote.run

    def connection_lost(host, argv, stdin=None, timeout=30):
        if argv[1:2] == ["start"]:
            return subprocess.CompletedProcess(argv, 255, b"", b"ssh: connect to host w1 port 22: Connection refused")
        return run(host, argv, stdin, timeout)

    monkeypatch.setattr(remote, "run", connection_lost)
    job = exec_.build_job(["true"])
    job["ref"] = exec_.snapshot(job["repo"], "test")[0]
    with lanes.lock():
        lanes.reserve(job, "w1", "test", LID)
    try:
        with pytest.raises(lanes.HandoffError) as e:
            lanes.dispatch(config.load(), job, "w1", "test", LID)
        # False: it certainly never started there, so the caller runs it here. None: it may have, so nobody does.
        assert e.value.started is False
    finally:
        lanes._path(LID).unlink(missing_ok=True)
