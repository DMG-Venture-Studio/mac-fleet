"""The version rows of `fleet doctor`: every state, and that reading them changes nothing."""

import http.client
import json
import os
import shutil
import subprocess
import urllib.error
from pathlib import Path

import pytest

from fleet_lib import config, doctor, fix, mesh, remote, update, versions

SERIAL = versions.SERIAL_PLUGIN
FLEET = versions.FLEET_PLUGIN

# A stand-in `claude` that answers from $HOME/claude.json and logs every call.
CLAUDE = r"""#!/usr/bin/env python3
import json, os, sys
home = os.environ["HOME"]
d = json.load(open(home + "/claude.json"))
open(home + "/claude.calls", "a").write(" ".join(sys.argv[1:]) + "\n")
if sys.argv[1:] == ["--version"]:
    print(d["version"] + " (Claude Code)")
elif sys.argv[1:] == ["plugin", "list", "--json"]:
    cwd = os.path.realpath(os.getcwd())
    out = []
    for p in d["plugins"]:
        on = p.get("enabled", True) if "enabled_in" not in p else cwd in [os.path.realpath(x) for x in p["enabled_in"]]
        out.append({**{k: v for k, v in p.items() if k != "enabled_in"}, "enabled": on})
    print(json.dumps(out))
else:
    sys.exit(2)
"""


def plugin(pid=FLEET, version="1.0.0", scope="user", project=None, **kw):
    p = {"id": pid, "version": version, "scope": scope, "installPath": "/x", **kw}
    if project:
        p["projectPath"] = str(project)
    return p


def mac(home: Path, plugins=(), version="2.0.0", markets=None, settings=None):
    home.mkdir(parents=True, exist_ok=True)
    (home / "claude.json").write_text(json.dumps({"version": version, "plugins": list(plugins)}))
    pl = home / ".claude" / "plugins"
    pl.mkdir(parents=True, exist_ok=True)
    (pl / "known_marketplaces.json").write_text(json.dumps(markets or {}))
    (home / ".claude" / "settings.json").write_text(json.dumps(settings or {}))


def market(folder: Path, name: str, plugin_name: str, version: str) -> dict:
    (folder / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (folder / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": name, "plugins": [{"name": plugin_name, "source": "./p"}]}))
    (folder / "p" / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (folder / "p" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": plugin_name, "version": version}))
    return {name: {"source": {"source": "directory", "path": str(folder)}, "installLocation": str(folder)}}


@pytest.fixture
def standin(tmp_path, monkeypatch):
    """A main Mac and fake workers under tmp_path, each with its own stand-in `claude` state."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "claude").write_text(CLAUDE)
    (bin_ / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path / "main"))
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(tmp_path / "workers"))
    monkeypatch.setattr(config, "STATE", tmp_path / "state")
    monkeypatch.setattr(versions, "claude_latest", lambda channel, timeout=8: ("2.0.0", ""))
    monkeypatch.setattr(versions, "fleet_latest", lambda: ("0.0.1", ""))
    mac(tmp_path / "main")
    return tmp_path


def rows(standin, names=("w1",), offline=None):
    cfg = config.load()
    return {(r.mac, r.item, r.project): r for r in versions.gather(cfg, list(names), offline)}


def lane(home: Path, text: bytes) -> None:
    (home / ".fleet" / "bin").mkdir(parents=True, exist_ok=True)
    (home / ".fleet" / "bin" / "lane").write_bytes(text)


@pytest.mark.parametrize("have,state", [("1.0.0", "behind"), ("2.0.0", "current"), ("3.0.0", "ahead"),
                                         ("2.0", "current")])
def test_every_dotted_state(standin, have, state):
    mac(standin / "workers" / "w1", version=have)
    assert rows(standin)["w1", "claude-code", ""].state == state


def test_lane_runner_is_current_or_behind_never_ahead(standin):
    mac(standin / "workers" / "w1")
    lane(standin / "workers" / "w1", (config.ROOT / "worker" / "lane").read_bytes())
    r = rows(standin)["w1", "lane-runner", ""]
    assert r.state == "current" and r.version == r.latest == versions.lane_sha()[:12]
    lane(standin / "workers" / "w1", b"#!/bin/sh\n# newer than anything\n")
    assert rows(standin)["w1", "lane-runner", ""].state == "behind"


def test_never_current_without_a_latest(standin, monkeypatch):
    mac(standin / "workers" / "w1", [plugin()])  # no marketplace added there
    monkeypatch.setattr(versions, "claude_latest", lambda c, timeout=8: (None, "offline npm"))
    got = rows(standin)
    assert got["w1", "claude-code", ""].state == "unknown"
    assert got["w1", "claude-code", ""].reason == "offline npm"
    assert got["w1", "fleet-plugin", ""].state == "unknown"
    assert "isn't added" in got["w1", "fleet-plugin", ""].reason


def test_private_or_gone_marketplace_is_unknown(standin):
    mac(standin / "workers" / "w1", [plugin()],
        markets={"mac-fleet": {"source": {"source": "directory", "path": str(standin / "gone")}}})
    r = rows(standin)["w1", "fleet-plugin", ""]
    assert r.state == "unknown" and "private, gone or unreadable" in r.reason


def test_unreadable_version_and_offline_worker_are_unknown(standin):
    mac(standin / "workers" / "w1", version="garbage")
    got = rows(standin, ("w1", "w2"), {"w2": "no answer"})
    assert got["w1", "claude-code", ""].state == "unknown"
    assert got["w2", "claude-code", ""].reason == "offline: no answer"
    assert got["w2", "lane-runner", ""].state == "unknown"


def test_serial_build_only_where_the_project_says_enabled_and_deleted_is_unknown(standin):
    on, off = standin / "proj-on", standin / "proj-off"
    on.mkdir()
    off.mkdir()
    m = market(standin / "mp", "serial-build-harness", "serial-build", "1.1.0")
    mac(standin / "workers" / "w1", markets=m, plugins=[
        plugin(SERIAL, scope="project", project=on, enabled_in=[str(on)]),
        plugin(SERIAL, scope="project", project=off, enabled_in=[]),
        plugin(SERIAL, scope="project", project=standin / "deleted")])
    got = rows(standin)
    projects = {k[2] for k in got if k[:2] == ("w1", "serial-build")}
    assert projects == {str(on), "(deleted)"}
    assert got["w1", "serial-build", str(on)].state == "behind"
    assert got["w1", "serial-build", "(deleted)"].state == "unknown"
    assert "deleted" in got["w1", "serial-build", "(deleted)"].reason


def test_a_record_shadowed_by_the_repository_roots_is_left_out(standin):
    root = standin / "repo"
    sub = root / "sub"
    sub.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    m = market(standin / "mp", "serial-build-harness", "serial-build", "1.1.0")
    mac(standin / "workers" / "w1", markets=m, plugins=[
        plugin(SERIAL, "1.1.0", scope="local", project=root),
        plugin(SERIAL, "0.1.0", scope="local", project=sub)])
    got = rows(standin)
    assert {k[2] for k in got if k[:2] == ("w1", "serial-build")} == {str(root)}


def test_no_checkout_row_on_a_worker(standin):
    mac(standin / "workers" / "w1")
    assert ("w1", "fleet", "") not in rows(standin)


def test_a_planted_secret_is_never_reported(standin):
    secret = "sk-ant-oat01-PLANTED-SECRET-abcdefghijklmnop"
    mac(standin / "workers" / "w1", settings={"env": {"CLAUDE_CODE_OAUTH_TOKEN": secret, "DISABLE_AUTOUPDATER": "1"}},
        markets={"mac-fleet": {"source": {"source": "git", "url": f"https://x:{secret}@h/r"}}}, plugins=[plugin()])
    (standin / "workers" / "w1" / ".fleet").mkdir()
    (standin / "workers" / "w1" / ".fleet" / "secrets.env").write_text(f"export T={secret}\n")
    res = remote.run_script("w1", versions.read_script(lane=True))
    assert secret not in res.stdout.decode() + res.stderr.decode()
    assert secret not in json.dumps(versions.as_dicts(list(rows(standin).values())))


def snapshot(root: Path) -> dict:
    return {str(p): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file() and p.name != "claude.calls"}


def test_plain_doctor_changes_nothing(standin, monkeypatch):
    mac(standin / "workers" / "w1", [plugin()])
    (config.STATE / "versions").mkdir(parents=True)
    (config.STATE / "versions" / "held.json").write_text("{}")
    mesh_known = {"w1": {"hostname": "w1", "ip": "127.0.0.1", "user": "x"}}
    monkeypatch.setattr(mesh, "load_known", lambda: mesh_known)

    def git(*a):
        return subprocess.run(["git", "-C", str(config.ROOT), *a], capture_output=True, text=True).stdout

    before = (snapshot(standin / "workers"), snapshot(config.STATE / "versions"), git("rev-parse", "HEAD"),
              git("for-each-ref"))
    report = doctor.run(config.load(), engines_check=False, reboot_check=False)
    after = (snapshot(standin / "workers"), snapshot(config.STATE / "versions"), git("rev-parse", "HEAD"),
             git("for-each-ref"))
    assert before == after
    calls = (standin / "workers" / "w1" / "claude.calls").read_text().splitlines()
    assert {c for c in calls if c.startswith("plugin")} == {"plugin list --json"}
    assert any(r["mac"] == "w1" for r in report["versions"])
    assert "Versions:" in "\n".join(doctor.render(report))
    assert not [f for f in report["findings"] if f["area"] == "versions" and f["severity"] == "error"]


FOLDERS = ["caf\u00e9", "cafe\u0301", "\u65e5\u672c\u8a9e", "a b", "tab\there", "line\nbreak", "sep\u2028x", "100%41", "it's \"$HOME\"", "back\\slash"]


@pytest.mark.parametrize("name", FOLDERS)
def test_every_folder_name_is_read_as_it_is(standin, monkeypatch, name):
    project = standin / name
    project.mkdir()
    m = market(standin / "mp", "serial-build-harness", "serial-build", "1.1.0")
    for home in (standin / "main", standin / "workers" / "w1"):
        mac(home, [plugin(SERIAL, scope="project", project=project)], markets=m)
    monkeypatch.setattr(versions.ws, "configured", lambda cfg: [versions.ws.Repo("p", project, False)])
    for name_, home in ((config.DRIVER, "main"), ("w1", "workers/w1")):
        got = versions.read(name_, [str(project)] if name_ == config.DRIVER else ())
        assert [p.project for p in got.plugins] == [str(project)]
        assert got.markets["serial-build-harness"]["clone"] == str(standin / "mp")
    assert rows(standin)["w1", "serial-build", str(project)].state == "behind"


@pytest.mark.parametrize("name", ["caf\u00e9", "\u65e5\u672c\u8a9e", "a b"])
def test_a_drivers_folder_is_read_as_it_is(standin, name):
    (standin / name).mkdir()
    (standin / "bin" / "ps").write_text("#!/bin/sh\necho \" 7 claude -p x\"\n")
    escaped = "".join(chr(b) if b < 128 else f"\\x{b:02x}" for b in str(standin / name).encode())
    for text in (str(standin / name), escaped):  # lsof escapes an accent when it has no UTF-8 locale
        (standin / "bin" / "lsof").write_text(f"#!/bin/sh\ncat <<'X'\nn{text}\nX\n")
        for exe in ("ps", "lsof"):
            (standin / "bin" / exe).chmod(0o755)
        assert fix.drivers("w1") == [str(standin / name)]


@pytest.mark.parametrize("have,latest,state", [
    ("1.1.0-rc.1", "1.1.0", "behind"), ("1.1.0", "1.1.0-rc.1", "ahead"), ("1.1.0-rc.2", "1.1.0-rc.10", "behind"),
    ("1.1.0-alpha", "1.1.0-alpha.1", "behind"), ("1.1.0-1", "1.1.0-alpha", "behind"), ("1.1.0-rc.1", "1.1.0-rc.1", "current"),
    ("1.1.0+build.5", "1.1.0", "current"), ("v1.1.0", "1.1.0", "current"), ("1.1", "1.1.0", "current"),
    ("1.1.0rc1", "1.1.0", "unknown"), ("1.1.0 beta", "1.1.0", "unknown"), ("1.1.x", "1.1.0", "unknown"),
    ("\u0661.1.0", "1.1.0", "unknown"), ("", "1.1.0", "unknown"), ("1.1.0", "", "unknown")])
def test_every_shape_of_version_is_compared_or_unknown(standin, have, latest, state):
    assert versions.judge(have, latest)[0] == state
    m = market(standin / "mp", "mac-fleet", "fleet", latest)
    mac(standin / "workers" / "w1", [plugin(version=have)], markets=m)
    assert rows(standin)["w1", "fleet-plugin", ""].state == state


def test_claude_codes_own_pre_release_is_not_current(standin):
    mac(standin / "workers" / "w1", version="2.0.0-rc.1")
    assert rows(standin)["w1", "claude-code", ""].state == "behind"


@pytest.mark.parametrize("value,off", [("1", True), ("true", True), ("0", False), ("false", False), ("", False)])
def test_automatic_updates_read_as_off_only_when_they_are(standin, value, off):
    mac(standin / "workers" / "w1", settings={"env": {"DISABLE_AUTOUPDATER": value}})
    assert versions.read("w1").noauto is off


class Answer:
    def __init__(self, body=b"", error=None):
        self.body, self.error = body, error

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        if self.error:
            raise self.error
        return self.body


NETWORK = {
    "refused": urllib.error.URLError("refused"), "timeout on connecting": TimeoutError(),
    "not HTTP": http.client.BadStatusLine("x"), "closed early": http.client.RemoteDisconnected(),
    "cut off": Answer(error=http.client.IncompleteRead(b"{")), "reset partway": Answer(error=ConnectionResetError()),
    "timeout partway": Answer(error=TimeoutError()), "half an answer": Answer(b'{"latest": "2.'),
    "not UTF-8": Answer(b"\xff\xfe"), "empty": Answer(), "a list": Answer(b"[1]"),
    "a number for a version": Answer(b'{"latest": 2, "version": 2, "plugins": 2}')}


@pytest.mark.parametrize("how", NETWORK)
def test_no_failed_network_read_stops_the_rest(monkeypatch, how):
    def urlopen(url, timeout):
        if isinstance(NETWORK[how], Exception):
            raise NETWORK[how]
        return NETWORK[how]

    monkeypatch.setattr(update.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(shutil, "which", lambda name: None)  # no `gh`: the anonymous read
    github = {"source": "github", "where": "o/r"}
    for read in (lambda: versions.claude_latest("latest"), lambda: versions.plugin_latest(FLEET, github),
                 lambda: update.latest_version("o/r")):
        v, why = read()
        assert v is None and why


@pytest.mark.parametrize("answer", ["[1]", "2", '{"version": 2}', "{"])
def test_an_odd_answer_from_gh_stops_nothing(monkeypatch, tmp_path, answer):
    gh = tmp_path / "gh"
    gh.write_text(f"#!/bin/sh\necho '{answer}'\n")
    gh.chmod(0o755)
    monkeypatch.setattr(shutil, "which", lambda name: str(gh))
    monkeypatch.setattr(update.urllib.request, "urlopen", lambda url, timeout: Answer(error=TimeoutError()))
    assert versions.plugin_latest(FLEET, {"source": "github", "where": "o/r"})[0] is None
    assert update.latest_version("o/r")[0] is None
