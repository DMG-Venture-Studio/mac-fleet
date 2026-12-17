"""Red lane (delta): a cached collection must follow a config file named as `-cFILE`.

The fix keys any file the pytest arguments name, so `-c ci.ini` and `--config-file=ci.ini` are keyed
by content. pytest also takes the short option with its value attached, `-cci.ini` (argparse), and
that file is not in the key: editing it (here, python_files) changes which tests exist, and the next
`fleet test` reuses the old list, so the newly selected failing test never runs.
"""

import json
import subprocess

from test_fleet_test import _test, suite  # noqa: F401  (fixture)
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)

INI = "[pytest]\nmarkers =\n    serial: one at a time\n    slow: slow\npython_files = {files}\n"


def _run(capsys):
    rc, out, err = _test(capsys, "--json", "--collect-local", "--shards", "1", "--",
                         "-cci.ini", "--rootdir=.", "-m", "not serial", "tests")
    return rc, json.loads(out), err


@needs_tmux
def test_editing_a_config_file_named_with_an_attached_c_collects_afresh(suite, capsys):  # noqa: F811
    ini = suite / "pkg" / "ci.ini"
    ini.write_text(INI.format(files="test_*.py"))
    (suite / "pkg" / "tests" / "check_more.py").write_text("def test_more():\n    assert False, 'check ran'\n")
    subprocess.run(["git", "-C", str(suite), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(suite), "commit", "-qm", "ci.ini"], check=True)
    rc, first, err = _run(capsys)
    assert first["collection"] == "collected", err
    assert not [f for f in first["failures"] if "check_more.py" in f["id"]]
    assert [f for f in first["failures"] if "test_math.py::test_broken" in f["id"]], (first["failures"], err)
    ini.write_text(INI.format(files="test_*.py check_*.py"))
    rc, second, err = _run(capsys)
    ids = [f["id"] for f in second["failures"]]
    assert any("check_more.py::test_more" in i for i in ids), (second["collection"], ids)
