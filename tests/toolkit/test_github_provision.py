"""github_provision.py against a gh that keeps state, fed the manifest the engine really generates: --check
reports and writes nothing, applying makes the repository match, a second apply writes nothing, drift is put
right, and a piece GitHub refuses is reported while the rest is still done.
Run: python -m pytest -q test_github_provision.py   (or: python test_github_provision.py)"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ENGINE = ROOT / "plugins" / "greenfield" / "engine"
SCRIPT = ENGINE / "toolkit" / "github_provision.py"


class Repo:
    """A project generated from the largest fixture, beside a fake gh and its state."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="provision-"))
        self.project = self.dir / "billing"
        intake = ROOT / "tests" / "fixtures" / "billing.json"
        engine = [sys.executable, str(ENGINE / "scaffold.py"), "--intake", str(intake), "--dest", str(self.project)]
        subprocess.run(engine, capture_output=True, text=True, check=True)
        self.manifest = tomllib.loads((self.project / ".github" / "provision.toml").read_text())
        (self.dir / "bin").mkdir()
        shutil.copy(HERE / "fake_gh.py", self.dir / "bin" / "gh")
        (self.dir / "bin" / "gh").chmod(0o755)
        self.state, self.log = self.dir / "state.json", self.dir / "writes.log"

    def run(self, *extra: str, refuse: str = "") -> subprocess.CompletedProcess[str]:
        self.log.write_text("")
        env = dict(
            os.environ,
            PATH=f"{self.dir / 'bin'}:{os.environ['PATH']}",
            FAKEGH_STATE=str(self.state),
            FAKEGH_WRITES=str(self.log),
            FAKEGH_REFUSE=refuse,
        )
        script = [sys.executable, str(SCRIPT), *extra]
        return subprocess.run(script, env=env, cwd=self.project, capture_output=True, text=True, timeout=60, check=False)

    def writes(self) -> list[str]:
        return self.log.read_text().splitlines()

    def github(self) -> dict:
        return json.loads(self.state.read_text())

    def expected(self) -> int:
        m = self.manifest
        return len(m["label"]) + len(m["ruleset"]) + len(m["environment"]) + len(m["variables"])


def summary(result: subprocess.CompletedProcess[str]) -> dict:
    return json.loads(result.stdout.splitlines()[-1])


def test_check_reports_every_difference_and_writes_nothing() -> None:
    repo = Repo()
    result = repo.run("--check")
    assert result.returncode == 1
    assert summary(result) == {"differences": repo.expected(), "problems": 0, "checked_only": True}
    assert repo.writes() == []
    assert "differs  label needs-triage: missing" in result.stdout
    assert "by hand  Auto-close issues with merged linked pull requests: off" in result.stdout


def test_apply_makes_the_repository_match_and_a_second_apply_writes_nothing() -> None:
    repo = Repo()
    first = repo.run()
    assert first.returncode == 0, first.stderr
    assert len(repo.writes()) == repo.expected()
    github = repo.github()
    assert {"needs-triage", "source:sentry", "source:railway", "ledger"} <= set(github["labels"])
    assert github["environments"] == ["staging", "production"]
    assert github["variables"]["LEDGER_ISSUES"] == "false"
    (rule,) = github["rulesets"].values()
    by_type = {r["type"]: r.get("parameters", {}) for r in rule["rules"]}
    assert by_type["required_status_checks"]["required_status_checks"] == [{"context": "check"}]
    assert by_type["pull_request"]["required_approving_review_count"] == 0
    assert rule["conditions"]["ref_name"]["include"] == ["~DEFAULT_BRANCH"] and rule["enforcement"] == "active"
    again = repo.run()
    assert again.returncode == 0 and repo.writes() == []
    assert repo.run("--check").returncode == 0


def test_the_required_check_is_a_job_the_generated_workflow_has() -> None:
    repo = Repo()
    workflow = (repo.project / ".github" / "workflows" / "ci.yml").read_text()
    for name in repo.manifest["ruleset"][0]["required_checks"]:
        assert f"\njobs:\n  {name}:\n" in workflow, name


def test_drift_is_reported_and_put_right() -> None:
    repo = Repo()
    repo.run()
    github = repo.github()
    github["labels"]["needs-triage"]["color"] = "000000"
    github["variables"]["HARNESS_MODEL"] = "true"
    rule = next(iter(github["rulesets"].values()))
    rule["rules"] = [r for r in rule["rules"] if r["type"] != "required_status_checks"]
    repo.state.write_text(json.dumps(github))
    check = repo.run("--check")
    assert check.returncode == 1 and summary(check)["differences"] == 3
    assert "variable HARNESS_MODEL: 'true', wanted 'false'" in check.stdout
    assert repo.run().returncode == 0 and len(repo.writes()) == 3
    assert repo.run("--check").returncode == 0


def test_a_piece_github_refuses_is_reported_and_the_rest_still_applies() -> None:
    repo = Repo()
    result = repo.run(refuse="rulesets")
    assert result.returncode == 2
    assert "problem  branch rules could not be read" in result.stderr
    github = repo.github()
    assert "needs-triage" in github["labels"] and github["environments"] and not github["rulesets"]


if __name__ == "__main__":
    for name, test in sorted(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
            print(f"caught  {name}")
