"""Run the ledger mirror for every project in the repository, and end green whatever a target did.

A project is a folder holding .claude/serial-build.json and the script that prints its ledger as items
(scripts/serial-build/gate-items.sh). For each one this prints the items and hands them to the two mirrors
that sit beside this file: issue_mirror.py (GitHub issues) and plane_mirror.py (Plane, when it is configured).

The mirror is a view of the work, so nothing that goes wrong in it may hold up the product: a workflow that
ends red stops any deploy that waits on the commit's checks. This script therefore exits 0 when a ledger
cannot be printed, when a ledger prints no items, when a mirror refuses to write because too many items left
at once, and when GitHub or Plane refuses a write. Each of those is printed as a warning on the run, and one
issue labelled "mirror-attention" says what went wrong and in which run. The first run with nothing wrong
closes that issue. One target failing does not stop the other, with one exception: when the GitHub mirror
refuses the items themselves (its exit 3), Plane is not given them either.

Usage: python mirror_run.py [--dry-run]

A dry run passes --dry-run to both mirrors and leaves the attention issue alone. Standard library only; it
needs git and gh.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = ".claude/serial-build.json"
EMITTER = "scripts/serial-build/gate-items.sh"
TARGETS = (("GitHub issues", "issue_mirror.py"), ("Plane", "plane_mirror.py"))
BAD_ITEMS = 3  # issue_mirror.py's exit when too many items left the list at once: no target should be written
ATTENTION = "mirror-attention"
ATTENTION_COLOUR = "d93f0b"
ATTENTION_ABOUT = "The ledger mirror could not finish; closed by its next clean run"
TITLE = "The ledger mirror needs attention"
SAID_LIMIT = 600
PREAMBLE = (
    "The job that copies this repository's ledger into GitHub issues, and into Plane when that is "
    "configured, could not finish. Nothing is lost: the ledger in the repository is the source, and every "
    "run tries again. No deploy is held: the job ends green whatever a target does."
)


def run(*cmd: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    """One command with its output captured; a command that cannot be started counts as failed."""
    try:
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=False)
    except OSError as error:
        return subprocess.CompletedProcess(cmd, 127, "", repr(error))


def said(done: subprocess.CompletedProcess[str]) -> str:
    """Why a command failed, in a line: what it marked as refused, or else the last thing it printed."""
    lines = [line.strip() for line in done.stderr.splitlines() if line.strip()]
    refused = [line.removeprefix("refused: ") for line in lines if line.startswith("refused: ")]
    return ("; ".join(refused) or (lines[-1] if lines else f"exit {done.returncode}"))[:SAID_LIMIT]


def warn(text: str) -> None:
    """Print a warning the way GitHub Actions shows on the run's page; elsewhere it is a plain line."""
    escaped = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::warning title=Ledger mirror::{escaped}")


def projects() -> list[str]:
    """Every folder holding a serial-build config that git tracks; "." is the repository root."""
    listed = run("git", "ls-files", CONFIG, f"*/{CONFIG}").stdout.splitlines()
    return sorted(Path(path).parent.parent.as_posix() for path in listed if path)


def mirror_project(folder: str, work: Path, flags: list[str]) -> list[str]:
    """Print one project's ledger and hand it to each mirror; return what went wrong, a line each."""
    name = "the repository root" if folder == "." else folder
    if not Path(folder, EMITTER).is_file():
        print(f"no {folder}/{EMITTER}; {name} is not mirrored")
        return []
    printed = run("sh", f"{folder}/{EMITTER}", folder)
    sys.stderr.write(printed.stderr)
    if printed.returncode:
        return [f"{name}: its ledger could not be printed, so nothing was written ({said(printed)})"]
    if not printed.stdout.strip():
        return [f"{name}: its ledger printed no items, so nothing was written"]
    items = work / f"{len(list(work.iterdir()))}.jsonl"
    items.write_text(printed.stdout)
    troubles = []
    for target, script in TARGETS:
        project = "" if folder == "." else folder
        done = run(sys.executable, str(HERE / script), str(items), "--project", project, *flags)
        print(f"{target}, {name}: {done.stdout.strip() or 'nothing reported'}")
        sys.stderr.write(done.stderr)
        for line in done.stderr.splitlines():
            if line.startswith("warning: "):
                warn(f"{target}, {name}: {line.removeprefix('warning: ')}")
        if done.returncode:
            troubles.append(f"{target}, {name}: {said(done)}")
        if done.returncode == BAD_ITEMS:
            break
    return troubles


def attention(troubles: list[str], run_url: str) -> str:
    """The attention issue's text: what the job is, what went wrong, and the run that saw it."""
    rows = "".join(f"- {line}\n" for line in troubles)
    where = run_url or "a run outside GitHub Actions"
    return f"{PREAMBLE}\n\n{rows}\nSeen in {where}. The first run with nothing wrong closes this issue.\n"


def report(troubles: list[str], run_url: str) -> str:
    """Open, update or close the one attention issue; return why that could not be done, or ""."""
    listing = ("issue", "list", "--label", ATTENTION, "--state", "open", "--json", "number,body")
    listed = run("gh", *listing, "--limit", "10")
    if listed.returncode:
        return said(listed)
    open_now = json.loads(listed.stdout or "[]")
    if not troubles:
        note = f"Closed: the mirror ran with nothing wrong in {run_url or 'a later run'}."
        closed = [
            run("gh", "issue", "close", str(row["number"]), "--reason", "completed", "--comment", note)
            for row in open_now
        ]
        return next((said(done) for done in closed if done.returncode), "")
    body = attention(troubles, run_url)
    if open_now:
        if all(f"- {line}\n" in open_now[0]["body"] for line in troubles):
            return ""  # the open issue already says exactly this
        done = run("gh", "issue", "edit", str(open_now[0]["number"]), "--body-file", "-", stdin=body)
    else:
        label = ("--color", ATTENTION_COLOUR, "--description", ATTENTION_ABOUT)
        run("gh", "label", "create", ATTENTION, *label)  # it fails when the label is there, which is fine
        done = run(
            "gh", "issue", "create", "--title", TITLE, "--label", ATTENTION, "--body-file", "-", stdin=body
        )
    return said(done) if done.returncode else ""


def main(argv: list[str] | None = None) -> int:
    """Mirror every project's ledger, report what went wrong as warnings and one issue, and exit 0."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="print each write instead of making it")
    args = ap.parse_args(argv)
    troubles: list[str] = []
    with tempfile.TemporaryDirectory() as work:
        for folder in projects():
            troubles += mirror_project(folder, Path(work), ["--dry-run"] if args.dry_run else [])
    for line in troubles:
        warn(line)
    if args.dry_run:
        print("dry run: the attention issue is left alone")
        return 0
    server, repo = (
        os.environ.get("GITHUB_SERVER_URL", "https://github.com"),
        os.environ.get("GITHUB_REPOSITORY"),
    )
    run_id = os.environ.get("GITHUB_RUN_ID")
    failed = report(troubles, f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else "")
    if failed:
        warn(f"the attention issue could not be written: {failed}")
    print(f"went wrong: {len(troubles)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
