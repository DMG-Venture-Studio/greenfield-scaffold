# envmap

`secrets.yaml` declares, by name only, each deployment environment, the git ref that deploys it, where it
runs (Railway services, Fly apps, Cloudflare Workers) and the keys each of those targets needs. `envmap`
checks it: offline in a pre-commit hook, against the platforms in CI. A Claude Code plugin: the CLI, the
`envmap` skill, and a read-only MCP server. The greenfield scaffolder ships the same CLI and skill into every
project it generates, filled from its intake.

```
/plugin marketplace add DMG-Venture-Studio/greenfield-scaffold
/plugin install envmap@greenfield
```

```
uv run envmap.py init     # secrets.yaml, tools/envmap.py, .github/workflows/envmap.yml, the hook, .gitignore lines
uv run envmap.py doctor   # what is still missing, each with its fix
uv run envmap.py list     # environments, refs, targets, keys, syncs (--remote: what each platform holds, by name)
uv run envmap.py check    # --offline in the hook; with the platform tokens in CI
```

`envmap.py` is one file with its dependency (PyYAML) declared inline, so `uv run` needs no install, and `init`
copies it into the repository for CI and the hook. `uvx --from <this folder> envmap` works too.

What it checks, and what it cannot:

- Offline: secrets.yaml's schema (a key repeated in a mapping included); anything shaped like a vendor key in
  a file git would commit; a `.env` file git would commit; that each workflow named in `deployed_by` starts
  only on its environment's ref, and that no other workflow deploys a declared target.
- Against the platforms: each declared key present on its target; names set but not declared; one value per
  key within an environment; distinct values across environments; the branch a platform deploys from.
- Values are compared where a platform returns them (Railway variables, Cloudflare plain-text vars), hashed
  with a per-run salt and dropped. Cloudflare secrets are write-only and Fly's digest is keyed and collides
  on purpose, so those are checked by name only.
- Railway project tokens: the docs say a project token reaches one environment; whether it may read the
  project's service and environment list was not confirmed, so `auth: project` is tested only against a fake.
  An account or workspace token (the default) is the documented path.

Exit codes: 0 ok, 1 findings, 2 usage, 3 not found, 4 auth, 75 transient, 78 config. Tested in
`tests/envmap/` against fake Railway, Fly and Cloudflare APIs.
