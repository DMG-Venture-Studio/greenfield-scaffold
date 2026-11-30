"""Mirror a list of work items into one Plane project through Plane's API, one way: items in, work items out.

The items are the same JSON Lines issue_mirror.py reads (contract version 1). Each becomes one Plane work
item, found again by its external id, which is the item's key under the project's folder. The external source
names the repository, so one Plane project can hold several repositories' items and each run sees only its
own. It sets a work item's name, description, state, its kind, stage and project labels, its parent and what
blocks it. It never touches an assignee, a priority, a date, a comment or any other label. It writes only what
differs, so a second run over the same items writes nothing. An item that is gone from the list moves to the
project's cancelled state, or its completed state when it was a question. Plane and GitHub are never synced
with each other: both are projections of the same list. Nothing is read from Plane back into the repository.
Standard library only.

Usage: python plane_mirror.py items.jsonl [--project FOLDER] [--dry-run] [--max-new 50] [--max-close 10]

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
from urllib.parse import urlencode, urlsplit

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
OK, TOO_MANY = 300, 429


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

    def call(self, method: str, path: str, body: dict | None = None) -> dict | list:
        """One request under the project's address; the run stops with what Plane said when it refuses."""
        url = urlsplit(f"{self.base}/api/v1/workspaces/{self.workspace}/projects/{self.project}/{path}")
        secure = url.scheme == "https"
        target = url.path + (f"?{url.query}" if url.query else "")
        headers = {"X-API-Key": self.key, "Content-Type": "application/json"}
        for attempt in range(RETRIES):
            conn = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(
                url.netloc, timeout=30
            )
            conn.request(method, target, json.dumps(body) if body is not None else None, headers)
            reply = conn.getresponse()
            text = reply.read().decode()
            conn.close()
            if reply.status == TOO_MANY and attempt < RETRIES - 1:
                time.sleep(float(reply.getheader("Retry-After") or 2 ** (attempt + 1)))
                continue
            if reply.status >= OK:
                raise SystemExit(
                    f"Plane refused {method} {path.partition('?')[0]}: {reply.status} {text[:300]}"
                )
            return json.loads(text) if text.strip() else {}
        raise SystemExit(f"Plane kept answering {TOO_MANY} to {method} {path.partition('?')[0]}")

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

    def send(self, what: str, method: str, path: str, body: dict) -> dict:
        """One write to Plane, or only printed in a dry run; counted under what."""
        self.counts[what] = self.counts.get(what, 0) + 1
        if self.dry:
            print("DRY", method, path, json.dumps(body)[:200], file=sys.stderr)
            return {}
        reply = self.call(method, path, body)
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

    @property
    def prefix(self) -> str:
        """What every external id of this folder's items starts with; "./" for the project at the root."""
        return f"{self.folder or '.'}/"

    def managed(self) -> set[str]:
        """The ids of the labels this script sets and removes; every other label is a person's."""
        return {i for name, i in self.labels.items() if name.startswith(MANAGED_PREFIXES) or name == BLOCKED}


def render(item: Item, project: Project) -> tuple[str, str]:
    """A work item's description, and the revision of it: a hash that says whether Plane's copy is current."""
    base = f"{project.repo_url}/blob/HEAD/{project.folder + '/' if project.folder else ''}"
    links = "".join(f"\n- [{label}]({base}{path})" for label, path in item.links)
    text = item.body + (f"\n\n**Links**{links}" if links else "")
    rev = hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:12]
    note = (
        "Mirrored from the repository's ledger; an edit made here is overwritten. Change the ledger instead."
    )
    return to_html(text) + f"<p><em>{note} (ledger rev {rev})</em></p>", rev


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


def state_ids(plane: Plane) -> dict[str, str]:
    """The project's state for each group: the first one Plane lists in it."""
    by_group: dict[str, str] = {}
    for row in sorted(plane.listed("states/"), key=lambda row: row.get("sequence") or 0):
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
    project.states = state_ids(plane)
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


def apply(item: Item, project: Project, max_new: int) -> bool:
    """Create or update one item's work item and its blockers; False when it must wait for a later run."""
    plane, want = project.plane, wanted(item, project)
    row = project.held.get(project.prefix + item.key)
    if row is None:
        if plane.counts.get("created", 0) >= max_new:
            return False
        new = {key: value for key, value in want.items() if key != "rev" and value}
        new |= {"external_id": project.prefix + item.key, "external_source": project.source}
        row = plane.send("created", "POST", "work-items/", new) or {"id": ""}
        project.ids[item.key] = row.get("id", "")
    elif diff := changes(item, row, want, project.managed()):
        plane.send("updated", "PATCH", f"work-items/{row['id']}/", diff)
    if row.get("id"):
        sync_blockers(item, row, project)
    return True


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
        if state:
            project.plane.send("retired", "PATCH", f"work-items/{row['id']}/", {"state": state})
    return len(gone[limit:])


def mirror(items: list[Item], plane: Plane, folder: str, limits: tuple[int, int]) -> dict[str, int]:
    """Bring the Plane project's work items in line with the items; return what was written, by kind."""
    project = load(plane, folder, items)
    # Parents come first in the list, so they exist before their children.
    waiting = sum(1 for item in items if not apply(item, project, limits[0]))
    waiting += retire(items, project, limits[1])
    return plane.counts | {"waiting for a later run": waiting}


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
    print(json.dumps(mirror(items, plane, folder, (args.max_new, args.max_close)), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
