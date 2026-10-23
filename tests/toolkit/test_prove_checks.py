"""The plant runner runs each plant's named check and nothing else, and still proves the tree comes back clean.
Run: python -m pytest -q test_prove_checks.py"""

from __future__ import annotations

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


if __name__ == "__main__":
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", __file__]))
