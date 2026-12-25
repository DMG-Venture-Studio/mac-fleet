"""Putting fleet's checkout back never takes commits off the branch someone is working on in it."""

import subprocess

from fleet_lib import config, fix, versions
from test_fix import ME, args, macs  # noqa: F401 - macs is the fixture


def git(root, *a):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(root, text):
    (root / "file").write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", text)


def test_the_undo_leaves_a_topic_branch_alone(macs, monkeypatch, capsys):  # noqa: F811
    origin, checkout = macs.root / "origin", macs.root / "checkout"
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
    commit(origin, "1.0.0")
    subprocess.run(["git", "clone", "-q", str(origin), str(checkout)], check=True)
    commit(origin, "2.0.0")
    monkeypatch.setattr(config, "ROOT", checkout)
    assert fix.pull_fleet(versions.Row(ME, "fleet", "", "1.0.0", "2.0.0", "behind"))["status"] == "done"

    git(checkout, "checkout", "-q", "-b", "topic")
    commit(checkout, "a day of work")
    work = git(checkout, "rev-parse", "HEAD")
    monkeypatch.setattr(versions, "checkout_row", lambda: versions.Row(ME, "fleet", "", "2.0.0", "2.0.0", "current"))
    fix.run(args(fix=False, pin="fleet=1.0.0", only="this-mac"), up=None)  # the undo --fix printed
    assert git(checkout, "rev-parse", "topic") == work, f"the commit is gone from its branch: {capsys.readouterr().out}"
