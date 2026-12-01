# Add-ons and kits: what each does, how they fit, what was proven

Each was installed into a project the engine generated, and checked against it on 8 October 2026, unless its
section gives a later date.
Explain them to the user from here, in one line each, before asking.

## serial-build, the harness (optional, recommended when one person accepts the work)

DMG-Venture-Studio/serial-build-harness, plugin `serial-build@serial-build-harness`.

**What it does.** It builds the product one gate at a time. A gate is a slice the owner runs and
judges. Every gate is attacked by a fresh agent in its own worktree before it ships. A gate reaches
`docs/done.md` only through a script, after the owner says the acceptance sentence.

**How it fits.** Its `/serial-build:scope` normally interviews the owner. When `.claude/serial-build.json`
and a saved answers file already exist, it fills the missing files from them without asking again. The
engine writes both from this skill's interview and from the spec. The harness's own templates then
render in the first session, at whatever version is installed.

Proven against the harness at commit 60454e1, and again at 0.6.0 (47e34dc) on 30 November 2026:
- its `detect-state.sh` reports the scaffold as `scoped`, and `check-config.sh` passes;
- `render.sh` writes only new files, plus two merges:
  - `.claude/settings.json` gains the `worktree` block, and the plugin declarations and denies are kept;
  - `.gitignore` gains five lines;
- `check-canon.sh` passes all ten checks, including on the engine's own decision record.

**Division of labour.**
- The harness owns the lifecycle: gates, the roadmap, done, red-lane attacks and intake.
- The scaffold owns the architecture and the checks.
- The harness's edit and stop hooks run the scaffold's commands (ruff and the contracts on edit; types,
  deptry and the tests at stop), so the first session does not build second copies of those hooks.
- The walking skeleton becomes the first gate.
- The harness calls a slice of the product a gate. This scaffold calls a mechanical check a check, so
  the two words never collide.

## agent-skills (recommended)

addyosmani/agent-skills, plugin `agent-skills@addy-agent-skills`.

**What it does.** Engineering technique skills: test-driven development, debugging, code review,
security, API design and others. It also ships lifecycle skills: spec, plan, build and ship.

**How it fits with serial-build.** The technique skills apply inside any slice. The lifecycle skills
conflict with serial-build:
- `planning-and-task-breakdown` and `spec-driven-development` write `tasks/plan.md`, `tasks/todo.md`
  and `SPEC.md`, a second plan beside serial-build's one active plan;
- `/build auto` and `/ship` move work outside the harness's ledger.

The settings `skillOverrides` key does not apply to plugin skills, so the engine writes permission
denies instead.

Proven in a headless session on the generated project:
- `Skill(agent-skills:planning-and-task-breakdown)` is refused with "Skill execution blocked by
  permission rules";
- an undenied skill (`test-driven-development`) still launches;
- a typed `/agent-skills:plan` still expands its command text, so the engine also denies writes to
  `tasks/**` and `SPEC.md`; a Write there is refused.

A shell redirect would still get past the deny. That is defence in depth, not a wall.

**Without serial-build** nothing is denied, and agent-skills' lifecycle is the lifecycle.

Its `constraint-driven-development` skill reads an existing `CONSTRAINTS.md` instead of interviewing.
The engine writes that file in its format: the floor, every check with its command, and the exceptions
table.

## factory (optional, off by default)

addyosmani/factory, an installer, not a plugin. Its own advice: install it "when queue state, handoffs,
independent verification, or back-pressure solve a problem you have actually observed". On day zero
none has been observed. Say so, and recommend turning it on later.

**What it does.** GitHub issues become a queue. Scheduled cloud routines triage the issues, implement
small charter-permitted items, verify them and open draft pull requests. A person merges every one.

**How it fits with serial-build.** Both would hold the queue and both define "done", so running both as
general queues gives two sources of truth. They coexist only with a split:
- serial-build owns everything the owner must run to accept: features, the roadmap, demos;
- factory owns automatable maintenance: dependency bumps, lint and type fixes, docs, single-file fixes
  with a failing test;
- a `factory:ready-to-spec` issue goes to `/serial-build:intake`.

The bootstrap prompt pre-fills the charter that way and leaves `CHARTER_STATUS: incomplete` for the
owner.

Proven by installing it into a generated project:
- the installer skips exactly `CLAUDE.md` and `.claude/settings.json`, so its rules section and its
  merge-blocking hook must be merged by hand;
- its stock gate script ran whatever ruff (0.16.8, against the pinned 0.16.10) and mypy were on the
  path, never pyrefly and never the front end, so the bootstrap rewrites the script's Python branch to
  this project's commands.

**Cloud routines load no plugins.** serial-build's hooks are off there, so the git hooks and CI must
hold every check. The enforcement document says this.

## The harness audit kit (always)

DMG's own kit, from the audit of agents-for-the-arts. It keeps the agent's documents and context
honest.

**What it does.** `tools/toolkit/harness_audit.py` uses only the standard library and makes no model
calls. It measures:
- what loads into every session;
- what instruction files make the agent read;
- paths the docs name that do not exist;
- duplicated text;
- code-style names with no code;
- state kept in prose;
- checks repeated across stages, and slow hooks;
- agent and skill use.

Against those measurements:
- `harness.toml` holds the budgets, which only go down;
- the `harness-auditor` agent judges what cannot be measured;
- `.github/workflows/harness-audit.yml` runs both weekly;
- `harness_issues.py` mirrors findings into GitHub issues, reopening the old issue when a finding returns and
  leaving closed one a person closed as not planned;
- `tools/toolkit/weekly-harness-audit.md` is the weekly run as a prompt, for a scheduled task.

**How it fits.** Its `--gate` mode is a starter check with two plants: an always-loaded rule over the
budget, and one naming a missing file. It changed three things in the conventions:
- Hooks are proven by plants, not pinned by digest. The kit flags pinning.
- Each check runs at one local stage, then at push and in CI. The kit flags a check repeated at every
  stage. With serial-build, the edit hook runs ruff on the edited file only. The end-of-turn hook is the
  one local stage for the contracts, types, deptry and the tests.
- The architecture rule loads only when code is touched, so the always-loaded context stays inside the
  budget.

`harness.toml` is written per project:
- it excludes the verbatim decision sources and a vendored skill;
- it ignores two kinds of path that are meant not to exist yet: serial-build's in-flight plan and the
  auditor's local log;
- it does not count the owner's name as an unbuilt term.

Proven:
- The two scripts were brought under the starter ruff and pyrefly without one suppression. Their
  reports are identical to the originals' on about 45 repositories, and the kit's 10 plants still pass.
- Every fixture scaffold has no high or medium finding.
- The always-loaded budget starts at 20,000 bytes (about 5k tokens), double the kit's own default. After
  serial-build's render the busiest fixture loads 9,665 bytes, 5,290 of them serial-build's always-on
  rule, which leaves room for the first session. The budget only goes down from there.
- The vendored better-cli description is 431 characters against a 400 budget. That is a low finding,
  left as upstream wrote it.

## GitHub settings, CI and the issue mirror (always; the mirror only with serial-build)

**What it does.** Three pieces, so that a project more than one person or agent pushes to is held by GitHub
itself and not only by one machine's hooks.

- **CI from the engine.** `.github/workflows/ci.yml` runs every starter check as a step of one job named
  `check`, and the plants weekly. The job's name never changes, so a rule can require it before the first
  session has finished adding checks. A Postgres project's job starts a throwaway database and names it in
  `TEST_DATABASE_URL`, the variable the store tests read.
- **One manifest, one script.** `.github/provision.toml` lists what the repository holds on GitHub: the
  labels (`needs-triage` for the shared queue, one `source:` label per sender of inbound reports, the audit's
  and the mirror's own), the rule on the default branch (a pull request, a passing `check`, no approving
  review, because an author cannot approve their own pull request), the environments (`staging`, which is
  what `main` holds, and `production`, a version tag on `main`) and the variables that switch workflows on.
  `tools/toolkit/github_provision.py` applies it with `gh` in the first session and changes only what
  differs; `--check` reports differences and writes nothing. The engine itself never talks to GitHub.
- **The issue mirror.** `tools/toolkit/issue_mirror.py` turns a list of work items into GitHub issues, one
  way. With serial-build 0.7.0 or later the list comes from its `gate-items.sh`, which prints the roadmap,
  the plan in flight and the record of what shipped as JSON Lines. A stage becomes a parent issue, its gates
  sub-issues, a dependency a blocked-by link, a shipped gate a closed issue. Nothing is read back from an
  issue into the repository.

**How it fits.**
- The scaffold owns what the repository has: labels, workflows, the rule, the upsert. serial-build owns what
  the work means: which entries are items, and their states. The two share a format (the item list and the
  hidden id in each issue's body), not code, so each works without the other.
- Everything is off until asked for. The mirror runs only when the repository variable `LEDGER_ISSUES` is
  `"true"` and the emitter is in the repository; an empty item list writes nothing, so a broken ledger can
  never close every issue.
- The mirror and the audit write with the token GitHub gives a workflow. GitHub starts no workflow from that
  token's events, so neither can set itself or anything else running. Inbound triage, which must start
  workflows, needs a token of its own and is not part of this.
- The mirror sets an issue's title, body, open or closed, its `kind:` and `state:` labels, its parent and what
  blocks it. It never touches an assignee, a milestone, a comment or another label. An item a person closes is
  reopened with a comment; the ledger is the source.

**One setting has no API.** "Auto-close issues with merged linked pull requests" must be off, because work is
accepted on staging after its pull request merges. `gh` has no flag for it and GitHub's GraphQL input for
updating a repository has no field for it (the schema was queried on 30 November 2026). The script prints it
as a step for a person and never reports it as done.

**The same pieces for a repository that already exists.** `engine/adopt.py`, driven by the `pm-mirror` skill,
installs the mirror, its workflow, the two issue forms and the manifest into any repository, and changes
nothing that already matches. A manifest already there keeps what it holds. It adds no branch rule unless
asked, and nothing of the scaffold's architecture checks.

**What the mirror also does since 0.4.0.**
- Several projects in one repository: every folder holding `.claude/serial-build.json` is mirrored under its
  own `project:<folder>` label, and a run closes only its own project's issues.
- An older mirror's issues are taken over in place, found by its marker
  (`<!-- pm: project/gate|open/slug -->`): no duplicate, and nothing closed for its marker alone.
- An open issue becomes an item's issue when the item's text says so on a line of its own, `Filed as: #N`;
  its original text is kept as one comment, its `needs-triage` or `intake` label comes off and its other
  labels stay. Since 0.5.6 the issue needs no label to be taken: the line is enough. Before, only an issue
  labelled `needs-triage` or `intake` was taken, and any other got a duplicate beside it.
  Since 0.5.4 only that line takes an issue over, and a `#N` anywhere else in the text is a mention. Before
  0.5.4 the first `#N` anywhere in the text did.
- A question that leaves the list is closed as completed; anything else that leaves is closed as not planned.
- With the variable `PM_PROJECT` and the secret `PM_PROJECT_TOKEN`, each issue's Status on that GitHub Project
  follows its item. Without the token the Project is never called.
- Two issue forms (a bug, a request) file a person's report under `needs-triage`; three `severity:` labels
  rank inbound reports.

**Plane, optional.** `tools/toolkit/plane_mirror.py` mirrors the same items into one Plane project through
Plane's API, in the same workflow: a work item per item, found again by its external id, with state, labels,
parent and blockers. It needs the secret `PLANE_API_KEY` and the variables `PLANE_WORKSPACE` and
`PLANE_PROJECT`; with any unset it makes no call. GitHub and Plane are never synced with each other.
A ledger item takes over a work item a person filed in that project when its text names it on the same
line the GitHub mirror reads, `Filed as: PROJ-12`: the work item becomes the item's, and its text as filed is
kept in a comment. Only an open work item that carries no external id is taken, so another integration's work
items are never touched. (0.5.3 took the first `PROJ-12` anywhere in the text; since 0.5.4 only the line does.)

**The `Filed as:` line, since 0.5.4.** It is one line of an item's text, starting at the first column with
exactly `Filed as: `, followed by one or more references separated by commas: `#N` for a GitHub issue in this
repository, `PROJ-N` for a work item in the mirrored Plane project. `Filed as: #41, PROVE-12` hands the item
one of each. Each mirror reads only its own kind and takes the first; any further one of its kind, and a
first one it could not take (closed, already an item's, held by another integration, not there), is
named in a warning on the run, and the item then gets an issue or work item of its own. An item with no such
line always gets its own. Since 0.5.5 a name on the line that is neither form (`PROJ 12`, `#41 (intake)`) is
named in a warning too, by the GitHub mirror, and the rest of the line is still read.

**The mirror never holds a deploy, since 0.5.0.** Issues and work items are a view of the work, and a host
that waits on a commit's checks before deploying (Railway does) would otherwise wait on that view. So the
workflow runs one script, `tools/toolkit/mirror_run.py`, which ends green whatever happens: a ledger that
cannot be printed or prints nothing, items the mirror refuses (too many left at once), and a write GitHub or
Plane refuses are each a warning on the run, and one issue labelled `mirror-attention` says what went wrong
and in which run. The next clean run closes it. One target failing does not stop the other. In Plane, one
refused work item no longer stops the rest; and when hosted Plane's firewall turns away an item's text (a
ledger quotes shell commands, which can look like an attack), the run warns once and, since 0.5.1, leaves
out only the lines the firewall refuses, each with a notice in its place, so a reader who has Plane and not
the repository still gets the rest. Finding those lines costs a few more refused requests, capped at 20 for
one item and 60 for one run; past the cap the whole text is withheld and the work item says where to read it.

**Releases.** `.github/workflows/release.yml` publishes a GitHub release when a version tag (`v*`) is pushed,
and never creates a tag itself. With serial-build 0.10.0 or later each project's `release-check.sh` is asked
first whether the tagged commit is releasable (every shipped gate accepted, none in flight) and supplies the
notes; anything but a yes stops the job before a release exists. A project without the script is not asked.

**Not built yet.** Issue types and typed issue fields (unproven on the Team plan, so a gate's acceptance
sentence stays in the body); re-ordering sub-issues after they are created (they are created in roadmap order);
a rule on who may create a version tag; taking the package's version from the tag (it is still the literal
`0.0.0`); deploying on a release, which belongs to each project's platform.

Proven on 30 November 2026, against a stand-in for `gh` that keeps a repository's state and answers in the
shapes the real `gh` 2.96 prints:
- applying the manifest the engine generates makes the repository match; a second apply and a second mirror
  run each write nothing; `--check` writes nothing; drift in a label, a variable and the rule is reported
  and put right; a piece GitHub refuses is reported while the rest still applies;
- the mirror opens one issue per item with its parent and blockers, closes a shipped item as completed and
  a vanished one as not planned, reopens one a person closed, leaves other people's labels alone, and writes
  nothing for an empty list or an unknown contract version;
- serial-build's own `gate-items.sh` (0.7.0), run on a freshly scaffolded and scoped project, feeds the mirror:
  12 writes on the first run, none on the second;
- every fixture project still passes all its checks and catches every plant with the new files in.

Proven on GitHub itself the same day, in a private repository of an organisation on the Team plan, scaffolded
from the largest fixture with serial-build's documents rendered in:
- the generated CI passed on its first run on GitHub's Linux runner, every step, with the Postgres container
  and the front end's checks;
- GitHub accepted the manifest as the script sends it (18 changes), `--check` then found no difference, and a
  second apply changed nothing;
- a direct push to `main` was refused ("Changes must be made through a pull request", "Required status check
  check is expected"), even from the repository's administrator;
- a pull request with a planted unused import ran `check` red in under a minute, with the other steps still
  run, and `gh pr merge` was refused: "the base branch policy prohibits the merge";
- a pull request whose `check` passed merged with no approving review, by its own author;
- the mirror did nothing while its variable was unset (the job was skipped); once on, its first run opened
  five issues with the workflow's own token, linked three gates under their stage, linked one blocker and
  closed the shipped gate; a second run wrote nothing and no issue's update time moved;
- the mirror's writes started no workflow: a probe workflow listening for issue events ran zero times for
  them, and twice for one issue a person opened.

The same run found two faults, both fixed: a shipped gate whose record names its stage was not linked under
it, and the first-session prompt's `gh repo create --source . --remote origin --push` stops before pushing,
because the engine has already added `origin`.

Not proven: issue types and typed fields (not built), and what an organisation-level rule of the same name
would do to the script's lookup.

## The deploy map (always, when there are environments)

The `envmap` plugin in this marketplace, vendored: `tools/toolkit/envmap.py` is its CLI, byte for byte, and
`.claude/skills/envmap/` its skill without the plugin-only parts.

**What it does.** `secrets.yaml` names each environment, the git ref that deploys it (staging `main`,
production `v*` unless the intake says otherwise), where it runs (Railway services, Fly apps, Cloudflare
Workers) and the keys each of those needs. Names only; values stay on the platforms.
- Offline, at the project's one local stage and as a step of `check` in CI: the map's schema, a vendor key's
  shape or a `.env` file anywhere git would commit, and each deploying workflow starting only on its
  environment's ref.
- Against the platforms, in `.github/workflows/envmap.yml` on every push and nightly, with read-only tokens
  kept as repository secrets: each declared key present and nothing undeclared; one value per key within an
  environment and a different one across environments, compared by salted hash in memory; each Railway
  service and Cloudflare build deploying from the environment's branch.

**How it fits.** The intake's `deploy` block fills the map; without it the map has environments only. It runs
as `uv run tools/toolkit/envmap.py`, so uv gives it PyYAML from its inline metadata and the project does not
depend on PyYAML (`types-pyyaml` is a dev dependency, for pyrefly). Four plants prove the offline check, five
once a target is declared. The scaffold writes no deploy workflow, so it refuses a target that would need one:
Railway in a tag environment, or a `deployed_by` naming a workflow that does not exist yet.

**What it cannot do.** Mint or set a value; that stays a person's job on the platform. Cloudflare secrets are
write-only and Fly's digest is keyed, so values there are checked by name only (`KEY_UNVERIFIED`). Fly's
deploy-source API is experimental; Cloudflare's build branch needs a user-owned token.

Proven on 30 November 2026 against one local server answering as Railway's GraphQL API, Fly's Machines and
deployments APIs and Cloudflare's Workers and Builds APIs, in the shapes their documentation gives: every
kind of drift is found with its own code, no value reaches any output, and access failures exit 4, 75 or 78.
Not yet run against the real platforms with real tokens.

## Kits (automatic, from the spec)

| Kit | When | What goes in the project | Proven |
|---|---|---|---|
| better-cli (yogin16/better-cli) | a `cli` way in | Its skill, vendored unmodified into `.claude/skills/better-cli/` with its Apache-2.0 licence and a notice | Its marketplace entry fails to install on Claude Code 2.1.294 ("source: Invalid input"); the same plugin installs from a corrected entry. Vendoring needs no install and loads in cloud sessions too. |
| mcp-legibility (DMG-Venture-Studio/mcp-legibility) | an `mcp` way in | The plugin declared in settings; an `mcp-surface` project skill with the server rules; a "to build" check row | Its static probe on a catalog-driven FastMCP surface reads the `instructions=` constant. It reports zero tools, flagging dynamic registration, and a missing resources finding. The skill tells the session both are expected or fixable. |
| agent-house (addyosmani/agent-house) | an `agent_tools` way in, or an adapter wrapping a model SDK | An `agent-runs` project skill: GenAI spans from the model adapter, OTLP/JSON traces per scenario, `agent-house ci` against a baseline; a "to build" check row | A trace written by the Python OpenTelemetry SDK through the skill's encoder scores in agent-house 0.1.2. `ci` exits 1 on a regression. Unknown model ids price at zero, which the skill warns about. |

agentwright, the studio's own plugin for designing agents, is named in the `agent-runs` skill when it is
installed. It is not declared in the project.
