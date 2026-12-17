"""Red lane: a cached collection must follow every file pytest reads its configuration from.

pytest 9 reads `pytest.toml`, `.pytest.toml` and `.pytest.ini` as well as `pytest.ini`. Editing one
of them (here, python_files) changes which tests exist; the next `fleet test` must collect afresh.
"""

import json
import subprocess

import pytest

from test_fleet_test import _test, suite  # noqa: F401  (fixture)
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)

TOML = '[pytest]\nmarkers = ["serial: one at a time", "slow: slow"]\npython_files = {files}\n'
INI = "[pytest]\nmarkers =\n    serial: one at a time\n    slow: slow\npython_files = {files}\n"
CASES = {
    "pytest.toml": (TOML, '["test_*.py"]', '["test_*.py", "check_*.py"]'),
    ".pytest.toml": (TOML, '["test_*.py"]', '["test_*.py", "check_*.py"]'),
    ".pytest.ini": (INI, "test_*.py", "test_*.py check_*.py"),
}


def _run(capsys):
    rc, out, err = _test(capsys, "--json", "--collect-local", "--shards", "1", "--", "-m", "not serial", "tests")
    return rc, json.loads(out), err


@needs_tmux
@pytest.mark.parametrize("name", list(CASES))
def test_editing_a_pytest_config_file_collects_afresh(suite, capsys, name):  # noqa: F811
    text, before, after = CASES[name]
    (suite / "pytest.ini").unlink()
    (suite / name).write_text(text.format(files=before))
    (suite / "pkg" / "tests" / "check_more.py").write_text("def test_more():\n    assert False, 'check ran'\n")
    subprocess.run(["git", "-C", str(suite), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(suite), "commit", "-qm", name], check=True)
    first = _run(capsys)[1]
    assert first["collection"] == "collected"
    assert "pkg/tests/check_more.py::test_more" not in [f["id"] for f in first["failures"]]
    (suite / name).write_text(text.format(files=after))
    second = _run(capsys)[1]
    ids = [f["id"] for f in second["failures"]]
    assert "pkg/tests/check_more.py::test_more" in ids, (second["collection"], ids)
