# Toolkit {{version}}

Check machinery shared by every project the greenfield scaffolder starts. Copied in at a pinned version;
never edited per project. A change goes to the scaffolder, gets its own tests there, and arrives here as a
new version in its own commit.

| Piece | What it does | Run |
|---|---|---|
| `render_import_contracts.py` | Renders `contracts.toml` from `project-spec.toml`, and beside it `plants-contracts.toml`, one plant per one-home import rule the code imports, checked by lint-imports alone so a dropped or loosened rule's plant reports MISSED; `--check` also refuses the two files disagreeing. tiers, roles, noun independence, catalog-only access from above, surfaces as leaves, one home per outside package, no test tooling in the runtime, no cycles. An outside package's contract appears with its first import, because lint-imports refuses to protect a package nothing imports. | `uv run python tools/toolkit/render_import_contracts.py [--check] project-spec.toml contracts.toml src/<package>` |
| `harness_audit.py` | Measures the agent's harness: what loads into every session and what instruction files make it read, paths the docs name that do not exist, duplicated text, code-style names with no code, state kept in prose, checks repeated across stages and slow hooks, and agent and skill use. Budgets come from `harness.toml`, which only go down. `--gate` checks the context budgets and the always-loaded files' paths in under a second, for the commit hook; `--time-hooks` times every hook in a throwaway worktree. No model calls. | `uv run python tools/toolkit/harness_audit.py [--gate] [--json r.json --md r.md] [--baseline last.json] [--time-hooks] [--transcripts <dir>]` |
| `harness_issues.py` | Mirrors a report into GitHub issues with `gh`: one rollup issue whose comments are the weekly log, one issue per high finding, closed when it disappears, at most five new a week. A finding that returns reopens its old issue; one a person closed as not planned stays closed. | `uv run python tools/toolkit/harness_issues.py r.json --markdown r.md [--findings auditor.json] [--dry-run]` |
| `weekly-harness-audit.md` | The weekly run as a prompt: collect, run the `harness-auditor` agent, deliver. Use it as a scheduled task's prompt or paste it into a session. | |
| `github_provision.py` | Makes the GitHub repository hold what `.github/provision.toml` lists: labels, the rule on the default branch, deployment environments, the variables that switch workflows on. It changes only what differs; `--check` reports the differences and writes nothing. A setting GitHub has no API for is printed as a step for a person. It needs `gh` signed in as someone who administers the repository. | `uv run python tools/toolkit/github_provision.py [--check]` |
| `issue_mirror.py` | Mirrors a list of work items (JSON Lines, contract version 1, printed by whatever keeps the ledger) into GitHub issues, one way. Each issue is found again by a hidden id in its body; only what differs is written, so a second run writes nothing. A shipped item closes, a vanished one closes as not planned (a question as completed), one a person closed reopens. An item whose text has the line `Filed as: #N` takes over issue N when it is open and no item's already, whatever its labels, its text as filed kept in a comment; a `#N` anywhere else is only a mention. It owns the title, body, state, its own labels, the parent and what blocks an issue, and nothing else. `--project` keeps one of several projects in a repository to its own issues. An empty list writes nothing. | `uv run python tools/toolkit/issue_mirror.py items.jsonl [--project FOLDER] [--dry-run]` |
| `plane_mirror.py` | Mirrors the same items into one Plane project through Plane's API: a work item per item, found again by its external id, with state, labels, parent and blockers. Only what differs is written. An item whose text has the line `Filed as: PROJ-12` takes over that work item, one a person filed in the project, instead of making a second, keeping its text as filed in a comment; only an open work item with no external id is taken, and a `PROJ-12` anywhere else is only a mention. It makes no call unless `PLANE_API_KEY`, `PLANE_WORKSPACE` and `PLANE_PROJECT` are set. One refused work item does not stop the rest (exit 4 at the end, each named on a `refused:` line); when hosted Plane's firewall turns an item's text away, only the lines it refuses are left out, each marked where it was (the whole text is withheld when they cannot be found within 20 more requests), and the item is warned about once. | `uv run python tools/toolkit/plane_mirror.py items.jsonl [--project FOLDER] [--dry-run]` |
| `mirror_run.py` | Runs both mirrors for every project folder in the repository and exits 0 whatever a target does, so a deploy that waits on the commit's checks never waits on the mirror. A ledger that cannot be printed or prints nothing, items the GitHub mirror refuses (its exit 3, which also keeps them from Plane), and a write GitHub or Plane refuses are each a warning on the run and a line in one issue labelled `mirror-attention`; the next clean run closes it. | `python tools/toolkit/mirror_run.py [--dry-run]` |
| `envmap.py` | The envmap plugin's CLI, unchanged. Checks `secrets.yaml`, the deploy map: `check --offline` refuses a malformed map, a vendor key's shape or a `.env` file git would commit, and a deploying workflow that starts on another ref; `check` also reads each target's keys, value fingerprints and deploy branch from Railway, Fly or Cloudflare with the tokens in the environment, printing no value. `list` shows environments, refs, targets, keys and syncs; `doctor` what setup is missing. `--json` on every verb. Run as a script, so uv installs PyYAML from its inline metadata. | `uv run tools/toolkit/envmap.py check [--offline] [--env NAME]` |
| `prove_checks.py` | Runs a plants file: the clean tree must pass every check a plant names; then each plant is applied alone, its named check (and no other) must fail saying the expected words, and the tree is restored byte for byte, even when the check crashes; after the last plant the named checks run once more to prove the tree came back clean. A failed preparation step counts as the check failing. | `uv run python tools/toolkit/prove_checks.py plants.toml` |

## The plants file

```toml
[[check]]
name = "contracts"
prepare = [["uv", "run", "python", "tools/toolkit/render_import_contracts.py", "--check", "..."]]
run = ["uv", "run", "lint-imports", "--config", "contracts.toml", "--no-cache"]
env = { PYTHONPATH = "src" }

[[plant]]
label = "a role imports a role above it"
file = "src/app/customer/model.py"
append = "from app.customer import ops\n"      # or create = "..." for a new file
expect = { check = "contracts", says = "Roles" }

[[plant]]
label = "an import ring"
edits = [{ file = "a.py", append = "..." }, { file = "b.py", append = "..." }]
expect = { check = "contracts", says = "No cycles" }
```

Hooks are proven by plants, not pinned by digest: a digest inside a check makes every hook edit a check
change, and the harness audit flags it.

ruff 0.16 prints rule names (`blind-except`), not codes, in its default output; plants match on names.

## Not here yet

These exist in the project the conventions came from, with that project's paths built in. Until they join
the toolkit, the first session builds the smallest version that passes its plants, under `tools/`, and
reports it back:

- the debt ratchet (ledgers may only shrink against `main`; `Debt-Raised:` trailer to grow one);
- the one-home check (a literal bound in two modules, or spelled out where a constant names it);
- the ways-in reader (main guards in any spelling, load by name or path, outside the surfaces);
- the agent-rules renderer (path-scoped rules from the spec and module docstrings, with `--check`);
- the new-module guard (a Write to a path off the closed lists is refused, with the layout shown).
