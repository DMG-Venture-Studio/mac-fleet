"""Red lane (delta 2): a cached collection must follow a file of arguments named as `@FILE`.

pytest (8.2 and later) reads more arguments from a file named with `@`: `pytest @sel.txt tests`.
The cache key follows every file the arguments name by content (`-c ci.ini`, `-cci.ini`,
`--config-file=ci.ini`, a test file), but not `@sel.txt`. Editing it (here, dropping a
`--deselect`) changes which tests exist, and the next `fleet test` reuses the old list: the
test it no longer deselects, a failing one, never runs and the run reports green.
"""

import json
import subprocess

from test_fleet_test import _test, suite  # noqa: F401  (fixture)
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)

BROKEN = "pkg/tests/test_math.py::test_broken"


def _run(capsys):
    rc, out, err = _test(capsys, "--json", "--collect-local", "--shards", "1", "--",
                         "-m", "not serial", "@sel.txt", "tests")
    return rc, json.loads(out), err


@needs_tmux
def test_editing_an_at_file_of_arguments_collects_afresh(suite, capsys):  # noqa: F811
    sel = suite / "pkg" / "sel.txt"
    sel.write_text("--deselect=pkg/tests/test_math.py::test_broken\n")
    subprocess.run(["git", "-C", str(suite), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(suite), "commit", "-qm", "sel.txt"], check=True)
    rc, first, err = _run(capsys)
    assert first["collection"] == "collected", err
    assert BROKEN not in [f["id"] for f in first["failures"]], (first["failures"], err)
    sel.write_text("-p no:randomly\n")  # the deselect is gone: test_broken is selected again
    rc, second, err = _run(capsys)
    ids = [f["id"] for f in second["failures"]]
    assert BROKEN in ids and rc == 1, (second["collection"], rc, ids, err)
