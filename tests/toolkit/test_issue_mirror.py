"""issue_mirror.py against a gh that keeps state: a second run writes nothing, each kind of drift is put right,
and an empty or unreadable items file writes nothing at all.
Run: python -m pytest -q test_issue_mirror.py   (or: python test_issue_mirror.py)"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parents[1] / "plugins" / "greenfield" / "engine"
SCRIPT = ENGINE / "toolkit" / "issue_mirror.py"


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
        "fields": {"acceptance": None, "stage": None},
        "links": [{"label": "Design", "path": "docs/design.md"}] if kind == "stage" else [],
        "body": body or f"What {name} is.",
    }


# A stage in another script, a key with "--" in it, a shipped gate with no known parent, and a dependency.
LEDGER = [
    item("stage:最初の一歩", "active"),
    item("gate:sign-in", "shipped"),
    item("gate:sign-up", "shipped", parent="stage:最初の一歩"),
    item("gate:add--entry", "active", parent="stage:最初の一歩"),
    item("gate:export", "ready", parent="stage:最初の一歩", depends_on=("gate:add--entry",)),
    item("gate:share", "planned", parent="stage:最初の一歩", depends_on=("gate:export", "gate:add--entry")),
]


class Repo:
    """A temporary folder holding the fake gh, its state, and an items file."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="mirror-"))
        shutil.copy(HERE / "fake_gh.py", self.dir / "gh")
        (self.dir / "gh").chmod(0o755)
        self.state, self.log = self.dir / "state.json", self.dir / "writes.log"

    def seed(self, *issues: dict) -> None:
        """Put issues on GitHub as other hands left them, numbered from 1."""
        blank = {"closed": False, "reason": "", "labels": [], "parent": None, "blocked_by": [], "comments": []}
        rows = {str(n): blank | issue | {"number": n} for n, issue in enumerate(issues, 1)}
        empty = {"labels": {}, "issues": rows, "rulesets": {}, "environments": [], "variables": {}, "board": {}}
        for row in rows.values():
            empty["labels"] |= {name: {"color": "ededed", "description": ""} for name in row["labels"]}
        self.state.write_text(json.dumps(empty))

    def run(self, items: list[dict], *extra: str, **env_extra: str) -> subprocess.CompletedProcess[str]:
        (self.dir / "items.jsonl").write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items))
        self.log.write_text("")
        env = dict(
            os.environ,
            PATH=f"{self.dir}:{os.environ['PATH']}",
            FAKEGH_STATE=str(self.state),
            FAKEGH_WRITES=str(self.log),
            GITHUB_REPOSITORY="example/repo",
            **env_extra,
        )
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(self.dir / "items.jsonl"), *extra],
            env=env,
            cwd=self.dir,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def writes(self) -> list[str]:
        return self.log.read_text().splitlines()

    def issues(self) -> dict[str, dict]:
        return {i["title"]: i for i in json.loads(self.state.read_text())["issues"].values()}

    def by_number(self) -> dict[int, dict]:
        return {i["number"]: i for i in json.loads(self.state.read_text())["issues"].values()}

    def board(self) -> dict[int, str]:
        rows = json.loads(self.state.read_text())["board"]
        return {int(url.rsplit("/", 1)[1]): row["status"] for url, row in rows.items()}

    def edit(self, which: str, **changes: object) -> None:
        state = json.loads(self.state.read_text())
        next(i for i in state["issues"].values() if i["title"] == which).update(changes)
        self.state.write_text(json.dumps(state))


def mirrored() -> Repo:
    repo = Repo()
    result = repo.run(LEDGER)
    assert result.returncode == 0, result.stderr
    return repo


def test_first_run_opens_one_issue_per_item_with_parents_and_blockers() -> None:
    issues = mirrored().issues()
    assert sorted(issues) == sorted(i["title"] for i in LEDGER)
    stage, entry, export, share = (issues[t] for t in ("最初の一歩", "add--entry", "export", "share"))
    assert {i["parent"] for i in (entry, export, share)} == {stage["number"]}
    assert export["blocked_by"] == [entry["number"]]
    assert share["blocked_by"] == sorted([entry["number"], export["number"]])
    assert sorted(share["labels"]) == ["kind:gate", "ledger", "state:planned"]
    assert "/blob/HEAD/docs/design.md" in stage["body"]
    assert "key=gate%3Aadd--entry -->" in entry["body"]


def test_a_shipped_item_is_closed_as_completed_and_its_missing_parent_left_alone() -> None:
    repo = mirrored()
    shipped, with_stage = repo.issues()["sign-in"], repo.issues()["sign-up"]
    assert shipped["closed"] and shipped["reason"] == "COMPLETED" and shipped["parent"] is None
    assert with_stage["closed"] and with_stage["parent"] == repo.issues()["最初の一歩"]["number"]
    repo.edit("sign-in", parent=1)
    assert repo.run(LEDGER).returncode == 0
    assert repo.writes() == []  # parent null on a shipped gate means unknown, never "remove the parent"


def test_a_second_run_over_the_same_items_writes_nothing() -> None:
    repo = mirrored()
    result = repo.run(LEDGER)
    assert result.returncode == 0, result.stderr
    assert repo.writes() == []
    assert json.loads(result.stdout) == {"waiting for a later run": 0}


def test_an_item_a_person_closed_is_reopened_with_a_comment() -> None:
    repo = mirrored()
    repo.edit("export", closed=True, reason="NOT_PLANNED")
    repo.run(LEDGER)
    export = repo.issues()["export"]
    assert not export["closed"] and "the ledger is the source" in export["comments"][-1]
    assert [w.split()[:2] for w in repo.writes()] == [["issue", "reopen"]]


def test_an_item_gone_from_the_ledger_is_closed_as_not_planned() -> None:
    repo = mirrored()
    repo.run([i for i in LEDGER if i["key"] != "gate:share"])
    share = repo.issues()["share"]
    assert share["closed"] and share["reason"] == "NOT_PLANNED"
    assert len(repo.writes()) == 1


def test_only_what_differs_is_written_and_other_peoples_fields_are_left() -> None:
    repo = mirrored()
    repo.edit("export", labels=["ledger", "kind:gate", "state:ready", "priority:high"], title="Export (edited)")
    moved = [dict(i, state="active", depends_on=[]) if i["key"] == "gate:export" else i for i in LEDGER]
    repo.run(moved)
    (write,) = repo.writes()
    assert "--title export" in write and "--add-label state:active" in write and "--remove-label state:ready" in write
    assert "--remove-blocked-by" in write and "--body-file" not in write
    assert "priority:high" in repo.issues()["export"]["labels"]


def test_an_empty_items_file_lists_nothing_and_writes_nothing() -> None:
    repo = mirrored()
    repo.state.unlink()  # any gh call now would recreate the state file
    result = repo.run([])
    assert result.returncode == 0 and "no items" in result.stdout
    assert not repo.state.exists() and repo.writes() == []


def test_an_unknown_contract_version_stops_before_anything_is_written() -> None:
    repo = mirrored()
    result = repo.run([*LEDGER[:2], dict(LEDGER[2], v=2)])
    assert result.returncode != 0 and "contract version 2" in result.stderr
    assert repo.writes() == []


def test_a_dry_run_writes_nothing() -> None:
    repo = Repo()
    result = repo.run(LEDGER, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert not repo.state.exists() or not json.loads(repo.state.read_text())["issues"]
    assert result.stderr.count("DRY gh issue create") == len(LEDGER)


def test_the_cap_on_new_issues_holds_the_rest_for_a_later_run() -> None:
    repo = Repo()
    first = repo.run(LEDGER, "--max-new", "2")
    assert json.loads(first.stdout)["waiting for a later run"] == 4 and len(repo.issues()) == 2
    repo.run(LEDGER)
    assert len(repo.issues()) == len(LEDGER)


def test_too_many_items_leaving_at_once_stops_the_run_before_any_write() -> None:
    repo = mirrored()
    emptied = repo.run(LEDGER[:1], "--max-close", "2")  # three open gates would close: a ledger gone missing?
    assert emptied.returncode == 3 and "refusing to close 3 issues" in emptied.stderr
    assert repo.writes() == [] and not repo.issues()["export"]["closed"]
    assert repo.run(LEDGER[:1], "--max-close", "3").returncode == 0  # a person who means it says so
    assert repo.issues()["export"]["closed"]


def test_the_engine_lists_every_label_the_mirror_puts_on_an_issue() -> None:
    sys.path.insert(0, str(ENGINE))
    import pm  # noqa: PLC0415

    listed = {name for name, _, _ in pm.MIRROR_LABELS}
    used = {label for i in mirrored().issues().values() for label in i["labels"]}
    assert used <= listed, used - listed


def test_each_project_in_a_repository_keeps_to_its_own_issues() -> None:
    repo = mirrored()  # the project at the repository root
    web = [item("stage:launch", "ready"), item("gate:sign-in", "ready", parent="stage:launch")]
    assert repo.run(web, "--project", "apps/web").returncode == 0
    made = [i for i in repo.by_number().values() if "project:apps/web" in i["labels"]]
    assert sorted(i["title"] for i in made) == ["launch", "sign-in"]  # its own sign-in, not the root's
    assert "/blob/HEAD/apps/web/docs/design.md" in next(i for i in made if i["title"] == "launch")["body"]
    assert all(not i["closed"] for i in made) and len(repo.by_number()) == len(LEDGER) + 2
    for items, extra in ((web, ("--project", "apps/web")), (LEDGER, ())):
        repo.run(items, *extra)
        assert repo.writes() == []  # neither project closes or rewrites the other's issues


OLD = "\n\n---\n<sub>Mirrored from `pipeline/docs/roadmap.md`.</sub>\n<!-- pm: pipeline/{kind}/{slug} -->"


def old(kind: str, slug: str, title: str, labels: list[str], text: str = "", **more: object) -> dict:
    body = (text or f"Old text of {slug}.") + OLD.format(kind=kind, slug=slug)
    return {"title": title, "body": body, "labels": labels, **more}


def forerunners() -> Repo:
    """A repository as this script's forerunner left it: old markers, old labels, a milestone-era vocabulary."""
    repo = Repo()
    repo.seed(
        old("gate", "fetch", "fetch: pull the county file", ["pm", "gate", "project:pipeline", "stage:run", "in-flight"]),
        old(
            "gate",
            "parse",
            "parse: read it",
            ["pm", "gate", "later", "project:pipeline", "stage:run", "help wanted"],
            text="**Stage:** `run`, in its Later list.\n\nWhat parse  is.",  # the same words the ledger still holds
        ),
        old("gate", "sign-in", "sign-in: I am signed in", ["pm", "gate", "project:pipeline"], closed=True, reason="COMPLETED"),
        old("gate", "dropped", "dropped: no longer wanted", ["pm", "gate", "project:pipeline", "stage:run"]),
        old("open", "which-county", "which-county: which one first?", ["pm", "open-question", "project:pipeline"]),
        old("open", "answered", "answered: was it this?", ["pm", "open-question", "project:pipeline"]),
        old("gate", "elsewhere", "elsewhere: another project's", ["pm", "gate", "project:other"]) | {
            "body": "x\n<!-- pm: other/gate/elsewhere -->"
        },
    )
    return repo


NOW = [
    item("stage:run", "active"),
    item("gate:fetch", "active", parent="stage:run"),
    item("gate:parse", "planned", parent="stage:run", depends_on=("gate:fetch",)),
    item("gate:sign-in", "shipped"),
    item("question:which-county", "open"),
]


def test_a_forerunners_issues_are_taken_over_in_place_never_duplicated() -> None:
    repo = forerunners()
    dry = repo.run(NOW, "--project", "pipeline", "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert dry.stderr.count("DRY gh issue create") == 1 and "--title run" in dry.stderr  # only the new stage
    assert repo.writes() == [] and len(repo.by_number()) == 7
    live = repo.run(NOW, "--project", "pipeline")
    assert live.returncode == 0, live.stderr
    after = repo.by_number()
    assert len(after) == 8 and after[8]["title"] == "run"  # the same seven issues, and the stage
    fetch, parse, shipped, dropped, asked, answered, other = (after[n] for n in range(1, 8))
    assert sorted(fetch["labels"]) == ["kind:gate", "ledger", "project:pipeline", "state:active"]
    assert "help wanted" in parse["labels"] and "later" not in parse["labels"] and parse["blocked_by"] == [1]
    assert "<!-- pm:" not in fetch["body"] and "<!-- ledger-item v1" in fetch["body"] and fetch["parent"] == 8
    assert shipped["closed"] and shipped["title"] == "sign-in: I am signed in"  # a fuller title is not shortened
    assert dropped["closed"] and dropped["reason"] == "NOT_PLANNED"
    assert answered["closed"] and answered["reason"] == "COMPLETED"  # a question that left was answered
    # Nothing a forerunner's issue said is lost: text the new body does not carry is kept as one comment,
    # and text it does carry is not repeated.
    assert "Old text of sign-in." in shipped["comments"][0] and "Old text of fetch." in fetch["comments"][0]
    assert parse["comments"] == []
    # Its closed leftovers answer to this script's labels from now on, and are otherwise as they were.
    assert sorted(dropped["labels"]) == ["kind:gate", "ledger", "project:pipeline"]
    assert sorted(answered["labels"]) == ["kind:question", "ledger", "project:pipeline"]
    assert "Old text of dropped." in dropped["body"] and "<!-- pm: pipeline/gate/dropped -->" in dropped["body"]
    assert not asked["closed"] and "kind:question" in asked["labels"]
    assert other["labels"] == ["pm", "gate", "project:other"] and not other["closed"]  # another project's: untouched
    repo.run(NOW, "--project", "pipeline")
    assert repo.writes() == []


def test_an_open_issue_an_items_filed_as_line_names_becomes_that_items_issue() -> None:
    repo = Repo()
    repo.seed(
        {"title": "Exports are slow", "body": "It takes a minute.", "labels": ["needs-triage", "customer"]},
        {"title": "An ordinary issue", "body": "Not in the queue.", "labels": ["bug"]},
        {"title": "Sharing is slow", "body": "Also a minute.", "labels": ["needs-triage"]},
    )
    items = [
        item("gate:fast-export", "ready", body="Make exports fast.\n\nFiled as: #1\n\nSee also #3."),
        item("gate:tidy", "ready", body="Asked for in #3, which is only a mention.\n  Filed as: #3"),
    ]
    result = repo.run(items)
    assert result.returncode == 0 and "warning:" not in result.stderr
    after = repo.by_number()
    assert len(after) == 4 and after[4]["title"] == "tidy"  # a mention takes nothing over, nor an indented line
    taken = after[1]
    assert taken["title"] == "fast-export" and "<!-- ledger-item v1" in taken["body"]
    assert "It takes a minute." in taken["comments"][0] and len(taken["comments"]) == 1
    assert sorted(taken["labels"]) == ["customer", "kind:gate", "ledger", "state:ready"]
    assert after[2]["labels"] == ["bug"] and after[2]["body"] == "Not in the queue."
    assert after[3]["title"] == "Sharing is slow" and after[3]["comments"] == []
    repo.run(items)
    assert repo.writes() == []


def test_a_filed_as_line_naming_several_takes_the_first_issue_and_warns_about_the_rest() -> None:
    repo = Repo()
    repo.seed(
        {"title": "Exports are slow", "body": "It takes a minute.", "labels": ["intake"]},
        {"title": "Exports time out", "body": "The same thing.", "labels": ["intake"]},
    )
    items = [item("gate:fast-export", "ready", body="Make exports fast.\nFiled as: PROJ-7, #1, #2")]
    result = repo.run(items)
    assert result.returncode == 0, result.stderr
    after = repo.by_number()
    assert len(after) == 2 and after[1]["title"] == "fast-export"
    assert after[2]["title"] == "Exports time out" and after[2]["comments"] == []  # named second: left as it was
    (warning,) = [line for line in result.stderr.splitlines() if line.startswith("warning: ")]
    assert "gate:fast-export" in warning and "also names #2; only the first, #1, is taken over" in warning
    again = repo.run(items)
    assert repo.writes() == [] and "warning:" not in again.stderr  # said once, when the issue was taken


def test_a_name_on_the_filed_as_line_that_neither_mirror_can_read_is_said_and_the_rest_still_read() -> None:
    repo = Repo()
    repo.seed({"title": "Exports are slow", "body": "It takes a minute.", "labels": ["intake"]})
    items = [item("gate:fast-export", "ready", body="Filed as: #9 (intake), PROJ 12, PROJ-7, #1,")]
    result = repo.run(items)
    assert result.returncode == 0, result.stderr
    assert len(repo.by_number()) == 1 and repo.by_number()[1]["title"] == "fast-export"
    said = [line for line in result.stderr.splitlines() if line.startswith("warning: ")]
    assert len(said) == 2 and "has '#9 (intake)', which is neither" in said[0] and "has 'PROJ 12'" in said[1]


def test_a_filed_as_line_naming_an_issue_that_cannot_be_taken_says_why_and_opens_a_new_one() -> None:
    repo = Repo()
    repo.seed({"title": "Fixed last week", "body": "Done with.", "labels": ["intake"], "closed": True})
    items = [
        item("gate:tidy", "ready", body="Filed as: #1"),
        item("gate:gone", "ready", body="Filed as: #99"),
    ]
    result = repo.run(items)
    assert result.returncode == 0, result.stderr
    after = repo.by_number()
    assert len(after) == 3 and after[1]["body"] == "Done with." and after[1]["comments"] == []
    said = [line for line in result.stderr.splitlines() if line.startswith("warning: ")]
    assert len(said) == 2 and "names #1, which is closed" in said[0]
    assert "names #99, which is not an issue in this repository" in said[1]
    again = [item("gate:late", "ready", body="Filed as: #2")]  # #2 is gate:tidy's own issue by now
    result = repo.run(items + again)
    assert "names #2, which is already an item's issue" in result.stderr and len(repo.by_number()) == 4


def test_the_runners_own_attention_issue_is_never_taken_over() -> None:
    repo = Repo()
    repo.seed({"title": "The ledger mirror needs attention", "body": "Plane refused.", "labels": ["mirror-attention"]})
    result = repo.run([item("gate:tidy", "ready", body="Filed as: #1")])
    assert result.returncode == 0, result.stderr
    after = repo.by_number()
    assert len(after) == 2 and after[1]["body"] == "Plane refused." and after[1]["comments"] == []
    assert "names #1, which is the mirror's own attention issue" in result.stderr


def test_an_issue_with_no_queue_label_is_taken_over_all_the_same() -> None:
    repo = Repo()
    repo.seed({"title": "A blank issue", "body": "Filed with no form.", "labels": ["bug"]})
    result = repo.run([item("gate:tidy", "ready", body="Filed as: #1")])
    assert result.returncode == 0 and "warning:" not in result.stderr, result.stderr
    (taken,) = repo.by_number().values()
    assert taken["title"] == "tidy" and "Filed with no form." in taken["comments"][0]
    assert sorted(taken["labels"]) == ["bug", "kind:gate", "ledger", "state:ready"]


def test_the_project_board_follows_the_items_only_with_its_own_token() -> None:
    repo = Repo()
    assert repo.run(LEDGER, PM_PROJECT="example/2").returncode == 0
    assert repo.board() == {}  # a Project named, but no token: not one call to it
    result = repo.run(LEDGER, PM_PROJECT="example/2", PM_PROJECT_TOKEN="board-token")
    assert result.returncode == 0, result.stderr
    titles = {i["number"]: i["title"] for i in repo.by_number().values()}
    status = {titles[number]: value for number, value in repo.board().items()}
    assert status["add--entry"] == "In Progress" and status["sign-in"] == "Done" and status["share"] == "Todo"
    repo.run(LEDGER, PM_PROJECT="example/2", PM_PROJECT_TOKEN="board-token")
    assert repo.writes() == []


if __name__ == "__main__":
    for name, test in sorted(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
            print(f"caught  {name}")
