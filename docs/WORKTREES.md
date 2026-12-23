# Isolated git worktrees (`dk worktree`)

Create parallel git checkouts for feature or maintenance work, each with its own Docker Compose project, Postgres volumes, and `*.localdev.temp.build` hostnames — while keeping the familiar `dk dev` command.

## Quick start

From the **main** checkout (no `cd` / direnv required for day-to-day `dk`):

```bash
uv run dk worktree create my-feature --up
# or: create then up separately
uv run dk worktree create my-feature
uv run dk worktree up my_feature
```

Open `https://{project}-dev-{slug}.localdev.temp.build` (printed by `create`). Optional: `cd .worktrees/<slug> && uv sync` when editing that tree; **File → Add Folder to Workspace** in Cursor/VS Code.

`create --up` ensures the shared local proxy and runs remapped compose `up -d`. It does **not** run `manage migrate` — run that when needed:

```bash
uv run dk --worktree my_feature dev manage migrate
```

## Control from the main checkout

| Flag / command | Purpose |
|----------------|---------|
| `dk --worktree <slug> …` / `dk -W <slug> …` | Retarget any `dk` command at `.worktrees/<slug>` (process `chdir` only — no shell direnv) |
| `dk worktree up/down/restart/logs/status` | Lifecycle for the remapped stack without spelling `dev up -d` |
| `dk worktree context [--json]` | Agent/human identity (refreshes `AGENTS.local.md`) |
| `dk context [--json]` | Every env's origins and compose project, plus the worktree's `base_ref`/`base_commit`; also works in the main checkout |
| `dk worktree seed <slug>` | Re-seed that worktree from main without entering it |

Examples:

```bash
uv run dk --worktree onboarding dev manage migrate
uv run dk worktree up onboarding
uv run dk worktree logs onboarding -f
uv run dk worktree context onboarding --json
uv run dk worktree seed onboarding -y
```

## Layout

| Path | Role |
|------|------|
| `.worktrees/<slug>/` | Git worktree (gitignored from the parent) |
| `.catalpa-worktree.yaml` | Gitignored overlay at the worktree root |
| `AGENTS.local.md` | Gitignored agent context (written on create; refreshed on `up` / `context`) |

`create` appends `.worktrees/`, `.catalpa-worktree.yaml`, and `AGENTS.local.md` to the repo `.gitignore` when missing — commit that change once per consumer. When `.gitmodules` is present, **`create` initializes each submodule shallowly (`--depth 1`)**, preferring **`--reference` from the matching path in the main checkout** (already present locally — fast / offline). If that path is missing, it falls back to a remote fetch. Use `--full-submodules` for a full history clone, or `--no-submodules` to skip.

Slug sanitization: hyphens become underscores in the directory and compose project (`my-feature` → `my_feature`).

## Overlay behavior

When `.catalpa-worktree.yaml` is present and you run `dk <base_env>` (default `base_env: dev`):

- Remaps `COMPOSE_PROJECT_NAME` → `{compose_project_default}_dev_{slug}`
- Remaps `site_origin` → `https://{project}-dev-{slug}.{site_origin_base}`. An env with several `site_origin` entries gets one worktree origin per entry: `-{slug}` goes after the first label (`getbero-site-dev.X` → `getbero-site-dev-{slug}.X`). `CADDY_SITE_ADDRESS`, `DOMAIN`, `DJANGO_EXTRA_CSRF_ORIGINS` / `DJANGO_EXTRA_ALLOWED_HOSTS` (and their `BERO_*` twins), `DK_PROXY_EXTRA_HOSTS`, the proxy routes and `dk context` carry all of them; `admin.`/`stats.` role hosts hang off the first only. A project that maps hostnames to its own records (Wagtail `Site`s) must do that mapping itself (#133)

`create` cuts a new branch from **`origin/<base branch>`, fetched first**. `--base-branch`
defaults to the main checkout's current branch. A local branch's configured upstream is used
when it has one (`dev` tracking `origin/develop` fetches `develop`). The local branch is left
alone: it is usually the one checked out in the main checkout, and often behind. A tag or SHA
is used as-is, and there is no fetch without the remote.

- A local branch with commits not on the remote is cut from as-is, so unpushed work isn't lost.
- A local branch that was never pushed (no upstream, no `origin/<branch>`) is not fetched.
- `--local-base` cuts from the local branch without fetching.
- When the fetch fails, `create` uses the last-fetched `origin/<branch>`, or the local branch
  if there is none.

When the worktree is cut from a local branch, `create` warns
`worktree is N commits behind origin/<branch>`. The new worktree branch has no upstream, so a
plain `git push` never targets the base branch.

`create` also records what a new branch was cut from: `base_ref` (for example `origin/main`,
or the tag name) and `base_commit`. Neither is recorded when `--branch` names a branch that
already exists, or for worktrees created before this was added. `base_ref` is omitted when
`HEAD` was detached. `dk context` and `dk worktree context` report both.
- Rewrites role / Caddy origins (`admin.*`, `stats.*`, etc.) from the new primary
- **Does not** remap remote envs (`docker_host: ssh://…`)

### Other local envs in a worktree

A worktree isolates **one** env, its `base_env` (default `dev`). `dk --worktree <slug> <env> ...` for any other
*local* env would act on the main checkout's stack for that env, so `dk` refuses it (exit 2) instead of sharing:
a bare `dk <env>`, `start`/`stop`/`restart`/`exec`, `wipe`, `manage`, `restore`/`db`/`bkp_db`/`files`/`bkp_files`,
`pull_media`, `ensure_volumes`, `storage`, `docker`, `trust-caddy-cert`, `dk transfer` to or from that env, and every
`compose` subcommand except `config`, `ps` and `logs`. That includes `--dry-run` of them. `dk <env> ps`, `logs` and
`compose config|ps|logs` still run, with a one-line stderr note that they run against the main checkout's stack, and
`info` runs as usual (no note). Commands that act on hosts or files rather than the local stack (`host`, `zabbix`,
`dc-backup`, `secrets`, `render`, `check`, `diff`, `apply`, `fcos`) are not covered. Remote envs
(`docker_host: ssh://...`) are untouched, except that `tests --env <env>` refuses any env but the base env.

For a separate compose project for `full`, make a worktree whose base env is `full`:
`dk worktree create <name> --base-env full` (its own branch; one base env per worktree, so `dev` and `full`
need two worktrees). Read from the code, not run: the project is `{compose_project_default}_full_{slug}`, with its own
origins; `create` seeds it from the main checkout's `full` stack by default (and may start and stop main's `full` db
to dump it), and `remove` tears down that project. Not checked: a fixed published host port, or a production-like
`full` behind the localdev proxy. `create` refuses a `--base-env` with no `info.yaml` or with an `ssh://`
`docker_host`.

**Tests:** `uv run tests ci`, `tests guest` and `tests functional` run inside a worktree with the same overlay, so the pre-PR gate checks the worktree's code in its own compose project and `guest`/`functional` drive its origin. Run them with the base env (the default); `--env full` from a worktree is refused because the overlay can't remap it. See [other envs](#other-local-envs-in-a-worktree).

Other envs: see [other local envs](#other-local-envs-in-a-worktree). Media is seeded between the two stacks' **media storages** — the named volume a Docker project serves from, or its host bind — so the copy reaches the stack rather than a host directory the stack never mounts.

**Proxy:** `dk worktree up` ensures the shared reverse proxy and registers remapped routes on compose `up`. Main and worktree stacks get distinct hostnames and upstreams. Each `up` adds or replaces only its own routes, by route id, so several worktrees can be brought up at the same time. Afterwards it reads the routes back, and fails if its own route is missing (since #110).

## Commands

```
dk --worktree <slug> | -W <slug>   # global: target a worktree for the rest of the argv
dk worktree create <slug> [--branch NAME] [--base-branch REF] [--local-base] [--base-env dev] [--up] [--no-submodules] [--full-submodules] [--no-seed] [--dry-run]
dk worktree up [slug] [--dry-run]
dk worktree down [slug] [--dry-run]
dk worktree restart [slug] [--service NAME …] [--dry-run]
dk worktree logs [slug] [-f] [SERVICE …] [--dry-run]
dk worktree status [slug]
dk worktree context [slug] [--json]
dk worktree list
dk worktree info [slug]
dk worktree seed [slug] [--db|--media] [--from DIR] [--dry-run] [-y]
dk worktree remove <slug> [--wipe] [--keep-stack] [--dry-run] [-y]
```

- **create** — worktree + overlay + `AGENTS.local.md` + submodule init; seeds DB + media from the main checkout's base env by default (`--no-seed` to skip). Pass **`--up`** to proxy + compose up after create.
- **up / down / restart / logs** — remapped compose lifecycle via the worktree overlay (volumes kept on `down`).
- **status / context** — stack status (`running` / `stopped` / `unknown`) and agent-oriented identity.
- **seed** — re-run `pg_dump` / restore from the main checkout’s base env compose project, plus a copy of that stack's media storage (volume or bind) onto the worktree's. The media copy replaces whatever the destination held, and takes Wagtail originals and renditions together from the same source stack as the dump, so image rows and files stay consistent. A source with no media is skipped, not an error; the final line reports what each step did. After the database step, the project's `ops.post_db_restore` hooks run against the worktree's stack (subject to their `envs` list, matched against the base env). The copied rows still name the main checkout's hosts, so a hook that rewrites them, such as Wagtail `Site` rows, should take the worktree's host from `{site_host}` or `{site_origin}`. See [post-restore hooks](../README_PGBACKREST.md#post-restore-hooks-opspost_db_restore--opspost_metabase_db_restore). The restored tables, views, sequences, functions and types are owned by the app's database role, as in the main stack, so the worktree's migrations can alter them. With `native.reset_db.postgis` the restore runs as `postgres` and then hands them over; PostGIS's own objects stay with `postgres` (since #163).

### Seeding more than one file volume

The media storage is one volume, chosen from `ops.restic.data_volume` (default `django_media`).
If the project keeps files in other named volumes as well, such as private uploads or public
documents, the seed copies those too when they are listed in either of two places in
`tooling.yaml`:

- **`ops.restic.data_volumes`**: every volume restic backs up is seeded, so a project that lists
  its file volumes there for backups needs nothing more
  ([README_RESTIC.md](../README_RESTIC.md#more-than-one-file-volume)).
- **`worktree.seed_volumes`**: for volumes to seed that restic doesn't back up.

```yaml
worktree:
  seed_volumes:
    - django_private_uploads
    - django_public_documents
```

Each entry is a compose volume key, the same kind of name as `ops.restic.data_volume`. Each is
copied from the main checkout's stack to the worktree's in the same way as the media storage,
and gets its own line in the output and in the final summary. A key that either stack's compose
file does not declare is reported as skipped. Listing the media volume again is harmless.

Otherwise, `seed` prints a line for every other named volume the web service mounts,
saying it was not seeded. The database is copied whole, so rows that point at files in an
unseeded volume will be missing their files in the worktree. Volumes the app regenerates, such
as collected static files, don't need seeding; ignore their lines.
- **remove** — `compose down` for the remapped project, then git worktree remove. **Volumes and
  built images are kept**; the command prints how to reclaim them. Since 1.4.1: before that, the
  stack was left running for a project name that no longer had a checkout.
- **remove --wipe** — the same, but `compose down -v`, then removes everything else the
  worktree's compose project owns. Destroys that worktree’s database and uploads — there is no
  undo. It removes:
  - every volume the compose file declares, `external:` ones included (Compose never deletes
    `postgres_data`, `django_media`, `caddy_data`, `postgres_conf` or `pgbackrest_conf` itself);
  - every `ops.restic.data_volumes` and `worktree.seed_volumes` volume, as `<project>_<key>`
    (whether or not the compose file marks it `external:`);
  - any other volume Docker labels with the project, such as one whose key has since been
    renamed;
  - the images the stack built: `<project>-<service>` for each service with `build:` and no
    `image:`. A service that names an `image:` shares it with the main stack and other
    worktrees, so that image is never removed. An image that can't be removed is reported but
    doesn't stop the remove.

  **`--wipe --dry-run` prints that same list**, one `docker volume rm` or `docker image rm` line
  per item, before anything is touched. The real run removes exactly the listed items. Volumes
  that `down -v` has already taken show as "already absent (skipped)".
- **remove --keep-stack** — the pre-1.4.1 behaviour: retire the checkout and leave the stack up.
  Mostly useful when the Docker daemon is not running and you want the checkout gone anyway.

If the teardown fails, the checkout is deliberately **kept** so the command can be re-run —
removing it would strand whatever could not be cleared under a name nothing can look up.

## Agents

A project that lists `worktrees` under `agents.rules` in `tooling.yaml` opts in to
**worktree-first development**: agents do every development task in a `dk worktree`, never in
the main checkout. `uv run setup-agents` installs the always-on `worktrees` rule (Cursor and
Claude Code) and Claude Code's worktree hooks below.

### Claude Code worktrees

Claude Code makes its own worktrees with a plain `git worktree add` under `.claude/worktrees/`.
That happens for `claude --worktree <name>`, EnterWorktree, and subagents with
`isolation: worktree`. Such a worktree has no overlay, so it would share the main checkout's
stack. With the `worktrees` rule, setup-agents adds two hooks to `.claude/settings.json`, and
Claude Code runs them instead:

| Hook | Runs | Does |
|------|------|------|
| `WorktreeCreate` | `dk worktree claude-hook create` | Asks `origin` for its default branch (`git ls-remote --symref`, since the local `origin/HEAD` can be stale), fetches it, and runs `dk worktree create <name> --base-branch origin/<default> --no-seed`. The new `.worktrees/<slug>` path is the only output on stdout; everything else goes to stderr. |
| `WorktreeRemove` | `dk worktree claude-hook remove` | Runs `dk worktree remove <slug> -y`, which stops the stack and keeps its volumes. Then `git branch -d` on the worktree's branch, which keeps it unless it is merged or fully pushed. It refuses any path outside `.worktrees/`. |

Some details:

- The hooks run `uv run dk` in `$CLAUDE_PROJECT_DIR`, the main checkout, using that checkout's
  installed tooling version.
- No seed and no stack keeps parallel subagents cheap. Run `dk worktree seed <slug> -y` and
  `dk worktree up <slug>` when the task needs the running app.
- Claude Code doesn't remove subagents' worktrees. Remove them with `dk worktree remove`.
- If the stack can't be stopped (for example, Docker isn't running), remove fails and leaves
  the worktree in place, as `dk worktree remove` does.

Without the rule: prefer `dk worktree create --up` for parallel feature work. Each worktree gets `AGENTS.local.md` with slug, origins, and command hints. Use `dk worktree context --json` from automation. Control stacks with `dk worktree up/down` or `dk --worktree <slug> …` from the main checkout. Never use worktree overlays for remote deploy envs.

See also [AGENTS_AND_SECRETS.md](AGENTS_AND_SECRETS.md) and [DK_COMMAND_TREE.md](DK_COMMAND_TREE.md).
