"""prove_checks.py against toy trees. The runner runs each plant's named check and nothing else, proves the
tree comes back clean, and names a check that fails only on the final clean-tree re-run with its output, so a
flaky check is diagnosable from the CI log.
Run: python -m pytest -q test_prove_checks.py   (or: python test_prove_checks.py)"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLKIT = Path(__file__).resolve().parents[2] / "plugins" / "greenfield" / "engine" / "toolkit"
RUNNER = TOOLKIT / "prove_checks.py"

# Each check appends its name to a log and fails when its marker file holds its name; a plant writes a marker.
CHECK = (
    "import pathlib, sys; pathlib.Path('log').open('a').write('{name} '); "
    "sys.exit(1 if '{name}' in pathlib.Path('marker').read_text() else 0)"
)


def make_tree(plants: str) -> Path:
    root = Path(tempfile.mkdtemp(prefix="plants-")) / "tree"
    root.mkdir()
    (root / "marker").write_text("")
    checks = "".join(
        f'[[check]]\nname = "{name}"\nrun = ["{sys.executable}", "-c", "{CHECK.format(name=name)}"]\n\n'
        for name in ("alpha", "beta", "gamma")
    )
    (root / "plants.toml").write_text(checks + plants)
    return root


def run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(RUNNER), str(root / "plants.toml")], capture_output=True, text=True, check=False
    )


def runs_of(root: Path) -> dict[str, int]:
    log = root / "log"
    lines = log.read_text().split() if log.exists() else []
    return {name: lines.count(name) for name in ("alpha", "beta", "gamma")}


def test_only_the_named_check_runs_for_each_plant() -> None:
    root = make_tree(
        '[[plant]]\nlabel = "alpha trips"\nfile = "marker"\nappend = "alpha"\nexpect = { check = "alpha", says = "" }\n\n'
        '[[plant]]\nlabel = "beta trips"\nfile = "marker"\nappend = "beta"\nexpect = { check = "beta", says = "" }\n'
    )
    result = run(root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == ["caught  alpha trips", "caught  beta trips"]
    # Baseline and the final clean-tree pass run every named check once; each plant runs only its own.
    assert runs_of(root) == {"alpha": 3, "beta": 3, "gamma": 0}
    assert (root / "marker").read_text() == ""


def test_a_plant_its_check_lets_through_is_missed() -> None:
    root = make_tree(
        '[[plant]]\nlabel = "beta blind"\nfile = "marker"\nappend = "alpha"\nexpect = { check = "beta", says = "" }\n'
    )
    result = run(root)
    assert result.returncode == 1
    assert result.stdout.splitlines() == ["MISSED  beta blind"]
    assert "beta blind: beta passed" in result.stderr


def test_a_plant_naming_a_check_the_file_lacks_is_missed_by_name() -> None:
    root = make_tree(
        '[[plant]]\nlabel = "no such check"\nfile = "marker"\nappend = "alpha"\nexpect = { check = "delta", says = "" }\n'
    )
    result = run(root)
    assert result.returncode == 1
    assert "no such check: delta is not a check of this file" in result.stderr
    assert runs_of(root) == {"alpha": 0, "beta": 0, "gamma": 0}


def test_a_dirty_tree_is_refused_before_any_plant() -> None:
    root = make_tree(
        '[[plant]]\nlabel = "alpha trips"\nfile = "marker"\nappend = "alpha"\nexpect = { check = "alpha", says = "" }\n'
    )
    (root / "marker").write_text("alpha")
    result = run(root)
    assert result.returncode == 1
    assert "the clean tree fails ['alpha']" in result.stderr
    assert runs_of(root) == {"alpha": 1, "beta": 0, "gamma": 0}


NO_BAD = "import sys\nsys.exit('found bad' if 'bad' in open('target.txt').read() else 0)\n"
# Fails while its flag file is set (its plant), and on the run numbered fail_on: with one plant of its own it
# runs three times (the baseline, its plant, the final re-run), so fail_on=3 fails only the final re-run.
FLAKY = (
    "import pathlib, sys\n"
    "p = pathlib.Path(sys.argv[1])\n"
    "n = int(p.read_text() or 0) + 1 if p.exists() else 1\n"
    "p.write_text(str(n))\n"
    "if 'set' in open('flag.txt').read(): sys.exit('flag set')\n"
    "sys.exit(f'flaked on run {n}' if n == {fail_on} else 0)\n"
)


def prove(fail_on: int) -> subprocess.CompletedProcess[str]:
    tree, state = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
    (tree / "target.txt").write_text("fine\n")
    (tree / "flag.txt").write_text("")
    (tree / "no_bad.py").write_text(NO_BAD)
    (tree / "flaky.py").write_text(FLAKY.replace("{fail_on}", str(fail_on)))
    py, counter = json.dumps(sys.executable), json.dumps(str(state / "runs"))
    (tree / "plants.toml").write_text(
        f'[[check]]\nname = "no-bad"\nrun = [{py}, "no_bad.py"]\n\n'
        f'[[check]]\nname = "flaky"\nrun = [{py}, "flaky.py", {counter}]\n\n'
        '[[plant]]\nlabel = "a bad line"\nfile = "target.txt"\nappend = "bad\\n"\n'
        'expect = { check = "no-bad", says = "found bad" }\n\n'
        '[[plant]]\nlabel = "the flag"\nfile = "flag.txt"\nappend = "set"\n'
        'expect = { check = "flaky", says = "flag set" }\n'
    )
    return subprocess.run(
        [sys.executable, str(RUNNER), str(tree / "plants.toml")], capture_output=True, text=True, timeout=60, check=False
    )


def test_clean_run_passes() -> None:
    result = prove(fail_on=0)
    assert result.returncode == 0, result.stderr
    assert "caught  a bad line" in result.stdout and not result.stderr


def test_unclean_tree_names_the_check_and_its_output() -> None:
    result = prove(fail_on=3)
    assert result.returncode == 1
    assert "caught  a bad line" in result.stdout
    assert "the tree did not come back clean after the plants: ['flaky']" in result.stderr
    assert "--- flaky\nflaked on run 3" in result.stderr
    assert "no-bad" not in result.stderr


if __name__ == "__main__":
    for name, test in sorted(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
            print(f"caught  {name}")
