"""Make a GitHub repository hold what its provisioning manifest lists, with the gh CLI.

The manifest (.github/provision.toml) lists labels, the rules on branches, deployment environments and the
repository variables that switch workflows on. Only what differs is changed, so a second run changes nothing.
GitHub is never read to decide anything about the repository's files: the manifest is the source and GitHub
the copy. Settings GitHub offers no API for are printed as steps for a person. Standard library only.

Usage: python github_provision.py [manifest] [--check]

--check prints each difference and writes nothing. Exit 0: nothing differs, or everything was applied. Exit 1:
--check found a difference. Exit 2: a piece could not be read or changed; the rest was still done.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO = "repos/{owner}/{repo}"  # gh fills both in from the checkout
PAGE = "1000"
PULL_REQUEST_DEFAULTS = {
    "dismiss_stale_reviews_on_push": False,
    "require_code_owner_review": False,
    "require_last_push_approval": False,
    "required_review_thread_resolution": False,
}


class Unreachable(Exception):
    """A gh call failed; the message is what gh said."""


@dataclass(frozen=True)
class Change:
    """One difference between the manifest and GitHub, and the gh call that removes it."""

    what: str
    args: tuple[str, ...]
    stdin: str = ""


def gh(*args: str, stdin: str = "") -> str:
    """The stdout of a gh command; Unreachable when gh is missing or the command fails."""
    try:
        done = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True, check=False)
    except OSError as error:
        raise Unreachable(f"gh could not be run: {error}") from error
    if done.returncode:
        raise Unreachable(f"gh {' '.join(args[:3])}: {done.stderr.strip() or 'failed'}")
    return done.stdout


def label_changes(wanted: list[dict]) -> list[Change]:
    """A change for each label that is missing, or whose colour or description differs."""
    live = {
        x["name"]: x
        for x in json.loads(gh("label", "list", "--limit", PAGE, "--json", "name,color,description"))
    }
    changes = []
    for label in wanted:
        name, color, text = label["name"], label["color"].lower(), label.get("description", "")
        have = live.get(name)
        details = ("--color", color, "--description", text)
        if have is None:
            changes.append(Change(f"label {name}: missing", ("label", "create", name, *details)))
        elif (have["color"].lower(), have.get("description") or "") != (color, text):
            changes.append(
                Change(f"label {name}: colour or description differs", ("label", "edit", name, *details))
            )
    return changes


def ruleset_payload(rule: dict) -> dict:
    """The body GitHub's rulesets API takes for one manifest rule."""
    rules: list[dict] = []
    if rule.get("block_deletion"):
        rules.append({"type": "deletion"})
    if rule.get("block_force_push"):
        rules.append({"type": "non_fast_forward"})
    if rule.get("require_pull_request"):
        approvals = {"required_approving_review_count": int(rule.get("required_approvals", 0))}
        rules.append({"type": "pull_request", "parameters": PULL_REQUEST_DEFAULTS | approvals})
    if rule.get("required_checks"):
        checks = [{"context": name} for name in rule["required_checks"]]
        parameters = {"required_status_checks": checks, "strict_required_status_checks_policy": False}
        rules.append({"type": "required_status_checks", "parameters": parameters})
    return {
        "name": rule["name"],
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": [rule["branch"]], "exclude": []}},
        "rules": rules,
    }


def ruleset_view(ruleset: dict) -> dict:
    """The parts of a ruleset the manifest decides, in one comparable shape."""
    by_type = {rule["type"]: rule.get("parameters") or {} for rule in ruleset.get("rules", [])}
    checks = by_type.get("required_status_checks", {}).get("required_status_checks", [])
    return {
        "enforcement": ruleset.get("enforcement"),
        "include": sorted(ruleset.get("conditions", {}).get("ref_name", {}).get("include", [])),
        "rules": sorted(by_type),
        "approvals": by_type.get("pull_request", {}).get("required_approving_review_count"),
        "checks": sorted(check["context"] for check in checks),
    }


def ruleset_changes(wanted: list[dict]) -> list[Change]:
    """A change for each branch rule that is missing or differs in a part the manifest decides."""
    # Only this repository's own rules: one inherited from the organisation cannot be changed from here.
    live = {x["name"]: x["id"] for x in json.loads(gh("api", f"{REPO}/rulesets?includes_parents=false"))}
    changes = []
    for rule in wanted:
        payload = ruleset_payload(rule)
        body = json.dumps(payload)
        number = live.get(rule["name"])
        if number is None:
            create = ("api", "-X", "POST", f"{REPO}/rulesets", "--input", "-")
            changes.append(Change(f"branch rule {rule['name']}: missing", create, body))
            continue
        current = json.loads(gh("api", f"{REPO}/rulesets/{number}"))
        if ruleset_view(current) != ruleset_view(payload):
            update = ("api", "-X", "PUT", f"{REPO}/rulesets/{number}", "--input", "-")
            changes.append(Change(f"branch rule {rule['name']}: differs", update, body))
    return changes


def environment_changes(wanted: list[dict]) -> list[Change]:
    """A change for each deployment environment the repository lacks."""
    live = {x["name"] for x in json.loads(gh("api", f"{REPO}/environments")).get("environments", [])}
    return [
        Change(
            f"environment {env['name']}: missing", ("api", "-X", "PUT", f"{REPO}/environments/{env['name']}")
        )
        for env in wanted
        if env["name"] not in live
    ]


def variable_changes(wanted: dict) -> list[Change]:
    """A change for each repository variable that is unset or holds another value."""
    live = {x["name"]: x["value"] for x in json.loads(gh("variable", "list", "--json", "name,value"))}
    return [
        Change(
            f"variable {name}: {'unset' if name not in live else repr(live[name])}, wanted {value!r}",
            ("variable", "set", name, "--body", str(value)),
        )
        for name, value in wanted.items()
        if live.get(name) != str(value)
    ]


def differences(manifest: dict) -> tuple[list[Change], list[str]]:
    """Every change the manifest calls for, and each piece of it GitHub would not let us read."""
    changes: list[Change] = []
    unread: list[str] = []
    sections = (
        ("labels", label_changes, manifest.get("label", [])),
        ("branch rules", ruleset_changes, manifest.get("ruleset", [])),
        ("environments", environment_changes, manifest.get("environment", [])),
        ("variables", variable_changes, manifest.get("variables", {})),
    )
    for name, find, wanted in sections:
        if not wanted:
            continue
        try:
            changes += find(wanted)
        except Unreachable as error:
            unread.append(f"{name} could not be read: {error}")
    return changes, unread


def apply(changes: list[Change]) -> list[str]:
    """Make each change; return the ones GitHub refused, with what it said."""
    refused = []
    for change in changes:
        try:
            gh(*change.args, stdin=change.stdin)
        except Unreachable as error:
            refused.append(f"{change.what}: not changed: {error}")
        else:
            print(f"changed  {change.what}")
    return refused


def manual_steps(manifest: dict) -> list[str]:
    """The settings a person has to set, one line each."""
    return [
        f"by hand  {step['setting']}: {step['value']}, at {step['where']}. {step.get('why', '')}".rstrip()
        for step in manifest.get("manual", [])
    ]


def main(argv: list[str] | None = None) -> int:
    """Apply the manifest, or with --check report what differs."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("manifest", type=Path, nargs="?", default=Path(".github/provision.toml"))
    ap.add_argument("--check", action="store_true", help="report differences; write nothing")
    args = ap.parse_args(argv)
    manifest = tomllib.loads(args.manifest.read_text())
    changes, problems = differences(manifest)
    if args.check:
        for change in changes:
            print(f"differs  {change.what}")
    else:
        problems += apply(changes)
    for line in manual_steps(manifest):
        print(line)
    for problem in problems:
        print(f"problem  {problem}", file=sys.stderr)
    print(json.dumps({"differences": len(changes), "problems": len(problems), "checked_only": args.check}))
    if problems:
        return 2
    return 1 if args.check and changes else 0


if __name__ == "__main__":
    sys.exit(main())
