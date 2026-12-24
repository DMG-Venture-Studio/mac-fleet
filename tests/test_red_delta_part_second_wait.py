"""Red lane: a part of a job's output must be called a part every time it is handed back, not only the first.

Only a part was saved, and the worker then lost the lane. The first `fleet wait` says the saved output may not
be all of it, and names `fleet collect --clean` as the next step. A `fleet wait` after that must not hand the
same part back as if it were the job's whole output.
"""

import shutil

from fleet_lib import cli
from test_detach import _lane_dir, _wait
from test_lane_log_whole import _ended, _seen_while_stopping
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


def _warnings(h, err):
    """stderr without the lines that only say how the job ended."""
    return [x for x in err.splitlines() if not x.startswith(f"fleet: {h} ") and "FLEET-ERROR" not in x]


@needs_tmux
def test_a_wait_after_collect_still_says_the_output_is_a_part(worker, monkeypatch, capsys):  # noqa: F811
    h = "rdelta-part"
    _ended(worker, monkeypatch, capsys, h)
    _seen_while_stopping(worker, monkeypatch, capsys, h)  # saved: `first`; the job went on to print `last`
    shutil.rmtree(_lane_dir(worker, h))
    _, out, err = _wait(h, capsys=capsys)
    assert out == "first\n" and _warnings(h, err), (out, err)
    cli.main(["collect", h, "--clean"])
    _, again, err = _wait(h, capsys=capsys)
    assert again == out and _warnings(h, err), (again, err)
