"""What is on each Mac and what is latest: the `fleet doctor` version rows.

Reading (one script, the same on the main Mac and a worker) is kept apart from comparing, which is pure.
Nothing here changes a version, pin or setting, and nothing fetches a git repository.
"""

from __future__ import annotations

import hashlib
import json
import shlex
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import unquote

from . import config, remote, semver, update
from . import worker_setup as ws

FLEET_PLUGIN = "fleet@mac-fleet"  # update.PLUGIN_ID; a literal because update imports this module
SERIAL_PLUGIN = "serial-build@serial-build-harness"
ITEMS = ("fleet", "lane-runner", "fleet-plugin", "serial-build", "claude-code")
NAMES = {"fleet": "fleet", "lane-runner": "lane runner", "fleet-plugin": "fleet plugin",
         "serial-build": "serial-build", "claude-code": "Claude Code"}
PLUGIN_ITEMS = {FLEET_PLUGIN: "fleet-plugin", SERIAL_PLUGIN: "serial-build"}
DIST_TAGS = "https://registry.npmjs.org/-/package/@anthropic-ai/claude-code/dist-tags"
PINNED = "pinned by fleet doctor --pin"

# Prints only version words, plugin names and folders: settings.json can hold secrets, so it is never echoed.
READ_PL = r"""
use strict; use warnings; use JSON::PP; use Cwd ();
my $home = $ENV{HOME};
# One value never reads as another: text stays the bytes the file system uses, and what would split a line is escaped.
sub out { print join("\t", map { my $x = defined $_ ? $_ : ""; $x =~ s/([%\t\r\n])/sprintf("%%%02X", ord $1)/ge; $x } @_), "\n" }
sub enc {
  my ($x) = @_;
  return [map { enc($_) } @$x] if ref $x eq "ARRAY";
  if (ref $x eq "HASH") { my %h; for my $k (keys %$x) { my $n = $k; utf8::encode($n); $h{$n} = enc($x->{$k}) } return \%h }
  utf8::encode($x) if defined $x && !ref $x;
  return $x;
}
sub json { my ($t) = @_; my $j = eval { decode_json($t) }; return enc($j) }
sub slurp { open(my $f, "<", $_[0]) or return undef; local $/; return json(scalar <$f>) }
sub claude { my $t = qx(claude @_ 2>/dev/null </dev/null); return $? == 0 ? $t : undef }
my $want = qr/^(?:fleet\@mac-fleet|serial-build\@serial-build-harness)$/;

my $v = claude("--version");
if (defined $v && $v =~ /^(\d+(?:\.\d+)+\S*)/) { out("claude", $1) }
else { out("error", "claude-code", "`claude --version` gave no version") }
my $settings = slurp("$home/.claude/settings.json") || {};
out("channel", $settings->{autoUpdatesChannel} || "latest");
out("noauto", 1) if (($settings->{env} || {})->{DISABLE_AUTOUPDATER} || "") =~ /^(?:1|true|yes|on)$/i;

# Settings files of a project that turn a marketplace's own updates on: `--pin` never changes those.
sub overrides {
  my ($d) = @_;
  return if Cwd::realpath($d) eq Cwd::realpath($home);
  for my $name ("mac-fleet", "serial-build-harness") {
    for my $f ("$d/.claude/settings.local.json", "$d/.claude/settings.json") {
      my $j = slurp($f); my $e = ref $j eq "HASH" ? $j->{extraKnownMarketplaces} : undef;
      my $m = ref $e eq "HASH" ? $e->{$name} : undef;
      next unless ref $m eq "HASH" && exists $m->{autoUpdate};
      out("updates", $name, $f) if $m->{autoUpdate};
      last;  # the first file that says decides
    }
  }
}

sub plugins { my $t = claude("plugin list --json"); return undef unless defined $t; my $j = json($t); return ref $j eq "ARRAY" ? $j : undef }
sub row { my ($p) = @_; out("plugin", $p->{id}, $p->{version}, $p->{scope}, $p->{projectPath}, $p->{installPath}) }
my $all = plugins();
if (!$all) { out("error", "plugins", "`claude plugin list --json` gave no list") }
else {
  my (%dirs, %gone);
  for my $p (@$all) {
    next unless $p->{id} =~ $want;
    my $dir = $p->{projectPath};
    if (!$dir) { row($p) if $p->{enabled} }
    elsif (-d $dir) { $dirs{$dir}{$p->{id} . "|" . $p->{scope}} = 1 }
    else { out("gone", $p->{id}, $dir) }
  }
  for my $dir (grep { -d $_ } @ARGV) { $dirs{$dir} ||= {} }
  for my $dir (sort keys %dirs) {
    next unless chdir $dir;
    my $top = qx(git rev-parse --show-toplevel 2>/dev/null); chomp $top;
    overrides($_) for $dir, ($top && Cwd::realpath($top) ne Cwd::realpath($dir) ? $top : ());
    my $here = plugins();
    if (!$here) { out("error", "serial-build", "`claude plugin list --json` failed in $dir"); next }
    # Claude Code resolves a folder inside a repository to its root: a record here that the root's shadows is
    # one no session loads and no update reaches, so it is left out.
    my %shadowed;
    if ($top && Cwd::realpath($top) ne Cwd::realpath($dir)) {
      for (@$here) { $shadowed{$_->{id}} = 1 if $_->{projectPath} && Cwd::realpath($_->{projectPath}) eq Cwd::realpath($top) }
    }
    for my $p (@$here) {
      next if $shadowed{$p->{id}} && $p->{projectPath} && $p->{projectPath} eq $dir;
      next unless $p->{id} =~ $want && $p->{enabled};
      if ($p->{projectPath}) { row($p) if $p->{projectPath} eq $dir }
      elsif ($p->{id} =~ /^serial-build/) { out("plugin", $p->{id}, $p->{version}, $p->{scope}, $dir, $p->{installPath}) }
    }
  }
  chdir $home;
}

my $known = slurp("$home/.claude/plugins/known_marketplaces.json") || {};
my $extra = $settings->{extraKnownMarketplaces} || {};
for my $name (sort keys %$known) {
  next unless $name eq "mac-fleet" || $name eq "serial-build-harness";
  my $m = $known->{$name}; my $s = $m->{source} || {};
  my $auto = exists(($extra->{$name} || {})->{autoUpdate}) ? $extra->{$name}{autoUpdate} : $m->{autoUpdate};
  out("market", $name, $s->{source}, $s->{repo} || $s->{path}, $auto ? 1 : 0, $m->{installLocation});
}
"""


def read_script(extra_dirs: list[str] = (), lane: bool = False) -> str:
    """The sh script that reads one Mac. `lane` adds the worker's lane runner checksum."""
    args = " ".join(shlex.quote(d) for d in extra_dirs)
    head = 'PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"; export PATH\n'
    sha = ('L="$HOME/.fleet/bin/lane"; if [ -f "$L" ]; then printf "lane\\t%s\\n" "$( (shasum -a 256 "$L" 2>/dev/null '
           '|| sha256sum "$L") | cut -d" " -f1)"; fi\n') if lane else ""
    return f"{head}{sha}perl - {args} <<'FLEET_PERL'\n{READ_PL}FLEET_PERL\n"


@dataclass
class Plugin:
    id: str
    version: str
    scope: str
    project: str  # "" for a user-scope install
    path: str


@dataclass
class Machine:
    name: str
    claude: str = ""
    channel: str = "latest"
    noauto: bool = False
    lane: str = ""
    plugins: list[Plugin] = None
    gone: list[str] = None
    markets: dict = None
    updates: dict = None  # {marketplace: [project settings files that turn its updates on]}
    errors: dict = None
    unreachable: str = ""

    def __post_init__(self):
        self.plugins, self.gone = self.plugins or [], self.gone or []
        self.markets, self.errors, self.updates = self.markets or {}, self.errors or {}, self.updates or {}


def parse(name: str, text: str) -> Machine:
    m = Machine(name)
    for line in text.split("\n"):
        f = [unquote(x) for x in line.split("\t")]
        if f[0] == "claude" and len(f) > 1:
            m.claude = f[1]
        elif f[0] == "channel" and len(f) > 1:
            m.channel = f[1]
        elif f[0] == "noauto":
            m.noauto = True
        elif f[0] == "lane" and len(f) > 1:
            m.lane = f[1]
        elif f[0] == "plugin" and len(f) > 5:
            p = Plugin(f[1], f[2], f[3], f[4], f[5])
            if p not in m.plugins:
                m.plugins.append(p)
        elif f[0] == "gone" and len(f) > 2:
            m.gone.append(f[2])
        elif f[0] == "market" and len(f) > 5:
            m.markets[f[1]] = {"source": f[2], "where": f[3], "auto": f[4] == "1", "clone": f[5]}
        elif f[0] == "updates" and len(f) > 2:
            if f[2] not in m.updates.setdefault(f[1], []):
                m.updates[f[1]].append(f[2])
        elif f[0] == "error" and len(f) > 2:
            m.errors[f[1]] = f[2]
    return m


def read(name: str, extra_dirs: list[str] = (), timeout: float = 90) -> Machine:
    """Read this Mac (name == config.DRIVER) or a worker. Never raises for a Mac that can't answer."""
    local = name == config.DRIVER
    script = read_script(extra_dirs, lane=not local)
    try:
        if local:
            res = subprocess.run(["sh", "-s"], input=script.encode(), capture_output=True, timeout=timeout,
                                 cwd=Path.home())
        else:
            res = remote.run_script(name, script, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as e:
        return Machine(name, unreachable=type(e).__name__)
    if res.returncode != 0:
        err = res.stderr.decode(errors="replace").strip().splitlines()
        return Machine(name, unreachable=(err[-1][:160] if err else f"exit {res.returncode}"))
    return parse(name, res.stdout.decode(errors="replace"))


# ---------- latest versions (read on the main Mac only) ----------

def claude_latest(channel: str, timeout: float = 8) -> tuple[str | None, str]:
    try:
        tags = update.get_json(DIST_TAGS, timeout)
    except (OSError, ValueError) as e:
        return None, f"couldn't read npm's dist-tags ({e})"
    v = tags.get(channel)
    return (v, "") if v and isinstance(v, str) else (None, f"npm has no {channel!r} tag for Claude Code")


def _gh_file(repo: str, path: str, timeout: float) -> dict:
    """A JSON file on the repository's default branch, by `gh` (private repos) then anonymously."""
    gh = shutil.which("gh")
    if gh:
        try:
            res = subprocess.run([gh, "api", "-H", "Accept: application/vnd.github.raw+json",
                                  f"repos/{repo}/contents/{path}"], capture_output=True, text=True, timeout=timeout)
            if res.returncode == 0:
                return json.loads(res.stdout)
        except (subprocess.SubprocessError, ValueError):
            pass
    return update.get_json(f"https://raw.githubusercontent.com/{repo}/HEAD/{path}", timeout)


def plugin_latest(plugin_id: str, market: dict | None, timeout: float = 8) -> tuple[str | None, str]:
    """The version `claude plugin update` would install: the plugin.json the marketplace points at."""
    name, _, mp = plugin_id.partition("@")
    if not market:
        return None, f"marketplace {mp} isn't added there"
    if market["source"] == "github":
        def get(path: str) -> dict:
            return _gh_file(market["where"], path, timeout)
    elif market["source"] == "directory":
        def get(path: str) -> dict:
            return json.loads((Path(market["where"]) / path).read_text())
    else:
        return None, f"marketplace {mp} has a {market['source']} source fleet can't read"
    try:
        entry = next((e for e in get(".claude-plugin/marketplace.json")["plugins"] if e["name"] == name), None)
        if entry is None:
            return None, f"marketplace {mp} no longer lists {name}"
        src = entry.get("source")
        if not isinstance(src, str):
            return None, f"{name}'s source in marketplace {mp} isn't a folder fleet can read"
        v = get((Path(src) / ".claude-plugin" / "plugin.json").as_posix()).get("version") or entry.get("version")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        return None, f"marketplace {mp} is private, gone or unreadable ({type(e).__name__})"
    return (v, "") if v and isinstance(v, str) else (None, f"{name} has no version in marketplace {mp}")


# ---------- comparing (pure) ----------

@dataclass
class Row:
    mac: str
    item: str
    project: str
    version: str
    latest: str
    state: str  # current, behind, ahead, pinned, unknown
    reason: str = ""
    scope: str = ""


def judge(version: str, latest: str, why_no_latest: str = "") -> tuple[str, str]:
    """(state, reason) for a dotted version. Never `current` without a latest that was read."""
    if not version:
        return "unknown", "its version couldn't be read"
    if not latest:
        return "unknown", why_no_latest or "the latest version couldn't be read"
    c = semver.compare(version, latest)
    if c is None:
        return "unknown", f"can't compare {version!r} with {latest!r}"
    return ("behind" if c < 0 else "ahead" if c > 0 else "current"), ""


PER_MAC = ("user", "managed")  # one install for the whole account, whichever projects show it


def held_key(mac: str, item: str, project: str = "", scope: str = "") -> str:
    """One install's name in held.json. A scope is written out unless it is the usual one there: the account's `user`, a
    project's `project`."""
    folder = "" if scope in PER_MAC else project
    return f"{mac}|{item}|" + (folder if scope in ("", "project" if folder else "user") else f"{scope}:{folder}")


def key_parts(key: str) -> tuple[str, str, str, str]:
    """(mac, item, project, scope) of a held_key."""
    mac, item, rest = key.split("|", 2)
    if rest.startswith("/") or not rest:
        return mac, item, rest, "" if item not in PLUGIN_ITEMS.values() else "project" if rest else "user"
    scope, _, folder = rest.partition(":")
    return mac, item, folder, scope


def row_key(row: Row) -> str:
    """What a pin, a plan and a result are about: one install. Projects sharing an account-wide one share its key, and two
    installs in one project (the committed one and a person's own) have one each."""
    return held_key(row.mac, row.item, row.project, row.scope)


def show_pins(rows: list[Row], held: dict) -> list[Row]:
    """Mark the pinned rows, and say so when a pinned item has since moved to another version."""
    for r in rows:
        pin = held.get(row_key(r))
        if pin is None:
            continue
        want = str(pin.get("version") or "")
        if r.item == "lane-runner":
            want = want[:12]
        holds = bool(r.version) and (want == r.version or semver.compare(want, r.version) == 0)
        r.state, r.reason = "pinned", PINNED if holds else \
            f"{PINNED} at {want}, but {r.version or 'no readable version'} is there: --pin it again, or --unpin it"
    return rows


def machine_rows(m: Machine, latest_claude, latest_plugin, lane_latest: str, held: dict) -> list[Row]:
    """One row per item on this Mac. `latest_claude(channel)` and `latest_plugin(id, market)` give (version, why)."""
    worker = m.name != config.DRIVER
    if m.unreachable:
        return [Row(m.name, i, "", "", "", "unknown", f"offline: {m.unreachable}")
                for i in (("lane-runner", "claude-code") if worker else ("claude-code",))]
    rows = []
    if worker:
        if not m.lane:
            rows.append(Row(m.name, "lane-runner", "", "", lane_latest[:12], "unknown", "no lane runner installed"))
        else:
            rows.append(Row(m.name, "lane-runner", "", m.lane[:12], lane_latest[:12],
                            "current" if m.lane == lane_latest else "behind"))
    for p in sorted(m.plugins, key=lambda p: (PLUGIN_ITEMS[p.id], p.project)):
        v, why = latest_plugin(p.id, m.markets.get(p.id.partition("@")[2]))
        rows.append(Row(m.name, PLUGIN_ITEMS[p.id], p.project, p.version, v or "", *judge(p.version, v or "", why),
                        scope=p.scope))
    if m.gone:
        rows.append(Row(m.name, "serial-build", "(deleted)", "", "", "unknown",
                        f"{len(set(m.gone))} project folder(s) gone: " + _some(sorted(set(m.gone)))))
    for what in ("plugins", "serial-build"):
        if what in m.errors:
            rows.append(Row(m.name, "serial-build" if what == "serial-build" else "fleet-plugin", "", "", "",
                            "unknown", m.errors[what]))
    v, why = latest_claude(m.channel)
    rows.append(Row(m.name, "claude-code", "", m.claude, v or "",
                    *judge(m.claude, v or "", m.errors.get("claude-code") if not m.claude else why)))
    return show_pins(rows, held)


def _some(paths: list[str], n: int = 3) -> str:
    return ", ".join(Path(p).name for p in paths[:n]) + (", ..." if len(paths) > n else "")


# ---------- held versions ----------

def state_dir() -> Path:
    return config.STATE / "versions"


def held() -> dict:
    """{held_key: {"version": ..}} from `fleet doctor --pin`."""
    try:
        d = json.loads((state_dir() / "held.json").read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def lane_source(mac: str) -> Path:
    """The lane runner `fleet up` installs there: the pinned one kept under versions/lane/, else this fleet's."""
    pin = held().get(held_key(mac, "lane-runner"))
    if pin:
        kept = state_dir() / "lane" / pin["version"]
        if kept.is_file():
            return kept
        raise FileNotFoundError(f"{mac}'s lane runner is pinned to {pin['version'][:12]}, but {kept} is gone: "
                                "`fleet doctor --unpin lane` clears the pin")
    return config.ROOT / "worker" / "lane"


# ---------- gathering ----------

def lane_sha(root: Path = config.ROOT) -> str:
    return hashlib.sha256((root / "worker" / "lane").read_bytes()).hexdigest()


def current_features() -> list[str]:
    for line in (config.ROOT / "worker" / "lane").read_text().splitlines():
        if line.startswith("FEATURES="):
            return line.partition("=")[2].strip().strip("\"'").split()
    return []


def fleet_latest() -> tuple[str | None, str]:
    return update.latest_version(update.repo_slug())


def checkout_row() -> Row | None:
    """The main Mac's checkout, when fleet runs from one."""
    if not (config.ROOT / ".git").exists():
        return None
    v = update.running_version() or ""
    lv, why = fleet_latest()
    r = Row(config.DRIVER, "fleet", "", v, lv or "", *judge(v, lv or "", "" if lv else why[:160]))
    return show_pins([r], held())[0]


def project_dirs(cfg: config.Config) -> list[str]:
    """The main Mac's project folders, whose plugins `read` must be told to look for."""
    return [str(r.path) for r in ws.configured(cfg) if r.path and r.path.is_dir()]


def gather(cfg: config.Config, names: list[str], offline: dict[str, str] | None = None) -> list[Row]:
    """Rows for the main Mac and every named worker. `offline` names workers not worth asking, with why."""
    offline = offline or {}
    dirs = project_dirs(cfg)

    def one(n: str) -> Machine:
        if n in offline:
            return Machine(n, unreachable=offline[n])
        return read(n, dirs if n == config.DRIVER else ())

    machines = remote.parallel(one, [config.DRIVER, *names])
    cache: dict = {}

    def cached(key, fn):
        if key not in cache:
            cache[key] = fn()
        return cache[key]

    def latest_claude(channel: str):
        return cached(("claude", channel), lambda: claude_latest(channel))

    def latest_plugin(pid: str, market: dict | None):
        key = ("plugin", pid, market and (market["source"], market["where"]))
        return cached(key, lambda: plugin_latest(pid, market))

    pins, sha = held(), lane_sha()
    rows = [r for r in [checkout_row()] if r]
    for m in machines:
        rows += machine_rows(m, latest_claude, latest_plugin, sha, pins)
    return rows


def lacking(row: Row, view: dict | None) -> str:
    """For a pinned lane runner: which features of the current one the installed one lacks."""
    have = (view or {}).get("lane_features")
    if have is None:
        return ""
    gone = [f for f in current_features() if f not in have]
    return f"lacks {', '.join(gone)}" if gone else ""


def render(rows: list[dict]) -> list[str]:
    if not rows:
        return []
    table = [("MAC", "ITEM", "VERSION", "LATEST", "STATE")]
    for r in rows:
        name = NAMES[r["item"]] + (f" ({Path(r['project']).name})" if r["project"].startswith("/") else
                                   " (deleted projects)" if r["project"] else "")
        state = r["state"] + (f": {r['reason']}" if r["reason"] else "")
        table.append(("this Mac" if r["mac"] == config.DRIVER else r["mac"], name, r["version"] or "?",
                      r["latest"] or "?", state))
    widths = [max(len(row[i]) for row in table) for i in range(4)]
    return ["", "Versions:"] + ["  " + "  ".join([*(c.ljust(w) for c, w in zip(row, widths)), row[4]]).rstrip()
                                for row in table]


def as_dicts(rows: list[Row]) -> list[dict]:
    return [asdict(r) for r in rows]
