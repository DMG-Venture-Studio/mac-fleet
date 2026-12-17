"""Red lane (delta): `fleet wait --any` must hand back the job that finished first, even when it ends
while the poll of another handle is in flight.

One pass of `fleet wait` polls each handle in turn, one SSH call each, and an SSH round trip to a
worker takes up to a second or more. Job `ra` is polled while it still runs; it then ends while the
SSH call that polls `rb` is on its way, and `rb` ends just after it. The pass sees only `rb` as ended,
so `--any` returns `rb`, the later finisher; the earlier one is never compared. Here the SSH call for
`rb` is simply slow: both jobs end while it is in flight.
"""

import time

from fleet_lib import config, lanes, remote
from test_detach import _detach, _wait
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_wait_any_returns_a_job_that_ended_during_the_poll_of_another(worker, monkeypatch, tmp_path, capsys):  # noqa: F811
    monkeypatch.chdir(worker)
    go_a, go_b = tmp_path / "go_a", tmp_path / "go_b"
    for h, go in (("ra", go_a), ("rb", go_b)):
        cmd = f"while [ ! -e {go} ]; do sleep 0.02; done; echo {h}"
        rc, out, err = _detach("--host", "w1", "--id", h, "--", cmd, capsys=capsys)
        assert (rc, out) == (0, f"{h}\n"), err
        assert lanes.get(h)["host"] == "w1", err  # on the worker, not run here

    real = remote.run_script

    def state(h):
        res = real("w1", f'"$HOME/{config.LANE_BIN}" status {h}\n')
        parts = res.stdout.decode().split("\t")
        return parts[1] if len(parts) > 1 else ""

    def ended(h, limit=20):
        end = time.time() + limit
        while time.time() < end:
            if state(h) in ("done", "failed"):
                return
            time.sleep(0.05)
        raise AssertionError(f"{h} never ended")

    fired = []

    def slow_ssh(host, script, *a, **k):
        if " status rb" in script and not fired:
            fired.append(1)
            # A slow round trip: while it is in flight, `ra` ends, then `rb` ends.
            go_a.touch()
            ended("ra")
            time.sleep(0.1)
            go_b.touch()
            ended("rb")
        return real(host, script, *a, **k)

    monkeypatch.setattr(remote, "run_script", slow_ssh)
    rc, out, err = _wait("--any", "--timeout", "60", "ra", "rb", capsys=capsys)
    assert fired, "the poll of rb never ran"
    assert out == "ra\n", err
    monkeypatch.setattr(remote, "run_script", real)
    _wait("--timeout", "60", "rb", capsys=capsys)
