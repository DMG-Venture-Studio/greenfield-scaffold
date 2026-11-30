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

    def run(self, items: list[dict], *extra: str) -> subprocess.CompletedProcess[str]:
        (self.dir / "items.jsonl").write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items))
        self.log.write_text("")
        env = dict(
            os.environ,
            PATH=f"{self.dir}:{os.environ['PATH']}",
            FAKEGH_STATE=str(self.state),
            FAKEGH_WRITES=str(self.log),
            GITHUB_REPOSITORY="example/repo",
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


def test_the_caps_hold_back_what_is_over_them_for_a_later_run() -> None:
    repo = Repo()
    first = repo.run(LEDGER, "--max-new", "2")
    assert json.loads(first.stdout)["waiting for a later run"] == 4 and len(repo.issues()) == 2
    repo.run(LEDGER)
    assert len(repo.issues()) == len(LEDGER)
    emptied = repo.run(LEDGER[:1], "--max-close", "1")
    assert json.loads(emptied.stdout)["waiting for a later run"] == 2  # the two shipped ones are already closed


def test_the_engine_lists_every_label_the_mirror_puts_on_an_issue() -> None:
    sys.path.insert(0, str(ENGINE))
    import delivery  # noqa: PLC0415

    listed = {name for name, _, _ in delivery.MIRROR_LABELS}
    used = {label for i in mirrored().issues().values() for label in i["labels"]}
    assert used <= listed, used - listed


if __name__ == "__main__":
    for name, test in sorted(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
            print(f"caught  {name}")
