"""Red lane: `fleet logs <handle>` must show a collected job's output, which is saved on this Mac.

`fleet wait` cleans the lane, and the worker's `lane log` answers a missing lane with nothing and exit 0;
that nothing must not be shown as the job's output.
"""

from fleet_lib import cli, logs
from test_detach import _start, _wait
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_fleet_logs_shows_the_saved_output_of_a_cleaned_lane(worker, monkeypatch, capsys):  # noqa: F811
    h = "rdlog-logs"
    _start(worker, monkeypatch, capsys, h, "echo short")
    assert _wait(h, capsys=capsys)[:2] == (0, "short\n")
    assert logs.lane_log_path(h).read_bytes() == b"short\n"
    rc = cli.main(["logs", h])
    out = capsys.readouterr().out
    assert rc == 0 and "short" in out.splitlines(), (rc, out)
