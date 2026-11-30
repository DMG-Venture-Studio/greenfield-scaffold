"""Mirror a list of work items into GitHub issues with the gh CLI, one way: items in, issues out.

The items are JSON Lines, one object per line, in contract version 1: v, key, kind, title, state, parent,
depends_on, fields, links, body. Whatever keeps the project's ledger prints them; this script knows nothing of
the ledger's format. Each item becomes one issue, found again by a hidden comment in its body that holds a
hash of the item's key. Issues this script owns carry the label "ledger", and it lists and touches no others.

It sets an issue's title, body, open or closed, its kind and state labels, its parent and what blocks it. It
never touches an assignee, a milestone, a comment or any other label. It writes only what differs, so a second
run over the same items writes nothing. An item in the state "shipped" is closed as completed; an item that is
gone from the list is closed as not planned; an open item a person closed is reopened. Nothing is ever read
from an issue back into the repository. Standard library only.

Usage: python issue_mirror.py items.jsonl [--dry-run] [--max-new 50] [--max-close 10]

An empty items file means there is no ledger: nothing is listed and nothing is written.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

CONTRACT = 1
OWNED = "ledger"
SHIPPED = "shipped"
MANAGED_PREFIXES = ("kind:", "state:")
LABEL_COLOURS = {OWNED: "0052cc", "kind:": "bfd4f2", "state:": "ededed"}
MARK = re.compile(r"<!-- ledger-item v1 id=([0-9a-f]{12}) key=\S* -->")
LIMIT = 5000  # issues read in one listing; reaching it stops the run instead of mirroring from a partial view
BODY_LIMIT = 60000  # GitHub refuses an issue body over 65,536 characters
CUT = "\n\n(cut here: the full text is in the ledger)"
FOOTER = (
    "_Mirrored from this repository's ledger. An edit made here is overwritten on the next push to the "
    "default branch; to change this item, change the ledger. To ask for something new, open an issue "
    "labelled `needs-triage`._"
)
REOPENED = "Reopened: the repository's ledger still lists this item as open, and the ledger is the source."
RETIRED = "Closed: this item is no longer in the repository's ledger."
DONE = "Closed: the repository's ledger records this item as shipped."


@dataclass(frozen=True)
class Item:
    """One line of the items file."""

    key: str
    kind: str
    title: str
    state: str
    parent: str | None
    depends_on: tuple[str, ...]
    links: tuple[tuple[str, str], ...]
    body: str


@dataclass(frozen=True)
class Issue:
    """What GitHub holds for one mirrored issue."""

    number: int
    title: str = ""
    body: str = ""
    closed: bool = False
    labels: frozenset[str] = frozenset()
    parent: int | None = None
    blocked_by: frozenset[int] = frozenset()


@dataclass
class Outbox:
    """Every write to GitHub goes through here, so a dry run and the summary see each one."""

    dry: bool
    counts: dict[str, int] = field(default_factory=dict)

    def send(self, what: str, *args: str, stdin: str = "") -> str:
        """Run one writing gh command, or only print it in a dry run; count it under what."""
        self.counts[what] = self.counts.get(what, 0) + 1
        if self.dry:
            print("DRY", "gh", *args, file=sys.stderr)
            return ""
        return gh(*args, stdin=stdin)


def gh(*args: str, stdin: str = "") -> str:
    """The stdout of a gh command; the run stops with what gh said when it fails."""
    done = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True, check=False)
    if done.returncode:
        raise SystemExit(f"gh {' '.join(args[:3])} failed: {done.stderr.strip()}")
    return done.stdout


def marker_id(key: str) -> str:
    """The stable id an item's key hashes to; it, not the title, is what finds the issue again."""
    return hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()[:12]


def read_items(path: Path) -> list[Item]:
    """The items in the file; the run stops, having written nothing, on a line it does not understand."""
    items = []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            if raw["v"] != CONTRACT:
                raise SystemExit(
                    f"items line {number}: contract version {raw['v']!r}; this script reads {CONTRACT}"
                )
            items.append(
                Item(
                    key=raw["key"],
                    kind=raw["kind"],
                    title=raw["title"],
                    state=raw["state"],
                    parent=raw.get("parent"),
                    depends_on=tuple(raw.get("depends_on") or ()),
                    links=tuple((link["label"], link["path"]) for link in raw.get("links") or ()),
                    body=raw.get("body") or "",
                )
            )
        except (ValueError, KeyError, TypeError) as error:
            raise SystemExit(f"items line {number} is not a contract {CONTRACT} item: {error!r}") from error
    return items


def list_issues() -> dict[str, Issue]:
    """Every issue this script owns, open or closed, by the marker id in its body."""
    fields = "number,title,body,state,labels,parent,blockedBy"
    listing = ("issue", "list", "--label", OWNED, "--state", "all", "--limit", str(LIMIT), "--json", fields)
    rows = json.loads(gh(*listing) or "[]")
    if len(rows) >= LIMIT:
        raise SystemExit(
            f"{LIMIT} or more issues carry the label {OWNED!r}; refusing to mirror from a partial list"
        )
    found = {}
    for row in rows:
        mark = MARK.search(row.get("body") or "")
        if mark:
            found[mark.group(1)] = Issue(
                number=row["number"],
                title=row["title"],
                body=row.get("body") or "",
                closed=row["state"].upper() == "CLOSED",
                labels=frozenset(label["name"] for label in row.get("labels") or ()),
                parent=(row.get("parent") or {}).get("number"),
                blocked_by=frozenset(n["number"] for n in (row.get("blockedBy") or {}).get("nodes") or ()),
            )
    return found


def link_base() -> str:
    """The web address of this repository, from the workflow's environment or from gh."""
    repo = os.environ.get("GITHUB_REPOSITORY") or gh(
        "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"
    )
    return f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo.strip()}"


def last_commit(path: str) -> str:
    """The last commit that changed a path, so a link changes only when its file does; HEAD when unknown."""
    done = subprocess.run(
        ["git", "log", "-1", "--format=%H", "--", path], capture_output=True, text=True, check=False
    )
    return done.stdout.strip() or "HEAD"


def render_body(item: Item, base: str) -> str:
    """The issue body: the item's own text, its links as permalinks, where it came from, and the marker."""
    parts = [item.body if len(item.body) <= BODY_LIMIT else item.body[:BODY_LIMIT] + CUT]
    if item.links:
        rows = [f"- [{label}]({base}/blob/{last_commit(path)}/{quote(path)})" for label, path in item.links]
        parts.append("\n".join(["**Links**", *rows]))
    mark = f"<!-- ledger-item v1 id={marker_id(item.key)} key={quote(item.key, safe='')} -->"
    return "\n\n".join([*parts, f"---\n{FOOTER}\n{mark}"])


def labels_for(item: Item) -> set[str]:
    """The labels this script keeps on an item's issue."""
    return {OWNED, f"kind:{item.kind}", f"state:{item.state}"}


def ensure_labels(items: list[Item], out: Outbox) -> None:
    """Create each label the items need that the repository lacks."""
    existing = {
        x["name"] for x in json.loads(gh("label", "list", "--limit", "1000", "--json", "name") or "[]")
    }
    for name in sorted(set().union(*(labels_for(item) for item in items)) - existing):
        colour = next(c for prefix, c in LABEL_COLOURS.items() if name.startswith(prefix))
        out.send("labels created", "label", "create", name, "--color", colour)


def create(item: Item, body: str, out: Outbox) -> Issue | None:
    """Open the issue for an item that has none; None in a dry run, where no number comes back."""
    labels = [arg for label in sorted(labels_for(item)) for arg in ("--label", label)]
    url = out.send(
        "created", "issue", "create", "--title", item.title, "--body-file", "-", *labels, stdin=body
    )
    if not url.strip():
        return None
    return Issue(
        number=int(url.strip().rsplit("/", 1)[1]),
        title=item.title,
        body=body,
        labels=frozenset(labels_for(item)),
    )


def relation_edits(item: Item, issue: Issue, numbers: dict[str, int]) -> list[str]:
    """The gh flags that give an item its parent and what blocks it.

    A shipped item gains the parent its item names, and nothing of it is removed: no parent on a shipped
    item means the ledger no longer knows it, not that it has none, and its blockers are history.
    """
    edits = []
    ours = set(numbers.values())
    parent = numbers.get(marker_id(item.parent)) if item.parent else None
    if parent is not None and parent != issue.parent:
        edits += ["--parent", str(parent)]
    if item.state == SHIPPED:
        return edits
    if item.parent is None and issue.parent in ours:
        edits += ["--remove-parent"]
    wanted = {numbers[marker_id(key)] for key in item.depends_on if marker_id(key) in numbers}
    if wanted - issue.blocked_by:
        edits += ["--add-blocked-by", ",".join(str(n) for n in sorted(wanted - issue.blocked_by))]
    if (issue.blocked_by & ours) - wanted:
        edits += ["--remove-blocked-by", ",".join(str(n) for n in sorted((issue.blocked_by & ours) - wanted))]
    return edits


def content_edits(item: Item, issue: Issue, body: str) -> tuple[list[str], str]:
    """The gh flags that bring the title, body and managed labels in line, and the body to send with them."""
    edits = []
    if issue.title != item.title:
        edits += ["--title", item.title]
    send_body = issue.body.replace("\r\n", "\n").strip() != body.strip()
    if send_body:
        edits += ["--body-file", "-"]
    managed = {label for label in issue.labels if label.startswith(MANAGED_PREFIXES)} | (
        {OWNED} & issue.labels
    )
    wanted = labels_for(item)
    if wanted - managed:
        edits += ["--add-label", ",".join(sorted(wanted - managed))]
    if managed - wanted:
        edits += ["--remove-label", ",".join(sorted(managed - wanted))]
    return edits, body if send_body else ""


def update(item: Item, issue: Issue, numbers: dict[str, int], body: str, *, out: Outbox) -> None:
    """Write whatever of one issue differs from its item, then open or close it to match."""
    edits, stdin = content_edits(item, issue, body)
    edits += relation_edits(item, issue, numbers)
    if edits:
        out.send("updated", "issue", "edit", str(issue.number), *edits, stdin=stdin)
    if item.state == SHIPPED and not issue.closed:
        out.send("closed", "issue", "close", str(issue.number), "--reason", "completed", "--comment", DONE)
    if item.state != SHIPPED and issue.closed:
        out.send("reopened", "issue", "reopen", str(issue.number), "--comment", REOPENED)


def retire(items: list[Item], issues: dict[str, Issue], limit: int, out: Outbox) -> int:
    """Close open issues whose item is gone, up to the limit; return how many were left for a later run."""
    current = {marker_id(item.key) for item in items}
    gone = sorted(issue.number for mid, issue in issues.items() if mid not in current and not issue.closed)
    for number in gone[:limit]:
        out.send("retired", "issue", "close", str(number), "--reason", "not planned", "--comment", RETIRED)
    return len(gone[limit:])


def mirror(items: list[Item], max_new: int, max_close: int, out: Outbox) -> dict[str, int]:
    """Bring GitHub's issues in line with the items; return what was written, by kind."""
    issues = list_issues()
    ensure_labels(items, out)
    base = link_base()
    bodies = {item.key: render_body(item, base) for item in items}
    missing = [item for item in items if marker_id(item.key) not in issues]
    for item in missing[:max_new]:  # parents come first in the list, so they exist before their children
        made = create(item, bodies[item.key], out)
        if made:
            issues[marker_id(item.key)] = made
    numbers = {mid: issue.number for mid, issue in issues.items()}
    for item in items:
        issue = issues.get(marker_id(item.key))
        if issue:
            update(item, issue, numbers, bodies[item.key], out=out)
    left_open = retire(items, issues, max_close, out)
    return out.counts | {"waiting for a later run": len(missing[max_new:]) + left_open}


def main(argv: list[str] | None = None) -> int:
    """Mirror the items file into issues, or with --dry-run print what would be written."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("items", type=Path, help="JSON Lines, contract version 1")
    ap.add_argument("--dry-run", action="store_true", help="print each write instead of making it")
    ap.add_argument("--max-new", type=int, default=50, help="issues opened in one run, at most")
    ap.add_argument(
        "--max-close", type=int, default=10, help="issues closed in one run because their item is gone"
    )
    args = ap.parse_args(argv)
    items = read_items(args.items)
    if not items:
        print("no items: there is no ledger to mirror, so nothing was listed or written")
        return 0
    print(json.dumps(mirror(items, args.max_new, args.max_close, Outbox(dry=args.dry_run)), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
