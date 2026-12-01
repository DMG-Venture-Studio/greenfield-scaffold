"""Mirror a list of work items into one Plane project through Plane's API, one way: items in, work items out.

The items are the same JSON Lines issue_mirror.py reads (contract version 1). Each becomes one Plane work
item, found again by its external id, which is the item's key under the project's folder. The external source
names the repository, so one Plane project can hold several repositories' items and each run sees only its
own. It sets a work item's name, description, state, its kind, stage and project labels, its parent and what
blocks it. It never touches an assignee, a priority, a date or any other label. It writes only what differs,
so a second run over the same items writes nothing. An item that is gone from the list moves to the project's
cancelled state, or its completed state when it was a question. Plane and GitHub are never synced with each
other: both are projections of the same list. Nothing is read from Plane back into the repository. Standard
library only.

An item whose text has a line of its own reading "Filed as: PROJ-12" takes over that work item, one a person
filed in this project, where it would otherwise make a second one beside it. A PROJ-12 anywhere else in the
text is a mention and takes nothing over. The line may name several, separated by commas, and GitHub issues
among them (#41), which issue_mirror.py reads: this script takes the first work item of this project and warns
about each other one, and about a first one it could not take. Only a work item that is open and that no
mirror holds is taken, and its text as filed is kept in a comment, the one comment this script ever writes.

A refusal of one work item does not stop the others. Hosted Plane sits behind a firewall that turns away a
request whose text looks like an attack, and a ledger quotes shell commands and SQL. When the firewall, not
Plane, refuses a work item's text, the lines it refuses are found and left out, each with a notice in its
place, and a warning names the item and the lines. Finding them takes a few more requests the firewall
refuses, and a firewall may turn on a sender it refuses often, so those requests are capped for one item and
for one run. Past the cap, or when no line can be blamed, the whole text is withheld and the work item says
where to read it. Any other refusal is reported with what Plane said and the run goes on to the next item.

Usage: python plane_mirror.py items.jsonl [--project FOLDER] [--dry-run] [--max-new 50] [--max-close 10]

Exit 4: Plane refused at least one write, or could not be read at all; the lines on stderr that start
"refused:" say which. Lines that start "warning:" are writes that went through in a lesser form.

Configured by the environment: PLANE_API_KEY, PLANE_WORKSPACE (the workspace's slug) and PLANE_PROJECT (the
project's id); PLANE_BASE_URL when Plane is self-hosted. With any of the three unset it makes no call at all.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import http.client
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlencode, urlsplit

if TYPE_CHECKING:
    from collections.abc import Iterator

CONTRACT = 1
STATE_GROUP = {"planned": "backlog", "ready": "unstarted", "active": "started", "shipped": "completed"}
OTHER_GROUP = "backlog"  # any state this script does not know, such as a question's "open"
DONE_GROUPS = frozenset({"completed", "cancelled"})
ANSWERED_KINDS = frozenset(
    {"question"}
)  # an item of these kinds is done, not dropped, when it leaves the list
BLOCKED = "blocked"  # on a work item this script gave blockers to, so it knows where to look to remove them
MANAGED_PREFIXES = ("kind:", "stage:", "project:")
LABEL_COLOUR = "#0052cc"
REV = re.compile(r"ledger rev ([0-9a-f]{12})")
NAME_LIMIT = 255
LISTED_FIELDS = "id,name,state,labels,parent,external_id,external_source,description_html"
RETRIES = 5
OK, FORBIDDEN, TOO_MANY = 300, 403, 429
REFUSED = 4  # the exit code when Plane refused a write: the items were fine, the target was not
TITLE = re.compile(r"<title>(.*?)</title>", re.DOTALL | re.IGNORECASE)
WITHHELD = (
    "Plane's firewall refused this item's text, so it is not shown here. Read it in the repository's ledger."
)
LEFT_OUT = "(One line is left out here: Plane's firewall refuses it. The repository's ledger has it.)"
# No work item has this id, so a change to it changes nothing.
NO_ITEM = "00000000-0000-0000-0000-000000000000"
PROBED = "firewall questions"  # counted like a write: requests spent finding the lines the firewall refuses
PROBES_PER_ITEM, PROBES_PER_RUN = 20, 60
FILED_AS = re.compile(r"^Filed as: (.+)$", re.MULTILINE)  # the line that names what an item was filed as
NAMED = re.compile(r"([A-Z][A-Z0-9]*)-\d+")  # a work item's identifier, such as PROJ-12
ADOPTED = "Taken over by the ledger's item"  # starts the comment that keeps a taken-over work item's own text


class RefusedError(Exception):
    """Plane, or the firewall in front of it, said no to one call, or could not be reached."""

    def __init__(
        self, call: str, status: int, said: str, *, front_door: bool, answered: bool = False
    ) -> None:
        super().__init__(f"{call}: {status} {said}" if status else f"{call}: {said}")
        self.front_door = front_door  # a firewall in front of Plane turned the request away for what it held
        self.answered = answered  # Plane itself replied, so the request got past whatever stands in front


def refusal(call: str, status: int, text: str, ray: str) -> RefusedError:
    """What a refused reply said, kept short. Plane answers in JSON; a page means something else answered.

    Only a 403 page is the firewall judging the request. Any other page, such as a gateway's 502 while Plane
    is down, says nothing about the text, so the text is not withheld for it.
    """
    try:
        json.loads(text)
    except ValueError:
        title = TITLE.search(text)
        page = " ".join(title.group(1).split()) if title else " ".join(text.split())[:120]
        said = f"a page instead of Plane's reply, titled {page!r}" + (
            f", Cloudflare ray {ray}" if ray else ""
        )
        return RefusedError(call, status, said, front_door=status == FORBIDDEN)
    return RefusedError(call, status, text[:300], front_door=False, answered=True)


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


@dataclass
class Plane:
    """One Plane project, and every call made to it: a dry run and the summary see each write."""

    base: str
    workspace: str
    project: str
    key: str
    dry: bool = False
    counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)  # writes that went through in a lesser form
    refused: list[str] = field(default_factory=list)  # writes that did not go through

    def ask(self, method: str, path: str, body: dict | None) -> tuple[int, str, str, str]:
        """One request under the project's address: the reply's status, text, Retry-After and firewall id."""
        home = (
            f"{self.base}/api/v1/workspaces/{self.workspace}"  # a path that starts with / is the workspace's
        )
        url = urlsplit(f"{home}{path}" if path.startswith("/") else f"{home}/projects/{self.project}/{path}")
        secure = url.scheme == "https"
        target = url.path + (f"?{url.query}" if url.query else "")
        headers = {"X-API-Key": self.key, "Content-Type": "application/json"}
        conn = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(url.netloc, timeout=30)
        try:
            conn.request(method, target, json.dumps(body) if body is not None else None, headers)
            reply = conn.getresponse()
            text = reply.read().decode(errors="replace")
            return reply.status, text, reply.getheader("Retry-After") or "", reply.getheader("cf-ray") or ""
        finally:
            conn.close()

    def call(self, method: str, path: str, body: dict | None = None) -> dict | list:
        """The reply to one request, waiting when Plane says to slow down; a refusal is raised."""
        what = f"{method} {path.partition('?')[0]}"
        for attempt in range(RETRIES):
            try:
                status, text, wait, ray = self.ask(method, path, body)
            except (OSError, http.client.HTTPException) as error:
                raise RefusedError(
                    what, 0, f"Plane could not be reached ({error!r})", front_door=False
                ) from error
            if status == TOO_MANY and attempt < RETRIES - 1:
                time.sleep(float(wait or 2 ** (attempt + 1)))
                continue
            if status >= OK:
                raise refusal(what, status, text, ray)
            return json.loads(text) if text.strip() else {}
        raise RefusedError(what, TOO_MANY, "Plane kept saying to slow down", front_door=False)

    def listed(self, path: str, **params: str) -> list[dict]:
        """Every row of a listing, following Plane's cursor from page to page."""
        rows: list[dict] = []
        cursor = ""
        while True:
            query = urlencode(params | {"per_page": "100"} | ({"cursor": cursor} if cursor else {}))
            page = self.call("GET", f"{path}?{query}")
            if isinstance(page, list):
                return rows + page
            rows += page.get("results") or page.get("data") or []
            cursor = str(page.get("next_cursor") or "")
            if not cursor or not page.get("next_page_results", page.get("has_more")):
                return rows

    def passes(self, description: str) -> bool:
        """Whether the firewall lets a text through, asked by changing a work item that does not exist.

        Plane answers that there is no such work item, which means the text reached it. Any reply that is
        neither that nor the firewall's refusal says nothing about the text, so it is raised.
        """
        self.counts[PROBED] = self.counts.get(PROBED, 0) + 1
        try:
            self.call("PATCH", f"work-items/{NO_ITEM}/", {"description_html": description})
        except RefusedError as error:
            if not (error.front_door or error.answered):
                raise
            return not error.front_door
        return True

    def send(self, what: str, method: str, path: str, body: dict) -> dict:
        """One write to Plane, or only printed in a dry run; counted under what once it went through."""
        if self.dry:
            print("DRY", method, path, json.dumps(body)[:200], file=sys.stderr)
            reply: dict | list = {}
        else:
            reply = self.call(method, path, body)
        self.counts[what] = self.counts.get(what, 0) + 1
        return reply if isinstance(reply, dict) else {}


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


def to_html(text: str) -> str:
    """Plain paragraphs for Plane's editor: the text escaped, with code, bold and links kept."""
    out = html.escape(text, quote=False)
    out = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', out)
    return "".join(
        f"<p>{part.strip().replace(chr(10), '<br>')}</p>"
        for part in re.split(r"\n\s*\n", out)
        if part.strip()
    )


@dataclass
class Project:
    """What one run knows of the Plane project: its states, its labels, and the work items this run owns."""

    plane: Plane
    folder: str
    source: str
    repo_url: str
    states: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    held: dict[str, dict] = field(default_factory=dict)
    ids: dict[str, str] = field(default_factory=dict)
    done: set[str] = field(default_factory=set)  # the ids of every completed or cancelled state
    identifier: str | None = None  # what the project's work items are numbered under; read when first needed
    taken: set[str] = field(default_factory=set)  # the work items taken over in this run

    @property
    def prefix(self) -> str:
        """What every external id of this folder's items starts with; "./" for the project at the root."""
        return f"{self.folder or '.'}/"

    def managed(self) -> set[str]:
        """The ids of the labels this script sets and removes; every other label is a person's."""
        return {i for name, i in self.labels.items() if name.startswith(MANAGED_PREFIXES) or name == BLOCKED}


def ledger_text(item: Item, project: Project) -> tuple[str, str]:
    """An item's text with its links under it, as the ledger has it, and those links alone."""
    base = f"{project.repo_url}/blob/HEAD/{project.folder + '/' if project.folder else ''}"
    links = "".join(f"\n- [{label}]({base}{path})" for label, path in item.links)
    return item.body + (f"\n\n**Links**{links}" if links else ""), links


def render(item: Item, project: Project, shown: str | None = None) -> tuple[str, str]:
    """A work item's description, and the revision of it: a hash that says whether Plane's copy is current.

    shown is a lesser text to show in place of the ledger's, for when the firewall refuses that. It carries
    the same revision, so the next run sees Plane's copy as current and the ledger's text is tried again only
    when it changes.
    """
    text = ledger_text(item, project)[0]
    rev = hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:12]
    note = (
        "Mirrored from the repository's ledger; an edit made here is overwritten. Change the ledger instead."
    )
    return to_html(text if shown is None else shown) + f"<p><em>{note} (ledger rev {rev})</em></p>", rev


def refused_lines(lines: list[str], plane: Plane) -> list[int]:
    """Which of these lines, refused together, the firewall refuses one by one; [] when that cannot be found.

    Found by halving: ask whether the first half passes, and look further in whichever half does not. A half
    is not asked about when the other half passed, since the refused text must then be in it. It gives up
    when the questions allowed for one item or one run are spent, or when a reply is neither a pass nor the
    firewall's refusal.
    """
    left = min(PROBES_PER_ITEM, PROBES_PER_RUN - plane.counts.get(PROBED, 0))

    def passes(part: list[str]) -> bool:
        nonlocal left
        if left <= 0:
            raise LookupError("no questions left")
        left -= 1
        return plane.passes(to_html("\n".join(part)))

    def within(lo: int, hi: int) -> list[int]:
        if hi - lo == 1:
            return [lo]
        mid = (lo + hi) // 2
        if passes(lines[lo:mid]):
            return within(mid, hi)
        return within(lo, mid) + ([] if passes(lines[mid:hi]) else within(mid, hi))

    try:
        return within(0, len(lines)) if lines else []
    except (LookupError, RefusedError):
        return []


def lesser(item: Item, project: Project) -> Iterator[tuple[str, str, str]]:
    """What to show when the firewall refuses an item's text, best first: a text, its count, what it did."""
    text, links = ledger_text(item, project)
    lines = text.splitlines()
    gone = refused_lines(lines, project.plane)
    if gone:
        rest = "\n".join(LEFT_OUT if n in gone else line for n, line in enumerate(lines))
        where = ", ".join(str(n + 1) for n in gone)
        did = f"its work item shows the rest and marks where line {where} was"
        yield rest, "shown with lines left out", did
    ledger = f"[The repository]({project.repo_url}/tree/HEAD/{project.folder})"
    whole = f"{WITHHELD}\n\n**Links**\n- {ledger}{links}"
    yield whole, "text withheld", "its work item says where to read it instead"


def wanted_labels(item: Item, folder: str) -> set[str]:
    """The labels this script keeps on an item's work item."""
    names = {f"kind:{item.kind}"} | ({f"project:{folder}"} if folder else set())
    if item.parent and item.parent.startswith("stage:"):
        names.add(item.parent)
    return names | ({BLOCKED} if item.depends_on else set())


def label_ids(plane: Plane, names: set[str]) -> dict[str, str]:
    """Every label of the project by name, creating those the items need that it lacks."""
    have = {row["name"]: row["id"] for row in plane.listed("labels/")}
    for name in sorted(names - set(have)):
        made = plane.send("labels created", "POST", "labels/", {"name": name, "color": LABEL_COLOUR})
        have[name] = made.get("id", f"new:{name}")
    return have


def state_ids(rows: list[dict]) -> dict[str, str]:
    """The project's state for each group: the first one Plane lists in it."""
    by_group: dict[str, str] = {}
    for row in sorted(rows, key=lambda row: row.get("sequence") or 0):
        by_group.setdefault(row["group"], row["id"])
    return by_group


def load(plane: Plane, folder: str, items: list[Item]) -> Project:
    """Read the Plane project once: the work items this repository and folder own, the states, the labels."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    project = Project(plane, folder, f"ledger:{repo}", f"{server}/{repo}")
    rows = plane.listed("work-items/", external_source=project.source, fields=LISTED_FIELDS)
    ours = [row for row in rows if row.get("external_source") == project.source]
    project.held = {
        r["external_id"]: r for r in ours if str(r.get("external_id", "")).startswith(project.prefix)
    }
    project.ids = {key.removeprefix(project.prefix): row["id"] for key, row in project.held.items()}
    states = plane.listed("states/")
    project.states = state_ids(states)
    project.done = {row["id"] for row in states if row["group"] in DONE_GROUPS}
    project.labels = label_ids(plane, set().union(*(wanted_labels(item, folder) for item in items)))
    return project


def wanted(item: Item, project: Project) -> dict:
    """The work item an item asks for, with the revision of its description."""
    description, rev = render(item, project)
    return {
        "name": item.title[:NAME_LIMIT],
        "description_html": description,
        "rev": rev,
        "state": project.states.get(STATE_GROUP.get(item.state, OTHER_GROUP), ""),
        "labels": sorted(project.labels[name] for name in wanted_labels(item, project.folder)),
        "parent": project.ids.get(item.parent or ""),
    }


def changes(item: Item, have: dict, want: dict, managed: set[str]) -> dict:
    """The fields of one work item that differ from what its item asks for."""
    out: dict[str, object] = {}
    if have.get("name") != want["name"]:
        out["name"] = want["name"]
    rev = REV.search(have.get("description_html") or "")
    if not rev or rev.group(1) != want["rev"]:
        out["description_html"] = want["description_html"]
    if have.get("state") != want["state"] and want["state"]:
        out["state"] = want["state"]
    kept = {label for label in have.get("labels") or [] if label not in managed}
    if set(have.get("labels") or []) != kept | set(want["labels"]):
        out["labels"] = sorted(kept | set(want["labels"]))
    if want["parent"] and have.get("parent") != want["parent"]:
        out["parent"] = want["parent"]
    if item.parent is None and item.state != "shipped" and have.get("parent"):
        out["parent"] = None
    return out


def sync_blockers(item: Item, row: dict, project: Project) -> None:
    """Give a work item the blockers its item names; only items that have or had blockers are looked at."""
    if not item.depends_on and project.labels.get(BLOCKED, "") not in (row.get("labels") or []):
        return
    path = f"work-items/{row['id']}/relations/"
    held = project.plane.call("GET", path)
    held = held if isinstance(held, dict) else {}
    listed = held.get("dependencies", held).get("blocked_by") or []  # Plane nests them; older replies did not
    now = {x["id"] if isinstance(x, dict) else x for x in listed}
    want = {project.ids[key] for key in item.depends_on if key in project.ids}
    if want - now:
        body = {"relation_type": "blocked_by", "issues": sorted(want - now)}
        project.plane.send("blockers set", "POST", path, body)
    for gone in sorted((now & set(project.ids.values())) - want):
        project.plane.send("blockers removed", "POST", f"{path}remove/", {"related_issue": gone})


def write(item: Item, project: Project, ident: str, body: dict) -> dict:
    """Create an item's work item, or change the one with this id; refused text is shown in part."""
    plane = project.plane
    what, method, path = "created", "POST", "work-items/"
    if ident:
        what, method, path = "updated", "PATCH", f"work-items/{ident}/"
    try:
        return plane.send(what, method, path, body)
    except RefusedError as error:
        if not (error.front_door and "description_html" in body):
            raise
        first = last = error
    for shown, count, did in lesser(item, project):
        try:
            lesser_body = body | {"description_html": render(item, project, shown)[0]}
            reply = plane.send(what, method, path, lesser_body)
        except RefusedError as error:
            if not error.front_door:
                raise
            last = error
            continue
        plane.counts[count] = plane.counts.get(count, 0) + 1
        plane.warnings.append(
            f"{project.prefix}{item.key}: its text was refused ({first}), so {did}. "
            "It is tried again when the item's text changes."
        )
        return reply
    raise last


def named(item: Item, project: Project) -> list[str]:
    """The work items of this project an item's "Filed as: " line names, as PROJ-12, in order."""
    refs = [ref.strip() for line in FILED_AS.findall(item.body) for ref in line.split(",")]
    refs = [ref for ref in dict.fromkeys(refs) if NAMED.fullmatch(ref)]
    if refs and project.identifier is None:
        about = project.plane.call("GET", "")
        project.identifier = str(about.get("identifier") or "") if isinstance(about, dict) else ""
    return [ref for ref in refs if ref.rpartition("-")[0] == project.identifier]


def filed(name: str, project: Project) -> tuple[dict | None, str]:
    """The work item with this identifier when an item may take it over, or else why it may not.

    Only a work item that is open and carries no external id may be taken: one with an external id is
    another mirror's, or this one's under another key.
    """
    plane = project.plane
    if name in project.taken:
        return None, "another item took over in this run"
    try:
        found = plane.call("GET", f"/work-items/{name}/")
        ident = found.get("id", "") if isinstance(found, dict) else ""
        row = plane.call("GET", f"work-items/{ident}/?fields={LISTED_FIELDS}") if ident else {}
    except RefusedError as error:
        if not error.answered:
            raise
        row = {}  # Plane says there is no such work item in this project
    if not isinstance(row, dict) or not row.get("id"):
        return None, "is not a work item of this project"
    if row.get("external_id") or row.get("external_source"):
        return None, "is held by a mirror or an integration"
    if row.get("state") in project.done:
        return None, "is completed or cancelled"
    return row, ""


def adopt(item: Item, project: Project) -> dict | None:
    """The work item an item's "Filed as: " line names, its own text kept in a comment; None when none.

    Only the first work item the line names is taken. Each other one is warned about, and so is a first one
    that could not be taken. The comment is written before anything is changed and only once, so the text as
    filed is never lost; if it cannot be written, the refusal is raised and nothing is taken or created.
    """
    plane, said = project.plane, f'{project.prefix}{item.key}: its "Filed as:" line'
    first, *others = named(item, project) or [""]
    plane.warnings += [f"{said} also names {name}; only the first, {first}, is taken over" for name in others]
    if not first:
        return None
    row, why = filed(first, project)
    if row is None:
        plane.warnings.append(f"{said} names {first}, which {why}, so the item gets a work item of its own")
        return None
    comments = plane.listed(f"work-items/{row['id']}/comments/")
    if not any(ADOPTED in (comment.get("comment_html") or "") for comment in comments):
        text = row.get("description_html") or "<p>(no text)</p>"
        text = f"<p>{ADOPTED} <code>{html.escape(item.key)}</code>. As filed:</p>{text}"
        plane.send("adopted", "POST", f"work-items/{row['id']}/comments/", {"comment_html": text})
    project.taken.add(first)
    return row


def apply(item: Item, project: Project, max_new: int) -> bool:
    """Create or update one item's work item; False when it must wait for a later run."""
    plane, want = project.plane, wanted(item, project)
    key = project.prefix + item.key
    own = {"external_id": key, "external_source": project.source}
    row = project.held.get(key)
    took = row is None and (row := adopt(item, project)) is not None
    if row is None:
        if plane.counts.get("created", 0) >= max_new:
            return False
        new = {name: value for name, value in want.items() if name != "rev" and value}
        row = write(item, project, "", new | own) or {"id": ""}
    elif diff := changes(item, row, want, project.managed()) | (own if took else {}):
        write(item, project, row["id"], diff)
    project.ids[item.key] = row.get("id", "")
    project.held[key] = row
    return True


def attempt(item: Item, project: Project, max_new: int) -> bool:
    """Apply one item; a refusal is recorded against it and the run goes on to the next item."""
    try:
        return apply(item, project, max_new)
    except RefusedError as error:
        project.plane.refused.append(f"{project.prefix}{item.key}: {error}")
        return True  # not waiting for room: the next run tries it again and says so again if it is refused


def link(items: list[Item], project: Project) -> None:
    """Set every item's blockers once each item has its work item: an item may name one listed after it."""
    for item in items:
        row = project.held.get(project.prefix + item.key) or {}
        if not row.get("id"):
            continue  # not written in this run: refused, waiting for room, or a dry run
        try:
            sync_blockers(item, row, project)
        except RefusedError as error:
            project.plane.refused.append(f"{project.prefix}{item.key}: its blockers: {error}")


def retire(items: list[Item], project: Project, limit: int) -> int:
    """Move work items whose item is gone to cancelled, or completed for a question; return how many wait."""
    current = {project.prefix + item.key for item in items}
    done = {project.states.get(group) for group in DONE_GROUPS}
    gone = [row for key, row in project.held.items() if key not in current and row.get("state") not in done]
    answered_labels = {
        i for name, i in project.labels.items() if name.removeprefix("kind:") in ANSWERED_KINDS
    }
    for row in gone[:limit]:
        answered = bool(answered_labels & set(row.get("labels") or []))
        state = project.states.get("completed" if answered else "cancelled")
        if not state:
            continue
        try:
            project.plane.send("retired", "PATCH", f"work-items/{row['id']}/", {"state": state})
        except RefusedError as error:
            project.plane.refused.append(f"{row.get('external_id')}: {error}")
    return len(gone[limit:])


def mirror(items: list[Item], plane: Plane, folder: str, limits: tuple[int, int]) -> dict[str, int]:
    """Bring the Plane project's work items in line with the items; return what was written, by kind."""
    project = load(plane, folder, items)
    # Parents come first in the list, so they exist before their children.
    waiting = sum(1 for item in items if not attempt(item, project, limits[0]))
    link(items, project)
    waiting += retire(items, project, limits[1])
    refused = {"refused": len(plane.refused)} if plane.refused else {}
    return plane.counts | refused | {"waiting for a later run": waiting}


def main(argv: list[str] | None = None) -> int:
    """Mirror the items file into the Plane project, or with --dry-run print what would be written."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("items", type=Path, help="JSON Lines, contract version 1")
    ap.add_argument("--project", default="", help="the folder of one project among several in the repository")
    ap.add_argument("--dry-run", action="store_true", help="print each write instead of making it")
    ap.add_argument("--max-new", type=int, default=50, help="work items created in one run, at most")
    ap.add_argument("--max-close", type=int, default=10, help="work items retired in one run, at most")
    args = ap.parse_args(argv)
    key, workspace, project = (
        os.environ.get(f"PLANE_{name}", "") for name in ("API_KEY", "WORKSPACE", "PROJECT")
    )
    if not (key and workspace and project):
        print("Plane is not configured (PLANE_API_KEY, PLANE_WORKSPACE, PLANE_PROJECT): no call was made")
        return 0
    items = read_items(args.items)
    if not items:
        print("no items: there is no ledger to mirror, so nothing was listed or written")
        return 0
    base = os.environ.get("PLANE_BASE_URL", "https://api.plane.so").rstrip("/")
    plane = Plane(base, workspace, project, key, dry=args.dry_run)
    folder = args.project.strip("/")
    try:
        print(json.dumps(mirror(items, plane, folder, (args.max_new, args.max_close)), sort_keys=True))
    except RefusedError as error:  # the project could not be read, so no work item was compared or written
        plane.refused.append(f"reading the Plane project: {error}")
    for line in plane.warnings:
        print(f"warning: {line}", file=sys.stderr)
    for line in plane.refused:
        print(f"refused: {line}", file=sys.stderr)
    return REFUSED if plane.refused else 0


if __name__ == "__main__":
    sys.exit(main())
