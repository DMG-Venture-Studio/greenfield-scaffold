"""The greenfield scaffold ships envmap and its skill as copies; each copy is the plugin's, byte for byte.

Proves: plugins/greenfield/engine/toolkit/envmap.py and templates/skills/envmap.md equal the envmap plugin's
files, and the skill a scaffolded project gets keeps none of the plugin-only parts (its MCP tools, `init`, the
plugin root) and names the CLI where the scaffold puts it.

    python3 tests/envmap/test_vendored.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins" / "envmap"
ENGINE = ROOT / "plugins" / "greenfield" / "engine"
COPIES = {
    PLUGIN / "envmap.py": ENGINE / "toolkit" / "envmap.py",
    PLUGIN / "skills" / "envmap" / "SKILL.md": ENGINE / "templates" / "skills" / "envmap.md",
}


def test_each_copy_is_the_plugins_file():
    stale = [str(copy.relative_to(ROOT)) for source, copy in COPIES.items() if source.read_bytes() != copy.read_bytes()]
    assert not stale, f"copy the plugin's file over each of these: {stale}"


def test_the_project_skill_drops_the_plugin_only_parts():
    sys.path.insert(0, str(ENGINE))
    import kits  # noqa: PLC0415

    text = kits.envmap_skill()
    for gone in ("<!-- plugin -->", "CLAUDE_PLUGIN_ROOT", "mcp__", "envmap init`", "uv run tools/envmap.py"):
        assert gone not in text, f"the project skill still says {gone!r}"
    assert "uv run tools/toolkit/envmap.py <verb>" in text
    assert text.startswith("---\nname: envmap\n"), "the frontmatter survives"


TESTS = [test_each_copy_is_the_plugins_file, test_the_project_skill_drops_the_plugin_only_parts]

if __name__ == "__main__":
    for test in TESTS:
        test()
        print(f"caught  {test.__name__}")
