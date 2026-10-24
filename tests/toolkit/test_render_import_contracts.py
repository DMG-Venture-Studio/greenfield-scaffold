"""The renderer writes one plant per one-home import rule the code imports, beside the contracts, and `--check`
refuses the two files disagreeing. Run: python -m pytest -q test_render_import_contracts.py"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

TOOLKIT = Path(__file__).resolve().parents[2] / "plugins" / "greenfield" / "engine" / "toolkit"
RENDERER = TOOLKIT / "render_import_contracts.py"

SPEC = """
[project]
name = "Tally"
package = "tally"
[surfaces]
cli = true
http = false
mcp = false
jobs = false
agent_tools = false
web = false
[externals]
database_driver = "psycopg"
lazy = []
surface_frameworks = { cli = "typer" }
[[nouns]]
name = "invoice"
depends_on = []
roles = ["ops", "rules", "store", "model"]
[[adapters]]
name = "mail"
wraps = "smtpx"
implements = "Mail"
[[adapters]]
name = "ledger_of_very_long_name_that_wraps_the_summary_line_of_the_import_linter"
wraps = "ledgerlib"
implements = "Ledger"
"""


def make_project(imports: dict[str, str]) -> Path:
    """A project folder with the spec and a source tree whose modules import what `imports` says."""
    root = Path(tempfile.mkdtemp(prefix="render-")) / "tally"
    (root / "src" / "tally" / "invoice").mkdir(parents=True)
    (root / "project-spec.toml").write_text(SPEC)
    for module in ("ops", "rules", "store", "model"):
        (root / "src" / "tally" / "invoice" / f"{module}.py").write_text(imports.get(module, "") + "\n")
    return root


def run(root: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(RENDERER), *flags, "project-spec.toml", "contracts.toml", "src/tally"]
    return subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)


def plants_of(root: Path) -> list[dict]:
    return tomllib.loads((root / "plants-contracts.toml").read_text()).get("plant", [])


def test_one_plant_per_imported_one_home_package_beside_the_contracts() -> None:
    root = make_project({"store": "import psycopg", "ops": "import smtpx"})
    assert run(root).returncode == 0
    plants = plants_of(root)
    assert [p["expect"]["says"] for p in plants] == [
        "Only a store imports the database driver BROKEN",
        "Only the mail adapter imports smtpx BROKEN",
    ]
    assert all(p["file"] == "src/tally/invoice/model.py" for p in plants)
    assert [p["append"] for p in plants] == ["import psycopg\n", "import smtpx\n"]
    spec = tomllib.loads((root / "plants-contracts.toml").read_text())
    (check,) = spec["check"]
    assert check["run"] == ["uv", "run", "lint-imports", "--config", "contracts.toml", "--no-cache"]
    assert check["env"] == {"PYTHONPATH": "src", "COLUMNS": "1000"}
    assert "prepare" not in check


def test_a_package_nothing_imports_gets_no_plant_and_the_render_is_stable() -> None:
    root = make_project({})
    assert run(root).returncode == 0
    assert plants_of(root) == []
    first = (root / "plants-contracts.toml").read_text()
    assert run(root).returncode == 0
    assert (root / "plants-contracts.toml").read_text() == first
    assert run(root, "--check").returncode == 0


def test_check_refuses_the_two_files_disagreeing() -> None:
    root = make_project({"store": "import psycopg", "ops": "import smtpx"})
    assert run(root).returncode == 0
    assert run(root, "--check").returncode == 0
    contracts = root / "contracts.toml"
    text = contracts.read_text()
    start = text.index("[[tool.importlinter.contracts]]\nname = \"Only the mail adapter imports smtpx\"")
    end = text.index("[[tool.importlinter.contracts]]", start + 1)
    contracts.write_text(text[:start] + text[end:])
    result = run(root, "--check")
    assert result.returncode == 1
    assert "contracts.toml is not the render of project-spec.toml" in result.stderr
    assert "plants-contracts.toml and contracts.toml disagree: Only the mail adapter imports smtpx" in result.stderr


def test_the_surfaces_are_leaves_contract_needs_no_plant() -> None:
    root = make_project({"store": "import psycopg"})
    assert run(root).returncode == 0
    result = run(root, "--check")
    assert result.returncode == 0, result.stderr
    assert "Ways in are leaves" in (root / "contracts.toml").read_text()


if __name__ == "__main__":
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", __file__]))
