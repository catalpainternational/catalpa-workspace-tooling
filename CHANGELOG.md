# Changelog

## Unreleased

Pending entries are one file each in [`changelog.d/`](changelog.d/README.md); `scripts/finalize-changelog.sh`
assembles them into the next version's section at release.

## 2.2.0

- A deployed env's `CADDY_DJANGO_SITE_ADDRESS` is now derived only from a declared `DJANGO_ORIGIN` (in `info.yaml` `env:`): a project whose `paths.frontend` was literally `bero` no longer gets an `admin.{host}` block it never declared. Declare `DJANGO_ORIGIN` to keep one; an explicit `CADDY_DJANGO_SITE_ADDRESS` still wins. `CADDY_METABASE_SITE_ADDRESS` is derived only from `METABASE_ORIGIN` / `METABASE_SITE_ORIGIN` or a `stats` role; the fallback to the second `site_origin` entry is removed, and `native.fetch.databases.metabase` no longer implies routing. `apply_caddy_site_addresses()` lost its `site_origins` parameter. (#71)
- `dk --worktree <slug> <env> ...` no longer silently acts on the main checkout's stack when `<env>` is a local env other than the worktree's base env (for example `full` from a `dev` worktree): commands that act on the stack or its data, `dk transfer` to or from it, and `--dry-run` of them now exit 2 with a message. `dk <env> ps`, `logs` and `compose config|ps|logs` still run, with a stderr note that they run against the main checkout's stack; `info` is unchanged. `tests --env <env>` from a worktree already refused a local env other than the base env; it now refuses remote envs too. For a separate compose project for `full`, use `dk worktree create <name> --base-env full`. Remote envs and the main checkout are unchanged. (#105)
- `dk worktree create --base-env <env>` now refuses an env with no `info.yaml` or an `ssh://` `docker_host`; it used to create an overlay that never applied. (#105)
- A worktree of a project whose env lists several `site_origin` entries now serves all of them: each gets its own worktree hostname (`-<slug>` after the first label) in `CADDY_SITE_ADDRESS`, `DOMAIN`, `DJANGO_EXTRA_ORIGINS`, the proxy routes and `dk context`, and `worktree create` checks every host for collisions. Origins with a port or an IP address are left out with a warning, a label over 63 characters is refused, and a malformed `site_origin` is reported as a worktree overlay error. Single-origin projects behave as before. A multi-site worktree made before this change serves its extra hosts on its next `dk <env> up` (the stack is recreated, since `CADDY_SITE_ADDRESS` is read at container start), and the create-time collision check sees only that old worktree's primary host. Mapping the hostnames to project records, such as Wagtail `Site`s, stays with the project. (#133)
- The local dev proxy mounts a copy of its bootstrap Caddyfile kept in `~/.config/catalpa/local-proxy/` instead of the one inside one project's venv; `dk <env> up` and `dk proxy up` now print what is wrong and how to recover when a running proxy's Caddyfile mount is missing (instead of silently failing on the next restart), `dk proxy ca` explains the `not a directory` error, and `dk proxy up` / `status` say when the proxy's Caddyfile differs from the shipped one and whether that matters (#183, #70).
- `dk dev compose config` works on a backend-only project: `paths.frontend` and `stack.healthcheck` are optional (the frontend commands, and `tests guest` / `functional` for the healthcheck, fail naming the key) and the local compose path uses the `ops` defaults when `ops:` is absent; backup, transfer, systemd and zabbix commands still require `ops:` (#327).
- `dk <env>` (bare up) and the other local-stack commands (`ps`, `logs`, `manage`, `ensure_volumes`, ...) now work on a project with no `ops:` section, using the same defaults as `dk <env> compose ...`; backup, restore, transfer, systemd and zabbix commands, `storage`, and any env that declares `storage.volumes` still require `ops:` (#327).
- `dk tests ci` runs on a project with no `paths.frontend` or `ops:` section: it skips the frontend type-check/build with one stderr line (`ci: frontend type-check/build skipped: ...`), and its exit code comes from the other steps. `tests ci`, `tests guest` and `tests functional` use the `ops` defaults when `ops:` is absent; `tests guest` and `tests functional` still require `paths.frontend` (#327).
- `local_proxy.localhost_alias: true` in an env's `info.yaml` also serves each dev host (worktrees included) on a `*.localhost` name, so the Claude desktop app's browser pane can open the stack; the alias is added to `DOMAIN`, `BERO_EXTRA_ALLOWED_HOSTS`/`BERO_EXTRA_ORIGINS` and the stack's Caddy site addresses without a Host rewrite, listed by `dk <env>` and `dk proxy status`, and removed by `dk <env> down` (#335).
- `dk <env> check` on a rendered-host (quadlet) env now applies the same credentials rule and fix text as
  `host provision` and the `host create` preflight: a secret that is empty or missing in `credentials.yaml`,
  or a composed secret that is empty, whitespace-only, has a line break or is wrapped in quotes, fails it.
  It runs only for `check` itself (not the host commands), when sops is on PATH and a `credentials.yaml`
  exists; otherwise one line says the credentials were not checked and the exit code is unchanged. With sops
  on PATH but no usable key, `check` now exits 1 where it passed before. Decrypted text that is not valid YAML
  no longer leaks the parser's message (it quotes the offending line); every `sops -d` caller now prints
  fixed text (#375).
- `setup-agents` now keeps fetched database dumps out of agent reads: it adds `paths.fetch_db_dump`, `paths.fetch_metabase_db_dump`, their folders and the usual dump suffixes (`*.custom`, `*.dump`, `*.sql.gz`, `*.pgdump`) to `.cursorignore` and the Claude `Read(...)` deny rules, and `--status` reports an install without them as outdated. Every install that was up to date shows as outdated in `setup-agents --status` until `uv run setup-agents` is re-run; a project that owns its `.cursorignore` gets nothing (#382).
- `dk` writes extra CSRF/CORS origins under a new generic key, `DJANGO_EXTRA_CSRF_ORIGINS` (always with scheme), and extra allowed hosts under `DJANGO_EXTRA_ALLOWED_HOSTS`, next to the `BERO_*` names, which stay for now. `DJANGO_EXTRA_ORIGINS` is no longer written (it held bare role hostnames that broke `migrate` in consumers reading it as CSRF origins). The role hosts are now in `DK_PROXY_EXTRA_HOSTS` (tooling-internal, read by the proxy routes and Caddy host lists), `DJANGO_EXTRA_ALLOWED_HOSTS` and `DJANGO_EXTRA_CSRF_ORIGINS`, not in `DJANGO_EXTRA_ORIGINS`. A `DJANGO_EXTRA_ORIGINS` pinned in `info.yaml` still routes; on a stack with `local_proxy.roles` that pins it, `CADDY_DJANGO_SITE_HOSTS` now also lists the role hosts, which the pinned value used to shadow (#383).

## 2.1.1

- The hints `native reset-db` prints when a dump is missing, empty or fails to restore now say `uv run dk fetch db` instead of the deprecated `native fetch db`, and the `dk-stack` agent skill lists `dk fetch` among the fetches an agent must not run against a remote env. Projects get the skill text when they re-run `setup-agents` (#279).
- `dk <env> zabbix --help` no longer names `/etc/indmo` or `zabbix-agent2.service`: those were fixed text that did not match a project's `ops.zabbix.unit_name` and `ops.config_dir`. The help now says "the configured Zabbix agent unit" (#332).
- `dk <env> host create --dry-run` now looks for the droplet a real run would reuse: it says it would reuse it (with the image/size/region warning), plans DNS and `docker_host` against its IP instead of a placeholder, and without a doctl login a compose env's dry run still prints the plan and notes that the lookup could not be made (#355).
- `dk <env> check` on a rendered compose env prints compose's own message and exits 1, not a Python traceback, when `docker compose config` refuses (for example a variable `credentials.yaml` lacks) (#356).
- `dk <env> host create` on a quadlet env now refuses, before creating the volume, droplet or firewall, when `host provision` would refuse a secret (a credential empty or missing in `credentials.yaml`), with the same fix text. Keys dk makes itself later (the backups' write and read keys) are left out, so a new env with `backups:` still goes `host create`, `db configure stanza-create`, `host provision`. `--no-provision` and `--dry-run` only warn; `--dry-run` now reads `credentials.yaml` with sops, which may ask for a key. `dk <env> check` is unchanged (#357).
- `dk <env> host create --no-dns` now replaces an IP `docker_host` that has a trailing `# comment` or trailing blanks (it skipped them silently while saying it followed the new IP), keeps CRLF line endings, says when it left `docker_host` alone and why, and suggests the droplet IP rather than the unresolvable `<env>.<zone>` name when `docker_host` is missing; `docs/FCOS.md` explains the placeholder IP a first-time env starts with (#358).
- `dk <env> host provision` (and any other ssh step) that fails with exit 255 and no ssh output now says ssh printed nothing and that this usually means a dropped connection (the host rebooting, the network); a failed image pull adds that re-running is safe. Before, the message ended at the colon (#360).
- `dk <env> host create` wording: the `--no` ambiguity error no longer lists the hidden `--no-wait`; the
  notes about names outside DigitalOcean DNS say "skipping DigitalOcean DNS check" (the public DNS check
  still runs); a dry run no longer ends with "DNS sync complete"; and the dry-run firewall plan is one rule
  per line instead of one very long line (#362)

## 2.1.0

The first release after 2.0.0, from a hand-test of everything merged since on real compose and Fedora CoreOS hosts.
`dk <env> host create` changed most: it says which DigitalOcean account and project it uses, its dry run shows the
whole plan, and it warns when it reuses a droplet.

**Behaviour changes to know about**

- `-y`/`--yes` after `manage`, `exec`, `run`, `docker` or `compose exec|run` now goes to that command. dk's own flag
  goes before it: `dk <env> --yes manage …` (#164).
- `dk <env> host create` rejects an option it doesn't know (exit 2), and `--no` and `--s` are ambiguous: use the full
  name (#162).
- `dk <env> manage` allocates a tty only when stdin and stdout are terminals (#320).
- The FCOS backup unit no longer has `Requires=db.service`. Re-render and update existing hosts to pick it up (#330).

**Changes**

- `dk <env> host create` says which account and project it will use before it does anything (the doctl context,
  from `digitalocean.context` or `--context`, and the project). A missing doctl login now says what to run: `access token
  is required` for an unknown or empty context names the context and `doctl auth init --context NAME` (and `doctl auth list` to see the contexts), and
  `host create --dry-run` without a login shows the plan (noting that the SSH keys couldn't be listed) instead of a
  traceback. A Fedora CoreOS droplet that doesn't answer SSH in time gets advice to check the cloud firewall and wait, then to
  suspect a failed first boot (coreos/ignition#2314) and recreate it (commands carry `--context`), instead of an
  `ssh-keyscan` retry (part of #146).
- `dk <env> host create` on an env whose droplet already exists warns when that droplet's image, size or region
  differs from what was requested (e.g. a changed `digitalocean.image`), and says they apply only to a new droplet.
  It still reuses the droplet and continues; both the droplet in the project and one outside it are checked (#160).
- `dk <env> host create` is now a real subcommand: `dk <env> host create -h` and `dk <env> host -h` list its options
  (each says whether it is for compose hosts or rendered `runtime: quadlet` hosts), and shell completion offers
  `--ssh-key`, `--size`, `--region`, `--no-dns` and the rest. `--dry-run` works before or after `create`; the old
  `host create -- --size …` spelling still works (#162).
  Note: an option `host create` doesn't know now fails up front (exit 2, `dk: error: unrecognized arguments`), and
  abbreviations resolve in the combined option list, so `--no` and `--s` are ambiguous; use the full name.
- A `-y`/`--yes` after the command of `manage`, `exec`, `run`, `docker` or `compose exec|run` now reaches that
  command instead of being taken as dk's. dk's own flag goes before the command: `dk dev --yes manage …`.
  `compose down -v --yes` and the other commands are unchanged (#164).
- dk's login hints now name plain `doctl auth init|list|remove` commands instead of `dk digoc auth …`, and for an invalid stored token they say to run `doctl auth remove --context NAME` and then `doctl auth init` (#218).
- Fix: on a compose env with `render: true` and pgBackRest write credentials, `dk <env>` (and `dk <env> compose up`
  that starts `db`) now creates the pgBackRest stanza right after the `up` if it is missing, so a fresh host's `db`
  restarts (every ~10 s, archive-push exit 103) only for the seconds until the stanza exists, not until someone
  runs `db configure stanza-create` (#300).
  This shortens the crash loop; it is not a full fix, and #300 stays open.
  Best effort: a failure warns and names the manual command, never fails the deploy. `stanza-create` also waits up
  to 60 s (wall clock) for initdb, and stops at once if `db` has exited. The stanza fallback to `info.yaml` for `secrets push` (#298) was
  already in. FCOS is unchanged.
- `dk <env> manage` allocates a tty only when stdin and stdout are terminals, so `dk dev manage shell < script.py`
  works from a real terminal (#320).
- Fix: `dk <env> host create` (and `host --write`) no longer rewrite the whole `info.yaml` when they set
  `docker_host`: they replace that one line (or append it), so comments, quoting, indentation and CRLF line endings
  stay and the diff is just the key. If the file can't be edited safely (a duplicated or multi-line `docker_host`,
  several YAML documents, a BOM, invalid YAML) dk leaves it untouched and says what to set by hand; `host create`
  then reports that `docker_host` is unset instead of suggesting `host --write` (#323).
- DigitalOcean DNS sync, verify and `host destroy` handle names several labels below a managed zone
  (`stats.app-staging.example.org` in `example.org`) instead of calling them "not under a managed domain" (#324).
- Fix: `dk <env> host create --dry-run` now fails exactly as the real run does when no DigitalOcean project is
  configured (no `--project`, no `digitalocean.project_name` / `project_id`), instead of printing a plan with a
  `<project-id>` placeholder and exiting 0. `dk digoc droplets create --dry-run` does the same (#325).
- Fix: `dk <env> host create --dry-run` now prints the steps after the droplet exists, not only the volume and droplet:
  the `docker_host` patch, the SSH host-key registration, the cloud firewall rules (`dk-<droplet>`), DigitalOcean block
  volumes, and the DNS records it would create or change (or skip). Nothing is changed; the new IP is shown as
  `<droplet-ip>`. DNS reads the account's domains, and falls back to naming the hostnames when `doctl` has no login (#326).
- `digitalocean.shared_domains: [zone, …]` in `info.yaml` silences the "not assigned to the DigitalOcean project"
  warning for zones shared between projects. Default unchanged: every zone is checked (#328).
- `dns_exclude_origins: [name, …]` in `info.yaml` keeps the exact named hosts out of DigitalOcean DNS (sync, verify, destroy)
  while the rest of the DO integration and the public-DNS check still apply. Default: nothing excluded (#329).
- Fix: the FCOS pgBackRest backup unit no longer has `Requires=db.service`, so a backup timer can't start `db` on a host built with `--no-start` (#330). With `db` stopped the backup now fails instead. Re-render and update existing hosts to pick it up.
- `dk <env> start` on a quadlet env clears failed one-shots (`migrate`, `collectstatic`) that are `PartOf=` the units it
  starts, so one that failed at boot runs again with `django` (#331).
- `dk <env> zabbix install --dry-run` no longer prints the Zabbix agent's `ZBX_TLSPSK` in its env-file preview: it
  shows `<redacted>`. The `$ <command>` line dk echoes before it runs a command (for example `-e KEY=VALUE` options)
  and the `diff` output go through the same helper (`catalpa_tooling/redact.py`), which is now the one place that
  decides what counts as a secret (#333).
- The closed-DC backup install (`dc_backup`) now creates each secret file it stages locally with mode 0600 from the
  start, so under a permissive umask it is never briefly readable by other local users. The staging directory was
  already private, so this closes a window and needs no action (#343).

## 2.0.0

Tooling 2.0 makes `dk <env> …` mean the same thing on every runtime: Docker Compose on Ubuntu and rootless
Podman quadlets on Fedora CoreOS. The code is exactly `2.0.0b7` (only docs changed since). This is the
summary; the `2.0.0b1` to `2.0.0b7` sections below list every change. A project moves to 2.0 with
[docs/UPGRADING_2.md](https://github.com/catalpainternational/catalpa-workspace-tooling/blob/main/docs/UPGRADING_2.md).

**Breaking: what a project changes**

- `info.yaml` says which envs back up (`backups: [db, files]`) and which restore (`restore_from:`); having the
  credentials no longer decides.
- Compose verbs go through `dk <env> compose …`. `dk <env> up -d`, `config` and `down` no longer reach compose
  implicitly; a bare `dk <env>` brings the env up to date on every runtime.
- Pin the tooling, and regenerate the editor and agent files. The Spaces write key dk creates is per env.

**What's new**

- **Fedora CoreOS hosts** (`runtime: quadlet`). `render`, `check`, `diff` and `apply` are plain env verbs, and
  `host create`, `provision` and `destroy` build and remove a DigitalOcean host: droplet, data volume, cloud
  firewall, DNS and Ignition. Also `auto_update`, and the Zabbix agent turned on for a running host.
- **One set of commands on both runtimes.** `ps`, `logs`, `exec`, `manage`, `start`/`stop`/`restart`, `db`,
  `files`, `fetch`, `transfer`, `restore` and `secrets` are written once over a compose and a quadlet backend.
- **Compose hosts can be rendered too** (`render: true`): env files, backup units, storage and the Zabbix agent
  as committed files applied by `apply`. The rendered agent no longer runs as root (#144).
- **Backups, restore and moving a prod.** pgBackRest and restic as env settings; `dk <env> restore` for the
  database and media; restore-only envs (`restore_from`, read keys, #204); `host create --no-start` and
  `--no-dns`, `host --sync-dns` and `dns_origins` to pre-build a host and flip DNS (#246, #248); `PGBR_START_FAST`
  (#250).
- **Secrets as files, not environment variables** (#149). Compose `secrets:` become file mounts (Podman secrets
  on quadlet); pgBackRest, restic and the Zabbix PSK read files; `x-dk-optional` marks the optional ones.
- **Releasing.** Pre-releases such as `2.0.0b1` are tagged from a branch; `release.sh` and
  `finalize-changelog.sh` take PEP 440 versions.
- Fixes closed with 2.0: #69, #152, #161, #166, #185, #208, #209, #211, #212, #213, #243, #245, #246, #248,
  #250, #269, #272.

**Used in practice.** catalpa_bero's prod has run on a rendered Fedora CoreOS host since 2026-12-09 (moved from
Ubuntu compose in about 12 minutes of downtime). catalpa-site and catalpa_bero staging run as rendered hosts,
swlt_ws2 runs over compose, and Partisipa's branch ran on two test servers.

**Known limits.** A host built with `--no-start` can start `db` through its backup timer (#330); `restore`'s
`latest` media snapshot can skip a newer one made under another host name (#245); `start django` does not
re-run a failed `collectstatic` (#331). Not in 2.0: several envs on one server (#292, #307) and Zabbix PSK
enforcement (#305). Passive Zabbix checks through the cloud firewall are untested.

## 2.0.0b7

- **Docker's `ssh://` connections to a deploy host share one SSH connection (vk-2628).** Docker and compose
  run `ssh … docker system dial-stdio` once per API connection, and stock sshd's `MaxStartups 10:30:100`
  dropped one of them mid-`dk wipe` on an Ubuntu VM. A `dk <env>` command with an `ssh://` `docker_host` now
  puts a small `ssh` in `~/.ssh/dk-control/bin` first on its own `PATH`; it adds the `ControlMaster=auto` /
  `ControlPersist=60` options dk's other SSH calls already use. Not set for `render` (it never connects),
  nor with `DK_SSH_REUSE=0`, nor when the home directory is too long for a socket path (ssh would refuse to connect
  at all), and never written into the compose environment. Past the server's `MaxSessions` (10 on stock Ubuntu) an
  extra connection falls back to its own SSH login, as before.
- **`dk <env> compose config` no longer contacts the env's server (vk-2633).** Printing the merged compose file
  needs no connection (compose itself doesn't open one), but dk registered the server's SSH host key first, which
  probes port 22 and retries; for Bilum's staging env it reached the real server and timed out. `compose config`
  now loads the env's settings without that step. Measured on a test project pointing at an unreachable
  address: before, hung past 60 s in the host-key step; after, 0.74 s with no `ssh`/`ssh-keyscan` call.
- **A code-only redeploy builds once and leaves the database running (vk-2626).** When HEAD has moved, the
  stale-stack check now builds every service with a `build:` itself and the `up` that follows runs with
  `--no-build`, instead of building all of it a second time. Only web's image (and anything else building web's
  tag) carries the `catalpa.git_sha` label; db and proxy carry the branch label alone, so an unchanged db image keeps
  its id across commits and `up` no longer recreates postgres for a code change. The check compares the commit on
  web and the branch on every role. The images that `up` runs are built from the same environment as that `up`,
  without build placeholders. Upgrading recreates db once, because images built before carry the commit label.
- **Optional compose secrets: `x-dk-optional: true` (#149 slice 9, dk half).** A compose secret the base marks
  with `x-dk-optional: true` is off when an env has no credential for its source variable: dk defines the variable
  empty for `up` (never over the operator's shell value or a credential), a quadlet host mounts nothing for it,
  and `up`, `check`, `render`, `secrets push` and `host create` stop asking for it. An unmarked secret with an
  undefined source is refused as before (`POSTGRES_PASSWORD`, `DJANGO_SECRET_KEY`). Replaces five empty lines in
  every Bero env's `info.yaml env:`. The marker needs a line in the base compose file (Bero #2061). On a quadlet
  host an empty credential value is still not "off" (remove the key). Unit-tested, plus real `docker compose
  config`; hand-tested on 2026-12-07 on a compose upgrade and a fresh Fedora CoreOS host. See `docs/COMPOSE_SECRETS.md`.
- **Django secret key as a file (#149 slice 8, dk half): nothing to change, now pinned by tests.** Bero's draft
  PR #2058 makes `DJANGO_SECRET_KEY` a compose secret `django_secret_key` mounted at
  `/run/secrets/django_secret_key` with `DJANGO_SECRET_KEY_FILE` set, on `django`, `migrate`, `collectstatic`,
  `rq_worker` and `rq_worker_transcoding`. dk already handled it: the quadlet render gives each of those units, and
  the generated `django-task` one-shot, one `Secret=django_secret_key,type=mount,target=/run/secrets/django_secret_key`
  (no `type=env`, no variable in any `*.env`); `check` and `secrets push` still treat it as a required, never-printed
  credential; the slice-5 probe names it when unset; compose passes the secret to `up` and `run` one-offs
  (checked against a real `docker compose` with a dummy value: file present, 0 environment hits). A project that
  still passes the variable is unchanged. Tests: three on a migrated Bero fixture in `tests/test_fcos_render.py`.
  Not changed on purpose: the `DJANGO_SECRET_KEY` build placeholder in `config.py` (compose build/smoke only, never
  runtime) and dk's host-run paths (`native`, `tests`), which leave the key to the project.
- **dk's own `db` commands read the Postgres superuser password from `/run/secrets/postgres_password` (#149
  slice 7, dk half).** `db pgdump`, `db restore`, the app-database drop/create, and the `db_psql` post-restore
  hooks (compose and quadlet) did `export PGPASSWORD="$POSTGRES_PASSWORD"` inside `db`, which breaks once a project
  moves to `POSTGRES_PASSWORD_FILE` and drops the variable. They now use one shared shell fragment
  (`catalpa_tooling/db_password.py`): the file if readable and not empty (one trailing newline stripped), else
  `$POSTGRES_PASSWORD`; with neither they stop with a clear message unless the container uses trust auth. The
  password is never printed or put on a command line. Projects that still pass the variable are unchanged.
  Unit-tested (every call site, in a real `sh`), render-tested on a migrated Bero base (one `type=mount` secret, no
  `POSTGRES_PASSWORD` in `db`'s env), and run against a real postgres:18 with the password only as a file
  (`docs/postgres-password-file/test-dk-db-helpers.sh`); not hand-tested on a host. See `docs/COMPOSE_SECRETS.md`.
- **`dk <env> secrets push` on a fresh compose host no longer fails for want of a pgBackRest stanza in
  `credentials.yaml` (#298).** The message told you to run `db configure stanza-create`, which needs a running
  `db`, which needs the host files first. The stanza (the only thing in `pgbackrest-backup.secret.env`, and not a
  secret) now falls back to `PGBR_S3_WRITE_STANZA` under `env:` in `info.yaml` when the credentials have none;
  `credentials.yaml` still wins when both are set. With neither, the message names both places. The 2.0 docs also
  say to run `db configure stanza-create` and `verify` promptly after the first `db` start, because until the stanza
  exists `db` restarts about every 10 seconds (#300; no data loss; a hint or a one-off `stanza-create` are 2.x).
  Unit-tested; not run against a real host. The quadlet side takes the stanza from Podman secrets and is unchanged.
- **dk refuses an opted-in pgBackRest project that mounts the old conf volumes or has incomplete write credentials
  (#149).** Both are silent: the database is healthy and the backups are broken (found by the review of the Bero
  base's slice-6 draft, bero #2055). (1) If the `db` service of a project that declares the S3 key and secret as
  compose secrets still mounts `/etc/pgbackrest/conf.d` or one of the old conf volumes, dk stops with an error that
  names the mount and the likely causes (the `!override` overlay is listed before the base compose, or a Compose
  older than about 2.24): the old `50-managed.conf` and the entrypoint's `10-secret.conf` both set `repo1-s3-key`
  and pgBackRest fails with `[031]`. A mount at `/etc/postgresql/conf.d` alone is a warning. (2) An incomplete write
  configuration (say stanza and bucket without key and secret) no longer exports `PGBACKREST_STANZA` and the other
  `PGBACKREST_*` variables, which turned WAL archiving on with credentials that do not exist until the disk was full;
  `up`, `db init|configure|backup|install-systemd|restore`, `restore`, `smoke` and `apply` refuse before they do
  anything, as the conf-volume path always did, and `check` reports it. `ps`, `logs`, `exec`, `render` and `diff`
  keep working. Not-opted-in projects, read mode, mode `none` and complete configurations are unchanged. Tested with
  real `docker compose config` output (Compose 5.6.0, both include orders); not on a real host, with the Bero image,
  or with an older Compose. See `docs/PGBACKREST_ENV.md`, "What dk checks for an opted-in project".
- **A compose host's Zabbix agent reads its TLS PSK from a file, not from its environment (#149, slice 3).** On a
  rendered compose host (`render: true`, `monitoring: zabbix`) `zbx_tlspsk` is pushed by `secrets push` as its own
  file, `zabbix-agent2.psk` beside the other Zabbix files (root, group 1995, mode 0640), bind-mounted read-only with
  `--mount type=bind` at `/run/secrets/zbx_tlspsk`, and the agent starts with `ZBX_TLSPSKFILE`. The key is no longer in
  `zabbix-agent2.secret.env` (which keeps only the identity, and is no longer rendered when there is none), the unit,
  `docker inspect`, `/proc/<pid>/environ` or the command line. `diff` and `apply` report the file missing, wrongly moded
  or wrongly owned (`0:1995`); `apply` refuses to restart a running agent while its secret file is missing or wrong, so
  **migrate an existing host with `secrets push` first, then `apply`** (steps in `docs/COMPOSE_SECRETS.md`). A host
  without monitoring or without `zbx_tlspsk` is unchanged. Setting `ZBX_TLSPSKFILE` by hand alongside the credential is
  refused. Tested locally with the pinned agent image; a droplet hand-test is still to do.
- **restic's secrets reach its containers as files on rendered compose hosts (`render: true`), not as environment
  variables (#149, slice 4; the quadlet side was Q4).** The repository, the password and the S3 keys used to sit in
  `restic-files-backup.secret.env` and became the container's environment (`/proc/<pid>/environ`, `docker inspect`).
  Now `dk <env> secrets push` writes a root-only directory `<config_dir>/restic-secrets/` (0700, files 0600):
  `restic_repository`, `restic_password`, `aws_credentials` (ONE `[default]` AWS credentials file composed at push time
  from `restic_write_s3_access_key_id` and `_secret_access_key`, plus `_session_token` if set, so a rotation of either
  key refreshes it and nothing is stored twice) and `region.env` (`AWS_DEFAULT_REGION=…`: not secret, so it stays a
  plain variable). The backup script, the `zabbix-backup-status.sh` restic command and dk's own one-offs
  (`files init|backup|snapshots|check|stats|restore`, `restore`, `restore_from` read mode) mount them read-only at
  `/run/secrets` and set `RESTIC_REPOSITORY_FILE`, `RESTIC_PASSWORD_FILE` and `AWS_SHARED_CREDENTIALS_FILE`. dk's
  one-offs get the files from a throwaway Docker volume filled over stdin (so `files init` works before any
  `secrets push`, nothing secret is in an argument, a variable or `docker inspect`, and it is removed afterwards).
  A half-set key pair is a render error; a line break in a value is refused at push; a repository that is not S3
  (`rest:`, `sftp:`, local) has no AWS file and gets no AWS variable. The old `restic-files-backup.secret.env` is no
  longer rendered or pushed, and `apply` removes it from an existing host. **Migrating an existing host:** `render`
  and commit, `secrets push` (writes the new files; the old unit keeps running on the old file), then `apply`
  (installs the new unit and script and deletes the old secret file). Hosts without `backups: [files]` render
  byte-for-byte as before. The AWS credentials builder moved to `catalpa_tooling/aws_credentials.py`, shared with the
  quadlet side. Tested with real restic 0.18.1 against a local repository (`docs/restic-secret-files/local-e2e.sh`);
  **not** tested on a droplet or against real Spaces. Hand-test plan in the PR and `docs/COMPOSE_SECRETS.md`.
  dk's throwaway secrets volume is labelled, named-container-guarded, removed on Ctrl-C/SIGTERM (container first, then
  the volume, with a retry and a loud warning if it stays) and swept by the next restic command; ambient `AWS_*`
  variables are ignored for those one-offs; surrounding whitespace on an S3 key is stripped (as before, by one shared
  composer for quadlet and compose); a mix of `restic_write_*` and flat `restic_*` names, or an unknown
  `restic_write_*` suffix, is a render error; an `.example` placeholder is refused by the backup script.
- **pgBackRest one-offs get their S3 credentials through the image helper `pgbackrest-secret-conf`, for projects
  that declare the S3 key and secret as compose secrets (#149, slice 2a).** For such a project (the slice 1 opt-in)
  the one-offs that skip the image's entrypoint run `--entrypoint /usr/local/bin/pgbackrest-secret-conf … --user
  postgres -- pgbackrest …` as root, so the helper reads the mounted secret files and writes the 0600 conf (contract
  v1, `docs/PGBACKREST_ENV.md`): on compose `db configure stanza-create` (the repository probe and `stanza-create
  --no-online`), the `db configure verify` preflight and `db restore`, as `docker compose run` of the `db` service
  (its secrets, `PGBACKREST_*`, PGDATA, network; no conf volume); on quadlet hosts `db restore`, `restore` and
  `host create`'s restore check, which Q5 used to refuse, as `podman run` with the `db` unit's secret mounts
  (`restorable()` still fails loudly on an error status in `pgbackrest info`). `--key-file`/`--secret-file` are
  passed when the secrets are mounted at non-default targets. Before using it dk runs `… --version` (expects `1`); an
  image without the helper stops the command with a message that names the contract and Bero slice 6. For an opted-in
  project `up`, `db configure`, `db restore` and the smoke paths no longer materialize the conf volumes and say so.
  The helper is used in **write mode only**. An opted-in compose project in read mode (`restore_from`) gets the
  READ settings as `PGBACKREST_*` variables of the `db restore` one-off (`docker compose run -T --rm --no-deps -u
  postgres -e NAME … --entrypoint pgbackrest db … restore`; bare `-e NAME`, values only in dk's process env, none in
  argv, logs or the dry run; no conf volume, no helper). Found by the maintainer's hand-test: before this, that restore
  ran pgBackRest with no configuration at all (a gap since slice 1, not from this change). The READ key and secret sit in
  that transient container's environment and show in `docker inspect` until it exits (the quadlet `restore_spec` has
  the same exposure). Mode `none` and a conflict keep their refusals. Recovery needs the repository too, so the WAL is replayed in a second one-off with the same variables (a temporary PostgreSQL, `archive-get`, promote, stop; the script is shared with the quadlet restore), and `db` is then recreated once, normally, with no read settings: the read key exists only in the two transient one-offs, never in `db`. A `--type=` without `--target-action` gets `promote`; `--target-action=pause|shutdown` and `--type=none` are refused. A failed replay does not start `db` and says what state the data is in. Not run against real S3 yet, nor on Podman. A project that has not opted in is unchanged, conf volumes included (slice
  2b, deleting that code, is deferred to 2.x). For an opted-in project dk no longer rewrites
  `postgres_conf/30-…archive.conf`, so `archive_command` comes from the image's entrypoint (Bero slice 6). A one-off
  also gets the dc-backup TLS override (CA, `extra_hosts`) like `db` does, which the old restore never did. The `db`
  service name (`stack.services.db`) is now used throughout `db restore` (stop, run, start, log wait, cleanup).
  A compose config dk cannot read now prints a warning instead of silently meaning "not opted in". **Hand-tested on compose on 2026-12-03** (local Docker, a stub db image with the helper and a real Spaces bucket): write mode (`stanza-create`, `info`, `verify`, backup, `db restore`) and read mode (restore, WAL replay, one recreate of `db`), and the missing-helper and could-not-check messages. **Still untested:** a real Bero image with the helper (slice 6), Podman and the quadlet one-offs on a real host, a droplet, and a read-mode restore from a source with non-default `max_connections` (the replay's temporary PostgreSQL runs on defaults plus the restored config, as on quadlet). Hand-test plan in
  `docs/M8_SECRETS_AS_FILES.md`.
- **pgBackRest's S3 key and secret on quadlet (Fedora CoreOS) hosts become files for a project that declares them as compose
  secrets (#149, slice Q5).** If the compose file declares `secrets:` sourced from `PGBR_S3_WRITE_KEY` and
  `PGBR_S3_WRITE_SECRET` (the slice 1 opt-in) and lists them on `db`, the `db` unit mounts them (`type=mount`,
  by the compose-secrets render) and no longer sets `PGBACKREST_REPO1_S3_KEY` / `_KEY_SECRET` as `type=env`
  secrets; the other `PGBACKREST_*` settings are unchanged, and the manifest still lists both secrets for
  `secrets push`. Declaring only one, or not listing them on `db`, fails the render. A project that doesn't
  declare them renders byte-identical. Rotation still finds and (with `--restart`) restarts `db`, as before.
  The mounts are `mode=0400` (a mode readable by everyone is refused). Needs an image whose entrypoint reads the
  files (Bero base, slice 6): the one-offs of `db restore` and `host create`'s restore check skip the entrypoint,
  so Q5 refused them for an opted-in env; slice 2a (next entry) lifts that refusal and runs them through the image
  helper. Also for every quadlet env: a failing
  repository lookup in `host create`'s restore check now stops instead of reading as "no backup yet".
  Untested on a real host.
- **Quadlet Zabbix agent reads its PSK from a file (#149, slice Q3).** The `zbx_tlspsk` system secret is
  mounted as `/run/secrets/zbx_tlspsk` (`uid=1997,gid=1995,mode=0400`) and the unit sets
  `ZBX_TLSPSKFILE`, instead of a `type=env` secret that `/proc/<pid>/environ` showed (for the credential form; a literal `ZBX_TLSPSK` in `info.yaml` `env:` is still an `Environment=` line, so keep the PSK in `credentials.yaml`). Setting `ZBX_TLSPSKFILE` yourself next to a credential PSK fails the render. The identity stays an
  env secret; `system_secrets` is unchanged. Hosts running the old unit: `apply` rewrites it and restarts the
  agent, no secret change needed. Untested on a real host.
- **restic on quadlet (Fedora CoreOS) hosts gets its secrets as files, not environment variables (#149, slice
  Q4).** The backup unit, `backup-status.sh` and read mode's restore container mount the repository password
  and repository (`RESTIC_PASSWORD_FILE`, `RESTIC_REPOSITORY_FILE`) and an AWS credentials file for the S3 keys
  (`AWS_SHARED_CREDENTIALS_FILE`), `mode=0400`; only the region stays a variable. The credentials file is a
  *derived* secret: the manifest's new `composed_secrets` entry says `secrets push` builds it from
  `restic_write_s3_access_key_id` and `restic_write_s3_secret_access_key`, so rotating either one and pushing
  refreshes it (the two keys are no longer Podman secrets of their own). Renders without restic are
  byte-identical. An existing host: `render`, commit, `secrets push`, then `apply`; remove the old
  `restic_write_s3_*` Podman secrets by hand (`diff` lists them as extra). Untested on a real host.
- **Every host `dk <env> host create` builds has the same docker group ID, so `zabbix_docker_group_gid` is no longer a per-host value (#272; [docs/ZABBIX_PRIVILEGES.md](docs/ZABBIX_PRIVILEGES.md)).**
  The bundled cloud-config now runs `groupadd --system --gid 900 docker` before it installs Docker, whose
  package keeps a `docker` group that already exists (its postinst only creates one when `getent group
  docker` finds none). Before, the ID was whatever the installer took (987, 988 and 999 on fresh Ubuntu
  24.04 droplets), and every new host needed `ssh … getent group docker`, an edit and a re-render. When
  `host create` builds a new droplet it records `docker_group_gid: 900` in `info.yaml`; a compose render
  with `monitoring: zabbix` uses it when `env.zabbix_docker_group_gid` is not set, so that key becomes
  optional for such a host. A host `host create` did not build (an older droplet, one it reused, one made by
  hand) has no `docker_group_gid` and still needs `zabbix_docker_group_gid`; the missing-ID error says which.
  Nothing changes for an env that sets it: it always wins, and its render is byte-identical. `dk <env> diff`
  and `apply` on such an env now also ask the host for its `docker` group and print a warning (never a
  failure) when it isn't the ID the render gives the Docker proxy. Existing droplets keep their ID.
- **`dk <env> check` on a quadlet env checks compose secrets; `secrets push` explains an empty credential
  (#149, slice Q2).** `check` runs the compose-host rule (`declared_secret_problems`): a compose secret whose
  source is neither a credential nor defined in `info.yaml` `env:` (empty is fine), or that reads a `file:`,
  fails with what to do. `secrets push` on a credential that is present but empty now says to remove it from
  `credentials.yaml` and define it empty in `info.yaml` `env:` if it is an optional secret that is off.
  Untested on a real host.
- **Quadlet (Fedora CoreOS) renders accept compose `secrets:` as file mounts (#149, slice Q1).** A top-level
  and per-service `secrets: x: {environment: NAME}` becomes `Secret=<name>,type=mount,target=<path>` in the
  service's unit (and its `-task` one-off), so the app reads the file instead of `/proc/<pid>/environ`.
  Root-owned 0444 by default; long-form `uid`/`gid`/`mode` are passed through. `file:` sources, and sources
  that are neither a credential nor defined empty in `info.yaml` `env:`, stop the render; an empty-defined
  optional secret is not mounted. Credentials that aren't compose secrets stay `type=env`, and renders
  without `secrets:` are byte-identical. Untested on a real host; see docs/COMPOSE_SECRETS.md.

- **An opted-in project's env without `backups:` is no longer refused (part of #149, slice 1 fix).**
  Slice 1 defines `PGBR_S3_WRITE_KEY` / `_SECRET` as empty strings for every env of a project that declares
  the pgBackRest secrets, and the "write credentials but doesn't back up db" check matched them by name, so
  a dev env sharing the compose file stopped every command. The check now ignores credentials with an empty
  value; real write credentials without `backups:` are still refused.
- **`dk <env> up` refuses when a compose `secrets:` source is undefined, on every compose env (part of #149).**
  The slice 5 probe only reached `check`, which a plain compose env (no `render: true`, like Bero prod)
  doesn't have. Now `dk <env>`, `dk dev` and `dk <env> up [-d]` run it first, with the env dk really gives
  compose (decrypted credentials, the pgBackRest defaults, your shell): a `secrets: x: {environment: NAME}`
  a service uses, with `NAME` unset, stops with exit 1 and the `check` message before any volume, build or
  container is touched (a real `up` exits 1 too, but leaves the container created and not started). Empty
  counts as defined, `file:` sources are ignored, and a project with no secrets, or a compose file that
  doesn't resolve, sees no change. One extra `docker compose config`. Other verbs (`run`, `restart`, `db ...`)
  aren't checked.
- **`dk <env> check` verifies compose `secrets:` sources (part of #149, slice 5).**
  A rendered compose env (`render: true`) whose compose file declares `secrets: x: {environment: NAME}`
  now fails `check` when `NAME` isn't defined in the settings dk gives compose (the env's credentials, as
  markers, plus its settings), and says to define it or let dk define it. The existing `${KEY:?}` rule
  can't see these, because `docker compose config` doesn't refuse for a missing secret source, only `up`
  does. Empty counts as defined (optional secrets), `file:` sources are ignored, and
  `PGBR_S3_WRITE_KEY` / `_SECRET` are exempt because dk defines them. A plain Python check of
  `config --format json`: no daemon, no pulls. A tree with no compose file is skipped.
- **pgBackRest settings as `PGBACKREST_*` variables on compose, secrets as compose secrets (part of #149, slice 1; [docs/PGBACKREST_ENV.md](docs/PGBACKREST_ENV.md)).**
  Additive: a project whose compose file declares `secrets:` sourced from `PGBR_S3_WRITE_KEY` and
  `PGBR_S3_WRITE_SECRET` now gets, in the environment `dk <env>` gives compose, the non-secret settings
  (bucket, region, endpoint, path, stanza, tuning from `info.yaml`, with the defaults the conf volume uses
  today) as `PGBACKREST_*` for `db` to list as pass-through names. The two S3 credentials are never
  variables: they are the secrets' source variables (defined empty when the env has no write credentials),
  so they reach the container only under `/run/secrets`. A setting with no value is left out, because
  pgBackRest rejects an empty one and a bare pass-through name stays unset. A project that doesn't declare
  those secrets behaves exactly as before, and `up` still materializes the conf volumes (removed in
  a later slice). `PGBACKREST_PG1_PATH` is left to the project's compose; `restore_from` is unchanged.
- **`fetch media` no longer decrypts the environment's credentials just to find the server (#271).**
  Since 2.0.0b4 a compose env's `dk fetch media` / `native fetch media` (and the deprecated
  `pull_media`) ran `sops -d` on `credentials.yaml`, so a developer with SSH access but no SOPS key for
  that env stopped at `<env>: no deploy context`. It now builds the env's settings with a marker per
  credential key (the key names are plaintext in a SOPS file, as `dk <env> render` already does), which is
  all it needs to find the host and the media volume. The SSH host key is still registered and a worktree
  overlay still applies. Commands that need the secrets (`db restore`, `transfer`, ...) still decrypt. If
  `no deploy context` still happens for `fetch media`, the error now names `--host USER@HOST
  --compose-project NAME`.
- **`db configure stanza-create` no longer fails as root on a Postgres image with no `USER postgres` (#269).**
  pgBackRest refuses to run as root, and the one-off container that ran `stanza-create` (and the two
  `pgbackrest info` probes that check the stanza's health) took the image's default user, which is root for
  an image built from the stock `postgres` one. They now run `--user postgres`. Found hand-testing
  `dev-2.0` on a throwaway host; before this, the manual workaround was the same command with `--user postgres`.
- **dk no longer assumes a Django project in four places (part of #241, found setting up a Laravel app).**
  `dk --version` prints the version outside a project instead of a traceback. `dk <env> db restore`
  starts and runs in the service named by `stack.services.db` (also for `ops.post_db_restore`
  `db_psql` hooks), not a service literally called `db`. The build-label override only stamps services
  that have a `build:`, so a role that pulls a public image no longer gets an empty build section.
  A `pg_restore` that exits 1 only because it ignored errors ("errors ignored on restore") counts as a
  finished restore, with a warning, so `ops.post_db_restore` runs; any other failure still stops. Still
  open: `dk <env>` creating volumes the stack doesn't declare (`django_media`, `caddy_data`,
  `postgres_conf`, `pgbackrest_conf`), and the pgBackRest, `worktree` and `transfer` paths that still use
  `db` as the service name.
- **`render: true` on a compose env (tooling 2.0, M7 slice 1; [docs/M7_COMPOSE_RENDER.md](https://github.com/catalpainternational/catalpa-workspace-tooling/blob/v2.0.0/docs/M7_COMPOSE_RENDER.md)).** The
  env's host-side files are rendered to `docker/envs/<env>/generated/compose/` and compared with
  `dk <env> check`. So far the render holds only a manifest and the `storage.volumes` section;
  `diff` and `apply` answer that they aren't built yet, and nothing touches a host. Refused on a
  `runtime: quadlet` env, whose host is always rendered.
- **Backup units as committed files on a `render: true` compose env (M7 slice 2).** `render`
  writes the pgBackRest and restic units, timers, scripts and env files from `backups:` and
  `ops.systemd_units`; `diff` compares them with the host, `apply` installs what differs
  (reloads systemd, enables timers, restarts changed timers, never touches app containers), and
  `secrets push` writes the stanza and restic credentials to root-only `*.secret.env` files the
  units read. `install-systemd` and `db init --install-systemd` are refused on such an env.
- **The Zabbix agent as committed files on a `render: true` compose env (M7 slice 3).** With
  `monitoring: zabbix`, `render` writes the agent's unit, userparameters and the env keys dk
  owns; `apply` replaces the host's env file with it (a key only the host has is removed, and `diff`
  shows it; extra `ZBX_*` settings go under `env:`), enables the unit and restarts it when what it
  reads changed; the TLS PSK goes through `secrets push` into a
  second env file. Needs `zabbix_docker_group_gid` under `env:` in `info.yaml`. `zabbix install`
  is refused on such an env. `diff` also redacts `*PSK*` lines of env files.
- **The Zabbix agent of a rendered compose host is no longer root (#144; [docs/ZABBIX_PRIVILEGES.md](docs/ZABBIX_PRIVILEGES.md)).** On a
  `render: true` env with `monitoring: zabbix`, the agent runs as the image's zabbix user with
  `--cap-drop=ALL`, `no-new-privileges`, no Docker socket, no `--privileged`, and a pinned image
  (`alpine-7.0.32`; no `docker pull` on restart). Docker items go through a read-only HAProxy in front
  of the socket (GET only, the endpoints the plugin uses); `pgbackrest.info` and `restic.snapshots` keep
  their keys but read JSON that a root timer writes hourly, with `backup.status.*.mtime` items for the
  age. On `apply` the agent restarts once, a proxy unit is started and the timer enabled; values of the
  two backup items are up to an hour old. `zabbix install` on an env without `render` still installs the
  old privileged unit. See [docs/UPGRADING_2.md](docs/UPGRADING_2.md).
- **Storage directories on a `render: true` compose env (M7 slice 4a).** `diff` checks each
  `storage.volumes` path; `apply` creates a missing path-only directory and reports a
  DigitalOcean-backed path that isn't mounted, without creating it. `storage ensure` then only
  attaches and mounts DigitalOcean volumes. `db init` is refused with the order to run instead
  (`apply`, `secrets push`, `dk <env>`, `db configure stanza-create`): a deploy already creates
  the volumes and writes the pgBackRest config. A failed storage check on `dk <env>` now says to
  run `apply`.
- **`secrets push --restart` on a `render: true` compose env (M7).** It restarts the services that read a pushed
  file (the Zabbix agent; the backup timers read their files on every run). Without it, a rotated PSK
  reaches the host file but the running agent keeps the old one until `dk <env> zabbix restart`. A
  rendered `diff` labels an enabled unit `(enable)`, not `(enable timer)`, and the generated README says a
  unit that reads a missing secret file retries until the file exists.
- **`apply` removes what a dropped feature leaves (M7).** When a render stops listing a file, including a
  pushed `*.secret.env` credential file, `apply` removes it (a dropped service is stopped first).
- **A render can be installed without dk (M7 slice 5).** Beside a `render: true` env's files, `render` writes
  `install.sh` (installs the units, scripts and directories, installs the Zabbix env file whole, enables the
  timers and services and restarts the ones whose files changed; `DESTDIR` to look first), a `README.md`
  listing every file, and a `secrets/*.example` for each secret file. The generated headers no longer
  refer to dk's internals. New docs: `docs/HANDOVER.md` (what works without dk) and `UPGRADING_2.md`
  section 6 (turning `render: true` on).

## 2.0.0b6

- **`db restore --file` / `--dumps` refuse a truncated or corrupt dump before dropping anything**
  (#243). The magic-byte check let a dump with a valid header through, and the restore then
  emptied the database before `pg_restore` failed. Each archive is now copied into `db` and
  read through by `pg_restore -f /dev/null` there first (a full read: `--list` reads only the table of contents and misses a dump cut near its end), on compose and rendered hosts alike (and for `dk transfer`);
  if that fails nothing is dropped. A `pg_restore` failure after the
  drop now says the database is empty and what to do (restore again, or the pgBackRest restore).
- **`dns_origins` in `info.yaml`** (#246): extra hostnames dk manages DNS A records for, besides
  `site_origin` and `redirect_origins`: created by `host create` and `host --sync-dns`, verified by
  `dk <env> host`, removed by `host destroy`. DNS only: nothing reaches `DOMAIN` or Caddy.
- **`host create --no-dns`** (#248): everything except the DNS records (an IP `docker_host` still
  follows the new droplet, a hostname one stays), for pre-building a host without moving live names. `dk <env> host --sync-dns` is the
  flip: it now lists each record it will create or change before doing so, and for a rendered
  host also rewrites an IP `docker_host` and gives that name the droplet's host key.
- **Every `ops.restic.data_volumes` entry is a stack volume on compose hosts** (#185). Before,
  only the first (primary media) volume was: a project that marked its other file volumes
  `external: true` failed its first `up` on a new host (Compose refuses a missing external
  volume), and `dk <env> wipe` left them holding the previous deployment's uploads under a fresh
  database. `ensure_volumes` now creates all of them, `wipe` removes all of them, and the wipe
  confirmation lists the volumes it removes. `dk worktree remove --wipe` also removes the
  `worktree.seed_volumes`. Rendered (quadlet) hosts are unchanged. `fetch media` and `transfer`
  still carry only the first entry.
- **`files restore` finds a compose host's snapshots** (#245). On a rendered env with its own
  `backups:`, `latest` filtered by the new host's fixed name, so a repository a compose host
  wrote (random container hostnames) matched nothing and `host create` failed after building the
  host. It now restores this host's latest snapshot, or the latest by path when none carries its
  name yet, and says so. This is the path of a compose prod moving to a rendered host.
- **`PGBR_START_FAST=y`** (#250) writes pgBackRest's `start-fast=y`, so a backup forces its
  checkpoint instead of waiting for the next one (minutes on a quiet database; a host move's
  final backup is taken with the app stopped). Unset writes nothing: existing renders are
  unchanged.
- **`dk <env>` refuses stray options** (#161). An option that belongs nowhere, such as a mistyped
  `--dryrun` before a passthrough, was silently forwarded to it since #155 instead of exiting 2;
  it exits 2 again. Options directly after a passthrough's name are still forwarded.
- **Default S3 bucket names are valid** (#166). A project name with an underscore gave
  `birth_registration-backups`, which S3, Spaces and Garage reject. Derived defaults are
  lowercased with `_` as `-` (dots kept, so `foo.bar` still gives `foo.bar-backups`); an explicit
  `--bucket` or `digitalocean.spaces.bucket` is validated and rejected, never rewritten.
- **Docs say `db`, not `bkp_db`** (#152), and a runbook for moving a compose prod to a rendered
  host: `docs/CUTOVER_COMPOSE_TO_FCOS.md`, from a rehearsal on a copy of a real prod's backups.

## 2.0.0b5

- **`dk <env> host`'s "docker_host differs from droplet" note no longer cries wolf** (found
  hand-testing #207). It stays quiet when the configured name resolves to the droplet's address
  (a compose `docker_host` written as a hostname), and for a rendered host, whose `docker_host`
  is the account's podman socket by design. `dk <env> host --write` on a rendered host now says
  it isn't for one and changes nothing; it used to offer to replace the socket with
  `root@<droplet address>`.
- **`dk <env> host` reads the machine** (#207). After the DigitalOcean and DNS checks it
  connects over SSH and prints one line per check, `ok`/`warn`/`FAIL`:
  - a rendered host: the booted OS version and any staged update (`rpm-ostree`), Zincati, the
    last boots, failed system units, the data volume mounted, the stack account's failed units
    and linger. System state goes through `core` (an admin key); without it that part says so
    and the account's units are still read;
  - a compose host: uptime, a pending reboot, failed system units, disk use on `/`.

  It exits 1 when a unit failed, a mount is missing or the host can't be read; a staged update
  or a pending reboot is only a warning. `--cloud-only` skips the SSH section;
  `--write`, `--sync-dns` and a dry run never connect. `docs/DK_COMMAND_TREE.md` now says which
  command looks at which layer. `context --status` stays (it is in the agent skill and the JSON
  schema); it is a `docker ps` for local envs, not a second host check.
- **Small fixes from the b4 runs** (#220, #235, #207, #233):
  - `dk --version` prints the release (and the commit when installed from git). `dk <env> status`
    is still refused, but the message now names the command for each layer: `ps` the app, `host`
    the machine, `diff` drift, `info` config.
  - A `--dry-run` given after the verb to a command with no `--dry-run` of its own now says
    `--dry-run goes after the env name: dk <env> --dry-run <verb>`.
  - A host step that fails because the account isn't logged in to the registry (`unable to
    retrieve auth token`, `unauthorized`) says so, names `~/.config/containers/auth.json` and
    `dk <env> host login`, and that the tag is fine.
  - The generated `remote-environments` agent rule lists `dk fetch db` / `dk fetch media`, a
    remote read when the fetch source is a remote env. Projects get it with `uv run setup-agents`.
- **Four papercuts from running swlt_ws2 on 2.0.0b4** (#233):
  - A compose `files restore` dry run names the volumes it would replace (all of
    `ops.restic.data_volumes`), not "media".
  - `files snapshots`, `check` and `stats` on an env that neither backs up nor restores its
    files say what to add (`backups: [files]` or `restore_from:`), on both runtimes, instead of
    restic's `RESTIC_REPOSITORY is required`.
  - `dk <env> pgrestore` and `install-systemd` say where they went (`db restore --dumps`;
    `db install-systemd` / `files install-systemd` on compose, `apply` on a rendered host).
  - `dk <env> --dry-run wipe` (and `--dry-run compose down`) on a compose env is a dry run: it
    prints the `docker compose … down` it would run and stops. It used to run `down -v` and
    remove the env's volumes for real; only a non-TTY refusal stopped that, and with a TTY it
    asked for confirmation and then wiped. It needs no TTY now. A real wipe without one still
    refuses.

## 2.0.0b4

- **`dk push` no longer fails on a credential compose requires** (#211). A build in CI has no
  credentials loaded, and compose interpolates the whole file, so one `${KEY:?…}` stopped the
  build before it began. `dk push` now gives every required variable that is unset the value
  `dk-build-placeholder` for the build only, and prints their names. A placeholder that would
  land in a service's `build.args` stops the push instead, naming the service and argument.
- **A credential that is optional by design is written `${KEY?KEY must be set}`** (no colon: set,
  but may be empty), not `${KEY:-}`, which `dk <env> check` fails (#212). Docs only: FCOS.md
  (Principles) and UPGRADING_2.md.
- **`dk <env> db`, `files` and `restore` are one dispatcher on both runtimes** (M5,
  `stack_commands`). The deprecated `bkp_*` spellings, refusing what a runtime doesn't have,
  refusing a backup on an env without `backups:`, creating missing write credentials and the
  whole `db restore` source choice are written once; pgBackRest and restic themselves stay per
  runtime. Behaviour changes:
  - **`db restore --file`, `--dumps` and the dump fallback ask for the env name on compose
    too**, as a rendered host already did. Pass `--yes` in scripts; without a TTY and without
    `--yes` they refuse before touching anything.
  - **A rendered host with no pgBackRest repository restores the local dumps** on a plain
    `db restore`, fetching them first when missing, as compose does (it used to refuse). Only
    when the env neither backs up nor restores its database: one with `backups: [db]` or
    `restore_from` whose repository can't be found (missing credentials, a stale render) now
    refuses on both runtimes instead of restoring an old dump.
  - **Restoring several dumps stops the app once** (on a rendered host) and runs the
    post-restore hooks after the last one, so the app never serves a half-restored cluster.
    If a restore fails, the app stays stopped (it used to start again on the broken database)
    and the command says to run `dk <env> start` once the database is fixed. If the app
    doesn't start again after a good restore, the command says so and fails instead of
    printing "done".
    The fetch of missing dumps waits until every check and the confirmation have passed, and
    a dry run reports an archive a real run would refuse.
  - **`db restore --dumps` restores the Metabase dump on a rendered host too**, then runs
    `post_metabase_db_restore`; it refuses up front when those hooks need a `<web>-task` unit
    the render lacks.
  - A `db restore` dry run with no dump no longer runs `dk fetch db`; it says it would.
  - Compose `files restore --dry-run` prints what it would replace instead of restoring.
  - Refusing a backup on an env without `backups:` exits 2 on compose too (it was 1).
  - **`dk <env> restore --dry-run` is a dry run.** The flag went to pgBackRest's options
    instead (only `dk <env> --dry-run restore` worked), so the command ran for real: on a
    rendered host it stopped the app and db, then pgBackRest refused the option and they stayed
    stopped.
- **Restoring a `pg_dump -Fc` archive is one code path on both runtimes** (M5): `db restore
  --file` / `--dumps` and `dk transfer` into a rendered host now run `db_archive.restore_archive`
  over `StackBackend`. Compose and quadlet envs used to each carry their own copy of the
  sequence (copy into db, drop and create, `pg_restore`, remove the copy, hooks). No change
  in what runs; two small differences: a rendered host starts db first when it's stopped
  (compose already did), and the compose Metabase leg shares the code too. A compose restore
  still has no confirmation and doesn't stop the app; a rendered host's still does both.
  A restore or transfer into a rendered host now refuses up front when a post-restore hook runs
  `manage.py` and the render has no `<web>-task` unit (it used to fail at the hook, after the
  database was replaced). A `--dry-run` prints its plan and then says a real run would be
  refused (exit 1). Metabase's hooks count only for the pgBackRest restore, which brings
  Metabase's database back.
- **`post_db_restore` manage commands run in one-shot containers, on both runtimes** (M5).
  They used to `exec` into the web service, which compose had to start (`up -d web --wait`) and
  which had to be healthy against the restored database. Compose now runs each command with
  `docker compose run --rm --no-deps`; a rendered host gets a `<web>-task` unit (`Type=oneshot`,
  web's image, env, secrets and volumes) that dk starts with a per-run drop-in setting the
  command. Both need db running, not the app. **A rendered host needs `render` and `deploy`
  once** to install the task unit; its volumes now take the shared SELinux label. An empty
  argument in a hook command is refused on a rendered host (systemd would drop it and what
  follows). `post_metabase_db_restore` is unchanged on compose, and uses the task unit on a
  rendered host.
- **`dk fetch db --only metabase` from a rendered host dumps the Metabase database.** The quadlet
  path always dumped the app database (`$APP_DB`), so every `via: dk` entry's file got the app's.
  It now follows compose: the `app` entry dumps `$APP_DB`, any other entry its `db_name`.
- **`dk fetch db` from a rendered host starts db first when it's stopped**, as it already did on
  compose (`systemctl --user start` on db's unit, which waits until Postgres answers). Both
  runtimes now go through one code path (M5).
- **`dk <env> pull_media` is deprecated: use `dk fetch media --env <env>`** (#43). It warns, then
  does what `fetch media` does, into `native.fetch_media.dest` unless `--target` (it used to copy
  into `<backend>/media`).
- **`dk fetch media` reads the media where the env keeps it, whichever runtime** (M5). On compose
  it now finds the mount from the compose file, so a local env's host directory and a volume
  with a compose `name:` work, and it copies with `tar` through the engine where rsync can't reach
  the volume or fails, as `pull_media` did. `--host` / `--compose-project` keep the old lookup.
  `--host` no longer applies to a rendered host's env.

## 2.0.0b3

- **`fcos.auto_update` pulls every image before it restarts anything, and `fcos.auto_update_at`
  sets when it runs** (#213). `podman auto-update` pulls and restarts one unit at a time, so a
  dependency's restart took the app down while the app's image downloaded (1 min 37 s on a test
  host). A rendered drop-in for the account's `podman-auto-update.service` now pulls them all
  first (`ExecStartPre`). `auto_update_at: "HH:MM"` moves the run from Podman's midnight to that
  time in the host's time zone, on time; `apply` restarts the timer for it.

## 2.0.0b2

- **`monitoring: zabbix` can be turned on for a running host with `apply`.** The `tmpfiles.d`
  file that makes the read-only Podman socket's directory (and the backup status directory) was
  written into Ignition only, so a host booted without monitoring never got it and the agent and
  `podman-ro-proxy` failed to start. It's now an installed file (`monitoring/tmpfiles.conf`), and
  `apply` runs `systemd-tmpfiles --create` on a new or changed one before restarting units.

- **`host create` gives `docker_host`'s name the new droplet's SSH host key.** It records the
  droplet's keys under its IP, then replaces any entry for the name, so dk's next command doesn't
  fail with "REMOTE HOST IDENTIFICATION HAS CHANGED" when an earlier host behind the name wasn't
  destroyed through dk. The keys are copied from the IP's entry, so it doesn't wait for DNS.

## 2.0.0b1

The first beta of 2.0, tagged on `dev-2.0`. Compose hosts are tested on swlt_ws2 (staging
deploys, a qad host's backups), rendered Fedora CoreOS hosts on catalpa_bero staging (`host
create` restoring prod's database and media) and catalpa-site. M5 and M7 continue on `dev-2.0`
as later betas; pin the tag, not the branch.

Moving a project to 2.0: [docs/UPGRADING_2.md](docs/UPGRADING_2.md) lists what to change.

### Added

- **`dk <env> restore`, and `host create` restores onto a new data volume.** `dk <env> restore`
  restores the database and the media together, with one confirmation: on a rendered env, the
  app stopped throughout, started again as found, then the `ops.post_db_restore` hooks; on
  compose, `db restore` then `files restore`. `dk <env> host create` for a rendered env now
  restores before starting when its data volume is new, from `restore_from`'s backups or the
  env's own, whatever exists, by IP (no DNS needed yet) and without asking (the volume is empty).
  A rebuilt prod thereby continues its backup chain. A reused volume keeps its data; `--empty`
  starts with none; `--no-start` restores and stops there.

- **Restore-only envs: `restore_from` and `dk <env> secrets read-key` (#204).** `restore_from: prod`
  in an env's `info.yaml` names the env whose backups it restores. `dk <env> secrets read-key`
  creates a Spaces key for that env alone, `<bucket>-<env>-read`, that can only read the source's
  bucket(s), and writes the env's `pgbr_s3_read_*` / `restic_read_*` from the source's settings
  with `sops set`, printing nothing. Each env's access can now be revoked alone, instead of every
  restoring env sharing one hand-made reader key. On a rendered (`runtime: quadlet`) env, read
  credentials become Podman secrets for one-off restore containers only: no backup units, WAL
  archiving or timers. `db restore` replays the source's WAL in the one-off, promotes, then starts
  `db`; `files restore latest` picks the source's latest snapshot by path. `db info` and
  `files snapshots` read the source's repositories; the backup commands are refused. `files restore` then makes the volumes the edge mounts readable to it (`o+rX`), since a compose host's media can be `2750`/`640` and Caddy runs in its own ID range. A quadlet
  `db restore` (pgBackRest) now runs the `ops.post_db_restore` hooks too, as compose does. Read
  and write credentials in one rendered env are refused for now.

- **`host create` puts a DigitalOcean cloud firewall on every droplet it makes (Josh Brooks).**
  `dk-<droplet>` lets in SSH, HTTP, HTTPS (and HTTP/3) and ping, and lets out only DNS, HTTP(S),
  NTP, mail, git over SSH and Zabbix (port 10051). The rules are containerwharf's defaults,
  adopted after a compromised staging server ran a miner and a tunnel. It filters before the
  droplet, where Docker-published ports get around ufw. `digitalocean.firewall: false` makes none;
  `{out_tcp: [...], out_udp: [...]}` adds outbound ports, `{out_open: true}` opens outbound. A
  droplet that already existed keeps the firewall it has. A compose host whose Zabbix agent takes
  passive checks (inbound 10050) doesn't get that port: add the rule or use active checks.
  `host create` also takes its own flags after `--`, as QUICKSTART says, and with `--project` or
  `--context` it finishes (`docker_host`, DNS) in that project and account.

- **`dk <env> host create` creates a rendered host (`runtime: quadlet`) on DigitalOcean (tooling
  2.0, M6).** It replaces the `doctl` steps a person ran:
  1. checks the committed render is current and its Ignition fits in 64 KiB;
  2. reuses the env's detached data volume (after `host destroy --keep-volumes`) or creates one;
  3. creates the droplet from `digitalocean.image` with the volume attached and the Ignition as
     user data;
  4. points the DNS records at it;
  5. runs `host provision` (`--no-start` for a restore, `--no-provision` to stop before it).

  It refuses when the droplet exists (Ignition runs only on first boot) or the volume is attached
  elsewhere. Before, `host create` on a quadlet env built an Ubuntu droplet with cloud-config.
- **`storage.data_volume`: one data directory, optionally on one DigitalOcean volume, in the
  `storage` block compose envs already use.** A quadlet env reads its path and volume (`name`,
  `size_gib`, `filesystem`) from there; omitted, it's `/var/mnt/data` on a 10 GiB
  `<hostname>-data` volume, as before. It replaces `fcos.data_mount` and `fcos.block_volume`,
  which are now refused. Compose envs keep `storage.volumes`; `data_volume` comes to them with
  M7.

- **A project-level `credentials.yaml`, and the registry login kept in it (tooling 2.0, M3c).**
  `docker/credentials.yaml` (beside `envs/`) holds what every env shares; `dk secrets` edits it
  with sops. It needs its own `.sops.yaml` creation rule, which can name fewer people than the
  env files'. An env's `credentials.yaml` overrides a value of the same name. Rendered hosts
  read both files: the render sees both files' names, and `secrets push`, `host provision` and
  `host login` both files' values. Compose envs don't read it yet.

  With `registry_user` and `registry_token` in it, `dk <env> host provision` logs a new host in
  to the image registry without asking; the token goes over SSH's stdin to
  `podman login --password-stdin`, never on a command line or in the output. The new
  `dk <env> host login` logs in again from sops after the token is rotated, and shows who the
  host is logged in as. Without the keys, provision asks for the token as before.

- **`dk <env> host destroy` tears a disposable env's DigitalOcean host down (#69, tooling 2.0
  M2b).** It's the inverse of `host create` and of a rendered host's provisioning, and runs only
  for an env with `digitalocean.allow_destroy: true` in `info.yaml`. No flag overrides that. In
  order:
  1. removes the env's DNS A records that point at the droplet;
  2. shuts the droplet down cleanly, since a delete is a hard power cut that can lose file
     writes still in the page cache;
  3. detaches and deletes its volumes (for a rendered host, its data volume), deleting the
     droplet in between;
  4. forgets it locally: `docker_host` when it named the droplet's IP (a hostname is kept, since
     it stays right for the next host), and the known_hosts entries.

  It shows the plan, then asks for the env name, and, when volumes go, for `delete-volumes` or
  `keep` (which carries on as `--keep-volumes` would). If the
  droplet delete fails, it stops before the volumes. It takes no backup and never touches the
  backups. `--dry-run` (either position), `--keep-dns`, `--keep-volumes` and
  `--keep-docker-host` are available.

  The droplet's cloud firewall `dk-<droplet>` (which `host create` makes) goes after the
  droplet, unless another droplet is in it or `--keep-firewall`. A token that can't list
  firewalls leaves it, with a note, rather than failing the destroy.

  Once the droplet is gone, for example after `--keep-volumes`, running it again deletes what the
  env left behind: its detached volumes and its empty firewall, after the same confirmations. A
  volume attached to a droplet, or a firewall another droplet is in, is never touched: that
  droplet isn't this env's.

- **A bare `dk <env>` brings a quadlet env up to date (tooling 2.0, M1).** On a compose env it
  runs `up -d`; on a `runtime: quadlet` env it was refused. Now it:
  1. checks the committed render is current;
  2. checks every secret is on the host;
  3. installs any files that differ, as `fcos apply` does;
  4. pulls every image the account's quadlets run, and restarts the units whose image changed;
  5. checks the stack's units are active.

  Step 4 is how a new image under the same tag goes out with `fcos.auto_update` off. `--tag`
  is refused on a quadlet env (images follow `image_tag`, through a render), and
  `--dry-run` shows the plan without pulling. See `docs/TOOLING_2.md` for the 2.0 plan.
- **Backup credentials are created on quadlet envs too, and an env can have its own bucket.**
  - When `pgbr_s3_write_*` or `restic_write_*` are missing, `db configure stanza-create`, `db
    backup`, `files init` and `files backup` on a `runtime: quadlet` env now offer the same Spaces
    provisioning as on compose envs. They then push the changed Podman secrets to the host and
    restart `db`.
  - A `spaces:` block in an env's `info.yaml` overrides `digitalocean.spaces` for that env (for
    example `bucket:`), so a test env's key can't reach prod's backups.

### Changed

- **Releasing: pre-releases.** `scripts/release.sh` and `finalize-changelog.sh` take PEP 440
  versions (`2.0.0b1`, `2.0.0rc1`) and refuse `2.0.0-rc.1`, whose wheel version (`2.0.0rc1`) the
  release workflow would reject. A pre-release is tagged on the branch it's cut from; a release
  still on `main`. The workflow publishes a pre-release as such, not as "Latest"
  ([RELEASING.md](docs/RELEASING.md)).

- **dk's SSH calls to a rendered host share one connection.** OpenSSH's `ControlMaster` (sockets
  in `~/.ssh/dk-control/`, 0700), kept for a minute after the last call, so the next dk command
  reuses it too. About 0.7 s a call instead of 3.4 s from Dili to sgp1; `dk staging ps` 1.5 s
  instead of 5.8 s. `DK_SSH_REUSE=0` turns it off. Compose hosts' calls are unchanged.
- **Secrets go to a rendered host in one SSH connection, not one each.** `host provision`,
  `secrets push` and the backup-credential pushes send every secret of the account in one call
  (and the system's in another, as root): one `<name> <base64 value>` line each on stdin, made
  into Podman secrets on the host, the values never on a command line. The host confirms each;
  one it didn't fails the push and says which.
- **A rendered host keeps a registry login only with `fcos.auto_update`.** Every other env
  (always prod) logs in for each pull and keeps nothing: dk sends a token over SSH's stdin, the
  host logs in to an auth file under `/run/user/<uid>`, pulls, and removes it when the pull ends.
  `host provision` now pulls every image itself (before starting, and before a restore's
  one-offs), and removes a login an older dk stored. The token comes from `DK_REGISTRY_TOKEN` /
  `DK_REGISTRY_USER` (CI), `registry_user` / `registry_token` in sops, `gh auth token` with
  `read:packages` (dk warns when its scopes are wider), or a prompt. So a registry bot is needed
  only where `podman auto-update` pulls with nobody there; `host login` is for those envs.
- **A quadlet env needs an `ssh://` `docker_host`: `render` and `host create` refuse one
  without.** Every dk command after `host create` reaches the host through it, and without it the
  render took the env's settings as a local env's: Caddy got `http://` site addresses and
  `localhost`, so the host served plain HTTP.
- **Monitoring on a rendered host is per env, and off by default.** `ops.zabbix` in
  `tooling.yaml` used to put the Zabbix agent, `podman-ro-proxy` and the backup status files on
  every `runtime: quadlet` env of the project. Now an env opts in with `monitoring: zabbix` in its
  `info.yaml`, as compose hosts are monitored only once someone runs `dk <env> zabbix install`.
  The render refuses `monitoring: zabbix` without `ops.zabbix`, and warns when the env has no
  `zbx_tlspsk` / `zbx_tlspskidentity` (the agent would talk to the server unencrypted). A rendered
  env that should stay monitored adds `monitoring: zabbix` and renders again.
- **`runtime` decides how a host is set up; contradicting settings stop dk.** `quadlet` is Fedora
  CoreOS with Ignition, `compose` Ubuntu with cloud-init, on DigitalOcean. A `bootstrap:` or
  `provider:` key in `info.yaml` is refused rather than ignored, as is an `fcos:` block without
  `runtime: quadlet` (which would otherwise get an Ubuntu host from `host create`). Quadlet
  `host create` refuses an image slug: `tooling.yaml`'s `digitalocean.image` is usually Ubuntu's,
  for compose envs, so the droplet would boot it and ignore the Ignition.
- **Breaking: `info.yaml` says which envs back up and which restore, not the credentials.**
  `backups: [db, files]` switches an env's backups on (pgBackRest, restic), `restore_from: <env>`
  its restores from that env's backups. Without `backups:` an env takes no backups: on compose,
  `db backup`, `db configure stanza-create`, `install-systemd`, `files init` and `files backup`
  refuse with a hint instead of offering to create a bucket; on a rendered env there are no
  backup units. Credentials without their setting stop every `dk <env>` command, so **add
  `backups: [db, files]` to each env that backs up (prod) and `restore_from: prod` to each env
  with read credentials (staging, full, dev) when moving to 2.0**. A rendered env's render no
  longer changes with the credentials, so a new env runs `render` → `host provision` →
  `db configure stanza-create` in that order. Also fixed: compose `db configure stanza-create`
  offers to create missing credentials again, as documented.

- **doctl lookups run once per dk command.** `host create` asked DigitalOcean for the same
  projects, droplets and domain records two or three times, one step after another (about 25
  doctl calls; now about 14). Read-only `list`/`get` results are kept for the command's life;
  any create, delete or assign empties them, so the next step sees the change. The poll that waits
  for a new droplet to show in its project asks afresh each try.

- **restic 0.18.1 (was 0.17.3) on every runtime.** 0.18 restores can leave extended attributes
  alone (`--exclude-xattr`), which a quadlet `files restore` needs: restoring a snapshot onto an
  SELinux-labelled volume otherwise fails once per file. Same repository format, so existing
  repositories and snapshots work as before; compose hosts pull the new image on their next backup.

- **`dk <env> up -d`, `dk <env> config`, `dk <env> down` … no longer reach docker compose on a
  compose env (tooling 2.0, M3).** They're refused with a hint: `dk <env> compose <verb> …` runs
  compose itself. A bare `dk <env>` is still `up -d`, and the running app's verbs stay
  `dk <env> ps|logs|exec|start|stop|restart`, as on a quadlet env. That frees `dk <env> <verb>`
  for dk's own verbs. The VS Code tasks (`setup-vscode`, generator version 9), the dk-stack
  skill, the agent rules and the docs use the new forms: `dk dev` to start, `dk dev compose
  down` to stop.
- **`dk <env> db backup` defaults to `incr` (tooling 2.0, M3b).** As pgBackRest's own default,
  it takes a full backup when the repository has none. `full`, `incr` and `diff` are still
  accepted, on compose and quadlet envs.

- **Rendered-host commands are plain env verbs (tooling 2.0, M2).** `dk <env> fcos render`,
  `check`, `diff` and `apply` are now `dk <env> render`, `check`, `diff` and `apply`.
  `fcos ignition` and `fcos provision` are now `dk <env> host ignition` and `host provision`, and
  `fcos secrets push` is `dk <env> secrets push`. A bare `dk <env> secrets` still edits
  `credentials.yaml`. The `fcos …` spelling still works and prints the new one. On a compose
  env the new verbs are refused, since compose hosts aren't rendered yet. `--dry-run` and `-y`
  now work before or after these verbs (`dk <env> --dry-run diff` used to lose `--dry-run`).
  Generated files' header now says `dk <env> render`, so each rendered env's next `apply`
  rewrites every file once.

- **The Spaces write key dk creates is per env: `<bucket>-<env>-write`** (was `<bucket>-write`).
  Envs that share a bucket each get their own key, where a second env used to be refused because
  the key name already existed. Existing keys and credentials aren't touched.

- **`tests backend` now passes extra arguments on to pytest (#189).** `uv run tests backend -k
  name -n 4 tests/test_foo.py` used to exit 2 with "unrecognized arguments", so projects ran
  `uv run --group test pytest …` from `paths.backend` instead. Every `--` is dropped, not only a
  leading one, for `backend` and `workspace` alike.
  `tests workspace` also accepts a pytest option as its first argument now (`tests workspace -k
  name`); before, that only worked after a path or a `--`.
- **`dk <env> fcos render` and `dk <env> fcos check` (#182).** These are the first part of
  deploying to Fedora CoreOS with rootless Podman. `render` turns the env's resolved compose
  file into quadlets, settings files, the edge's socket unit and its Caddy JSON, and writes them
  to `docker/envs/<env>/generated/fcos/` for you to commit. `check` fails when the committed files
  differ from a fresh render. It also fails when plain `docker compose up` would start without a
  credential, so write each credential as `${KEY:?…}`. An env with `runtime: quadlet` in its
  `info.yaml` refuses the compose commands. A render also writes the host's Butane config
  (`host.bu`), the backups (pgBackRest and restic, from the existing `pgbr_s3_write_*`,
  `restic_write_*` and `ops` keys, with every repository setting as a Podman secret) and
  monitoring (an unprivileged Zabbix agent and a read-only Podman API). See `docs/FCOS.md`.
- **`dk <env> fcos ignition`, `provision`, `secrets push`, `diff` and `apply` (#182).** They
  put a committed render on its host, and refuse to while the render differs from a fresh one.
  `ignition` compiles `host.bu` for the droplet's user data. `provision` sets up a host that
  booted from it: it pushes the secrets, logs in to the registry and starts the stack.
  `secrets push` streams values from `credentials.yaml` into Podman secrets over SSH, without
  writing or printing them. `diff` compares the host's files, data directories, timers and
  secret names with the render. `apply` installs what differs and restarts only the units that
  read a changed file. `info.yaml` `fcos.admin_keys` (logging in as `core`, with sudo) is set
  apart from `fcos.ssh_authorized_keys` (the account that runs the stack, without sudo). Both
  are rendered as key files, so `fcos apply` changes a running host's keys and removes any
  other key file, and refuses to remove the last of your keys from `core`.
  A Zabbix 7.0 template, `docs/zabbix/catalpa-backup-status-fcos.yaml`, alerts when an FCOS
  host's backup status files stop being refreshed. The render aliases their modification times
  to fixed agent keys (`backup.status.<kind>.mtime`).
- **dk's stack commands on `runtime: quadlet` envs (#182).** `logs`, `ps`, `exec`, `manage`,
  `restart`, `stop` and `start` now work on an env whose stack runs as Podman quadlets, over
  SSH as the account in `docker_host`: `journalctl --user`, `podman exec` and
  `systemctl --user`. They need no SOPS decrypt or compose file. The compose verbs that would
  start a second stack (`up`, `down`, `run`, …) are still refused, each with what to use
  instead. `dk fetch db` and `dk fetch media` also work from a quadlet env:
  `pg_dump` through `podman exec` (no password), and rsync of the media directory on the data
  volume. The backup commands work too: `db info/check/version/backup/pgdump`,
  `db configure stanza-create/verify`, and `files backup/snapshots/check/stats/init`, through
  the units and containers the render installed. `db restore` (pgBackRest, `--delta`) and
  `files restore` work as well, each after you type the env name. So do `db restore --file/--dumps`,
  `pull_media` (by rsync), and `dk transfer` with a quadlet env at either end. `db restore` leaves the stack as it found
  it: on a host provisioned with `--no-start` the app stays stopped until the media is restored and
  `host provision` starts it.

### Fixed

- **A rendered host's port 80 is plain HTTP again, and redirects to HTTPS, when the Caddyfile has
  an `http://` site.** On the passed socket (`fd/3`) Caddy couldn't tell the server was port 80's,
  so it served TLS there (plain HTTP got "Client sent an HTTP request to an HTTPS server") and
  kept asking Let's Encrypt for certificates for the `http://` site's names (e.g. a placeholder
  like `redirect.unused`). That server now gets `automatic_https.disable`, and after its own
  routes a 308 to HTTPS for the rest. Checked with the edge image's Caddy.
- **A quadlet env restores the media from a compose host's snapshots.** They keep the media at
  `ops.restic.backup_path` (e.g. `/mnt/btrfs-data/<project>-media`), where the restore unit mounts
  it, but the restore and its "is there a snapshot" check looked only under `/backup/`: the check
  asked restic for an empty path, found nothing, and the new host started with no media.
- **A quadlet env's pgBackRest restore runs `ops.post_metabase_db_restore` too (#209).** After
  `db restore`, `restore` and `host create`'s restore, the quadlet backend ran only
  `ops.post_db_restore`, so a project's Metabase follow-ups and its `restart_services` were left
  to do by hand. It now runs them after the app's hooks, as compose does (the restore brings back
  the whole cluster, Metabase's database too); a stopped stack prints both sets to run. A dump
  restore (`--file` / `--dumps`) still runs only the app's: it replaces only the app database.
- **`dk <env> render` works for a compose file named from the shell (#208).** A root
  `name: ${PROJECT_NAME}` that direnv fills stopped the render ("project name must not be
  empty"), which ignores the operator's shell. The render now gives compose the project name a
  compose deploy to a remote host gets (`env.compose_project_name`, else
  `stack.compose_project_default`), so it doesn't depend on who runs it.
- **`dk worktree create` run in another checkout under `.worktrees/` no longer nests.** Run in
  a plain git worktree (an agent's, say), it put the new one inside that checkout, where
  `dk worktree list` and `remove` didn't look ("unknown worktree"). It now goes under the main
  checkout's `.worktrees/` like any other, still cut from the branch the current checkout is on.
  `remove` and `info` also find one an older dk nested.
- **A change to comments only no longer restarts a quadlet env's stack.** `dk <env> apply` and
  a bare `dk <env>` restarted every unit a changed file touched, even when only a comment
  changed. That happens to every file at once when a newer dk rewords the render's header. Those
  files are still installed (and systemd reloaded) but nothing restarts. They're listed as
  `(comments only)`, and the "Podman keeps the existing volume" notes and the core-keys lockout
  check skip them. In a dry run of a bare `dk <env>`, "nothing changed" now comes last, and the
  plan no longer prints after the messages about it when output is piped.

- **An interrupted media push into a quadlet env still hands the files to the media's owner.**
  The `podman unshare chown -R` after rsync ran only when rsync succeeded. A Ctrl-C or a failure
  left the files it had written owned by the account's namespace root, so Django couldn't write
  beside them. The chown now runs in any case.

- **A quadlet env's Postgres no longer crash-loops when archiving fails.** pgBackRest's async
  `archive-push` leaves a process behind, which postgres (PID 1 in the container) inherited.
  When that process exited non-zero, for example with the repository unreachable, postgres
  treated it as a crashed backend and restarted in recovery mode about every ten seconds. A
  `migrate` that ran then failed, so `django` never started. The render now gives `db`
  `RunInit=true` whenever pgBackRest is configured. **Compose deploys have the same exposure:**
  prod's Postgres is PID 1 with no init. Add `init: true` to the db service.
- **A bare `dk <env>` on a quadlet env starts stack units that are down,** as `up -d` does.
  Their `PartOf=` one-shots get `reset-failed` first, so a failed `migrate` runs again. It used
  to report the unit inactive and stop there.

- **`dk <env> files backup` on a quadlet env shows restic's output again.** The restic quadlet
  logged with `LogDriver=passthrough`, so its output went to the journal as the container's
  ID-range uid (609823 on catalpa-site), which `deploy`, and so dk, can't read. Now
  `LogDriver=none`: the output comes through podman's attached stdout, once, as the unit's.

- **Spaces provisioning no longer prints a key's secret.** Creating a bucket ran
  `s3cmd info`/`mb` with `--access_key=… --secret_key=…`, and dk echoes every command it runs,
  so the temporary full-access bootstrap key's secret appeared in the terminal (and in `ps`).
  dk deleted that key seconds later, which limited the exposure. The key now goes to s3cmd in a
  0600 config file in a private temporary directory, removed afterwards.

- **`dk` now echoes the commands it runs (`$ …`) to stderr, not stdout (#196).** Redirecting a
  `dk` command's output to a file put the echo line at the top of the file. For binary output
  that broke the file, e.g. `dk <env> docker exec db pg_dump -Fc > x.dump` gave a dump that
  `pg_restore` rejected. This affected `dk <env> docker …` and the compose passthrough verbs
  (`exec`, `logs` and others). If you `grep` `dk` output for the `$ ` line, add `2>&1`.
- **dk's Zabbix backup checks no longer depend on the agent image version (#148).** `dk <env>
  zabbix install` mounted the UserParameters in `/etc/zabbix/zabbix_agent2.d/`, which 7.0 agent
  images don't read, so on 7.0 the backup checks stopped reporting with no error. They now go in
  `/etc/zabbix/zabbix_agentd.d/`, which 7.0 and 7.4 both read. The default image is now pinned to
  `zabbix/zabbix-agent2:alpine-7.0-latest` to match the 7.0 server, instead of `alpine-latest`
  (currently 7.4). Re-run `install` and `restart` on existing hosts.
- **`dk worktree remove` (with or without `--wipe`) now removes the worktree's routes from the
  shared local proxy (#184).** It stopped the stack with its own `compose down` and never took the
  routes out, so every removed worktree's hostnames, and their `-lan-<ip>` twins, stayed in the
  proxy and answered 502. The routes are removed once the stack is down, as `dk <env> down`
  does. Only that worktree's routes are touched. If the proxy isn't running there is nothing to
  do, a route that can't be removed only warns, and `--dry-run` lists the routes it would
  delete. Routes left by worktrees removed before this release, and LAN routes for an old LAN
  IP, still have to be deleted by hand.
- **`dk worktree seed` (and so `dk worktree create`) no longer leaves the main checkout's `db`
  running (#195).** The seed starts a stopped source `db` to `pg_dump` it. It now stops that
  service again once the dump is done, or has failed, and says so in one line. A source `db` that
  was already running is left running, and the worktree's own `db` stays up as before.
- **`dk fetch db` with `via: dk` now dumps the database each entry names (#173).** It always
  dumped the stack's app database, so a `metabase` entry with `via: dk` wrote app data into the
  Metabase dump, and the next `db restore` loaded it into Metabase's database. Entries other than
  `app` now dump their `db_name`. The `app` entry still dumps the database the stack's `db`
  service is configured with (`DJANGO_APP_DB`, falling back to `DJANGO_DB`), as before, and
  ignores its own `db_name`. No project fetches Metabase this way yet.
- **The proxy now serves the LAN CA (`/catalpa-local-ca.crt`) as
  `application/x-x509-ca-cert` (#168).** It used to send no `Content-Type`, so Chrome on Android
  showed the PEM as text instead of offering to install it. `dk proxy ca` also has more Android
  notes: a screen lock is required, choose *VPN and apps* for credential use, Firefox needs *Use
  third-party CA certificates*, and the Android 8.x settings path. A proxy that is already
  running keeps its old Caddyfile (#70), so run `dk proxy down` then `dk proxy up` to pick this
  up.
- **`dk <env>` now refuses a remote env whose `info.yaml` has an empty `site_origin` (#186).**
  When `site_origin` was empty, dk made up a `{slug}-{env}.{dev.site_origin_base}` hostname
  even for an env with a remote `docker_host`. An env copied from `_template/info.yaml` (which
  ships `site_origin: ""`) then deployed on a `*.localdev.temp.build` host nobody controls, and
  sign-in and invitation links in emails pointed there. dk now stops with
  `docker/envs/<env>/info.yaml: site_origin is empty; a remote env … needs an explicit
  site_origin`, including under `--dry-run`. Local envs with no `docker_host` still get the
  derived hostname.

## 1.7.0

### Fixed

- **`dk <env> stop` no longer rebuilds the stack first.** After a new commit, `stop`, `kill`,
  `rm` and `pause` rebuilt every stack image and recreated the containers before stopping them,
  which could take many minutes. They now skip the stale-stack check, as `down` already did.
- **`dk worktree seed` (and so `dk worktree create`) no longer fails on a new worktree when
  `worktree.seed_volumes` or `ops.restic.data_volumes` lists a volume besides media (#177).**
  Only a compose `up` created those volumes, so the copy into a worktree that had never been
  up'd hit `no such volume` and the database step never ran. The seed now creates each missing
  one with Compose's project and volume labels, plus the driver, options and labels its compose
  entry declares, so the next `up` adopts it.
- **`dk worktree remove --wipe` now removes the images the worktree's stack made (#165, #177).**
  - The `<project>-<service>` builds are removed. In swlt_ws2, 260 of these had piled up.
  - Named images tagged with the worktree's branch (e.g. `swlt-postgres:worktree-<slug>`) are
    removed too.
  - dk chooses these images itself and doesn't use `compose down --rmi local`, because on
    Compose v5 that also removes tagged `image:` refs, including ones the main checkout uses.
  - Images whose tag comes from `image_tag` or a git tag at HEAD are kept, because the main
    checkout may use them too.
  - A failed image removal only warns, and `--dry-run` lists what would be removed. A plain
    `remove` keeps images, as before.
- **`dk worktree remove --wipe --dry-run` lists every volume and image the real run removes**
  (#108). It used to name only the `external:` volumes and leave out the ones `compose down -v`
  takes, which on swlt_ws2 included the private upload store (5 listed, 8 removed). The dry run
  and the real run now share one list: every volume the compose file declares that Docker labels
  with the worktree's compose project, any other volume with that label, the `external:`
  volumes, and the images above. A declared volume with a fixed `name:` that carries another
  project's label (for example the main stack's) is shared, so it is kept.
- **`dk worktree seed --from <path>` warns when the path is a worktree.** The seed always reads
  the main checkout's stack, so a sibling worktree's data was never what got copied.
- **The db image is the one compose names.** `dk <env>` commands now take the db image name
  from the env's resolved compose file and use it for the pgBackRest config volumes and
  restores, instead of building it from `ops.pgbackrest.default_registry` or the registry in
  `docker/images.yaml`. A local project that leaves `image_registry: ""` (as QUICKSTART
  recommends) now works with `ops: {}`, and on Podman the name matches the `localhost/…` image
  compose built. An explicit `Postgres_IMAGE` still wins, and the old naming still applies if
  compose cannot be resolved.
- **A restored PostGIS database is owned by the app role again** (#163). With
  `native.reset_db.postgis: true` (and no `restore_as_super`), Compose `pg_restore` runs as
  `--role postgres` so the extension restores, which left every table owned by `postgres`. The
  next migration that altered a table then failed with "must be owner of table". This hit
  `dk worktree seed`/`create` (pas_indmo#329), and also `dk <env> db restore` and
  `dk transfer --db`, which share the restore. After the restore, every restored schema,
  table, view, materialized view, sequence, function and type is now handed to the app role.
  PostGIS's own objects stay with `postgres`. An explicit `--role` in `pg_restore_args` is left
  alone.
- **Concurrent `dk … up` runs no longer drop each other's proxy route** (#110). Registering a
  route read the shared proxy's whole server block, changed it and wrote it back. Two worktrees
  started in the same second could each write a block without the other's route, leaving one
  host with a TLS error (curl exit 35) on a healthy stack. Each route is now replaced by its id
  (`PATCH /id/<route-id>`) or appended on its own (`POST …/routes`), so no run rewrites
  another's. Writes that lose a race, and admin connections Caddy drops mid-reload, are retried.
  Afterwards the route is read back, and `up` fails if it is missing.

### Added

- **dk sets `STACK_PLATFORM`, so local stacks can stop running under amd64 emulation (#138).**
  - A new optional `deploy_platform` in `docker/images.yaml` sets what servers run. It
    defaults to `linux/amd64`.
  - Projects change each pin to `platform: ${STACK_PLATFORM-linux/amd64}`. dk then sets:
    - `dk push` and remote envs: `deploy_platform`.
    - Local envs that build from source, and `dk build`: `""`, so images build natively.
    - Local envs that pull a pinned `image_tag`: `deploy_platform`.
  - A `STACK_PLATFORM` value in an env's `info.yaml` `env:` always wins. swlt_ws2's existing
    `STACK_PLATFORM: ""` lines keep working, and are now redundant.
  - Projects that keep literal `platform:` pins are unaffected.
  - `dk push` now checks every built image against `deploy_platform`, including services with
    no `platform:` key. Before, those only warned.
  - The throwaway alpine containers used by media pull/push no longer force
    `--platform linux/amd64`.
  - Known limitation: local and pushed images share a local tag, so after a `dk push` from
    Apple Silicon the next local `up` rebuilds once.
### Changed

- **Every key under `ops:` is now optional (#153).** A project that uses `ops:` only for local
  database work, such as `dk dev db restore`, no longer has to make up deploy-host values.
  - Derived from `project.name` when left out, matching every current consumer:
    `install_prefix` (`/opt/{name}`), `config_dir` (`/etc/{name}`), `systemd_unit_prefix`
    (`{name}-`) and `transfer_workdir` (`.{name}-transfer`).
    Deriving needs `project.name` to be a plain slug (letters, digits, `_ . -`); otherwise
    loading names the key to set. Units are checked against a derived `systemd_unit_prefix`
    only by `install-systemd`, so other commands keep working when units use another prefix.
  - Left unset, and named by the command that needs them:
    - `ops.zabbix`: the `dk <env> zabbix` commands. The approach is taken from #159.
    - `ops.systemd_units`: `install-systemd` stops when the list it would install is empty.
    - `ops.default_db_container`: only used as the `install-systemd --dry-run` fallback.
  - `ops.pgbackrest.postgres_conf` / `pgbackrest_conf` default to
    `30-{name}-pgbackrest-archive.conf` / `50-{name}-managed.conf`.
  - `ops.pgbackrest.default_registry` defaults to the registry in `docker/images.yaml`.
  - Explicit values always win, so existing manifests behave exactly as before.
  - A missing `ops:` section, or a bare `ops:` with nothing under it, still means "not
    adopted". `ops: {}` means adopted with every default.
  - partisipa-import can now drop the placeholder values from its `ops:` block.
- **`stack.services`, `stack.images.registry_key` and `stack.healthcheck.service` are optional.**
  - They default to `django` / `caddy` / `db`, `image_registry`, and the web service.
  - `compose_project_default` and `images.components` are still required: they differ
    between projects.
- QUICKSTART §3 now has a settings table showing which `ops:` keys are required, their
  defaults and which commands use them (a start on #56).

## 1.6.2

### Added

- **Worktree-first development, including Claude Code's own worktrees.**
  - The `worktrees` agent rule now says to do every development task in a `dk worktree`
    rather than the main checkout. It loads in every session (`alwaysApply: true`), and tells
    agents to cut worktrees from `origin/<default branch>`, not the main checkout's `HEAD`.
  - With that rule selected, `setup-agents` adds `WorktreeCreate` and `WorktreeRemove` hooks
    to `.claude/settings.json`, recorded in `.claude/setup-agents.json`.
  - With the hooks, `claude --worktree`, EnterWorktree and `isolation: worktree` subagents get
    a dk worktree, made by the new `dk worktree claude-hook create|remove`, instead of a bare
    `.claude/worktrees/` checkout. A hook-made worktree is cut from the freshly fetched remote
    default branch, with no seed and no stack.
  - Hook removal stops the stack and keeps its volumes. It deletes the branch only when
    `git branch -d` allows it.
  - The `dk-stack` skill now triggers on starting a development task and points to the rule.
    See [docs/WORKTREES.md](docs/WORKTREES.md#claude-code-worktrees).

### Fixed

- **`dk worktree create` no longer cuts from a stale local branch** (#107). It fetches the base
  branch (`--base-branch`, defaulting to the main checkout's current branch) and cuts from its
  upstream (usually `origin/<branch>`), leaving the local branch alone. A branch that only
  exists on `origin` now works too. A local branch with unpushed commits, or one that was never
  pushed, is still cut from as-is. `--local-base` keeps the old behaviour. When the fetch
  fails, `create` uses the last-fetched `origin/<branch>`, or the local branch if there is
  none. It warns when the new worktree is behind `origin/<branch>`. The new worktree branch
  doesn't track its base, so a plain `git push` can't land on `main`.
- **`tests ci`, `tests guest` and `tests functional` run inside a worktree** (#167). Since
  1.5.0 they refused there, so a worktree couldn't run its own pre-PR gate. They now run
  against the worktree's compose project, code and origin, as `dk dev` does. The images they
  build carry the `catalpa.*` build labels, so the next `dk` command no longer sees a stale
  stack and recreates it (what broke the worktree's caddy in #77). Inside a worktree, an
  `--env` other than its base env is still refused, naming the env (#105).
- **`dk <env> host create` reads `digitalocean.image` from the env's `info.yaml`.** It was
  ignored there while `size` and `region` worked. An env whose `info.yaml` already has an
  `image:` line now provisions new droplets from it instead of the `tooling.yaml` image, so
  check `docker/envs/*/info.yaml` for stale values.
- **`dk worktree seed` runs the `ops.post_db_restore` hooks** (#140). The seed copies the main
  checkout's database but skipped the hooks, so values such as Wagtail `Site` hostnames still
  named the main checkout's stack, and pages in the worktree posted forms to it. The hooks now
  run after the database step, against the worktree's stack, with the same `envs` filter
  (matched against the base env). A hook failure fails the seed and prints a retry command.
  - New hook placeholders: `{site_origin}` and `{site_host}` (the env's primary origin, which
    in a worktree is the worktree's own) and `{worktree_slug}` (empty in the main checkout).
    `{env_name}` is still the base env in a worktree. A hook that uses a site placeholder when
    the env has no `SITE_ORIGIN` fails before anything runs. See
    [README_PGBACKREST.md](README_PGBACKREST.md#post-restore-hooks-opspost_db_restore--opspost_metabase_db_restore).
- **`--yes` works anywhere before `--` in dk's own commands.** Without a TTY, restores,
  `bkp_files push` and others say "Pass --yes", but dk only accepted it right after the env
  name or as the last word, so `dk <env> db restore --yes -- --type=immediate` failed. Now
  any `-y` / `--yes` before `--` counts. Everything after `--` goes to pgBackRest unchanged,
  so `db restore -- --type=immediate --yes` no longer counts as dk's `--yes`; put it before
  `--`. `compose`, `docker`, `manage` and `db pgdump`, which hand their arguments to another
  program, still take only a trailing `--yes`, so `dk dev manage somecommand -y …` keeps its
  `-y`. This follows POSIX guideline 10
  ([`--` ends the options](https://pubs.opengroup.org/onlinepubs/9799919799/basedefs/V1_chap12.html))
  and [clig.dev](https://clig.dev/)'s advice to make flags order-independent.
- **Restic can back up more than one file volume.** `ops.restic.data_volume` names exactly
  one volume, so files an app keeps in other named volumes were never backed up, while
  pgBackRest still backed up the database rows that point at them. swlt_ws2's public documents
  and private uploads are one example. `ops.restic.data_volumes` now takes a list; the first
  entry is the primary media volume, as `data_volume` was.
  - **Backup:** every listed volume goes into one snapshot, each mounted at `/backup/<key>`. A
    listed volume that is missing on the host is left out, and the run exits non-zero.
  - **Restore:** fills every volume from the snapshot. A volume the snapshot predates is left
    unchanged.
  - **systemd:** the timer's script reads the extra volumes from `RESTIC_FILES_EXTRA_VOLUMES`.
    Re-run `bkp_files install-systemd` after changing the list.
  - **Unchanged:** `data_volume` on its own works as before. See
    [README_RESTIC.md](README_RESTIC.md#more-than-one-file-volume). (#103)
- **`dk worktree seed` (and `create`) can seed more than one file volume.** Only the media
  volume was copied, so files in other named volumes were missing from the worktree while
  their database rows were copied.
  - **What's seeded:** every `ops.restic.data_volumes` entry, plus any listed under the new
    `worktree.seed_volumes`. Each gets its own outcome line.
  - **Unseeded volumes are named:** a volume the web service mounts but nothing seeds is now
    named in the output rather than passed over silently.
  - See [docs/WORKTREES.md](docs/WORKTREES.md#seeding-more-than-one-file-volume). (#103)
- **dk's containers work with SELinux enforcing (Fedora, RHEL).** When `docker info`
  reports SELinux, the local proxy and the one-off helpers that bind-mount host paths
  (media pull and push, SBOM and ORAS, restic with a DC backup CA) run with
  `--security-opt label=disable`, so they can read their mounts without dk relabelling host
  files. Nothing changes where SELinux is off, including macOS. An existing proxy created
  without the flag is recreated, keeping its CA. `DK_SELINUX_LABEL_DISABLE=1`/`0` overrides
  the detection. Project compose files still need `:z` on their own bind mounts; see
  [docs/PODMAN.md](docs/PODMAN.md) section 2.
  ([#128](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/128))

- **`dk` stops when the local proxy exits straight after starting.** `docker run -d` and
  `docker start` succeed even if the container dies a moment later, so dk used to carry on
  with no proxy. It now waits briefly, and if the proxy has exited it prints the exit code
  and the end of `docker logs`, with an SELinux hint when the engine has it on.
  ([#128](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/128))

## 1.6.1

### Added

- **Claude Code gets the same agent guardrails as Cursor.** It reads neither `.cursor/rules/`
  nor `.cursorignore`, so until now the secrets and remote-environment rules reached only
  Cursor. `setup-agents` now also writes each rule as `.claude/rules/<rule>.md`, converted
  from the same source (Cursor `globs` become Claude `paths`). It also adds a `Read(...)`
  deny rule for each `.cursorignore` pattern to `.claude/settings.json`: the project's own
  `.cursorignore` if it has taken it over, otherwise the bundled one. It merges into the
  project's file and records the entries it added in `.claude/setup-agents.json`, so
  `--remove` and later upgrades take out only those. The deny rules are not a full
  exclusion: Claude Code doesn't apply them to every shell command, and they can't carve out
  `.env.example`. [docs/AGENTS_AND_SECRETS.md](docs/AGENTS_AND_SECRETS.md) covers both.
  ([#126](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/126))

- **`uv run setup-agents` installs and updates the agent files.** It writes `.cursorignore`,
  the Cursor rules and the `dk-stack` skill from the installed tooling version, replacing the
  manual `cp` from a tooling checkout. Optional rules and skills are chosen under `agents:` in
  `tooling.yaml`. `--status` exits 1 when any file is missing or would change, so a
  tooling bump shows which agent files are out of date, as `setup-vscode --status` does for
  tasks. Installed files carry a managed line. A file without it is the project's own and is
  left alone unless `--force` is used, except that a hand-copied file identical to the bundled
  one is adopted. The bundled sources moved from `scripts/cursor-rules/`,
  `scripts/cursorignore.template` and `scripts/agent-skills/` to
  `src/catalpa_tooling/share/agents/`, so installing no longer needs a tooling checkout.
  ([#126](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/126))

- **A `dk-stack` agent skill for consumer repos.** `src/catalpa_tooling/share/agents/skills/dk-stack/SKILL.md`
  tells an agent how to bring up and reach the local `dk dev` stack, in the main checkout or
  a worktree: read names and origins from `dk context --json`, wait for the URL instead of `ps`, the
  worktree traps (`--base-branch` defaults to `HEAD`, seeding copies main's data, one
  hostname and no host-port remap), and not claiming a UI check without a browser. It
  collects what swlt_ws2's `run-app` skill had learned about the tooling, so projects copy
  it instead of rewriting it. `setup-agents` installs it by default.
  ([#126](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/126))
- **`dk context` reports a project's envs for agents, from the main checkout or a worktree.**
  For each env it gives every origin (role hosts and `DJANGO_EXTRA_ORIGINS` included), the
  compose project, and whether it's local or remote. It also gives the web service, and inside a
  worktree, the branch and what it was cut from. It reads config only, with no SOPS, ssh or
  docker, so it's safe to call first. `--status` adds the containers of each local env, and
  `--env NAME` narrows to one env. `--json` output is versioned (`"schema": 1`).
  `dk worktree context --json` stays, but only works inside a worktree and gives one origin;
  `dk dev --dry-run` prints only the first.
  ([#126](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/126))
- **`dk worktree create` records what a new worktree was cut from.** `.catalpa-worktree.yaml`
  now carries `base_ref` and `base_commit`. `--base-branch` defaults to `HEAD`, so before this
  a worktree cut from a stale checkout gave no sign of it.
  ([#126](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/126))

- **`dk` runs on rootless Podman on Linux.** [docs/PODMAN.md](docs/PODMAN.md) covers the
  setup (docker CLI pointed at the Podman socket, low ports) and the two things that stop a
  first run on Fedora: SELinux blocking unlabelled bind mounts, and the local proxy clashing
  with another proxy already on port 443.
  ([#55](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/55))

### Fixed

- **`dk worktree context --json` prints only JSON on stdout.** The `$ git rev-parse …` lines
  it echoed while gathering the payload went to stdout ahead of the JSON, so `| jq` and
  `json.loads` failed on it. They now go to stderr.
- **An env named like a top-level command no longer hijacks it.** An env such as `digoc`
  already got no `dk <env>` subparser, but `dk digoc droplets list` was still routed as an env
  command and refused as an unknown subcommand. `worktree` and `context` are now reserved too.
- **`dk <env> db restore` no longer drops the database when it is run without a TTY.**
  Without a terminal on stdin, the restore didn't use the configured dump. It read the
  archive from stdin instead. It also dropped the app database before checking that archive,
  so `dk dev db restore --dumps` from a script or CI job emptied the database and then
  failed with "stdin is not a pg_dump -Fc archive". The restore now always reads the file
  given by `--file` or the configured dump, whether or not a TTY is attached. It checks each
  archive it is about to restore before dropping anything: the app dump, and the Metabase
  dump when configured. A missing or non-`pg_dump -Fc` file is refused, and both databases
  are left as they were.
  ([#124](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/124))

- **`dk <env> manage` can run as the image's app user instead of root.** It used
  `docker compose exec` with no `--user`. Images that drop privileges in the entrypoint
  (no `USER` line; `runuser`/`gosu`) never go through that entrypoint on `exec`, so every
  manage command ran as root. Files it wrote to mounted volumes were then root-owned, and the
  app hit `PermissionError` on them later. Pre-creating upload directories can't cover dated
  or per-instance `upload_to` paths. The new optional `stack.manage_user` in `tooling.yaml`
  is passed as `--user` to `dk <env> manage` and to the post-restore `manage_commands`
  hooks. `dk <env> manage --user USER …` overrides it for one call. Smoke-test
  `compose run` is unchanged, because it goes through the entrypoint already.
  ([#86](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/86))

- **Provisioned hosts now rotate container logs.** The droplet bootstrap wrote no
  `/etc/docker/daemon.json`, so every host ran Docker's default `json-file` driver with no
  size cap. Logs from long-lived containers (db, redis, caddy, backup), which are rarely
  recreated, grew until the disk filled. The bootstrap now sets the `local` driver with
  `max-size: 20m`, `max-file: 5` (about 100 MB per container) before Docker first starts.
  For hosts provisioned earlier, `dk <env> host logging` checks the daemon and names each
  container that still logs without a cap. `--apply` merges the setting into `daemon.json`,
  validates the file and restarts docker, and `--target backup` covers
  `dc_backup_docker_host`. `dk <env> host --check-remote` reports the same thing as a
  warning. Runbook: TROUBLESHOOTING.md § Container log rotation.
  ([#109](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/109))

## 1.6.0

### Fixed

- **A mistyped `dk <env>` subcommand no longer starts the stack.** Any first token that was
  not a known dk subcommand fell through to implicit compose passthrough, and an empty
  passthrough defaults to `up -d` — so typing a command that does not exist brought the
  stack up or recreated it. `dk dev context` was the reported case: `context` is a
  `dk worktree` subcommand, and aiming it at an environment started that environment.
  Passthrough is now limited to actual compose verbs, and anything else is refused with a
  message naming both vocabularies — the dk subcommands *and* the compose verbs — because
  argparse alone would have listed only its own choices, leaving out `up` and `logs` and
  implying they were invalid too.
  ([#85](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/85))

- **`dk push` no longer ships images without checking their architecture.** The build is a
  plain `docker compose build` and took the platform entirely from the consumer's `platform:`
  keys, with nothing afterwards verifying what came out. That assumption does not hold on
  every engine: against Podman's Docker-compat API compose silently drops the platform and
  builds native, so `dk push` from such a host built arm64 images, tagged them, pushed them
  and attached SBOMs without a word — and the failure surfaced later on an amd64 server as
  containers that would not start. Built stack images are now inspected between build and
  tag. An image that does not match its service's declared `platform:` fails the push, naming
  the image, what was asked for and what was built; `dk push` runs unattended in CI, where a
  warning would scroll past. A service that declares no platform warns instead, naming the
  architecture being pushed, since the local host's architecture is not a safe default for a
  deploy artifact.
  ([#114](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/114))

- **`dk --worktree <slug>` no longer crashes when run from inside another worktree.**
  `dk_cli` used `Path` to build the label it prints when the target worktree is not relative
  to the current repo root — the case that arises precisely when the cwd is itself a worktree —
  but never imported it, so the fallback raised `NameError` instead of printing a path. Any
  `dk --worktree` / `-W` command issued from one worktree against another hit it.
  ([#104](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/104))

- **`dk worktree remove --dry-run` no longer says it removed a worktree it did not touch.**
  The confirmation line ran unconditionally after the `git worktree remove`, so a preview
  ended with `Removed worktree '<slug>' (…)` while `git worktree list` still showed it. That
  output is read to decide whether to run the real `--wipe`, which makes a false claim of
  removal the one thing it must not make. A dry run now says `Would remove worktree …`.
  ([#108](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/108))

- **A second compose service building a stack image no longer leaves the stack permanently
  stale.** The `catalpa.*` build labels were stamped onto `stack_build_services` — the three
  roles `db` / `web` / `proxy` — which assumes one building service per stack image. A project
  that points a second service at the app image, a one-shot `migrate` being the common case,
  breaks that assumption without doing anything exotic: compose builds the tag once per service
  in a single `up --build` and the last build owns it, so when the unlabelled definition won,
  the image came out with no `catalpa.*` labels at all. `stale_stack` then reported
  `image carries no catalpa.* build labels (built outside dk)` about an image dk had built
  moments earlier, on **every** run, and rebuilt the stack every time with no way to converge.
  Worse than the wasted pass: the check could never answer "current" for such a project, so a
  real staleness event had nowhere to show up. The label override's targets are now derived
  from the resolved compose config — every service whose `image:` is a stack image and which
  carries a `build:` — rather than from the three role names. Projects need no compose change.
  Where the config cannot be resolved the targets fall back to the three roles, so the previous
  behaviour is the floor.
  ([#99](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/99))

- **`dk <env> up` no longer builds the stack images twice.** Every `up` on an unpinned env ran
  `_ensure_local_stack_images_built` — a full `docker compose build` of db / web / proxy —
  before going on to the `up`, which compose then runs with its own injected `--build`. The
  first of those is redundant whichever way the stale-stack hook answered a moment earlier:
  either the images already matched the checkout, or the hook rebuilt them with that very same
  call. It is now skipped in that case, which halves the build passes on the inner-loop
  command and leaves a genuine rebuild something you can actually see in the output.
  Compose's own `--build` on the `up` still runs, so a Dockerfile edited at an unchanged
  commit is still rebuilt — the labels carry the *committed* SHA and would not have noticed.
  The skip additionally requires the db image to be present locally, which the label check
  does not establish: it is satisfied by a matching running *container* without ever looking
  for the image, and `materialize_configs` runs one-off containers from that image before the
  `up` could build it. Pinned pre-pulled envs, `DK_SKIP_STALE_STACK=1`, a dry run, and a
  failed `git rev-parse` all keep building exactly as before.
  ([#75](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/75))

- **pgBackRest one-off `docker run` helpers no longer assume the consumer pins
  `linux/amd64`.** `_compose_db_platform_args` returned a hardcoded `--platform
  linux/amd64` — its docstring said it matched the `db` service's platform, but a constant
  cannot match anything. A project whose dev stack does not pin amd64 builds a correct
  native image and then fails on its own image with
  `docker: Error response from daemon: manifest unknown`, because `dk` asks for a platform
  that image does not provide and the fallback pull finds no such manifest. The helpers now
  take the platform from the image they are about to run (`docker image inspect`, cached per
  image and engine, since one tag can differ between a local daemon and a remote `ssh://`
  one). A project that still pins amd64 gets byte-identical commands, and the previous
  constant remains the fallback whenever the image cannot be inspected.
  ([#111](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/111))

### Added

- **`dk` says when more than one compose service builds the same stack image.** Labels were one
  casualty of the last-build-wins behaviour above; they are not the only one. Nothing in a
  compose file merges two service definitions of one tag, so whatever the losing definition
  carried is dropped silently — including `platform:`, which tooling does not own and cannot
  fix. That is how
  [swlt_ws2#886](https://github.com/catalpainternational/swlt_ws2/issues/886) happened: only
  one of two builders was pinned to `linux/amd64`, the unpinned build won on an Apple Silicon
  host, and the service then refused to start against its own pin with "does not provide the
  specified platform". `dk` now prints a one-line note naming the image and the services that
  build it, once per command, so the situation is visible at the point of confusion rather than
  after a debugging session.
  ([#99](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/99))

## 1.5.0

### Fixed

- **`dk <env>` no longer sends the stack and the local proxy to different container
  engines.** The stack is pinned per environment via `DOCKER_HOST` in `env_add`, but the
  local-proxy helpers built their own `docker` argv and inherited the ambient environment
  instead. With a `DOCKER_HOST` exported to a second local engine — Podman, or OrbStack
  alongside Docker Desktop — one `dk dev up` put the stack on the local daemon, failed to
  find `catalpa-local-proxy` on the *other* engine, and tried to create a second proxy
  against host ports the first one already held
  (`listen tcp 127.0.0.1:2019: bind: address already in use`), stranding a `Created`
  container. The proxy now follows the engine the stack is using. Standalone `dk proxy`
  has no environment context and still uses the ambient engine, guarded as before; remote
  `ssh://` endpoints were already refused by `require_local_docker_endpoint`.
  ([#96](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/96))

- **`dk <env> build <service>` and `dk <env> compose build …` no longer crash in
  `merge_extra_compose_files`.** The helper returned `None` for an empty result but could not
  accept `None` as an argument, so any compose run that may build — where the caller merges the
  label override into its own already-merged list — died with
  `TypeError: 'NoneType' object is not iterable` before reaching docker. It now skips empty
  groups, which makes it safe to call on its own output.
  ([#76](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/76),
  [#83](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/83))

- **`tests ci` says what is wrong when host `node_modules` is missing.** On the host fallback
  path — taken by any project whose compose has no `node` service, including every
  multi-`paths.frontend` project — the frontend build ran the package script without checking
  that dependencies were installed, so a fresh checkout failed with a missing-binary error
  (`vue-tsc: command not found`) that pointed at the wrong thing. It now fails with
  ``smoke: <dir>/node_modules missing — run `<pm> install --frozen-lockfile` in <dir>``.
  Nothing is installed automatically.
  ([#80](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/80))

- **`dk worktree seed` copies the media the stack actually serves.** It copied one host
  directory to another (`<repo>/media` → `<worktree>/media`). A Docker project serves media from
  a named volume, so the copy never reached the new stack: every photograph on a freshly seeded
  worktree rendered as alt text. Seeding now resolves both sides' **media storage** — the named
  volume (honouring compose `name:` and `ops.restic.data_volume`) or the host bind — and copies
  between them with the same rsync/tar machinery `dk transfer` uses. The destination volume is
  pre-created with Compose labels first, so a later `compose up` does not warn about a volume it
  did not create. The copy replaces whatever the destination held, and takes the whole storage,
  Wagtail originals and renditions together, from the same source stack as the database dump, so
  image rows and the files they point at stay consistent.
  ([#88](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/88))

- **Seed steps report what they actually did.** `worktree seed: media copy done.` printed even
  when the copy had been skipped a line earlier, and the run always ended `worktree seed:
  complete.` Each step now records its outcome and the final line summarises them — e.g.
  `worktree seed: complete (db: restored; media: skipped, source volume swlt_dev_django_media is
  empty or missing)`. A source with no media is legitimate, so that case stays exit 0.
  `--dry-run` prints both resolved storages.

- **`seeded` in `dk worktree context` is volume-aware.** It looked only at the host media tree,
  so it reported `false` for every volume-based project however well seeded. It now reads the
  worktree's resolved media storage.

### Changed

- **`tests ci` / `tests guest` / `tests functional` refuse to run inside a worktree.** None of
  them applied the worktree overlay, so an `up` from a worktree recreated that worktree's
  containers from the base env's compose config and tried to publish host port 80 — which the
  shared `catalpa-local-proxy` holds. The worktree's caddy was left `created`, and every later
  `dk --worktree <slug> …` failed with an unrelated-looking error. They now print what is wrong
  and exit 2. Honouring the overlay properly is still open as an enhancement.
  ([#77](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/77))

### Removed

- **`dk <env> db pgrestore` / `bkp_db pgrestore`.** `db restore` covers the same ground:
  `--dumps` restores the configured dumps (`paths.fetch_db_dump`, plus Metabase when configured)
  without consulting pgBackRest or auto-fetching, and the new `--file PATH` restores the app
  database from one custom-format archive. Both start `db` if needed, drop and recreate the app
  database first, honour `native.reset_db.postgis` / `restore_as_super` / `pg_restore_args`, and
  run the `ops.post_db_restore` hooks. Replace `db pgrestore --file X` with `db restore --file X`,
  and bare `db pgrestore` with `db restore --dumps`.
  ([#42](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/42))

### Added

- **`dk <env> db restore --file PATH`** restores the app database from a single `pg_dump -Fc`
  archive. It implies `--dumps`, skips the Metabase leg (one archive names one database), and
  works with `--dry-run`.

## 1.4.3

### Fixed

- **`dk dev up` builds the images it is about to run.** Before starting a local stack, and when
  rebuilding a stale one, tooling built the production compose file (`paths.deploy.default_compose`)
  even when the env runs a different one (`info.yaml` `compose_file`, usually `compose.dev.yaml`).
  Projects whose dev file builds different targets paid for a full production build on every new
  commit, and the stale check, which reads the env's file, could keep finding the dev images stale.
  The pre-`up` build now uses the env's compose file; `dk build` and `dk push` still build the
  production one.

- **A stale stack comes back behind the local proxy.** When a command such as `dk dev db restore`
  found the running stack out of date, it rebuilt and recreated the containers without the local
  proxy override, so `caddy` tried to publish ports 80/443 that `dk proxy` already holds and the
  stack stayed half-down. The recreate also ran `up --build` without the label override, which
  could retag the fresh images unlabelled and make the next command rebuild again. It now recreates
  with the proxy override and without a second build.

## 1.4.2

### Fixed

- **`dk clean-images` nested GHCR package names.** Registries like
  `ghcr.io/org/swlt_ws2` publish packages as `swlt_ws2/swlt-django`. Cleanup now
  qualifies component names with that namespace so the Packages API no longer
  404s on nested registries (flat `ghcr.io/org` registries are unchanged).

## 1.4.1

### Added

- **Stale local stack detection and auto-rebuild.** For **unpinned** managed envs
  (`use_prepulled_registry` false — typically `dev` / `full`), `dk <env> …` now refuses to keep
  using containers or images built from another branch or an older HEAD. On a mismatch it rebuilds
  and, when the stack was already running, recreates; then it runs the command you asked for.
  Pinned remote envs (`image_tag` set → pre-pulled) are untouched.

  `COMPOSE_PROJECT_NAME` is fixed per env while `STACK_IMAGE_TAG` falls through to the git branch
  name, so after a `git checkout` commands like `dk dev manage` or `dk full db restore` would
  happily talk to the previous branch's stack — or, if that branch's tag was never built, fail deep
  inside a restore with `manifest unknown`.

  The image is the source of truth. Builds are stamped with `catalpa.git_sha` and
  `catalpa.stack_image_tag`, and the check compares those labels against local git. No fingerprint
  files, no persisted state.

  **No changes are needed in your project's compose files.** Tooling generates a label-only compose
  override and passes it as an extra `-f` at build time, so upgrading tooling is the entire
  rollout. A project that declares its own `build.labels` keeps them — compose merges rather than
  replaces.

  The check is an **opt-out**, wired once in `handle_env_command` right after the deploy context
  loads, so it covers `db restore`, `files restore`, `manage` and everything else without
  enumerating subcommands. It skips pre-pulled envs, metadata and host-only commands
  (`docker`, `zabbix`, `storage`, …), and teardown or read-only compose verbs
  (`down`, `wipe`, `ps`, `logs`, `config`).

  ```console
  $ dk dev manage shell
  Stale local stack — db: image was built for tag 'other-branch', checkout resolves to 'my-branch'
  Rebuilding stack images to match the checkout …
  ```

  Escape hatch: `DK_SKIP_STALE_STACK=1`.

  Cost: on the happy path a few `docker` inspects, sub-second locally. The first command after
  upgrading pays one rebuild, because existing images carry no labels. Changing `catalpa.git_sha`
  every commit does **not** bust the BuildKit layer cache — the labels are image-config metadata,
  not `RUN` layers — so a rebuild after a small commit is typically seconds.

  Two deliberate departures from the design in #61:

  - **`--dry-run` reports staleness but does not rebuild.** The build guards this replaces did
    build under `--dry-run`; a central hook that could burn fifteen minutes on a dry run is a
    different proposition.
  - **No running containers and no local image for the expected tag counts as _stale_**, not as
    clean. "Nothing to compare against" means build. The original rule is exactly what would let
    `dk dev db restore` proceed to `manifest unknown` with the stack down.

  Caveats: uncommitted files do not move HEAD, so a dirty worktree alone triggers no rebuild —
  `dev` bind-mounts still pick up code, but `full` needs an explicit rebuild for uncommitted baked
  changes. The dev-only `node` service is not covered yet (#67).

### Changed

- **`dk worktree remove` now stops the worktree's stack** before retiring the checkout. It used to
  remove the git worktree and leave the containers running under a `COMPOSE_PROJECT_NAME` that
  nothing could look up any more — `dk worktree context` needs the checkout to tell you the
  project name, so the stack became effectively anonymous the moment it was orphaned.

  This is the half of [#64] that `--wipe` did not cover. That fix made `--wipe` finish the job;
  the *default* path still leaked, and it is the path people take when they want to keep the
  data.

  **Volumes are still kept without `--wipe`** — the user did not ask for the database to go. But
  the command now says what survived and how to reclaim it, rather than leaving it to be found by
  `docker volume ls` months later:

  ```console
  $ dk worktree remove ds_180 -y
  Removed worktree 'ds_180' (/repo/.worktrees/ds_180)
  Its volumes are kept (use --wipe to remove them). To reclaim later:
    docker volume rm $(docker volume ls -q --filter label=com.docker.compose.project=app_dev_ds_180)
  ```

  A failed teardown keeps the checkout, so the command can simply be re-run — the same rule
  `--wipe` already followed. If the Docker daemon is not running and you want the checkout gone
  regardless, **`--keep-stack`** restores the old behaviour.

### Fixed

- **`dk worktree up` ran the *main* checkout's code in the worktree's stack** ([#62]). The stack
  got the worktree's `COMPOSE_PROJECT_NAME`, its own volumes and its own hostname — and the main
  checkout's source bind-mounted in. Every identity signal said "worktree"; only the mounts
  disagreed, so the failure presented as "the change I just made doesn't show up", which people
  reasonably misattribute to caching, migrations or their own code.

  The cwd decided it. `_resolve_compose_file_from_info` returned a repo-relative path and
  `_compose` never chdirs, so `-f compose.dev.yaml` resolved against the *process* cwd. Run from
  the main checkout — the documented workflow, and what `dk worktree create` prints — that is the
  main compose file, whose relative binds then point at the main tree. The module was already
  internally inconsistent about this: `status` and `wipe` built an absolute path, `up` / `down` /
  `restart` / `logs` did not.

  Compose file paths are now absolute at the point of resolution, so every caller is cwd-
  independent and the same command produces the same stack from anywhere. Worktree containers
  created before this fix keep their wrong mounts until recreated; `dk worktree up` after
  upgrading does that, since the changed bind source makes Compose recreate them.

- **`dk worktree … --dry-run` reported the main env's identity** ([#62]). The early exit that
  skips the SOPS decrypt also skipped the worktree overlay, so the output named the main env's
  origin and omitted the `worktree overlay:` line entirely — nothing hinted a step had been
  missed. `--dry-run` is the natural "which stack am I pointed at?" check, so this actively
  obstructed diagnosing the mount bug above.

- **`dk worktree up --dry-run` wrote `AGENTS.local.md`** ([#62]). A dry run now leaves the tree
  alone; the refreshed content differs whenever the overlay or media path has moved.

- **`dk worktree remove --wipe` now removes the worktree's `external:` volumes** ([#64]). Compose
  never deletes a volume declared `external: true` — it does not own what it did not create — so
  `down -v` left every one of them behind, including the seeded `postgres_data`. The command
  reported success and the git worktree really was gone, so the orphans were only found by going
  looking. `dk dev wipe` already closed this gap for PGDATA and media; the worktree path never
  called it.

  The worktree path removes **all five** external volumes (`postgres_data`, `django_media`,
  `caddy_data`, `postgres_conf`, `pgbackrest_conf`), not just the two `dev wipe` removes: the
  `COMPOSE_PROJECT_NAME` is being retired, so nothing will ever mount the conf volumes again.
  `dk dev wipe` is unchanged — that env stays reusable and `db configure` rewrites its conf
  volumes on the next `up`.

  Every volume is attempted even if one cannot be removed (a container still using it, say), so
  the report covers all five rather than stopping at the first problem. If any fail, the checkout
  is kept and the command exits non-zero — stranding volumes behind a removed worktree is the
  silent-orphan failure this fixes. Re-run once the volume is free; those already removed are
  skipped.

  Built images tagged with the worktree's project name are still left behind; removing those is
  a separate decision.

- **`dk proxy up` recovers from a stale `catalpa-local-proxy`** ([#58]). The container is
  machine-wide but it bind-mounts the bundled `Caddyfile` from whichever project venv created it.
  Rebuilding that venv, moving the project or a Python minor bump (3.12 → 3.14) deletes the path,
  and `docker start` then failed with an opaque rootfs error — from an unrelated project, since
  the proxy is shared. `proxy up` now checks the bind source first and recreates the container
  when it has vanished. The local dev CA is persisted on the host and is kept, so nothing needs
  re-trusting. If removing the stale container fails, `proxy up` reports why and stops rather
  than continuing into a "container name already in use" collision that hides the real cause.

- **`dk proxy` now refuses to operate against a remote Docker engine.** The local dev proxy
  publishes ports 80/443 on *your* machine, bind-mounts its Caddyfile from *your* filesystem, and
  issues certificates for *your* browsers — none of which holds for a remote engine, so every
  operation there was either meaningless or destructive to whatever was running on it. With
  `DOCKER_HOST` exported, the staleness check above compared the mount path against the local
  filesystem while the container lived elsewhere, so a healthy shared proxy got force-recreated
  pointing at a path the engine did not have.

  The endpoint comes from `docker context inspect`, which resolves the full precedence chain
  (`DOCKER_HOST`, then `DOCKER_CONTEXT`, then the active context) rather than reading one
  variable. It is a local config lookup, so there is no latency and nothing hangs when the remote
  is unreachable. `unix://`, `npipe://`, a bare socket path, and `tcp://` to
  localhost/127.0.0.1/::1 count as local; `ssh://`, other `tcp://` hosts and unknown schemes do
  not.

  The guard sits on `ensure_proxy_running` / `stop_proxy` as well as the CLI, so the paths that
  drive the proxy indirectly — `dk <env> up` and `dk worktree up` — are covered too. Read-only
  subcommands refuse as well: `dk proxy status` against a remote engine reports on a container
  that is not the proxy this machine uses, which is worse than no answer.

  A mount pointing at a *different but still live* install is left alone: it is the same bundled
  asset, and recreating would make the shared proxy bounce between projects.

- **A missing stack image no longer reports itself as missing pgBackRest config.** The probe that
  checks the `pgbackrest_conf` volume for the managed drop-in runs a throwaway container from the
  `db` image and read any non-zero exit as "the file is not there". `docker run` exits 125 when the
  CLI or daemon fails *before* the container starts — image not found, daemon unreachable, dead SSH
  transport — which is indistinguishable from the inner `sh -c` exiting 1 for a genuinely absent
  file. So an env whose `STACK_IMAGE_TAG` resolved to a branch that was never built produced:

  ```
  pgBackRest restore: managed config is missing on the deploy host
  ('<project>_pgbackrest_conf' has no 50-managed.conf with pg1-path).
  ```

  — and then offered to rewrite a `50-managed.conf` that was present and correct the whole time.
  Exit 125 now raises `PgbackrestProbeUnavailable`, naming the unresolvable image, and
  `db restore` / `db configure --stanza-create` abort instead of falling through to the rewrite
  offer. The nastier variant this also closes: an image present but built from the wrong branch,
  where the probe answers about the wrong container and good config is silently overwritten.

  The probe also ran with `print_cmd=False`, so the first failing `docker run` was invisible and
  the failure appeared to start at the write step. It is echoed now.

- **`dk <env> db restore` builds the stack images first**, as `db init` and `db configure` already
  did. The restore path reaches `materialize_configs` through
  `ensure_pgbackrest_conf_before_restore` and runs volume operations from the `db` image, so on an
  env with no pinned `image_tag` — where `STACK_IMAGE_TAG` falls back to the git branch name — it
  died on `manifest unknown` partway through. Answering **y** to *"Run `db configure` now?"* from
  inside `db restore` did the same work as `dk <env> db configure` but without the build, so one
  succeeded and the other did not.

- **A failure to clear stale `*.conf` drop-ins is no longer silent.** `_docker_run_rm_other_confs`
  ignored its exit code, so a genuine failure left pgBackRest merging duplicate keys from a
  leftover file — a config nobody wrote, with no error anywhere.

[#58]: https://github.com/catalpainternational/catalpa-workspace-tooling/issues/58
[#62]: https://github.com/catalpainternational/catalpa-workspace-tooling/issues/62
[#64]: https://github.com/catalpainternational/catalpa-workspace-tooling/issues/64

## 1.4.0

### Added

- **`paths.frontend` accepts a list**, so a project with more than one SPA can gate all of them.
  `tests ci` now runs type-check + production build once per declared directory, each labelled
  with its path in the gate log, instead of building only the first. A project that shipped a
  second frontend previously had to bolt an extra type-check/build step onto its own CI, which
  meant that frontend had no build evidence in any local gate run — and so no measured bundle
  size to compare against.

  ```yaml
  paths:
    frontend:
      - frontend_public     # primary
      - frontend_portal
  ```

  A plain string keeps working and behaves exactly as before — same commands, same log wording.
  Mirrors `paths.scripts`, which has taken a string or a list since 1.2.0.

### Internal

- `PathsConfig.frontend` is now `tuple[str, ...]` rather than `str`, with `PathsConfig.frontend_primary`
  for the string. `ProjectConfig.frontend_dir` is unchanged in name, type and meaning (it returns the
  primary); `ProjectConfig.frontend_dirs` is new. Code constructing `PathsConfig` directly — test
  helpers and fakes, mostly — must pass a tuple. Anything reading `config.paths.frontend` as a string
  needs `frontend_primary`; note that iterating a bare string silently yields characters rather than
  failing, which is what `is_bero_stack` did in review.
- **Generic Django multi-origin support** — tooling now preserves Bero's
  `BERO_EXTRA_ALLOWED_HOSTS` / `BERO_EXTRA_ORIGINS` contract while also injecting and
  merging `DJANGO_EXTRA_ORIGINS`. It derives `CADDY_DJANGO_SITE_HOSTS` and local-proxy
  routes from `DJANGO_ORIGIN` plus those extra origins.
- Docs: first-deploy footguns — image `pgbackrest.conf` must not set `pg1-path` (`[031]`),
  do not pgBackRest-restore Debian/package clusters (use `db pgrestore` / `restore --dumps`),
  do not `files restore` Ansible/host-path restic snapshots (use `dk fetch media` + `files push`).
  [QUICKSTART.md](QUICKSTART.md), [TROUBLESHOOTING.md](TROUBLESHOOTING.md),
  [README_PGBACKREST.md](README_PGBACKREST.md), [README_RESTIC.md](README_RESTIC.md).

## 1.3.3

### Added

- **Partial adoption: `stack:`, `ops:`, and `paths.deploy` are now optional in `tooling.yaml`.**
  A project can adopt the engine-agnostic commands — `dk cut-release`, `dk next-branch`,
  `tests compliance`, `scripts`, `setup-shell`, `setup-vscode` — with a manifest declaring only
  `project:` and `paths:`, instead of inventing compose services, pgbackrest/zabbix config, and
  systemd unit names it never uses. Deploy-side commands now fail at the point of use with an
  error naming the missing section and the commands that need it, rather than failing at
  manifest load. `config.has_stack` / `has_ops` / `has_deploy_paths` report presence.
  See `tests/fixtures/minimal_native_project/tooling.yaml`.

- **`native.test` manifest section** — `native.test.group` (default `test`) selects the uv
  dependency group for `tests backend` / `tests workspace`, and `native.test.frontend_script`
  (default `test`) selects the package.json script for `tests frontend`.

### Fixed

- `tests frontend` ran `npm run test` unconditionally, ignoring `native.frontend.package_manager`
  and lockfile auto-detection. It now uses the resolved package manager, so pnpm and yarn
  projects no longer need npm installed. Projects with no package-manager signal are unaffected.

### Changed

- `run_cli` now reports `ProjectConfigError` as a single stderr line and exit 1, instead of an
  unhandled traceback. Applies to every console entrypoint (`dk`, `native`, `tests`, `scripts`).
- A manifest without `paths.deploy` declares no environments: `list_dk_env_names` returns empty
  and `dk` still routes its non-deploy subcommands.

### Internal

- `ProjectConfig.stack` / `.ops` and `PathsConfig.deploy` are now raising properties over the
  optional fields `stack_optional` / `ops_optional` / `deploy_optional`. Call sites are
  unchanged; only direct constructor calls need the new field names.

## 1.3.2

### Changed

- **Breaking: `dk cut-release` CLI reshape** ([#50](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/50)) — explicit verbs instead of HEAD-inferred modes:
  - `dk cut-release final` — tag + merge to `main` (no next-branch bundling)
  - `dk cut-release beta [W] [--tag TAG]` — beta on a named branch; `--tag` required when not on `dev-*`
  - `dk next-branch <major|minor|hotfix|dev-*>` — open the next line (absorbs old Mode B / Mode A next-branch half)
  - Shared: `--execute`, `-y`, `-C PATH` (replaces `--submodule`), `--allow-dirty`; `--set-default` only on `next-branch`
  - Removed: `--bump`, `--beta`, `--beta-w`, `--next-branch`, `--image-env`, `--allow-prod-beta`, `--pin-submodule`, `--tag` on final
  - See [docs/CUT_RELEASE.md](docs/CUT_RELEASE.md).

## 1.3.1

### Changed

- **`tests ci`** — lean stack is **db only** (no web container / primary migrate oneshot). Empty-DB migrate, `manage check`, and `makemigrations --check` use `docker compose run --rm --no-deps <web>`. Consumers must use **`DJANGO_DB`** for the database name (not `DJANGO_DB_NAME`).

## 1.3.0

### Changed

- **`tests ci`** — CI gate no longer runs guest Playwright or waits for HTTP / local_proxy. It brings up a **lean** stack (`db` + web only), builds only `db` / web / `node` images, then runs empty-DB migrate, `makemigrations --check`, and frontend type-check/build.

### Added

- **`tests guest`** — former CI Playwright tail: full stack + local_proxy (unless `--no-up`), HTTP wait, guest pytest under `{paths.frontend}/smoke/`.

## 1.2.0

### Fixed

- **Worktree local proxy routes** — `dk --worktree <slug> dev up` now registers remapped hostnames (`{project}-dev-{slug}.localdev…`) against the worktree Caddy upstream. Previously raw `info.yaml` hostnames were paired with the remapped compose project, overwriting main checkout routes. Compose proxy overrides are keyed by compose project name so main and worktree stacks no longer share one override file.

### Added

- **`dk worktree`** — isolated git worktrees under `.worktrees/<slug>/` with `.catalpa-worktree.yaml` overlay (remaps compose project + localdev domains for `dk dev`). Lifecycle: `create` (seeds DB/media by default; `--up` for proxy + stack), `up`/`down`/`restart`/`logs`/`status`, `context [--json]`, `list`/`info`, `seed`, `remove [--wipe]`. Global **`--worktree`/`-W`**. Writes gitignored **`AGENTS.local.md`** per worktree. Submodules: shallow + local `--reference` by default. See [docs/WORKTREES.md](docs/WORKTREES.md).

## 1.1.0

### Added

- **`redirect_origins` in `info.yaml`** — declare redirect-only hosts (e.g. `www.`, alternate TLDs). Tooling injects space-separated `CADDY_REDIRECT_SITE_ADDRESSES` for stack Caddy, and includes those hostnames in `dk <env> host` DNS verify/sync. Redirect hosts are **not** added to `DOMAIN`, `BERO_EXTRA_ALLOWED_HOSTS`, or `CADDY_SITE_ADDRESS`. Stack Caddy must consume the env var (bero redirect site block lands separately).

## 1.0.0

### Added

- **`dk cut-release`** — dry-run-first helper to cut `vX.Y[.Z]` from `dev-X.Y[.Z]`, open the next `dev-*` line (`--bump major|minor|hotfix`), or push staging `vX.Y.Z.beta.W` tags (`--beta`). Supports `--submodule`, `--pin-submodule`, `--image-env`, and `--allow-dirty`. See [docs/CUT_RELEASE.md](docs/CUT_RELEASE.md).
- **`dk transfer` media** — default to incremental `rsync --delete` (direct host↔host when both endpoints are reachable; otherwise stage then push). `--media-method tar` keeps the previous wipe-and-full-archive path; rsync failures fall back to tar once.
- **Media storage resolution** — prefer merged `docker compose config` (follows `include:`, expands `${VAR}`) and match `ops.restic.data_volume`, `DJANGO_MEDIA_ROOT`, or `/media` / `/django_media`. Fixes bind mounts like bero `dev` (`../../media:/django_media`) that the old `/media`-only YAML parse missed.

## 0.9.10

### Added

- **`compliance.allowed_packages`** — case-insensitive package-name allowlist; matching deps skip forbidden/warn SPDX tiers (for first-party proprietary packages).

### Fixed

- **`compliance.license_files: []`** — empty list no longer falls back to `{frontend}/LICENSE`; only omitting the key applies that default.
- **`dk transfer` destination `compose up -d`** — apply the same local-proxy compose override (`ports: !reset []` + shared network) as `dk <env> up`, so local full/dev stacks no longer try to bind host :80/:443 while `catalpa-local-proxy` is running.

## 0.9.9

### Fixed

- **`dk push` image SBOM attach** — host `oras attach` now uses a relative SBOM filename with `cwd` set to the temp directory (ORAS rejects absolute paths). Failure and missing app-bom messages hint at `uv run dk push --no-sbom`.

## 0.9.8

### Fixed

- **`dk transfer` / `pull_media` / `push_media`** — resolve media from the env compose file: host binds (e.g. `./media:/media` on `compose.dev.yml`) are read/written directly instead of an unused `{project}_django_media` named volume. Preflight skips creating that phantom volume for bind sides and refuses an empty bind source. Remote `DOCKER_HOST` + bind media errors clearly.

## 0.9.7

### Fixed

- **`setup-vscode` open-browser tasks** — `Dev:`/`Full: Open site in browser` (and start-stack site hints) now use `primary_site_origin_from_info` / `parse_site_origins_from_info`, so list-valued `site_origin` in `info.yaml` no longer breaks `open` / `xdg-open`.

## 0.9.6

### Added

- **`dk <env> zabbix --target backup`** — install/manage Agent 2 on `dc_backup_docker_host` with UserParameters `garage.status` and `dc-backup.offsite.timer` (hostname via `--hostname` or `zbx_hostname_backup`).
- **`dk <env> files` / restic** — pass restic `--cacert` when `DC_BACKUP_CA_FILE` is set (Go TLS ignores `AWS_CA_BUNDLE` alone), so Garage private-CA endpoints work for `files init` / backup.
- **`dk <env> dc-backup provision`** — installs host `garage-s3` / `garage-admin` (+ `garage-s3.env`) on `dc_backup_docker_host` (S3 WRITE keys; optional `GARAGE_ADMIN_TOKEN`). Also look up Garage keys by name before `key create` (friendly names are not unique); grant `bucket allow` by Key ID; clear error when duplicates exist.
- **`dk <env> host` for datacenter hosts** — when no DO droplet matches but `docker_host` is set, print manual host status (including `dc_backup_docker_host`) instead of suggesting `host create`. Optional `--check-remote` probes SSH reachability and `timedatectl` (timezone / NTP). Prefer `digitalocean.disabled: true` for permanent non-DO envs. See README non-DO section.
- **Closed-DC Garage (`dc-backup`)** — `dk <env> dc-backup tls|bootstrap|install|status|provision|offsite`: private CA TLS (`dc-backup-tls.yaml`, inferred `DC_BACKUP_CA_FILE`), Garage rpc/admin secrets (`dc-backup.yaml`), Garage+Caddy compose/mounts on `dc_backup_docker_host`, `provision` for bucket/key + WRITE credentials, and **`offsite`** for daily 05:00 (host local time) `rclone copy` of the Garage bucket to external S3 (`offsite_s3_*`). Shared `DOCKER_ADD_HOST` + CA mount for Compose `db`, pgBackRest (`repo1-storage-ca-file`), and restic (`AWS_CA_BUNDLE`). See [README_DC_BACKUP.md](README_DC_BACKUP.md).
- **pgBackRest S3** — optional `pgbr_s3_{write,read}_uri_style` → `repo1-s3-uri-style` and `pgbr_s3_{write,read}_verify_tls` → `repo1-storage-verify-tls` for Garage / MinIO / private-CA endpoints (path-style URLs; TLS verify with mounted CA).
- **`dk push` image SBOMs** — after each stack image push, Syft generates a CycloneDX SBOM and ORAS attaches it as an OCI referrer. For **web** and **proxy**, the committed app inventory (`compliance/sbom/bom.cdx.json`) is merged in (completeness-first overclaim). **db** is Syft-only. Use `--no-sbom` to skip. See [docs/COMPLIANCE.md](docs/COMPLIANCE.md#image-sboms-dk-push).

### Changed

- **`dk <env> zabbix install`** — always ensures `ZBX_METADATA` includes `docker` plus `app` or `backup` from `--target` (appended to any existing metadata from `info.yaml` / credentials).

### Fixed

- **`dk push` ORAS attach (dockerized)** — resolve GHCR/registry credentials on the host and mount an inline Docker auth config into the ORAS container, so macOS `credsStore: osxkeychain` no longer fails with `docker-credential-osxkeychain: executable file not found`.

## 0.9.5

### Changed

- Renamed the `test` console script to **`tests`** so it no longer collides with the POSIX shell builtin. `test` remains as a deprecated alias that prints a warning. Update invocations to `uv run tests …` / `tests …`.

### Fixed

- **`tests smoke`** — when `local_proxy` is enabled, run the same proxy sync + `ports: !reset []` compose override as `dk <env> up`, so smoke no longer fails with `Bind for 0.0.0.0:80 failed` while `catalpa-local-proxy` owns host 80/443.
- **`tests smoke`** — HTTPS `site_origin` probes trust the local-proxy CA (`~/.config/catalpa/local-proxy/ca-root.crt`), and smoke pytest inherits a combined `SSL_CERT_FILE` so urllib checks against `*.localdev.temp.build` no longer fail with `CERTIFICATE_VERIFY_FAILED`.

## 0.9.4

### Added

- **`test compliance`** — OSS license scan, CycloneDX SBOM generation, `THIRD_PARTY_NOTICES.md`, bundled-asset license checks, and `--check-only` / `--ci` policy gate. See [docs/COMPLIANCE.md](docs/COMPLIANCE.md), `scripts/cursor-rules/oss-compliance.mdc`, and `scripts/compliance-workflow.yml.template`.

### Fixed

- `dk <env> host create` explicitly assigns created droplets to the configured DigitalOcean project and verifies project membership before post-create steps; re-running `host create` can recover droplets orphaned in the account default project.

## 0.9.3

### Added

    - **`dk clean-images`** — remove old GHCR container package versions using retention rules from `docker/images.yaml` (`ghcr_cleanup` block). Dry-run by default; `--apply` deletes after confirmation. Protects deploy pins from `info.yaml` `image_tag` and from SOPS credentials `tag` when decryption works locally. See [docs/GHCR_CLEANUP.md](docs/GHCR_CLEANUP.md) and [README — GitHub PAT scopes (GHCR)](README.md#github-pat-scopes-ghcr).

## 0.9.2

### Added

- **`native.reset_db.restore_as_super`** — opt-in (default `false`) temporary superuser promotion for compose `pg_restore` / `dk transfer`: reload with `--role APP_USER` instead of the `postgis` default `--role postgres`. Skipped when `pg_restore_args` sets `--role postgres`.
- **`ops.post_db_restore.db_psql` / `ops.post_metabase_db_restore.db_psql`** — optional Postgres superuser SQL hooks run in the `db` container after each restore leg (`target: app` or `metabase`, `file:` repo-relative or in-container path). Runs before `manage_commands`.

### Changed

- **`dk <env> db restore`** — removed hardcoded `grant-cross-db-privileges.sh django-to-metabase` call; permission fixes are project opt-in via `tooling.yaml` hooks only (see bero `manage_commands` pattern).

### Fixed

- **Deployed HTTPS Caddy (staging/prod)** — `dk <env>` now injects `CADDY_SITE_ADDRESS` (and, where applicable, `CADDY_DJANGO_SITE_ADDRESS` / `CADDY_METABASE_SITE_ADDRESS`) as `https://` origins for remote envs (`docker_host: ssh://…`). Previously these were only set behind the local dev proxy, so deployed stacks fell back to the compose `http://…` defaults and Caddy never enabled automatic HTTPS (listening on `:80` only). `CADDY_DJANGO_SITE_ADDRESS` is set for bero stacks only (`paths.frontend: bero`); `CADDY_METABASE_SITE_ADDRESS` only when Metabase is actually routed (explicit `METABASE_ORIGIN` / `METABASE_SITE_ORIGIN`, a `stats` local-proxy role, a bero stack with Metabase fetch configured, or a second `site_origin`). Explicit `info.yaml` `env:` values always win. Local-proxy behavior (`http://` addresses) is unchanged.
- **`dk <env> db restore` / `db pgrestore` / `transfer`** — merge `native.reset_db.pg_restore_args` from `tooling.yaml` into compose `pg_restore` (previously only `native reset-db` / `native pg-restore` honored those flags). Fixes restores that need `--role=postgres` for extension DDL in production dumps (e.g. PostGIS, `pg_stat_statements`).
- **Compose `pg_restore` no longer injects `--no-comments` when `native.reset_db.postgis` is true** — PostGIS prep grants catalog tables to the app user. Opt in to `native.reset_db.restore_as_super: true` to temporarily promote `APP_USER` to superuser during compose restore, reload with `--role APP_USER` (unless `pg_restore_args` sets `--role postgres`), then demote — preserving extension and dbsamizdat object comments without leaving app objects owned by `postgres`.

## 0.9.1

### Changed

- **Local dev HTTPS proxy (breaking)** — enabled **by default** on local Docker envs (`local_proxy.enabled: false` to opt out). Machine-wide proxy always dials **`{compose_project}-{stack.services.proxy}:80`** (stack Caddy). Removed per-project `local_proxy.service`, `upstream_port`, and manual `routes` lists; use `local_proxy.roles: [admin, stats]` for extra subdomains. Hostnames derive from `{project-slug}-{env}.localdev.temp.build` when `site_origin` is omitted. Compose project name defaults to `{stack.compose_project_default}_{env}`. LAN access remains opt-in (`local_proxy.lan_access: true`).

- **Project-agnostic defaults** — removed hardcoded consumer names (`pas_indmo`, `bero_db`, `INDMO` in Zabbix units, etc.). Tooling now derives compose project names, volume suffixes, smoke DB credentials, healthcheck origin env keys, build placeholders, and Zabbix unit labels from `tooling.yaml`. **`ProjectConfig` is required** when `COMPOSE_PROJECT_NAME` is unset (no silent cross-project fallbacks).

### Added

- **`stack.origin_env_keys`** — env var names probed for in-container HTTP healthcheck `Host` headers (default: `SITE_ORIGIN`, `DJANGO_ORIGIN`, `BERO_ORIGIN`).
- **`stack.build_placeholders`** — compose build-time placeholder values when credentials are not loaded (defaults include generic `SITE_ORIGIN` / `DJANGO_ORIGIN`).
- **`dev:`** section in `tooling.yaml` — optional `site_origin_base`, `lan_dns_suffix`, and `build_time_zone` (defaults: `localdev.temp.build`, `sslip.io`, `Asia/Dili`; `digitalocean.timezone` overrides build timezone when `dev.build_time_zone` is omitted).
- **LAN dev access via local proxy** — with `local_proxy.lan_access` (or `dev_lan_access`), tooling registers sslip.io magic-DNS routes for each LAN IPv4, injects `DOMAIN` / `VITE_EXTRA_ALLOWED_HOSTS`, prints HTTPS LAN URLs on `dk <env> up`, serves the CA at `http://<ip-label>.sslip.io/catalpa-local-ca.crt`, and adds `dk proxy ca` (download URL, terminal QR via `segno`, per-OS install steps). Configurable `local_proxy.lan_dns_suffix` (default `sslip.io`). LAN routes rewrite the upstream `Host` header to the canonical hostname so stack Caddy site blocks and Vite `allowedHosts` match without knowing the dynamic sslip hostname (mirrors how Vite already rewrites Host to `SITE_ORIGIN`).

### Migration (consumer repos)

When bumping to this release, ensure `tooling.yaml` defines at least:

- `stack.compose_project_default`
- `ops.pgbackrest.default_registry` and `stack.images.components`
- `ops.zabbix.unit_name` and `ops.zabbix.userparams_file` (Zabbix unit body now uses these paths and `project.name` in the unit description)

Projects that relied on implicit `bero` / `pas_indmo` defaults must add explicit manifest entries. Re-run `dk <env> zabbix install` on deploy hosts if the unit file still references an old project label or userparams mount path.

**Local proxy:** add stack **Caddy on :80** to dev compose; drop `local_proxy.service` / `upstream_port` / `routes` from `info.yaml`; set `CADDY_*_SITE_ADDRESS` to `http://…`; use `local_proxy.roles` for admin/stats hostnames. Re-run `dk dev up` / `dk full up` and `dk proxy trust` once per machine.

- **Local dev HTTPS proxy** — routes dial project containers over the shared Docker network `catalpa-local-proxy-net` (`{compose_project_name}-{service}:internal_port`) instead of `host.docker.internal` and published host ports. Tooling generates a compose override with `ports: !reset []` and network aliases (requires Docker Compose 2.24+).

## 0.8.5

### Fixed

- **`test smoke` / dev frontend** — poll `site_origin` with retries (up to 120s, 60s per request) instead of a single 10s HTTP GET. Dev stacks serve the webpack dev server on `NODE_PORT`; the first compile can take ~60s while Django is already healthy.

## 0.8.4

### Fixed

- **`test smoke`** — before `docker compose up`, run the same preflight as `dk <env> up`: `ensure_volumes`, local image build when not using a pinned registry, and `materialize_configs`. Fixes failures after `dk dev wipe` when external volumes were missing.

## 0.8.3

### Fixed

- **`test smoke` / stack healthcheck** — in-container HTTP probe now sends a `Host` header derived from `BERO_ORIGIN` (or `SITE_ORIGIN`), fixing timeouts when dev stacks use `*.dev.localhost` while the probe hits `http://localhost:8000/cms/`.
- **`dev_lan_access`** — merge `bero_extra_allowed_hosts` from `info.yaml` with LAN-detected hosts instead of overwriting `BERO_EXTRA_ALLOWED_HOSTS`.

## 0.8.1

### Added

- **`test smoke`** — layered project health checks for Django compose stacks: optional `compose up`, DB wait, in-container `migrate` / `check` / `makemigrations --check`, `stack.healthcheck` web probe, HTTP GET on `site_origin`, then pytest in `{paths.frontend}/smoke`. Flags: `--env`, `--no-up`, `--check-only`, `--fresh-db`, `--ci`. Documented in [docs/SMOKE_TESTS.md](docs/SMOKE_TESTS.md).

### Added

- **LAN dev access** for local `dk dev`: auto-detects the host’s LAN IP and Bonjour `.local` name, injects `BERO_EXTRA_ALLOWED_HOSTS` / `BERO_EXTRA_ORIGINS` for Django, and prints LAN URLs on stack start. Opt out with `dev_lan_access: false` in `docker/envs/dev/info.yaml`. VS Code tasks: **Dev: Show LAN URLs**, **Dev: Open site on LAN**.
- `setup-vscode` CLI: scaffold VS Code tasks for `dk dev` and `dk full` (`uv run setup-vscode`). No SSH-backed fetch tasks. Writes `.vscode/tasks.json`, `extensions.json`, and `settings.json`; patches `.gitignore` for committed VS Code files. Uninstall managed files with `setup-vscode --remove`.
- `setup-shell` adds `compinit` to the catalpa block when `~/.zshrc` has no completion init (and no Oh My Zsh). `setup-shell --status` reports `completion init (compinit)`.
- `catalpa-direnv.zsh` skips tab-completion registration until `compdef` is available (no more `compdef: command not found` when re-sourcing `~/.zshrc`).
- `native fetch db` / `native fetch media` and SSH-backed scripts register deploy host keys in `~/.ssh/known_hosts` automatically (same `ssh-keyscan` flow as `dk` on remote envs). Clearer messages when host-key verification still fails.

### Changed

- `native` loads `paths.env_local` with override so local host Postgres settings (e.g. empty `DJANGO_DB_USER` for Postgres.app) replace inherited project env without adding `.env.local` to direnv.
- `setup-shell` next-steps hint prefers opening a new terminal tab over `source ~/.zshrc`.

## 0.7.7

### Added

- Top-level `setup-shell` CLI: one-time zsh + direnv bootstrap (`uv run setup-shell`). Ships `catalpa-direnv.zsh` in the wheel (`src/catalpa_tooling/shell/`). Uninstall with `setup-shell --remove`. Re-register completion after `source ~/.zshrc` (compinit-safe).

## 0.7.4 (unreleased)

### Added

- `native.fetch_media.legacy.default: true` in tooling.yaml — opt-in default for `--legacy-path` on `native fetch media` (use `--no-legacy-path` to force Docker volume mode).

## 0.6.4 (unreleased)

### Added

- Cursor agent guardrails for consumer repos: [`scripts/cursorignore.template`](scripts/cursorignore.template), [`scripts/cursor-rules/secrets-and-agents.mdc`](scripts/cursor-rules/secrets-and-agents.mdc), [`scripts/cursor-rules/remote-environments.mdc`](scripts/cursor-rules/remote-environments.mdc), and [docs/AGENTS_AND_SECRETS.md](docs/AGENTS_AND_SECRETS.md). README onboarding step recommends copying them into each implementing project.

## 0.5.3

### Fixed

- `native manage` / `native runserver` use plain `uv run ./manage.py` again instead of requiring a `[dependency-groups].dev` table in `paths.backend/pyproject.toml`. Projects that split groups (e.g. `debug`, `test`) no longer need an empty `dev` stub.

## 0.5.1

### Breaking (deprecated aliases retained)

- Host development CLI renamed from `local` to `native` (`uv run native …`). The `local` and `dev` entry points remain but print deprecation warnings (`local` is a shell reserved word).

## 0.5.0

### Breaking (deprecated aliases retained for one release)

- Host development CLI renamed from `dev` to `native` (`uv run native …`). The `dev` and `local` entry points remain but print deprecation warnings (`local` is a shell reserved word).
- `tooling.yaml` section `dev:` / `local:` renamed to `native:` (`NativeConfig`). Loading older keys still works with deprecation warnings.
- `dk <env> bkp_db` / `bkp_files` renamed to `db` / `files`. Old names remain with deprecation warnings.
- Deploy env aliases: `paths.deploy.env_aliases` maps deprecated env names to canonical dirs (e.g. `local: full`).

### Added

- `src/catalpa_tooling/deprecation.py` — shared `warn_deprecated()` helper.
- `docs/NATIVE_COMMAND_TREE.md` (replaces `DEV_COMMAND_TREE.md` / `LOCAL_COMMAND_TREE.md`).

## 0.4.1

### Added

- Unified argparse trees for `dev`, `dk`, `test`, and `scripts` with optional shell completion via `argcomplete` (`[completion]` extra). Register with `register-python-argcomplete` or `scripts/install-completions.sh`.
- Explicit `dk <env> compose …` subcommand for completion-friendly docker compose passthrough; implicit `dk <env> up -d` remains supported.
- Multi-project direnv integration: [`scripts/catalpa-direnv.zsh`](scripts/catalpa-direnv.zsh) (one-time zsh hook) and [`scripts/envrc.template`](scripts/envrc.template) (per-repo `.envrc`).

### Fixed

- Spaces backup auto-provisioning assigns the bucket to the DigitalOcean project from `digitalocean.project_name` / `project_id` in `tooling.yaml` (via `doctl projects resources assign do:space:<bucket>`), not only the default project.

## 0.3.0

### Added

- Built-in `dk <env> trust-caddy-cert` (macOS): trusts Caddy's local development CA in the System keychain using `stack.services.proxy` and the env's compose file. Projects can remove `scripts/trust-caddy-cert.sh`.
- `dk <env> host --sync-dns` to create or update DigitalOcean A records without touching `known_hosts` or running full verification.

### Fixed

- `dk <env> host --write` no longer aborts when DigitalOcean or public DNS checks fail; it only refreshes `docker_host` from the droplet (DNS checks still run on plain `dk <env> host`).
- DigitalOcean DNS verification accepts `www` (and other) **CNAME** records that chain to an apex **A** record on the droplet IP; `host create` DNS sync no longer replaces existing CNAMEs with A records.
- `ssh-keyscan` after `host create` / `host --write` retries until SSH is reachable (new droplets often need time after DO reports `active`). `host create` continues DNS sync even when host-key registration fails, and re-running `host create` finishes provisioning when the droplet already exists (`--no-reuse-existing` to opt out).
- Public DNS verification prints hints on resolver failure (propagation, `host --sync-dns`, macOS cache flush) when `nslookup` may already succeed.

## 0.2.0

### Breaking

- Removed built-in `dev storybook` and `dev prototype` subcommands. Add `scripts/dev-storybook.sh` and `scripts/dev-prototype.sh` in your repo (see `share/npm-run.sh`).
- Removed built-in `scripts merge-tetum-po`. Use a `scripts/*.sh` file; the CLI name is derived from the filename (e.g. `merge-tetum-transifex.sh` → `merge-tetum-transifex`).
- `dev reset-db` no longer runs `load_seed_content` by default. It runs `migrate` only, unless `scripts/dev-reset-db-post.sh` exists (project hook for migrate/seed or other steps).

### Added

- Auto-discover `scripts/dev-*.sh` as `uv run dev <name>` subcommands.
- Auto-discover other `scripts/*.sh` as `uv run scripts <kebab-name>` subcommands.
- Bundled `share/npm-run.sh` (`npm_run_in_dir`) for project dev scripts.

## 0.1.5

Previous release.
