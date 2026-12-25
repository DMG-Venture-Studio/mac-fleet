"""A lane is counted once, by the probe or beside it, at whichever step of its start each look of the probe lands."""

import json
import os
import shutil
import subprocess
import time

import pytest

from fleet_lib import lanes, probe
from test_offload import ROOT

LID, HOST = "pro1", "pro-w1"  # a worker of its own: other tests leave leases on theirs
STEPS = ["not there yet", "unpacking its payload", "starting", "session open", "running"]
# What the probe looks at, by the program each look runs. The lane moves on just before and just after a look.
LOOKS = {"folders": ("ls", "*"), "starting": ("grep", "*state=starting*"), "sessions": ("tmux", "*list-sessions*")}


def _advance(folder, sessions, to):
    """Shell lines that take the lane from nothing to step `to`, as `lane start` and its session do."""
    status = f"{folder}/status"
    lines = [":", f"mkdir -p '{folder}/payload'",
             f"printf 'state=starting\\ncreated_epoch={int(time.time())}\\n' >'{status}.n' && mv '{status}.n' '{status}'",
             f"echo 'lane-{LID}' >'{sessions}'",
             f"printf 'state=running\\ncreated_epoch={int(time.time())}\\n' >'{status}.n' && mv '{status}.n' '{status}'"]
    return "; ".join(lines[: to + 1])


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("look", LOOKS)
@pytest.mark.parametrize("first,then", [(a, b) for a in range(len(STEPS)) for b in range(a, len(STEPS))],
                         ids=lambda n: STEPS[n].replace(" ", "-"))
def test_a_lane_that_moves_on_during_the_probe_is_counted_once(tmp_path, first, then, look, when):
    folder, sessions, moved = tmp_path / ".fleet" / "lanes" / LID, tmp_path / "sessions", tmp_path / "moved"
    folder.parent.mkdir(parents=True)
    sessions.touch()
    subprocess.run(["sh", "-c", _advance(folder, sessions, first)], check=True)
    shims = tmp_path / "shims"
    shims.mkdir()
    for exe in ("ls", "grep", "tmux"):
        own = f"cat '{sessions}'" if exe == "tmux" else f'PATH="$REAL" {exe} "$@"'
        hit = LOOKS[look][1] if LOOKS[look][0] == exe else "never"
        move = f"[ -e '{moved}' ] || {{ : >'{moved}'; {_advance(folder, sessions, then)}; }}"
        (shims / exe).write_text(f"""#!/bin/sh
case " $* " in {hit}) hit=1 ;; *) hit= ;; esac
[ -z "$hit" ] || [ {when} != before ] || {{ {move}; }}
{own}; rc=$?
[ -z "$hit" ] || [ {when} != after ] || {{ {move}; }}
exit $rc
""")
        (shims / exe).chmod(0o755)
    res = subprocess.run(["sh", "-s"], input=probe.PROBE_SCRIPT.replace("__TOOLS__", "true"), capture_output=True, text=True,
                         timeout=60, env={**os.environ, "HOME": str(tmp_path), "REAL": os.environ["PATH"],
                                          "PATH": f"{shims}:{os.environ['PATH']}"})
    assert moved.exists(), "the probe never took this look"
    now = time.time()
    view = json.loads(json.dumps({"name": HOST, **probe.parse_probe(res.stdout, []), "driver_ts": now, "rtt_s": 1.0}))
    lanes.save({"id": LID, "host": HOST, "state": "reserved", "created_ts": now - 60, "pid": os.getpid(), "title": "t",
                "command": "true", "needs": {}})
    try:
        beside = lanes.pending_by_host(now, [view]).get(HOST, 0)
        assert view["lanes_running"] + beside == 1, (view["lanes_running"], beside, view["lane_ids"], view["lane_ids_new"])
    finally:
        lanes._path(LID).unlink(missing_ok=True)


def test_a_folder_left_without_a_status_is_not_new_for_ever(tmp_path):
    folder = tmp_path / ".fleet" / "lanes" / LID
    folder.mkdir(parents=True)
    os.utime(folder, (time.time() - 3600,) * 2)
    res = subprocess.run(["sh", "-s"], input=probe.PROBE_SCRIPT.replace("__TOOLS__", "true"), capture_output=True, text=True,
                         timeout=60, env={**os.environ, "HOME": str(tmp_path)})
    view = probe.parse_probe(res.stdout, [])
    assert (view["lane_ids"], view["lane_ids_new"], view["lanes_running"]) == ([LID], [], 0)


def test_a_lane_whose_session_opens_during_the_look_still_holds_its_slot(tmp_path):
    """`lane_active` decides whether another lane may take a slot or a block of ports."""
    runner, folder = tmp_path / ".fleet" / "bin" / "lane", tmp_path / ".fleet" / "lanes" / "opening"
    runner.parent.mkdir(parents=True)
    folder.mkdir(parents=True)
    shutil.copy(ROOT / "worker" / "lane", runner)
    now = int(time.time())
    (folder / "status").write_text(f"state=starting\ncreated_epoch={now}\n")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    # No session at the first look; it opens right after.
    (bin_ / "tmux").write_text(f"#!/bin/sh\nprintf 'state=running\\ncreated_epoch={now}\\n' >'{folder}/status'\nexit 1\n")
    (bin_ / "tmux").chmod(0o755)
    res = subprocess.run(["bash", "-c", '. "$0" features >/dev/null; lane_active opening', str(runner)], timeout=30,
                         env={**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_}:{os.environ['PATH']}"})
    assert res.returncode == 0
