"""A live proof interrupted during any of its starts stops every job it had started.

A stand-in `fleet` plays the whole proof, records every call and holds one start open while the signal lands.
Each signal goes to the whole process group, as from a terminal that closes or takes Ctrl-C, or from a tool that
ends a command with all its children; SIGTERM also to the script alone, as from `kill`."""

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

import reap

ROOT = Path(__file__).resolve().parent.parent

FAKE = r"""#!/bin/sh
here=$(cd "$(dirname "$0")" && pwd)
echo "$*" >>"$here/calls"
case "$*" in
  "status --json") echo '{"lanes_for_new_caller": {"free": 9}}' ;;
  "lanes --json") echo '[{"id":"job-1","host":"w1","state":"done"},{"id":"job-2","host":"w1","state":"failed"}]' ;;
  "exec --detach"*)
    n=$(grep -c '^exec --detach' "$here/calls")
    if [ "$n" = "$HOLD_START" ]; then
      : >"$here/starting"
      HOLD
    fi
    echo 'running here instead' >&2
    echo "job-$n" ;;
  "wait --any --timeout 35m not-a-handle"*) echo 'unknown handle not-a-handle' >&2; echo short ;;
  "wait --any --timeout 35m job-1 job-2") echo medium; exit 7 ;;
  "wait --any --timeout 35m job-1") echo long ;;
  "wait --any --timeout 35m job-3") echo short ;;
  "wait not-a-handle") echo FLEET-ERROR >&2; exit 125 ;;
esac
exit 0
"""


SIGNALS = [signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM]


def _default_signals():  # a suite run in the background ignores some, and a shell can't trap those then
    for sig in SIGNALS:
        signal.signal(sig, signal.SIG_DFL)


SENT = dict(argnames="sig,group", argvalues=[*((s, True) for s in SIGNALS), (signal.SIGTERM, False)],
            ids=["terminal-closed", "ctrl-c", "ctrl-backslash", "group-term", "term"])


def _interrupt(tmp_path, script, fake, sig, group, **env):
    """Run `script` against the stand-in `fleet` in `fake`, signal it while the held start is open, and return
    the calls made. `fake` marks the held start: it writes `starting`, then waits at `HOLD`."""
    (tmp_path / "tests").mkdir()
    shutil.copy(ROOT / "tests" / script, tmp_path / "tests")
    (tmp_path / "fleet").write_text(fake.replace("HOLD\n", reap.hold(tmp_path / "go", 0.1) + "\n"))
    (tmp_path / "fleet").chmod(0o755)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    temp = tmp_path.with_name(tmp_path.name + "-tmp")  # outside the checkout: the proofs refuse a temp folder inside it,
    temp.mkdir()  # and Linux's mktemp follows TMPDIR where macOS's does not
    with open(tmp_path / "out", "w") as out:
        proc = subprocess.Popen(["sh", str(tmp_path / "tests" / script)], stdout=out, stderr=out, start_new_session=True,
                                preexec_fn=_default_signals,
                                env={**os.environ, "TMPDIR": str(temp), **env})
    try:
        end = time.time() + 60
        while not (tmp_path / "starting").exists():
            assert time.time() < end and proc.poll() is None, (tmp_path / "out").read_text()
            time.sleep(0.05)
        os.killpg(proc.pid, sig) if group else proc.send_signal(sig)
        time.sleep(0.3)
        (tmp_path / "go").touch()
        assert proc.wait(60) == 130, (tmp_path / "out").read_text()
    finally:
        (tmp_path / "go").touch()
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    return (tmp_path / "calls").read_text().splitlines()


@pytest.mark.parametrize(**SENT)
@pytest.mark.parametrize("start", [1, 2, 3, 4], ids=["long", "medium", "short", "here"])
def test_every_job_started_is_stopped(tmp_path, start, sig, group):
    calls = _interrupt(tmp_path, "proof_detach.sh", FAKE, sig, group, HOLD_START=str(start))
    assert [f"stop job-{n}" for n in range(1, start + 1) if f"stop job-{n}" not in calls] == [], calls
    assert not [c for c in calls if c.startswith("exec --detach")][start:], "it went on starting jobs"


# ---------- the other live proofs ----------

_HEAD = r"""#!/bin/sh
here=$(cd "$(dirname "$0")" && pwd)
echo "$*" >>"$here/calls"
refused() { echo "fleet: $1 FLEET-ERROR 120 $2" >&2; exit 120; }
"""

# The first sleeper takes the only lane; then the fleet is full, and both refusals and the waiters follow.
QUEUE = _HEAD + r"""case "$*" in
  "status --json") echo '{"totals": {"online": 1}, "workers": [{"name": "w1"}], "lanes_for_new_caller": {"free": 0}}' ;;
  "status --brief") echo 'may take 0 of 0 free lanes' ;;
  "place "*) echo '{"host": null}' ;;
  "exec --detach -q --remote-only"*)
    [ ! -e "$here/full" ] || exit 120
    : >"$here/full"
    [ "$HOLD_AT" != sleeper ] || {
      : >"$here/starting"
      HOLD
    }
    echo job-sleeper ;;
  "exec --wait-max 0"*|"exec --detach --wait-max 0"*) refused '' nothing_fits ;;
  "exec --wait-max 30m"*) echo $$ >"$here/attached.pid"; exec sleep 100 ;;
  "exec --detach --wait-max 30m"*)
    : >"$here/starting"
    HOLD
    echo job-waiter ;;
esac
exit 0
"""

STALE = _HEAD + r"""case "$*" in
  "status --json") echo '{"workers": [{"name": "w1", "online": true, "lanes_free": 3}]}' ;;
  "exec --detach"*)
    : >"$here/starting"
    HOLD
    echo job-sleeper ;;
esac
exit 0
"""

LOAD = _HEAD + r"""busy='main_mac_busy: load 9.0 on 8 cores is over 0.0'
case "$FLEET_CONFIG $*" in
  *low.toml\ status*) echo 'load 9.0 is over 0.0'; exit 1 ;;
  *high.toml\ status*) echo 'load 9.0: yes' ;;
  *" test --wait-max 5s "*|*"--wait-max 5s -- touch"*marker-exec*) echo "this Mac is busy; waiting for it" >&2; refused "$busy" ;;
  *"--wait-max 0"*) refused "$busy" ;;
  *"exec --detach --wait-max 5s"*)
    [ "$HOLD_AT" != waiting ] || {
      : >"$here/starting"
      HOLD
    }
    echo job-waiting ;;
  *" wait "*) refused "$busy" ;;
  *"exec --detach -q -- sleep 60"*)
    : >"$here/starting"
    HOLD
    echo job-here ;;
esac
exit 0
"""


def _stopped(calls, *handles):
    return [h for h in handles if f"stop {h}" not in calls]


@pytest.mark.parametrize(**SENT)
@pytest.mark.parametrize("at", ["sleeper", "waiter"])
def test_the_queue_proof_stops_its_sleepers_and_waiters(tmp_path, at, sig, group):
    calls = _interrupt(tmp_path, "proof_exec_queue.sh", QUEUE, sig, group, HOLD_AT=at)
    assert _stopped(calls, "job-sleeper", *(["job-waiter"] if at == "waiter" else [])) == [], calls
    if at == "waiter":  # the attached exec runs in a session of its own: only the cleanup can end it
        with pytest.raises(ProcessLookupError):
            os.kill(int((tmp_path / "attached.pid").read_text()), 0)


@pytest.mark.parametrize(**SENT)
def test_the_stale_lanes_proof_stops_its_sleeper(tmp_path, sig, group):
    state = tmp_path / "state"
    (state / "hosts").mkdir(parents=True)
    (state / "known.json").write_text("{}")
    (state / "hosts" / "w1.json").write_text("{}")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "uv").write_text(f'#!/bin/sh\ncase "$*" in *config.STATE*) echo "{state}" ;; esac\n')
    (bin_ / "uv").chmod(0o755)
    calls = _interrupt(tmp_path, "proof_stale_lanes.sh", STALE, sig, group, PATH=f"{bin_}:{os.environ['PATH']}")
    assert _stopped(calls, "job-sleeper") == [], calls


@pytest.mark.parametrize(**SENT)
@pytest.mark.parametrize("at,handles", [("waiting", ["job-waiting"]), ("here", ["job-waiting", "job-here"])])
def test_the_load_guard_proof_stops_what_it_started(tmp_path, at, handles, sig, group):
    calls = _interrupt(tmp_path, "proof_load_guard.sh", LOAD, sig, group, HOLD_AT=at)
    assert _stopped(calls, *handles) == [], calls
