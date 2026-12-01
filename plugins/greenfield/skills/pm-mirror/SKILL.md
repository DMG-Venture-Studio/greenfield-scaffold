---
name: pm-mirror
description: Give a repository the project-management mirror: its serial-build ledger (roadmap, plan, shipped record, open questions) shown as GitHub issues, with issue forms, a shared queue label, and optionally the same items in Plane. Works on a repository that already exists and on a new one. Use when the user wants issues or a board that follow the roadmap, wants to "adopt" or "set up" the PM mirror, wants Plane connected, or asks why a repository has no mirror.
argument-hint: Optional path to the repository; defaults to the current one
---

Repository, if given: $ARGUMENTS

Make the repository's ledger visible where people look for work, without moving the record out of the
repository. The ledger is the files serial-build keeps in each project folder: the roadmap, the plan in flight,
the record of what shipped and the open questions. A deterministic script turns them into GitHub issues, and
optionally Plane work items, on every push to the default branch. Nothing is ever read back from an issue or
from Plane into the ledger: to change an item, change the ledger; to ask for something, file an issue.

## Ground rules

- **Dry run before the first write, every time.** Show the counts and stop if anything would be closed or
  duplicated that the user does not expect.
- **Nothing is lost on a takeover.** Before the first write to a repository that already has mirrored issues,
  save every issue with its comments to a file (`gh issue list --state all --limit 1000 --json
  number,title,body,state,stateReason,labels,milestone,assignees,comments,url`) and say where it is. The
  mirror itself keeps, as a comment, any text of an old issue its new body does not carry, relabels the old
  mirror's closed issues so they stay findable, and refuses to run when more than a few items would close at
  once.
- **Never both mirrors.** A repository with an older mirror (`tools/pm/pm_mirror.py`) loses it in the same
  change that brings this one in. The new one takes over the old one's issues through their old marker.
- **An existing repository changes through a branch and a pull request**, never a push to its default branch.
- **A secret never passes through this conversation.** Ask first where this repository keeps its secrets. If
  it uses a secrets manager (Doppler, Infisical, 1Password), the key goes there and reaches GitHub Actions
  through that manager's own sync to the repository's Actions secrets, so the workflow stays as it is. Only
  when there is none does the user run `! gh secret set PLANE_API_KEY`. Either way the user types the value;
  do not ask them to paste a key, do not read one from a file, and list a manager's secrets by name only.
- **Tools, in this order:** a connected server for the service (the Plane connector, a GitHub connector),
  then `gh` and the service's API, then the browser for a screen that has no API. Say which one you used.
- **Recurring spend needs the user.** Nothing here calls a model on a schedule. If a step would, stop and ask
  with a cost per day.

## 1. See what is there

```bash
ENGINE="${CLAUDE_PLUGIN_ROOT}/engine"
[ -f "$ENGINE/adopt.py" ] || ENGINE=$(dirname "$(find "$HOME/.claude" -path '*greenfield*/engine/adopt.py' 2>/dev/null | head -1)")
py() {
  if python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then python3 "$@"
  else uv run --no-project --python 3.12 python "$@"; fi
}
py "$ENGINE/adopt.py" --dest <repo> --check
```

It prints JSON and writes nothing: the project folders it found (each holds `.claude/serial-build.json`),
each file it would add or change, and notes. Read the notes aloud in plain words: a project with no
`scripts/serial-build/gate-items.sh` cannot be mirrored until serial-build copies that script in, and an older
mirror must go.

A repository this plugin scaffolded already has every piece. Only the switch (step 5) and Plane (step 6) remain.

## 2. Ask once

One AskUserQuestion round, recommended option first:

- **Switch the mirror on now?** Recommend yes when the repository is on GitHub.
- **A rule on the default branch?** It makes the default branch take only pull requests whose named CI job
  passed, with no approving review required. Recommend it when the repository already has CI with a job whose
  name will not change, and name that job. Never add it silently, and not at all when there is no CI.
- **Who files reports from outside?** An error tracker, the deploy platform (`sentry`, `railway`). Each gets a
  `source:` label. None is fine.
- **Plane as well?** Explain in one line: the same items in a Plane project, for people who do not use GitHub.

## 3. Install the pieces

On a new branch of the repository:

```bash
py "$ENGINE/adopt.py" --dest <repo> [--mirror-on] [--require-check <job>] [--source <name>]...
```

Then, for each project folder the report named, copy serial-build's two scripts in. They live in the
serial-build plugin, which is not installed where the workflow runs, so each project carries its own copy:

```bash
SB=$(dirname "$(find "$HOME/.claude" -path '*serial-build*/scripts/gate-items.sh' 2>/dev/null | head -1)")
sh "$SB/gate-items.sh" --install <folder>
[ -f "$SB/release-check.sh" ] && sh "$SB/release-check.sh" --install <folder>
```

If the repository has an older mirror, remove `tools/pm/`, its workflow and anything that runs its tests, in
this same change.

Then run the repository's own checks once, before the dry run, because a repository with strict rules may
refuse the copied scripts:
- If its serial-build config lists paths per review lane (`red.lanes`), every tracked file must fall in one.
  Add `scripts/serial-build/*` to the tooling lane, or ask the user which lane it belongs in.
- If it has rules about words or content (some refuse a word such as "owner"), they may refuse the scripts'
  text. Report exactly what refuses and let the user decide the exemption; never loosen such a rule silently.

## 4. Dry run, then open the pull request

From the repository root, for each project folder (`<folder>` is `.` for a project at the root):

```bash
sh <folder>/scripts/serial-build/gate-items.sh <folder> > /tmp/items.jsonl
py tools/toolkit/issue_mirror.py /tmp/items.jsonl --project <folder-or-empty> --dry-run
```

It reads GitHub and prints every write it would make. Report four numbers: issues it would open, issues it
would edit in place, issues it would close, and issues it would reopen. On a repository with an older mirror
the right answer is nearly all edits, at most a handful of new issues (the stages, which the older mirror never
made), and no close the user cannot explain. Stop and show the list if that is not what you see.

Then commit, push the branch and open the pull request. Merge it only once its checks pass.

## 5. Put the settings on GitHub

```bash
py tools/toolkit/github_provision.py --check     # what differs; writes nothing
py tools/toolkit/github_provision.py             # apply
```

It creates the labels, sets the switch, and adds the branch rule if one was asked for. Give each `by hand`
line it prints to the user; do not report those as done. The one that matters: "Auto-close issues with merged
linked pull requests" must be off, or GitHub closes an item's issue at merge, before anyone accepted the work.

**A GitHub Project board, if the repository has one.** Set the variable `PM_PROJECT` to `<owner>/<number>` and
the secret `PM_PROJECT_TOKEN` to a fine-grained token with read and write access to the organisation's
Projects and read access to Issues on this repository. Without the second permission GitHub answers "resource
not found" when the mirror adds an issue of a private repository. A view on the board that filters by a label
must name `ledger`, the label every mirrored issue carries; when the repository had an older mirror, change a
filter of `label:pm` to `label:pm,ledger` before the first run, so the board never goes empty.

The first push to the default branch that touches the ledger runs the mirror. To run it at once, or to see a
dry run in the workflow's own log: `gh workflow run ledger-issues.yml [-f dry_run=true]`. The workflow never
ends red because of the mirror, so that no deploy waits on it: what went wrong is a warning on the run and one
open issue labelled `mirror-attention`, which the next clean run closes. Check for that issue after a run.

## 6. Plane, only if the user wants it

Plane is arranged in one way here: **one workspace for every business, one project per product, one teamspace
per business** holding that business's projects. Find what exists before creating anything.

1. **Sign in.** Use the Plane connector's tools. If it is not signed in, start its sign-in and give the user
   the link. Without a connector, the API needs a key, which is step 3's secret, so do the reading in the
   browser instead.
2. **Find or make the project.** List the workspace's projects. If the product has none, propose a name and a
   short identifier and create it once the user agrees. Add it to the business's teamspace; create the
   teamspace if the business has none (teamspaces are a paid feature, switched on in the workspace's settings,
   and switching them on cannot be undone, so ask first).
3. **The key.** A personal access token is made only in Plane's web screens (Profile settings, Personal access
   tokens) and shown once. Ask the user to make one and store it as `PLANE_API_KEY` where the repository keeps
   its secrets (see the ground rules), so that it arrives as the Actions secret of that name.
   Offer to open that screen in the browser; never read the token off it.
4. **Point the workflow at the project.** Add to `[variables]` in `.github/provision.toml`:
   `PLANE_WORKSPACE = "<the workspace's slug>"` and `PLANE_PROJECT = "<the project's id>"`, then apply with
   `github_provision.py`.
5. **Dry run in the workflow**, where the key lives: `gh workflow run ledger-issues.yml -f dry_run=true`, and
   read the line that starts "Plane," in the mirror step's log. Then run it for real and confirm a second run
   reports no writes. The run ends green even when Plane refuses something, so read the log and look for an
   open issue labelled `mirror-attention`. "written escaped" in the summary means hosted Plane's firewall
   turned an item's text away and the mirror sent it again in a form the firewall lets through: the work
   item shows the whole text and nothing needs doing. A warning that an item's "text was refused" means that
   did not help either: the work item shows the rest and marks each line left out (or, when the lines could
   not be found, links to the repository instead). Neither needs action; to show the line in Plane too,
   reword it in the ledger.
6. **Only if asked:** connecting Plane's own GitHub integration, or its agent, is done in Plane's screens.
   They are separate from this mirror, and the mirror never needs them. Do not let Plane's integration also
   sync issues both ways for the same project: two writers would fight.

## 7. Report

Consequence first, in at most ten lines: what people can now see and where; what was installed; the dry run's
four numbers and the live run's; what is still the user's to do by hand; and what was not done and why.

## Running it again

Every step is safe to repeat. `adopt.py --check` and `github_provision.py --check` report drift and exit 0
when nothing differs; a second mirror run writes nothing.
