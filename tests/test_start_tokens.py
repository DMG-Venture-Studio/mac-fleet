"""A stop answers for the one start it names and for no other job with the same id, whichever of the driver and the
worker's lane runner is older."""

import os
import signal
import subprocess

import pytest

from fleet_lib import cli, config, lanes, remote
from test_interrupted_start import _left
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)

LID, MINE, OTHER = "tok", "aaaa", "bbbb"


def _lane(*argv, stdin=None):
    return remote.run("w1", [config.LANE_BIN, *argv], stdin)


def _fleet():
    return remote.fake_home("w1") / ".fleet"


def _folder(token):
    d = _fleet() / "lanes" / LID
    d.mkdir(parents=True)
    (d / "status").write_text("state=running\nstarted=x\n")
    if token:
        (d / "token").write_text(f"{token}\n")


def _state():
    f = _fleet() / "lanes" / LID / "status"
    return dict(x.split("=", 1) for x in f.read_text().splitlines())["state"] if f.exists() else None


def _marks():
    d = _fleet() / "stopped"
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


# What the worker has under the id, and what a stop without a token and one naming MINE then do:
# (exit code, the folder's state after, marks left).
ENDED, KEPT = "stopped", "running"
TABLE = {
    "nothing": (None, (1, None, []), (0, None, [f"{LID},{MINE}"])),
    "this start's lane": (MINE, (0, ENDED, []), (0, ENDED, [])),
    "a later start's lane": (OTHER, (0, ENDED, []), (0, KEPT, [f"{LID},{MINE}"])),
    "a lane from before tokens": ("", (0, ENDED, []), (0, ENDED, [])),
}


@pytest.mark.parametrize("named", [False, True], ids=["by hand", "naming its start"])
@pytest.mark.parametrize("has", TABLE)
def test_a_stop_ends_only_the_start_it_names(worker, has, named):  # noqa: F811
    token, *want = TABLE[has]
    if token is not None:
        _folder(token)
    res = _lane("stop", LID, *([MINE] if named else []))
    assert (res.returncode, _state(), _marks()) == want[named], res.stderr
    clean = _lane("clean", LID, *([MINE] if named else []))
    assert clean.returncode == 0 and (_state() is None) == (want[named][1] != KEPT)


@pytest.mark.parametrize("lease_token,folder,marks,started,state", [
    (MINE, None, [], False, "lost"),
    (MINE, None, [OTHER], False, "lost"),  # an old stop of the same id
    (MINE, None, [OTHER, MINE], True, "stopped"),
    (MINE, MINE, [OTHER], True, "lost"),  # its session is gone: it was there, and it died
    (MINE, OTHER, [], False, "lost"),  # an old lane of the same id
    (MINE, OTHER, [MINE], True, "stopped"),
    (MINE, "", [], True, "lost"),
    (None, OTHER, [], True, "lost"),  # a lease from before tokens goes by the id
])
def test_the_state_of_a_start_is_never_read_from_another(worker, lease_token, folder, marks, started, state):  # noqa: F811
    if folder is not None:
        _folder(folder)
    (_fleet() / "stopped").mkdir()
    for m in marks:
        (_fleet() / "stopped" / f"{LID},{m}").write_text("2026-01-01T00:00:00Z 1.5\n")
    assert lanes._not_started("w1", LID, lease_token) is not started
    lease = {"id": LID, "host": "w1", "state": "starting", "title": "t", "start_token": lease_token,
             "lease_until": 0, "created_ts": 0}
    for asked in ([], [LID]):  # every lane's row, as the watcher asks, and this one's
        lanes.save(lease)
        lanes.apply_status(config.load(), "w1", [dict(lease)], _lane("status", *asked).stdout.decode())
        assert lanes.get(LID)["state"] == state
    lanes._path(LID).unlink()


@needs_tmux
def test_a_start_named_by_a_stop_is_refused_and_the_next_with_its_id_runs(worker, monkeypatch):  # noqa: F811
    monkeypatch.chdir(worker)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", "tok-first", "--", "true"]) == 0
    repo = next((_fleet() / "repos").glob("*.git")).stem
    lanes.end_start("w1", LID, MINE)
    res = _lane("start", LID, repo, "refs/fleet/base/tok-first", f"lane/{LID}", MINE, stdin=lanes._payload("true", None))
    assert res.returncode == 1 and _left(LID) == []
    assert cli.main(["exec", "-q", "--host", "w1", "--id", LID, "--", "true"]) == 0
    assert lanes.get(LID)["host"] == "w1"


# ---------- workers are updated on their own: either side may be the older ----------

@pytest.fixture
def older_runner(worker):  # noqa: F811
    """A lane runner that knows no tokens: it ignores every argument, and prints no column, that came with them."""
    bin_ = _fleet() / "bin"
    (bin_ / "lane").rename(bin_ / "now")
    (bin_ / "lane").write_text('''#!/bin/bash
n="$(dirname "$0")/now"
case "$1" in
  start) exec "$n" start "$2" "$3" "$4" "$5" ;;
  stop|clean) exec "$n" "$1" "$2" ;;
  status) "$n" "$@" | cut -f1-8 ;;
  *) exec "$n" "$@" ;;
esac
''')
    (bin_ / "lane").chmod(0o755)
    return worker


@needs_tmux
def test_a_worker_with_an_older_runner_runs_stops_and_ends_jobs(older_runner, monkeypatch):
    monkeypatch.chdir(older_runner)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", "tok-run", "--", "exit 3"]) == 3
    assert cli.main(["exec", "-q", "--detach", "--host", "w1", "--id", "tok-stop", "--", "sleep 60"]) == 0
    assert cli.main(["stop", "tok-stop"]) == 0
    assert cli.main(["wait", "--interval", "0.1", "--timeout", "60s", "tok-stop"]) == 121
    run = remote.run

    def interrupted(host, argv, stdin=None, timeout=30):
        res = run(host, argv, stdin, timeout)
        if argv[1:2] == ["start"]:
            os.kill(os.getpid(), signal.SIGTERM)
        return res

    monkeypatch.setattr(remote, "run", interrupted)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", "tok-int", "--", "sleep 60"]) == 130
    assert _left("tok-int") == []


@needs_tmux
def test_an_older_driver_starts_stops_and_cleans_a_lane(worker, monkeypatch):  # noqa: F811
    monkeypatch.chdir(worker)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", "tok-first", "--", "true"]) == 0
    repo = next((_fleet() / "repos").glob("*.git")).stem
    lanes.end_start("w1", LID, OTHER)  # a stop by a newer one, which says nothing about this start
    payload = lanes._payload("sleep 60", None)
    assert _lane("start", LID, repo, "refs/fleet/base/tok-first", f"lane/{LID}", stdin=payload).returncode == 0
    last = {x.split("\t")[0]: x.split("\t") for x in _lane("status").stdout.decode().splitlines()}
    assert last[LID][1] in ("starting", "running")
    assert _lane("stop", LID).returncode == 0
    assert _lane("status", LID).stdout.decode().splitlines()[-1].split("\t")[1] == "stopped"
    assert _lane("clean", LID).returncode == 0
    assert not (_fleet() / "lanes" / LID).exists() and f"lane-{LID}" not in subprocess.run(
        ["tmux", "list-sessions"], capture_output=True, text=True).stdout
