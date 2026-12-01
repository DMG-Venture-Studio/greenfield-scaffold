"""mirror_run.py against a gh that keeps state and a stand-in for Plane: whatever a target does, the run ends
green, says what went wrong as a warning and in one issue, and the next clean run closes that issue.
Run: python -m pytest -q test_mirror_run.py   (or: python test_mirror_run.py)"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_plane_mirror import CONFIGURED, LEDGER, FakePlane, item  # noqa: E402

SCRIPT = HERE.parents[1] / "plugins" / "greenfield" / "engine" / "toolkit" / "mirror_run.py"
EMITTER = "scripts/serial-build/gate-items.sh"
RUN_URL = "https://github.com/example/repo/actions/runs/77"


class Repo:
    """A git repository with one project in a sub-folder, a fake gh on PATH, and a Plane that keeps state."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="mirror-run-"))
        self.bin = Path(tempfile.mkdtemp(prefix="mirror-run-bin-"))
        shutil.copy(HERE / "fake_gh.py", self.bin / "gh")
        (self.bin / "gh").chmod(0o755)
        self.state, self.log = self.bin / "state.json", self.bin / "writes.log"
        self.plane = FakePlane()
        project = self.dir / "pipeline"
        (project / ".claude").mkdir(parents=True)
        (project / ".claude" / "serial-build.json").write_text('{"version": 1}\n')
        (project / EMITTER).parent.mkdir(parents=True)
        # The stand-in emitter prints the file the test wrote, or fails when the test removed it.
        (project / EMITTER).write_text('cat "$1/items.jsonl"\n')
        self.ledger(LEDGER)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=self.dir, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.dir, check=True)

    def ledger(self, items: list[dict]) -> None:
        (self.dir / "pipeline" / "items.jsonl").write_text("".join(json.dumps(i) + "\n" for i in items))

    def run(self, *extra: str, **env_extra: str) -> subprocess.CompletedProcess[str]:
        self.log.write_text("")
        self.plane.calls, self.plane.writes = 0, []
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PLANE_", "GITHUB_", "PM_"))} | {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "FAKEGH_STATE": str(self.state),
            "FAKEGH_WRITES": str(self.log),
            "GITHUB_REPOSITORY": "example/repo",
            "GITHUB_RUN_ID": "77",
            "PLANE_BASE_URL": self.plane.url,
        }
        script = [sys.executable, str(SCRIPT), *extra]
        return subprocess.run(
            script, env=env | CONFIGURED | env_extra, cwd=self.dir, capture_output=True, text=True, timeout=120, check=False
        )

    def gh_writes(self) -> list[str]:
        return self.log.read_text().splitlines()

    def issues(self) -> list[dict]:
        return list(json.loads(self.state.read_text())["issues"].values()) if self.state.exists() else []

    def attention(self) -> list[dict]:
        return [i for i in self.issues() if "mirror-attention" in i["labels"]]


def warnings(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.startswith("::warning ")]


def test_a_clean_run_writes_both_targets_and_opens_no_issue() -> None:
    repo = Repo()
    result = repo.run()
    assert result.returncode == 0, result.stderr
    assert len(repo.issues()) == len(LEDGER) and len(repo.plane.items) == len(LEDGER)
    assert all("project:pipeline" in i["labels"] for i in repo.issues())
    assert warnings(result) == [] and repo.attention() == []
    again = repo.run()
    assert again.returncode == 0 and repo.gh_writes() == [] and repo.plane.writes == []


def test_a_refused_item_leaves_the_run_green_with_one_issue_that_the_next_clean_run_closes() -> None:
    repo = Repo()
    repo.plane.unwanted = "export"
    result = repo.run()
    assert result.returncode == 0, result.stderr
    assert len(repo.plane.items) == len(LEDGER) - 1  # the items after the refused one were still written
    assert len(repo.issues()) == len(LEDGER) + 1  # GitHub's mirror was not held up by Plane's refusal
    (issue,) = repo.attention()
    assert "Plane, pipeline: pipeline/gate:export: POST work-items/: 400" in issue["body"] and RUN_URL in issue["body"]
    assert len(warnings(result)) == 1 and "pipeline/gate:export" in warnings(result)[0]
    same = repo.run()
    assert same.returncode == 0 and repo.gh_writes() == []  # the open issue already says it
    repo.plane.unwanted = ""
    healed = repo.run()
    assert healed.returncode == 0 and warnings(healed) == []
    (issue,) = repo.attention()
    assert issue["closed"] and RUN_URL in issue["comments"][-1]


def test_text_the_firewall_refuses_is_a_warning_and_not_an_issue() -> None:
    repo = Repo()
    repo.plane.firewall, repo.plane.reads_escapes = "curl -s", True  # escaping does not help, so a line is left out
    repo.ledger([dict(i, body="Proved by `curl -s example.com`.") if i["key"] == "gate:export" else i for i in LEDGER])
    result = repo.run()
    assert result.returncode == 0, result.stderr
    assert len(warnings(result)) == 1 and "ray-1" in warnings(result)[0] and repo.attention() == []
    assert len(repo.plane.items) == len(LEDGER)


def test_a_ledger_that_cannot_be_printed_or_is_empty_writes_nothing_and_says_so() -> None:
    repo = Repo()
    assert repo.run().returncode == 0
    (repo.dir / "pipeline" / "items.jsonl").unlink()
    broken = repo.run()
    assert broken.returncode == 0 and repo.plane.calls == 0
    assert repo.gh_writes()[-1].startswith("issue create") and len(repo.gh_writes()) == 2  # the label, then the issue
    assert "its ledger could not be printed" in repo.attention()[0]["body"]
    repo.ledger([])
    empty = repo.run()
    assert empty.returncode == 0 and repo.plane.calls == 0
    assert "its ledger printed no items" in repo.attention()[0]["body"] and len(repo.attention()) == 1


def test_items_the_github_mirror_refuses_are_not_given_to_plane_either() -> None:
    repo = Repo()
    more = [item(f"gate:later-{n}", "planned", parent="stage:launch") for n in range(6)]
    repo.ledger(LEDGER + more)
    assert repo.run().returncode == 0
    repo.ledger(LEDGER[:1])  # most of the ledger gone at once: what a missing file looks like
    result = repo.run()
    assert result.returncode == 0 and repo.plane.calls == 0
    assert "refusing to close" in repo.attention()[0]["body"]
    assert sum(1 for i in repo.issues() if i["closed"]) == 1  # only the gate that had shipped; nothing was closed


def test_github_refusing_does_not_stop_plane_and_the_run_is_still_green() -> None:
    repo = Repo()
    result = repo.run(FAKEGH_REFUSE="create")
    assert result.returncode == 0, result.stderr
    assert repo.issues() == [] and len(repo.plane.items) == len(LEDGER)
    said = warnings(result)
    assert len(said) == 2 and "GitHub issues, pipeline" in said[0] and "attention issue could not be written" in said[1]


def test_a_dry_run_writes_nothing_anywhere() -> None:
    repo = Repo()
    result = repo.run("--dry-run")
    assert result.returncode == 0, result.stderr
    assert repo.gh_writes() == [] and repo.plane.writes == [] and "DRY POST work-items/" in result.stderr


if __name__ == "__main__":
    for name, test in sorted(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
            print(f"caught  {name}")
