"""plane_mirror.py against a stand-in for Plane's API: unconfigured it makes no call, a second run writes nothing,
each kind of drift is put right, a person's own labels are left alone, a refusal of one work item, by Plane
or by the firewall in front of it, does not stop the others, only the lines the firewall refuses are left out,
and a work item a person filed is taken over by the item that names it.
Run: python -m pytest -q test_plane_mirror.py   (or: python test_plane_mirror.py)

The stand-in answers the version 1 routes the script uses, in the shapes Plane's API reference gives. It has
not been checked against Plane itself: that needs a key, and is the live proof's job.
"""

from __future__ import annotations

import html
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SCRIPT = Path(__file__).resolve().parents[2] / "plugins" / "greenfield" / "engine" / "toolkit" / "plane_mirror.py"
GROUPS = ("backlog", "unstarted", "started", "completed", "cancelled")


class FakePlane:
    """One Plane project held in memory, with a count of every call and a list of every write."""

    def __init__(self) -> None:
        self.states = [{"id": f"state-{g}", "group": g, "name": g.title(), "sequence": n} for n, g in enumerate(GROUPS)]
        self.labels: list[dict] = []
        self.items: dict[str, dict] = {}
        self.blocked_by: dict[str, list[str]] = {}
        self.comments: dict[str, list[dict]] = {}
        self.calls = 0
        self.writes: list[str] = []
        self.firewall = ""  # a write whose text holds this gets a firewall's page, as hosted Plane's front door gives
        self.page_status = 403  # the status that page comes with; a gateway that is down answers 502 the same way
        self.unwanted = ""  # a work item with this name is refused by Plane itself, in JSON
        self.turned_away = 0  # how many requests the firewall refused
        self.reads_escapes = False  # the firewall also sees through HTML character references, as it may one day
        self.unanswered: dict[str, int] = {}  # by method: how many more requests get no answer at all
        self.odd_questions = False  # a change to a work item that does not exist gets a gateway's page, not Plane's 404
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def filed(self, name: str, text: str, **more: object) -> dict:
        """A work item a person made by hand: no external id, numbered PROJ-<n> like any other."""
        ident = f"item-{len(self.items) + 1}"
        row = {"id": ident, "sequence_id": len(self.items) + 1, "name": name, "description_html": text}
        self.items[ident] = row | {"labels": [], "parent": None, "state": "state-backlog"} | more
        return self.items[ident]

    def by_name(self) -> dict[str, dict]:
        return {row["name"]: row for row in self.items.values()}

    def names(self, row: dict) -> list[str]:
        return sorted(label["name"] for label in self.labels if label["id"] in row["labels"])

    def answer(self, method: str, path: str, query: dict, body: dict) -> dict | list | None:
        if "/projects/" not in path:  # the workspace's route to a work item by its identifier, PROJ-<n>
            number = path.strip("/").rsplit("/", 1)[1].removeprefix("PROJ-")
            return next(({"id": r["id"]} for r in self.items.values() if str(r["sequence_id"]) == number), None)
        tail = path.split("/projects/proj-1/", 1)[1].strip("/").split("/")
        if tail == [""]:
            return {"id": "proj-1", "identifier": "PROJ"}
        if tail == ["states"]:
            return {"results": self.states}
        if tail == ["labels"] and method == "GET":
            return {"results": self.labels}
        if tail == ["labels"]:
            self.labels.append({"id": f"label-{len(self.labels) + 1}", **body})
            return self.labels[-1]
        if tail == ["work-items"] and method == "GET":
            source = query.get("external_source", [""])[0]
            return {"results": [r for r in self.items.values() if r.get("external_source") == source], "next_cursor": ""}
        if tail == ["work-items"]:
            ident = f"item-{len(self.items) + 1}"
            made = {"id": ident, "sequence_id": len(self.items) + 1, "labels": [], "parent": None, "description_html": ""}
            self.items[ident] = made | body
            return self.items[ident]
        ident = tail[1]
        if tail[2:] == ["comments"] and method == "GET":
            return {"results": self.comments.get(ident, [])}
        if tail[2:] == ["comments"]:
            self.comments.setdefault(ident, []).append(body)
            return body
        if method == "GET" and len(tail) == 2:
            return self.items[ident]
        if tail[2:] == ["relations"] and method == "GET":
            return {"blocked_by": self.blocked_by.get(ident, [])}
        if tail[2:] == ["relations"]:
            self.blocked_by[ident] = sorted(set(self.blocked_by.get(ident, [])) | set(body["issues"]))
            return {}
        if tail[2:] == ["relations", "remove"]:
            self.blocked_by[ident].remove(body["related_issue"])
            return {}
        self.items[ident].update(body)
        return self.items[ident]

    def handler(self) -> type[BaseHTTPRequestHandler]:
        plane = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self) -> None:
                url = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else {}
                plane.calls += 1
                if self.command != "GET":
                    plane.writes.append(f"{self.command} {url.path.split('/projects/proj-1/')[-1]}")
                if plane.unanswered.get(self.command, 0) > 0:
                    plane.unanswered[self.command] -= 1
                    self.close_connection = True  # the connection ends with nothing sent, as a timeout looks
                    return
                if plane.odd_questions and "/work-items/0000" in url.path:
                    self.send_response(502)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"<html><head><title>Bad gateway</title></head></html>")
                    return
                sent = json.dumps(body)
                if plane.firewall and plane.firewall in (html.unescape(sent) if plane.reads_escapes else sent):
                    plane.turned_away += 1
                    self.send_response(plane.page_status)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("cf-ray", "ray-1")
                    self.end_headers()
                    self.wfile.write(b"<!DOCTYPE html><html><head><title>Attention Required! | Cloudflare</title></head></html>")
                    return
                ok = self.headers.get("X-API-Key") == "key-1" and "/workspaces/studio/" in url.path
                status = 403 if not ok else 400 if plane.unwanted and body.get("name") == plane.unwanted else 200
                tail = url.path.strip("/").split("/work-items/")
                if status == 200 and len(tail) == 2 and "/projects/" in url.path and tail[1].split("/")[0] not in plane.items:
                    status = 404  # no such work item: what the script's question to the firewall gets from Plane
                out = plane.answer(self.command, url.path, parse_qs(url.query), body) if status == 200 else {"error": "no"}
                if out is None:
                    status, out = 404, {"error": "no such work item"}  # an identifier no work item has
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(out).encode())

            do_GET = do_POST = do_PATCH = reply  # noqa: N815

            def log_message(self, *_: object) -> None:
                return

        return Handler


def item(key: str, state: str, *, parent: str | None = None, depends_on: tuple[str, ...] = (), body: str = "") -> dict:
    kind, _, name = key.partition(":")
    return {
        "v": 1,
        "key": key,
        "kind": kind,
        "title": name,
        "state": state,
        "parent": parent,
        "depends_on": list(depends_on),
        "fields": {},
        "links": [{"label": "Design", "path": "docs/design.md"}] if kind == "stage" else [],
        "body": body or f"What `{name}` is, in **two** words.",
    }


LEDGER = [
    item("stage:launch", "active"),
    item("gate:sign-in", "shipped", parent="stage:launch"),
    item("gate:export", "active", parent="stage:launch"),
    item("gate:share", "planned", parent="stage:launch", depends_on=("gate:export",)),
    item("question:which-county", "open"),
]
CONFIGURED = {"PLANE_API_KEY": "key-1", "PLANE_WORKSPACE": "studio", "PLANE_PROJECT": "proj-1"}


def run(plane: FakePlane, items: list[dict], *extra: str, **env: str) -> subprocess.CompletedProcess[str]:
    folder = Path(tempfile.mkdtemp(prefix="plane-"))
    (folder / "items.jsonl").write_text("".join(json.dumps(i) + "\n" for i in items))
    plane.calls, plane.writes = 0, []
    settings = {"PLANE_BASE_URL": plane.url, "GITHUB_REPOSITORY": "example/repo"} | env
    clean = {k: v for k, v in os.environ.items() if not k.startswith("PLANE_")}
    script = [sys.executable, str(SCRIPT), str(folder / "items.jsonl"), *extra]
    return subprocess.run(script, env=clean | settings, capture_output=True, text=True, timeout=60, check=False)


def mirrored() -> FakePlane:
    plane = FakePlane()
    result = run(plane, LEDGER, **CONFIGURED)
    assert result.returncode == 0, result.stderr
    return plane


def test_unconfigured_it_makes_no_call_at_all() -> None:
    plane = FakePlane()
    for missing in CONFIGURED:
        result = run(plane, LEDGER, **{k: v for k, v in CONFIGURED.items() if k != missing})
        assert result.returncode == 0 and "no call was made" in result.stdout
        assert plane.calls == 0


def test_first_run_makes_one_work_item_per_item_with_state_labels_parent_and_blockers() -> None:
    plane = mirrored()
    rows = plane.by_name()
    assert sorted(rows) == sorted(i["title"] for i in LEDGER)
    assert rows["sign-in"]["state"] == "state-completed" and rows["export"]["state"] == "state-started"
    assert rows["share"]["state"] == "state-backlog" and rows["which-county"]["state"] == "state-backlog"
    assert {rows[n]["parent"] for n in ("sign-in", "export", "share")} == {rows["launch"]["id"]}
    assert plane.names(rows["share"]) == ["blocked", "kind:gate", "stage:launch"]
    assert plane.blocked_by[rows["share"]["id"]] == [rows["export"]["id"]]
    assert rows["export"]["external_id"] == "./gate:export" and rows["export"]["external_source"] == "ledger:example/repo"
    assert "<code>export</code>" in rows["export"]["description_html"] and "<strong>two</strong>" in rows["export"]["description_html"]
    assert 'href="https://github.com/example/repo/blob/HEAD/docs/design.md"' in rows["launch"]["description_html"]


def test_a_blocker_listed_after_the_item_it_blocks_is_set_in_the_same_run() -> None:
    plane = FakePlane()
    later = [i for i in LEDGER if i["key"] != "gate:export"] + [i for i in LEDGER if i["key"] == "gate:export"]
    assert run(plane, later, **CONFIGURED).returncode == 0
    rows = plane.by_name()
    assert plane.blocked_by[rows["share"]["id"]] == [rows["export"]["id"]]
    run(plane, later, **CONFIGURED)
    assert plane.writes == []


def naming(body: str, key: str = "gate:export") -> list[dict]:
    return [dict(i, body=body) if i["key"] == key else i for i in LEDGER]


def test_an_item_filed_as_a_hand_filed_work_item_takes_it_over_and_keeps_its_text_in_a_comment() -> None:
    plane = FakePlane()
    plane.labels.append({"id": "label-theirs", "name": "customer", "color": "#000000"})
    theirs = plane.filed("Exports are slow", "<p>As I filed it.</p>", labels=["label-theirs"])
    result = run(plane, naming("Make exports fast.\n\nFiled as: PROJ-1"), **CONFIGURED)
    assert result.returncode == 0 and "warning:" not in result.stderr, result.stderr
    assert len(plane.items) == len(LEDGER)  # no second work item was made beside the hand-filed one
    assert theirs["name"] == "export" and theirs["external_id"] == "./gate:export"
    assert theirs["external_source"] == "ledger:example/repo" and theirs["state"] == "state-started"
    assert "customer" in plane.names(theirs) and "kind:gate" in plane.names(theirs)
    assert "Make exports fast" in theirs["description_html"]
    (comment,) = plane.comments[theirs["id"]]
    assert "Taken over by the ledger's item <code>gate:export</code>" in comment["comment_html"]
    assert "<p>As I filed it.</p>" in comment["comment_html"]
    said = json.loads(result.stdout)
    assert said["adopted"] == 1 and said["created"] == len(LEDGER) - 1
    assert plane.blocked_by[plane.by_name()["share"]["id"]] == [theirs["id"]]
    again = run(plane, naming("Make exports fast.\n\nFiled as: PROJ-1"), **CONFIGURED)
    assert again.returncode == 0 and plane.writes == [] and len(plane.comments[theirs["id"]]) == 1


def test_a_work_item_named_anywhere_but_on_a_filed_as_line_is_a_mention_and_is_left_alone() -> None:
    plane = FakePlane()
    theirs = plane.filed("Exports are slow", "<p>As I filed it.</p>")
    for body in ("Asked for in PROJ-1.", "  Filed as: PROJ-1", "Filed as PROJ-1", "It was Filed as: PROJ-1"):
        fresh = [dict(i, key=f"{i['key']}-{len(plane.items)}", body=body) for i in LEDGER if i["key"] == "gate:export"]
        result = run(plane, fresh, **CONFIGURED)
        assert result.returncode == 0 and "warning:" not in result.stderr, result.stderr
        assert json.loads(result.stdout)["created"] == 1 and "adopted" not in json.loads(result.stdout)
    assert theirs["name"] == "Exports are slow" and plane.comments == {}


def test_a_filed_as_work_item_that_is_done_or_another_mirrors_or_not_there_is_left_alone_and_said() -> None:
    plane = FakePlane()
    done = plane.filed("Finished already", "<p>Done.</p>", state="state-completed")
    held = plane.filed("From GitHub", "<p>Synced.</p>", external_id="44", external_source="GITHUB")
    whys = {
        "PROJ-1": "names PROJ-1, which is completed or cancelled",
        "PROJ-2": "names PROJ-2, which is held by a mirror or an integration",
        "PROJ-99": "names PROJ-99, which is not a work item of this project",
        "OTHER-1": "",  # another project's identifier: not this mirror's to read
    }
    for name, why in whys.items():
        body = f"Filed as: {name}"
        fresh = [dict(i, key=f"{i['key']}-{len(plane.items)}", body=body) for i in LEDGER if i["key"] == "gate:export"]
        result = run(plane, fresh, **CONFIGURED)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["created"] == 1 and "adopted" not in json.loads(result.stdout)
        said = [line for line in result.stderr.splitlines() if line.startswith("warning: ")]
        assert (len(said) == 1 and why in said[0]) if why else said == []
    assert done["name"] == "Finished already" and held["external_id"] == "44" and plane.comments == {}


def test_a_filed_as_line_naming_several_takes_the_first_work_item_and_warns_about_the_rest() -> None:
    plane = FakePlane()
    first = plane.filed("Exports are slow", "<p>As I filed it.</p>")
    second = plane.filed("Exports time out", "<p>The same thing.</p>")
    result = run(plane, naming("Make exports fast.\nFiled as: #41, PROJ-1, PROJ-2"), **CONFIGURED)
    assert result.returncode == 0, result.stderr
    assert first["external_id"] == "./gate:export" and len(plane.items) == len(LEDGER) + 1
    assert second["name"] == "Exports time out" and "external_id" not in second and second["id"] not in plane.comments
    (warning,) = [line for line in result.stderr.splitlines() if line.startswith("warning: ")]
    assert "./gate:export" in warning and "also names PROJ-2; only the first, PROJ-1, is taken over" in warning
    again = run(plane, naming("Make exports fast.\nFiled as: #41, PROJ-1, PROJ-2"), **CONFIGURED)
    assert plane.writes == [] and "warning:" not in again.stderr  # said once, when the work item was taken


def test_two_items_naming_one_work_item_take_it_once() -> None:
    plane = FakePlane()
    theirs = plane.filed("Exports are slow", "<p>As I filed it.</p>")
    both = [dict(i, body="Filed as: PROJ-1") if i["kind"] == "gate" else i for i in LEDGER]
    result = run(plane, both, **CONFIGURED)
    assert result.returncode == 0, result.stderr
    assert theirs["external_id"] == "./gate:sign-in" and len(plane.items) == len(LEDGER) + 1 - 1
    assert json.loads(result.stdout)["adopted"] == 1 and len(plane.comments[theirs["id"]]) == 1


def test_a_take_over_that_plane_refuses_is_tried_again_and_the_comment_is_written_once() -> None:
    plane = FakePlane()
    theirs = plane.filed("Exports are slow", "<p>As I filed it.</p>")
    plane.unwanted = "export"
    refused = run(plane, naming("Filed as: PROJ-1"), **CONFIGURED)
    assert refused.returncode == 4 and "./gate:export" in refused.stderr
    assert theirs["name"] == "Exports are slow" and len(plane.items) == len(LEDGER)  # not taken, and no second one made
    plane.unwanted = ""
    healed = run(plane, naming("Filed as: PROJ-1"), **CONFIGURED)
    assert healed.returncode == 0, healed.stderr
    assert theirs["external_id"] == "./gate:export" and len(plane.comments[theirs["id"]]) == 1


def test_a_second_run_over_the_same_items_writes_nothing() -> None:
    plane = mirrored()
    result = run(plane, LEDGER, **CONFIGURED)
    assert result.returncode == 0, result.stderr
    assert plane.writes == []
    assert json.loads(result.stdout) == {"waiting for a later run": 0}


def test_only_what_differs_is_written_and_a_persons_label_stays() -> None:
    plane = mirrored()
    theirs = {"id": "label-theirs", "name": "customer", "color": "#000000"}
    plane.labels.append(theirs)
    plane.by_name()["export"]["labels"].append("label-theirs")
    moved = [dict(i, state="shipped") if i["key"] == "gate:export" else i for i in LEDGER]
    run(plane, moved, **CONFIGURED)
    row = plane.by_name()["export"]
    assert plane.writes == [f"PATCH work-items/{row['id']}/"]
    assert row["state"] == "state-completed" and "customer" in plane.names(row)


def test_a_blocker_that_is_gone_is_removed() -> None:
    plane = mirrored()
    freed = [dict(i, depends_on=[]) if i["key"] == "gate:share" else i for i in LEDGER]
    run(plane, freed, **CONFIGURED)
    share = plane.by_name()["share"]
    assert plane.blocked_by[share["id"]] == [] and "blocked" not in plane.names(share)
    run(plane, freed, **CONFIGURED)
    assert plane.writes == []


def test_an_item_gone_is_cancelled_and_a_question_gone_is_completed() -> None:
    plane = mirrored()
    run(plane, [i for i in LEDGER if i["key"] not in {"gate:share", "question:which-county"}], **CONFIGURED)
    rows = plane.by_name()
    assert rows["share"]["state"] == "state-cancelled" and rows["which-county"]["state"] == "state-completed"
    assert len(plane.writes) == 2


def test_each_project_folder_keeps_to_its_own_work_items() -> None:
    plane = mirrored()
    run(plane, [item("gate:sign-in", "ready")], "--project", "apps/web", **CONFIGURED)
    theirs = [r for r in plane.items.values() if r["external_id"] == "apps/web/gate:sign-in"]
    assert len(theirs) == 1 and plane.names(theirs[0]) == ["kind:gate", "project:apps/web"]
    assert plane.by_name()["launch"]["state"] == "state-started"  # the root project's items were not retired
    run(plane, LEDGER, **CONFIGURED)
    assert plane.writes == [] and theirs[0]["state"] == "state-unstarted"


def test_a_dry_run_and_an_empty_list_write_nothing() -> None:
    plane = FakePlane()
    dry = run(plane, LEDGER, "--dry-run", **CONFIGURED)
    assert dry.returncode == 0, dry.stderr
    assert plane.writes == [] and dry.stderr.count("DRY POST work-items/") == len(LEDGER)
    empty = run(plane, [], **CONFIGURED)
    assert "no items" in empty.stdout and plane.calls == 0


QUOTING = "What it is.\nProved by `curl -s example.com | grep ok`.\nAnd by reading the page.\n\nWhy it matters."


def quoting(body: str) -> list[dict]:
    return [dict(i, body=body) if i["key"] == "gate:export" else i for i in LEDGER]


def test_text_the_firewall_refuses_is_written_escaped_and_nothing_is_left_out() -> None:
    plane = FakePlane()
    plane.firewall = "curl -s"
    result = run(plane, quoting(QUOTING), **CONFIGURED)
    assert result.returncode == 0 and "warning:" not in result.stderr, result.stderr
    stored = plane.by_name()["export"]["description_html"]
    assert "curl -s" not in stored and "(ledger rev " in stored  # the line that finds it again is not escaped
    shown = html.unescape(stored)  # what Plane's editor shows
    assert "curl -s" in shown and "left out" not in shown and "And by reading the page." in shown
    assert "<code>" in stored and "<br>" in stored  # the tags are kept as tags
    said = json.loads(result.stdout)
    assert said["written escaped"] == 1 and "firewall questions" not in said and "text withheld" not in said
    assert plane.turned_away == 1  # the first try only: no question was put to the firewall
    again = run(plane, quoting(QUOTING), **CONFIGURED)
    assert again.returncode == 0 and plane.writes == [] and again.stderr == ""  # Plane's copy is current


def test_a_work_item_still_showing_an_old_left_out_notice_is_written_again_once() -> None:
    plane = FakePlane()
    plane.firewall = "curl -s"
    assert run(plane, quoting(QUOTING), **CONFIGURED).returncode == 0
    row = plane.by_name()["export"]
    footer = row["description_html"][row["description_html"].index("<p><em>Mirrored") :]
    row["description_html"] = "<p>What it is.<br>(One line is left out here: Plane's firewall refuses it.)</p>" + footer
    result = run(plane, quoting(QUOTING), **CONFIGURED)
    assert result.returncode == 0, result.stderr
    assert "curl -s" in html.unescape(row["description_html"]) and json.loads(result.stdout)["written escaped"] == 1
    again = run(plane, quoting(QUOTING), **CONFIGURED)
    assert again.returncode == 0 and plane.writes == []


def test_a_take_over_whose_filed_text_the_firewall_refuses_keeps_it_in_an_escaped_comment() -> None:
    plane = FakePlane()
    plane.firewall = "curl -s"
    theirs = plane.filed("Exports are slow", "<p>Run <code>curl -s example.com</code> &amp; wait.</p>")
    result = run(plane, naming("Make exports fast.\n\nFiled as: PROJ-1"), **CONFIGURED)
    assert result.returncode == 0 and "warning:" not in result.stderr, result.stderr
    assert theirs["external_id"] == "./gate:export" and len(plane.items) == len(LEDGER)
    (comment,) = plane.comments[theirs["id"]]
    assert "curl -s" not in comment["comment_html"] and "Taken over by the ledger's item" in comment["comment_html"]
    assert "<p>Run <code>curl -s example.com</code> & wait.</p>" in html.unescape(comment["comment_html"])
    said = json.loads(result.stdout)
    assert said["adopted"] == 1 and said["written escaped"] == 1


def test_only_the_lines_the_firewall_refuses_are_left_out_and_the_run_goes_on() -> None:
    plane = FakePlane()
    plane.firewall, plane.reads_escapes = "curl -s", True
    result = run(plane, quoting(QUOTING), **CONFIGURED)
    assert result.returncode == 0, result.stderr
    rows = plane.by_name()
    assert sorted(rows) == sorted(i["title"] for i in LEDGER)  # the item after the refused one was still written
    text = rows["export"]["description_html"]
    assert "What it is.<br>(A line is left out here" in text and "<br>And by reading the page.</p>" in text
    assert "<p>Why it matters.</p>" in text and "curl" not in text and "ledger rev " in text
    assert plane.blocked_by[rows["share"]["id"]] == [rows["export"]["id"]]
    warning = [line for line in result.stderr.splitlines() if line.startswith("warning: ")]
    assert len(warning) == 1 and "./gate:export" in warning[0] and "marks where line 2 was" in warning[0]
    assert "Attention Required! | Cloudflare" in warning[0] and "ray-1" in warning[0] and "<html" not in warning[0]
    said = json.loads(result.stdout)
    assert said["shown with lines left out"] == 1 and "text withheld" not in said
    assert said["firewall questions"] == plane.writes.count(f"PATCH work-items/{'0' * 8}-0000-0000-0000-{'0' * 12}/")
    assert plane.turned_away <= 6  # the first try, the two escaped tries, and the halves that held the line
    again = run(plane, quoting(QUOTING), **CONFIGURED)
    assert again.returncode == 0 and plane.writes == [] and again.stderr == ""  # not tried again until the text changes


def test_a_text_with_more_refused_lines_than_it_may_ask_about_is_withheld_whole() -> None:
    plane = FakePlane()
    plane.firewall, plane.reads_escapes = "curl -s", True
    result = run(plane, quoting("\n".join(f"Step {n}: `curl -s example.com/{n}`" for n in range(40))), **CONFIGURED)
    assert result.returncode == 0, result.stderr
    text = plane.by_name()["export"]["description_html"]
    assert "firewall refused this item's text" in text and "curl" not in text and "ledger rev " in text
    assert 'href="https://github.com/example/repo/tree/HEAD/"' in text
    said = json.loads(result.stdout)
    assert said["text withheld"] == 1 and said["firewall questions"] == 20 and "shown with lines left out" not in said
    assert len([line for line in result.stderr.splitlines() if line.startswith("warning: ")]) == 1


def test_questions_to_the_firewall_stop_at_the_runs_limit() -> None:
    plane = FakePlane()
    plane.firewall, plane.reads_escapes = "curl -s", True
    many = "\n".join(f"Step {n}: `curl -s example.com/{n}`" for n in range(40))
    result = run(plane, [dict(i, body=many) for i in LEDGER], **CONFIGURED)
    assert result.returncode == 0, result.stderr
    said = json.loads(result.stdout)
    assert said["firewall questions"] == 60 and said["text withheld"] == len(LEDGER)


def test_a_question_the_firewall_answers_oddly_withholds_the_text() -> None:
    plane = FakePlane()
    plane.firewall, plane.reads_escapes = "curl -s", True
    plane.odd_questions = True
    result = run(plane, quoting(QUOTING), **CONFIGURED)
    assert result.returncode == 0, result.stderr
    assert "firewall refused this item's text" in plane.by_name()["export"]["description_html"]
    assert json.loads(result.stdout)["firewall questions"] == 1


def test_a_gateways_error_page_is_a_refusal_and_the_text_is_not_withheld_for_it() -> None:
    plane = FakePlane()
    plane.firewall, plane.page_status = "curl -s", 502
    result = run(plane, quoting("Proved by `curl -s example.com`."), **CONFIGURED)
    assert result.returncode == 4 and "export" not in plane.by_name()
    assert "refused: ./gate:export: POST work-items/: 502 a page instead of Plane's reply" in result.stderr
    assert "warning: " not in result.stderr and plane.writes.count("POST work-items/") == len(LEDGER)  # one try each


def test_an_item_plane_refuses_is_named_and_the_others_are_still_written() -> None:
    plane = FakePlane()
    plane.unwanted = "export"
    result = run(plane, LEDGER, **CONFIGURED)
    assert result.returncode == 4
    assert sorted(plane.by_name()) == sorted(i["title"] for i in LEDGER if i["title"] != "export")
    refused = [line for line in result.stderr.splitlines() if line.startswith("refused: ")]
    assert len(refused) == 1 and "./gate:export" in refused[0] and "POST work-items/: 400" in refused[0]
    assert json.loads(result.stdout)["refused"] == 1 and json.loads(result.stdout)["created"] == len(LEDGER) - 1
    plane.unwanted = ""
    healed = run(plane, LEDGER, **CONFIGURED)
    assert healed.returncode == 0 and plane.writes[0] == "POST work-items/"
    rows = plane.by_name()
    assert plane.blocked_by[rows["share"]["id"]] == [rows["export"]["id"]]


def test_a_read_plane_does_not_answer_is_asked_again_and_the_run_goes_through() -> None:
    plane = FakePlane()
    plane.unanswered = {"GET": 2}
    result = run(plane, LEDGER, **CONFIGURED)
    assert result.returncode == 0, result.stderr
    assert len(plane.items) == len(LEDGER) and json.loads(result.stdout)["created"] == len(LEDGER)


def test_a_read_never_answered_is_given_up_on_and_a_write_not_answered_is_not_sent_twice() -> None:
    plane = FakePlane()
    plane.unanswered = {"GET": 3}
    result = run(plane, LEDGER, **CONFIGURED)
    assert result.returncode == 4 and "reading the Plane project" in result.stderr
    assert "could not be reached" in result.stderr and plane.calls == 3 and plane.items == {}
    plane.unanswered = {"POST": 1}
    result = run(plane, LEDGER[:1], **CONFIGURED)
    assert result.returncode == 4 and "could not be reached" in result.stderr
    assert plane.writes.count("POST labels/") == 1  # the write that got no answer was not repeated


def test_a_project_that_cannot_be_read_is_reported_and_nothing_is_written() -> None:
    plane = FakePlane()
    result = run(plane, LEDGER, **(CONFIGURED | {"PLANE_API_KEY": "wrong"}))
    assert result.returncode == 4 and plane.writes == [] and result.stdout == ""
    assert "refused: reading the Plane project: GET work-items/: 403" in result.stderr
    gone = run(plane, LEDGER, **(CONFIGURED | {"PLANE_BASE_URL": "http://127.0.0.1:1"}))
    assert gone.returncode == 4 and "could not be reached" in gone.stderr


if __name__ == "__main__":
    for name, test in sorted(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
            print(f"caught  {name}")
