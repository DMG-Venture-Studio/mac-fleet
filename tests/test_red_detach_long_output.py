"""Red lane: `fleet wait` must hand back a worker job's whole output.

A blocking `fleet exec` streams every line; a detached one is collected by `fleet wait`, which reads
the copy of the lane log kept here. That copy is the worker's last 100000 lines, so a long build or
test log comes back with its head cut off and nothing says so.
"""

from test_detach import _detach, _wait
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_wait_returns_every_line_of_a_long_worker_job(worker, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(worker)
    rc, out, _ = _detach("--host", "w1", "--id", "longout", "--", "seq 1 100100", capsys=capsys)
    assert (rc, out) == (0, "longout\n")
    rc, out, err = _wait("longout", capsys=capsys)
    lines = out.splitlines()
    assert rc == 0, err
    assert (len(lines), lines[:1], lines[-1:]) == (100100, ["1"], ["100100"])
