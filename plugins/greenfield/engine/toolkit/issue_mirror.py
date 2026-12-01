"""Mirror a list of work items into GitHub issues with the gh CLI, one way: items in, issues out.

The items are JSON Lines, one object per line, in contract version 1: v, key, kind, title, state, parent,
depends_on, fields, links, body. Whatever keeps the project's ledger prints them; this script knows nothing of
the ledger's format. Each item becomes one issue, found again by a hidden comment in its body that holds a
hash of the item's key. Issues this script owns carry the label "ledger", and it lists and touches no others,
with one exception: an item whose text has a line of its own reading "Filed as: #N" takes over issue N when
that issue is open and no item's already, whatever its labels, its original text kept as a comment and its
queue label (intake or needs-triage) taken off.
A #N anywhere else in the text is a mention and takes nothing over. The line may name several, separated by
commas, and work items in Plane among them (PROJ-12), which plane_mirror.py reads: this script takes the first
#N and warns about each other one, about a first one it could not take, and about any name on the line that
is neither form, which is what a typing slip looks like.

It sets an issue's title, body, open or closed, its kind and state labels, its parent and what blocks it. It
never touches an assignee, a milestone, a comment or any other label. It writes only what differs, so a second
run over the same items writes nothing. An item in the state "shipped" is closed as completed. An item that is
gone from the list is closed as not planned, or as completed when it was a question: a question leaves the
list when it is answered. An open item a person closed is reopened. Nothing is ever read from an issue back
into the repository. Standard library only.

Usage: python issue_mirror.py items.jsonl [--project FOLDER] [--dry-run] [--max-new 50] [--max-close 5]

Exit 3, with nothing written: more unshipped items left the list than --max-close allows, which is what a
ledger file gone missing looks like.

--project is the folder, from the repository root, of one project among several in the repository. Its issues
carry the label project:<folder>, and a run lists and closes only its own project's issues. With the variable
PM_PROJECT (<owner>/<number>) and a token in PM_PROJECT_TOKEN, each issue's Status on that GitHub Project
follows its item. An empty items file means there is no ledger: nothing is listed and nothing is written.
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
ANSWERED_KINDS = frozenset(
    {"question"}
)  # an item of these kinds is done, not dropped, when it leaves the list
QUEUE_LABELS = frozenset(
    {"intake", "needs-triage"}
)  # how a person's issue says it waits to be planned; taken off when an item takes the issue over
MANAGED_PREFIXES = ("kind:", "state:")
LABEL_COLOURS = {OWNED: "0052cc", "kind:": "bfd4f2", "state:": "ededed", "project:": "bfdadc"}
MARK = re.compile(r"<!-- ledger-item v1 id=([0-9a-f]{12}) key=\S* -->")
# What this script's forerunner wrote: project, then gate or open (a question), then the slug.
OLD_MARK = re.compile(r"<!-- pm: ([a-z0-9][a-z0-9-]*)/(gate|open)/([a-z0-9][a-z0-9-]*) -->")
OLD_OWNED = "pm"
OLD_LABELS = frozenset({OLD_OWNED, "gate", "later", "in-flight", "open-question"})
OLD_PREFIX = "stage:"
FILED_AS = re.compile(r"^Filed as: (.+)$", re.MULTILINE)  # the line that names what an item was filed as
ISSUE_REF = re.compile(r"#(\d+)")
PLANE_REF = re.compile(r"[A-Z][A-Z0-9]*-\d+")  # a Plane work item, such as PROJ-12: plane_mirror.py's to read
ADOPTED = "<!-- ledger-adopted -->"
ATTENTION = "mirror-attention"  # mirror_run.py's own issue, which it closes on a clean run: never an item's
KEPT = "<!-- ledger-kept -->"
OLD_FOOTER = re.compile(r"\n+---\n<sub>Mirrored from ")  # where the forerunner's own footer began
OLD_STAGE_LINE = re.compile(r"\A\*\*Stage:\*\*[^\n]*\n+")  # the line it put above a gate's text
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
ANSWERED = (
    "Closed: this question has left the repository's ledger, so it was answered or folded into other work."
)
DONE = "Closed: the repository's ledger records this item as shipped."
BOARD_STATUS = {"active": "In Progress", SHIPPED: "Done"}  # every other state is "Todo"
FIELDS = "number,title,body,state,labels,parent,blockedBy,url,comments"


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
    """What GitHub holds for one issue this script owns, or is about to take over."""

    number: int
    title: str = ""
    body: str = ""
    closed: bool = False
    labels: frozenset[str] = frozenset()
    parent: int | None = None
    blocked_by: frozenset[int] = frozenset()
    url: str = ""
    kind: str = ""
    comments: tuple[str, ...] = ()
    old: bool = False  # still in the forerunner's form: its marker, its labels, its text


@dataclass(frozen=True)
class Scope:
    """Which of the repository's projects a run mirrors: a folder, or "" for the one at the root."""

    folder: str = ""

    @property
    def label(self) -> str:
        """The label that marks this project's issues, or "" for the project at the root."""
        return f"project:{self.folder}" if self.folder else ""

    def marker_id(self, key: str) -> str:
        """The stable id an item's key hashes to; it, not the title, is what finds the issue again."""
        scoped = f"{self.folder}/{key}" if self.folder else key
        return hashlib.sha1(scoped.encode(), usedforsecurity=False).hexdigest()[:12]

    def holds(self, labels: frozenset[str]) -> bool:
        """Whether an issue with these labels belongs to this project and to no other."""
        if self.folder:
            return self.label in labels
        return not any(label.startswith("project:") for label in labels)

    def path(self, path: str) -> str:
        """A path the items give from the project's folder, from the repository root."""
        return f"{self.folder}/{path}" if self.folder else path


@dataclass
class Outbox:
    """Every write to GitHub goes through here, so a dry run and the summary see each one."""

    dry: bool
    counts: dict[str, int] = field(default_factory=dict)

    def send(self, what: str, *args: str, stdin: str = "", token: str = "") -> str:
        """Run one writing gh command, or only print it in a dry run; count it under what."""
        self.counts[what] = self.counts.get(what, 0) + 1
        if self.dry:
            print("DRY", "gh", *args, file=sys.stderr)
            return ""
        return gh(*args, stdin=stdin, token=token)


def gh(*args: str, stdin: str = "", token: str = "") -> str:
    """The stdout of a gh command, run with another token when one is given; the run stops when gh fails."""
    env = os.environ | {"GH_TOKEN": token} if token else None
    done = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True, check=False, env=env)
    if done.returncode:
        raise SystemExit(f"gh {' '.join(args[:3])} failed: {done.stderr.strip()}")
    return done.stdout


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


def to_issue(row: dict, kind: str = "", *, old: bool = False) -> Issue:
    """One row of a gh listing as an Issue."""
    labels = frozenset(label["name"] for label in row.get("labels") or ())
    kinds = [label.removeprefix("kind:") for label in labels if label.startswith("kind:")]
    return Issue(
        number=row["number"],
        title=row.get("title") or "",
        body=row.get("body") or "",
        closed=(row.get("state") or "").upper() == "CLOSED",
        labels=labels,
        parent=(row.get("parent") or {}).get("number"),
        blocked_by=frozenset(n["number"] for n in (row.get("blockedBy") or {}).get("nodes") or ()),
        url=row.get("url") or "",
        kind=kind or (kinds[0] if kinds else ""),
        comments=tuple(comment.get("body") or "" for comment in row.get("comments") or ()),
        old=old,
    )


def listing(label: str) -> list[dict]:
    """Every issue carrying a label, open or closed; the run stops if there are too many to see them all."""
    rows = json.loads(
        gh("issue", "list", "--label", label, "--state", "all", "--limit", str(LIMIT), "--json", FIELDS)
    )
    if len(rows) >= LIMIT:
        raise SystemExit(
            f"{LIMIT} or more issues carry the label {label!r}; refusing to mirror from a partial list"
        )
    return rows


def old_issues(scope: Scope) -> dict[str, Issue]:
    """This project's issues still carrying the forerunner's marker, by the id their item has now."""
    found = {}
    for row in listing(OLD_OWNED):
        mark = OLD_MARK.search(row.get("body") or "")
        if mark and mark.group(1) == scope.folder:
            kind = "gate" if mark.group(2) == "gate" else "question"
            found[scope.marker_id(f"{kind}:{mark.group(3)}")] = to_issue(row, kind, old=True)
    return found


def list_issues(scope: Scope, repo_labels: set[str]) -> dict[str, Issue]:
    """Every issue of this project the script owns, by marker id; the current form wins over an old one."""
    found = old_issues(scope) if OLD_OWNED in repo_labels and scope.folder else {}
    for row in listing(OWNED) if OWNED in repo_labels else []:
        mark = MARK.search(row.get("body") or "")
        issue = to_issue(row)
        if mark and scope.holds(issue.labels):
            found[mark.group(1)] = issue
    return found


def link_base() -> str:
    """The web address of this repository, from the workflow's environment or from gh."""
    repo = os.environ.get("GITHUB_REPOSITORY") or gh(
        "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"
    )
    return f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo.strip()}"


def last_commit(path: str) -> str:
    """The last commit that changed a path, so a link changes only when its file does; HEAD when unknown."""
    log = ["git", "log", "-1", "--format=%H", "--", path]
    return subprocess.run(log, capture_output=True, text=True, check=False).stdout.strip() or "HEAD"


def render_body(item: Item, base: str, scope: Scope) -> str:
    """The issue body: the item's own text, its links as permalinks, where it came from, and the marker."""
    parts = [item.body if len(item.body) <= BODY_LIMIT else item.body[:BODY_LIMIT] + CUT]
    if item.links:
        paths = [(label, scope.path(path)) for label, path in item.links]
        rows = [f"- [{label}]({base}/blob/{last_commit(path)}/{quote(path)})" for label, path in paths]
        parts.append("\n".join(["**Links**", *rows]))
    mark = f"<!-- ledger-item v1 id={scope.marker_id(item.key)} key={quote(item.key, safe='')} -->"
    return "\n\n".join([*parts, f"---\n{FOOTER}\n{mark}"])


def labels_for(item: Item, scope: Scope) -> set[str]:
    """The labels this script keeps on an item's issue."""
    return {OWNED, f"kind:{item.kind}", f"state:{item.state}"} | ({scope.label} if scope.folder else set())


def ensure_labels(needed: set[str], existing: set[str], out: Outbox) -> None:
    """Create each label the items need that the repository lacks."""
    for name in sorted(needed - existing):
        colour = next(c for prefix, c in LABEL_COLOURS.items() if name.startswith(prefix))
        out.send("labels created", "label", "create", name, "--color", colour)


def create(item: Item, body: str, scope: Scope, out: Outbox) -> Issue | None:
    """Open the issue for an item that has none; None in a dry run, where no number comes back."""
    wanted = labels_for(item, scope)
    labels = [arg for label in sorted(wanted) for arg in ("--label", label)]
    url = out.send(
        "created", "issue", "create", "--title", item.title, "--body-file", "-", *labels, stdin=body
    )
    if not url.strip():
        return None
    number = int(url.strip().rsplit("/", 1)[1])
    return Issue(number=number, title=item.title, body=body, labels=frozenset(wanted), url=url.strip())


def warn(text: str) -> None:
    """Say on stderr what a person should know about and no write was refused for."""
    print(f"warning: {text}", file=sys.stderr)


def filed_as(body: str) -> tuple[list[int], list[str]]:
    """The issues an item's "Filed as: " line names, in order, and the names on it that neither mirror reads.

    A #N anywhere else in the text is only a mention.
    """
    refs = [ref.strip() for line in FILED_AS.findall(body) for ref in line.split(",")]
    issues = list(dict.fromkeys(int(ref[1:]) for ref in refs if ISSUE_REF.fullmatch(ref)))
    return issues, [ref for ref in refs if ref and not (ISSUE_REF.fullmatch(ref) or PLANE_REF.fullmatch(ref))]


def unheld(number: int, taken: set[int]) -> tuple[Issue | None, str]:
    """The issue with this number when an item may take it over, or else why it may not.

    Any open issue no item holds may be taken: the "Filed as: " line is the author saying so, and no label
    is asked for on top of it. The one issue never taken is the runner's own, which it closes by its label.
    """
    if number in taken:
        return None, "another item took over in this run"
    view = ["gh", "issue", "view", str(number), "--json", FIELDS]
    done = subprocess.run(view, input="", capture_output=True, text=True, check=False)
    if done.returncode:  # a number that is a pull request, or no issue at all
        return None, "is not an issue in this repository"
    issue = to_issue(json.loads(done.stdout))
    if issue.closed:
        return None, "is closed"
    if MARK.search(issue.body) or OLD_MARK.search(issue.body):
        return None, "is already an item's issue"
    if ATTENTION in issue.labels:
        return None, "is the mirror's own attention issue"
    return issue, ""


def adopt(item: Item, taken: set[int], out: Outbox) -> Issue | None:
    """The open issue an item's "Filed as: " line names, its own text kept as a comment; None when none.

    Only the first issue the line names is taken. Each other one is warned about, and so are a first one
    that could not be taken and a name neither mirror can read, so nothing on the line is passed over without
    a word.
    """
    numbers, unread = filed_as(item.body)
    first, *others = numbers or [0]
    said = f'{item.key}: its "Filed as:" line'
    for name in unread:
        warn(f"{said} has {name!r}, which is neither #<n> nor a Plane work item such as PROJ-12: not read")
    for number in others:
        warn(f"{said} also names #{number}; only the first, #{first}, is taken over")
    if not first:
        return None
    issue, why = unheld(first, taken)
    if issue is None:
        warn(f"{said} names #{first}, which {why}, so the item gets an issue of its own")
        return None
    if not any(ADOPTED in comment for comment in issue.comments):
        text = f"Taken over by the ledger's item `{item.key}`. As filed:\n\n{issue.body}\n\n{ADOPTED}"
        out.send("adopted", "issue", "comment", str(issue.number), "--body-file", "-", stdin=text)
    taken.add(issue.number)
    return issue


def relation_edits(item: Item, issue: Issue, numbers: dict[str, int], scope: Scope) -> list[str]:
    """The gh flags that give an item its parent and what blocks it.

    A shipped item gains the parent its item names, and nothing of it is removed: no parent on a shipped
    item means the ledger no longer knows it, not that it has none, and its blockers are history.
    """
    edits = []
    ours = set(numbers.values())
    parent = numbers.get(scope.marker_id(item.parent)) if item.parent else None
    if parent is not None and parent != issue.parent:
        edits += ["--parent", str(parent)]
    if item.state == SHIPPED:
        return edits
    if item.parent is None and issue.parent in ours:
        edits += ["--remove-parent"]
    ids = [scope.marker_id(key) for key in item.depends_on]
    wanted = {numbers[mid] for mid in ids if mid in numbers}
    if wanted - issue.blocked_by:
        edits += ["--add-blocked-by", ",".join(str(n) for n in sorted(wanted - issue.blocked_by))]
    if (issue.blocked_by & ours) - wanted:
        edits += ["--remove-blocked-by", ",".join(str(n) for n in sorted((issue.blocked_by & ours) - wanted))]
    return edits


def content_edits(item: Item, issue: Issue, body: str, scope: Scope) -> tuple[list[str], str]:
    """The gh flags that bring the title, body and this script's labels in line, and the body to send."""
    edits = []
    # A shipped item recorded before summaries were kept has only its slug for a title; a fuller one stays.
    fuller = item.state == SHIPPED and issue.title.startswith(f"{item.title}: ")
    if issue.title != item.title and not fuller:
        edits += ["--title", item.title]
    send_body = issue.body.replace("\r\n", "\n").strip() != body.strip()
    if send_body:
        edits += ["--body-file", "-"]
    wanted = labels_for(item, scope)
    ours = {label for label in issue.labels if label.startswith((*MANAGED_PREFIXES, OLD_PREFIX))}
    ours |= issue.labels & (OLD_LABELS | QUEUE_LABELS | wanted)
    if wanted - ours:
        edits += ["--add-label", ",".join(sorted(wanted - ours))]
    if ours - wanted:
        edits += ["--remove-label", ",".join(sorted(ours - wanted))]
    return edits, body if send_body else ""


def keep_old_text(issue: Issue, body: str, out: Outbox) -> None:
    """Before a forerunner's issue is rewritten, keep as a comment any text the new body does not carry."""
    text = OLD_FOOTER.split(issue.body, maxsplit=1)[0]
    text = OLD_STAGE_LINE.sub("", text, count=1).strip()
    carried = " ".join(text.split()) in " ".join(body.split())
    if issue.old and text and not carried and not any(KEPT in comment for comment in issue.comments):
        note = f"This issue's text before the ledger's mirror took it over, kept here:\n\n{text}\n\n{KEPT}"
        out.send("old text kept", "issue", "comment", str(issue.number), "--body-file", "-", stdin=note)


def update(item: Item, issue: Issue, edits: list[str], stdin: str, *, out: Outbox) -> None:
    """Write whatever of one issue differs from its item, then open or close it to match."""
    if stdin:
        keep_old_text(issue, stdin, out)
    if edits:
        out.send("updated", "issue", "edit", str(issue.number), *edits, stdin=stdin)
    if item.state == SHIPPED and not issue.closed:
        out.send("closed", "issue", "close", str(issue.number), "--reason", "completed", "--comment", DONE)
    if item.state != SHIPPED and issue.closed:
        out.send("reopened", "issue", "reopen", str(issue.number), "--comment", REOPENED)


def gone_issues(current: set[str], issues: dict[str, Issue], limit: int) -> list[Issue]:
    """The open issues whose item has left the list; with too many, the run stops having written nothing.

    A ledger file that went missing or was cut in half looks like every item leaving at once. Closing dozens
    of issues on that evidence is the mistake this refuses; a person who means it raises --max-close.
    """
    gone = [issue for mid, issue in issues.items() if mid not in current and not issue.closed]
    gone.sort(key=lambda issue: issue.number)
    dropped = [issue for issue in gone if issue.kind not in ANSWERED_KINDS]
    if len(dropped) > limit:
        names = ", ".join(f"#{issue.number} {issue.title[:40]}" for issue in dropped[:12])
        print(
            f"refusing to close {len(dropped)} issues whose items left the list without shipping ({names}). "
            f"Nothing was written. Check the ledger, or pass --max-close {len(dropped)} if that is intended.",
            file=sys.stderr,
        )
        raise SystemExit(3)
    return gone


def retire(gone: list[Issue], out: Outbox) -> None:
    """Close each issue whose item is gone: a question as answered, anything else as not planned."""
    for issue in gone:
        answered = issue.kind in ANSWERED_KINDS
        reason, comment = ("completed", ANSWERED) if answered else ("not planned", RETIRED)
        out.send("retired", "issue", "close", str(issue.number), "--reason", reason, "--comment", comment)


def relabel_old(current: set[str], issues: dict[str, Issue], scope: Scope, out: Outbox) -> None:
    """Give the forerunner's closed issues whose items are long gone this script's labels, once.

    Nothing else of them changes: they are history. Without this they would answer only to labels nothing
    uses any more, and a search by this script's label would miss them.
    """
    for mid, issue in sorted(issues.items(), key=lambda pair: pair[1].number):
        if not issue.old or mid in current:  # closed before this run, or closed by it a moment ago
            continue
        wanted = {OWNED, f"kind:{issue.kind}"} | ({scope.label} if scope.folder else set())
        stale = {label for label in issue.labels if label in OLD_LABELS or label.startswith(OLD_PREFIX)}
        edits = ["--add-label", ",".join(sorted(wanted - issue.labels))] if wanted - issue.labels else []
        edits += ["--remove-label", ",".join(sorted(stale))] if stale else []
        if edits:
            out.send("old issues relabelled", "issue", "edit", str(issue.number), *edits)


@dataclass
class Board:
    """A GitHub Project whose Status field follows the items; it needs a token of its own to be reached."""

    owner: str
    number: str
    token: str
    project: str = ""
    field_id: str = ""
    options: dict[str, str] = field(default_factory=dict)
    held: dict[str, tuple[str, str]] = field(default_factory=dict)

    def read(self) -> None:
        """Learn the Project's id, its Status options, and the Status each issue on it has now."""
        common = ("--owner", self.owner, "--format", "json")
        self.project = json.loads(gh("project", "view", self.number, *common, token=self.token))["id"]
        fields = json.loads(gh("project", "field-list", self.number, *common, token=self.token))["fields"]
        status = next((f for f in fields if f.get("name") == "Status"), None)
        if status is None:
            raise SystemExit(f"project {self.owner}/{self.number} has no Status field")
        self.field_id = status["id"]
        self.options = {option["name"]: option["id"] for option in status.get("options", [])}
        listed = gh("project", "item-list", self.number, *common, "--limit", str(LIMIT), token=self.token)
        for row in json.loads(listed)["items"]:
            self.held[(row.get("content") or {}).get("url", "")] = (row["id"], row.get("status") or "")

    def set(self, url: str, wanted: str, out: Outbox) -> None:
        """Give one issue its Status, adding it to the Project first when it is not on it."""
        row, now = self.held.get(url, ("", ""))
        if now == wanted or wanted not in self.options:
            return
        if not row:
            add = (
                "project",
                "item-add",
                self.number,
                "--owner",
                self.owner,
                "--url",
                url,
                "--format",
                "json",
            )
            row = json.loads(out.send("board", *add, token=self.token) or '{"id": ""}')["id"]
        edit = (
            "project",
            "item-edit",
            "--id",
            row,
            "--project-id",
            self.project,
            "--field-id",
            self.field_id,
        )
        out.send("board", *edit, "--single-select-option-id", self.options[wanted], token=self.token)


def set_board(items: list[Item], issues: dict[str, Issue], scope: Scope, out: Outbox) -> None:
    """Make each issue's Status on the GitHub Project follow its item, when a Project and token are given."""
    spec, token = os.environ.get("PM_PROJECT", ""), os.environ.get("PM_PROJECT_TOKEN", "")
    if not spec or not token:
        return
    owner, _, number = spec.rpartition("/")
    board = Board(owner, number, token)
    board.read()
    for item in items:
        issue = issues.get(scope.marker_id(item.key))
        if issue and issue.url:
            board.set(issue.url, BOARD_STATUS.get(item.state, "Todo"), out)


def mirror(items: list[Item], scope: Scope, max_new: int, max_close: int, *, out: Outbox) -> dict[str, int]:
    """Bring GitHub's issues in line with the items; return what was written, by kind."""
    repo_labels = {
        x["name"] for x in json.loads(gh("label", "list", "--limit", "1000", "--json", "name") or "[]")
    }
    issues = list_issues(scope, repo_labels)
    current = {scope.marker_id(item.key) for item in items}
    gone = gone_issues(current, issues, max_close)  # before any write: too many leaving stops the run here
    needed = set().union(*(labels_for(item, scope) for item in items)) | {
        f"kind:{i.kind}" for i in issues.values()
    }
    ensure_labels(needed, repo_labels, out)
    base = link_base()
    bodies = {item.key: render_body(item, base, scope) for item in items}
    missing = [item for item in items if scope.marker_id(item.key) not in issues]
    taken: set[int] = set()
    for item in missing[:max_new]:  # parents come first in the list, so they exist before their children
        made = adopt(item, taken, out) or create(item, bodies[item.key], scope, out)
        if made:
            issues[scope.marker_id(item.key)] = made
    numbers = {mid: issue.number for mid, issue in issues.items()}
    for item in items:
        issue = issues.get(scope.marker_id(item.key))
        if issue:
            edits, stdin = content_edits(item, issue, bodies[item.key], scope)
            update(item, issue, edits + relation_edits(item, issue, numbers, scope), stdin, out=out)
    retire(gone, out)
    relabel_old(current, issues, scope, out)
    set_board(items, issues, scope, out)
    return out.counts | {"waiting for a later run": len(missing[max_new:])}


def main(argv: list[str] | None = None) -> int:
    """Mirror the items file into issues, or with --dry-run print what would be written."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("items", type=Path, help="JSON Lines, contract version 1")
    ap.add_argument("--project", default="", help="the folder of one project among several in the repository")
    ap.add_argument("--dry-run", action="store_true", help="print each write instead of making it")
    ap.add_argument("--max-new", type=int, default=50, help="issues opened in one run, at most")
    ap.add_argument(
        "--max-close", type=int, default=5, help="unshipped items that may leave in one run; more stops it"
    )
    args = ap.parse_args(argv)
    items = read_items(args.items)
    if not items:
        print("no items: there is no ledger to mirror, so nothing was listed or written")
        return 0
    scope = Scope(args.project.strip("/"))
    counts = mirror(items, scope, args.max_new, args.max_close, out=Outbox(dry=args.dry_run))
    print(json.dumps(counts, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
