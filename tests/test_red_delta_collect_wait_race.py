"""Red lane: `fleet collect --clean` while a `fleet wait` cleans the same lane must not lose how the job ended.

`collect` reads the lease, then fetches the branch over the network. A `fleet wait` that collects and cleans
the lane meanwhile must not make the job's success turn into another state and exit code when asked again.
"""

from fleet_lib import cli, config, lanes, remote
from test_detach import _start, _wait, _worker_status
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_a_wait_that_cleans_the_lane_during_a_collect_leaves_the_exit_code(worker, monkeypatch, capsys):  # noqa: F811
    h = "rdelta-race"
    _start(worker, monkeypatch, capsys, h, "echo short")
    status = _worker_status(h, "done")
    lanes.apply_status(config.load(), "w1", [lanes.get(h)], status)
    assert lanes.get(h)["state"] == "done"
    real, first = remote.repo_url, []

    def repo_url(host, repo):  # collect has read the lease and is about to fetch the branch
        if not first:
            first.append(_wait(h, capsys=capsys)[:2])
        return real(host, repo)

    monkeypatch.setattr(remote, "repo_url", repo_url)
    cli.main(["collect", h, "--clean"])
    assert first == [(0, "short\n")]
    rc, out, err = _wait(h, capsys=capsys)
    assert (rc, out) == (0, "short\n"), (rc, out, err, lanes.get(h).get("outcome"))
