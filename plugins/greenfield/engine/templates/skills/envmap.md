---
name: envmap
description: Keep secrets.yaml true. It lists each deployment environment, the git branch or tag that deploys it, its Railway, Fly or Cloudflare targets, and the keys each target needs. Use when adding a target, a key or an environment, when a deploy fails on a missing or wrong key, when CI's envmap job fails, before naming a key in code, or to set envmap up in a repository.
---

# envmap: the deploy map, declared and checked

`secrets.yaml` at the repository root says, by name only, which environments exist, which git ref deploys
each, where each runs (a Railway service, a Fly app, a Cloudflare Worker), and which keys each of those
targets needs. Values live on the platforms. `envmap check` holds the file to the truth: offline in the
pre-commit hook, against the platforms in CI.

## Rules

- Never ask for, paste, print, log or store a key's value: not in chat, a file, a test, a fixture or a
  command's arguments. The tools return names and findings only; keep it that way.
- A key the code starts reading gets its entry under `keys` in the same change, naming its targets.
- A target added on a platform gets its entry under its environment's `targets` in the same change.
- Each environment deploys from exactly one ref: a branch (`branch: main`) or a tag pattern (`tag: "v*"`).
  A Fly or Cloudflare target, or any target in a tag environment, names the workflow that deploys it in
  `deployed_by`, and that workflow starts only on that ref.
- A finding is fixed, not silenced. `KEY_IN_TREE` means the key has been on disk: tell the person to rotate
  it; deleting the line does not un-leak it.
- Minting and setting values is a person's job, on the platform. Say which key, which target, and where.

## Tools

<!-- plugin -->
Through MCP (read-only): `list_map`, `check_map`, `doctor`, named in full
`mcp__plugin_envmap_envmap__list_map` and so on. Each returns `{status, data, findings, next_steps, error?}`;
every finding has `code`, `severity`, `message`, `fix` and `where`. Before `init` has vendored the CLI into
the repository, run it as `uv run ${CLAUDE_PLUGIN_ROOT}/envmap.py`.
<!-- /plugin -->

On the command line, from the repository root, as `uv run tools/envmap.py <verb>` (`envmap` below):

```
init  [--environment NAME=REF ...] [--dry-run] [--force]   secrets.yaml, a vendored copy, the workflow,
                                                           the pre-commit hook, .gitignore lines; never
                                                           rewrites secrets.yaml or someone else's hook
doctor                                                     what is missing, each with its fix
list  [--env NAME] [--remote]                              environments, refs, targets, keys, syncs
check [--env NAME] [--offline]                             the findings; exit 1 when any is an error
```

Every verb takes `--json`. Exit codes: 0 ok, 1 findings, 2 usage, 3 not found, 4 auth, 75 transient (retry),
78 config. Run `init --dry-run` first and show the person the plan.

## secrets.yaml

```yaml
version: 1
environments:
  staging:
    branch: main
    targets:
      web:
        platform: railway                 # project (its id), environment, service
        project: 6a1f...                  # Railway's project id, from its settings
        environment: staging
        service: web
  production:
    tag: "v*"
    targets:
      web:
        platform: fly                     # app
        app: aside-web
        deployed_by: .github/workflows/deploy.yml     # or {workflow: ..., job: deploy-production}
      edge:
        platform: cloudflare              # account_id, script (the Worker's deployed name)
        account_id: 0123abcd...
        script: aside-edge-production
        deployed_by: .github/workflows/deploy.yml
keys:
  ANTHROPIC_API_KEY:
    targets: [worker]                     # in every environment that has a worker target
  SESSION_SECRET:
    targets: [web, worker]                # one value on both, within each environment
  PUBLIC_SITE_NAME:
    targets: [web]
    distinct: false                       # may be equal across environments (default: must differ)
ignore: ["RAILWAY_*", "FLY_*", "PORT"]    # names a platform sets itself; these are the defaults
```

A key is required on each of its targets in each environment that has that target (`environments: [...]`
narrows it). Target ids name a role, so `web` in staging and `web` in production are the same role.

## What `check` finds

| Code | Means | Fix |
|---|---|---|
| `KEY_IN_TREE` | something shaped like a vendor key in a file git would commit | move it to the platform, rotate it |
| `ENV_FILE_COMMITTABLE` | a `.env` file git would commit | `.gitignore` it; `git rm --cached` if tracked |
| `DEPLOY_REF_MISMATCH`, `DEPLOY_ON_PULL_REQUEST` | the deploying workflow starts on another ref | filter its push to the environment's ref, or guard the job with `if:` and name the job |
| `WORKFLOW_UNDECLARED_DEPLOY` | a workflow deploys a target the map says something else deploys | fix `deployed_by`, or stop that workflow deploying it |
| `TAG_NEEDS_WORKFLOW` | a Railway target in a tag environment: Railway deploys only from branches | deploy it from a tag-started workflow, named in `deployed_by` |
| `KEY_MISSING`, `KEY_UNDECLARED` | declared but not set; set but not declared | set it on the platform, or declare it |
| `KEY_OUT_OF_SYNC` | one key, two values within one environment | one value on every target there |
| `KEY_NOT_DISTINCT` | one value shared across environments | a separate key per environment |
| `BRANCH_MISMATCH`, `BRANCH_DEPLOY_IN_TAG_ENVIRONMENT` | the platform deploys from another branch | repoint the platform's trigger, or the map |
| `TOKEN_MISSING`, `TOKEN_REJECTED` | the platform check had no token, or a refused one | set a read-only token; in CI, a repository secret |

Values are compared where a platform returns them: Railway's values and Cloudflare's plain-text vars are
hashed with a per-run salt and dropped. Cloudflare secrets are write-only, and Fly's digest is keyed and
deliberately collides, so values there are checked by name only and reported as `KEY_UNVERIFIED`, never as
equal or different.

## Setting it up

<!-- plugin -->
First `envmap init --dry-run`, show the plan, then `envmap init`, and commit what it wrote.
<!-- /plugin -->

1. Fill `targets` and `keys`; `envmap check --offline` until clean.
2. Add each platform token the workflow names as a repository secret (`gh secret set NAME`), read-only where
   the platform has such tokens; `envmap doctor` lists them.
3. `envmap check` with the tokens set, then push; the workflow's `platforms` job runs it nightly.
