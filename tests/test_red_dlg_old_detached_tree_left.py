"""Red: a detached local job started by the fleet before this upgrade leaves its whole checkout behind.

Before, a local detached job ran in <state>/detached/<handle>/tree and `fleet wait` removed that copy once it
had read the output. The checkout is now named tree.noindex and `fleet wait` removes only that name, so a job
started before the upgrade and collected after it keeps a full copy of the repository on disk, which no later
`fleet wait` (the handle is collected) or other command removes.
"""

import json
import time

from fleet_lib import cli, config, events


def test_wait_removes_the_checkout_of_a_job_started_before_the_upgrade(capsys):
    handle = "red-dlg-old-tree"
    d = config.STATE / "detached" / handle
    (d / "tree" / "src").mkdir(parents=True)
    (d / "tree" / "src" / "big.bin").write_bytes(b"x" * 4096)  # the snapshot's files, as the old start_local made them
    now = time.time()
    # The record, lock, log and exit code exactly as the fleet before driver-load-guard wrote them for a finished job.
    (d / "record.json").write_text(json.dumps({
        "handle": handle, "kind": "local", "command": "echo old", "run": "echo old", "snapshot": "0" * 40,
        "host": "local", "keep": False, "cpus": 4, "created": events.now_iso(), "started_ts": now - 5}))
    (d / "lock").write_text("")
    (d / "log").write_bytes(b"old\n")
    (d / "rc").write_text(json.dumps({"rc": 0, "ended": events.now_iso(), "ended_at": now}))
    capsys.readouterr()
    rc = cli.main(["wait", "--interval", "0.2", handle])
    out, _ = capsys.readouterr()
    assert (rc, out) == (0, "old\n")  # still collected: output and exit code come back
    assert not (d / "tree").exists(), "the pre-upgrade job's checkout is still on disk after fleet wait collected it"
