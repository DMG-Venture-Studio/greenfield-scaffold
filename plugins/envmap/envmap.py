# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml>=6.0.2,<7"]
# ///
"""Every environment, the git ref that deploys it, and the keys its deploy targets need: declared and checked.

    envmap init   [--dry-run] [--force]      write secrets.yaml, the CI workflow and the pre-commit hook
    envmap doctor                            what this repository still needs before the checks can run
    envmap list   [--remote] [--env NAME]    environments, refs, targets, keys and syncs; never a value
    envmap check  [--offline] [--env NAME]   the map holds: offline in the hook, against the platforms in CI

`secrets.yaml` holds names only and is committed. Values live on the platforms (Railway, Fly, Cloudflare);
`check` reads them there, compares them by salted hash in memory, and prints no value and no hash. Every
command takes --json for one envelope: {"status", "data", "warnings"} or {"status": "error", "error"}.
Exit codes: 0 ok, 1 findings, 2 usage, 3 not found, 4 auth, 75 transient, 78 config.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

VERSION = "0.1.0"
MANIFEST = "secrets.yaml"
VENDORED = "tools/envmap.py"
# Where a repository keeps its copy: its own tools/, or a greenfield project's tools/toolkit/.
VENDORED_PATHS = (VENDORED, "tools/toolkit/envmap.py")
WORKFLOW = ".github/workflows/envmap.yml"
HOOKS_DIR = ".githooks"
# Claude Code hook configs: a project whose one local stage is the agent's end-of-turn hook runs envmap there.
AGENT_HOOKS = (".claude/settings.json", ".claude/serial-build.json")
SCHEMA_VERSION = 1

OK, FINDINGS, USAGE, NOT_FOUND, AUTH, TRANSIENT, CONFIG = 0, 1, 2, 3, 4, 75, 78
# When several kinds of problem occur, the exit code names the first kind in this order that occurred.
EXIT_ORDER = (FINDINGS, CONFIG, AUTH, NOT_FOUND, TRANSIENT)
ERROR, WARNING, INFO = "error", "warning", "info"

SLUG = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
UPPER = re.compile(r"^[A-Z_][A-Z0-9_]*$")
TIMEOUT_SECONDS = 20
MAX_SCAN_BYTES = 1_000_000
LOCAL_HOSTS = ("localhost", "127.0.0.1")
SUCCESS = range(200, 300)
UNAUTHORIZED = (401, 403)
NOT_THERE = 404
RETRY_STATUSES = (408, 425, 429, 500, 502, 503, 504)
# Points every platform call at one server instead of the platforms: for tests, or an egress proxy.
API_BASE = "ENVMAP_API_BASE"
USER_AGENT = f"envmap/{VERSION}"

# What git would commit, scanned for the shape of a vendor key. Railway tokens are UUIDs, which cannot be told
# from any other id, so they are not scanned for.
LEAKS = (
    ("Anthropic", re.compile(r"sk-ant-(?:api|admin)\d{2}-[A-Za-z0-9_-]{80,}")),
    ("OpenAI", re.compile(r"\bsk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{40,}")),
    ("Replicate", re.compile(r"\br8_[A-Za-z0-9]{37}\b")),
    ("Stripe or WorkOS", re.compile(r"\b[rs]k_(?:test|live)_[A-Za-z0-9]{24,}")),
    ("GitHub", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,})")),
    ("AWS", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("Fly", re.compile(r"\bFlyV1 fm[12]_[A-Za-z0-9+/=_-]{40,}")),
    ("a private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
)
ENV_FILE = re.compile(r"(^|/)\.env(\.[^/]+)?$")
ENV_EXAMPLE = re.compile(r"(^|/)\.env\.(example|sample|template)$")


# Errors and findings.


class Stop(Exception):
    """A problem that ends the command: its code, what to do about it, and the exit code."""

    def __init__(self, code: str, message: str, fix: str, exit_code: int, *, transient: bool = False) -> None:
        super().__init__(message)
        self.code, self.message, self.fix, self.exit_code, self.transient = (
            code,
            message,
            fix,
            exit_code,
            transient,
        )

    def envelope(self) -> dict[str, object]:
        """The error as the JSON envelope's error object."""
        return {
            "code": self.code,
            "message": self.message,
            "fix": self.fix,
            "transient": self.transient,
            "exit_code": self.exit_code,
        }


@dataclass(frozen=True)
class Finding:
    """One thing the map or a platform gets wrong, where, and the command or edit that fixes it."""

    code: str
    severity: str
    message: str
    fix: str = ""
    where: str = ""
    exit_code: int = FINDINGS

    def row(self) -> dict[str, object]:
        """The finding as a JSON object."""
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "fix": self.fix,
            "where": self.where,
        }


def exit_code(findings: Iterable[Finding]) -> int:
    """0 when no finding is an error; otherwise the first kind in EXIT_ORDER that an error has."""
    kinds = {f.exit_code for f in findings if f.severity == ERROR}
    return next((kind for kind in EXIT_ORDER if kind in kinds), OK)


# The map: environments, the ref that deploys each, their targets, and the keys.


@dataclass(frozen=True)
class Platform:
    """What a target on one platform names, the credential the remote check reads, and how CI deploys it."""

    label: str
    fields: tuple[str, ...]
    identifiers: tuple[str, ...]  # the fields a deploy command names, all of them, to deploy this target
    token_env: str
    deploy_words: tuple[str, ...]
    tracks_branch: bool


PLATFORMS: dict[str, Platform] = {
    "railway": Platform(
        "Railway",
        ("project", "environment", "service"),
        ("service", "environment"),
        "RAILWAY_API_TOKEN",
        ("railway up", "railway redeploy"),
        tracks_branch=True,
    ),
    "fly": Platform(
        "Fly", ("app",), ("app",), "FLY_API_TOKEN", ("fly deploy", "flyctl deploy"), tracks_branch=False
    ),
    "cloudflare": Platform(
        "Cloudflare",
        ("account_id", "script"),
        ("script",),
        "CLOUDFLARE_API_TOKEN",
        ("wrangler deploy", "wrangler-action", "wrangler versions deploy"),
        tracks_branch=False,
    ),
}
OPTIONAL_TARGET_FIELDS = ("deployed_by", "token_env", "auth")
# Names a platform sets on its own; never reported as undeclared.
DEFAULT_IGNORE = ("RAILWAY_*", "FLY_*", "PRIMARY_REGION", "PORT")


@dataclass(frozen=True)
class Ref:
    """The git ref that deploys an environment: a branch name, or a tag pattern such as v*."""

    kind: str
    pattern: str

    def __str__(self) -> str:
        return f"{self.kind} {self.pattern}"

    def matches_branch(self, branch: str) -> bool:
        """Whether a push to this branch deploys the environment."""
        return self.kind == "branch" and branch == self.pattern


@dataclass(frozen=True)
class Deployer:
    """A workflow that deploys a target, and optionally the one job in it that does."""

    workflow: str
    job: str = ""


@dataclass(frozen=True)
class Target:
    """One place an environment runs: a Railway service, a Fly app, a Cloudflare Worker."""

    env: str
    id: str
    platform: str
    fields: dict[str, str]
    deployed_by: Deployer | None = None
    token_env: str = ""
    auth: str = "account"

    @property
    def label(self) -> str:
        """environment:target, the name every message uses."""
        return f"{self.env}:{self.id}"

    @property
    def identifiers(self) -> list[str]:
        """The names a deploy command uses for it: Railway's service and environment, the app, the script."""
        return [self.fields[f] for f in PLATFORMS[self.platform].identifiers]

    @property
    def where(self) -> str:
        """The target on its platform, for people."""
        return f"{PLATFORMS[self.platform].label} " + "/".join(
            self.fields[f] for f in PLATFORMS[self.platform].fields
        )

    @property
    def credential(self) -> str:
        """The environment variable the remote check reads this target's platform token from."""
        return self.token_env or PLATFORMS[self.platform].token_env


@dataclass(frozen=True)
class Environment:
    """A deployment environment, the ref that deploys it, and its targets."""

    name: str
    ref: Ref
    targets: tuple[Target, ...]


@dataclass(frozen=True)
class Key:
    """A key: its targets, the environments it is in, and whether its value differs per environment."""

    name: str
    targets: tuple[str, ...]
    environments: tuple[str, ...] = ()
    distinct: bool = True
    note: str = ""


@dataclass(frozen=True)
class Sync:
    """One key on one target in one environment: a place the key's value must be."""

    key: Key
    target: Target

    @property
    def label(self) -> str:
        """KEY on environment:target."""
        return f"{self.key.name} on {self.target.label}"


@dataclass(frozen=True)
class DeployMap:
    """The parsed `secrets.yaml`."""

    environments: tuple[Environment, ...]
    keys: tuple[Key, ...]
    ignore: tuple[str, ...] = DEFAULT_IGNORE

    def environment(self, name: str) -> Environment:
        """One environment by name."""
        return next(e for e in self.environments if e.name == name)

    def targets(self) -> list[Target]:
        """Every target in every environment."""
        return [t for e in self.environments for t in e.targets]

    def syncs(self) -> list[Sync]:
        """Every place a declared key must be: each of its targets, in each environment with that target."""
        out = []
        for key in self.keys:
            for env in self.environments:
                if key.environments and env.name not in key.environments:
                    continue
                out += [Sync(key, t) for t in env.targets if t.id in key.targets]
        return out

    def ignored(self, name: str) -> bool:
        """Whether a name on a platform is the platform's own, never reported as undeclared."""
        return any(fnmatch.fnmatchcase(name, pattern) for pattern in self.ignore)


# Validation: plain data in, every problem out. No YAML here, so a scaffolder can check a map it renders.


def _table(value: object) -> dict[str, object]:
    return {str(k): v for k, v in value.items()} if isinstance(value, dict) else {}


def _strs(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value] if isinstance(value, list) else []


def _text(table: dict[str, object], key: str) -> str:
    value = table.get(key)
    return value.strip() if isinstance(value, str) else ""


def _ref_problems(where: str, env: dict[str, object]) -> list[str]:
    branch, tag = _text(env, "branch"), _text(env, "tag")
    if bool(branch) == bool(tag):
        return [f"{where}: give exactly one of branch (a branch name) or tag (a tag pattern such as v*)"]
    if branch and any(c in branch for c in "*?[ "):
        return [f"{where}: branch {branch!r} must be one branch name; a pattern deploys from many"]
    return []


def _deployer_problems(where: str, raw: object) -> list[str]:
    if raw is None:
        return []
    table: dict[str, object] = {"workflow": raw} if isinstance(raw, str) else _table(raw)
    workflow = _text(table, "workflow")
    if not workflow.startswith(".github/workflows/") or not workflow.endswith((".yml", ".yaml")):
        return [f"{where}: deployed_by must name a workflow file under .github/workflows/"]
    if "job" in table and not _text(table, "job"):
        return [f"{where}: deployed_by.job must be a job id in {workflow}"]
    return []


def _target_problems(where: str, raw: object) -> list[str]:
    table = _table(raw)
    platform = _text(table, "platform")
    if platform not in PLATFORMS:
        return [f"{where}: platform must be one of {', '.join(PLATFORMS)}"]
    spec = PLATFORMS[platform]
    out = [f"{where}: {spec.label} targets need {f}" for f in spec.fields if not _text(table, f)]
    known = {"platform", *spec.fields, *OPTIONAL_TARGET_FIELDS}
    out += [f"{where}: unknown field {k!r}" for k in sorted(set(table) - known)]
    token = _text(table, "token_env")
    if token and not UPPER.match(token):
        out.append(f"{where}: token_env {token!r} must be an environment variable name")
    if "auth" in table and (platform != "railway" or _text(table, "auth") not in {"account", "project"}):
        out.append(f"{where}: auth is for Railway targets only: account (the default) or project")
    return out + _deployer_problems(where, table.get("deployed_by"))


def _environment_problems(name: str, raw: object) -> list[str]:
    where = f"environments.{name}"
    out = [] if SLUG.match(name) else [f"{where}: environment names are lowercase slugs"]
    env = _table(raw)
    out += _ref_problems(where, env)
    out += [f"{where}: unknown field {k!r}" for k in sorted(set(env) - {"branch", "tag", "targets"})]
    targets = env.get("targets")
    if targets is not None and not isinstance(targets, dict):
        out.append(f"{where}.targets: a mapping from target id to target")
    for tid, target in _table(targets).items():
        out += [] if SLUG.match(tid) else [f"{where}.targets.{tid}: target ids are lowercase slugs"]
        out += _target_problems(f"{where}.targets.{tid}", target)
    return out


def _key_problems(name: str, raw: object, target_ids: set[str], env_names: set[str]) -> list[str]:
    where = f"keys.{name}"
    out = [] if UPPER.match(name) else [f"{where}: key names are UPPER_SNAKE, the variable the code reads"]
    key = _table(raw)
    targets = _strs(key.get("targets"))
    if not targets:
        out.append(f"{where}: name at least one target id")
    out += [
        f"{where}: target {t!r} is not a target of any environment" for t in targets if t not in target_ids
    ]
    out += [
        f"{where}: environment {e!r} is not declared"
        for e in _strs(key.get("environments"))
        if e not in env_names
    ]
    if "distinct" in key and not isinstance(key["distinct"], bool):
        out.append(f"{where}: distinct is true or false")
    known = {"targets", "environments", "distinct", "note"}
    return out + [f"{where}: unknown field {k!r}" for k in sorted(set(key) - known)]


def problems(data: object) -> list[str]:
    """Every way a parsed `secrets.yaml` is malformed; empty when `parse` can read it."""
    doc = _table(data)
    if not doc:
        return ["the file is empty or is not a mapping"]
    out = (
        []
        if doc.get("version") == SCHEMA_VERSION
        else [f"version: this envmap reads version {SCHEMA_VERSION}"]
    )
    out += [
        f"unknown top-level field {k!r}"
        for k in sorted(set(doc) - {"version", "environments", "keys", "ignore"})
    ]
    envs = _table(doc.get("environments"))
    if not envs:
        out.append("environments: declare at least one environment")
    for name, env in envs.items():
        out += _environment_problems(name, env)
    target_ids = {tid for env in envs.values() for tid in _table(_table(env).get("targets"))}
    for name, key in _table(doc.get("keys")).items():
        out += _key_problems(name, key, target_ids, set(envs))
    if "ignore" in doc and not isinstance(doc["ignore"], list):
        out.append("ignore: a list of name patterns such as RAILWAY_*")
    return out


def _deployer(raw: object) -> Deployer | None:
    if raw is None:
        return None
    table: dict[str, object] = {"workflow": raw} if isinstance(raw, str) else _table(raw)
    return Deployer(_text(table, "workflow"), _text(table, "job"))


def parse(data: object) -> DeployMap:
    """The map as records; call `problems` first."""
    doc = _table(data)
    envs = []
    for name, raw in _table(doc.get("environments")).items():
        env = _table(raw)
        ref = Ref("branch", _text(env, "branch")) if _text(env, "branch") else Ref("tag", _text(env, "tag"))
        targets = tuple(
            Target(
                env=name,
                id=tid,
                platform=_text(_table(t), "platform"),
                fields={f: _text(_table(t), f) for f in PLATFORMS[_text(_table(t), "platform")].fields},
                deployed_by=_deployer(_table(t).get("deployed_by")),
                token_env=_text(_table(t), "token_env"),
                auth=_text(_table(t), "auth") or "account",
            )
            for tid, t in _table(env.get("targets")).items()
        )
        envs.append(Environment(name, ref, targets))
    keys = tuple(
        Key(
            name=name,
            targets=tuple(_strs(_table(k).get("targets"))),
            environments=tuple(_strs(_table(k).get("environments"))),
            distinct=_table(k).get("distinct", True) is not False,
            note=_text(_table(k), "note"),
        )
        for name, k in _table(doc.get("keys")).items()
    )
    ignore = tuple(_strs(doc.get("ignore"))) if "ignore" in doc else DEFAULT_IGNORE
    return DeployMap(tuple(envs), keys, ignore)


def yaml_load(text: str, where: str) -> object:
    """YAML to plain data, refusing a key repeated in a mapping (PyYAML would keep the last, silently)."""
    # PyYAML is imported here, not at the top, so a scaffolder can import this file to render and validate a
    # map with the standard library alone.
    import yaml  # noqa: PLC0415

    class Loader(yaml.SafeLoader):
        def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[object, object]:  # noqa: FBT001, FBT002
            seen: set[object] = set()
            for key_node, _ in node.value:
                key = self.construct_object(key_node, deep=deep)
                if key in seen:
                    raise Stop(
                        "DUPLICATE_KEY",
                        f"{where}, line {key_node.start_mark.line + 1}: {key!r} appears twice in one mapping",
                        "Keep one; YAML would otherwise keep the last and drop the first without a word.",
                        CONFIG,
                    )
                seen.add(key)
            return super().construct_mapping(node, deep=deep)

    try:
        return yaml.load(text, Loader=Loader)  # noqa: S506  # Loader is a SafeLoader
    except yaml.YAMLError as error:
        raise Stop(
            "YAML_INVALID", f"{where} is not valid YAML: {error}", f"Fix {where} and run again.", CONFIG
        ) from error


def load(root: Path) -> DeployMap:
    """Read and check `secrets.yaml` at the repository root."""
    path = root / MANIFEST
    if not path.is_file():
        raise Stop("MANIFEST_MISSING", f"no {MANIFEST} in {root}", "Run: envmap init", NOT_FOUND)
    data = yaml_load(path.read_text(), MANIFEST)
    found = problems(data)
    if found:
        raise Stop(
            "MANIFEST_INVALID",
            f"{MANIFEST} has {len(found)} problem(s):\n" + "\n".join(f"  - {p}" for p in found),
            f"Fix {MANIFEST}; `envmap list` shows what it declares once it reads.",
            CONFIG,
        )
    return parse(data)


# Rendering secrets.yaml: plain text with comments, so the file explains itself. Standard library only.


def _yaml_scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    # Plain only when YAML cannot read it as anything but this string: no number, date, boolean or null.
    words = {"true", "false", "yes", "no", "on", "off", "y", "n", "null", "nan", "inf"}
    plain = re.fullmatch(r"[A-Za-z_./][A-Za-z0-9_./@-]*", text) and text.lower().lstrip(".") not in words
    return text if plain else json.dumps(text)


def _yaml_list(values: Iterable[object]) -> str:
    return "[" + ", ".join(_yaml_scalar(v) for v in values) + "]"


HEADER = """\
# Every deployment environment, the git ref that deploys it, where it runs, and every key each place needs.
# Names only: a value never goes in this file. Values live on the platforms, and `envmap check` compares
# them there by salted hash, printing neither. Committed, so CI and reviewers see every change to the map.
# envmap is vendored under tools/: `list` shows what this declares; `check --offline` runs in the pre-commit
# hook; `check` reads every target from its platform in CI.
version: 1
"""

TARGETS_HELP = """\
    # targets:                # where this environment runs; keys below name these ids
    #   web:
    #     platform: railway   # railway: project (its id), environment, service
    #     project: 00000000-0000-0000-0000-000000000000
    #     environment: {env}
    #     service: web
    #   api:
    #     platform: fly       # fly: app; deployed by a workflow, which deployed_by names
    #     app: example-{env}
    #     deployed_by: .github/workflows/deploy.yml
    #   edge:
    #     platform: cloudflare  # cloudflare: account_id, script (the Worker's deployed name)
    #     account_id: 0123456789abcdef0123456789abcdef
    #     script: example-edge-{env}
"""

KEYS_HELP = """\
# Each key the code reads, the target ids that need it, and whether its value must differ per environment.
#   ANTHROPIC_API_KEY:
#     targets: [worker]       # in every environment that has a worker target
#     distinct: true          # the default: staging and production never share a value
#     note: "The drafting adapter's calls to Claude."
"""


def _target_text(target: dict[str, object]) -> list[str]:
    lines = []
    platform = _text(target, "platform")
    order = ["platform", *PLATFORMS.get(platform, PLATFORMS["fly"]).fields, *OPTIONAL_TARGET_FIELDS]
    for name in [k for k in order if k in target]:
        value = target[name]
        if isinstance(value, dict):
            lines.append(f"{name}:")
            lines += [f"  {k}: {_yaml_scalar(v)}" for k, v in _table(value).items()]
        else:
            lines.append(f"{name}: {_yaml_scalar(value)}")
    return lines


def render(data: object) -> str:
    """`secrets.yaml` text for a map given as plain data; `yaml_load(render(d))` equals d, comments aside."""
    doc = _table(data)
    out = [HEADER, "environments:"]
    for name, raw in _table(doc.get("environments")).items():
        env = _table(raw)
        ref = (
            f"branch: {_yaml_scalar(env['branch'])}"
            if "branch" in env
            else f"tag: {_yaml_scalar(env.get('tag'))}"
        )
        out += [f"  {name}:", f"    {ref}"]
        targets = _table(env.get("targets"))
        if not targets:
            out.append(TARGETS_HELP.format(env=name).rstrip("\n"))
            continue
        out.append("    targets:")
        for tid, target in targets.items():
            out.append(f"      {tid}:")
            out += [f"        {line}" for line in _target_text(_table(target))]
    if "ignore" in doc:
        out += ["", f"ignore: {_yaml_list(_strs(doc['ignore']))}"]
    keys = _table(doc.get("keys"))
    out += ["", KEYS_HELP.rstrip("\n"), "keys:"]
    for name, raw in keys.items():
        key = _table(raw)
        out.append(f"  {name}:")
        out.append(f"    targets: {_yaml_list(_strs(key.get('targets')))}")
        if key.get("environments"):
            out.append(f"    environments: {_yaml_list(_strs(key.get('environments')))}")
        if key.get("distinct") is False:
            out.append("    distinct: false")
        if _text(key, "note"):
            out.append(f"    note: {_yaml_scalar(_text(key, 'note'))}")
    return "\n".join(out) + "\n"


# Offline: what git would commit, the env files, and the workflows that deploy.


def git(root: Path, *args: str) -> str:
    """A git command's stdout, or "" when git fails or is absent."""
    try:
        done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return ""
    return done.stdout if done.returncode == 0 else ""


def committable(root: Path) -> list[str]:
    """Every file git would commit: tracked, plus untracked files no ignore rule covers."""
    listed = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if not listed:
        skip = {".git", ".venv", "node_modules", "__pycache__"}
        return sorted(
            str(p.relative_to(root))
            for p in root.rglob("*")
            if p.is_file() and not skip & set(p.relative_to(root).parts)
        )
    return sorted({n for n in listed.split("\0") if n and (root / n).is_file()})


def _text_of(path: Path) -> str | None:
    if path.stat().st_size > MAX_SCAN_BYTES:
        return None
    raw = path.read_bytes()
    return None if b"\0" in raw else raw.decode("utf-8", errors="replace")


def leaks(root: Path, files: Iterable[str]) -> list[Finding]:
    """Each line, in a file git would commit, that holds the shape of a vendor key."""
    out = []
    for name in files:
        text = _text_of(root / name) or ""
        for number, line in enumerate(text.splitlines(), 1):
            label = next((label for label, pattern in LEAKS if pattern.search(line)), None)
            if label:
                out.append(
                    Finding(
                        "KEY_IN_TREE",
                        ERROR,
                        f"looks like a key for {label}",
                        "Move the value to the platform, rotate the key (it was on disk), delete the line.",
                        f"{name}:{number}",
                    )
                )
    return out


def env_files(files: Iterable[str]) -> list[Finding]:
    """Each .env file git would commit; .env.example and its kin are the exception."""
    return [
        Finding(
            "ENV_FILE_COMMITTABLE",
            ERROR,
            "an env file git would commit",
            f"Ignore it (`.env*` with `!.env.example` in .gitignore); if tracked, `git rm --cached {name}`.",
            name,
        )
        for name in files
        if ENV_FILE.search(name) and not ENV_EXAMPLE.search(name)
    ]


@dataclass(frozen=True)
class Workflow:
    """A GitHub Actions workflow as far as deploys go: what starts it, and its jobs."""

    path: str
    text: str
    triggers: dict[str, object]
    jobs: dict[str, dict[str, object]]

    def push_filters(self) -> tuple[list[str], list[str]] | None:
        """Branch and tag filters on push: ([], []) when no push starts it, None when pushes to any ref do."""
        if "push" not in self.triggers:
            return [], []
        table = _table(self.triggers["push"])
        branches, tags = _strs(table.get("branches")), _strs(table.get("tags"))
        return (branches, tags) if branches or tags else None


def _triggers(raw: object) -> dict[str, object]:
    if isinstance(raw, str):
        return {raw: None}
    if isinstance(raw, list):
        return {str(t): None for t in raw}
    return _table(raw)


def read_workflow(root: Path, path: str) -> Workflow | None:
    """A workflow file, or None when it is missing."""
    file = root / path
    if not file.is_file():
        return None
    text = file.read_text()
    data = yaml_load(text, path)
    doc: dict[object, object] = dict(data) if isinstance(data, dict) else {}
    # YAML 1.1 reads the key `on` as the boolean true, so PyYAML puts a workflow's triggers under True.
    raw = doc.get("on", doc.get(True))
    jobs = {str(jid): _table(job) for jid, job in _table(doc.get("jobs")).items()}
    return Workflow(path, text, _triggers(raw), jobs)


def workflows(root: Path) -> list[Workflow]:
    """Every workflow in .github/workflows/."""
    folder = root / ".github" / "workflows"
    paths = sorted(folder.glob("*.yml")) + sorted(folder.glob("*.yaml")) if folder.is_dir() else []
    found = [read_workflow(root, str(p.relative_to(root))) for p in paths]
    return [w for w in found if w is not None]


def _names(text: str, identifier: str) -> bool:
    return bool(identifier) and re.search(rf"(?<![\w.-]){re.escape(identifier)}(?![\w.-])", text) is not None


def _deploys(workflow: Workflow, target: Target) -> bool:
    """Whether the workflow runs the platform's deploy command and names the target."""
    words = PLATFORMS[target.platform].deploy_words
    return any(w in workflow.text for w in words) and all(
        _names(workflow.text, i) for i in target.identifiers
    )


def _guarded(workflow: Workflow, job: str, ref: Ref) -> bool:
    """Whether the job's `if:` limits it to the environment's ref, whatever starts the workflow."""
    condition = str(workflow.jobs.get(job, {}).get("if", "")) if job else ""
    return (f"refs/heads/{ref.pattern}" in condition) if ref.kind == "branch" else ("refs/tags/" in condition)


def _trigger_findings(workflow: Workflow, target: Target, ref: Ref) -> list[Finding]:
    where = workflow.path
    fix = (
        f"Start {where} only on a push to {ref}, or give the deploying job an `if:` on that ref "
        "and name the job in deployed_by.job."
    )
    out = [
        Finding(
            "DEPLOY_ON_PULL_REQUEST",
            ERROR,
            f"{trigger} starts the workflow that deploys {target.label}",
            fix,
            where,
        )
        for trigger in ("pull_request", "pull_request_target")
        if trigger in workflow.triggers
    ]
    if "workflow_dispatch" in workflow.triggers:
        message = f"a manual run on any branch deploys {target.label}"
        out.append(Finding("DEPLOY_ON_DISPATCH", WARNING, message, fix, where))
    filters = workflow.push_filters()
    if filters is None:
        out.append(
            Finding(
                "DEPLOY_REF_MISMATCH",
                ERROR,
                f"a push to any ref deploys {target.label}; it deploys from {ref}",
                fix,
                where,
            )
        )
        return out
    branches, tags = filters
    wanted = ([ref.pattern], []) if ref.kind == "branch" else ([], [ref.pattern])
    if (branches, tags) != wanted and (branches or tags):
        got = ", ".join([f"branch {b}" for b in branches] + [f"tag {t}" for t in tags])
        message = f"pushes to {got} deploy {target.label}; it deploys from {ref}"
        out.append(Finding("DEPLOY_REF_MISMATCH", ERROR, message, fix, where))
    if not branches and not tags:
        out.append(
            Finding(
                "DEPLOY_NOT_ON_PUSH",
                WARNING,
                f"no push starts the workflow that deploys {target.label}",
                fix,
                where,
            )
        )
    return out


def deployer_findings(root: Path, target: Target, ref: Ref) -> list[Finding]:
    """The declared workflow exists, names the target, and starts only on the environment's ref."""
    if target.deployed_by is None:
        return []
    path, job = target.deployed_by.workflow, target.deployed_by.job
    workflow = read_workflow(root, path)
    if workflow is None:
        return [
            Finding(
                "WORKFLOW_MISSING",
                ERROR,
                f"{target.label} is deployed by {path}, which does not exist",
                f"Create {path} or fix deployed_by in {MANIFEST}.",
                path,
            )
        ]
    if job and job not in workflow.jobs:
        return [
            Finding(
                "WORKFLOW_JOB_MISSING",
                ERROR,
                f"{path} has no job {job!r}, which deploys {target.label}",
                f"Fix deployed_by.job in {MANIFEST}.",
                path,
            )
        ]
    out = []
    unnamed = [i for i in target.identifiers if not _names(workflow.text, i)]
    if unnamed:
        message = (
            f"{path} never names {', '.join(map(repr, unnamed))}, so nothing shows it deploys {target.label}"
        )
        fix = "Name the target in the deploy command, as --app, --service and --environment, or --name."
        out.append(Finding("WORKFLOW_TARGET_UNNAMED", WARNING, message, fix, path))
    if not _guarded(workflow, job, ref):
        out += _trigger_findings(workflow, target, ref)
    return out


def stray_deploys(found: list[Workflow], deploy_map: DeployMap) -> list[Finding]:
    """A workflow that deploys a target the map says something else deploys, or says nothing about."""
    out = []
    for target in deploy_map.targets():
        declared = target.deployed_by.workflow if target.deployed_by else ""
        for workflow in found:
            if workflow.path != declared and _deploys(workflow, target):
                message = f"{workflow.path} deploys {target.label}, but {MANIFEST} says " + (
                    f"{declared} does" if declared else "nothing does"
                )
                fix = f"Set {target.label}'s deployed_by to {workflow.path}, or stop it deploying there."
                out.append(Finding("WORKFLOW_UNDECLARED_DEPLOY", ERROR, message, fix, workflow.path))
    return out


def binding_findings(deploy_map: DeployMap) -> list[Finding]:
    """A target nothing ties to a ref: a platform that does not track branches, and no deploying workflow."""
    out = []
    for env in deploy_map.environments:
        for target in env.targets:
            spec = PLATFORMS[target.platform]
            if target.deployed_by:
                continue
            if env.ref.kind == "tag" and spec.tracks_branch:
                message = f"{spec.label} deploys from branches, and {env.name} deploys from {env.ref}"
                fix = f"Deploy {target.label} from a workflow started by the tag, and name it in deployed_by."
                out.append(Finding("TAG_NEEDS_WORKFLOW", ERROR, message, fix, target.label))
            elif not spec.tracks_branch:
                message = f"nothing in {MANIFEST} says what deploys {target.label}, so its ref goes unchecked"
                out.append(
                    Finding(
                        "TARGET_UNBOUND",
                        WARNING,
                        message,
                        "Name the deploying workflow in deployed_by.",
                        target.label,
                    )
                )
    return out


def offline_findings(root: Path, deploy_map: DeployMap) -> list[Finding]:
    """Everything that needs no network: leaks, env files, and the workflows against the map."""
    files = committable(root)
    out = leaks(root, files) + env_files(files) + binding_findings(deploy_map)
    for env in deploy_map.environments:
        for target in env.targets:
            out += deployer_findings(root, target, env.ref)
    return out + stray_deploys(workflows(root), deploy_map)


# Remote: what each target holds on its platform, compared by salted hash in memory.

type Prints = dict[str, str]  # a value's fingerprints by scheme; two values compare where they share a scheme


@dataclass
class Seen:
    """A target as its platform reports it: names, fingerprints where readable, the branch it deploys."""

    target: Target
    names: dict[str, Prints] = field(default_factory=dict)
    tracks_branch: bool = False
    branch: str | None = None
    problem: Finding | None = None


def same(a: Prints, b: Prints) -> bool | None:
    """Whether two values are equal: None when no scheme lets them be compared."""
    shared = set(a) & set(b)
    return all(a[s] == b[s] for s in shared) if shared else None


class Fingerprinter:
    """Salted hashes of a platform's values; the salt lives for one run, so nothing compares across runs."""

    def __init__(self) -> None:
        self._salt = secrets.token_bytes(32)

    def value(self, value: str) -> Prints:
        """Fingerprints for a value a platform returned in the clear."""
        return {"value": hmac.new(self._salt, value.encode(), hashlib.sha256).hexdigest()}


def _key_targets(deploy_map: DeployMap) -> dict[str, set[str]]:
    """For each target label, the key names declared for it."""
    out: dict[str, set[str]] = {}
    for sync in deploy_map.syncs():
        out.setdefault(sync.target.label, set()).add(sync.key.name)
    return out


def presence_findings(deploy_map: DeployMap, seen: dict[str, Seen]) -> list[Finding]:
    """Each declared key missing from its target, and each name on a target the map does not declare."""
    out = []
    for sync in deploy_map.syncs():
        found = seen.get(sync.target.label)
        if found and not found.problem and sync.key.name not in found.names:
            fix = f"Set {sync.key.name} on {sync.target.where}."
            out.append(
                Finding("KEY_MISSING", ERROR, f"{sync.label} is declared but not set", fix, sync.target.label)
            )
    declared = _key_targets(deploy_map)
    for label, found in seen.items():
        extra = sorted(
            n for n in found.names if n not in declared.get(label, set()) and not deploy_map.ignored(n)
        )
        out += [
            Finding(
                "KEY_UNDECLARED",
                WARNING,
                f"{name} is set on {label} but {MANIFEST} does not declare it there",
                f"Declare it under keys with target {found.target.id}, or remove it from the platform.",
                label,
            )
            for name in extra
        ]
    return out


def _prints(seen: dict[str, Seen], sync: Sync) -> Prints | None:
    found = seen.get(sync.target.label)
    return found.names.get(sync.key.name) if found and not found.problem else None


def sync_findings(deploy_map: DeployMap, seen: dict[str, Seen]) -> list[Finding]:
    """Within an environment a key holds one value on every target; across them, a distinct key differs."""
    out = []
    syncs = deploy_map.syncs()
    for key in deploy_map.keys:
        mine = [s for s in syncs if s.key == key and _prints(seen, s) is not None]
        unverified = False
        for i, a in enumerate(mine):
            for b in mine[i + 1 :]:
                equal = same(_prints(seen, a) or {}, _prints(seen, b) or {})
                if equal is None:
                    unverified = True
                elif a.target.env == b.target.env and not equal:
                    message = f"{key.name} differs between {a.target.label} and {b.target.label}"
                    fix = f"Set one value for {key.name} on every target in {a.target.env}."
                    out.append(Finding("KEY_OUT_OF_SYNC", ERROR, message, fix, a.target.env))
                elif a.target.env != b.target.env and equal and key.distinct:
                    message = f"{key.name} holds the same value on {a.target.label} and {b.target.label}"
                    fix = f"Mint a separate {key.name} for each environment, or mark it distinct: false."
                    out.append(Finding("KEY_NOT_DISTINCT", ERROR, message, fix, key.name))
        if unverified:
            message = f"some of {key.name}'s values cannot be compared: a platform here reports names only"
            out.append(Finding("KEY_UNVERIFIED", INFO, message, "", key.name))
    return out


def branch_findings(deploy_map: DeployMap, seen: dict[str, Seen]) -> list[Finding]:
    """A platform that deploys a target from a branch other than its environment's ref."""
    out = []
    for env in deploy_map.environments:
        for target in env.targets:
            found = seen.get(target.label)
            if not found or found.problem or not found.tracks_branch:
                continue
            if env.ref.kind == "tag" and found.branch:
                message = (
                    f"{target.where} deploys on pushes to {found.branch}; {env.name} deploys from {env.ref}"
                )
                fix = f"Turn off its branch deploys; the workflow in deployed_by deploys it from {env.ref}."
                out.append(Finding("BRANCH_DEPLOY_IN_TAG_ENVIRONMENT", ERROR, message, fix, target.label))
            elif env.ref.kind == "branch" and found.branch and found.branch != env.ref.pattern:
                message = (
                    f"{target.where} deploys from branch {found.branch}; {env.name} deploys from {env.ref}"
                )
                fix = f"Point its trigger at {env.ref.pattern}, or fix {env.name}'s branch in {MANIFEST}."
                out.append(Finding("BRANCH_MISMATCH", ERROR, message, fix, target.label))
            elif env.ref.kind == "branch" and not found.branch and not target.deployed_by:
                message = (
                    f"{target.where} has no branch deploys, and {MANIFEST} names no workflow that deploys it"
                )
                fix = (
                    f"Connect it to branch {env.ref.pattern}, or name its deploying workflow in deployed_by."
                )
                out.append(Finding("BRANCH_NOT_CONNECTED", WARNING, message, fix, target.label))
    return out


def credential_findings(targets: Iterable[Target], environ: Mapping[str, str]) -> list[Finding]:
    """Each platform token the remote check needs and cannot find, named once."""
    missing = sorted({t.credential for t in targets if not environ.get(t.credential, "").strip()})
    return [
        Finding(
            "TOKEN_MISSING",
            ERROR,
            f"{name} is not set, so targets that need it were not checked",
            f"Set {name} (a read-only token is enough); in CI, add it as a repository secret.",
            name,
            CONFIG,
        )
        for name in missing
    ]


def remote_findings(
    deploy_map: DeployMap, environ: Mapping[str, str], only_env: str = ""
) -> tuple[list[Finding], dict[str, Seen]]:
    """Every target in scope read from its platform, then the keys, values and branches compared."""
    targets = [t for t in deploy_map.targets() if not only_env or t.env == only_env]
    out = credential_findings(targets, environ)
    printer = Fingerprinter()
    seen: dict[str, Seen] = {}
    for target in targets:
        token = environ.get(target.credential, "").strip()
        if not token:
            continue
        found = observe(target, token, printer)
        seen[target.label] = found
        if found.problem:
            out.append(found.problem)
    return out + presence_findings(deploy_map, seen) + sync_findings(deploy_map, seen) + branch_findings(
        deploy_map, seen
    ), seen


# HTTP for the platform APIs. A token never goes over plain http, except to localhost (the tests' fake).


class Unreachable(Exception):
    """A platform could not be asked, or answered with an error: the finding to report for the target."""

    def __init__(self, finding: Finding) -> None:
        super().__init__(finding.message)
        self.finding = finding


def _url(url: str) -> str:
    base = os.environ.get(API_BASE, "")
    if not base:
        return url
    over, parts = urlsplit(base), urlsplit(url)
    return f"{over.scheme}://{over.netloc}{parts.path}" + (f"?{parts.query}" if parts.query else "")


def _connection(url: str) -> tuple[http.client.HTTPConnection, str]:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" and host not in LOCAL_HOSTS:
        raise Stop(
            "PLAIN_HTTP",
            f"refusing to send a token over plain http to {host}",
            f"Use https, or unset {API_BASE}.",
            CONFIG,
        )
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    if parts.scheme == "https":
        return http.client.HTTPSConnection(host, parts.port, timeout=TIMEOUT_SECONDS), target
    return http.client.HTTPConnection(host, parts.port, timeout=TIMEOUT_SECONDS), target


def request(method: str, url: str, headers: dict[str, str], body: object = None, *, where: str) -> object:
    """One call, JSON back. An error becomes an Unreachable with its finding: auth, not found, transient."""
    connection, path = _connection(_url(url))
    payload = json.dumps(body).encode() if body is not None else None
    sent = {"User-Agent": USER_AGENT, "Accept": "application/json", **headers}
    if payload is not None:
        sent["Content-Type"] = "application/json"
    try:
        connection.request(method, path, body=payload, headers=sent)
        response = connection.getresponse()
        status, raw = response.status, response.read()
    except ssl.SSLCertVerificationError as error:
        raise Stop(
            "TLS_FAILED", f"{urlsplit(url).hostname}: {error}", "Point SSL_CERT_FILE at a CA bundle.", CONFIG
        ) from error
    except OSError as error:
        finding = Finding(
            "PLATFORM_UNREACHABLE",
            ERROR,
            f"cannot reach {urlsplit(url).hostname}: {error}",
            "Retry.",
            where,
            TRANSIENT,
        )
        raise Unreachable(finding) from error
    finally:
        connection.close()
    _raise_for(status, urlsplit(url).hostname or "", where)
    try:
        return json.loads(raw or b"null")
    except ValueError as error:
        finding = Finding(
            "PLATFORM_ANSWER",
            ERROR,
            f"{urlsplit(url).hostname} answered {status} with no JSON",
            "Retry.",
            where,
            TRANSIENT,
        )
        raise Unreachable(finding) from error


def _raise_for(status: int, host: str, where: str) -> None:
    if status in SUCCESS:
        return
    if status in UNAUTHORIZED:
        fix = "Check the token: it must be current and allowed to read this target."
        raise Unreachable(
            Finding("TOKEN_REJECTED", ERROR, f"{host} refused the token ({status})", fix, where, AUTH)
        )
    if status == NOT_THERE:
        fix = f"Check the target's fields in {MANIFEST}."
        raise Unreachable(
            Finding("TARGET_NOT_FOUND", ERROR, f"{host} has no such target ({status})", fix, where, NOT_FOUND)
        )
    kind = TRANSIENT if status in RETRY_STATUSES else FINDINGS
    raise Unreachable(
        Finding(
            "PLATFORM_ERROR",
            ERROR,
            f"{host} answered {status}",
            "Retry; if it persists, check the platform's status page.",
            where,
            kind,
        )
    )


# The platforms. Each reads one target: the names set on it, a value's fingerprint where the platform returns
# values, and the branch it deploys from where the platform tracks one.

RAILWAY_API = "https://backboard.railway.com/graphql/v2"
FLY_MACHINES = "https://api.machines.dev"
FLY_API = "https://api.fly.io"
CLOUDFLARE_API = "https://api.cloudflare.com/client/v4"
FLY_MACAROON = ("fm1r_", "fm1a_", "fm2_")
# Worker bindings that are environment variables; the rest (KV, D1, R2, services) are resources, not keys.
CLOUDFLARE_VARIABLES = ("plain_text", "json", "secret_text", "secret_key", "secrets_store_secret")

RAILWAY_PROJECT = """query($id: String!) { project(id: $id) {
  services { edges { node { id name } } }
  environments { edges { node { id name } } } } }"""
RAILWAY_TARGET = """query($p: String!, $e: String!, $s: String!) {
  variables(projectId: $p, environmentId: $e, serviceId: $s)
  deploymentTriggers(projectId: $p, environmentId: $e, serviceId: $s) {
    edges { node { branch repository } } } }"""


def _nodes(table: object, key: str) -> list[dict[str, object]]:
    return [_table(_table(edge).get("node")) for edge in _list(_table(_table(table).get(key)).get("edges"))]


def _list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def graphql(
    url: str, headers: dict[str, str], query: str, variables: dict[str, str], *, where: str
) -> dict[str, object]:
    """A GraphQL call. Railway answers errors with HTTP 200 and an errors list, so those are read here."""
    answer = _table(request("POST", url, headers, {"query": query, "variables": variables}, where=where))
    errors = [str(_table(e).get("message", "")) for e in _list(answer.get("errors"))]
    if errors:
        text = "; ".join(errors)
        if "not authorized" in text.lower() or "unauthorized" in text.lower():
            fix = "Check the token: an account or workspace token, or with auth: project, this environment's."
            raise Unreachable(
                Finding("TOKEN_REJECTED", ERROR, f"Railway refused the token: {text}", fix, where, AUTH)
            )
        if "not found" in text.lower():
            fix = f"Check the project id in {MANIFEST}; it is the id in the project's settings, not its name."
            raise Unreachable(Finding("TARGET_NOT_FOUND", ERROR, f"Railway: {text}", fix, where, NOT_FOUND))
        raise Unreachable(
            Finding("PLATFORM_ERROR", ERROR, f"Railway: {text}", "Retry; if it persists, report it.", where)
        )
    return _table(answer.get("data"))


def _railway(target: Target, token: str, printer: Fingerprinter) -> Seen:
    header = (
        {"Project-Access-Token": token} if target.auth == "project" else {"Authorization": f"Bearer {token}"}
    )
    where = target.label
    project = _table(
        graphql(RAILWAY_API, header, RAILWAY_PROJECT, {"id": target.fields["project"]}, where=where).get(
            "project"
        )
    )
    ids = {}
    for kind, name in (
        ("environments", target.fields["environment"]),
        ("services", target.fields["service"]),
    ):
        match = next((str(n.get("id")) for n in _nodes(project, kind) if n.get("name") == name), "")
        if not match:
            names = ", ".join(sorted(str(n.get("name")) for n in _nodes(project, kind)))
            fix = f"Use one of: {names}." if names else f"Check the project id in {MANIFEST}."
            raise Unreachable(
                Finding(
                    "TARGET_NOT_FOUND",
                    ERROR,
                    f"Railway project has no {kind[:-1]} {name!r}",
                    fix,
                    where,
                    NOT_FOUND,
                )
            )
        ids[kind] = match
    args = {"p": target.fields["project"], "e": ids["environments"], "s": ids["services"]}
    data = graphql(RAILWAY_API, header, RAILWAY_TARGET, args, where=where)
    # A sealed variable comes back as its name with a null value: present, not comparable.
    names = {
        str(k): printer.value(v) if isinstance(v, str) else {}
        for k, v in _table(data.get("variables")).items()
    }
    branches = [str(n.get("branch")) for n in _nodes(data, "deploymentTriggers") if n.get("branch")]
    return Seen(target, names, tracks_branch=True, branch=branches[0] if branches else None)


def _fly_auth(token: str) -> dict[str, str]:
    if token.startswith(("FlyV1 ", "Bearer ")):
        return {"Authorization": token}
    return {"Authorization": f"FlyV1 {token}" if token.startswith(FLY_MACAROON) else f"Bearer {token}"}


def _fly(target: Target, token: str, _printer: Fingerprinter) -> Seen:
    headers, app = _fly_auth(token), target.fields["app"]
    answer = _table(request("GET", f"{FLY_MACHINES}/v1/apps/{app}/secrets", headers, where=target.label))
    # Fly's digest is keyed, truncated and deliberately collides: a change hint, not a comparison. Names only.
    names: dict[str, Prints] = {str(_table(s).get("name")): {} for s in _list(answer.get("secrets"))}
    seen = Seen(target, names)
    try:
        source = _table(
            request("GET", f"{FLY_API}/api/v1/apps/{app}/deployments/source", headers, where=target.label)
        )
    except (
        Unreachable
    ):  # no GitHub deploys connected (404), or the experimental endpoint refused: CI deploys it
        return seen
    data = _table(source.get("data"))
    seen.tracks_branch = True
    seen.branch = _text(data, "branch") if data.get("auto_deploy") else None
    return seen


def _cloudflare(target: Target, token: str, printer: Fingerprinter) -> Seen:
    headers = {"Authorization": f"Bearer {token}"}
    base = f"{CLOUDFLARE_API}/accounts/{target.fields['account_id']}/workers"
    script = target.fields["script"]
    listed = _table(request("GET", f"{base}/scripts/{script}/secrets", headers, where=target.label))
    names: dict[str, Prints] = {str(_table(s).get("name")): {} for s in _list(listed.get("result"))}
    settings = _table(
        _table(request("GET", f"{base}/scripts/{script}/settings", headers, where=target.label)).get("result")
    )
    for binding in map(_table, _list(settings.get("bindings"))):
        kind, name = _text(binding, "type"), _text(binding, "name")
        if kind == "plain_text":
            names[name] = printer.value(str(binding.get("text", "")))
        elif kind == "json":
            names[name] = printer.value(json.dumps(binding.get("json"), sort_keys=True))
        elif kind in CLOUDFLARE_VARIABLES:
            names.setdefault(name, {})
    return _cloudflare_branch(Seen(target, names), base, headers)


def _cloudflare_branch(seen: Seen, base: str, headers: dict[str, str]) -> Seen:
    """Workers Builds' production branch, when the Worker is git-connected and the token may read Builds."""
    script = seen.target.fields["script"]
    try:
        scripts = _list(
            _table(request("GET", f"{base}/scripts", headers, where=seen.target.label)).get("result")
        )
        tag = next((_text(_table(s), "tag") for s in scripts if _table(s).get("id") == script), "")
        if not tag:
            return seen
        build_base = base.replace("/workers", "/builds/workers")
        config = _table(
            _table(request("GET", f"{build_base}/{tag}", headers, where=seen.target.label)).get("result")
        )
    except Unreachable:  # not git-connected, or an account-owned token, which Builds refuses: CI deploys it
        return seen
    repository = _table(config.get("git_repository"))
    if repository:
        seen.tracks_branch, seen.branch = True, _text(repository, "branch") or None
    return seen


ADAPTERS: dict[str, Callable[[Target, str, Fingerprinter], Seen]] = {
    "railway": _railway,
    "fly": _fly,
    "cloudflare": _cloudflare,
}


def observe(target: Target, token: str, printer: Fingerprinter) -> Seen:
    """One target read from its platform; a failure becomes the Seen's problem, never an exception."""
    try:
        return ADAPTERS[target.platform](target, token, printer)
    except Unreachable as failed:
        return Seen(target, problem=failed.finding)


# The verbs. Each returns a Result; main() prints it as text or as the JSON envelope.


@dataclass
class Result:
    """What a verb found: its data, its findings, the lines a person reads, and what to run next."""

    data: dict[str, object]
    findings: list[Finding] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    next_steps: list[tuple[str, str]] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        """The exit code its findings call for."""
        return exit_code(self.findings)

    def envelope(self) -> dict[str, object]:
        """The JSON envelope: status, data, findings, warnings, next steps, and error when it failed."""
        errors = [f for f in self.findings if f.severity == ERROR]
        out: dict[str, object] = {
            "status": "error" if errors else "ok",
            "data": self.data,
            "findings": [f.row() for f in self.findings],
            "warnings": [f.message for f in self.findings if f.severity == WARNING],
            "next_steps": [{"why": why, "run": run} for why, run in self.next_steps],
        }
        if errors:
            first = next(f for f in errors if f.exit_code == self.exit_code)
            out["error"] = {
                "code": first.code,
                "message": f"{len(errors)} error(s); the first: {first.message}",
                "fix": first.fix,
                "transient": self.exit_code == TRANSIENT,
                "exit_code": self.exit_code,
            }
        return out


def _ref_row(ref: Ref) -> dict[str, str]:
    return {"kind": ref.kind, "pattern": ref.pattern}


def _target_row(target: Target) -> dict[str, object]:
    deployer = target.deployed_by
    return {
        "id": target.id,
        "platform": target.platform,
        "where": target.where,
        "fields": target.fields,
        "deployed_by": {"workflow": deployer.workflow, "job": deployer.job} if deployer else None,
        "credential": target.credential,
    }


def _sync_state(sync: Sync, seen: dict[str, Seen] | None) -> str:
    if seen is None:
        return "declared"
    found = seen.get(sync.target.label)
    if found is None:
        return "unchecked"
    if found.problem:
        return "unreadable"
    return "present" if sync.key.name in found.names else "missing"


def list_verb(root: Path, *, env: str, remote: bool, environ: Mapping[str, str]) -> Result:
    """The map as data: environments with their refs and targets, keys, and every key-on-target sync."""
    deploy_map = load(root)
    if env and env not in {e.name for e in deploy_map.environments}:
        raise Stop("ENV_UNKNOWN", f"no environment {env!r} in {MANIFEST}", "Run: envmap list", USAGE)
    findings: list[Finding] = []
    seen: dict[str, Seen] | None = None
    if remote:
        findings = credential_findings([t for t in deploy_map.targets() if not env or t.env == env], environ)
        seen = {}
        printer = Fingerprinter()
        for target in deploy_map.targets():
            token = environ.get(target.credential, "").strip()
            if (env and target.env != env) or not token:
                continue
            found = seen[target.label] = observe(target, token, printer)
            if found.problem:
                findings.append(found.problem)
    envs = [e for e in deploy_map.environments if not env or e.name == env]
    syncs = [s for s in deploy_map.syncs() if not env or s.target.env == env]
    declared = _key_targets(deploy_map)
    data: dict[str, object] = {
        "file": MANIFEST,
        "environments": [
            {"name": e.name, "ref": _ref_row(e.ref), "targets": [_target_row(t) for t in e.targets]}
            for e in envs
        ],
        "keys": [
            {
                "name": k.name,
                "targets": list(k.targets),
                "environments": list(k.environments),
                "distinct": k.distinct,
                "note": k.note,
            }
            for k in deploy_map.keys
        ],
        "syncs": [
            {
                "key": s.key.name,
                "environment": s.target.env,
                "target": s.target.id,
                "platform": s.target.platform,
                "state": _sync_state(s, seen),
            }
            for s in syncs
        ],
    }
    if seen is not None:
        data["undeclared"] = {
            label: sorted(
                n for n in found.names if n not in declared.get(label, set()) and not deploy_map.ignored(n)
            )
            for label, found in seen.items()
            if not found.problem
        }
    result = Result(data, findings, _list_lines(data))
    result.next_steps = [("Check the map", "envmap check")] if not remote else [("Check it", "envmap check")]
    return result


def _list_lines(data: dict[str, object]) -> list[str]:
    lines = []
    for env in data["environments"] if isinstance(data["environments"], list) else []:
        ref = env["ref"]
        lines.append(f"{env['name']}  deploys from {ref['kind']} {ref['pattern']}")
        for t in env["targets"]:
            deployer = f"  deployed by {t['deployed_by']['workflow']}" if t["deployed_by"] else ""
            lines.append(f"  {t['id']:<12} {t['where']}{deployer}")
        if not env["targets"]:
            lines.append("  (no targets)")
    keys = data["keys"] if isinstance(data["keys"], list) else []
    lines += ["", f"keys ({len(keys)})"]
    lines += [
        f"  {k['name']:<28} on {', '.join(k['targets'])}"
        + ("" if k["distinct"] else "  (same in every environment)")
        for k in keys
    ]
    syncs = data["syncs"] if isinstance(data["syncs"], list) else []
    lines += ["", f"syncs ({len(syncs)})"]
    width = max((len(f"{s['environment']}:{s['target']}") for s in syncs), default=0)
    lines += [
        f"  {s['key']:<28} {s['environment'] + ':' + s['target']:<{width}}  {s['state']}" for s in syncs
    ]
    for label, names in _table(data.get("undeclared")).items():
        if names:
            lines.append(f"\nset on {label}, not declared: {', '.join(_strs(names))}")
    return lines


def check_verb(root: Path, *, env: str, offline: bool, environ: Mapping[str, str]) -> Result:
    """The map against the tree, the workflows, and (unless offline) the platforms."""
    deploy_map = load(root)
    if env and env not in {e.name for e in deploy_map.environments}:
        raise Stop("ENV_UNKNOWN", f"no environment {env!r} in {MANIFEST}", "Run: envmap list", USAGE)
    findings = offline_findings(root, deploy_map)
    checked = 0
    if not offline:
        remote, seen = remote_findings(deploy_map, environ, env)
        findings += remote
        checked = len([s for s in seen.values() if not s.problem])
    data: dict[str, object] = {
        "offline": offline,
        "environments": len(deploy_map.environments),
        "targets": len(deploy_map.targets()),
        "keys": len(deploy_map.keys),
        "syncs": len(deploy_map.syncs()),
        "targets_checked": checked,
    }
    errors = sum(f.severity == ERROR for f in findings)
    where = (
        "offline"
        if offline
        else f"{checked} of {len(deploy_map.targets())} target(s) read from their platforms"
    )
    lines = [_finding_line(f) for f in findings]
    lines.append(
        f"{'FAIL' if errors else 'ok'}: {errors} error(s), {len(findings) - errors} other finding(s); {where}"
    )
    result = Result(data, findings, lines)
    if errors:
        result.next_steps = [("See what is declared", "envmap list" + (" --remote" if not offline else ""))]
    elif offline and deploy_map.targets():
        result.next_steps = [("Check against the platforms", "envmap check")]
    return result


def _finding_line(f: Finding) -> str:
    fix = f"\n      fix: {f.fix}" if f.fix else ""
    return f"{f.severity.upper():<7} {f.code}  {f.where}: {f.message}{fix}"


# init: the files a repository needs, each written once; doctor: what is still missing.

HOOK = """\
#!/bin/sh
# envmap's offline check before every commit: secrets.yaml, the leak scan, and the refs of the deploy
# workflows. Written by `envmap init`. The platform check runs in CI, where the tokens are.
if ! command -v uv >/dev/null 2>&1; then
  echo "envmap: uv is not installed, so the deploy-map check did not run (https://docs.astral.sh/uv/)" >&2
  exit 0
fi
exec {command} check --offline
"""

PRE_COMMIT_SNIPPET = """\
  - repo: local
    hooks:
      - id: envmap
        name: envmap check --offline
        entry: {command} check --offline
        language: system
        pass_filenames: false
        always_run: true
"""


def vendored_path(root: Path) -> str:
    """The repository's copy of this file: the first of VENDORED_PATHS that exists, else tools/envmap.py."""
    return next((p for p in VENDORED_PATHS if (root / p).is_file()), VENDORED)


OFFLINE_JOB = """
  offline:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v7
      - run: {command} check --offline
"""


def workflow_text(
    deploy_map: DeployMap | None, command: str = f"uv run {VENDORED}", *, offline_job: bool = True
) -> str:
    """The CI workflow: offline on every push and pull request, the platforms on every push and nightly."""
    names = sorted({t.credential for t in deploy_map.targets()}) if deploy_map else []
    env = "".join(f"          {n}: ${{{{ secrets.{n} }}}}\n" for n in names)
    env_block = f"        env:\n{env}" if env else ""
    offline = OFFLINE_JOB.format(command=command) if offline_job else ""
    where = "on every push and pull request" if offline_job else "in the repository's main CI workflow"
    pull_request = "  pull_request:\n" if offline_job else ""
    return f"""\
# The deploy map in {MANIFEST}, checked. `envmap init --force` rewrites this file; it must, once a target
# with a new platform token is added, so the token reaches the platform job.
#   offline    the schema, the leak scan and the deploy workflows' refs, {where}
#   platforms  each target's keys, values and deploy branch, read from its platform with read-only tokens kept
#              as repository secrets; not on pull requests, which from a fork get no secrets
name: envmap

on:
  push:
{pull_request}  schedule:
    - cron: "23 7 * * *"
  workflow_dispatch:

permissions:
  contents: read

jobs:{offline}
  platforms:
    if: github.event_name != 'pull_request'
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v7
      - run: {command} check
{env_block}"""


def _environments(specs: list[str], default_branch: str) -> dict[str, object]:
    if not specs:
        return {"staging": {"branch": default_branch}, "production": {"tag": "v*"}}
    out: dict[str, object] = {}
    for spec in specs:
        name, sep, ref = spec.partition("=")
        if not sep or not name or not ref:
            raise Stop(
                "USAGE",
                f"--environment {spec!r} is not NAME=BRANCH or NAME=tag:PATTERN",
                "Example: --environment production=tag:v*",
                USAGE,
            )
        out[name] = {"tag": ref.removeprefix("tag:")} if ref.startswith("tag:") else {"branch": ref}
    return out


def _default_branch(root: Path) -> str:
    head = git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD").strip()
    return head.removeprefix("origin/") or git(root, "branch", "--show-current").strip() or "main"


def example_keys(root: Path) -> list[str]:
    """The names in .env.example (or .env.sample), for the comment that lists keys still to declare."""
    for name in (".env.example", ".env.sample", ".env.template"):
        path = root / name
        if path.is_file():
            found = re.findall(r"^\s*(?:export\s+)?([A-Z_][A-Z0-9_]*)\s*=", path.read_text(), re.MULTILINE)
            return sorted(set(found))
    return []


def _hook_plan(root: Path, command: str) -> list[tuple[str, str, str]]:
    """Where the pre-commit hook goes: (path, action, why). Never replaces a hook it did not write."""
    if (root / ".pre-commit-config.yaml").is_file():
        snippet = PRE_COMMIT_SNIPPET.format(command=command)
        return [
            (
                ".pre-commit-config.yaml",
                "print",
                "uses the pre-commit framework; add under repos:\n" + snippet,
            )
        ]
    hooks_path = git(root, "config", "--get", "core.hooksPath").strip()
    folder = hooks_path or HOOKS_DIR
    hook = f"{folder}/pre-commit"
    if (root / hook).is_file() or (not hooks_path and (root / ".git" / "hooks" / "pre-commit").is_file()):
        existing = hook if (root / hook).is_file() else ".git/hooks/pre-commit"
        if "envmap" in (root / existing).read_text():
            return [(existing, "skip", "already runs envmap")]
        return [
            (
                existing,
                "print",
                f"a hook exists; add this line to it:\n  {command} check --offline",
            )
        ]
    plan = [(hook, "create", "runs the offline check before every commit")]
    if not hooks_path:
        plan.append(
            ("core.hooksPath", "configure", f"git config core.hooksPath {HOOKS_DIR}; each clone sets it once")
        )
    return plan


def _gitignore_lines(root: Path) -> list[str]:
    path = root / ".gitignore"
    have = set(path.read_text().splitlines()) if path.is_file() else set()
    return [line for line in (".env", ".env.*", "!.env.example") if line not in have]


def init_verb(root: Path, *, environments: list[str], dry_run: bool, force: bool, source: Path) -> Result:
    """Write what is missing: secrets.yaml, the vendored CLI, the workflow, the hook, the .gitignore lines."""
    if not (root / ".git").exists():
        raise Stop(
            "NOT_A_REPO",
            f"{root} is not a git repository",
            "Run envmap init at the repository root.",
            NOT_FOUND,
        )
    plan: list[tuple[str, str, str]] = []
    contents: dict[str, str] = {}
    if (root / MANIFEST).is_file():
        plan.append((MANIFEST, "skip", "exists; envmap never rewrites the map"))
        deploy_map: DeployMap | None = load(root)
    else:
        data = {"version": SCHEMA_VERSION, "environments": _environments(environments, _default_branch(root))}
        text = render(data)
        names = example_keys(root)
        if names:
            text += "  # Found in the example env file; give each its targets:\n" + "".join(
                f"  # {n}:\n" for n in names
            )
        contents[MANIFEST] = text
        plan.append((MANIFEST, "create", "the map, with your environments and no targets yet"))
        deploy_map = parse(data)
    vendored = vendored_path(root)
    for path, text, why in (
        (vendored, source.read_text(), f"envmap {VERSION}, so CI and the hook need nothing but uv"),
        (WORKFLOW, workflow_text(deploy_map, f"uv run {vendored}"), "the offline and platform checks in CI"),
    ):
        current = (root / path).read_text() if (root / path).is_file() else None
        if current == text:
            plan.append((path, "skip", "up to date"))
        elif current is not None and not force:
            plan.append((path, "skip", "exists and differs; --force rewrites it"))
        else:
            contents[path] = text
            plan.append((path, "update" if current is not None else "create", why))
    hook_plan = _hook_plan(root, f"uv run --quiet {vendored}")
    plan += hook_plan
    contents |= {
        p: HOOK.format(command=f"uv run --quiet {vendored}") for p, a, _ in hook_plan if a == "create"
    }
    missing = _gitignore_lines(root)
    if missing:
        plan.append((".gitignore", "update", "ignore env files: " + ", ".join(missing)))
    if not dry_run:
        _apply(
            root,
            contents,
            missing,
            configure=any(a == "configure" for _, a, _ in hook_plan),
            vendored=vendored,
        )
    rows = [{"path": p, "action": a, "why": w} for p, a, w in plan]
    verb = "would" if dry_run else "did"
    lines = [f"{a:<10} {p}  ({w})" for p, a, w in plan]
    lines.append(f"{'dry run: nothing written' if dry_run else 'done'}")
    result = Result({"dry_run": dry_run, "plan": rows, "note": f"init {verb} what plan lists"}, [], lines)
    result.next_steps = [
        ("Declare targets and keys", f"edit {MANIFEST}"),
        ("Check what is still missing", "envmap doctor"),
        ("Check the map", "envmap check --offline"),
    ]
    return result


def _apply(
    root: Path, contents: dict[str, str], gitignore: list[str], *, configure: bool, vendored: str
) -> None:
    for path, text in contents.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        if path.endswith("pre-commit") or path == vendored:
            file.chmod(0o755)
    if gitignore:
        path = root / ".gitignore"
        before = path.read_text() if path.is_file() else ""
        path.write_text(
            before + ("" if not before or before.endswith("\n") else "\n") + "\n".join(gitignore) + "\n"
        )
    if configure:
        git(root, "config", "core.hooksPath", HOOKS_DIR)


@dataclass(frozen=True)
class Probe:
    """One doctor check: its name, whether it holds, and the finding when it does not."""

    name: str
    finding: Finding | None = None
    detail: str = ""


def _vendored_version(root: Path) -> str:
    path = root / vendored_path(root)
    found = re.search(r'^VERSION = "([^"]+)"', path.read_text(), re.MULTILINE) if path.is_file() else None
    return found.group(1) if found else ""


def _doctor_manifest(root: Path) -> tuple[Probe, DeployMap | None]:
    try:
        deploy_map = load(root)
    except Stop as stop:
        return Probe("map", Finding(stop.code, ERROR, stop.message, stop.fix, MANIFEST, stop.exit_code)), None
    counts = (len(deploy_map.environments), len(deploy_map.targets()), len(deploy_map.keys))
    detail = "{} environment(s), {} target(s), {} key(s)".format(*counts)
    return Probe("map", None, detail), deploy_map


def _doctor_vendored(root: Path) -> Probe:
    have = _vendored_version(root)
    if not have:
        return Probe(
            "vendored",
            Finding(
                "VENDORED_MISSING",
                ERROR,
                f"no {VENDORED}; CI and the hook run it",
                "Run: envmap init",
                VENDORED,
                CONFIG,
            ),
        )
    path = vendored_path(root)
    if have != VERSION:
        fix = "Run: envmap init --force (rewrites the vendored copy and the workflow)"
        return Probe(
            "vendored",
            Finding("VENDORED_STALE", WARNING, f"{path} is envmap {have}; this is {VERSION}", fix, path),
        )
    return Probe("vendored", None, f"{path}, envmap {have}")


def _doctor_workflow(root: Path, deploy_map: DeployMap | None) -> Probe:
    path = root / WORKFLOW
    if not path.is_file():
        uses = [w.path for w in workflows(root) if "envmap" in w.text]
        if uses:
            return Probe("workflow", None, f"runs in {', '.join(uses)}")
        return Probe(
            "workflow",
            Finding(
                "WORKFLOW_ABSENT",
                ERROR,
                "no workflow runs envmap in CI",
                "Run: envmap init",
                WORKFLOW,
                CONFIG,
            ),
        )
    text = path.read_text()
    needed = sorted({t.credential for t in deploy_map.targets()}) if deploy_map else []
    absent = [n for n in needed if f"secrets.{n}" not in text]
    if absent:
        message = f"{WORKFLOW} does not pass {', '.join(absent)} to the platform check"
        return Probe(
            "workflow",
            Finding("WORKFLOW_STALE", ERROR, message, "Run: envmap init --force", WORKFLOW, CONFIG),
        )
    return Probe("workflow", None, WORKFLOW)


def _doctor_hook(root: Path) -> Probe:
    agent = next(
        (p for p in AGENT_HOOKS if (root / p).is_file() and "envmap" in (root / p).read_text()), None
    )
    if agent:
        return Probe("hook", None, f"a Claude Code hook in {agent}")
    framework = root / ".pre-commit-config.yaml"
    if framework.is_file():
        ok = "envmap" in framework.read_text()
        finding = (
            None
            if ok
            else Finding(
                "HOOK_ABSENT",
                ERROR,
                ".pre-commit-config.yaml has no envmap hook",
                "Run: envmap init (it prints the entry)",
                ".pre-commit-config.yaml",
                CONFIG,
            )
        )
        return Probe("hook", finding, "pre-commit framework")
    folder = git(root, "config", "--get", "core.hooksPath").strip() or ".git/hooks"
    hook = root / folder / "pre-commit"
    if not hook.is_file() or "envmap" not in hook.read_text():
        fix = (
            f"Run: git config core.hooksPath {HOOKS_DIR}"
            if (root / HOOKS_DIR / "pre-commit").is_file()
            else "Run: envmap init"
        )
        return Probe(
            "hook",
            Finding("HOOK_ABSENT", ERROR, f"no pre-commit hook in {folder} runs envmap", fix, folder, CONFIG),
        )
    if not os.access(hook, os.X_OK):
        return Probe(
            "hook",
            Finding(
                "HOOK_NOT_EXECUTABLE",
                ERROR,
                f"{folder}/pre-commit is not executable",
                f"Run: chmod +x {folder}/pre-commit",
                folder,
                CONFIG,
            ),
        )
    return Probe("hook", None, f"{folder}/pre-commit")


def _doctor_gitignore(root: Path) -> Probe:
    if git(root, "check-ignore", "--no-index", ".env").strip():
        return Probe("gitignore", None, ".env is ignored")
    return Probe(
        "gitignore",
        Finding(
            "ENV_NOT_IGNORED",
            ERROR,
            ".gitignore does not cover .env",
            "Run: envmap init (adds .env, .env.* and !.env.example)",
            ".gitignore",
        ),
    )


def _doctor_tokens(root: Path, deploy_map: DeployMap | None, environ: Mapping[str, str]) -> list[Probe]:
    needed = sorted({t.credential for t in deploy_map.targets()}) if deploy_map else []
    listed = git_hub_secrets(root)
    out = []
    for name in needed:
        here = bool(environ.get(name, "").strip())
        detail = f"{'set' if here else 'not set'} here" + (
            "" if listed is None else f"; {'a' if name in listed else 'no'} repository secret"
        )
        if listed is not None and name not in listed:
            fix = f"Run: gh secret set {name}  (paste a read-only token when it asks)"
            out.append(
                Probe(
                    f"token {name}",
                    Finding(
                        "SECRET_ABSENT",
                        ERROR,
                        f"CI has no {name}, so the platform check cannot run",
                        fix,
                        name,
                        CONFIG,
                    ),
                    detail,
                )
            )
        else:
            out.append(Probe(f"token {name}", None, detail))
    return out


def git_hub_secrets(root: Path) -> set[str] | None:
    """The repository's Actions secret names through gh, or None when gh cannot say."""
    if not shutil.which("gh"):
        return None
    try:
        done = subprocess.run(
            ["gh", "secret", "list", "--json", "name"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode:
        return None
    try:
        return {str(_table(row).get("name")) for row in json.loads(done.stdout or "[]")}
    except ValueError:
        return None


def _doctor_refs(root: Path, deploy_map: DeployMap | None) -> list[Probe]:
    if not deploy_map or not git(root, "remote", "get-url", "origin").strip():
        return []
    out = []
    for env in deploy_map.environments:
        if env.ref.kind != "branch":
            continue
        there = git(root, "ls-remote", "--heads", "origin", env.ref.pattern).strip()
        finding = (
            None
            if there
            else Finding(
                "BRANCH_ABSENT",
                WARNING,
                f"origin has no branch {env.ref.pattern}, which deploys {env.name}",
                f"Push {env.ref.pattern}, or fix {env.name}'s branch in {MANIFEST}.",
                env.name,
            )
        )
        out.append(Probe(f"branch {env.ref.pattern}", finding, env.name))
    return out


def _probe_line(probe: Probe, width: int) -> str:
    if probe.finding is None:
        return f"{'ok':<8} {probe.name:<{width}} {probe.detail}"
    fix = f"\n         fix: {probe.finding.fix}" if probe.finding.fix else ""
    return f"{probe.finding.severity:<8} {probe.name:<{width}} {probe.finding.message}{fix}"


def doctor_verb(root: Path, *, environ: Mapping[str, str]) -> Result:
    """What this repository still needs before the checks can run, each with its fix."""
    uv = Probe(
        "uv",
        None
        if shutil.which("uv")
        else Finding(
            "UV_ABSENT",
            ERROR,
            "uv is not installed; the hook and CI run envmap with it",
            "Install: https://docs.astral.sh/uv/",
            "uv",
            CONFIG,
        ),
    )
    manifest_probe, deploy_map = _doctor_manifest(root)
    probes = [
        uv,
        manifest_probe,
        _doctor_vendored(root),
        _doctor_workflow(root, deploy_map),
        _doctor_hook(root),
        _doctor_gitignore(root),
    ]
    probes += _doctor_tokens(root, deploy_map, environ) + _doctor_refs(root, deploy_map)
    findings = [p.finding for p in probes if p.finding]
    rows = [
        {
            "check": p.name,
            "ok": p.finding is None or p.finding.severity != ERROR,
            "detail": p.detail,
            "finding": p.finding.row() if p.finding else None,
        }
        for p in probes
    ]
    width = max(len(p.name) for p in probes)
    lines = [_probe_line(p, width) for p in probes]
    result = Result({"checks": rows}, findings, lines)
    result.next_steps = (
        [("Fix the first error", next(f.fix for f in findings if f.severity == ERROR))]
        if result.exit_code
        else [("Check the map", "envmap check --offline")]
    )
    return result


# The command line.

EXAMPLES = """\
examples:
  envmap init                                   secrets.yaml, tools/envmap.py, the workflow and the hook
  envmap init --environment staging=main --environment production=tag:v* --dry-run
  envmap doctor                                 what is missing, each with its fix
  envmap list --env production                  one environment's targets, keys and syncs
  envmap list --remote --json                   with what each platform holds, by name
  envmap check --offline                        the pre-commit hook's check: no network
  envmap check                                  CI's check: reads every target from its platform

exit codes: 0 ok, 1 findings, 2 usage, 3 not found, 4 auth, 75 transient (retry), 78 config
tokens (read from the environment, never from a flag): RAILWAY_API_TOKEN (or a target's token_env;
  auth: project sends it as a project token), FLY_API_TOKEN, CLOUDFLARE_API_TOKEN
"""


def parser() -> argparse.ArgumentParser:
    """The argument parser, with every verb and its flags."""
    top = argparse.ArgumentParser(
        prog="envmap",
        description=(__doc__ or "").splitlines()[0],
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    top.add_argument("--version", action="version", version=f"envmap {VERSION}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--root", type=Path, default=None, help="the repository root (default: the git top level here)"
    )
    common.add_argument("--json", action="store_true", help="print one JSON envelope on stdout")
    common.add_argument("--quiet", "-q", action="store_true", help="print only errors")
    verbs = top.add_subparsers(dest="verb", required=True, metavar="{init,doctor,list,check}")
    init = verbs.add_parser("init", parents=[common], help="write what the repository needs")
    init.add_argument(
        "--environment",
        action="append",
        default=[],
        metavar="NAME=REF",
        help="NAME=BRANCH or NAME=tag:PATTERN; repeat for each",
    )
    init.add_argument("--dry-run", action="store_true", help="show the plan, write nothing")
    init.add_argument(
        "--force", action="store_true", help="rewrite the vendored copy and the workflow (never secrets.yaml)"
    )
    verbs.add_parser("doctor", parents=[common], help="what is missing before the checks can run")
    listing = verbs.add_parser("list", parents=[common], help="environments, refs, targets, keys and syncs")
    listing.add_argument("--env", default="", help="one environment")
    listing.add_argument("--remote", action="store_true", help="read each target from its platform")
    check = verbs.add_parser(
        "check", parents=[common], help="the map against the tree, workflows and platforms"
    )
    check.add_argument("--env", default="", help="only this environment's targets on the platforms")
    check.add_argument(
        "--offline", action="store_true", help="no network: the schema, the leak scan, the workflows"
    )
    return top


def _root(given: Path | None) -> Path:
    if given is not None:
        return given.resolve()
    top = git(Path.cwd(), "rev-parse", "--show-toplevel").strip()
    return Path(top) if top else Path.cwd()


def run(argv: list[str], environ: Mapping[str, str]) -> tuple[int, dict[str, object], list[str]]:
    """Run one verb: the exit code, the JSON envelope, and the text a person reads."""
    args = parser().parse_args(argv)
    root = _root(args.root)
    verbs: dict[str, Callable[[], Result]] = {
        "init": lambda: init_verb(
            root, environments=args.environment, dry_run=args.dry_run, force=args.force, source=Path(__file__)
        ),
        "doctor": lambda: doctor_verb(root, environ=environ),
        "list": lambda: list_verb(root, env=args.env, remote=args.remote, environ=environ),
        "check": lambda: check_verb(root, env=args.env, offline=args.offline, environ=environ),
    }
    try:
        result = verbs[args.verb]()
    except Stop as stop:
        envelope: dict[str, object] = {"status": "error", "error": stop.envelope()}
        return stop.exit_code, envelope, [f"error: {stop.message}", f"fix: {stop.fix}"]
    lines = result.lines
    if args.quiet:
        lines = [_finding_line(f) for f in result.findings if f.severity == ERROR]
    elif result.next_steps:
        width = max(len(why) for why, _ in result.next_steps) + 2
        lines = [
            *lines,
            "",
            "next:",
            *[f"  {(why + ':').ljust(width)} {run_}" for why, run_ in result.next_steps],
        ]
    return result.exit_code, result.envelope(), lines


def main(argv: list[str] | None = None) -> int:
    """The entry point: text by default, --json for the envelope; stdout for data, stderr for errors."""
    args = sys.argv[1:] if argv is None else argv
    code, envelope, lines = run(args, os.environ)
    if "--json" in args:
        sys.stdout.write(json.dumps(envelope, indent=1) + "\n")
    elif envelope.get("status") == "error" and "data" not in envelope:
        sys.stderr.write("\n".join(lines) + "\n")
    elif lines:
        sys.stdout.write("\n".join(lines) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
