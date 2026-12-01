# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml>=6.0.2,<7", "mcp>=2.2,<3"]
# ///
"""envmap over MCP: list, check and doctor as read-only tools, answering with the CLI's own JSON envelope.

    uv run envmap_mcp.py [--root PATH]

The root is --root, else CLAUDE_PROJECT_DIR, else the working directory. Nothing here writes a file or
returns a value: `init` stays on the command line, where a person sees the plan before it is written.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import envmap  # beside this file, found through the path set above
from mcp.server import MCPServer

INSTRUCTIONS = """\
envmap reads secrets.yaml: each deployment environment, the git ref that deploys it, its targets (Railway
services, Fly apps, Cloudflare Workers) and the keys each target needs. Start with `list_map` to see the map,
then `check_map` (offline=true needs no network; offline=false reads every target from its platform,
comparing values by salted hash and returning none). `doctor` says what the repository still needs. Every
tool returns {status, data, findings, next_steps, exit_code, error?}; each finding has a code, a message and
the fix. No tool returns a value, and none writes: to change the map, edit secrets.yaml, then `check_map`."""

ROOT: list[Path] = []
server = MCPServer("envmap", instructions=INSTRUCTIONS)


def _root(root: str) -> Path:
    """The argument, else --root at launch, else CLAUDE_PROJECT_DIR, else the working directory."""
    if root:
        return Path(root).resolve()
    if ROOT:
        return ROOT[0]
    project = os.environ.get("CLAUDE_PROJECT_DIR", "")
    return Path(project).resolve() if project else Path.cwd()


def _call(argv: list[str]) -> dict[str, object]:
    try:
        code, envelope, _ = envmap.run([*argv, "--json"], os.environ)
    except SystemExit as stop:  # argparse exits on a bad argument; the server must not
        error = {"code": "USAGE", "message": f"bad arguments: {argv}", "fix": "", "transient": False}
        code = stop.code if isinstance(stop.code, int) else envmap.USAGE
        return {"status": "error", "error": error, "exit_code": code}
    return {**envelope, "exit_code": code}


@server.tool()
def list_map(env: str = "", remote: bool = False, root: str = "") -> dict[str, object]:  # noqa: FBT002
    """The deploy map: environments with the ref that deploys each, targets, keys, and every key-on-target sync.

    remote=true reads each target from its platform and adds each sync's state (present, missing) and the names
    set on a target but not declared. Values are never returned.
    """
    argv = ["list", "--root", str(_root(root))] + (["--env", env] if env else []) + (["--remote"] if remote else [])
    return _call(argv)


@server.tool()
def check_map(offline: bool = True, env: str = "", root: str = "") -> dict[str, object]:  # noqa: FBT002
    """Check the map: findings with code, message and fix; status error when any finding is an error.

    offline=true: the schema, a scan of what git would commit for key-shaped text, and the deploy workflows'
    refs, with no network. offline=false also reads every target from its platform: keys missing or
    undeclared, a value that differs across one environment's targets, one shared across environments, and
    a platform deploying from the wrong branch. It needs the platform tokens in the server's environment.
    """
    argv = ["check", "--root", str(_root(root))] + (["--env", env] if env else []) + (["--offline"] if offline else [])
    return _call(argv)


@server.tool()
def doctor(root: str = "") -> dict[str, object]:
    """What the repository still needs before the checks run, each with its fix.

    The map, the vendored CLI, the CI workflow, the pre-commit hook, the .gitignore lines, the platform tokens
    and the deploying branches.
    """
    return _call(["doctor", "--root", str(_root(root))])


def main() -> None:
    """Serve over stdio."""
    args = argparse.ArgumentParser(prog="envmap-mcp")
    args.add_argument("--root", default="")
    given = args.parse_args().root
    if given and "${" not in given:
        ROOT.append(Path(given).resolve())
    server.run()


if __name__ == "__main__":
    main()
