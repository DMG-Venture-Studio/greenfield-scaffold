"""secrets.yaml and envmap's platform workflow, from the intake's environments and its optional deploy block.

envmap is vendored at toolkit/envmap.py (tests hold it equal to plugins/envmap/envmap.py) and loaded here by
path: its rendering and validation need only the standard library, so the engine stays dependency-free.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from intake import Project

HERE = Path(__file__).resolve().parent
ENVMAP = HERE / "toolkit" / "envmap.py"
# Run as a script, so uv gives it the PyYAML its inline metadata names: the project itself does not depend on
# PyYAML, and the plant that imports an undeclared package (yaml) keeps proving the dependency check.
COMMAND = "uv run --quiet tools/toolkit/envmap.py"
OFFLINE = f"{COMMAND} check --offline"
# main is staging; production is a version tag on main (intake.ENVIRONMENTS). Any other environment names its ref.
DEFAULT_REFS: dict[str, dict[str, str]] = {"staging": {"branch": "main"}, "production": {"tag": "v*"}}
BLOCK_KEYS = ("environments", "keys", "ignore")


def envmap() -> ModuleType:
    """The vendored envmap module, loaded once."""
    if "envmap" in sys.modules:
        return sys.modules["envmap"]
    spec = importlib.util.spec_from_file_location("envmap", ENVMAP)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {ENVMAP}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["envmap"] = module  # dataclasses look their module up while they are built
    spec.loader.exec_module(module)
    return module


def data(raw: object, environments: list[str], problems: list[str]) -> dict[str, object]:
    """The map as plain data: the delivery environments, each with its ref, and the deploy block's targets and keys.

    Refused, into problems, by envmap's own rules, so a scaffold never ships a map its check fails: a target in
    a tag environment on a platform that deploys from branches, or a deployed_by naming a workflow the scaffold
    does not write.
    """
    if raw is not None and not isinstance(raw, dict):
        problems.append("deploy: an object with environments, keys and optionally ignore")
    block = raw if isinstance(raw, dict) else {}
    problems += [f"deploy: {k!r} is not one of environments, keys, ignore" for k in block if k not in BLOCK_KEYS]
    if not environments:
        if block:
            problems.append("deploy: the block needs delivery.environments; there are none")
        return {}
    given = block.get("environments") or {}
    if not isinstance(given, dict):
        problems.append("deploy.environments: a mapping from environment name to its ref and targets")
        given = {}
    problems += [
        f"deploy.environments.{name}: not one of delivery.environments ({', '.join(environments)})"
        for name in given
        if name not in environments
    ]
    envs: dict[str, object] = {}
    for name in environments:
        entry = given.get(name)
        if entry is not None and not isinstance(entry, dict):
            problems.append(f"deploy.environments.{name}: an object with its branch or tag, and its targets")
        env = dict(entry) if isinstance(entry, dict) else {}
        if "branch" not in env and "tag" not in env:
            if name not in DEFAULT_REFS:
                problems.append(
                    f"deploy.environments.{name}: give its branch or tag; only staging and production have defaults"
                )
            env = {**DEFAULT_REFS.get(name, {"branch": "main"}), **env}
        envs[name] = env
    out: dict[str, object] = {"version": 1, "environments": envs, "keys": block.get("keys") or {}}
    if "ignore" in block:
        out["ignore"] = block["ignore"]
    module = envmap()
    found = module.problems(out)
    problems += [f"deploy: {p}" for p in found]
    if not found:
        deploy_map = module.parse(out)
        problems += [f"deploy: {f.message}" for f in module.binding_findings(deploy_map) if f.severity == "error"]
        problems += [
            f"deploy: {t.label} names {t.deployed_by.workflow} in deployed_by, which the scaffold does not write; "
            "leave deployed_by out until that workflow exists"
            for t in deploy_map.targets()
            if t.deployed_by
        ]
    return out


def files(p: Project) -> dict[str, str]:
    """secrets.yaml and the platform workflow; the offline check runs as a step of ci.yml."""
    if not p.deploy:
        return {}
    module = envmap()
    workflow = module.workflow_text(module.parse(p.deploy), COMMAND, offline_job=False)
    return {"secrets.yaml": module.render(p.deploy), ".github/workflows/envmap.yml": workflow}


def deploy_line(p: Project) -> str:
    """A deploy command for the map's first target, for the plant that deploys it from an undeclared workflow."""
    if not p.deploy:
        return ""
    targets = envmap().parse(p.deploy).targets()
    if not targets:
        return ""
    t = targets[0]
    if t.platform == "railway":
        return f"railway up --service {t.fields['service']} --environment {t.fields['environment']}"
    if t.platform == "fly":
        return f"flyctl deploy --app {t.fields['app']}"
    return f"npx wrangler deploy --name {t.fields['script']}"
