"""Red: Ctrl-C just as a job starts, in a repo whose teardown takes over 15 s, leaves the lane on the worker for good.

Ending the start gives the worker 15 s to stop the lane; `fleet stop` gives it 150 s, since a repo's
.fleet/lane-post.sh may take two minutes. Past that the lane is never cleaned, and with no lease on this Mac
`fleet gc` leaves it alone as another Mac's.
"""

import subprocess
import time

from fleet_lib import cli, remote
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)
from test_stop_before_start_arrives import _sessions

LID = "red5slow"


@needs_tmux
def test_an_interrupted_start_with_a_slow_teardown_leaves_no_lane(worker, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.chdir(worker)
    (worker / ".fleet").mkdir()
    (worker / ".fleet" / "lane-post.sh").write_text("sleep 20\n")
    subprocess.run(["git", "-C", str(worker), "add", "."], check=True)
    subprocess.run(["git", "-C", str(worker), "commit", "-qm", "teardown"], check=True)
    run, running = remote.run, tmp_path / "running"

    def interrupted(host, argv, stdin=None, timeout=30):
        res = run(host, argv, stdin, timeout)
        if argv[1:2] == ["start"]:
            assert res.returncode == 0, res.stderr
            end = time.time() + 30
            while not running.exists() and time.time() < end:
                time.sleep(0.05)
            raise KeyboardInterrupt  # before the SSH call has returned
        return res

    monkeypatch.setattr(remote, "run", interrupted)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", LID, "--", f"touch {running}; sleep 120"]) == 130
    assert running.exists()
    end = time.time() + 90
    while f"lane-{LID}" in _sessions() and time.time() < end:
        time.sleep(0.2)
    assert f"lane-{LID}" not in _sessions()
    end = time.time() + 10  # whatever removes it may come just after the session's end
    folder = remote.fake_home("w1") / ".fleet" / "lanes" / LID
    while folder.exists() and time.time() < end:
        time.sleep(0.2)
    assert not folder.exists(), "the interrupted lane is still on the worker, and nothing on this Mac knows it"
