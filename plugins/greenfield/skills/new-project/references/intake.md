# The intake

## The noun test

A candidate is a noun when all three hold:

1. It owns state (tables) or a set of operations whose names share it as subject (`invoice.create`,
   `invoice.send`).
2. Someone does something to it in a sentence the business would say ("the operator voids an invoice").
3. Its job is not to coordinate nouns (that is a flow), carry requests (a way in), talk to the outside
   (an adapter) or be shared foundations (the kernel).

Split a noun when its operations stop sharing one subject or pass about twelve. Merge two when every
change touches both. Prefer three to six nouns at the start. A report that needs a join across nouns is
its own read-only noun.

Verbs: `create`, `show`, `list`, `update`, `archive` or `void`, plus the domain's own (`send`, `record`,
`reserve`). Never `process`, `handle`, `manage` or `do`.

Roles inside a noun, top to bottom:
- `ops`: one function per operation;
- `render`: outward forms;
- `rules`: decisions;
- `store`: its tables and SQL, the only importer of the database driver;
- `model`: frozen records and errors.

Every noun has `ops` and `model`. `store` comes with `owns`. Give `rules` and `render` only to nouns
that need them.

## The file

`intake.json`, one JSON object. The engine refuses anything outside these rules and names every problem
at once (exit 3).

```json
{
  "date": "YYYY-MM-DD",
  "project": {
    "name": "Billing",
    "slug": "billing",
    "package": "billing",
    "summary": "Two sentences: what it is and the problem it removes.",
    "python": "3.12",
    "database": "postgres"
  },
  "repo": {"org": "DMG-Venture-Studio", "name": "billing", "visibility": "private", "remote": "to-create"},
  "people": [{"name": "Ada", "github": "ada-l"}],
  "delivery": {"sources": ["sentry", "railway"]},
  "deploy": {
    "environments": {
      "staging": {"targets": {"web": {"platform": "railway", "project": "<id>", "environment": "staging", "service": "web"}}},
      "production": {"targets": {"web": {"platform": "fly", "app": "billing-web"}}}
    },
    "keys": {"SESSION_SECRET": {"targets": ["web"]}, "ANTHROPIC_API_KEY": {"targets": ["web"], "note": "The drafting adapter."}}
  },
  "surfaces": ["cli", "http", "mcp", "jobs", "agent_tools", "web"],
  "externals": {"surface_frameworks": {"cli": "typer", "http": "fastapi", "mcp": "fastmcp"}, "lazy": ["anthropic"]},
  "nouns": [
    {"name": "invoice", "purpose": "One sentence.", "owns": ["invoices", "invoice_lines"],
     "operations": ["invoice.create", "invoice.send"], "roles": ["ops", "render", "rules", "store", "model"],
     "depends_on": ["customer"], "screens": true}
  ],
  "flows": [{"name": "month_end", "purpose": "One sentence.", "uses": ["invoice.send", "customer.show"]}],
  "adapters": [{"name": "email", "wraps": "httpx", "implements": "Mailer", "purpose": "One sentence."}],
  "authority": {"principals": ["operator", "scheduler"], "spend": ["payment.record"]},
  "first_operation": "customer.create",
  "decisions": {"rejected": ["- An alternative offered and not chosen: why."], "reopens": "What would make this wrong."},
  "addons": {"serial_build": true, "agent_skills": true, "factory": false},
  "owner": {"name": "Ada", "writing": "- Terse and technical.\n- Consequence first."},
  "harness": {}
}
```

| Field | Rule |
|---|---|
| `date` | Today, `YYYY-MM-DD`. |
| `project.slug` | Lowercase letters, digits and hyphens; the CLI command and the distribution name. |
| `project.package` | `snake_case` Python import name; never `utils`, `core`, `lib` or another forbidden name. |
| `project.database` | `postgres` (driver psycopg), `sqlite` (driver sqlite3) or `none` (no noun may own tables). |
| `repo.remote` | `created` (the skill made it), `to-create` (the first session runs `gh repo create`) or `none`. Omit `org` for no remote. |
| `people` | Optional. Each person who works in the GitHub repository, owner first: `name` and `github` (the username, with or without `@`). The first is named in `.github/CODEOWNERS`. None listed: no CODEOWNERS file. |
| `delivery.sources` | Optional. Slugs of the outside services that file reports (`sentry`, `railway`). Each becomes a `source:<slug>` label in `.github/provision.toml`, beside `needs-triage`. |
| `delivery.environments` | Optional. Deployment environments to create on GitHub. Omitted: `staging` (what `main` holds) and `production` (a version tag on `main`). |
| `deploy` | Optional. What `secrets.yaml` starts with: names only, never a value. Every project with environments gets the file, its check in CI and at the local stage, and the `envmap` skill. |
| `deploy.environments.<env>` | One of `delivery.environments`. `staging` deploys from `branch: main` and `production` from `tag: "v*"` unless given; any other environment needs its `branch` or `tag`. `targets` maps a role id (`web`, `worker`) to a Railway service (`project` id, `environment`, `service`), a Fly app (`app`) or a Cloudflare Worker (`account_id`, `script`). Ask for the platform per environment; ids can wait (leave `deploy` out and fill `secrets.yaml` later). |
| `deploy.keys.<NAME>` | `targets`: the role ids that read it. `distinct: false` only for a value that may be the same in every environment. `note`: why it exists. Railway in a tag environment is refused: Railway deploys from branches, so that target needs a deploying workflow, which the scaffold does not write; give `deployed_by` in `secrets.yaml` once that workflow exists. |
| `surfaces` | At least one of `cli`, `http`, `mcp`, `jobs`, `agent_tools`; `web` needs `http`. |
| `externals.surface_frameworks` | Defaults `cli: typer`, `http: fastapi`, `mcp: fastmcp`. Each library gets a one-home contract on its first import. |
| `externals.lazy` | Heavy SDKs that may only be imported inside a function (ruff's `banned-module-level-imports`). |
| `nouns[].operations` | Each `name.verb` for this noun; at least one. |
| `nouns[].roles` | Subset of the five; `ops` and `model` always. Omitted: `ops`, `model`, plus `store` when `owns` is set. |
| `nouns[].depends_on` | Nouns whose `ops` and `model` this one may import. No rings. |
| `nouns[].screens` | With `web`: whether the noun gets a folder in the front end. At least one noun must. Default true. |
| `flows[].uses` | Declared operations from at least two nouns. |
| `adapters[].wraps` | The top-level import name of the outside library (`anthropic`, `httpx`). A model SDK switches the agents kit on. |
| `adapters[].implements` | The PascalCase protocol name the kernel declares for it. |
| `decisions.rejected` | Alternatives offered at intake and not chosen, each with why. These go into the first decision record. |
| `owner.name` | Required with serial-build: the person who runs each demo. |

## The harness block (only with `serial_build: true`)

Every value is in the owner's plain words. These are required:
- `what_it_is`, `who_uses_it`, `today_instead`, `failure_in_a_year`;
- `goals`, `not_this` and `floors`, each as bullets, one `- ` line per item;
- `first_stage` (a slug) and `first_stage_goal`;
- `first_gate_slug` (a slug);
- `first_gate_demo`, which ends with a sentence starting `Break it:`;
- `first_gate_tried_to_break` and `first_gate_acceptance`;
- `later_gates`, which opens with "Later: one line each, until intake writes them out in full." and then
  lists `- slug: what the owner will be able to do` lines, with any further `## Stage: <slug>` headings
  each carrying a `Goal:` line;
- `interview_transcript`, the verbatim record of every question, its options and the answer.

Optional: `commit_policy`, `first_gate_builds`, `first_gate_qa`, `first_gate_decided`, `open_questions`
(`## slug` sections), `worktree_include`.

Keep file paths and dates out of every harness value except the transcript. The harness's canon check
refuses both in the design, the roadmap and the open questions.

The engine derives everything else the harness needs from the spec: the layout table, the commands, the
stack, the toolchain, the generated files, the code paths and the worktree links. The harness's
documents and the scaffold therefore say the same thing.
