"""adopt.py on a repository that already exists: --check reports and writes nothing, adopting writes the pieces,
a second run changes nothing, a manifest already there keeps what it holds, and what it writes is a manifest
github_provision.py can apply.
Run: python -m pytest -q test_adopt.py   (or: python test_adopt.py)"""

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
ENGINE = HERE.parents[1] / "plugins" / "greenfield" / "engine"
PIECES = {
    ".github/ISSUE_TEMPLATE/bug.yml",
    ".github/ISSUE_TEMPLATE/request.yml",
    ".github/provision.toml",
    ".github/workflows/ledger-issues.yml",
    ".github/workflows/release.yml",
    "tools/toolkit/github_provision.py",
    "tools/toolkit/issue_mirror.py",
    "tools/toolkit/mirror_run.py",
    "tools/toolkit/plane_firewall.py",
    "tools/toolkit/plane_mirror.py",
}


def existing_repo() -> Path:
    """A repository with one project in a sub-folder and files of its own."""
    repo = Path(tempfile.mkdtemp(prefix="adopt-")) / "repo"
    (repo / "pipeline" / ".claude").mkdir(parents=True)
    (repo / "pipeline" / ".claude" / "serial-build.json").write_text('{"version": 1}\n')
    (repo / "README.md").write_text("# Theirs\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    return repo


def adopt(repo: Path, *extra: str) -> tuple[int, dict]:
    script = [sys.executable, str(ENGINE / "adopt.py"), "--dest", str(repo), *extra]
    done = subprocess.run(script, capture_output=True, text=True, timeout=60, check=False)
    return done.returncode, json.loads(done.stdout)


def tree(repo: Path) -> dict[str, str]:
    files = [p for p in repo.rglob("*") if p.is_file() and ".git" not in p.relative_to(repo).parts]
    return {p.relative_to(repo).as_posix(): p.read_text() for p in files}


def test_check_reports_what_would_change_and_writes_nothing() -> None:
    repo = existing_repo()
    before = tree(repo)
    code, report = adopt(repo, "--check")
    assert code == 1 and set(report["changes"]) == PIECES and set(report["changes"].values()) == {"new"}
    assert tree(repo) == before
    assert report["projects"] == ["pipeline"]
    assert any("gate-items.sh --install pipeline" in note for note in report["notes"])


def test_adopting_writes_the_pieces_and_a_second_run_changes_nothing() -> None:
    repo = existing_repo()
    code, report = adopt(repo)
    assert code == 0 and set(report["changes"]) == PIECES
    assert tree(repo)["README.md"] == "# Theirs\n"
    manifest = tomllib.loads((repo / ".github" / "provision.toml").read_text())
    assert manifest["variables"] == {"LEDGER_ISSUES": "false"} and "ruleset" not in manifest
    assert {"needs-triage", "severity:1-crash", "ledger", "kind:question"} <= {x["name"] for x in manifest["label"]}
    assert adopt(repo) == (0, report | {"changes": {}})
    assert adopt(repo, "--check")[0] == 0


def test_a_manifest_already_there_keeps_what_it_holds() -> None:
    repo = existing_repo()
    (repo / ".github").mkdir()
    theirs = '[[label]]\nname = "ledger"\ncolor = "111111"\ndescription = "ours now"\n\n[variables]\nLEDGER_ISSUES = "true"\n'
    (repo / ".github" / "provision.toml").write_text(theirs)
    adopt(repo, "--source", "sentry", "--require-check", "test")
    manifest = tomllib.loads((repo / ".github" / "provision.toml").read_text())
    labels = {x["name"]: x for x in manifest["label"]}
    assert labels["ledger"]["color"] == "111111" and "source:sentry" in labels
    assert manifest["variables"]["LEDGER_ISSUES"] == "true"
    assert manifest["ruleset"][0]["required_checks"] == ["test"]
    kept = (repo / ".github" / "provision.toml").read_text()
    adopt(repo, "--source", "sentry", "--require-check", "test")
    assert (repo / ".github" / "provision.toml").read_text() == kept


def test_the_manifest_it_writes_applies_with_the_script_it_installs() -> None:
    repo = existing_repo()
    adopt(repo, "--mirror-on")
    bin_dir = repo.parent / "bin"
    bin_dir.mkdir()
    shutil.copy(HERE / "fake_gh.py", bin_dir / "gh")
    (bin_dir / "gh").chmod(0o755)
    env = dict(
        os.environ,
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        FAKEGH_STATE=str(repo.parent / "state.json"),
        FAKEGH_WRITES=str(repo.parent / "writes.log"),
    )
    script = [sys.executable, "tools/toolkit/github_provision.py"]
    done = subprocess.run(script, env=env, cwd=repo, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    github = json.loads((repo.parent / "state.json").read_text())
    assert github["variables"] == {"LEDGER_ISSUES": "true"} and "needs-triage" in github["labels"]
    assert not github["rulesets"] and not github["environments"]  # nothing an existing repository did not ask for


def test_the_workflow_hands_every_project_folder_to_the_script_that_never_ends_red() -> None:
    repo = existing_repo()
    adopt(repo)
    workflow = (repo / ".github" / "workflows" / "ledger-issues.yml").read_text()
    runner = (repo / "tools" / "toolkit" / "mirror_run.py").read_text()
    assert 'run("git", "ls-files", CONFIG, f"*/{CONFIG}")' in runner  # every project folder, found by its config
    assert "python3 tools/toolkit/mirror_run.py $DRY" in workflow and "vars.LEDGER_ISSUES == 'true'" in workflow
    assert "continue-on-error: true" in workflow  # the mirror is a view: it never holds a deploy


if __name__ == "__main__":
    for name, test in sorted(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
            print(f"caught  {name}")
