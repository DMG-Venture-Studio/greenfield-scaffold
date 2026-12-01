"""envmap against fake platforms, in throwaway git repositories, with no real network.

Proves: every verb's JSON envelope and exit code; secrets.yaml refused for each malformation, including a key
repeated in one mapping; the offline check's leak scan, env files and workflow refs; the platform check's
missing, undeclared, out-of-sync and shared keys and wrong branches, with each platform's auth header; that no
value from a platform reaches any output; init's plan, its idempotence and the hooks it will not replace;
doctor's fixes; and that secrets.yaml renders and reads back the same.

    python3 tests/envmap/test_envmap.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fake_platforms as fake  # noqa: E402

ENVMAP = HERE.parents[1] / "plugins" / "envmap" / "envmap.py"
STG_KEY, PRD_KEY = "stg-anthropic-value-0001", "prd-anthropic-value-0002"
STG_SESSION, PRD_SESSION = "stg-session-value-0003", "prd-session-value-0004"
SITE = "Aside"
VALUES = (STG_KEY, PRD_KEY, STG_SESSION, PRD_SESSION)
# Built by concatenation so no key-shaped literal sits in this repository for a scanner to trip on.
LEAKED = "sk-ant-" + "api03-" + "x" * 90 + "AA"

MAP = f"""\
version: 1
environments:
  staging:
    branch: main
    targets:
      web: {{platform: railway, project: {fake.PROJECT}, environment: staging, service: web}}
      worker: {{platform: railway, project: {fake.PROJECT}, environment: staging, service: worker}}
  production:
    tag: "v*"
    targets:
      web:
        platform: railway
        project: {fake.PROJECT}
        environment: production
        service: web
        deployed_by: .github/workflows/release.yml
      worker:
        platform: railway
        project: {fake.PROJECT}
        environment: production
        service: worker
        deployed_by: .github/workflows/release.yml
      api: {{platform: fly, app: acme-api, deployed_by: .github/workflows/release.yml}}
      edge:
        platform: cloudflare
        account_id: "{fake.ACCOUNT}"
        script: acme-edge
        deployed_by: {{workflow: .github/workflows/release.yml, job: deploy}}
keys:
  SESSION_SECRET: {{targets: [web, worker]}}
  ANTHROPIC_API_KEY: {{targets: [worker, api]}}
  SITE_NAME: {{targets: [web, edge], distinct: false}}
"""

RELEASE = """\
name: release
on:
  push:
    tags: ["v*"]
jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - run: railway up --service web --environment production
      - run: railway up --service worker --environment production
      - run: flyctl deploy --app acme-api
      - run: npx wrangler deploy --name acme-edge
"""


def good_state() -> fake.State:
    """Every key where the map says, staging and production distinct, the branches right."""
    s, p = fake.ENVS["staging"], fake.ENVS["production"]
    web, wrk = fake.SERVICES["web"], fake.SERVICES["worker"]
    return fake.State(
        railway_vars={
            (s, web): {"SESSION_SECRET": STG_SESSION, "SITE_NAME": SITE, "RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app"},
            (s, wrk): {"SESSION_SECRET": STG_SESSION, "ANTHROPIC_API_KEY": STG_KEY},
            (p, web): {"SESSION_SECRET": PRD_SESSION, "SITE_NAME": SITE},
            (p, wrk): {"SESSION_SECRET": PRD_SESSION, "ANTHROPIC_API_KEY": PRD_KEY},
        },
        railway_triggers={(s, web): ["main"], (s, wrk): ["main"]},
        fly_secrets={"acme-api": ["ANTHROPIC_API_KEY"]},
        cf_secrets={"acme-edge": []},
        cf_plain={"acme-edge": {"SITE_NAME": SITE}},
    )


class Repo:
    """A git repository holding a map, and a fake platform server for it."""

    def __init__(self, manifest: str = MAP, state: fake.State | None = None) -> None:
        self.root = Path(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=self.root, check=True)
        (self.root / "secrets.yaml").write_text(manifest)
        (self.root / ".gitignore").write_text(".env\n.env.*\n!.env.example\n")
        self.write(".github/workflows/release.yml", RELEASE)
        self.state = state or good_state()
        self.server, self.url = fake.serve(self.state)
        self.env = dict(
            os.environ,
            ENVMAP_API_BASE=self.url,
            RAILWAY_API_TOKEN=fake.RAILWAY_TOKEN,
            FLY_API_TOKEN=fake.FLY_TOKEN,
            CLOUDFLARE_API_TOKEN=fake.CLOUDFLARE_TOKEN,
        )

    def write(self, path: str, text: str) -> None:
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def run(self, *args: str, env: dict[str, str] | None = None) -> tuple[int, dict, str]:
        """Run envmap with --json and again as text; returns the code, the envelope and the text."""
        out = []
        for extra in (["--json"], []):
            done = subprocess.run(
                ["uv", "run", "--quiet", str(ENVMAP), *args, "--root", str(self.root), *extra],
                env=env or self.env,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            for value in (*VALUES, LEAKED):
                assert value not in done.stdout + done.stderr, f"a value reached the output of {args}"
            out.append(done)
        assert out[0].returncode == out[1].returncode, (args, out[0].returncode, out[1].returncode)
        return out[0].returncode, json.loads(out[0].stdout), out[1].stdout + out[1].stderr


def codes(envelope: dict) -> list[str]:
    return [f["code"] for f in envelope.get("findings", [])]


def test_a_good_map_passes_offline_and_on_the_platforms():
    repo = Repo()
    code, envelope, text = repo.run("check", "--offline")
    assert code == 0, envelope
    code, envelope, text = repo.run("check")
    assert code == 0, envelope
    assert envelope["status"] == "ok" and envelope["data"]["targets_checked"] == 6, envelope
    assert codes(envelope) == ["KEY_UNVERIFIED"], "Fly holds ANTHROPIC_API_KEY by name only"
    assert "6 of 6 target(s) read" in text
    sent = {h.get("Authorization", "") for _, path, h in repo.state.log if path.startswith("/v1/apps/")}
    assert sent == {f"FlyV1 {fake.FLY_TOKEN}"}, "a Fly macaroon goes as FlyV1, not Bearer"


def test_the_map_is_refused_for_each_malformation():
    cases = {
        MAP.replace("branch: main", "branch: main\n    tag: v*"): "exactly one of branch",
        MAP.replace("platform: fly, app: acme-api", "platform: fly"): "Fly targets need app",
        MAP.replace("platform: fly", "platform: heroku"): "platform must be one of",
        MAP.replace("targets: [worker, api]", "targets: [worker, nowhere]"): "'nowhere' is not a target",
        MAP.replace("SITE_NAME:", "site_name:"): "UPPER_SNAKE",
        MAP.replace("version: 1", "version: 2"): "reads version 1",
        MAP.replace("deployed_by: .github/workflows/release.yml}", "deployed_by: deploy.sh}"): "a workflow file",
        MAP.replace("branch: main", "branch: release/*"): "one branch name",
        MAP + "environments:\n  qa:\n    branch: qa\n": "appears twice",
        MAP.replace("version: 1", "version: 1\nenvironments: [") : "not valid YAML",
    }
    for manifest, says in cases.items():
        code, envelope, _ = Repo(manifest).run("check", "--offline")
        assert code == 78 and says in envelope["error"]["message"], (says, envelope)
    code, envelope, _ = Repo("version: 1\n").run("list")
    assert code == 78 and "at least one environment" in envelope["error"]["message"]
    repo = Repo()
    (repo.root / "secrets.yaml").unlink()
    code, envelope, _ = repo.run("check")
    assert code == 3 and envelope["error"]["fix"] == "Run: envmap init"


def test_offline_finds_leaks_env_files_and_wrong_deploy_refs():
    repo = Repo()
    repo.write("app/settings.py", f'KEY = "{LEAKED}"\n')
    repo.write(".gitignore", ".env.*\n")
    repo.write(".env", "X=1\n")
    code, envelope, _ = repo.run("check", "--offline")
    assert code == 1 and {"KEY_IN_TREE", "ENV_FILE_COMMITTABLE"} <= set(codes(envelope)), envelope
    leak = next(f for f in envelope["findings"] if f["code"] == "KEY_IN_TREE")
    assert leak["where"] == "app/settings.py:1" and "Anthropic" in leak["message"]
    repo = Repo()
    repo.write(".github/workflows/release.yml", RELEASE.replace('tags: ["v*"]', 'branches: [main]\n  pull_request:'))
    code, envelope, _ = repo.run("check", "--offline")
    assert code == 1 and {"DEPLOY_REF_MISMATCH", "DEPLOY_ON_PULL_REQUEST"} <= set(codes(envelope)), envelope
    guarded = RELEASE.replace('tags: ["v*"]', "branches: [main]").replace(
        "    runs-on:", "    if: startsWith(github.ref, 'refs/tags/')\n    runs-on:"
    )
    repo.write(".github/workflows/release.yml", guarded)
    code, envelope, _ = repo.run("check", "--offline")
    flagged = {f["where"] for f in envelope["findings"] if f["code"] == "DEPLOY_REF_MISMATCH"}
    assert flagged and all("release.yml" in w for w in flagged), "only targets without the guarded job are flagged"
    repo = Repo()
    repo.write(".github/workflows/hotfix.yml", "on: push\njobs:\n  go:\n    steps:\n      - run: flyctl deploy --app acme-api\n")
    code, envelope, _ = repo.run("check", "--offline")
    assert code == 1 and "WORKFLOW_UNDECLARED_DEPLOY" in codes(envelope), envelope


def test_offline_ties_every_target_to_a_ref():
    railway_in_tag_env = MAP.replace(
        "        service: worker\n        deployed_by: .github/workflows/release.yml\n", "        service: worker\n"
    )
    code, envelope, _ = Repo(railway_in_tag_env).run("check", "--offline")
    assert code == 1 and "TAG_NEEDS_WORKFLOW" in codes(envelope), envelope
    unbound = MAP.replace("api: {platform: fly, app: acme-api, deployed_by: .github/workflows/release.yml}", "api: {platform: fly, app: acme-api}")
    repo = Repo(unbound)
    repo.write(".github/workflows/release.yml", RELEASE.replace("flyctl deploy --app acme-api", "echo"))
    code, envelope, _ = repo.run("check", "--offline")
    assert code == 0 and "TARGET_UNBOUND" in codes(envelope), "a warning, not an error"


def test_the_platform_check_finds_each_kind_of_drift():
    s, p = fake.ENVS["staging"], fake.ENVS["production"]
    web, wrk = fake.SERVICES["web"], fake.SERVICES["worker"]
    state = good_state()
    del state.railway_vars[(s, wrk)]["ANTHROPIC_API_KEY"]
    state.railway_vars[(s, web)]["SESSION_SECRET"] = "a-different-session-value"
    state.railway_vars[(p, wrk)]["ANTHROPIC_API_KEY"] = STG_KEY
    state.railway_vars[(p, web)]["STRAY_FLAG"] = "1"
    state.railway_triggers[(s, wrk)] = ["develop"]
    state.railway_triggers[(p, web)] = ["main"]
    code, envelope, text = Repo(state=state).run("check")
    found = codes(envelope)
    for expected in ("KEY_MISSING", "KEY_OUT_OF_SYNC", "KEY_UNDECLARED", "BRANCH_MISMATCH", "BRANCH_DEPLOY_IN_TAG_ENVIRONMENT"):
        assert expected in found, (expected, envelope)
    assert code == 1 and envelope["error"]["exit_code"] == 1
    assert "RAILWAY_PUBLIC_DOMAIN" not in text, "names a platform sets itself are not undeclared"
    state = good_state()
    state.railway_vars[(p, wrk)]["ANTHROPIC_API_KEY"] = STG_KEY
    code, envelope, _ = Repo(state=state).run("check")
    assert code == 1 and "KEY_NOT_DISTINCT" in codes(envelope), envelope
    state = good_state()
    state.cf_plain["acme-edge"]["SITE_NAME"] = "Aside (beta)"
    state.cf_branch["acme-edge"] = "main"
    code, envelope, _ = Repo(state=state).run("check")
    assert "KEY_OUT_OF_SYNC" in codes(envelope), "Cloudflare's plain-text vars compare with Railway's values"
    assert "BRANCH_DEPLOY_IN_TAG_ENVIRONMENT" in codes(envelope), "Workers Builds deploying production from main"
    state = good_state()
    state.fly_source["acme-api"] = {"branch": "main", "auto_deploy": True}
    code, envelope, _ = Repo(state=state).run("check")
    assert "BRANCH_DEPLOY_IN_TAG_ENVIRONMENT" in codes(envelope), "Fly auto-deploying production from main"


def test_access_problems_have_their_own_exit_codes():
    repo = Repo()
    env = {k: v for k, v in repo.env.items() if k != "CLOUDFLARE_API_TOKEN"}
    code, envelope, _ = repo.run("check", env=env)
    assert code == 78 and "TOKEN_MISSING" in codes(envelope) and envelope["data"]["targets_checked"] == 5
    code, envelope, _ = repo.run("check", env=repo.env | {"RAILWAY_API_TOKEN": "wrong"})
    assert code == 4 and "TOKEN_REJECTED" in codes(envelope), envelope
    code, envelope, _ = repo.run("check", env=repo.env | {"ENVMAP_API_BASE": "http://127.0.0.1:9"})
    assert code == 75 and envelope["error"]["transient"] is True, envelope
    code, envelope, _ = repo.run("check", env=repo.env | {"ENVMAP_API_BASE": "http://example.invalid"})
    assert code == 78 and envelope["error"]["code"] == "PLAIN_HTTP"
    project_token = MAP.replace("service: web}", "service: web, auth: project, token_env: RAILWAY_TOKEN}", 1)
    repo = Repo(project_token)
    code, envelope, _ = repo.run("check", env=repo.env | {"RAILWAY_TOKEN": fake.RAILWAY_PROJECT_TOKEN})
    assert code == 0, envelope
    assert any(h.get("Project-Access-Token") == fake.RAILWAY_PROJECT_TOKEN for _, _, h in repo.state.log)


def test_list_shows_names_and_sync_states_never_values():
    state = good_state()
    del state.railway_vars[(fake.ENVS["staging"], fake.SERVICES["worker"])]["ANTHROPIC_API_KEY"]
    repo = Repo(state=state)
    code, envelope, text = repo.run("list")
    data = envelope["data"]
    assert code == 0 and [e["name"] for e in data["environments"]] == ["staging", "production"]
    assert data["environments"][1]["ref"] == {"kind": "tag", "pattern": "v*"}
    assert len(data["syncs"]) == 10 and {s["state"] for s in data["syncs"]} == {"declared"}
    code, envelope, text = repo.run("list", "--remote", "--env", "staging")
    states = {(s["key"], s["target"]): s["state"] for s in envelope["data"]["syncs"]}
    assert states[("ANTHROPIC_API_KEY", "worker")] == "missing" and states[("SESSION_SECRET", "web")] == "present"
    assert envelope["data"]["undeclared"] == {"staging:web": [], "staging:worker": []}
    assert "staging  deploys from branch main" in text
    code, envelope, _ = repo.run("list", "--env", "qa")
    assert code == 2 and envelope["error"]["code"] == "ENV_UNKNOWN"


def test_init_plans_writes_once_and_leaves_other_hooks_alone():
    repo = Repo()
    (repo.root / "secrets.yaml").unlink()
    repo.write(".env.example", "ANTHROPIC_API_KEY=\nexport SESSION_SECRET=\n")
    code, envelope, _ = repo.run("init", "--dry-run", "--environment", "staging=main", "--environment", "production=tag:v*")
    assert code == 0 and not (repo.root / "secrets.yaml").exists()
    code, envelope, _ = repo.run("init", "--environment", "staging=main", "--environment", "production=tag:v*")
    actions = {r["path"]: r["action"] for r in envelope["data"]["plan"]}
    assert actions["secrets.yaml"] == "create" and actions[".githooks/pre-commit"] == "create", actions
    text = (repo.root / "secrets.yaml").read_text()
    assert "# ANTHROPIC_API_KEY:" in text and "# SESSION_SECRET:" in text
    hooks = subprocess.run(["git", "config", "core.hooksPath"], cwd=repo.root, capture_output=True, text=True, check=True)
    assert hooks.stdout.strip() == ".githooks"
    assert (repo.root / "tools/envmap.py").read_text() == ENVMAP.read_text()
    code, envelope, _ = repo.run("init")
    assert {r["action"] for r in envelope["data"]["plan"]} == {"skip"}, envelope["data"]["plan"]
    code, envelope, _ = repo.run("check", "--offline")
    assert code == 0, envelope
    other = Repo()
    other.write(".git/hooks/pre-commit", "#!/bin/sh\nmake lint\n")
    code, envelope, _ = other.run("init")
    row = next(r for r in envelope["data"]["plan"] if r["path"] == ".git/hooks/pre-commit")
    assert row["action"] == "print" and (other.root / ".git/hooks/pre-commit").read_text() == "#!/bin/sh\nmake lint\n"
    framework = Repo()
    framework.write(".pre-commit-config.yaml", "repos: []\n")
    code, envelope, _ = framework.run("init")
    row = next(r for r in envelope["data"]["plan"] if r["path"] == ".pre-commit-config.yaml")
    assert row["action"] == "print" and "id: envmap" in row["why"]


def test_doctor_names_what_is_missing_with_the_fix():
    repo = Repo()
    code, envelope, _ = repo.run("doctor")
    failing = {c["check"]: c["finding"]["code"] for c in envelope["data"]["checks"] if not c["ok"]}
    assert code == 78 and failing == {"vendored": "VENDORED_MISSING", "workflow": "WORKFLOW_ABSENT", "hook": "HOOK_ABSENT"}, failing
    repo.write(".claude/serial-build.json", '{"checks": {"on_stop": [{"run": "uv run tools/envmap.py check --offline"}]}}')
    _, envelope, _ = repo.run("doctor")
    hook = next(c for c in envelope["data"]["checks"] if c["check"] == "hook")
    assert hook["ok"] and "Claude Code hook" in hook["detail"], "an agent's end-of-turn hook is a local stage"
    (repo.root / ".claude/serial-build.json").unlink()
    repo.run("init")
    code, envelope, _ = repo.run("doctor")
    assert code == 0, envelope
    workflow = repo.root / ".github/workflows/envmap.yml"
    workflow.write_text(workflow.read_text().replace("FLY_API_TOKEN", "FLY_TOKEN"))
    repo.write(".gitignore", "")
    code, envelope, _ = repo.run("doctor")
    found = {c["finding"]["code"] for c in envelope["data"]["checks"] if c["finding"]}
    assert {"WORKFLOW_STALE", "ENV_NOT_IGNORED"} <= found, found


def test_the_map_renders_and_reads_back():
    sys.path.insert(0, str(ENVMAP.parent))
    import envmap  # noqa: PLC0415

    data = {
        "version": 1,
        "environments": {
            "staging": {"branch": "main", "targets": {"web": {"platform": "fly", "app": "a-b", "deployed_by": {"workflow": ".github/workflows/d.yml", "job": "go"}}}},
            "production": {"tag": "v*", "targets": {"edge": {"platform": "cloudflare", "account_id": "0123", "script": "on"}}},
        },
        "keys": {"A_KEY": {"targets": ["web", "edge"], "environments": ["staging"], "distinct": False, "note": "Says: yes, #1"}},
        "ignore": ["RAILWAY_*", "on"],
    }
    text = envmap.render(data)
    assert envmap.yaml_load(text, "rendered") == data, text
    assert envmap.problems(data) == []


TESTS = [
    test_a_good_map_passes_offline_and_on_the_platforms,
    test_the_map_is_refused_for_each_malformation,
    test_offline_finds_leaks_env_files_and_wrong_deploy_refs,
    test_offline_ties_every_target_to_a_ref,
    test_the_platform_check_finds_each_kind_of_drift,
    test_access_problems_have_their_own_exit_codes,
    test_list_shows_names_and_sync_states_never_values,
    test_init_plans_writes_once_and_leaves_other_hooks_alone,
    test_doctor_names_what_is_missing_with_the_fix,
    test_the_map_renders_and_reads_back,
]

if __name__ == "__main__":
    for test in TESTS:
        test()
        print(f"caught  {test.__name__}")
