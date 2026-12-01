"""Give a repository that already exists the project-management pieces a scaffolded one starts with.

    python3 adopt.py --dest ~/Dev/some-repo [--check] [--source sentry]... [--require-check JOB] [--mirror-on]

It writes the two mirrors, the script that runs them and the script that applies the manifest (tools/toolkit/),
the mirror's workflow, two issue forms, and .github/provision.toml. A manifest that is already there keeps
everything it holds; only what is missing is added. Nothing else in the repository is touched, and it never
talks to GitHub: applying the manifest is tools/toolkit/github_provision.py's job, on a machine where gh is
signed in.

--check writes nothing. --require-check adds the rule that the default branch takes only pull requests whose
named CI job passed; without it no branch rule is added. --mirror-on sets the mirror's switch to "true" when
the manifest does not hold it yet. Running it again changes nothing that already matches.

Exit codes: 0 done, or nothing to do; 1 --check found a file that would change; 2 bad arguments.
"""

from __future__ import annotations

import sys

if sys.version_info < (3, 12):  # noqa: UP036  # before the imports that need 3.12, so the message is readable
    sys.stderr.write("adopt: needs Python 3.12 or later; run it with `uv run --python 3.12 python ...`\n")
    raise SystemExit(2)

import argparse
import json
import os
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import pm  # noqa: E402

TOOLKIT = HERE / "toolkit"
PIECES = ("issue_mirror.py", "plane_mirror.py", "plane_firewall.py", "mirror_run.py", "github_provision.py")
SKIPPED = {".git", "node_modules", ".venv", "worktrees", "__pycache__"}
FORERUNNER = "tools/pm/pm_mirror.py"


def projects(dest: Path) -> list[str]:
    """Every folder holding a serial-build config, from the repository root; "." is the root itself."""
    found = []
    for folder, subfolders, _ in os.walk(dest):
        subfolders[:] = [name for name in subfolders if name not in SKIPPED]
        if (Path(folder) / ".claude" / "serial-build.json").is_file():
            found.append(Path(folder).relative_to(dest).as_posix())
    return sorted(found)


def manifest(dest: Path, sources: list[str], check: str, *, mirror_on: bool, python: str) -> str:
    """The manifest this repository should hold: what it holds now, plus whatever of ours is missing."""
    path = dest / pm.MANIFEST
    existing = tomllib.loads(path.read_text()) if path.is_file() else {}
    wanted: dict[str, object] = {
        "label": pm.labels(sources, audit=False, mirror=True),
        "variables": {pm.MIRROR_SWITCH: "true" if mirror_on else "false"},
        "manual": [pm.AUTO_CLOSE],
    }
    if check:
        wanted["ruleset"] = [pm.branch_rule(check)]
    merged = pm.merge(existing, wanted)
    if existing and merged == existing:
        return path.read_text()  # nothing of ours is missing, so the file stays as its owner wrote it
    return pm.render_manifest(merged, python=python)


def wanted_files(dest: Path, args: argparse.Namespace) -> dict[str, str]:
    """Every file this repository should hold, by path from its root."""
    out = {f"tools/toolkit/{name}": (TOOLKIT / name).read_text() for name in PIECES}
    out[pm.MIRROR_WORKFLOW] = pm.mirror_workflow()
    out[pm.RELEASE_WORKFLOW] = pm.release_workflow()
    out |= pm.issue_forms()
    out[pm.MANIFEST] = manifest(dest, args.source, args.require_check, mirror_on=args.mirror_on, python=args.python)
    return out


def notes(dest: Path) -> list[str]:
    """What a person still has to do, or should know, that this script cannot do from files alone."""
    out = []
    found = projects(dest)
    if not found:
        out.append("no folder holds .claude/serial-build.json, so there is no ledger to mirror yet")
    for folder in found:
        if not (dest / folder / pm.EMITTER).is_file():
            where = "the repository root" if folder == "." else folder
            out.append(
                f"{where} has no {pm.EMITTER}; copy it in with serial-build's `gate-items.sh --install {folder}`"
            )
    if (dest / FORERUNNER).is_file():
        out.append(
            f"{FORERUNNER} is an older mirror; the new one takes over its issues through their old marker, "
            "so remove it and its workflow in the same change, and never run both"
        )
    return out


def main(argv: list[str]) -> int:
    """Install or update the pieces, or with --check report what would change."""
    parser = argparse.ArgumentParser(
        description="Install the PM mirror, its workflow, forms and manifest into a repository."
    )
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--check", action="store_true", help="report what would change; write nothing")
    parser.add_argument("--source", action="append", default=[], help="a sender of inbound reports, such as sentry")
    parser.add_argument("--require-check", default="", help="add a branch rule requiring this CI job to pass")
    parser.add_argument("--mirror-on", action="store_true", help="switch the mirror on when the manifest has no switch")
    parser.add_argument("--python", default="python3", help="how this repository runs a Python script")
    args = parser.parse_args(argv)
    dest = args.dest.expanduser().resolve()
    if not (dest / ".git").exists():
        sys.stderr.write(f"adopt: {dest} is not the root of a git repository\n")
        return 2
    changes = {}
    for path, text in wanted_files(dest, args).items():
        target = dest / path
        if not target.is_file():
            changes[path] = "new"
        elif target.read_text() != text:
            changes[path] = "differs"
        else:
            continue
        if not args.check:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
    report = {"dest": str(dest), "projects": projects(dest), "changes": changes, "checked_only": args.check}
    print(json.dumps(report | {"notes": notes(dest)}, indent=1))
    return 1 if args.check and changes else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
