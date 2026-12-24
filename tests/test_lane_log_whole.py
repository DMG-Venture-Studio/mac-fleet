"""A lane's output is whole or it is not taken for the whole: every way a part of it, or nothing, can come
back from the worker, times every command that then reads the output or deletes the worker's copy.

The lanes are real (the runner under tmux). A lane "still printing" is a finished one put back into its
teardown, with a process that has the runner's command line."""

import contextlib
import shutil
import subprocess
import time

import pytest

from fleet_lib import cli, config, exec_, lanes, logs, testrun, wait
from test_detach import _lane_dir, _no_answer, _start, _wait, _worker_status
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)
from test_slots import _fake_docker

WHOLE = "first\nlast\n"


def _put(worker, h, **keys):  # noqa: F811
    f = _lane_dir(worker, h) / "status"
    kept = [x for x in f.read_text().splitlines() if x.split("=")[0] not in keys]
    f.write_text("\n".join(kept + [f"{k}={v}" for k, v in keys.items() if v is not None]) + "\n")


@contextlib.contextmanager
def _still_printing(worker, h, state):  # noqa: F811
    """The lane has printed `first` and its teardown runs on; on leaving, it has printed the rest and ended."""
    log = _lane_dir(worker, h) / "log"
    runner = worker.parent / "printing" / ".fleet" / "bin" / "lane"
    runner.parent.mkdir(parents=True, exist_ok=True)
    runner.write_text("read -r _\n")
    proc = subprocess.Popen(["bash", str(runner), "_run", h], stdin=subprocess.PIPE)
    log.write_text("first\n")
    _put(worker, h, state=state, phase="post", ended=None, ended_at=None, rc=None)
    try:
        yield
    finally:
        proc.kill()
        proc.wait()
        proc.stdin.close()
    if log.exists():
        log.write_text(WHOLE)
        _put(worker, h, state="stopped" if state == "stopped" else "done", phase="end", rc="0",
             ended="2026-01-01T00:00:00Z", ended_at="1767225600.0")


def _ended(worker, monkeypatch, capsys, h):  # noqa: F811
    _start(worker, monkeypatch, capsys, h, "echo first; echo last")
    _worker_status(h, "done")
    end = time.time() + 30  # the end state is written just before the session closes, and `lane clean` checks that
    while subprocess.run(["tmux", "has-session", "-t", f"lane-{h}"], capture_output=True).returncode == 0:
        assert time.time() < end
        time.sleep(0.05)


def _apply(h):
    status = lanes.remote.run("w1", [config.LANE_BIN, "status", h]).stdout.decode()
    lanes.apply_status(config.load(), "w1", [lanes.get(h)], status)


# ---------- how a part, or nothing, came to be saved ----------

def _seen_while_stopping(worker, monkeypatch, capsys, h):  # noqa: F811
    with _still_printing(worker, h, "stopped"):
        _apply(h)
    with monkeypatch.context() as m:
        _no_answer(m)
        _apply(h)


def _seen_while_lost(worker, monkeypatch, capsys, h):  # noqa: F811
    with _still_printing(worker, h, "running"):
        lanes.save({**lanes.get(h), "lease_until": 0})
        lanes.apply_status(config.load(), "w1", [lanes.get(h)], None)
        _wait(h, capsys=capsys)
    assert lanes.get(h)["state"] == "lost"


def _never_fetched(worker, monkeypatch, capsys, h):  # noqa: F811
    with monkeypatch.context() as m:
        _no_answer(m)
        _apply(h)


SAVED = {"stopping": _seen_while_stopping, "lost": _seen_while_lost, "nothing": _never_fetched}


# ---------- what reads the output or deletes the worker's copy ----------

def _gc(h):
    lanes.collect(config.load(), h)
    lanes.save({**lanes.get(h), "collected": "2020-01-01T00:00:00Z"})
    cli.main(["gc", "--yes"])


def _exec_clean(h):
    with contextlib.suppress(lanes.LaneError):
        exec_.clean(config.load(), h)


def _follow(h):
    got = []
    r = wait.follow(config.load(), h, sink=got.append, interval=0.1)
    print("".join(got), end="")
    assert r["state"] == "lost" or logs.lane_log_path(h).read_text() == WHOLE


READERS = {"wait": lambda h: cli.main(["wait", h]), "logs": lambda h: cli.main(["logs", h]), "follow": _follow}
CLEANERS = {"wait": READERS["wait"], "collect": lambda h: cli.main(["collect", h, "--clean"]), "gc": _gc,
            "exec": _exec_clean}


@needs_tmux
@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("how", SAVED)
def test_the_whole_output_is_handed_back_after_a_part_was_saved(worker, monkeypatch, capsys, how, reader):  # noqa: F811
    h = f"lw-r-{how}-{reader}"
    _ended(worker, monkeypatch, capsys, h)
    SAVED[how](worker, monkeypatch, capsys, h)
    capsys.readouterr()
    READERS[reader](h)
    assert capsys.readouterr().out == WHOLE


@needs_tmux
@pytest.mark.parametrize("cleaner", CLEANERS)
@pytest.mark.parametrize("how", SAVED)
def test_a_lane_is_cleaned_only_with_its_whole_output_saved(worker, monkeypatch, capsys, how, cleaner):  # noqa: F811
    h = f"lw-c-{how}-{cleaner}"
    _ended(worker, monkeypatch, capsys, h)
    SAVED[how](worker, monkeypatch, capsys, h)
    log = _lane_dir(worker, h) / "log"
    if cleaner == "gc":  # it lists Compose projects too
        _fake_docker(worker.parent, monkeypatch, worker.parent / "hosts" / "w1", [])
    with monkeypatch.context() as m:
        _no_answer(m)
        CLEANERS[cleaner](h)
    assert log.read_text() == WHOLE  # not fetched, so not cleaned
    lease = lanes.get(h)
    with _still_printing(worker, h, "stopped"):
        CLEANERS[cleaner](h)
        assert log.exists()  # a part was fetched, so not cleaned
    lanes.save(lease)
    CLEANERS[cleaner](h)
    assert logs.lane_log_path(h).read_text() == WHOLE
    assert not log.exists() or lease["state"] == "lost" and cleaner == "wait"  # a wait leaves a lost lane


# What a process's command line says before `<runner> _run <id>`, and whether it is a lane's runner.
SEEN_AS = {"bash": True, "/bin/bash": True, "/bin/zsh -c": True, "/bin/bash -l -c": True,
           "tmux new-session -d -s lane-x -c /tmp/x": False, "tmux -u new-session -d -s lane-x": False,
           "/opt/homebrew/bin/tmux -L other new-session -d": False}


@needs_tmux
@pytest.mark.parametrize("argv0,shown", [*((a, "{}") for a in SEEN_AS), ("bash", "x-{}"), ("bash", "any-dot")])
def test_only_the_lanes_own_runner_keeps_it_unfinished(worker, request, monkeypatch, capsys, argv0, shown):  # noqa: F811
    """The runner was killed; a process whose command line ends like the runner's lives on."""
    h = f"lw-run.{request.node.callspec.indices['argv0']}"  # a lane id of its own for each case
    shown = h.replace(".", "x") if shown == "any-dot" else shown.format(h)
    _ended(worker, monkeypatch, capsys, h)
    _put(worker, h, state="running", phase="command", ended=None, ended_at=None, rc=None)
    runner = worker.parent / "other" / ".fleet" / "bin" / "lane"
    runner.parent.mkdir(parents=True)
    runner.write_text("read -r _\n")
    proc = subprocess.Popen([argv0, str(runner), "_run", shown], executable="/bin/bash", stdin=subprocess.PIPE)
    try:
        _apply(h)
        assert lanes.get(h)["state"] == "lost"
        cli.main(["collect", h, "--clean"])
        assert _lane_dir(worker, h).exists() == (SEEN_AS[argv0] and shown == h)
        assert proc.poll() is None
    finally:
        proc.kill()
        proc.wait()
        proc.stdin.close()


def _no_more(h):
    """Nothing happens to the lane between two reads."""


@needs_tmux
@pytest.mark.parametrize("after", [_no_more, *CLEANERS.values()], ids=["nothing", *CLEANERS])
@pytest.mark.parametrize("how", ["stopping", "lost"])
def test_a_part_is_called_a_part_every_time_it_is_handed_back(worker, request, monkeypatch, capsys, how, after):  # noqa: F811
    """The worker lost the lane when only `first` was saved: each reader says so, whatever was run since."""
    h = f"lw-p-{how}-{request.node.callspec.id.split('-')[-1]}"
    _ended(worker, monkeypatch, capsys, h)
    SAVED[how](worker, monkeypatch, capsys, h)
    shutil.rmtree(_lane_dir(worker, h))
    if after is _gc:
        _fake_docker(worker.parent, monkeypatch, worker.parent / "hosts" / "w1", [])
    _apply(h)  # the lease learns that the worker no longer has the lane
    after(h)
    follow = lambda h: wait.follow(config.load(), h, sink=lambda s: print(s, end=""), interval=0.1)  # noqa: E731
    for name, read in {**READERS, "follow": follow}.items():
        for _ in range(2):
            capsys.readouterr()
            read(h)
            out, err = capsys.readouterr()
            said = [x for x in err.splitlines() if not x.startswith(f"fleet: {h} ") and "FLEET-ERROR" not in x]
            assert out.startswith("first\n") and "last" not in out and said, (name, out, err)


@needs_tmux
@pytest.mark.parametrize("flags", [[], ["--json"], ["--pull"]], ids=["plain", "json", "pull"])
def test_a_blocking_exec_keeps_a_lane_it_could_not_fetch(worker, monkeypatch, capsys, flags):  # noqa: F811
    h = f"lw-exec-{''.join(flags).strip('-') or 'plain'}"
    monkeypatch.chdir(worker)
    with monkeypatch.context() as m:
        _no_answer(m)
        assert cli.main(["exec", *flags, "-q", "--interval", "0.2", "--host", "w1", "--id", h, "--", "echo only"]) == 0
    assert (_lane_dir(worker, h) / "log").read_text() == "only\n"


@needs_tmux
def test_a_test_run_keeps_a_lane_it_could_not_fetch(worker, monkeypatch, capsys):  # noqa: F811
    h = "lw-testrun"
    _ended(worker, monkeypatch, capsys, h)
    run = object.__new__(testrun.Run)
    run.cfg, run.args, run.note = config.load(), None, lambda msg: None
    with monkeypatch.context() as m:
        _no_answer(m)
        _apply(h)
        run._clean(h)
    assert (_lane_dir(worker, h) / "log").read_text() == WHOLE
    run._clean(h)
    assert logs.lane_log_path(h).read_text() == WHOLE and not _lane_dir(worker, h).exists()


@needs_tmux
@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("saved", [True, False], ids=["saved", "not-saved"])
def test_a_lane_missing_on_the_worker_is_never_read_as_empty(worker, monkeypatch, capsys, saved, reader):  # noqa: F811
    h = f"lw-m-{reader}-{saved}"
    _ended(worker, monkeypatch, capsys, h)
    with monkeypatch.context() as m:
        if not saved:
            _no_answer(m)
        _apply(h)
    shutil.rmtree(_lane_dir(worker, h))
    capsys.readouterr()
    if reader == "follow" and not saved:
        said = []
        wait.follow(config.load(), h, sink=said.append, note=said.append, interval=0.1)
        assert "gone" in "".join(said)
        return
    rc = READERS[reader](h)
    out, err = capsys.readouterr()
    if saved:
        assert out.startswith(WHOLE)
    else:
        assert not out and h in err and (reader != "logs" or rc != 0)


@needs_tmux
def test_a_part_read_while_a_poll_finds_the_lane_cleaned_is_completed(worker, monkeypatch, capsys):  # noqa: F811
    """`follow` still thinks the lane runs while another process saves its output and cleans it."""
    h = "lw-m-race"
    _ended(worker, monkeypatch, capsys, h)
    real, got = wait._poll, []

    def poll(lease, offset):
        monkeypatch.setattr(wait, "_poll", real)
        _apply(h)
        exec_.clean(config.load(), h)
        return real(lease, offset)

    monkeypatch.setattr(wait, "_poll", poll)
    r = wait.follow(config.load(), h, sink=got.append, interval=0.1)
    assert ("".join(got), r["exit"]) == (WHOLE, 0)
