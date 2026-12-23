"""The CLI surface agents read: help with examples, short usage errors, errors with a fix, --json errors,
--fields, --envelope, quiet notes, plain board text off a terminal, --version and shell completion."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from fleet_lib import board as board_mod
from fleet_lib import cli, out, top

ROOT = Path(__file__).resolve().parent.parent


def fleet(tmp_path: Path, *argv: str, **env) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if k not in ("FLEET_CONFIG", "FLEET_LANE", "FLEET_STATE", "FLEET_QUIET")}
    e.update(FLEET_HOME=str(tmp_path / "fh"), HOME=str(tmp_path / "home"), FLEET_HOSTNAME_OVERRIDE="driver-mac",
             FLEET_STATUS_REFRESH="0", PYTHONPATH=str(ROOT), **env)
    return subprocess.run([sys.executable, "-m", "fleet_lib", *argv], capture_output=True, text=True, env=e, cwd=tmp_path)


@pytest.fixture(autouse=True)
def _reset_out():
    yield
    out.configure(None)


# ---------- discoverability ----------

def test_version(tmp_path):
    manifest = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text())
    res = fleet(tmp_path, "--version")
    assert res.returncode == 0 and res.stdout == f"fleet {manifest['version']}\n"


def test_every_command_has_help_and_the_main_ones_have_examples(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    top_help = capsys.readouterr().out
    assert "fleet help <command>" in top_help and "--fields" in top_help
    names = [ln.split()[0] for ln in top_help.split("<command>\n", 1)[1].split("\noptions:")[0].splitlines()
             if ln.startswith("    ") and not ln.startswith("     ")]
    assert {"exec", "test", "status", "help", "completion"} <= set(names)
    for name in names:
        assert cli.main(["help", name]) == 0
        text = capsys.readouterr().out
        assert text.startswith(f"usage: fleet {name}")
        if name in cli.EXAMPLES:
            assert "examples:" in text and cli.EXAMPLES[name][0][0] in text
    for name in ("exec", "test", "status", "lanes", "board", "doctor", "collect"):
        assert name in cli.EXAMPLES
    for name in ("exec", "run", "test", "preflight", "place", "doctor"):
        assert name in cli.EXIT_CODES
    cli.main(["help", "exec"])
    assert "exit codes:" in capsys.readouterr().out


def test_examples_only_use_flags_that_exist(capsys):
    """An example in --help that the parser rejects would teach agents a wrong command."""
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    capsys.readouterr()
    for name, examples in cli.EXAMPLES.items():
        for cmd, _ in examples:
            if not cmd.startswith("fleet "):
                continue
            words = cmd.split()[1:]
            flags = [w for w in words[1:] if w.startswith("-") and w != "--" and not w.startswith("--fields=")]
            if "--" in words:
                flags = [w for w in words[1:words.index("--")] if w.startswith("-")]
            cli.main(["help", words[0]])
            text = capsys.readouterr().out
            for f in flags:
                assert f in text, (cmd, f)


# ---------- errors ----------

def test_unknown_command_is_short_and_suggests(tmp_path):
    res = fleet(tmp_path, "exc")
    assert res.returncode == 2 and res.stdout == ""
    assert res.stderr == "fleet: error: unknown command 'exc'; did you mean exec?\n  fix: `fleet --help` lists commands\n"
    res = fleet(tmp_path)
    assert res.returncode == 2 and "a command is needed" in res.stderr and len(res.stderr) < 200


def test_unknown_flag_points_at_the_commands_help(tmp_path):
    res = fleet(tmp_path, "lanes", "--bogus")
    assert res.returncode == 2
    assert res.stderr.endswith("unrecognized arguments: --bogus\n  fix: `fleet lanes --help`\n")
    res = fleet(tmp_path, "lanes", "--json", "--bogus")
    err = json.loads(res.stdout)
    assert res.returncode == 2 and err["ok"] is False and err["exit"] == 2 and err["error"]["code"] == "USAGE"


def test_missing_job_file_is_an_error_with_a_fix_not_a_traceback(tmp_path):
    res = fleet(tmp_path, "run", str(tmp_path / "nope.toml"))
    assert res.returncode == 1 and "Traceback" not in res.stderr
    assert f"fleet: {tmp_path / 'nope.toml'}: no such file\n  fix: check the path" in res.stderr


def test_errors_say_how_to_fix_them_and_answer_in_json(tmp_path):
    res = fleet(tmp_path, "collect", "nosuch")
    assert res.returncode == 1 and res.stdout == ""
    assert "fleet: no lane nosuch\n  fix: `fleet lanes --all` lists lane ids\n" in res.stderr
    res = fleet(tmp_path, "collect", "nosuch", "--json")
    assert res.returncode == 1
    assert json.loads(res.stdout) == {"schema_version": 1, "command": "collect", "ok": False, "exit": 1, "error": {
        "code": "NOT_FOUND", "message": "no lane nosuch", "fix": "fleet lanes --all lists lane ids", "transient": False}}
    res = fleet(tmp_path, "rm", "nope")
    assert res.returncode == 1 and res.stdout == "" and "nope is not in the fleet\n  fix: `fleet ls`" in res.stderr


# ---------- --fields and --envelope ----------

def test_fields_selects_keys_of_objects_and_list_items(capsys):
    out.configure("x", fields="id,lane.host,nope")
    out.emit_json({"id": "a", "lane": {"host": "w1", "rc": 0}, "big": "x" * 100})
    assert json.loads(capsys.readouterr().out) == {"id": "a", "lane": {"host": "w1"}}
    out.configure("x", fields="id,state")
    out.emit_json([{"id": "a", "state": "done", "title": "t"}, {"id": "b", "state": "failed"}])
    res = capsys.readouterr()
    assert json.loads(res.out) == [{"id": "a", "state": "done"}, {"id": "b", "state": "failed"}]
    assert res.err == ""


def test_fields_says_which_names_matched_nothing(capsys):
    out.configure("x", fields="id,nope")
    out.emit_json({"id": "a", "state": "done"})
    assert capsys.readouterr().err == "fleet: --fields: no nope here (fields: id, state)\n"


def test_envelope_carries_the_exit_code_and_fleet_errors(capsys):
    out.configure("exec", envelope=True)
    out.emit_json({"dispatched": False, "state": "nothing_fits", "exit": 120, "why": "no worker reachable",
                   "fleet_error": True})
    assert capsys.readouterr().out == ""  # held until the exit code is known
    out.finish(120)
    env = json.loads(capsys.readouterr().out)
    assert (env["schema_version"], env["command"], env["ok"], env["exit"]) == (1, "exec", False, 120)
    assert env["data"]["state"] == "nothing_fits"
    assert env["error"] == {"code": "FLEET_NOTHING_FITS", "message": "no worker reachable",
                            "fix": "run the command locally; the fleet is optional", "transient": True}


def test_status_fast_path_takes_fields_and_envelope(tmp_path):
    res = fleet(tmp_path, "status", "--envelope", "--fields", "state,verdict")
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == {"schema_version": 1, "command": "status", "ok": True, "exit": 0,
                                      "data": {"state": "not_set_up", "verdict": "not set up"}}
    res = fleet(tmp_path, "status", "--fields", "state")  # implies --json
    assert json.loads(res.stdout) == {"state": "not_set_up"}
    res = fleet(tmp_path, "status", "--json")  # unchanged shape
    assert set(json.loads(res.stdout)) == {"state", "verdict", "local_below_min", "probe", "workers", "totals", "repo", "main_mac"}


# ---------- quiet ----------

def test_info_lines_follow_quiet_and_fleet_quiet(capsys, monkeypatch):
    out.configure("exec")
    out.info("progress")
    out.note("warning")
    assert capsys.readouterr().err == "fleet: progress\nfleet: warning\n"
    out.configure("exec", quiet=True)
    out.info("progress")
    out.note("warning")
    assert capsys.readouterr().err == "fleet: warning\n"
    out.configure("exec")
    monkeypatch.setenv("FLEET_QUIET", "1")
    out.info("progress")
    assert capsys.readouterr().err == ""


def test_exec_run_and_test_take_quiet(capsys):
    for name in ("exec", "run", "test"):
        cli.main(["help", name])
        assert "-q, --quiet" in capsys.readouterr().out


# ---------- the board off a terminal ----------

SNAP = {
    "totals": {"capacity": 6, "running": 1, "free": 5, "approved": 1, "proposed": 0, "sessions_here": 1},
    "driver": {"load_ratio": 0.5, "mem_free_pct": 40.0, "sessions_by_repo": {"web-app": 1}},
    "workers": [{"name": "w1", "reachable": True, "lanes_running": 1, "lanes_capacity": 6, "mem_free_pct": 50,
                 "load1": 1.0, "link": "lan", "on_ac": True, "cpu_speed_limit": 100, "docker": True},
                {"name": "w2", "reachable": False, "error": "ssh: timed out"}],
    "repos": [{"repo": "web-app", "sessions_here": 1, "lanes_running": 1, "approved": 1, "proposed": 0,
               "max_lanes": None, "priority": 1}],
    "lanes": [{"id": "1216-a1", "repo_name": "web-app", "host": "w1", "state": "running", "created_ts": 0,
               "title": "make test"}],
    "queue": [], "recent": [], "engines": [], "insights": [], "auto_drain": False,
}


def test_plain_board_has_the_facts_and_no_boxes_or_keys():
    text = top.plain(SNAP)
    assert text.splitlines()[0] == "mac-fleet: 1/2 workers up, 1/6 lanes running, 1 approved, 0 proposed, auto-drain off"
    for fact in ("w1", "1/6", "w2", "down", "ssh: timed out", "web-app", "1216-a1", "make test", "running"):
        assert fact in text
    assert not any(ch in text for ch in "─│╭╮╰╯█░›↑↓\x1b")
    assert "approve all" not in text


def test_board_prints_plain_text_when_not_a_terminal(monkeypatch, capsys):
    monkeypatch.setattr(board_mod, "snapshot", lambda *a, **k: SNAP)
    assert cli.main(["board"]) == 0
    assert capsys.readouterr().out == top.plain(SNAP) + "\n"


# ---------- completion ----------

def _complete(script: str, line: str) -> list[str]:
    words = line.split(" ")
    prog = (script + "\nCOMP_WORDS=(" + " ".join(f"'{w}'" for w in words) + f")\nCOMP_CWORD={len(words) - 1}\n"
            "_fleet\nprintf '%s\\n' \"${COMPREPLY[@]}\"\n")
    res = subprocess.run(["bash", "-c", prog], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return [w for w in res.stdout.splitlines() if w]


def test_bash_completion(tmp_path):
    res = fleet(tmp_path, "completion", "bash")
    assert res.returncode == 0 and "complete -o default -o bashdefault -F _fleet fleet" in res.stdout
    script = res.stdout
    assert subprocess.run(["bash", "-n"], input=script, text=True).returncode == 0
    assert _complete(script, "fleet ex") == ["exec"]
    assert set(_complete(script, "fleet exec --re")) == {"--remote-only"}
    assert _complete(script, "fleet engines pl") == ["plan"]
    assert _complete(script, "fleet help te") == ["test"]
    assert _complete(script, "fleet exec -- --re") == []  # after --, the command's own words
    if shutil.which("shellcheck"):
        sc = subprocess.run(["shellcheck", "-s", "bash", "-"], input=script, capture_output=True, text=True)
        assert sc.returncode == 0, sc.stdout


@pytest.mark.skipif(not shutil.which("zsh"), reason="no zsh (Linux CI)")
def test_zsh_completion_loads(tmp_path):
    res = fleet(tmp_path, "completion", "zsh")
    assert res.returncode == 0 and "bashcompinit" in res.stdout
    load = subprocess.run(["zsh", "-f", "-c", 'eval "$(cat)"; (( $+functions[_fleet] ))'], input=res.stdout,
                          capture_output=True, text=True, env={**os.environ, "HOME": str(tmp_path)})
    assert load.returncode == 0, load.stderr
