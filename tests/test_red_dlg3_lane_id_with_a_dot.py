"""Red: a job whose id holds a dot is reported lost while it runs.

Fleet accepts ids of letters, digits, `.`, `_` and `-`, both here and in the lane runner. The runner looks the
lane's tmux session up with `-t lane-<id>`, where tmux reads a dot as the start of a pane number, so
`lane-v1.2` is never found: a running lane reads as dead, and `fleet exec` exits 122 with its job still going.
Refusing such an id before anything starts would be a correct fix too.
"""

from fleet_lib import cli, wait
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_a_job_with_a_dot_in_its_id_is_not_lost(worker, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(worker)
    capsys.readouterr()
    rc = cli.main(["exec", "-q", "--host", "w1", "--interval", "0.2", "--id", "red3-v1.2", "--", "sleep 3; echo ran"])
    out, err = capsys.readouterr()
    assert (rc, out) == (0, "ran\n") or (rc == wait.DISPATCH_ERROR and out == ""), (rc, out, err)
