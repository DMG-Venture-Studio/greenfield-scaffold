# greenfield-scaffold

A Claude plugin that starts a new project with its architecture fixed by a spec and its checks already
passing, each check proven by a planted violation. You describe the project, or point at the docs you
wrote while speccing it. You confirm the nouns. A deterministic engine writes the project, commits it,
creates the GitHub repository, and hands Claude Code a prompt for its first session.

```
/greenfield:new-project using the design doc and the ledger you wrote, scaffold it
```

## What it solves

- **Architecture drift from the first commit.** Left alone, a coding agent invents module names, imports
  across features and puts logic in its CLI or HTTP handlers. Here every module's path comes from closed
  lists, and the import rules are generated from the spec. A stray import fails a check instead of
  waiting for code review.
- **Checks nobody has proven.** Every check ships with a planted violation. A runner applies each one,
  confirms the check catches it, and restores the tree exactly. A check that has been switched off shows
  up as a plant that gets through.
- **Rebuilding check machinery in every repo.** The contracts renderer, the plant runner and the harness
  audit come in a pinned toolkit; they are never rewritten per project.
- **Ways in that disagree.** The CLI, HTTP, MCP, jobs, agent tools and the web front end are all
  projections of one catalog of operations, so they cannot disagree about what exists or who may call it.
- **Agent context that bloats or goes stale.** The harness audit measures four things: what loads into
  every session, docs that name files that don't exist, duplicated text, and checks repeated at every
  stage. Its budgets only go down.
- **Checks only one machine runs.** Hooks hold the person whose machine they are on. A partner editing by
  hand, or a cloud agent, pushes with nothing run. The engine generates CI as one job named `check` and a
  manifest of what GitHub must hold; a script applies it, so `main` takes only pull requests that passed.
- **Add-ons that fight each other.** One interview feeds the spec, the serial-build harness's answers and
  the checks list. The conflicts between the add-ons are resolved and tested.

## Install

In Claude Code:

```
/plugin marketplace add DMG-Venture-Studio/greenfield-scaffold
/plugin install greenfield@greenfield
/plugin install envmap@greenfield          # optional: the deploy map, for any repository
```

In the Claude desktop app, install the `.plugin` file built from `plugins/greenfield/`. The command is
in Developing below.

## How a run goes

1. **Intake.** Claude reads your pitch, and any docs you name as briefs: files from the conversation,
   attachments, Project docs or a Claude Design hand-off prompt. It unpacks a zip of docs.
   - It asks about any open item in the briefs that changes the architecture.
   - It proposes the nouns (the business's things), their operations, flows, adapters and ways in.
     **You confirm the nouns**; everything else is rendered from them.
   - Then it covers the repository: owner, name, public or private.
   - Then the add-ons.
2. **Generate.** `engine/scaffold.py` (Python 3.12, standard library only) writes into an empty folder
   from the confirmed intake. An intake that breaks a convention is refused, with every problem named.
3. **Remote.** Created with a connected GitHub tool when there is one; otherwise the first session runs
   `gh repo create`.
4. **Hand-over.** From the project folder:
   `claude "$(cat docs/decisions/sources/<date>-bootstrap-prompt.md)"`. The first session:
   - pushes;
   - installs the declared plugins;
   - runs the harness scope if it is on;
   - builds the rest of the enforcement in a fixed order (check runner, git hooks, Claude Code hooks,
     project checks, agent context, CI);
   - applies the GitHub settings from the manifest and proves a failing pull request cannot merge;
   - finishes with evidence.

## What a generated project holds

```
project-spec.toml          the architecture, declared once: nouns, operations, ways in, adapters
contracts.toml             import contracts rendered from the spec (never edited by hand)
src/<package>/             kernel, catalog, flows, adapters, surfaces, boot, one package per noun
tests/                     pytest, tests/<noun>/test_<role>.py
tools/toolkit/             the pinned toolkit: contracts renderer, plant runner, harness audit, the script
                           that applies the GitHub manifest, the issue mirror, envmap
secrets.yaml               the deploy map: each environment's git ref, its Railway, Fly or Cloudflare targets,
                           and the keys each needs, by name; never a value
plants.toml                one planted violation per starter check (web/plants.toml with a front end)
ruff.toml                  select = ["ALL"], a short reasoned ignore list, limits, banned APIs
harness.toml               context budgets for the harness audit
CONSTRAINTS.md             every check, its command, when it runs, and whether it is built yet
docs/tech/                 the conventions, how they are enforced, and the threat model the checks defend against
docs/decisions/            dated decision records; sources/ keeps the briefs and the bootstrap prompt
.claude/                   path-scoped architecture rule, settings, kit skills, the harness auditor
.github/workflows/         CI as one job named `check`, the weekly harness audit, the issue mirror, and
                           envmap.yml, which reads each target's keys and deploy branch from its platform
.github/provision.toml     what the repository must hold on GitHub: labels, the branch rule, environments
web/                       with a front end: TypeScript, dependency-cruiser, ls-lint, Biome
```

Inside a noun, a module is one of five roles: `ops`, `render`, `rules`, `store` or `model`. Each imports
only the roles below it, and nouns never import each other unless the spec says so. Every outside
package has one home: the database driver lives only in a store, and an SDK only in its adapter. The
full rules are in `plugins/greenfield/engine/templates/docs/conventions.md`.

## Add-ons and kits

| | When | What it brings |
|---|---|---|
| [serial-build](https://github.com/DMG-Venture-Studio/serial-build-harness) | optional | The owner accepts each slice by running it, and a red lane attacks each one before it ships. It fills itself from this intake without a second interview. |
| [agent-skills](https://github.com/addyosmani/agent-skills) | optional | Technique skills. With serial-build, its own plan, spec and ship skills are blocked so there is one plan. |
| [factory](https://github.com/addyosmani/factory) | optional, off by default | A GitHub-issue queue for automatable maintenance, with draft PRs a person merges. Installed last, with its gates pointed at the pinned tools. |
| [better-cli](https://github.com/yogin16/better-cli) | a CLI way in | Its skill, vendored with its licence. Its own marketplace entry does not install on Claude Code 2.1.294; this repo's marketplace lists it with a corrected entry. |
| [mcp-legibility](https://github.com/DMG-Venture-Studio/mcp-legibility) | an MCP way in | The plugin, plus a skill for building an MCP surface a cold agent can use. |
| [agent-house](https://github.com/addyosmani/agent-house) | an agent or a model adapter | A skill for tracing model calls, scoring runs and holding a baseline. |
| GitHub settings and CI | always | A generated CI job named `check`; a manifest of labels, the rule on the default branch and environments; a script that applies it with `gh` and reports drift. |
| issue mirror | with serial-build 0.9.0 or later | The roadmap's stages, gates and open questions as GitHub issues, one way, off until a repository variable turns it on; optionally the same items in a Plane project. `/greenfield:pm-mirror` installs it into a repository that already exists. |
| deploy map (the [envmap](plugins/envmap/) plugin, vendored) | with environments | `secrets.yaml` from the intake's `deploy` block, its offline check in `check` and at the local stage, its platform check nightly, and the `envmap` skill. |
| harness audit | always | Context budgets, missing paths, duplicated text, repeated checks, as a commit gate and a weekly report with an auditor agent. |

`plugins/greenfield/skills/new-project/references/integrations.md` records what was proven about each,
and how.

## Proof

| Suite | Shows |
|---|---|
| `python3 tests/run.py` | Covers the toolkit's own tests (66: the harness audit's 10 plants, the plant runner, the audit's issue sync, the script that applies the GitHub manifest, the issue mirror, its Plane twin and the runner that keeps both from failing a deploy, and adopting an existing repository, the GitHub ones against a stand-in for `gh` that keeps state), envmap's (13: its CLI and MCP server against one fake of Railway, Fly and Cloudflare, no value in any output, and greenfield's copies equal to the plugin's) and 12 refused intakes, each refused for the right reason with nothing written. Then four fixture projects: a 3-noun Postgres app with a web front end and every add-on; an edge case; an MCP and agent-tools app; and a 1-noun CLI. Each passes ruff, format, pyrefly, the contracts and their drift check, deptry, pytest, the harness gate, the deploy map's offline check and `python -m <package>`. Each has no high or medium audit finding, and every plant is caught: 25 to 32 Python plants (4 or 5 of them the deploy map's), plus 15 web plants with a front end. |
| `python3 tests/integrations.py --harness <clone> --factory <clone>` | serial-build's own scripts treat the scaffold as already scoped and render into it without overwriting anything. Its canon check passes 10 of 10, and the harness gate still passes afterwards. factory's installer skips exactly the two files the bootstrap prompt merges. Tested against serial-build-harness 0.6.0 (47e34dc) and factory 8af1165. |
| A private repository on GitHub, 30 November 2026 | The generated CI passes on GitHub's runner. The manifest applies and a second apply changes nothing. A direct push to `main` and a pull request with a failing `check` are both refused; a passing one merges with no approving review. The issue mirror's second run writes nothing, and its writes start no workflow. The details are in `plugins/greenfield/skills/new-project/references/integrations.md`. |

## Requirements

- Python 3.12 or later, or uv, which fetches it.
- git.
- To create the remote from the session, a connected GitHub tool; otherwise `gh` on your machine.
- To apply the GitHub settings, `gh` signed in as someone who administers the repository.
- Generated projects need uv, and npm for a front end.

## Developing

```
python3 tests/run.py [fixture ...] [--no-web] [--keep DIR]
python3 tests/integrations.py --harness <serial-build-harness clone> --factory <factory clone>
claude plugin validate plugins/greenfield && claude plugin validate plugins/envmap && claude plugin validate .
cd plugins/greenfield && zip -qr ../../greenfield.plugin . -x "*__pycache__*"    # the desktop .plugin
```

```
.claude-plugin/marketplace.json     this marketplace: greenfield, envmap, and better-cli with a working entry
plugins/greenfield/
  skills/new-project/               the skill and its references (intake schema, delivery, integrations)
  skills/pm-mirror/                 the mirror for a repository that already exists, and Plane
  engine/                           scaffold.py and the generators, templates, starters, toolkit, vendor
plugins/envmap/                     the deploy map: CLI (envmap.py), MCP server, skill; vendored into greenfield
tests/                              fixtures, refused intakes, the toolkit's own tests, envmap's, integrations
```

## License

MIT, in `LICENSE`. The vendored better-cli skill keeps its Apache-2.0 licence and notice, in
`plugins/greenfield/engine/vendor/better-cli/`.
