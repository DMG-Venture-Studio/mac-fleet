"""Red lane: a blocking `fleet exec --json` must not delete a lane whose output it could not fetch.

One log fetch without an answer, as in `fleet wait`: the worker's copy is then the only one.
"""

from fleet_lib import cli, logs
from test_detach import _lane_dir, _no_answer
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_exec_json_keeps_the_lane_when_its_output_was_not_fetched(worker, monkeypatch, capsys):  # noqa: F811
    h = "rdlog-execjson"
    monkeypatch.chdir(worker)
    with monkeypatch.context() as m:
        _no_answer(m)
        cli.main(["exec", "--json", "-q", "--interval", "0.2", "--host", "w1", "--id", h, "--", "echo only"])
    out, err = capsys.readouterr()
    kept = [p.read_text() for p in (logs.lane_log_path(h), _lane_dir(worker, h) / "log") if p.exists()]
    assert "only\n" in kept, (out, err)
