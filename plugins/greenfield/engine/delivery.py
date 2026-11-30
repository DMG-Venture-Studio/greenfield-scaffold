"""What the repository holds on GitHub: the CI workflow, the provisioning manifest, code owners, the issue mirror.

Files only. Nothing here talks to GitHub: `tools/toolkit/github_provision.py` applies the manifest with `gh` on a
machine where it is signed in, and the workflows run with the token GitHub gives them.
"""

from __future__ import annotations

import json

import commands
from intake import Project

CHECK_JOB = "check"  # the one status the rule on the default branch requires; steps change, the name does not
MANIFEST = ".github/provision.toml"
TEST_DATABASE_ENV = "TEST_DATABASE_URL"
POSTGRES_IMAGE = "postgres:17"
EMITTER = "scripts/serial-build/gate-items.sh"  # serial-build copies it in; it prints the ledger as items
MIRROR_SWITCH = "LEDGER_ISSUES"
QUEUE_LABEL = "needs-triage"

AUDIT_LABELS = (
    ("harness", "5319e7", "A finding of the weekly audit of what the coding agent loads"),
    ("harness-audit", "0e8a16", "The weekly audit's rollup issue; its comments are the review log"),
)
# The labels tools/toolkit/issue_mirror.py puts on the issues it owns; tests/toolkit holds the two lists equal.
MIRROR_LABELS = (
    ("ledger", "0052cc", "Mirrored from the repository's ledger; edits here are overwritten"),
    ("kind:stage", "bfd4f2", "A stage: the parent of its gates"),
    ("kind:gate", "bfd4f2", "A gate: one slice the owner runs and accepts"),
    ("state:planned", "ededed", "Named in the roadmap, not yet written out"),
    ("state:ready", "fbca04", "Written out and ready to build"),
    ("state:active", "0e8a16", "Being built now"),
    ("state:shipped", "6f42c1", "Accepted and recorded as done"),
)
AUTO_CLOSE_WHY = (
    "Work is accepted on staging after its pull request merges. Left on, GitHub closes the linked issue at "
    "merge, before anyone has accepted it."
)


def _s(value: str) -> str:
    return json.dumps(value)


def _steps(p: Project) -> list[tuple[str, str]]:
    """One CI step per starter row of CONSTRAINTS.md that names a single command; the plants run weekly."""
    return [
        (c.dimension, c.command.strip("`"))
        for c in commands.checks(p)
        if c.status == "starter" and c.dimension != "Plants" and c.command.startswith("`") and c.command.endswith("`")
    ]


def _plant_files(p: Project) -> list[str]:
    return ["plants-contracts.toml", "plants.toml"] + (["web/plants.toml"] if p.web else [])


def _postgres(p: Project) -> str:
    if p.database != "postgres":
        return ""
    return f"""    # The throwaway database the store tests run against. Its password is this job's alone, not a secret.
    services:
      postgres:
        image: {POSTGRES_IMAGE}
        env:
          POSTGRES_PASSWORD: postgres
          POSTGRES_DB: {p.package}_test
        ports:
          - 5432:5432
        options: >-
          --health-cmd "pg_isready -U postgres" --health-interval 5s --health-timeout 5s --health-retries 12
    env:
      {TEST_DATABASE_ENV}: postgresql://postgres:postgres@localhost:5432/{p.package}_test
"""


def _setup(p: Project) -> str:
    web = "      - name: Web tools\n        run: cd web && npm install --no-audit --no-fund\n" if p.web else ""
    return (
        "      - uses: actions/checkout@v4\n"
        "      - uses: astral-sh/setup-uv@v7\n"
        "      - name: Tools\n        run: uv sync\n"
        f"{web}"
    )


def ci_workflow(p: Project) -> str:
    """`.github/workflows/ci.yml`: every starter check as a step of one job, and the plants weekly."""
    always = "        if: ${{ !cancelled() }}\n"  # a step still runs after an earlier one failed
    steps = "".join(f"      - name: {name}\n{always}        run: {command}\n" for name, command in _steps(p))
    plants = "".join(
        f"      - name: Plants in {path}\n{always}        run: uv run python tools/toolkit/prove_checks.py {path}\n"
        for path in _plant_files(p)
    )
    return f"""# Every check of CONSTRAINTS.md that works, as the steps of one job named `{CHECK_JOB}`. The rule on the default
# branch in {MANIFEST} requires that job by name, so the name never changes: a check that gets
# built joins as a step here, with the command its row in CONSTRAINTS.md names. Every step runs even after an
# earlier one fails, so one run shows every failing check.
# The plants (one planted violation per check) run weekly and on request, not on every push.
name: ci

on:
  push:
    branches: [main]
  pull_request:
  schedule:
    - cron: "41 12 * * 1"   # Mondays 12:41 UTC
  workflow_dispatch:

permissions:
  contents: read

concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true

jobs:
  {CHECK_JOB}:
    runs-on: ubuntu-latest
    timeout-minutes: 20
{_postgres(p)}    steps:
{_setup(p)}{steps}
  plants:
    if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'
    runs-on: ubuntu-latest
    timeout-minutes: 30
{_postgres(p)}    steps:
{_setup(p)}{plants}"""


def mirror_workflow() -> str:
    """`.github/workflows/ledger-issues.yml`: the ledger's items into GitHub issues, one way, when switched on."""
    return f"""# Mirrors the ledger (the roadmap, the plan in flight, the record of what shipped) into GitHub issues, one
# way: the repository is the only writer, and nothing is read back from an issue into the ledger.
# It does nothing unless the repository variable {MIRROR_SWITCH} is "true" (set it in {MANIFEST} and
# apply), and nothing when {EMITTER}, which prints the ledger as items, is absent.
# It runs with the token GitHub gives the workflow. GitHub starts no workflow from that token's events, so the
# issues this job writes can never set it, or any other workflow, running.
name: ledger-issues

on:
  push:
    branches: [main]
    paths:
      - "docs/**"
      - "scripts/serial-build/**"
      - "tools/toolkit/issue_mirror.py"
      - ".github/workflows/ledger-issues.yml"
  workflow_dispatch:

permissions:
  contents: read
  issues: write

concurrency:
  group: ledger-issues
  cancel-in-progress: false

jobs:
  mirror:
    if: vars.{MIRROR_SWITCH} == 'true'
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0   # a link in an issue points at the last commit that changed its file
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Mirror
        env:
          GH_TOKEN: ${{{{ github.token }}}}
        run: |
          if [ ! -f {EMITTER} ]; then
            echo "no {EMITTER} in this repository; nothing to mirror"
            exit 0
          fi
          sh {EMITTER} > "$RUNNER_TEMP/items.jsonl"
          python3 tools/toolkit/issue_mirror.py "$RUNNER_TEMP/items.jsonl"
"""


def _labels(p: Project) -> list[tuple[str, str, str]]:
    out = [(QUEUE_LABEL, "d93f0b", "Arrived from outside and not yet sorted: a report, a request, an alert")]
    out += [(f"source:{s}", "c5def5", f"Reported by {s}") for s in p.sources]
    out += AUDIT_LABELS
    if p.addons["serial_build"]:
        out += MIRROR_LABELS
    return out


def manifest(p: Project) -> str:
    """`.github/provision.toml`: what the repository is expected to hold on GitHub, in one place."""
    labels = "".join(
        f"\n[[label]]\nname = {_s(name)}\ncolor = {_s(color)}\ndescription = {_s(text)}\n"
        for name, color, text in _labels(p)
    )
    environments = "".join(f"\n[[environment]]\nname = {_s(name)}\n" for name in p.environments)
    switches = ["HARNESS_ISSUES", "HARNESS_MODEL"] + ([MIRROR_SWITCH] if p.addons["serial_build"] else [])
    variables = "".join(f'{name} = "false"\n' for name in switches)
    return f"""# What this repository is expected to hold on GitHub. GitHub is changed from this file, never the other
# way round: to change a label, a rule, an environment or a switch, change it here and apply.
#
#   uv run python tools/toolkit/github_provision.py            apply: changes only what differs
#   uv run python tools/toolkit/github_provision.py --check    report what differs; writes nothing
#
# It needs `gh` signed in as someone who administers the repository. A piece it cannot read or change is
# reported and the rest still applies.
{labels}
# The rule on the default branch. Every change arrives as a pull request whose `{CHECK_JOB}` job passed. No
# approving review is required: an author cannot approve their own pull request, so a required approval would
# lock out a repository one person works in. Raise required_approvals when a second person joins.
[[ruleset]]
name = "default-branch"
branch = "~DEFAULT_BRANCH"
require_pull_request = true
required_approvals = 0
required_checks = [{_s(CHECK_JOB)}]
block_force_push = true
block_deletion = true
{environments}
# Repository variables that switch workflows on. "true" turns one on.
#   HARNESS_ISSUES   the weekly audit files its findings as issues
#   HARNESS_MODEL    the weekly audit also runs its auditor agent, which calls a model on a schedule
#   {MIRROR_SWITCH}    the ledger is mirrored into issues on every push to the default branch
[variables]
{variables}
# Settings GitHub offers no API for. The script prints them; a person sets them once.
[[manual]]
setting = "Auto-close issues with merged linked pull requests"
value = "off"
where = "Settings > General > Issues"
why = {_s(AUTO_CLOSE_WHY)}
"""


def codeowners(p: Project) -> str:
    """`.github/CODEOWNERS`: the files where two streams of work collide, and the checks' own configuration."""
    owner = f"@{p.people[0].github}"
    paths = [
        "/project-spec.toml",
        "/contracts.toml",
        "/CONSTRAINTS.md",
        "/ruff.toml",
        "/harness.toml",
        "/.github/",
        "/.claude/",
        "/tools/",
        f"/src/{p.package}/kernel/",
        f"/src/{p.package}/catalog/",
        f"/src/{p.package}/boot.py",
    ] + (["/migrations/"] if p.database != "none" else [])
    width = max(len(path) for path in paths)
    rows = "\n".join(f"{path.ljust(width)}  {owner}" for path in paths)
    return f"""# The files every stream of work shares, and the configuration of the checks. GitHub asks the owner below
# to review a pull request that touches one. Nouns are not listed: a noun's package belongs to whoever is
# building it, and the import contracts keep nouns apart.
{rows}
"""


def files(p: Project) -> dict[str, str]:
    """Every GitHub-facing file, by path."""
    out = {".github/workflows/ci.yml": ci_workflow(p), MANIFEST: manifest(p)}
    if p.people:
        out[".github/CODEOWNERS"] = codeowners(p)
    if p.addons["serial_build"]:
        out[".github/workflows/ledger-issues.yml"] = mirror_workflow()
    return out
