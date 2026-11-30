"""What the repository holds on GitHub: the CI workflow, the provisioning manifest, code owners, the issue mirror.

Files only. Nothing here talks to GitHub: `tools/toolkit/github_provision.py` applies the manifest with `gh` on a
machine where it is signed in, and the workflows run with the token GitHub gives them.
"""

from __future__ import annotations

import commands
import pm
from intake import Project

CHECK_JOB = "check"  # the one status the rule on the default branch requires; steps change, the name does not
TEST_DATABASE_ENV = "TEST_DATABASE_URL"
POSTGRES_IMAGE = "postgres:17"
MANIFEST, EMITTER, MIRROR_SWITCH = pm.MANIFEST, pm.EMITTER, pm.MIRROR_SWITCH  # named here for the documents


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


def manifest(p: Project) -> str:
    """`.github/provision.toml`: what the repository is expected to hold on GitHub, in one place."""
    mirror = p.addons["serial_build"]
    switches = ["HARNESS_ISSUES", "HARNESS_MODEL"] + ([MIRROR_SWITCH] if mirror else [])
    data = {
        "label": pm.labels(p.sources, audit=True, mirror=mirror),
        "ruleset": [pm.branch_rule(CHECK_JOB)],
        "environment": [{"name": name} for name in p.environments],
        "variables": dict.fromkeys(switches, "false"),
        "manual": [pm.AUTO_CLOSE],
    }
    return pm.render_manifest(data, python="uv run python")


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
    out = {".github/workflows/ci.yml": ci_workflow(p), MANIFEST: manifest(p)} | pm.issue_forms()
    out[pm.RELEASE_WORKFLOW] = pm.release_workflow()
    if p.people:
        out[".github/CODEOWNERS"] = codeowners(p)
    if p.addons["serial_build"]:
        out[pm.MIRROR_WORKFLOW] = pm.mirror_workflow()
    return out
