# M8: secrets as files: status, and how to continue

Status as of 2026-12-02. Part of [TOOLING_2.md](TOOLING_2.md) (rows M8 and M8q); issue
[#149](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/149). This page is for
whoever picks the work up next, human or agent: what is done, what is decided, what is open, and how
the hand-tests were run. It does not repeat the designs; it points at them. Check the live state
before trusting the tables below: `gh pr list`, `gh issue view 149`, the project board.

**Why.** An infostealer collected process environments on staging (2026-10-26). dk passed every
credential to containers as environment variables, which `/proc/<pid>/environ` (and, for compose,
`docker inspect`) shows. The fix is that the app reads a file, so the value is in no environment.
An entrypoint that exports a value it read from a file does not help: the exported value is in
`/proc/<pid>/environ` again. The app itself must read the file.

## Where the designs are

| Topic | File |
|---|---|
| Compose hosts: compose `secrets:` from `environment:`, the app reads `<NAME>_FILE`; what was tested; the Django helper; migration | [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md) |
| pgBackRest settings as `PGBACKREST_*` plus a 0600 conf file written by the entrypoint | [PGBACKREST_ENV.md](PGBACKREST_ENV.md) |
| Quadlet (Fedora CoreOS) hosts: compose secrets as Podman `type=mount` secrets; the Q1 to Q5 build plan, per-slice status and hand-test results | [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#quadlet-hosts-fedora-coreos) |
| The wider ten-slice plan, with the maintainer's five decisions | comments on #149 (the spike comment and "Maintainer decisions on the spike") |

## Compose and Bero slices (the plan on #149)

| # | Slice | State |
|---|---|---|
| 1 | pgBackRest as `PGBACKREST_*` env, additive (dk) | merged (#275; follow-up #278 stopped empty `PGBR_S3_WRITE_*` defaults counting as credentials) |
| 2 | Remove the pgBackRest conf volumes and their code (dk) | **split into three, planned 2026-12-03.** `pgbackrest_volume_config.py` (1,800 lines) mixes the conf-volume code (A, to delete), generic stack-volume helpers other modules import (B, to keep) and pgBackRest operations that read the volume (C, which need another source for credentials). **2-pre:** move B into its own module, no behaviour change (in progress, branch `chore/149-split-stack-volumes`). **2a (required):** for an opted-in project the group-C one-offs (`stanza-create --no-online`, the repository probe, `verify`, and `restore` via `compose run --entrypoint`) get credentials through the `pgbackrest-secret-conf` helper that the image provides: contract in [PGBACKREST_ENV.md](PGBACKREST_ENV.md#one-off-containers-the-pgbackrest-secret-conf-helper-contract-v1-proposed), which also lets Q5's refused quadlet one-offs work; depends on Bero slice 6. **2b (deferred to 2.x, decided 2026-12-03; not part of 2.0.0):** delete group A and port about 51 test references once every compose project has migrated. Not needed for the security goal: the S3 key in the conf volume is a file, not an environment variable. Risks for 2b: `db restore`, a recreate of a real `db`, two sources of `archive_command`, a changed stanza name breaking the backup chain, stale volumes left on hosts |
| 3 | Zabbix PSK as a file on compose hosts (dk) | not started (the quadlet one is Q3, below) |
| 4 | restic secrets as files on compose hosts (dk) | not started (the quadlet one is Q4, below) |
| 5 | `check` probe for declared secrets | merged (#276 for rendered compose hosts, #277 preflight on `dk <env> up` for plain compose) |
| 6 to 9 | Bero base: `db` entrypoint reading the pgBackRest files, `POSTGRES_PASSWORD_FILE`, the Django helper and `DJANGO_SECRET_KEY`, then OAuth, SMTP, VAPID | **not started; the maintainer owns the Bero base and all Bero projects.** Slice 6 gates the end-to-end test of quadlet Q5 |
| 10 | Images we don't build (Metabase, Caddy) | decided: accept the exposure and record it; test whether they read files |

## Quadlet slices (option A: compose secrets map to Podman `type=mount` secrets)

| # | Slice | State |
|---|---|---|
| spike | what works on real Fedora CoreOS | merged (#281) |
| Q1 | render compose `secrets:` as `Secret=…,type=mount` | merged (#282), hand-tested on a droplet |
| Q2 | `check` and `secrets push` for compose secrets | merged (#283), hand-tested |
| Q3 | Zabbix agent PSK as a mounted file | merged (#284), hand-tested together with Q4 |
| Q4 | restic as files; `secrets push` composes the AWS credentials file | merged (#286), hand-tested |
| Q5 | pgBackRest S3 key and secret as files | merged ([#289](https://github.com/catalpainternational/catalpa-workspace-tooling/pull/289)); the `restorable()` change hand-tested on a droplet, the opt-in itself not (no image reads the files yet). dk side only: a project that declares the two S3 credentials as compose secrets gets them as mounts in `db`, no `type=env`; others unchanged. Only Bero slice 6 can prove archive-push, `db backup`, `db info` and `db restore`; `db restore`, `restore` and `host create`'s restore check are refused for an opted-in env until the image gives the one-offs (which skip its entrypoint) a way to read the files. Details: [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#q5-status-built-partly-hand-tested) |

## Decisions already made

- First step is pgBackRest, then `POSTGRES_PASSWORD`, then `DJANGO_SECRET_KEY`; not bundled into one Bero release.
- One Django helper module in the Bero base, not copied per project (not named `secrets.py`).
- Metabase and Caddy: accept the exposure, record it.
- Agents here do not edit consumer projects; the maintainer owns the Bero base and Bero projects.
- The `check` probe goes before any env gets a secret in prod (done).
- Quadlet hosts get compose secrets (option A), so one compose file and one app helper work on both runtimes.
- `secrets push` composes restic's AWS credentials file from the two credentials (not left as env).
- The move of prod to Fedora CoreOS comes last, after a solid v2.0 candidate or release.
- The maintainer hand-tests on throwaway droplets across a range of projects.
- Secret file defaults follow compose: root-owned 0444, `uid`/`gid`/`mode` only where dk sets them; `file:` sources are refused on rendered hosts; an optional secret is absent from `credentials.yaml` and defined empty in `info.yaml` `env:`.

## What is still open or unproven

- The Zabbix server accepting the PSK and showing the host available (needs server-side host rules); a real Postgres or Django reading a mounted file under the quadlet ID-range map (Bero doesn't read files yet).
- Read-mode restic restore (`restic_read_*`, `restore_from`) with the new units; migrating an existing host from the old unit (push the new secret before `apply`); a non-S3 restic repository.
- Compose slices 2 to 4 (above), and the compose-hosted Zabbix PSK and restic secrets, which still travel in `*.secret.env` files that become container environment.
- **Decisions on slice 2.** **Decided (2026-12-03):** 2b, deleting the conf-volume code, is not required for 2.0.0: 2-pre and 2a ship in 2.0, and the deletion waits for 2.x, once Bero and the other compose projects have migrated. **Not decided yet:** (2) The one-offs' credential source: the `pgbackrest-secret-conf` helper in the image (recommended; contract and tested reference script in [PGBACKREST_ENV.md](PGBACKREST_ENV.md)) or a dk wrapper that exports the files into the one-off's environment (needs nothing from the image, but puts the key in a short-lived container's environment). (3) Who writes the helper into the Bero image: it is part of Bero slice 6.
- #287 (restic region and repository needn't be credentials) is in the backlog, not for 2.0. #279 (stale text) is not scoped.
- Tooling 2.0 scope is #144, #149, #241 and the #271 regression (its fix, #273, is merged; the issue is still open because PRs into `dev-2.0` don't auto-close issues); #210 is the draft PR of `dev-2.0` into `main` and conflicts with `main`: do it last.

## How to work on it

- Read `AGENTS.md`. One worktree per task under `.worktrees/`, cut from a freshly fetched `origin/dev-2.0`, one PR per slice against `dev-2.0`; branch names `feat/149-<slice>`. Merges here are squash merges, so remove a merged local branch with `git branch -D` after confirming the PR is merged and nothing is unpushed.
- A docs-only change may be fast-forward pushed straight to `dev-2.0` (the maintainer allowed it); anything touching code, tests, `pyproject.toml`, scripts, CI or agent config goes through a PR.
- Slices that land in parallel conflict in `CHANGELOG.md`, `COMPOSE_SECRETS.md` and `TOOLING_2.md` (both sides edit the same status lines). Resolve by keeping both sides' content. Edit these files with an editor tool or a script, never `sed -i`: on macOS it leaves `*-e` backup files, and one (`CHANGELOG.md-e`) was once committed (#285 removed it).
- Each slice's PR states what is untested and what an existing host needs when it moves to the new unit. Keep the status sections in `COMPOSE_SECRETS.md` current: after a hand-test, replace "untested" text with what was run, and keep a plain list of what is still not proven.

## How the hand-tests were run

Agents prepare, read and verify; the **maintainer runs anything that provisions, destroys, rotates or pushes secrets**, one command at a time, from the project folder (bare `dk …`, no `cd`). Never print a secret value: use counts, hashes and variable names only.

Quadlet (Fedora CoreOS) recipe, used for Q1 to Q4 in `catalpa_bero` and `catalpa-site`:

1. A throwaway branch or worktree of a project that has a quadlet env. Point its `pyproject.toml` `[tool.uv.sources]` at the tooling worktree (`{ path = "…", editable = true }`, never committed) and check `python -c "import catalpa_tooling…; print(….__file__)"` shows that path.
2. Copy the `staging` env to a new one (`secrettest`): change `name`, use one `*.temp.build` origin, a new droplet name and hostname, `docker_host`, the origins in `env:`; remove `restore_from` and `auto_update`; remove the read credentials (`restic_read_*`, `pgbr_s3_read_*`), because `check` refuses them without `restore_from`. Add what the slice needs: compose secrets in an override compose file; `backups:`, a `spaces:` block, `restic_write_*` credentials and a **new, never-used** Spaces bucket for restic; `zbx_tlspsk` and `zbx_tlspskidentity` for the Zabbix agent.
3. `dk <env> render`, read the generated units (`Secret=` and `Environment=` lines, the manifest), `dk <env> check`.
4. `dk <env> host create --dry-run`, then `host create --empty` (without `--empty` a new volume first tries to restore from the env's backups). Then `secrets push`, `apply`, `diff`.
5. Verify on the host as `core` (system units, `sudo podman …`) or `deploy` (the account's units): `ls -ln /run/secrets` in the container, `podman exec <c> env | cut -d= -f1` for names, a rotation (`secrets push <name>`, then use the secret), a reboot, and the feature's own commands (`files init`/`backup`/`snapshots`/`restore` for restic).
6. Tear down: `host destroy --dry-run`, then `host destroy`; delete the bucket and its keys; discard the throwaway branch.

A compose (Ubuntu) host is the same idea with a `render: true` env, the `digitalocean:` block and `allow_destroy: true`; see [M7_COMPOSE_RENDER.md](M7_COMPOSE_RENDER.md) and [ZABBIX_PRIVILEGES.md](ZABBIX_PRIVILEGES.md).

## Gotchas found along the way

- `/proc/1/environ` inside a container is often unreadable for the `exec` user, and some images (Zabbix agent 2) start the process with a scrubbed environment, so an empty result proves nothing. Compare with `podman exec <c> env` (the configured environment, where a `type=env` secret does show) and, as root on the host, the process's environ with the values redacted.
- `host create` on a new data volume restores before it starts; `--empty` skips that for a first test.
- A deleted Spaces bucket name stays unavailable for a while: use a fresh name.
- dk rewrites `info.yaml` after `host create` and drops its comments.
- `restic_read_*` / `pgbr_s3_read_*` credentials without `restore_from` are refused by `check`.
- `direnv` may run `uv sync` and put the pinned release back over an editable install: pin `pyproject.toml` on the throwaway branch instead.
- A heredoc pasted into a terminal can break (zsh parse errors): have the agent write the file, or use a single-line `printf`.
- In zsh, `path` is tied to `PATH`: never use it as a loop variable. In zsh `$B:src` is a modifier, not `$B` followed by `:src`: write `${B}:src`.
- `pgbackrest info` exits 0 when it cannot reach the repository (bad key, 403) and reports the failure only inside its output (`--output=json`: a stanza with `status.code` 99 and no backups; text: `status: error (other)`). Never judge success by the exit code. `dk <env> db info` has the same exit-0 behaviour. Also, `podman exec db pgbackrest …` must run `--user postgres`: pgBackRest refuses to run as root.
- Unit tests that mock a command's output can't see this class of bug: a hand-test on a host found it (Q5, #289). When a change depends on what an external command prints or returns, capture the real output once and put it in a test.