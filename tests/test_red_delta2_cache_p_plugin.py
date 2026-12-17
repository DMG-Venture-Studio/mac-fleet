"""Red lane (delta 2): a cached collection must follow a plugin module the arguments name with `-p`.

`fleet test -- -p selplugin tests` loads `selplugin.py` from the repository as a pytest plugin.
The arguments name that file (as a module), and it decides which tests exist (here, through
`pytest_collection_modifyitems`), but the cache key follows only files the arguments name as
paths. Editing the plugin so it no longer deselects a failing test leaves the key unchanged, the
next `fleet test` reuses the old list, and that test never runs.
"""

import json
import subprocess

from test_fleet_test import _test, suite  # noqa: F401  (fixture)
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)

BROKEN = "pkg/tests/test_math.py::test_broken"
PLUGIN = """
def pytest_collection_modifyitems(config, items):
    drop = [i for i in items if i.name in {names!r}]
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = [i for i in items if i not in drop]
"""


def _run(capsys):
    rc, out, err = _test(capsys, "--json", "--collect-local", "--shards", "1", "--",
                         "-m", "not serial", "-p", "selplugin", "tests")
    return rc, json.loads(out), err


@needs_tmux
def test_editing_a_p_plugin_module_collects_afresh(suite, capsys):  # noqa: F811
    plugin = suite / "pkg" / "selplugin.py"
    plugin.write_text(PLUGIN.format(names={"test_broken"}))
    subprocess.run(["git", "-C", str(suite), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(suite), "commit", "-qm", "selplugin"], check=True)
    rc, first, err = _run(capsys)
    assert first["collection"] == "collected", err
    assert BROKEN not in [f["id"] for f in first["failures"]], (first["failures"], err)
    plugin.write_text(PLUGIN.format(names=set()))  # deselects nothing now
    rc, second, err = _run(capsys)
    ids = [f["id"] for f in second["failures"]]
    assert BROKEN in ids and rc == 1, (second["collection"], rc, ids, err)
