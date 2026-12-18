# Coding agents (Cursor, Claude Code): secrets and remote environments

Consumer projects using `catalpa-workspace-tooling` store deploy secrets in SOPS-encrypted `docker/envs/<env>/credentials.yaml` and may run Docker on **remote hosts** for staging/production (`docker_host` in `info.yaml`).

**AI coding agents (e.g. Cursor, Claude Code) can include shell output and file reads in model context**, which may be processed on external infrastructure depending on your editor settings.

The tooling itself does **not** upload secrets to Catalpa or third parties. Risks appear when an agent **decrypts secrets**, **prints credentials**, or **runs deploy commands against staging/prod** without the user intending it.

## Recommended setup (every consumer repo)

Install the agent files from the tooling version the project uses:

```bash
uv run setup-agents            # install or update
uv run setup-agents --status   # per file: current, outdated, missing, or owned by the project; exits 1 if any are outdated or missing
uv run setup-agents --dry-run  # show what would change
uv run setup-agents --remove   # remove the files setup-agents manages
```

Then commit what it wrote, so every contributor's agent gets the same guardrails. Run it again after
bumping the tooling: `--status` reports any file the new version would change.

To keep a local version of a managed file, delete its marker line. `setup-agents` then leaves the
file alone, and `--status` reports it as owned by the project rather than failing on it.

The rules and `.cursorignore` are always installed. Optional rules and skills are chosen in
`tooling.yaml`:

```yaml
agents:
  rules: [worktrees, smoke-tests]   # optional rules; default none
  skills: [dk-stack]                # default [dk-stack]; [] for none
```

Removing a name later removes the file it installed. Skills go in `.claude/skills/<name>/`, read by
Claude Code, with a `.cursor/skills/<name>` symlink to the same directory for Cursor.

| File | Purpose |
|------|---------|
| [`.cursorignore`](../src/catalpa_tooling/share/agents/cursorignore) | Excludes credential and env files, and fetched database dumps, from agent indexing |
| [`secrets-and-agents.mdc`](../src/catalpa_tooling/share/agents/rules/secrets-and-agents.mdc) | No decrypt/show of SOPS or env secrets |
| [`remote-environments.mdc`](../src/catalpa_tooling/share/agents/rules/remote-environments.mdc) | No `dk staging`/`prod`, push, transfer, `clean-images --apply`, or fetch-from-prod without user confirmation |
| [`smoke-tests.mdc`](../src/catalpa_tooling/share/agents/rules/smoke-tests.mdc) | Optional (`smoke-tests`) — `tests smoke` setup and when to run after tooling bumps ([SMOKE_TESTS.md](SMOKE_TESTS.md)) |
| [`worktrees.mdc`](../src/catalpa_tooling/share/agents/rules/worktrees.mdc) | Optional (`worktrees`). Always on: every development task in a `dk worktree`. Also installs Claude Code's worktree hooks ([WORKTREES.md](WORKTREES.md#agents)) |
| [`oss-compliance.mdc`](../src/catalpa_tooling/share/agents/rules/oss-compliance.mdc) | Optional (`oss-compliance`) — `tests compliance` after dependency bumps ([COMPLIANCE.md](COMPLIANCE.md)) |
| [`dk-stack` skill](../src/catalpa_tooling/share/agents/skills/dk-stack/SKILL.md) | Default skill — how an agent brings up, reaches and checks the local `dk dev` stack. Project specifics go in the consumer's own `run-app` skill beside it |

### Managed files

Each file `setup-agents` writes carries a line saying so (an HTML comment after the frontmatter
in `.mdc` and `SKILL.md`, a `#` comment in `.cursorignore`). Those files are the tooling's: local
edits are overwritten on the next run. To keep a local version, delete that line. The file is then
the project's, and `setup-agents` leaves it alone unless run with `--force`.

A file that already exists without the line is left alone too, unless it is identical to the
bundled copy (a rule copied by hand from the same version), in which case it is adopted. Copies
from an older version need `--force` once. A real directory where a skill's `.cursor/skills`
symlink would go is never replaced.

### Claude Code

Claude Code reads neither `.cursor/rules/` nor `.cursorignore`, so `setup-agents` gives it the same
guardrails in its own formats:

| Cursor | Claude Code | How |
|--------|-------------|-----|
| `.cursor/rules/<rule>.mdc` | `.claude/rules/<rule>.md` | Converted from the same source. A rule scoped by `globs` gets them as `paths:`. Every other rule loads at each session start, including ones Cursor applies only when the agent picks them by description |
| `.cursorignore` | `Read(...)` deny rules in `.claude/settings.json` | One rule per pattern, from the project's own `.cursorignore` if it has taken it over (marker deleted), otherwise from the bundled one plus the dump lines below. A pattern with a `/` is anchored at the directory Claude Code was started in, normally the repo root (`Read(/docker/envs/**/credentials.yaml)`). One without a `/` matches at any depth under that directory (`Read(.env)`) |

`.claude/settings.json` is the project's file too: allow rules, env, hooks. `setup-agents` only adds
its own deny entries to `permissions.deny`, leaving everything else as it is. JSON can't carry a
marker, so it lists the entries it added in `.claude/setup-agents.json`; commit that file with
`settings.json`. Only recorded entries are ever removed: `--remove` takes them all out (deleting
`settings.json` only if nothing else is left), and a run after a tooling bump drops any the new
version no longer has. A deny entry the project already had is never recorded, so it stays.

With the `worktrees` rule selected, `setup-agents` also adds Claude Code's `WorktreeCreate` and
`WorktreeRemove` hooks (`dk worktree claude-hook create|remove`), recorded under `hooks` in the
same file. Dropping the rule takes them out again. A project's own hooks, including its own
worktree hooks, are left alone. [WORKTREES.md](WORKTREES.md#claude-code-worktrees) covers what
they do. A
file that isn't a JSON object is reported, left alone, and fails `--status`; `--force` doesn't
change that.

Start Claude Code from the repo root. Deny patterns are anchored where it starts, so a session
started in `frontend/` isn't covered by `Read(/docker/envs/**/credentials.yaml)`, or by
`Read(.env)` for a `.env` above it.

What the deny rules do not do:

- **They're not an index exclusion.** They block Claude Code's file tools and the shell commands
  it recognizes as file reads (`cat`, `head`, `sed`, redirections). They don't block a `grep -r`
  across the tree, or a script that opens the file itself. `secrets-and-agents` still says not to
  try, and Claude Code's sandbox (`sandbox.filesystem.denyRead`) is the OS-level control if a
  project wants one.
- **They have no exceptions.** `!.env.example` keeps `.env.example` visible to Cursor, but
  `Read(.env.*)` hides it from Claude Code.

Each worktree checkout also gets a gitignored **`AGENTS.local.md`** at its root (from `create`; refreshed on `dk worktree up` / `context`) with slug-specific origins and command hints. Add `worktrees` to `agents.rules` when using parallel worktrees.

## Local vs remote environments

| Typical env | `docker_host` | Agent default |
|-------------|---------------|---------------|
| `dev` | (none) | Local Docker — safe for routine dev commands |
| `full` | (none) | Local prod-like stack |
| `staging`, `prod` | `ssh://…` | **Remote** — confirm with user before any `dk` command |

Check `docker/envs/<env>/info.yaml` for `docker_host`. Custom env names follow the same rule: if `docker_host` is set, treat as remote.

## Secrets: what `.cursorignore` and the Claude Code deny rules exclude

- `docker/envs/**/credentials.yaml` (including SOPS ciphertext)
- `docker/envs/**/dc-backup-tls.yaml` (private backup CA / server PEMs)
- `docker/envs/**/dc-backup.yaml` (Garage rpc/admin secrets)
- `docker/envs/**/*credentials.plain.yaml`
- `.env`, `.env.local`, and other `.env.*` (except `.env.example`, for Cursor only)

Adjust paths if your manifest uses different `paths.deploy.envs_dir` or `paths.env_local`.

### Fetched database dumps

`dk fetch db` writes a dump into the working tree, and it can be production data. `setup-agents`
therefore adds a generated block to `.cursorignore` (and so to the Claude `Read(...)` deny rules),
built from `tooling.yaml`:

- `paths.fetch_db_dump` and `paths.fetch_metabase_db_dump` (when set), e.g. `docker/postgres/dumps/db.custom`
- the folder of each, e.g. `docker/postgres/dumps/**` (skipped when the dump sits at the repo root)
- the usual dump suffixes: `*.custom`, `*.dump`, `*.sql.gz`, `*.pgdump`

The folder rule hides the dump's whole parent folder: a dump in `docker/postgres/` hides everything
under `docker/postgres/`. Keep dumps in a folder of their own.

A configured path such as `./a/b` or `a//b` is normalised first. Glob characters in a path
(`[`, `*`, `?`) are not escaped and would be read as patterns; avoid them in dump paths.

`*.sql` is not listed: it would also hide migrations, fixtures and schema files from agents. A plain
SQL dump kept elsewhere is not covered unless you add it to your own `.cursorignore`.

The lines follow `tooling.yaml`: change a dump path, re-run `uv run setup-agents`, and
`setup-agents --status` reports an install without them as outdated. Because the suffix lines
are always added, every install that was up to date shows as outdated in `--status` until
`uv run setup-agents` is re-run. A project that has taken over `.cursorignore` (marker line
deleted) gets nothing: it keeps its own file and must add these lines itself.

Limits:

- A `Read(...)` deny stops Claude Code's file-read tool. It does not stop a shell command on the same
  file (`cat`, `pg_restore -l`); that needs permission rules for shell commands, a separate piece.
- Cursor honours `.cursorignore` for indexing and context; whether it stops every read is Cursor's business.
- Dumps already on disk stay readable by anything else. This only changes what the agents' tools are told to refuse.

## Safe validation (agents and humans)

```bash
# Encrypted credentials exist
test -f docker/envs/staging/credentials.yaml

# SOPS decrypt works — no secret printed
sops -d docker/envs/staging/credentials.yaml >/dev/null && echo "SOPS OK"

# Compose valid locally (not on staging)
uv run dk dev compose config --services
```

Do **not** use `sops -d … | head`, `gopass show`, or `dk staging compose config` to “inspect” secrets or expanded remote env in an agent session.

## Remote commands that need user confirmation

Examples (non-exhaustive):

- `uv run dk staging`, `uv run dk prod compose down`
- `uv run dk push`, `uv run dk transfer`
- `uv run dk clean-images --apply` (deletes GHCR package versions; dry-run without `--apply` is read-only but still needs a GitHub token with `read:packages`)
- `uv run dk fetch db`, `uv run dk fetch media`
- `ssh` to hosts named in `info.yaml`

## Dev environments

Some projects put low-risk dev defaults in `docker/envs/dev/info.yaml`. OAuth client secrets should live in optional dev `credentials.yaml` or encrypted files when possible. Agents can still read plaintext `info.yaml` — keep production-like secrets out of it.

## Related docs

- [QUICKSTART.md](../QUICKSTART.md) — consumer install, first droplet / deploy, remote-env confirmation after `docker_host`
- [README.md](../README.md) — [GitHub PAT scopes (GHCR)](../README.md#github-pat-scopes-ghcr), `site_origin`
- [GHCR_CLEANUP.md](GHCR_CLEANUP.md) — `dk clean-images` usage and retention config
- [SMOKE_TESTS.md](SMOKE_TESTS.md) — `tests smoke` contract and authoring tests
- Consumer `docker/envs/README.md` — per-env credentials bootstrap
