"""The two lines a new session gets after an update: the changelog line once, and "restart to pick up fleet"."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from fleet_lib import config, status
from test_status import HOOK, ROOT, _env, _fake_fleet, down, up, write_state
from test_status import home  # noqa: F401 - the fixture
from timing import within

VERSION = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text())["version"]
NEWS = f"fleet is now {VERSION}:"


def fleet(tmp_path):
    return _fake_fleet(tmp_path, f'exec {sys.executable} -m fleet_lib "$@"')


def hook(home, exe, **extra):
    env = _env(home, FLEET_HOOK_FLEET=str(exe), FLEET_HOOK_TIMEOUT="60", **extra)
    started = time.monotonic()
    res = subprocess.run(["bash", str(HOOK)], input="{}", capture_output=True, text=True, env=env, cwd=ROOT)
    return res, time.monotonic() - started


def marker(home) -> Path:
    return home / "state" / "announced" / VERSION


@pytest.fixture
def ready(home):  # noqa: F811
    write_state(home / "state", [up("a"), up("b")])
    return home


def test_the_changelog_line_is_said_once(ready, tmp_path):
    first, _ = hook(ready, fleet(tmp_path))
    second, _ = hook(ready, fleet(tmp_path))
    assert NEWS in first.stdout and NEWS not in second.stdout and second.stdout.startswith("fleet ready")
    assert Path(f"{marker(ready)}.shown").exists()


def test_two_sessions_in_one_second_show_it_once(ready, tmp_path):
    exe, out = fleet(tmp_path), []
    threads = [threading.Thread(target=lambda: out.append(hook(ready, exe)[0].stdout)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(NEWS in x for x in out) == 1


def test_a_run_that_timed_out_does_not_use_up_the_news(ready, tmp_path):
    marker(ready).parent.mkdir(parents=True)
    marker(ready).touch()  # claimed, never shown
    assert status.claim_news(marker(ready), time.time()) is False  # it may still be printing
    assert status.claim_news(marker(ready), time.time() + status.NEWS_STALE_S + 1) is True


def test_only_the_hooks_own_call_claims(ready, tmp_path, capsys):
    status.run(hook=True, refresh=False)
    assert NEWS not in capsys.readouterr().out and not marker(ready).exists()


def test_said_offline_too(home, tmp_path):  # noqa: F811
    write_state(home / "state", [down("a"), down("b")])
    res, _ = hook(home, fleet(tmp_path))
    assert res.stdout.startswith("fleet offline") and NEWS in res.stdout


def test_no_entry_says_nothing_and_a_long_one_says_one_line():
    assert status.changelog_line("9.9.9", "# Changelog\n\n## 9.9.90 (x)\n\nother\n") == ""
    assert status.changelog_line("1.0", "## 1.0.1 (x)\n\nno\n") == ""
    long = status.changelog_line("1.0", "## 1.0 (x)\n\n" + "word " * 500 + "\n\nmore\n## 0.9\n")
    assert "\n" not in long and len(long) < 340


def plugin_install(home, loaded, installed):
    root = home / "loaded" / ".claude-plugin"
    root.mkdir(parents=True)
    (root / "plugin.json").write_text(json.dumps({"version": loaded}))
    plugins = home / "home" / ".claude" / "plugins"
    plugins.mkdir(parents=True)
    (plugins / "installed_plugins.json").write_text(json.dumps(
        {"version": 2, "plugins": {"fleet@mac-fleet": [{"scope": "user", "version": installed}]}}))
    return {"CLAUDE_PLUGIN_ROOT": str(home / "loaded")}


@pytest.mark.parametrize("loaded,installed,said", [("0.9.0", "0.10.0", True), ("0.10.0", "0.10.0", False),
                                                    ("0.11.0", "0.10.0", False),
                                                    ("0.10.0-rc.1", "0.10.0", True)])
def test_restart_is_said_only_when_the_session_is_older(home, monkeypatch, loaded, installed, said):  # noqa: F811
    for k, v in plugin_install(home, loaded, installed).items():
        monkeypatch.setenv(k, v)
    assert (status.news()[1] == f"restart to pick up fleet {installed}") is said


@pytest.mark.parametrize("damage", ["missing", "junk"])
def test_missing_or_damaged_files_say_nothing(ready, tmp_path, damage):
    extra = plugin_install(ready, "0.1.0", "0.2.0")
    installed = ready / "home" / ".claude" / "plugins" / "installed_plugins.json"
    if damage == "missing":
        installed.unlink()
    else:
        installed.write_text("{not json")
    res, _ = hook(ready, fleet(tmp_path), **extra)
    assert res.returncode == 0 and res.stderr == "" and "restart" not in res.stdout


def test_a_sleeping_fleet_is_cut_off(ready, tmp_path):
    env = _env(ready, FLEET_HOOK_FLEET=str(_fake_fleet(tmp_path, "sleep 30")), FLEET_HOOK_TIMEOUT="1",
               FLEET_HOOK_REFRESH="0")
    started = time.monotonic()
    res = subprocess.run(["bash", str(HOOK)], input="{}", capture_output=True, text=True, env=env, cwd=ROOT)
    within(time.monotonic() - started, 1.0, "the hook's cut-off")
    assert (res.returncode, res.stdout) == (0, "")


def test_among_six_lines_restart_and_the_error_line_stay_and_lanes_go_first(ready):
    s = status.summary()
    s["repo"] = {"lanes_running": [{"id": "l1"}]}
    text = status.hook_text(s, "fleet is now 9: x", "restart to pick up fleet 9").splitlines()
    assert len(text) == 6
    assert any("FLEET-ERROR" in x for x in text) and text[-1] == "restart to pick up fleet 9"
    assert not any("lane(s) running" in x for x in text)


@pytest.mark.parametrize("step", ["open", "flock", "fstat", "utime"])
def test_a_lapsed_claim_is_taken_over_once_wherever_a_second_session_cuts_in(tmp_path, monkeypatch, step):
    """The second session runs start to end just before each step of the first's take-over."""
    mark = tmp_path / "announced" / "9.9.9"
    mark.parent.mkdir()
    mark.touch()
    os.utime(mark, (time.time() - 60,) * 2)
    code = ("import sys, time; from pathlib import Path; from fleet_lib import status; "
            "print(status.claim_news(Path(sys.argv[1]), time.time()), flush=True)")
    others = []

    def cut_in():
        if not others:
            others.append(subprocess.Popen([sys.executable, "-c", code, str(mark)], cwd=ROOT, stdout=subprocess.PIPE,
                                           text=True))
            if step in ("open", "flock"):
                others[0].wait(30)  # later steps hold the lock the second session waits for

    module = status.fcntl if step == "flock" else os
    real = getattr(module, step)
    monkeypatch.setattr(module, step, lambda *a, **kw: (cut_in(), real(*a, **kw))[1])
    mine = status.claim_news(mark, time.time())
    monkeypatch.undo()
    assert [mine, others[0].communicate(timeout=30)[0].strip() == "True"].count(True) == 1
