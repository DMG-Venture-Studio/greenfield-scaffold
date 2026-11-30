"""The project-management pieces any repository can carry, whether or not it was scaffolded here.

They are the provisioning manifest, the workflow that mirrors a ledger into GitHub issues, and the forms that
put a person's report in the queue.

Nothing here knows about a scaffolded project's architecture, so `adopt.py` can install the same pieces into a
repository that already exists. Files only: nothing here talks to GitHub.
"""

from __future__ import annotations

import json

MANIFEST = ".github/provision.toml"
MIRROR_WORKFLOW = ".github/workflows/ledger-issues.yml"
RELEASE_WORKFLOW = ".github/workflows/release.yml"
EMITTER = "scripts/serial-build/gate-items.sh"  # serial-build copies it into each project folder
RELEASE_CHECK = "scripts/serial-build/release-check.sh"
MIRROR_SWITCH = "LEDGER_ISSUES"
QUEUE_LABEL = "needs-triage"

QUEUE_LABELS = (
    (QUEUE_LABEL, "d93f0b", "Arrived from outside and not yet sorted: a report, a request, an alert"),
    ("severity:1-crash", "b60205", "A crashed deploy or a failing health check"),
    ("severity:2-error", "d93f0b", "A new error-level report"),
    ("severity:3-report", "fbca04", "Everything else; waits for a person to sort it"),
)
AUDIT_LABELS = (
    ("harness", "5319e7", "A finding of the weekly audit of what the coding agent loads"),
    ("harness-audit", "0e8a16", "The weekly audit's rollup issue; its comments are the review log"),
)
# The labels tools/toolkit/issue_mirror.py puts on the issues it owns; tests/toolkit holds the two lists equal.
# It adds a project:<folder> label itself when a repository holds several projects.
MIRROR_LABELS = (
    ("ledger", "0052cc", "Mirrored from the repository's ledger; edits here are overwritten"),
    ("kind:stage", "bfd4f2", "A stage: the parent of its gates"),
    ("kind:gate", "bfd4f2", "A gate: one slice the owner runs and accepts"),
    ("kind:question", "bfd4f2", "An open question; closed when it is answered"),
    ("state:planned", "ededed", "Named in the roadmap, not yet written out"),
    ("state:ready", "fbca04", "Written out and ready to build"),
    ("state:active", "0e8a16", "Being built now"),
    ("state:shipped", "6f42c1", "Accepted and recorded as done"),
    ("state:open", "ededed", "A question not yet answered"),
)
SWITCHES = {
    "HARNESS_ISSUES": "the weekly audit files its findings as issues",
    "HARNESS_MODEL": "the weekly audit also runs its auditor agent, which calls a model on a schedule",
    MIRROR_SWITCH: "the ledger is mirrored into issues on every push to the default branch",
}
AUTO_CLOSE = {
    "setting": "Auto-close issues with merged linked pull requests",
    "value": "off",
    "where": "Settings > General > Issues",
    "why": (
        "Work is accepted on staging after its pull request merges. Left on, GitHub closes the linked issue at "
        "merge, before anyone has accepted it."
    ),
}


def labels(sources: tuple[str, ...] | list[str], *, audit: bool, mirror: bool) -> list[dict[str, str]]:
    """The label tables of a manifest: the queue, one per sender of reports, then the audit's and the mirror's."""
    rows = list(QUEUE_LABELS) + [(f"source:{s}", "c5def5", f"Reported by {s}") for s in sources]
    rows += (AUDIT_LABELS if audit else ()) + (MIRROR_LABELS if mirror else ())
    return [{"name": name, "color": color, "description": text} for name, color, text in rows]


def branch_rule(check: str) -> dict[str, object]:
    """The rule on the default branch: a pull request whose named check passed, and no approving review."""
    return {
        "name": "default-branch",
        "branch": "~DEFAULT_BRANCH",
        "require_pull_request": True,
        "required_approvals": 0,
        "required_checks": [check],
        "block_force_push": True,
        "block_deletion": True,
    }


def merge(existing: dict, wanted: dict) -> dict:
    """A manifest holding everything wanted and everything already there; what is already there wins."""
    out = dict(existing)
    for key, name in (("label", "name"), ("ruleset", "name"), ("environment", "name"), ("manual", "setting")):
        have = {row[name] for row in existing.get(key, [])}
        rows = list(existing.get(key, [])) + [row for row in wanted.get(key, []) if row[name] not in have]
        if rows:
            out[key] = rows
    variables = wanted.get("variables", {}) | existing.get("variables", {})
    if variables:
        out["variables"] = variables
    return out


def _value(value: object) -> str:
    return json.dumps(value)  # a TOML string, boolean, integer or list of strings is written as JSON writes it


def _tables(name: str, rows: list[dict]) -> str:
    return "".join(
        f"\n[[{name}]]\n" + "".join(f"{key} = {_value(value)}\n" for key, value in row.items()) for row in rows
    )


def render_manifest(data: dict, *, python: str) -> str:
    """`.github/provision.toml` as text. `python` is how this repository runs a script, such as `uv run python`."""
    variables = data.get("variables", {})
    width = max((len(name) for name in variables), default=0)
    notes = "".join(f"#   {name.ljust(width)}   {SWITCHES[name]}\n" for name in variables if name in SWITCHES)
    out = f"""# What this repository is expected to hold on GitHub. GitHub is changed from this file, never the other
# way round: to change a label, a rule, an environment or a switch, change it here and apply.
#
#   {python} tools/toolkit/github_provision.py            apply: changes only what differs
#   {python} tools/toolkit/github_provision.py --check    report what differs; writes nothing
#
# It needs `gh` signed in as someone who administers the repository. A piece it cannot read or change is
# reported and the rest still applies.
{_tables("label", data.get("label", []))}"""
    if data.get("ruleset"):
        out += f"""
# The rules on branches. Every change to the default branch arrives as a pull request whose named check passed.
# No approving review is required: an author cannot approve their own pull request, so a required approval
# would lock out a repository one person works in. Raise required_approvals when a second person joins.
{_tables("ruleset", data["ruleset"]).lstrip(chr(10))}"""
    out += _tables("environment", data.get("environment", []))
    if variables:
        out += f"""
# Repository variables that switch workflows on. "true" turns one on.
{notes}[variables]
{"".join(f"{name} = {_value(value)}{chr(10)}" for name, value in variables.items())}"""
    if data.get("manual"):
        out += f"""
# Settings GitHub offers no API for. The script prints them; a person sets them once.
{_tables("manual", data["manual"]).lstrip(chr(10))}"""
    return out


def mirror_workflow() -> str:
    """`.github/workflows/ledger-issues.yml`: each project's ledger into GitHub issues, one way, when switched on."""
    return f"""# Mirrors the ledger (the roadmap, the plan in flight, the record of what shipped, the open questions) into
# GitHub issues, one way: the repository is the only writer, and nothing is read back from an issue into the ledger.
# A project is any folder holding .claude/serial-build.json; a repository may hold several, and each is mirrored
# under its own project:<folder> label. A project is skipped while {EMITTER}, which prints
# its ledger as items, is absent from its folder.
# It does nothing unless the repository variable {MIRROR_SWITCH} is "true" (set it in {MANIFEST} and apply).
# It runs with the token GitHub gives the workflow. GitHub starts no workflow from that token's events, so the
# issues this job writes can never set it, or any other workflow, running.
# Optional: with the variable PM_PROJECT (<owner>/<number>) and the secret PM_PROJECT_TOKEN, each issue's Status on
# that GitHub Project follows its item. The workflow's own token cannot reach a Project. The secret is a
# fine-grained token with read and write access to the organisation's Projects and read access to Issues on this
# repository; without the second, GitHub answers "resource not found" when an issue of a private repository is added.
# Optional: with the secret PLANE_API_KEY and the variables PLANE_WORKSPACE (the workspace's slug) and PLANE_PROJECT
# (the project's id), the same items are also mirrored into that Plane project. GitHub and Plane are never synced
# with each other; each is a projection of the ledger. With any of the three unset, Plane is not called.
# Run it by hand with "dry run" ticked to see every write it would make, to GitHub and to Plane, without making one.
name: ledger-issues

on:
  push:
    branches: [main]
    paths:
      - "docs/**"
      - "**/docs/**"
      - "**/scripts/serial-build/**"
      - "**/.claude/serial-build.json"
      - "tools/toolkit/issue_mirror.py"
      - "tools/toolkit/plane_mirror.py"
      - ".github/workflows/ledger-issues.yml"
  workflow_dispatch:
    inputs:
      dry_run:
        description: "Print every write instead of making it"
        type: boolean
        default: false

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
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0   # a link in an issue points at the last commit that changed its file
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Print each project's ledger as items
        run: |
          mkdir -p "$RUNNER_TEMP/ledger"
          count=0
          for config in $(git ls-files '.claude/serial-build.json' '*/.claude/serial-build.json'); do
            folder=$(dirname "$(dirname "$config")")
            if [ ! -f "$folder/{EMITTER}" ]; then
              echo "no $folder/{EMITTER}; $folder is not mirrored"
              continue
            fi
            count=$((count + 1))
            sh "$folder/{EMITTER}" "$folder" > "$RUNNER_TEMP/ledger/$count.jsonl"
            project="$folder"; [ "$folder" = . ] && project=""
            printf '%s' "$project" > "$RUNNER_TEMP/ledger/$count.project"
          done
          echo "projects with a ledger: $count"
      - name: GitHub issues
        env:
          GH_TOKEN: ${{{{ github.token }}}}
          PM_PROJECT: ${{{{ vars.PM_PROJECT }}}}
          PM_PROJECT_TOKEN: ${{{{ secrets.PM_PROJECT_TOKEN }}}}
          DRY: ${{{{ inputs.dry_run && '--dry-run' || '' }}}}
        run: |
          for items in "$RUNNER_TEMP"/ledger/*.jsonl; do
            [ -f "$items" ] || continue
            python3 tools/toolkit/issue_mirror.py "$items" --project "$(cat "${{items%.jsonl}}.project")" $DRY
          done
      - name: Plane, when it is configured
        env:
          PLANE_API_KEY: ${{{{ secrets.PLANE_API_KEY }}}}
          PLANE_WORKSPACE: ${{{{ vars.PLANE_WORKSPACE }}}}
          PLANE_PROJECT: ${{{{ vars.PLANE_PROJECT }}}}
          PLANE_BASE_URL: ${{{{ vars.PLANE_BASE_URL || 'https://api.plane.so' }}}}
          DRY: ${{{{ inputs.dry_run && '--dry-run' || '' }}}}
        run: |
          for items in "$RUNNER_TEMP"/ledger/*.jsonl; do
            [ -f "$items" ] || continue
            python3 tools/toolkit/plane_mirror.py "$items" --project "$(cat "${{items%.jsonl}}.project")" $DRY
          done
"""


def release_workflow() -> str:
    """`.github/workflows/release.yml`: a pushed version tag becomes a GitHub release, if every project allows it."""
    return f"""# Publishes a GitHub release when a version tag (v*) is pushed. It never creates a tag: a person decides a
# release, and serial-build's release skill tags the commit on their yes. The release is not the tip of the
# default branch but the newest commit where every shipped gate is accepted and none is in flight.
# Each project folder holding .claude/serial-build.json is asked through its {RELEASE_CHECK}
# (serial-build copies it in): it exits 0 and prints the notes when the tagged commit is releasable, and
# anything else stops this job before a release exists. A project without the script is not asked.
name: release

on:
  push:
    tags: ["v*"]

permissions:
  contents: write

jobs:
  release:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0   # the check reads the history since the previous version tag
      - name: Ask each project whether the tagged commit is releasable
        run: |
          tag="$GITHUB_REF_NAME"
          previous=$(git describe --tags --abbrev=0 --match 'v*' "$tag^" 2>/dev/null || echo none)
          echo "release $tag, previous $previous"
          : > "$RUNNER_TEMP/notes.md"
          asked=0
          for config in $(git ls-files '.claude/serial-build.json' '*/.claude/serial-build.json'); do
            folder=$(dirname "$(dirname "$config")")
            if [ ! -f "$folder/{RELEASE_CHECK}" ]; then
              echo "no $folder/{RELEASE_CHECK}; $folder is not asked"
              continue
            fi
            sh "$folder/{RELEASE_CHECK}" "$previous" --at "$tag" "$folder" >> "$RUNNER_TEMP/notes.md"
            asked=$((asked + 1))
          done
          echo "projects asked: $asked"
      - name: Publish the release
        env:
          GH_TOKEN: ${{{{ github.token }}}}
        run: |
          if [ -s "$RUNNER_TEMP/notes.md" ]; then
            gh release create "$GITHUB_REF_NAME" --verify-tag --title "$GITHUB_REF_NAME" --notes-file "$RUNNER_TEMP/notes.md"
          else
            gh release create "$GITHUB_REF_NAME" --verify-tag --title "$GITHUB_REF_NAME" --generate-notes
          fi
"""


def _form(name: str, about: str, fields: list[tuple[str, str, str, bool]]) -> str:
    """One GitHub issue form: every field a text area, the issue labelled for the queue when it is filed."""
    body = "".join(
        f"  - type: textarea\n    id: {ident}\n    attributes:\n      label: {_value(label)}\n"
        f"      description: {_value(hint)}\n    validations:\n      required: {str(required).lower()}\n"
        for ident, label, hint, required in fields
    )
    return (
        f"# Filed issues land in the shared queue under the label {QUEUE_LABEL}; intake sorts them from there.\n"
        f"name: {_value(name)}\ndescription: {_value(about)}\nlabels: [{_value(QUEUE_LABEL)}]\nbody:\n{body}"
    )


def issue_forms() -> dict[str, str]:
    """The two forms a person files a report with, by path. Neither asks for a priority: intake decides that."""
    bug = [
        ("what-happened", "What happened", "What you saw, in your own words.", True),
        ("expected", "What you expected", "What should have happened instead.", True),
        ("where", "Where", "The address, command or screen.", True),
        ("steps", "Steps to reproduce", "What to do, in order, to see it again.", False),
        ("impact", "Who it affects and how badly", "One person or everyone; blocked or merely annoyed.", False),
        ("attached", "Anything attached", "Logs, a screenshot, an error message.", False),
    ]
    request = [
        ("want", "What you want to be able to do", "The thing itself, not how to build it.", True),
        ("today", "What you do today instead, and what that costs", "The workaround and its price.", True),
        ("who", "Who it is for", "The person or role that would use it.", False),
    ]
    return {
        ".github/ISSUE_TEMPLATE/bug.yml": _form("Bug", "Something is broken or behaves wrongly", bug),
        ".github/ISSUE_TEMPLATE/request.yml": _form("Request", "Something you want to be able to do", request),
    }
