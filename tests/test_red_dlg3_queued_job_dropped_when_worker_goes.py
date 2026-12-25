"""Red: a queued detached job is dropped when its worker goes away at the hand-off.

`fleet exec` never depends on a worker: "when no worker fits or answers, or the hand-off fails before the command
starts, it runs the command here instead". An attached run and a detached one placed at once both do. A detached
job that had to wait for a lane does not: when the only worker stops answering as the job is handed to it, the
job ends 125 dispatch_error, never having run, with this Mac quiet and free to take it.
"""

from fleet_lib import cli, lanes
from fleet_lib.place import Decision
from test_detach import _place_in_process, _wait
from test_offload import worker  # noqa: F401  (fixture)

GONE = Decision(None, "no host fits; run it here or wait", [], {"w1": "unreachable (timeout)"}, {"w1": "unreachable"})


def test_a_queued_job_runs_here_when_its_only_worker_goes_away(worker, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(worker)

    def gone(cfg, job, host, *a, **k):
        monkeypatch.setattr(cli, "_decide", lambda *a, **k: GONE)  # from here on it is unreachable for placement too
        raise lanes.HandoffError(f"{host}: no answer", started=False)

    monkeypatch.setattr(lanes, "dispatch", gone)
    _place_in_process(monkeypatch, "red3-dropped", ["echo", "ran"], "w1")
    rc, out, err = _wait("--timeout", "60s", "red3-dropped", capsys=capsys)
    assert (rc, out) == (0, "ran\n"), (rc, out, err)
