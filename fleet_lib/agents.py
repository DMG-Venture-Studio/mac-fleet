"""Agent policy: which model, permissions, budget and secrets a headless Claude lane gets, by kind of work.

A repo commits `.fleet/agents.toml`. It names roles, each with where the work runs and its limits:

    default_role = "implement"

    [roles.test]          # no Claude: tests go through `fleet test` / `fleet exec`
    run = "fleet-test"

    [roles.implement]     # a headless lane: small, cheap, bounded
    run = "lane"
    model = "claude-sonnet-5-5"
    permission_mode = "acceptEdits"
    max_budget_usd = 5

    [roles.plan]          # stays in the driver session (the chair)
    run = "chair"

A job's `[agent] role = "implement"` takes that role's values; the job may override them only within
the role's limits: a model the role lists, a budget or turn count at most the role's, a permission
mode no looser than the role's, allowed tools the role allows, secrets the role allows. The shape is
"plan big, execute small": planning and review stay on the chair, implementation goes to cheap lanes,
tests never cost tokens.

Only the committed file counts (read with `git show <ref>:.fleet/agents.toml`), so a lane can't
loosen the policy for the next one by editing it. A repo with no file gets BUILTIN when a job names a
role; an [agent] job with no role in such a repo keeps the behaviour from before policies.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from dataclasses import asdict, dataclass, field

from .config import check_secret_names
from .place import BYPASS_RE, PERMISSION_MODES

POLICY_FILE = ".fleet/agents.toml"
RUNS = ("lane", "chair", "fleet-test")
# How much a permission mode lets the agent do without asking, low to high. A job may pick a mode
# at or below its role's. "manual" and "dontAsk" ask or refuse; in a headless lane both refuse.
MODE_RANK = {"plan": 0, "manual": 1, "dontAsk": 1, "acceptEdits": 2, "auto": 3, "bypassPermissions": 4}
# What headless lanes may run with, unless fleet.toml [agent] models says otherwise. Ids and the CLI's aliases.
DEFAULT_MODELS = (
    "claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6",
    "claude-haiku-5-5", "claude-haiku-4-5",
    "claude-opus-5-5", "claude-opus-5", "claude-opus-4-8",
    "claude-fable-5-2", "claude-fable-5-1", "claude-fable-5",
    "sonnet", "haiku", "opus", "fable",
)
# Always allowed into an agent lane's environment: the lane's Claude sign-in (`fleet update` writes it).
AUTH_SECRETS = ("CLAUDE_CODE_OAUTH_TOKEN",)
ROLE_KEYS = ("run", "description", "model", "models", "permission_mode", "max_budget_usd", "max_turns",
             "allowed_tools", "disallowed_tools", "secrets", "allow_bypass", "needs", "runner")
TOP_KEYS = ("version", "default_role", "allow_bypass", "roles")
# A brief that only asks to run the tests: that is `fleet test`, not tokens.
_RUN_TESTS = re.compile(
    r"^\s*(please\s+)?(just\s+)?(re-?run|run|execute)\s+(all\s+|the\s+|our\s+|every\s+)*"
    r"(full\s+|whole\s+|unit\s+|integration\s+|e2e\s+|python\s+)?(tests?|test\s+suite|suite|pytest|specs?|checks?)\b",
    re.I)
_DOES_WORK = re.compile(r"\b(fix|implement|change|update|write|refactor|add|debug|investigate|repair|make\s+\w+\s+pass)\b",
                        re.I)
_MODEL_RE = re.compile(r"^[A-Za-z0-9._\[\]:@/-]+$")

BUILTIN_TEXT = """\
# The policy a repo gets when it has no .fleet/agents.toml and a job names a role.
default_role = "implement"

[roles.test]
run = "fleet-test"
description = "Tests cost no tokens: fleet test -- <pytest args>, or fleet exec -- <command>."

[roles.implement]
run = "lane"
description = "A bounded change from a plan written on the chair."
model = "claude-sonnet-5-5"
models = ["claude-sonnet-5-5", "claude-haiku-5-5", "sonnet", "haiku"]
permission_mode = "acceptEdits"
max_budget_usd = 5
max_turns = 80

[roles.review]
run = "chair"
description = "Review the lanes' branches in the driver session."

[roles.plan]
run = "chair"
description = "Plan in the driver session; send the steps out as implement lanes."
"""


class PolicyError(ValueError):
    pass


@dataclass
class Role:
    name: str
    run: str = "lane"
    description: str = ""
    model: str | None = None
    models: list[str] = field(default_factory=list)  # what a job may pick; default [model]
    permission_mode: str = "acceptEdits"
    max_budget_usd: float | None = None  # a cap: a job may lower it, never raise it
    max_turns: int | None = None
    allowed_tools: list[str] = field(default_factory=list)  # a job's allowed_tools must come from here
    disallowed_tools: list[str] = field(default_factory=list)  # always passed; a job can add more
    secrets: list[str] = field(default_factory=list)  # names a job of this role may ask for
    allow_bypass: bool | None = None  # false forbids bypassPermissions; true or unset leaves it to the job / driver
    needs: dict = field(default_factory=dict)  # test role: what `fleet test` lanes need (like test_needs)
    runner: str | None = None  # test role: how pytest starts, for `fleet test`

    def allowed_models(self) -> list[str]:
        return list(dict.fromkeys(self.models or ([self.model] if self.model else [])))


@dataclass
class Policy:
    source: str  # ".fleet/agents.toml at <sha>" or "built in"
    default_role: str = "implement"
    allow_bypass: bool | None = None
    roles: dict[str, Role] = field(default_factory=dict)
    builtin: bool = False

    def role(self, name: str) -> Role:
        if name not in self.roles:
            raise PolicyError(f"no role {name!r} in {self.source} (roles: {', '.join(sorted(self.roles)) or 'none'})")
        return self.roles[name]

    def to_dict(self) -> dict:
        return {"source": self.source, "builtin": self.builtin, "default_role": self.default_role,
                "allow_bypass": self.allow_bypass, "roles": {k: asdict(v) for k, v in self.roles.items()}}


def known_models(cfg) -> list[str]:
    return list(getattr(cfg, "agent_models", None) or DEFAULT_MODELS)


def check_model(model: str, known: list[str], where: str) -> None:
    if not isinstance(model, str) or not _MODEL_RE.match(model):
        raise PolicyError(f"{where}: model must be a model id or alias, not {model!r}")
    if model not in known:
        raise PolicyError(f"{where}: {model!r} isn't a model id fleet knows ({', '.join(known)}). "
                          "If it is a real model id, add it to [agent] models in fleet.toml")


def _tools(v, where: str) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(t, str) and t.strip() and not t.startswith("-") and "\n" not in t
                                          for t in v):
        raise PolicyError(f"{where} must be a list of tool rules, e.g. [\"Edit\", \"Bash(make check)\"]")
    return list(v)


def _role(name: str, raw: dict, known: list[str], where: str) -> Role:
    if not isinstance(raw, dict):
        raise PolicyError(f"{where}: [roles.{name}] must be a table")
    unknown = sorted(set(raw) - set(ROLE_KEYS))
    if unknown:
        raise PolicyError(f"{where}: [roles.{name}] has unknown keys {', '.join(unknown)} (it takes {', '.join(ROLE_KEYS)})")
    w = f"{where} [roles.{name}]"
    r = Role(name=name, **{k: raw[k] for k in raw})
    if r.run not in RUNS:
        raise PolicyError(f"{w}: run must be one of {', '.join(RUNS)}, not {r.run!r}")
    if not isinstance(r.description, str):
        raise PolicyError(f"{w}: description must be text")
    if r.model is not None:
        check_model(r.model, known, w)
    if not isinstance(r.models, list):
        raise PolicyError(f"{w}: models must be a list")
    for m in r.models:
        check_model(m, known, f"{w} models")
    if r.model and r.models and r.model not in r.models:
        raise PolicyError(f"{w}: model {r.model!r} isn't in its own models list")
    if r.permission_mode not in PERMISSION_MODES:
        raise PolicyError(f"{w}: permission_mode must be one of {', '.join(PERMISSION_MODES)}, not {r.permission_mode!r}")
    if r.max_budget_usd is not None and (isinstance(r.max_budget_usd, bool) or not isinstance(r.max_budget_usd, (int, float))
                                         or r.max_budget_usd <= 0):
        raise PolicyError(f"{w}: max_budget_usd must be a positive number")
    if r.max_turns is not None and (isinstance(r.max_turns, bool) or not isinstance(r.max_turns, int) or r.max_turns < 1):
        raise PolicyError(f"{w}: max_turns must be a whole number of at least 1")
    r.allowed_tools = _tools(r.allowed_tools, f"{w} allowed_tools")
    r.disallowed_tools = _tools(r.disallowed_tools, f"{w} disallowed_tools")
    try:
        r.secrets = check_secret_names(r.secrets, f"{w} secrets")
    except ValueError as e:
        raise PolicyError(str(e)) from None
    if r.allow_bypass is not None and not isinstance(r.allow_bypass, bool):
        raise PolicyError(f"{w}: allow_bypass must be true or false")
    if r.permission_mode == "bypassPermissions" and r.allow_bypass is False:
        raise PolicyError(f"{w}: permission_mode is bypassPermissions but allow_bypass = false")
    if not isinstance(r.needs, dict):
        raise PolicyError(f"{w}: needs must be a table, e.g. {{docker = true}}")
    if r.runner is not None and not isinstance(r.runner, str):
        raise PolicyError(f"{w}: runner must be a command, e.g. \"uv run pytest\"")
    return r


def parse(text: str, source: str, known: list[str] | None = None, builtin: bool = False) -> Policy:
    known = list(known or DEFAULT_MODELS)
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise PolicyError(f"{source}: not valid TOML: {e}") from None
    unknown = sorted(set(raw) - set(TOP_KEYS))
    if unknown:
        raise PolicyError(f"{source}: unknown keys {', '.join(unknown)} (top level takes {', '.join(TOP_KEYS)}; "
                          "roles go under [roles.<name>])")
    if raw.get("version", 1) != 1:
        raise PolicyError(f"{source}: version {raw.get('version')!r}; this fleet reads version 1")
    roles_raw = raw.get("roles") or {}
    if not isinstance(roles_raw, dict):
        raise PolicyError(f"{source}: roles must be tables, [roles.<name>]")
    p = Policy(source=source, default_role=raw.get("default_role", "implement"), allow_bypass=raw.get("allow_bypass"),
               builtin=builtin)
    if p.allow_bypass is not None and not isinstance(p.allow_bypass, bool):
        raise PolicyError(f"{source}: allow_bypass must be true or false")
    p.roles = {name: _role(name, r, known, source) for name, r in roles_raw.items()}
    if p.default_role not in p.roles:
        raise PolicyError(f"{source}: default_role {p.default_role!r} isn't one of its roles")
    return p


def builtin(known: list[str] | None = None) -> Policy:
    return parse(BUILTIN_TEXT, "built in (no .fleet/agents.toml)", known, builtin=True)


def committed_text(repo: str, ref: str = "HEAD") -> str | None:
    """The policy file as committed at `ref`, or None when there is none there."""
    res = subprocess.run(["git", "-C", repo, "show", f"{ref}:{POLICY_FILE}"], capture_output=True, text=True)
    return res.stdout if res.returncode == 0 else None


def load(repo: str, ref: str = "HEAD", known: list[str] | None = None) -> Policy | None:
    """The repo's committed policy at `ref`; None when it has none."""
    text = committed_text(repo, ref)
    if text is None:
        return None
    sha = subprocess.run(["git", "-C", repo, "rev-parse", "--short", f"{ref}^{{commit}}"], capture_output=True,
                         text=True).stdout.strip()
    return parse(text, f"{POLICY_FILE} at {sha or ref}", known)


def is_test_brief(text: str) -> bool:
    """True when a brief only asks to run tests (no fixing or changing): that is `fleet test`'s job."""
    t = " ".join((text or "").split())
    return len(t) <= 240 and bool(_RUN_TESTS.match(t)) and not _DOES_WORK.search(t)


def _rank(mode: str) -> int:
    return MODE_RANK.get(mode, 1)


def bypass_ok(policy: Policy | None, role: Role | None, job_allow: bool, driver_allow: bool) -> tuple[bool, str]:
    """Whether a lane may skip Claude Code's permission checks, and why not."""
    forbidden_by = None
    if role is not None and role.allow_bypass is False:
        forbidden_by = f"[roles.{role.name}] allow_bypass = false"
    elif policy is not None and (role is None or role.allow_bypass is None) and policy.allow_bypass is False:
        forbidden_by = "allow_bypass = false"
    if forbidden_by:
        return False, f"{policy.source if policy else 'the policy'} forbids it ({forbidden_by})"
    if job_allow or driver_allow:
        return True, ""
    return False, ("set allow_bypass = true in the job's [agent] table, or [agent] allow_bypass = true in fleet.toml "
                   "for every job on this driver (see the README, Agent policy)")


def apply(raw: dict, policy: Policy | None, brief_text: str | None, job_secrets: list[str], known: list[str],
          driver_allow_bypass: bool = False, has_command: bool = False) -> dict:
    """The effective [agent] for a job: its role's values, the job's overrides within the role's limits.

    `raw` is the job's [agent] table. Returns a dict with the keys lanes.agent_command reads, plus `role`
    and `policy` when a policy applies. Raises PolicyError with a pointer when the job breaks it."""
    out = dict(raw)
    role_name = raw.get("role")
    if role_name is not None and not isinstance(role_name, str):
        raise PolicyError("agent.role must be a role name, e.g. \"implement\"")
    if policy is None and role_name is not None:
        policy = builtin(known)
    if policy is None:
        # A job with no role in a repo with no policy: any known model, but the built-in implement role's caps
        # (budget, turns, permission mode no looser than acceptEdits; bypass only with the usual opt-in).
        if raw.get("model") is not None:
            check_model(raw["model"], known, "agent.model")
        implement = builtin(known).roles["implement"]
        where = "an [agent] job with no role in a repo with no .fleet/agents.toml (built-in implement limits)"
        mode = raw.get("permission_mode") or implement.permission_mode
        if mode == "bypassPermissions":
            ok, why = bypass_ok(None, None, raw.get("allow_bypass") is True, driver_allow_bypass)
            if not ok:
                raise PolicyError(f"agent.permission_mode = \"bypassPermissions\" skips every permission check; {why}")
        elif mode in PERMISSION_MODES and _rank(mode) > _rank(implement.permission_mode):
            raise PolicyError(f"{where}: permission_mode {mode!r} is looser than {implement.permission_mode!r}; "
                              "commit a .fleet/agents.toml with a role that allows it")
        if has_command:  # a hand-written command: fleet can't add flags to it
            return out
        out["permission_mode"] = mode
        for key, what in (("max_budget_usd", "budget"), ("max_turns", "turn limit")):
            cap, v = getattr(implement, key), raw.get(key)
            if v is not None and cap is not None and v > cap:
                raise PolicyError(f"{where}: {key} {v:g} is above the {what} of {cap:g}; commit a "
                                  ".fleet/agents.toml with a role that allows more")
            out[key] = v if v is not None else cap
        return out
    role = policy.role(role_name or policy.default_role)
    where = f"role {role.name} ({policy.source})"
    if role.run == "fleet-test":
        raise PolicyError(f"{where} runs no Claude: tests go through `fleet test -- <pytest args>` (or "
                          "`fleet exec -- <command>` for other runners), which costs no tokens"
                          + (f". {role.description}" if role.description else ""))
    if role.run == "chair":
        raise PolicyError(f"{where} stays in the driver session (the chair), not a lane"
                          + (f": {role.description}" if role.description else "")
                          + ". Do it there and send the resulting steps out as lanes with role = \"implement\"")
    if brief_text is not None and is_test_brief(brief_text) and any(r.run == "fleet-test" for r in policy.roles.values()):
        raise PolicyError(f"{where}: the brief only asks to run the tests. That is `fleet test -- <pytest args>` "
                          "(or `fleet exec -- <command>`), not an agent lane: it costs no tokens")
    if has_command:
        raise PolicyError(f"{where}: with an agent policy fleet builds the agent's command from [agent]; "
                          "remove `command` from the job")
    # model
    allowed = role.allowed_models()
    model = raw.get("model") or role.model
    if model is not None:
        check_model(model, known, f"{where} model")
        if allowed and model not in allowed:
            raise PolicyError(f"{where} doesn't allow model {model!r} (allowed: {', '.join(allowed)}); "
                              "change the job, or add it to the role's models in the policy")
        if not allowed and raw.get("model") is not None:
            raise PolicyError(f"{where} sets no models, so a job can't pick one; add models to the role")
    out["model"] = model
    # permission mode: the role's or a stricter one
    mode = raw.get("permission_mode") or role.permission_mode
    if mode not in PERMISSION_MODES:
        raise PolicyError(f"agent.permission_mode must be one of {', '.join(PERMISSION_MODES)}, not {mode!r}")
    if _rank(mode) > _rank(role.permission_mode):
        raise PolicyError(f"{where}: permission_mode {mode!r} is looser than the role's {role.permission_mode!r}")
    out["permission_mode"] = mode
    # caps
    for key, what in (("max_budget_usd", "budget"), ("max_turns", "turn limit")):
        cap, v = getattr(role, key), raw.get(key)
        if v is not None and cap is not None and v > cap:
            raise PolicyError(f"{where}: {key} {v:g} is above the role's {what} of {cap:g}")
        out[key] = v if v is not None else cap
    if out["max_budget_usd"] is None:
        raise PolicyError(f"{where} has no max_budget_usd and the job sets none; a headless lane needs a budget")
    # tools
    extra = [t for t in raw.get("allowed_tools") or [] if t not in role.allowed_tools]
    if extra:
        raise PolicyError(f"{where} doesn't allow tools {', '.join(extra)} "
                          f"(allowed: {', '.join(role.allowed_tools) or 'none beyond the permission mode'})")
    out["allowed_tools"] = list(raw.get("allowed_tools") or role.allowed_tools)
    out["disallowed_tools"] = list(dict.fromkeys(role.disallowed_tools + list(raw.get("disallowed_tools") or [])))
    # secrets
    extra = [s for s in job_secrets if s not in role.secrets and s not in AUTH_SECRETS]
    if extra:
        raise PolicyError(f"{where} doesn't allow secrets {', '.join(extra)} "
                          f"(allowed: {', '.join(role.secrets) or 'none'}); add them to the role's secrets in the policy")
    # bypass
    if mode == "bypassPermissions":
        ok, why = bypass_ok(policy, role, raw.get("allow_bypass") is True, driver_allow_bypass)
        if not ok:
            raise PolicyError(f"{where}: bypassPermissions skips every permission check; {why}")
    out["role"] = role.name
    out["policy"] = policy.source
    return out


def command_bypass_ok(command: str, policy: Policy | None, job_allow: bool, driver_allow: bool) -> tuple[bool, str]:
    """A hand-written command that skips permission checks: allowed only as bypass_ok says."""
    if not BYPASS_RE.search(command or ""):
        return True, ""
    return bypass_ok(policy, None, job_allow, driver_allow)


# ---------- drafting a policy for a repo (fleet audit) ----------

def draft(repo_name: str, test: dict, known: list[str] | None = None) -> str:
    """A .fleet/agents.toml to propose for a repo, from what the audit found.

    `test`: {"command": how its tests run, "runner": pytest runner or None, "needs": {...}, "env": [CI env names]}."""
    needs = test.get("needs") or {}
    need_items = []
    if needs.get("docker"):
        need_items.append("docker = true")
    if needs.get("ram_gb"):
        need_items.append(f"ram_gb = {needs['ram_gb']:g}")
    if needs.get("secrets"):
        need_items.append("secrets = [" + ", ".join(f'"{s}"' for s in needs["secrets"]) + "]")
    lines = [
        f"# Agent policy for {repo_name}: which model and permissions headless Claude lanes get, by kind of work.",
        "# Drafted by `fleet audit`; review it, then commit it. Only the committed file counts.",
        "# Plan big, execute small: plan and review on the chair, bounded changes on cheap lanes, tests on no tokens.",
        "version = 1",
        'default_role = "implement"',
        "# allow_bypass = false   # forbid bypassPermissions in this repo, whatever a job or fleet.toml says",
        "",
        "[roles.test]",
        'run = "fleet-test"       # no Claude: agent jobs that only run tests are refused with a pointer here',
    ]
    if test.get("command"):
        lines.append(f"description = {_q('Run them with: ' + test['command'])}")
    if test.get("runner"):
        lines.append(f"runner = {_q(test['runner'])}   # how pytest starts in a checkout; `fleet test` uses it")
    if need_items:
        lines.append("needs = { " + ", ".join(need_items) + " }   # what every `fleet test` lane needs")
    else:
        lines.append("# needs = { docker = true, secrets = [\"DATABASE_URL\"] }   # if the suite needs them on the worker")
    if test.get("env"):
        lines.append(f"# CI sets {', '.join(test['env'][:12])}: list the ones that are secrets under needs.secrets")
    lines += [
        "",
        "[roles.implement]",
        'run = "lane"',
        'description = "A bounded change from a plan written on the chair: one brief, one branch."',
        'model = "claude-sonnet-5-5"',
        'models = ["claude-sonnet-5-5", "claude-haiku-5-5"]   # what a job may pick; Fable/Opus stay on the chair',
        'permission_mode = "acceptEdits"   # a job may pick a stricter mode, never a looser one',
        "max_budget_usd = 5               # a cap: a job may lower it, never raise it",
        "max_turns = 80",
        "# allowed_tools = [\"Bash(make check)\", \"Bash(uv run pytest:*)\"]   # tools a job may allow",
        'disallowed_tools = ["Bash(git push:*)"]',
        "secrets = []                     # names an implement lane may ask for; CLAUDE_CODE_OAUTH_TOKEN always goes",
        "",
        "[roles.review]",
        'run = "chair"            # review the lanes\' branches in the driver session',
        "# To review on a lane instead, read-only:",
        '# run = "lane"',
        '# model = "claude-opus-5-5"',
        '# permission_mode = "plan"',
        "# max_budget_usd = 3",
        "",
        "[roles.plan]",
        'run = "chair"            # plan in the driver session; send the steps out as implement lanes',
        "",
    ]
    text = "\n".join(lines)
    parse(text, "draft", known)  # the draft must load
    return text


def _q(s: str) -> str:
    """A one-line TOML basic string."""
    import json
    return json.dumps(" ".join(s.split()))
