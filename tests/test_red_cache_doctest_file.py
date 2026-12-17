"""Red lane: a cached collection must not hide a test file pytest collects by default.

pytest collects `test*.txt` files as doctests with no option at all (its default --doctest-glob).
Adding one is adding tests; a second `fleet test` must run it, not reuse the old id list.
"""

import json

from test_fleet_test import _test, suite  # noqa: F401  (fixture)
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


def _run(capsys):
    rc, out, err = _test(capsys, "--json", "--collect-local", "--shards", "1", "--", "-m", "not serial", "tests")
    return rc, json.loads(out), err


@needs_tmux
def test_a_new_doctest_text_file_runs_after_a_cached_collection(suite, capsys):  # noqa: F811
    first = _run(capsys)[1]
    assert first["collection"] == "collected"
    (suite / "pkg" / "tests" / "test_notes.txt").write_text(">>> 1 + 1\n3\n")
    rc, second, err = _run(capsys)
    ids = [f["id"] for f in second["failures"]]
    assert "pkg/tests/test_notes.txt::test_notes.txt" in ids, (second["collection"], ids, second["counts"])
