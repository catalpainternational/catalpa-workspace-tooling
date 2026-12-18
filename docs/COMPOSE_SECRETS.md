# Sensitive values off `Config.Env` on compose hosts

Status: built in 2.0.0 (#149, closed). This page is the design and the record of what was tested; it
keeps its "Hand-tested" and "not tested" markers. The slice-by-slice plan and the hand-test procedures are in
[M8_SECRETS_AS_FILES.md](https://github.com/catalpainternational/catalpa-workspace-tooling/blob/v2.0.0/docs/M8_SECRETS_AS_FILES.md)
(removed from `main`; kept at the `v2.0.0` tag). The "to confirm" items were run as a spike on
2026-12-02 (results below; what could not be tested is marked). Tracks catalpa-workspace-tooling#149 (pass secrets to
containers as files, not environment variables). The goal is that no credential on a compose host
can be read from a container's environment: not from `docker inspect`, and not from
`/proc/<pid>/environ`. It starts from [PGBACKREST_ENV.md](PGBACKREST_ENV.md), which needs the pattern,
and applies to every project, since all of them put credentials in `environment:`.

## Problem

Whatever is in a service's `environment:` is in the container's `Config.Env`, which
`docker inspect` prints to anyone with docker access (root and the `docker` group), and in the
`/proc/<pid>/environ` of every process that inherits it. #149 records why this matters: the
2026-10-26 staging compromise ran an infostealer that collected process environments (the incident
write-up is not in the repo and #149's only comment cites it without a link, so I haven't read it). Compose hosts do this for every credential. In tvi's Bero base (`bero/docker/compose.yaml` and
`compose.secrets.required.yaml`, the only project I read):

| Value | Where it is a variable today |
|---|---|
| `POSTGRES_PASSWORD` | `db` |
| `DJANGO_SECRET_KEY` | `django`, `migrate`, `collectstatic`, `rq_worker`, `rq_worker_transcoding` |
| `DJANGO_DB_PASSWORD`, `METABASE_DB_PASSWORD` | the `django` services and `db` |
| `MB_DB_PASS`, `MB_EMAIL_SMTP_PASSWORD` | `metabase` |
| `VAPID_PRIVATE_KEY`, `GOOGLE_CLIENT_SECRET` | the `django` services |
| `SENTRY_DSN` (semi-secret) | the `django` services |
| `ZABBIX_PASSWORD` | `db`, default `zabbix` |

Outside compose, dk's own containers do the same: the Zabbix agent's `--env-file` puts the TLS PSK in its
`Config.Env` for as long as it runs, and the restic backup and the `restic.snapshots` item pass the
repository password and S3 keys with `docker run -e/--env-file` (a transient container, removed with
`--rm`). I haven't inventoried other projects, dk's restore one-offs, or the quadlet side
(`docs/FCOS.md` says `podman inspect` shows settings-file values, which is why quadlet uses Podman
secrets; tested later: it masks `type=env` secrets, but their value is in `/proc/<pid>/environ`,
see [Quadlet hosts](#quadlet-hosts-fedora-coreos)).

## What I tested

A throwaway stack with dummy values, Docker Compose 5.6.0 and Docker 29.8.2 on this Mac:

| Case | Result |
|---|---|
| Variable in `environment:` | value in `docker inspect` `Config.Env` |
| Secret from an environment variable (`secrets: x: {environment: VAR}`) | value **not** in `docker inspect`; a file at `/run/secrets/x`, root-owned, mode 0444 |
| Secret from a file (`file: ./s`) | same; mode 0644; readable by a non-root user (uid 999) |
| Pass-through name with no value, variable undefined | listed bare in `Config.Env`; absent from the process environment |
| A secret exported into the process environment by an entrypoint (`export S=$(cat /run/secrets/s)`) | not in `docker inspect`, **but in `/proc/1/environ`**, read from inside the container and from the host through the container's pid |
| A secret the process only reads as a file (never exported) | in neither |
| Secret's source variable **unset** | `docker compose up` refuses (`required by secret … is not set`); `docker compose config -q` doesn't |
| Secret's source variable set but **empty** | container starts; the secret isn't mounted (no `/run/secrets`) |

The 2026-12-02 spike added the rows below. Versions: Docker Engine 29.8.2, Compose v5.6.0 (the
current release is v5.8.1), Docker Desktop on macOS, all containers with dummy values, a unique
project name per experiment, `down -v` afterwards.

| Case | Result |
|---|---|
| `docker compose up --dry-run`, secret source variable **unset** | refuses, exit 1 (`environment variable "X" required by secret "…" is not set`), starts nothing. A real `up` in the same state exits 1 too, but leaves the container **created, not started** |
| `up --dry-run`, source variable set but **empty** | exit 0: does not refuse |
| `docker compose config` output | does not contain the secret's value |
| Stock `postgres:17-alpine` (17.12), `POSTGRES_PASSWORD_FILE=/run/secrets/pgpw` from an `environment:` secret | role created with the password; the value is in no process's `/proc/<pid>/environ` (read as the `postgres` user) and not in `docker inspect`. The entrypoint also unsets `POSTGRES_PASSWORD_FILE`, so the server's environment carries neither. `swlt-postgres:v0.18` (PG 18.6) did the same |
| `/proc/<pid>/environ` of another uid | `docker exec` runs as root **without `CAP_SYS_PTRACE`**, so it can't read the environment of a process that runs as another uid. Check as the container's own user (`docker exec -u`) |
| Zabbix agent 2 `alpine-7.0.32`, `ZBX_TLSPSKFILE=/run/secrets/psk` | the entrypoint writes `TLSPSKFile=/run/secrets/psk` into the agent's config and the agent starts (uid 1997 reads the 0444 file); a wrong path stops it (`invalid TLSPSKFile … no such file`). PSK value in neither `docker inspect` nor any process environment |
| restic 0.18.1, `RESTIC_PASSWORD_FILE` and `RESTIC_REPOSITORY_FILE` | both work (`init`, local repository) |
| restic 0.18.1, S3 keys from `AWS_SHARED_CREDENTIALS_FILE` (an INI file, `[default]` with `aws_access_key_id` and `aws_secret_access_key`) | works: a local fake S3 endpoint saw requests signed with the access key from the file. restic has no `_FILE` form for the keys themselves; the credentials file is how |
| Helper `secret(NAME)` (`<NAME>_FILE` else `<NAME>`, error if both) in Python 3.12 | doesn't change `os.environ` |
| `dj-database-url` 3.1.2 | `config()` reads only `os.environ["DATABASE_URL"]` (with only `DATABASE_URL_FILE` set it returns `{}`); `parse(url)` takes a string, so `parse(secret("DATABASE_URL"))` works |
| `django-environ` 0.14.0 | `env("X")` with only `X_FILE` set raises `ImproperlyConfigured`: no `_FILE` support; read the file with the helper and pass the string to `env.db_url_config(...)` or equivalent |
| A secret an app writes into `os.environ` after reading it | **not** in `/proc/self/environ` (that is the initial block) but inherited by every child process and in process memory. So the rule stands: don't write it to `os.environ` |
| `docker compose up` on Compose releases before 5.6.0 | not run. The release notes list "support for setting secret from env variable" in **v2.6.1** (2022) and a uid/gid fix for it in v2.14.1; the Ubuntu 24.04 hosts install `docker-compose-plugin` from Docker's apt repo (`droplet-bootstrap.yaml`), which tracks the current release. Not checked: what an older host that was built earlier has installed now |

Not tested: Metabase and Caddy reading files; a secret's value in logs; any of it on a real host. (`podman inspect` for `type=env` secrets was
tested later the same day: [Quadlet hosts](#quadlet-hosts-fedora-coreos).)

## Design

**Secrets are Compose secrets, and the app reads the file.** Each credential is declared under
top-level `secrets:` (source: an environment variable, or a file) and listed on the services that
need it. The service gets a non-secret `<NAME>_FILE=/run/secrets/<name>` and **reads the file
itself, without putting the value back into its environment**. That is what #149 asks for ("the app
has to read `*_FILE` variants"), and the tests above show why it must be the app: a shim that
exports the value from the file leaves it in `/proc/<pid>/environ`, which is how the incident read
credentials, and closes only `docker inspect`.

By consumer:

- **Django and its workers** (`DJANGO_SECRET_KEY`, DB passwords, OAuth, SMTP, VAPID): the settings
  read the file through one helper (`secret("DJANGO_SECRET_KEY")`: `<NAME>_FILE` if set, else
  `<NAME>`) and don't write it to `os.environ`. Libraries that read the environment themselves are
  the catch: `dj-database-url`'s `config()` and `django-environ`'s `env()` do (tested), so the
  settings read the file and hand the string to `parse(...)`. Name the helper module something
  other than `secrets.py`, which shadows the standard library. This lives in the Bero base and in each project's settings.
- **Postgres**: the official image supports `POSTGRES_PASSWORD_FILE`, and after initialisation the
  password is in no process's environment (tested, above) **on a current image**. **Not on every
  base:** found 2026-12-04 while building Bero's slice 7 (bero PR #2057): `postgres:18@sha256:29ee7bb…`
  (PG 18.4, June 2026) keeps the value exported in PID 1 after init, and the current `postgres:18`
  (18.7, November 2026) does not; the Bero image therefore pins the 18.7 digest and has a test that
  fails on a leaky base. Check any image you pin the same way. The Bero base's own
  `01-init.sh` (which creates the app and Metabase roles from `DJANGO_DB_PASSWORD` and
  `METABASE_DB_PASSWORD`) is project-side and wasn't tested: it must read files too.
- **pgBackRest**: a config file written into the container at start from the secret files
  ([PGBACKREST_ENV.md](PGBACKREST_ENV.md)), so it never enters an environment.
- **Metabase, Caddy and other images we don't build**: probed locally on 2026-12-04 (see slice 10 in
  [M8_SECRETS_AS_FILES.md](https://github.com/catalpainternational/catalpa-workspace-tooling/blob/v2.0.0/docs/M8_SECRETS_AS_FILES.md)). **Metabase v0.62.x reads `MB_DB_PASS_FILE` and
  `MB_EMAIL_SMTP_PASSWORD_FILE`** (a wrong password in the file fails authentication, so the file is
  the source), **but its `run_metabase.sh` exports the value into the JVM's environment** (found
  2026-12-07), so the value is in Metabase's `/proc/1/environ`, not in compose config or `inspect`. **Caddy holds no secret in the Bero base** (origins and site addresses only). Other images
  we don't build stay unverified; one that can't read a file stays an open exposure, not hidden by a shim.

**A shim is the fallback, and weaker.** For software that can only read an environment variable, an
entrypoint can export the value from the file. That removes it from `docker inspect` and not from
`/proc/<pid>/environ`; use it only where nothing better exists, and say so for each credential.
A value an entrypoint exports is also not inherited by `docker exec`, which starts from the
container's configured environment, so a tool started by `exec` needs the file itself (the backup
units' `pgbackrest`).

**What it does and doesn't stop.** Someone with root on the host can still read `/run/secrets` through
the container's pid (`/proc/<pid>/root`) or the daemon's files. The change stops what the incident
did, collecting environments from `docker inspect` and `/proc`, and what a stealer that doesn't
search the filesystem for specific files will find. It doesn't make a compromised host safe.

**Required and optional.** A required credential keeps the project's principle that plain compose
refuses without it: an unset source variable stops `up` (tested). An optional one
(`GOOGLE_CLIENT_SECRET`, `SMTP_PASS`) needs its variable *defined*, empty when the feature is off:
it isn't mounted, the app finds no file, and the feature stays off. dk supplies the empty value;
a partner lists them in `.env` (a `.env.example` goes with the project).

**dk's part.** dk already puts the decrypted credentials in the process environment it runs compose
with, on the machine dk runs on. That stays: they are now the *source variables* of the secrets,
not container variables. Two things change: it must define every declared secret source (empty
when off), and `check`'s rule ("resolve without this credential and expect compose to refuse",
`required_secret_problems`) no longer works, because `config` doesn't refuse for a missing
secret source (tested). Slice 5 adds `declared_secret_problems` next to it (`fcos/render.py`),
run by `dk <env> check` on compose envs with `render: true` and, as a preflight, by `dk <env> up`
on every compose env (below): it parses `docker compose config --format json`
(interpolated, so a source named `${X}` is known; a `file:` source is ignored) and requires every
`secrets.*.environment` name to be defined in the environment dk gives compose, empty allowed (how an
optional secret is off). It needs no daemon and no image pulls, so `up --dry-run` isn't used. Two
things the build found: `config` drops a top-level secret that no service uses, so only used secrets
are checked; and in `check`, `PGBR_S3_WRITE_KEY` / `_SECRET` are exempt, because dk defines them
(empty when off) only when it runs compose, not in the marker env `check` resolves with.

**The `up` preflight (plain compose envs).** Bero prod is plain compose: no `render: true`, so no
`check`. `dk <env> up` (also bare `dk <env>`, `dk dev`, `up -d`) therefore runs the same probe first,
before volumes, builds or `docker compose up`, with the real env: decrypted credentials, slice 1's
defaults for the pgBackRest sources (so no exemption is needed there), over the operator's own
environment, which compose also reads. An unset source exits 1 with the `check` message and starts
nothing; a real `up` would exit 1 too, but with the container created and not started. Only `up` is
covered (it is what creates a stack's containers); `run`, `restart` and the `db`/`files` commands that
start the db are not. A project with no secrets, or a compose file that doesn't resolve, sees nothing.
The old rule stays for projects that still use `${KEY:?}`. Quadlet renders reject `secrets:` altogether
today; see [Quadlet hosts](#quadlet-hosts-fedora-coreos) for the plan. `required_secret_problems` lives in `fcos/render.py`, where rendered hosts use it too.

**Zabbix and restic on rendered compose hosts (M7, catalpa-workspace-tooling#260 and #261).** Zabbix is
slice 3, built (see [Slice 3](#slice-3-the-zabbix-psk-as-a-file-on-compose-hosts)); restic is slice 4. The
agent's `--env-file` puts the PSK in its `Config.Env` and process environment. The agent image takes
a PSK file (`ZBX_TLSPSKFILE`, tested: the agent starts and uses it), so the pushed `zabbix-agent2.secret.env` could become a
pushed `zabbix-agent2.psk` mounted read-only, with only the non-secret identity in the env file.
Restic reads `RESTIC_PASSWORD_FILE` and `RESTIC_REPOSITORY_FILE` (tested), and the S3 keys come from a
credentials file named by `AWS_SHARED_CREDENTIALS_FILE` (tested), so all of restic's secrets can be
files. On a rendered host they are files pushed root-only (`secrets push` already pushes `*.secret.env`
this way: root, 0600, mode checked by `check`) and bind-mounted read-only into the `docker run`.
The Zabbix agent runs as uid 1997, and the restic units as whatever user the image runs; a bind-mounted
0600 root file isn't readable by them, so the pushed file's owner or group (or mode 0640 with the
agent's gid) is part of the slice. The container is transient, so I'd do restic after the others.
**Update:** restic is built (slice 4, [below](#slice-4-status-restic-on-rendered-compose-hosts-built-not-hand-tested)); it needed no owner or group, because the restic container runs as root.

**Partner.** Plain Docker secrets: leave the sources in `.env`, or point each secret at a file
with an override. Nothing in it needs dk.

## Slice 3: the Zabbix PSK as a file on compose hosts

Status: built, tested locally (below), not yet hand-tested on a droplet (#149).

**What changed.** On a rendered compose host (`render: true`, `monitoring: zabbix`) the `zbx_tlspsk`
credential is no longer a line of `zabbix-agent2.secret.env`. `dk <env> secrets push` writes it as its
own file, `<config dir>/zabbix-agent2.psk` (next to the other Zabbix files, `/etc/zabbix/` by default), containing the key and
nothing else: **owner root, group 1995, mode 0640**. The agent's unit bind-mounts it read-only with
`--mount type=bind,source=<that file>,target=/run/secrets/zbx_tlspsk,readonly` and the (non-secret) env
file gets `ZBX_TLSPSKFILE=/run/secrets/zbx_tlspsk`. The key is in no env file, no unit file, no
`docker inspect` output and not in the agent's environment or command line.

- **The identity stays in `zabbix-agent2.secret.env`**, as on the quadlet side (Q3, where it stays an env secret): it is a
  credential value, so it must not enter the committed render, but it isn't secret in Zabbix's sense (it travels in
  clear in the TLS handshake). A project with a PSK and no identity gets no `secret.env` at all.
- **Owner and group.** The agent runs as `--user 1997:1995`, so it reads the file through the group. Bind-mount
  ownership is numeric: 1995 is the agent image's group, not a host group, and the host need not have it (`chown 0:1995`
  and `stat -c %u:%g` work on bare numbers; the file shows as `root:1995` or `root:<whatever the host calls 1995>`).
  Root keeps ownership so the file is root-managed like the other secret files; no other host user can read it.
  The quadlet side uses uid 1997, mode 0400, because Podman's `type=mount` secrets can set a uid; a Docker
  bind mount can't, so a root file plus the group is the equivalent.
- **`--mount`, not `-v`.** With `-v`, Docker makes a *directory* of a missing source and the agent then fails oddly.
  `--mount type=bind` refuses to start the container (`bind source path does not exist`), so a missing file
  is a clear failure.
- **Push, `check`, `diff`.** The manifest's `secret_files` entry is `{"kind": "zabbix-psk", "mode": "0640", "group": 1995}`.
  `secrets push` writes it atomically (temp file, `chown 0:1995`, `chmod 0640`, `mv`); a PSK that is not 32 to 512 hex digits is
  refused at push, by name, not value. `diff` and `apply` report the file as missing when it is absent, has another
  mode, or is not owned by `0:1995` (`! secret /etc/…/zabbix-agent2.psk (owner 0:0, want 0:1995) missing (secrets push)`).
  `check` compares the render only, as for every secret file. A changed PSK restarts the agent with
  `secrets push --restart` (the file is replaced, so a running container keeps the old inode until restarted).
- **No PSK in credentials:** unchanged (the render warns the agent would talk unencrypted; no file, no mount). Monitoring off: no change.
- **Setting `ZBX_TLSPSKFILE` yourself while `zbx_tlspsk` is a credential is refused** at render (dk sets it), as on quadlet.

**Migrating an existing compose host** (old unit, old `zabbix-agent2.secret.env` holding the PSK). In this order:

1. `dk <env> render`, commit and merge the new render. (`diff`/`apply` refuse an uncommitted render.)
2. `dk <env> secrets push`. This writes the new `zabbix-agent2.psk` **and rewrites `zabbix-agent2.secret.env` whole**
   with the identity only, so the PSK line is gone from it. The running agent is unaffected (it has the environment it started with).
3. `dk <env> apply`. It installs the new unit and env file and restarts the agent. If you skip step 2, `apply` **refuses** to
   restart the agent while its PSK file is missing or wrongly owned (it would stop a working agent), and says to push first
   (`--no-restart` overrides, and the file is then replaced without a restart). With no identity credential, the
   render has no `secret.env` any more, so `apply` removes the old one (the host's old manifest lists it) rather than leave
   the PSK on the disk.
4. Check: `dk <env> diff` is empty; on the host `docker inspect zabbix-agent2 | grep -c TLSPSK` shows only `ZBX_TLSPSKFILE`
   and the mount, never the key.

Between steps 2 and 3 the old unit, if it restarted by itself, would start without the PSK (its env file no longer has it): do 3 right after 2.
The old PSK stays in the host's backups and the old container's `Config.Env` until the container is recreated (step 3 does that); if the key is considered exposed, rotate it.

**Tested locally (real Docker 29, the pinned `zabbix/zabbix-agent2:alpine-7.0.32`, the rendered unit's arguments:
`--user 1997:1995 --cap-drop=ALL --security-opt=no-new-privileges`, the rendered env file, a dummy 64-hex PSK, no reachable server).**
The file sat in a Docker volume so that its owner is real Linux ownership (a macOS bind mount would not show it).
- `root:1995` `0640`: the agent starts, runs as `uid=1997 gid=1995`, reads the file, and tries TLS PSK connections to the (unreachable) server.
- `root:root` `0640` (wrong group) and `root:1995` `0600` (wrong mode): the container exits 1 with
  `invalid TLSPSKFile configuration parameter: open /run/secrets/zbx_tlspsk: permission denied`.
- The key appears 0 times in `docker inspect`, in the container's `env`, in `/proc/1/environ` or in `/proc/1/cmdline`; `docker inspect`
  shows `ZBX_TLSPSKFILE=/run/secrets/zbx_tlspsk` and the mount only.
- `--mount type=bind` with a missing source: `invalid mount config for type "bind": bind source path does not exist`.

**Not tested:** a real droplet (systemd, `apply`/`push` over SSH, a real host's uid/gid 1995 and 1997); the Zabbix server accepting
the PSK (it needs server-side host rules, never provable in earlier hand-tests); that the agent re-reads a new file after `push --restart`.

## Slice 7: the Postgres superuser password as a file (dk half)

Built and hand-tested on 2026-12-07 together with slices 6 and 8 (compose upgrade on Ubuntu, fresh Fedora CoreOS; results on draft bero PR #2058; the host-side environment check found the password in 0 process environments on both, with a positive control; `db restore` through dk's helper worked on both). Not hand-tested: key rotation, an upgrade of an existing Fedora CoreOS host. The dk half is merged (#304), the Bero half is draft bero PR #2057 (stacked on
#2055, which pins the PG 18.7 base digest: see the Postgres bullet under Design). The Bero base declares a compose secret `postgres_password` (sourced from
`POSTGRES_PASSWORD`), mounts it in `db` and sets `POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password`
on the stock image, with no `POSTGRES_PASSWORD` variable in `db`. That is the maintainer's half. dk's half
is that its own commands keep working, because they ran `export PGPASSWORD="$POSTGRES_PASSWORD"` inside
`db`, which is empty once the variable is gone.

**One helper.** `catalpa_tooling/db_password.py` has `PGPASSWORD_EXPORT`, a one-line POSIX `sh` fragment
every such snippet now starts with: `db pgdump`, `db restore` (all three variants), drop/create of the app
database, the `db_psql` post-restore hooks on compose hosts, and the quadlet `db_psql` hook. Rules:

| Situation | Result |
|---|---|
| File readable and not empty | its content is the password; at most one trailing newline is stripped |
| No usable file, `$POSTGRES_PASSWORD` set (projects not migrated, `dk dev`, plain compose) | the variable |
| Both, and they differ | **the file wins.** It is what the server was initialised with; the stock image refuses both being set, so this only matters mid-migration |
| Neither (or an empty file and an empty variable) | exit 1 with `dk: no database password: ...`, before any `psql`/`pg_dump`/`pg_restore` runs |
| Neither, with `POSTGRES_HOST_AUTH_METHOD=trust` in the container | proceeds with an empty password (a dev database with no password) |

The value lives in that one `sh` variable and, exported, in the environment of the `psql`, `pg_dump` or
`pg_restore` it starts: short-lived, never on a command line, never printed, never in the container's
long-lived environment. The other `db` snippets (pgBackRest one-offs, `pg_isready`, fetch) connect over the
local socket and never used the variable.

**Found on the way.** The stock `postgres` image trusts `127.0.0.1` (initdb's default), which is where dk's
snippets connect, so against the stock image they pass even with no password at all. The password only
matters with a `pg_hba.conf` that asks for one on loopback (a hardened image, or a project's own). The
local test therefore also runs the fragment against the container's own address, which asks for scram.

**Quadlet.** A project that declares `postgres_password` as a compose secret gets one Podman secret,
`postgres_password`, as `type=mount` on `db` (Q1); no `type=env` line and no `POSTGRES_PASSWORD` in the
env file. A project that still passes the variable keeps `type=env`. A project that does both gets two
`Secret=` lines for one secret (the existing rule: one credential, one Podman secret); that is allowed
but defeats the purpose. `secrets push` and `check` treat it like the other declared secrets (required,
never printed); the slice-5 probe names it when `POSTGRES_PASSWORD` is unset.

**Tests.** `tests/test_db_password.py` runs the fragment and every call site in a real `sh` with fake
`psql`/`pg_dump`/`pg_restore` (file only, env only, both, neither, trust, odd characters, trailing
newlines); `tests/test_fcos_render.py` has the quadlet and compose render checks on a migrated Bero base.
`docs/postgres-password-file/test-dk-db-helpers.sh` uses a real postgres:18 with
`POSTGRES_PASSWORD_FILE`: no password in `docker inspect` or in any process environment (read as
`postgres`), dk's drop/create and `pg_dump` work, and the old variable-only stack still works. Not
tested: the Bero `db` image, a real quadlet host, `pg_restore` of a real dump.

## Slice 8: the Django secret key as a file (dk half)

Verified, no code change; pinned by tests. The Bero half is draft bero PR #2058 (stacked on #2057 and #2055):
`DJANGO_SECRET_KEY` becomes the compose secret `django_secret_key` (source variable `DJANGO_SECRET_KEY`), mounted at
`/run/secrets/django_secret_key` on `django`, `migrate`, `collectstatic`, `rq_worker` and `rq_worker_transcoding`
through one shared YAML anchor, with `DJANGO_SECRET_KEY_FILE` set instead of the variable; Django's settings read the
file and fail closed. `compose.secrets.required.yaml` becomes `services: {}`.

| What | Result |
|---|---|
| Quadlet render | each of the five units **and the generated `django-task` one-shot** (it reuses the web service's `Secret=` lines) has exactly one `Secret=django_secret_key,type=mount,target=/run/secrets/django_secret_key` (Q1 default mode); no `type=env` for it; no `DJANGO_SECRET_KEY` in any `*.env`; `DJANGO_SECRET_KEY_FILE=/run/secrets/django_secret_key` is in the env file. No other unit gets it. No clash with the credential mapping: `django_secret_key` is the one Podman name for the credential |
| `check`, `secrets push` | `django_secret_key` stays in the manifest's secrets, required, never printed; `check` names `DJANGO_SECRET_KEY` when the credential is missing |
| Compose | every dk compose call gets the credential as `DJANGO_SECRET_KEY` in the process environment (`env_add`), which Compose reads as the secret's source: `dk <env>` up, `compose ...`, `run --rm --no-deps` one-offs (`manage_run_args`, `post_db_restore`). `exec` needs nothing (the container already has the file). Real `docker compose` (v5.6.0, dummy value): the file is present, 0 variables named `DJANGO_SECRET_KEY` in the container |
| Unset | the `up` preflight and `check` name `DJANGO_SECRET_KEY` (the migrated base has no `${...:?}` line left, so this probe is the only early refusal; `up --dry-run` does not refuse, a real `up` or `run` does, after creating the container) |
| Empty | Compose treats empty as defined and **mounts no file** (`/run/secrets` does not exist); the probe accepts it, and Django's settings stop with a message naming `DJANGO_SECRET_KEY_FILE` and this cause. On a quadlet host an empty credential cannot become a Podman secret at all |
| Not migrated | a project that still passes the variable renders `type=env` and is unchanged (tested) |

Other mentions of the variable in dk: `DEFAULT_BUILD_PLACEHOLDERS["DJANGO_SECRET_KEY"]` (`config.py`) is applied only to
the environment of `compose build` and the smoke/build-only compose resolution, so interpolation of the compose file
works without real credentials; it never reaches a running container and is harmless with the file secret.
`remote_deploy.py` only mentions it in a comment. dk's host-run paths (`native start`, `uv run tests ...`) do not set
a key and do not invent one: a project whose settings fail closed exports a throwaway `DJANGO_SECRET_KEY` itself (Bero
documents this in `README_TESTING.md`), and `dk dev` gets its dummy from the project's `compose.dev.yaml`. Not
tested at the time: a real quadlet host or compose droplet running Bero's draft, and Bero's image.

**Hand-tested on 2026-12-07** with slices 6 and 7, and again at slice 9 (results on draft bero PR #2058 and #2061, and
in "Combined hand-test of slices 6, 7 and 8" and "Final hand-test of slices 6 to 9" in
[M8_SECRETS_AS_FILES.md](https://github.com/catalpainternational/catalpa-workspace-tooling/blob/v2.0.0/docs/M8_SECRETS_AS_FILES.md)): the key is a file in each Django container, in 0 process
environments (compose, 2 processes; Fedora CoreOS, 2 processes; positive control found); a missing file stops the
app with `ImproperlyConfigured`; `manage check` through the `django-task` one-shot works. Sessions survive an
upgrade only if the key's value is unchanged: a token signed by the slice 8 image verified after the upgrade to
slice 9 on a compose host (a real session cookie was not tested). A fresh Bero checkout needs
`git submodule update --init --recursive` inside `bero/` for the Django image to build.

## Quadlet hosts (Fedora CoreOS)

Status: spike done 2026-12-02 (catalpa-workspace-tooling#149, option A: the maintainer chose to teach
the quadlet render compose secrets, so one compose file and one app helper work on both runtimes).
**Q1 (the render), Q2 (`check`, `secrets push`), Q3 (the Zabbix PSK as a file, `fcos/monitoring.py`), Q4 (restic, `fcos/backups.py`, `_restic_secrets`) and Q5 (pgBackRest's S3 key and secret, `fcos/backups.py`, `plan_backups`) are built** (`fcos/quadlets.py`, `_compose_secret_mounts`; `fcos/cli.py`, `_check`); Q5 is not hand-tested yet.

**Q3 (#149).** The agent's unit mounts the system secret `zbx_tlspsk` as `Secret=zbx_tlspsk,type=mount,target=/run/secrets/zbx_tlspsk,uid=1997,gid=1995,mode=0400` (the agent image's zabbix user and group) and sets `Environment=ZBX_TLSPSKFILE=/run/secrets/zbx_tlspsk`; the PSK, as a credential, is no longer in any env line or the process environment (a literal `ZBX_TLSPSK` in `info.yaml` `env:` would still be an `Environment=` line, but that is committed and `secrets push`/`dk zabbix` refuse it in credentials-only setups; use `zbx_tlspsk` in credentials.yaml). Setting `ZBX_TLSPSKFILE` yourself alongside a credential PSK fails the render. `system_secrets` still lists it, so `secrets push` creates it. The identity (`zbx_tlspskidentity`) stays a `type=env` secret: it is not secret in the agent's sense, but it is encrypted in `credentials.yaml`, so the render can't write its value into the unit. The compose-rendered agent still takes both in `zabbix-agent2.secret.env` (see the M7 note above); not changed here. **Hand-tested** (2026-12-02, together with Q4, on a Fedora CoreOS droplet; results on #284): the agent is `active`; `/run/secrets/zbx_tlspsk` is `1997:1995`, mode `0400`; `podman exec zabbix-agent2 env` lists `ZBX_TLSCONNECT`, `ZBX_TLSPSKFILE` and `ZBX_TLSPSKIDENTITY` and no `ZBX_TLSPSK`; the agent's log has no PSK-file error; all of it survives a reboot (the system secret store too). **Not proven:** the Zabbix server accepting the PSK and showing the host available (it needs server-side rules for the host; the agent connects and the server closes the connection for a host it doesn't know), and the `/proc/<pid>/environ` check: inside the container it is unreadable for the exec user, and from the host the agent process has no `ZBX_*` variables at all (the image's entrypoint starts the agent with a scrubbed environment), so it cannot tell this from the old behaviour; `podman exec … env` is the check that can. A host that already runs the old unit: `apply` rewrites the unit and restarts the agent; the existing `zbx_tlspsk` system secret needs no change (same value, same name), and no rotation is required, though the old value was exposed in the agent's environment, so rotate it if that matters.
Before Q1 the render rejected `secrets:` ("top-level `secrets` is not supported"), and
every credential reaches a container as `Secret=<name>,type=env,target=<VAR>` (`_environment`,
and the same line in `backups.py` and `monitoring.py`).

### What I tested

Environment: a throwaway `podman machine` (applehv, Apple silicon, created for this and removed after)
running **Fedora CoreOS 44.20260928.3.2**: Podman 6.1.4, crun 1.30, systemd 259, SELinux
**enforcing**, the rootless account `core` (subuid `100000:1000000`; the real host's account is
`deploy`, subuid base 589824). ID ranges as dk renders them (`UIDMap=0:10000:5000`,
`GIDMap=0:10000:5000`, relative to the account's namespace), real quadlet units under
`systemctl --user` (the generator output passes `Secret=` lines through verbatim) and a root
system quadlet. Image `alpine:3.20`, dummy values, unique `spk149-` names, everything removed
afterwards. No droplet, no dk, none of the maintainer's machines or containers touched.

| Case | Result |
|---|---|
| `type=mount`, no options, root in an ID-range container | `/run/secrets/<secret name>`, owner 0:0, mode **0444** (the same as compose's `environment:` source). A non-root container user (999:999) reads it |
| `type=mount,uid=999,gid=999,mode=0400,target=/run/secrets/pw` | file owned 999:999, mode 0400, inside the container, under `UIDMap`; user 999 reads it, user 1000 gets `Permission denied`. The ids are container-side. From the host (through the container's pid) it shows as the mapped ids (`110998` for 999 in the range starting at 10000: `109999 + 999`) |
| `uid=0,gid=999,mode=0440` | owner root, group 999: user 999 reads it through the group |
| Same options without any `UIDMap` | works too |
| `mode=0640` and `mode=640` | both give 0640 (octal) |
| Target forms | omitted: `/run/secrets/<secret name>`. Relative (`rel_name`): `/run/secrets/rel_name`. Absolute: used as given. The same secret can be mounted twice (two targets) |
| `podman inspect` of a `type=env` secret | **masked**: `Config.Env` shows `APP_KEY=*******`. The value appears nowhere in the inspect JSON (0 matches for it), `Mounts` is empty for a mounted secret, and the unit's `Environment` has no value. Its `CreateCommand` shows only the `--secret …` flags |
| `/proc/1/environ` of a `type=env` secret (read as the container's user) | **the value is there**, and `podman exec … env` shows it too (a child of `exec` starts from the configured environment). This is the exposure #149 is about, and it is on quadlet hosts today |
| `/proc/1/environ` of a `type=mount` secret | absent. The value is only in the file |
| The same secret as `type=env` and `type=mount` in one container | works: a service with both gets both |
| A service with `Environment=`, a `type=env` and a `type=mount` secret in one unit | works (`podman run` flags as expected) |
| `podman secret inspect` | no value; `--showsecret` prints it to the account that owns the secret. The store is `~/.local/share/containers/storage/secrets/`, 0600/0700, owned by the account; a grep for the plain value finds nothing there (encoded; not decoded further). Same exposure as before: whoever is the account |
| Rotation: `podman secret create --replace` while a container runs | the running container keeps the **old** value, file and environment alike. After `systemctl --user restart` it sees the new one. That is what `secrets push --restart` does |
| A unit whose secret doesn't exist | `podman run` fails (`no secret with name or id …`), the unit exits 125. Already gated by `apply`/`provision` (every secret must exist first) |
| `podman secret create` with an empty value | refused (`secret data must be larger than 0`); dk's `secret_values` already says so |
| Secret in `podman logs` | not present (the container never printed it; no more than that was checked) |
| System (root) secret, as for the Zabbix PSK | root and the account have separate stores (`sudo podman secret ls` doesn't list the account's, and a system unit naming an account secret fails with `no such secret`). A system quadlet with `User=1997`, `Secret=…,type=mount,uid=1997,gid=1997,mode=0400` reads it; with no options it is 0444 root and 1997 also reads it |
| `/run/secrets` | a tmpfs in the container (mode 700); the secret file is a bind mount from the account's storage. On every container of this host image there is also a `/run/secrets/rhsm` directory (from the FCOS image); apps must not assume `/run/secrets` holds only their files |

Compose side (Compose 5.6.0, `config` only, nothing started):

| Compose form | `docker compose config --format json` |
|---|---|
| `secrets: [db_password]` with `db_password: {environment: DB_PASSWORD}` | service entry `{source: db_password, target: /run/secrets/db_password}` |
| long form `{source: api_key, target: api_key_renamed, uid: "999", gid: "999", mode: 0400}` | kept as is: a **relative** target stays relative (compose mounts it under `/run/secrets/`), `uid`/`gid` strings, `mode` a string (`"0400"`). Compose on Docker **ignores** uid, gid and mode and warns ("not supported outside Swarm mode"), so they don't change a compose host |
| absolute `target: /custom/abs/path` | kept |
| top-level entry | `{name: <project>_<key>, environment: X}` or `{name: …, file: <absolute path>}`. The `name` is project-prefixed; it is not the Podman name |
| a top-level secret no service uses | dropped from the output (as noted for slice 5) |
| an `environment:` source that is empty | no `Config`-visible difference from a set one in `config` |

**Not tested by the spike** (the first three were hand-tested on real droplets afterwards: see the
Q1, Q3 and Q4 status below): a real droplet (`host create`) and the `deploy` account (different subuid
base; the `UIDMap` arithmetic is the same); a reboot (the account's secret store is on disk and should
persist); other Podman versions (the real host had 5.8.4, the spike 6.1.4); Postgres, Django or Zabbix
reading a mounted file under a quadlet `UIDMap` (the file mechanism was shown with alpine; the consumers
were shown on compose above; still not done); the `-task` and `db restore` one-offs with mount lines
(`podman_run_args` passes `Secret=` to `--secret` verbatim, by reading the code; restic's one-offs were
since run, see Q4); a secret's value in the journal.

### Q1 status: built, hand-tested on a real droplet

Built as designed below, with these specifics: the render gets `RenderInputs.credentials` (the names
in `credentials.yaml`) and `compose_env`; a source that is a credential is mounted; empty in
`compose_env` and not a credential is off (no line, not in the manifest's `secrets`); each refusal
above is a render error naming the service and secret. Targets: absolute as given, relative under
`/run/secrets/`; two secrets at one target in a service are refused. `mode` is written as compose
gives it (a number is written in octal). Mount lines follow the env lines, sorted by target, and
the `<web>-task` unit gets them too. An env without `secrets:` renders byte-identical (golden tests
pass unchanged). A `PGBR_S3_WRITE_*` source that is a credential is mounted like any other, in
addition to the `type=env` line `backups.py` gives `db` (until Q5, which drops that line for a project that declares them); if it isn't a credential and
is defined empty it is off.

**Hand-tested** (2026-12-02, a throwaway env in a Bero checkout on a Fedora CoreOS droplet, Podman
5.8.4, the `deploy` account; results on #283). An override file added three compose secrets to
`django`: a default one, a long form (`uid`/`gid` 999, `mode: 0400`, a renamed target) and an optional
one defined empty. Render: the mounts are in `django` and its `-task` unit, none elsewhere, the optional
secret has no mount and is not in the manifest, and a credential used as both env and file is both. On
the droplet: `/run/secrets/dj_key` is `0:0` `0444` and `db_pw_long` is `999:999` `0400`, with no file for
the optional one; the mounted-only secret is absent from `/proc/1/environ` (the env-and-file one is
there once, by design); the file equals the env value of the same credential; `secrets push --restart
django_secret_key` restarted the units that use it and the file's hash changed; after a reboot the
stack is back with the same modes and the rotated value; `diff` matched the render.
**Not tested:** Postgres or Django reading a mounted file under the ID-range map (Bero doesn't read
these yet: only owner, mode and hash were checked); the `-task` and `db restore` one-offs with mount lines
(rendered, not run); a secret's value in the journal. Note: the spike saw `/run/secrets/rhsm` in every
container; the `django` container on this host had none.

### Q2 status: built, hand-tested

`dk <env> check` on a quadlet env also runs `declared_secret_problems` (with `allow_file=False`) on
the resolved compose file and the env the render used (credentials as markers, `info.yaml` `env:`):
a compose secret whose source is neither a credential nor defined (empty is fine) in `info.yaml`
`env:` is reported, and so is a `file:` source; either fails `check` (and `apply`/`up`, which run it).
The render itself already refuses both (Q1), so `check` reports them from the render error first;
the preflight is the same rule as on compose hosts, kept so the two runtimes can't drift.
`secrets push` on a credential that is present but empty in `credentials.yaml` (Podman refuses an
empty secret) now says what to do: remove it from `credentials.yaml`, define it empty in
`info.yaml` `env:`, render and commit. **Hand-tested** (2026-12-02, the same env as Q1; results on
#283): a clean env gives no secret complaint; a compose secret pointed at an undefined variable fails
`check` with exit 1 and a message naming the service, secret and variable; defining that variable empty
in `info.yaml` makes `check` stop reporting it (and the mount disappears from the render); an empty
credential makes `secrets push --dry-run` exit 1 with the message above.

### Q4 status: built, hand-tested on a real droplet

restic's secrets on a quadlet host are files (`fcos/backups.py`). In the backup unit, the status
script and read mode's one-off restore container:

| Credential | Podman secret | Mounted at | Variable (non-secret `Environment=`) |
|---|---|---|---|
| `restic_write_password` | `restic_write_password` | `/run/secrets/restic_password` | `RESTIC_PASSWORD_FILE` |
| `restic_write_repository` | `restic_write_repository` | `/run/secrets/restic_repository` | `RESTIC_REPOSITORY_FILE` |
| `restic_write_s3_access_key_id` + `restic_write_s3_secret_access_key` (+ `restic_write_s3_session_token`) | `restic_write_aws_credentials` (derived) | `/run/secrets/aws_credentials` | `AWS_SHARED_CREDENTIALS_FILE` |
| `restic_write_s3_default_region` | `restic_write_s3_default_region` | stays `type=env` (`AWS_DEFAULT_REGION`): a region is not secret | |

The same for `restic_read_*` (read mode, `restore_from`). Every mount is `mode=0400`: restic runs as
root in its container (the image's user; under the unit's `UIDMap=0:…` that is the range's root), the
only reader there is. Unit, status script and `podman_run_args` one-offs all carry the lines.

**Decision on question 5: `secrets push` composes the credentials file.** Why: the alternative
(S3 keys stay `type=env`) would leave the one part of restic that can spend money and read the
bucket in `/proc`, for the one reason that restic has no `_FILE` form for them; the composition is 15 lines,
and the keys are already two credentials in `credentials.yaml`, so nothing is stored twice. How:
the manifest gets `composed_secrets: {name: {format: "aws-credentials", from: {aws_access_key_id:
<credential key>, …}}}` (only when restic is on; renders without it are byte-identical). The credentials
file itself is `[default]` plus `aws_access_key_id = …` and `aws_secret_access_key = …` lines
(`backups.aws_credentials_file`), built by `host.secret_values` from `credentials.yaml` at push time; a
value with a line break is refused. A composed secret is a Podman secret like any other for `diff`
(missing if not on the host), `secrets push [name]`, `provision` and `restarts_for` (which finds units by
`Secret=<name>,`; the restic unit is a one-shot, so nothing is restarted and its next run reads the new
file). **Rotation of either key refreshes it**: both source credentials are read each push, and
`ensure_backup_credentials` pushes the composed secret when either changed. The two source credentials
are no longer Podman secrets of their own. The `from` map is fixed when the unit is rendered: adding
`restic_write_s3_session_token` later needs a `render` (and commit) before `secrets push` includes it. One half-set pair (access key without the secret key) is a
render error. Cost: the exposure of the old way is gone but the value is one more secret to know about
(`restic_write_aws_credentials` is not a credential key; you name it, not the keys, in `secrets push`).

**Hand-tested** (2026-12-02, together with Q3, on a Fedora CoreOS droplet with a real Spaces bucket,
`backups: [files]`, `host create --empty`; results on #286). `files init` created the repository (the
password, repository and S3 keys were read from the mounted `0400` files under the unit's ID range;
restic 0.18.1 honours `AWS_SHARED_CREDENTIALS_FILE` with a `[default]` profile); `files backup` twice
(the second used the first as parent and picked up a file the Django container wrote); `files
snapshots`; `files restore` after deleting that file (restored with the same owner, size, content and
timestamp); `diff` matches the render; rotation: a bogus access key, `secrets push
restic_write_aws_credentials`, `files snapshots` fails with `Access Denied`, then the real key
pushed again and it works, with nothing restarted; `backup-status.sh` ran after the backup and wrote
its file, and `zabbix_agent2 -t restic.snapshots` returns the snapshot JSON; after a reboot `files
snapshots` still lists the snapshots.
**Not tested:** read mode's restore container (`restic_read_*`, `host create` without `--empty` from
another env's repository); the old-unit migration on an existing host (push before `apply`); a
repository that is not S3; the one-shot backup process's own environment while it runs (it lives about
two seconds; the unit and `backup-status.sh` have no secret in an `Environment=` line by the render).

An **existing host** on the old unit: `render`, commit, `diff` (the unit changes; the new
`restic_write_aws_credentials` secret is missing; the old `restic_write_s3_access_key_id` and
`restic_write_s3_secret_access_key` are extra, and `restic_write_password`/`_repository` stay, now
mounted), `secrets push`, `apply`. The old secrets are not removed by dk (`diff` lists them as extra:
`podman secret rm` them by hand once the new unit has run). Until `secrets push` the new unit cannot
start (a missing secret fails the unit), so push before `apply`.

### Q5 status: built, partly hand-tested

pgBackRest's S3 key and secret on a quadlet host are files for a project that opts in, as on compose hosts
(slice 1, `pgbackrest_env.py`): the compose file declares both as `secrets:` sourced from `PGBR_S3_WRITE_KEY`
and `PGBR_S3_WRITE_SECRET` and lists them on the `db` service. Then (`fcos/render.py`
`_pgbackrest_s3_as_files`, `fcos/backups.py` `plan_backups(s3_as_files=…)`):

* the `db` unit gets the Q1 mount lines (`Secret=pgbr_s3_write_key,type=mount,target=/run/secrets/<secret name>,mode=0400`,
  likewise `…_secret`; dk defaults the mode to `0400`, root-only like restic's and the PSK, instead of Podman's
  `0444`. A project whose entrypoint runs unprivileged sets `uid`/`gid`/`mode` in the long form: that is honoured,
  but a mode readable by everyone is a render error) and **no** `Secret=…,type=env,target=PGBACKREST_REPO1_S3_KEY` / `…_KEY_SECRET`;
* the manifest's `secrets` still lists both, so `secrets push` creates them (they are mounted even before
  `credentials.yaml` has them, as the env lines were);
* the other `PGBACKREST_*` are **unchanged**: bucket, region, endpoint, repo path, stanza (and `verify_tls`,
  retention when set) stay `type=env` Podman secrets, because they are values in the encrypted
  `credentials.yaml` that a render can't write into the unit, and none can spend money or read the bucket on
  its own; `PGBACKREST_PG1_PATH` and `RunInit` are as before;
* the backup units and `backup-status.sh` only `podman exec` into `db` (no secret on their lines); the
  one-offs that start a container from the `db` unit (`db restore`, `restorable`) copy its mount lines
  through `podman_run_args`;
* a project that does **not** declare them renders byte-identical (golden tests unchanged), so existing envs
  and the Bero base keep `type=env` until the maintainer ships the entrypoint (slice 6 of #149).

Render errors: only one of the two declared (even in an env without `backups:`, where the compose side only
warns); any secret declared from either source that `db` doesn't list (it would get neither a variable nor a
file); the source variable is matched ignoring case, as the mounts are. Unsupported: pgBackRest's cipher pass
and a session token (an unknown `pgbr_s3_write_*` suffix is rejected at render). An opted-in compose file with an env that has no write credentials renders (dk defines the two sources
empty, as on compose hosts).

**Rotation.** Unchanged: `restarts_for` finds units by `Secret=<name>,` in their text, which a mount line
matches, so pushing `pgbr_s3_write_key` / `_secret` selects `db.service` as it did for `type=env`. `secrets push
--restart` therefore **restarts `db`**, a long-running postgres, so it is a brief outage; that is today's
behaviour for every `db` secret and I kept it. Without `--restart` it only prints that running containers keep
the old values. `ensure_backup_credentials` finds `db` the same way. A mounted secret is not updated in a
running container either way.

**Read mode** (`restore_from`, `pgbr_s3_read_*`): `db` never gets the read keys, and the one-off restore
container gets them as `type=env` (`restore_spec`, unchanged by Q5; slice 2a's read-mode fix pins it with a test).
Moving them to files needs the same entrypoint support the write side waits for; not done here. The READ key and
secret are therefore in that transient container's environment (read-only credential, removed at exit).

**Compose read-mode recovery** (found by the maintainer's hand-test, after the one-off worked): PostgreSQL's `restore_command`
(`archive-get`) runs wherever recovery runs, and `db` has no read settings, so recovery inside `db` failed (`[103] unable to
find a valid repository`). Compose now does what quadlet does (`_replay_wal_here`, now the shared `oneoff.replay_wal_script`): a
second one-off with the read settings starts a temporary PostgreSQL, replays the source's WAL, promotes and stops it, and `db`
is recreated once, normally, on a recovered cluster. The read key lives only in the transient one-offs, never in `db`; details,
`--target-action` handling and failure semantics in [PGBACKREST_ENV.md](PGBACKREST_ENV.md#what-changes-in-dk). Run against a
real POSIX repository with real Docker (`test-dk-read-recovery.sh`), and then by the maintainer against real S3 (2026-12-03).

**Hand-tested** (2026-12-03, a Fedora CoreOS droplet; a throwaway quadlet env copied from a project's
staging, `backups: [db, files]`, no `restore_from`, its own Spaces bucket; `host create` on a new volume
without `--empty`; results on #289). This tested `restorable()` and its refusals for an env that is **not**
opted in (no image reads the files yet), not the opt-in mounts. With real keys and empty repositories both
lookups count as "nothing to restore yet" (an empty pgBackRest repository, an uninitialised restic repository on
S3) and the stack starts. A bad pgBackRest key (`pgbackrest info` exits 0, `status.code` 99) and a bad restic key
(`Access Denied`, exit 1) each stop `host create` with "Not starting an empty volume over backups that may
exist"; before the second fix the pgBackRest case started an empty database. **Not proven:** the exact JSON of a
genuinely empty pgBackRest repository (the happy path took a "nothing to restore" branch; which one was not
captured) and restic's exit code for a missing repository on S3.

**Cannot be proven until the entrypoint exists (Bero slice 6).** The image's entrypoint must read the two
files and write a 0600 pgBackRest conf; until then `db` of an opted-in project has no S3 credentials, so
archive-push, `db backup`, `db info` and `db restore` fail. **One-offs (found while building this, fixed in
slice 2a of #149):** `db restore` and `restorable` start a one-off with `--entrypoint sh|pgbackrest`, which skips
the image's entrypoint, so the conf could not be written there, and Q5 first **refused** them for an opted-in env
(`db restore`, `restore`'s database part, the restore check `host create` makes on a new data volume). **The
refusals are lifted:** the manifest's `pgbackrest_s3_files: true` now selects `podman run --rm <the db unit's
options> --user root --entrypoint /usr/local/bin/pgbackrest-secret-conf IMAGE [--key-file …] [--secret-file …]
--user postgres -- pgbackrest …`, the image helper of [PGBACKREST_ENV.md](PGBACKREST_ENV.md#one-off-containers-the-pgbackrest-secret-conf-helper-contract-v1)
(contract v1; the flags come from the unit's `Secret=pgbr_s3_write_key|secret,type=mount,target=…` lines and only
when the target isn't the helper's default). Before using it dk asks the host for `--version` (`1`); an image
without the helper stops `db restore` / `restore` / `host create` with a message that names that section and
Bero slice 6, before the app or db is stopped (a `podman`/ssh failure, exit 1, 125 or 255, is reported as
"could not check", not as a missing helper; only 126/127 or other output means no helper). So until the Bero image has the helper, an opted-in env still can't restore, but it is told why;
`host create --empty` is the way to start one. Read mode on quadlet already used the read keys as variables (`restore.pgbackrest` is set, so the helper is
not used; pinned by a test). **On compose, the helper is used in write mode only**; a compose project that opted in but
restores from another env's backups (`PGBR_S3_READ_*`) passes the READ settings as `PGBACKREST_*` variables of the
one-off (`docker compose run … -u postgres -e NAME … --entrypoint pgbackrest db … restore`, bare `-e NAME`, values only
in dk's process env, `PGBACKREST_PG1_PATH` from `ops.pgbackrest.pg1_path`), with no conf volume and no helper. **Before this
fix such a restore ran pgBackRest with no config at all** (the opted-in project no longer materializes the conf volume):
found by the maintainer's hand-test, not by #291. The READ key and secret sit in that one-off's environment and show in
`docker inspect` until it exits (the same accepted exposure as the quadlet `restore_spec`). **Compose, hand-tested
with real S3 on 2026-12-03** (b27cd42, local Docker, the local-e2e stub image with its helper entrypoint, real Postgres): write mode (`stanza-create`, `info`, `verify`, a full
backup, `db restore`) and read mode (`restore_from`: restore one-off, replay one-off, one normal recreate of `db`, ending with no secret files, no conf, no
`PGBACKREST_REPO1_S3*` variables), and the missing-helper and could-not-check messages from the real CLI. **Quadlet is untested** (built and unit-tested only: not run on a
real host or Podman), as is a real Bero image with the helper (slice 6) and a read-mode source with non-default `max_connections` (the checklist is in
[M8_SECRETS_AS_FILES.md](https://github.com/catalpainternational/catalpa-workspace-tooling/blob/v2.0.0/docs/M8_SECRETS_AS_FILES.md#slice-2a-hand-test-plan)). Two guards for an opted-in project (the old conf volume still mounted by `db`, an incomplete write configuration) refuse before anything starts: [PGBACKREST_ENV.md](PGBACKREST_ENV.md#what-dk-checks-for-an-opted-in-project). Separately, `restorable()` no longer treats a failing lookup as an empty repository for any env: a non-zero
exit or unparseable output stops `host create` ("not starting an empty volume over backups that may exist"); an
exit 0 with no backup (restic: no repository) is still "nothing to restore". **Found by a hand-test, and the first fix was incomplete:** with a bad S3 key `pgbackrest --output=json info` exits 0 and reports the failure inside the JSON (`[{"backup": [], "name": "main", "status": {"code": 99, "message": "other"}}]`), which read as "no backup yet". Now every stanza's `status.code` is checked: 0, 1 and 2 (ok, missing stanza path, no valid backups) and an empty list count as empty, every other code (99, and 3 to 6 as pgBackRest documents them) stops with `dk <env> db info` as the place to see the detail. For restic, "Is there a repository at the following location?" is printed for a missing repository and for access denied alike, so it no longer counts: an access-denied/403/credentials message is a failure, and only exit 10 or "repository does not exist" is empty. **Still unproven:** the exact JSON of a genuinely empty repository (code 1 or 2 is assumed, plus `[]`), the codes 3 to 6 from memory of pgBackRest's docs, and restic's exit code for a missing repository on S3. **Testable
now, without that image:** render and `dk <env> diff` against the host; on the host `podman exec db sh -c 'ls
-l /run/secrets; tr "\0" "\n" < /proc/1/environ | grep -c S3_KEY || true'` (the two files are there, `0`);
`secrets push --dry-run` lists both; the unit starts and postgres comes up, with archive-push failing for
missing credentials, which is the expected state.

### Slice 4 status: restic on rendered compose hosts, built, not hand-tested

(#149 slice 4. The quadlet side is Q4 above; this is the same design on `render: true` Ubuntu hosts.)

**Status: merged (#294) and hand-tested** (2026-12-03, together with slice 3, on an Ubuntu 24.04 droplet and real Spaces; results on #293 and #294). Old build first, then the migration: `apply` refused to restart the agent before `secrets push`; after push and apply `diff` was empty and the old restic env file was gone; `files init`, two backups, `snapshots` and `restore` passed; no `dk-restic-*` container or secrets volume was left after the one-offs; the systemd backup unit and the status script's restic part passed. Not covered: S3 key rotation, the stale-volume sweep and SIGTERM cleanup (unit tests only). The heading below says "not hand-tested"; it is kept so existing links work.

**What changed.** restic's repository, password and S3 keys no longer travel in `restic-files-backup.secret.env`
and no longer become container environment. `secrets push` writes a root-only directory
`<config_dir>/restic-secrets/` (mode 0700, owner root), each file 0600:

| File | Content | Read through |
|---|---|---|
| `restic_repository` | `restic_write_repository` (the value alone) | `RESTIC_REPOSITORY_FILE` |
| `restic_password` | `restic_write_password` | `RESTIC_PASSWORD_FILE` |
| `aws_credentials` | `[default]` with `aws_access_key_id`, `aws_secret_access_key`, optional `aws_session_token`, **composed at push time** from `restic_write_s3_access_key_id` + `_secret_access_key` (+ `_session_token`) | `AWS_SHARED_CREDENTIALS_FILE` |
| `region.env` | `AWS_DEFAULT_REGION=<restic_write_s3_default_region>`: not secret, so a plain variable, passed as `--env-file` | the region |

The decisions are the quadlet ones: one derived file (a rotation of either key refreshes it with one
`secrets push`; nothing is stored twice), a half-set key pair is a **render** error (the committed manifest
names which credential keys feed each file, from the key *names* in `credentials.yaml`, never the values), a
line break in a value is refused at push, the old `restic_write_s3_*` keys are no longer pushed as separate
secrets. `restic_*` flat legacy names are read when no `restic_write_*` exists. The shared pure functions are in
`catalpa_tooling/aws_credentials.py` (`aws_credentials_file`, `compose_aws_credentials`), used by both renders.

**Where the files are read.**

- *The backup unit:* the committed `restic-files-backup.env` carries `RESTIC_SECRETS_DIR`; the script
  (`systemd/restic-files-backup.sh`) mounts it read-only at `/run/secrets` and sets the three `*_FILE` variables
  (and stops with "…is missing or empty (secrets push writes it)" before starting docker if a file is absent).
  Without `RESTIC_SECRETS_DIR` (a host set up by `install-systemd`) the script keeps the old variables.
- *The Zabbix status script* (`zabbix-backup-status.sh`, the `restic.snapshots` item): its `docker run` gets the
  same mount and variables instead of `--env-file …secret.env`. (Edited in `compose_render/monitoring.py`: one
  parameter, `restic_secret_args`; slice 3 owns the rest of that file.)
- *dk's own one-offs on a `render: true` env:* `files init|backup|snapshots|check|stats|restore`, `restore`
  (`files restore`) and `restore_from` read mode (`restic_read_*`; `--no-lock` kept). They do **not** use the pushed
  directory: dk creates a throwaway Docker volume, fills it over stdin (`tar x` in an `alpine` helper, so no value is
  in an argument, a variable or `docker inspect`), mounts it at `/run/secrets` and removes it afterwards (also on
  failure; see "The throwaway secrets volume" below). Why: `files init` creates the credentials and runs before any `secrets push`, a read-mode env has no
  pushed read set, and it works the same against a remote `DOCKER_HOST`. The only variable left is
  `AWS_DEFAULT_REGION`. A plain compose env (no `render: true`) is unchanged and still passes `-e`.
- Not changed, not a compose `render: true` path: `dk <env> install-systemd` and `zabbix install` (refused or
  unused on rendered envs), and `media pull/push` (rsync).

**The throwaway secrets volume (what is on the Docker host during a dk one-off).** A volume
`dk-restic-secrets-<id>`, labelled `com.catalpa.dk=restic-secrets`, holding the repository URL, the password and (S3
only) the AWS credentials file as root-owned 0600 files, for the length of the run. It is different from the quadlet
and host-file design (where the secrets sit in root-only host files or Podman secrets all the time): here they exist on
the Docker host only while a one-off runs, in a Docker volume (under `/var/lib/docker/volumes`, readable by root and
by anyone who can run containers there). Cleanup: the restic container has a name dk controls (`dk-restic-<id>`); on
any exit, including Ctrl-C and SIGTERM (turned into an exception), dk removes that container first, then the volume,
retrying for up to 10 s, and if the volume still stays it prints a loud WARNING naming the volume and the exact
`docker volume rm` command. Every one-off first sweeps leaked labelled volumes with `docker volume rm` without `-f`
(a volume in use is left alone; a volume younger than 5 minutes is skipped so a concurrent run is not disturbed;
`DK_RESTIC_SECRETS_SWEEP_MIN_AGE` overrides the 300 s). What remains: a SIGKILL of dk, a dropped SSH link or a
crashed laptop leaves the volume (and, if the restic container is still running, the container) until the next dk
restic command sweeps it; a volume stays as long as nobody runs one. Ambient `AWS_*` variables of the operator's shell
are ignored for these one-offs: only dk's own credentials go into the volume.

**A repository that is not S3** (`rest:`, `sftp:`, a local path): same rule as the quadlet code. The AWS file
exists only when an S3 key credential exists, so such a repository has the repository and password files only, and
the container gets no `AWS_*` variable at all. If S3 keys are set anyway the file is composed (harmless).

**Existing compose hosts: migration.** The old unit reads `restic-files-backup.secret.env`; the new one reads the
directory. `secrets push` writes from the committed render and needs nothing applied, and `apply` removes files the
new manifest dropped (here the old secret env file, with the old secrets in it). So, in this order:

1. `dk <env> render`, review, commit (the manifest now lists the four files and no `restic-files-backup.secret.env`).
2. `dk <env> secrets push` — writes `restic-secrets/`. The old unit keeps working on the old file meanwhile.
3. `dk <env> apply` — installs the new env file, script, unit; **removes `restic-files-backup.secret.env`**
   (`rm -f`, listed by `diff` first). `apply` and `check` list the new files as missing until step 2.
4. `dk <env> files snapshots`, and `systemctl start <project>-restic-files-backup.service` once.

If `apply` runs before `secrets push` the next timer run fails with the "missing" message (no data is lost; push
and run again). Copies of the old secrets in an old backup of `/etc` or shell history are not touched.

**Tested locally (real restic 0.18.1, real Docker; `docs/restic-secret-files/local-e2e.sh`, run 2026-12-03 on
macOS/arm64 with amd64 emulation):** a restic `rest-server` stands in for the repository.
`init`, `backup`, `snapshots`, `restore` through dk's own code path (`_docker_run_restic(secret_files=True)`) with the
repository and password as files, the restored file content correct, no `dk-restic-secrets-*` volume left. A running
container shaped like dk's one-off: `Config.Env` holds `AWS_DEFAULT_REGION`, `AWS_SHARED_CREDENTIALS_FILE`, `PATH`,
`RESTIC_PASSWORD_FILE`, `RESTIC_REPOSITORY_FILE` and nothing else; a made-up password, access key and secret key appear
0 times in `docker inspect`, `/proc/1/environ` and `env`; the mount is read-only. **The AWS credentials file is
honoured:** against a fake S3 endpoint that prints what restic signs with, restic signed with the access key id from
the file (`request signed with access key id: AKIAFAKEKEY…`), and with the file absent restic stopped with
`s3.getCredentials: no credentials found`. The real `restic-files-backup.sh` with a host directory of files made a
snapshot of a volume, stopped before docker with a clear message when `restic_password` was missing, and a password or
repository file with a trailing newline works as well as one without. Unit tests: the manifest and the
file list per case (S3, no S3, legacy names, session token, no region), the half-set pair, line breaks, the push
script (payloads only, 0700 directory, rotation, a missing credential stops the push), `check`/`diff` of a missing or
loose file, the migration plan (old secret file removed, new ones missing until push), the script's argv with a fake
`docker`, dk's one-off argv and tar contents with no value in any argument, every `files` subcommand and `restore`
passing `secret_files` on a rendered env, and a plain env unchanged.

**Not tested:** a remote `DOCKER_HOST` one-off (every local run used the local engine; the volume, `tar` over
stdin, the named container and the sweep are plain Docker CLI calls, but nothing here went over SSH); the status script
against a real Docker (its text is tested, it was not run); a real Ubuntu droplet; real Spaces (the previous agents proved the credentials file against real
Spaces on quadlet; the same file and variable are used here, but nothing here ran against one); the Zabbix agent
reading the new status file; `apply` ordering on a real host; rotation on a host; SELinux hosts (rendered compose
hosts are Ubuntu); `docker inspect` of the *unit's* container on a host (checked on an equivalent container). **Which part depends on
the host's Docker setup:** the backup unit/script and the status script bind-mount the root-only `/etc/<project>/restic-secrets`
directory, so a Docker with user-namespace remapping would see root-owned 0600 files as an unmapped uid and restic
could not read them (not tested; rendered hosts use default Docker). dk's own one-offs use a volume instead and work either way.
Remaining exposure, accepted: the files are readable by root and by any process in the restic container, and a
one-off dk container's secrets volume exists for the duration of the run on the Docker host; `AWS_CA_BUNDLE` and
`AWS_DEFAULT_REGION` are still variables (not secret).

**Hand-test plan** (throwaway Ubuntu droplet, a **new, never-used** Spaces bucket and a scoped key, `render: true`
env with `backups: [files]`, as in [M8_SECRETS_AS_FILES.md](https://github.com/catalpainternational/catalpa-workspace-tooling/blob/v2.0.0/docs/M8_SECRETS_AS_FILES.md#how-the-hand-tests-were-run);
the maintainer runs these, one command at a time, from the project folder; never print a value):

1. `dk <env> render`, then `dk <env> check`: clean; `git diff` of `generated/compose` shows `restic-secrets/*`
   in the manifest and `RESTIC_SECRETS_DIR` in `env/restic-files-backup.env`, no `restic-files-backup.secret.env`.
2. `dk <env> host create --empty` (or an existing throwaway host), then `dk <env> apply --dry-run`, `apply`.
3. `dk <env> diff` → says the four `restic-secrets/*` files are missing; `dk <env> files init` (creates the
   credentials and the repository; it works before any push, from the throwaway volume); `dk <env> render`, commit
   (the AWS and region files are now listed), `dk <env> secrets push`, `dk <env> check`: clean.
4. On the host, as root: `ls -ln /etc/<project>/restic-secrets` (root, 0600; directory 0700), no `restic-files-backup.secret.env`.
5. `dk <env> files backup`, `dk <env> files snapshots`: the snapshot is there. On the host: `systemctl start
   <project>-restic-files-backup.service; journalctl -u <project>-restic-files-backup.service -n 20`: succeeds.
6. While the unit runs (`docker ps`): `docker inspect <container> --format '{{range .Config.Env}}{{println .}}{{end}}' | cut -d= -f1`
   shows `RESTIC_*_FILE`, `AWS_SHARED_CREDENTIALS_FILE`, `AWS_DEFAULT_REGION`, no key, secret or password name.
7. `dk <env> files restore latest` (throwaway data only): the files come back.
8. Rotation: make a new key in Spaces, put it in `credentials.yaml`, `dk <env> secrets push`, `dk <env> files snapshots`
   works with the new key; delete the old key; `files snapshots` still works.
9. Monitoring (`monitoring: zabbix`): `systemctl start <project>-zabbix-agent2-backup-status.service`, then
   `cat /var/lib/<project>-monitor/restic-snapshots.json` has the snapshot, and the `restic.snapshots` item returns it.
10. Read mode: an env with `restore_from: <source>` and `restic_read_*` (made by `secrets read-key`):
    `dk <env> files snapshots` and `dk <env> files restore latest` against the source's bucket.
11. Migration of an existing host (use a host rendered with the previous release, with a backup in its bucket):
    follow the four migration steps above; between steps 2 and 3 `systemctl start` the old unit once and see it
    still works; after step 3 the old secret file is gone and the new unit works.
12. Half-set pair: delete only `restic_write_s3_secret_access_key` from `credentials.yaml` and run `dk <env> render`: it
    refuses, naming the setting. Put it back.
13. Tear down: `dk <env> host destroy --dry-run`, `host destroy`; delete the bucket and keys; `docker volume ls`
    on a machine you ran dk from shows no `dk-restic-secrets-*`.

### Design

**Mapping.** Only secrets a service uses count (compose drops the rest). For each service entry:

| Compose | Podman secret | Line in the service's unit |
|---|---|---|
| top-level `x: {environment: SRC}`, service short form `- x` | `secret_name(SRC)` (`DB_PASSWORD` → `db_password`) | `Secret=db_password,type=mount,target=/run/secrets/x` |
| service long form `{source: x, target: t}` | same | `target` as compose resolved it: absolute as given, relative under `/run/secrets/` |
| long form with `uid`, `gid`, `mode` | same | `,uid=…,gid=…,mode=…` appended, container-side ids (the ID range is the container's, as the manifest's `id_ranges` has them) |

The Podman name comes from the *credential* (`SRC`), not from the compose key `x`, so the
same credential used as `type=env` and as a mount, or by two services, is **one** Podman secret
(tested) and `secrets push` pushes it once. dk adds it to the manifest's `secrets` map
(name → credential key) like any other, so `secrets push`, `diff` and
`restarts_for` (which finds units by `Secret=<name>,`) need no change: the mount lines start the same way.
Mount lines follow the env lines in a unit, sorted by target. The `-task` one-off and `db restore`
copy `Secret=` lines, so they get the mounts too.

**Defaults for owner and mode: none.** With no options the file is root-owned 0444, which is what
compose gives for an `environment:` source (tested on both), and the app's user reads it
without dk knowing who that is. A project that wants 0400 for one user writes the long form (and
accepts a compose warning, since Docker ignores it). dk's own secrets set options themselves
(the Zabbix agent's PSK: uid 1997, 0400, tested). Recommendation, to confirm.

**Sources.**

- `environment: SRC`, `SRC` a credential key (in `credentials.yaml`, project or env): the case above.
- `SRC` not a credential but **defined in the env dk gives compose, empty** (`info.yaml` `env:`):
  an optional secret that is off on this env. It isn't mounted and the unit has no line
  (compose: empty source, nothing mounted, tested). This is the convention `${KEY?…}` already has for
  optional credentials (above), now for compose secrets. Defined with a value: refused (a value in
  `info.yaml` is committed, so not a secret; make it a credential). Not defined at all: refused,
  with the message `declared_secret_problems` already uses, because compose would refuse
  `up`.
- `file:`: **refused** on a rendered host ("secret `x` is read from a file in the repository; a
  rendered host keeps credentials in `credentials.yaml`"). A render never reads values, a file in
  the repo is not a secret, and bind mounts are already refused.
- `external: true` and other forms: refused for now.
- Empty *credential* on a quadlet host: `secrets push` refuses an empty value (Podman does), so
  an optional credential is absent from `credentials.yaml` (and defined empty in `info.yaml`),
  not present and empty. This differs from compose hosts, where empty is allowed; it follows from
  a render that never sees values.

**What a render must see.** `quadlets_from_compose` needs the env dk resolved the compose file
with (it gets only the resolved dict today) and the credential key names: to tell
a credential from an empty definition from nothing. The resolved dict names the source variable, not
a marker (the marker only appears where a variable is *interpolated*), so a source used
only through `secrets:` is not in the render's `secret_keys`, which is correct: the old rule
("compose resolves without it → refuse") applies to `${KEY:?}` and not to these.

**`check` and the probe.** `_check` runs `required_secret_problems` only. It adds
`declared_secret_problems(config, render.compose_file, render.env)`: the marker env defines every
credential, so a source that is a credential or defined in `info.yaml` passes and anything else is
named. The render already refuses these, so the probe is a second opinion that keeps the quadlet
`check` and the compose `check` and `up` preflight saying the same words about the same mistake,
and it needs the same `PGBR_S3_*` exemption (dk defines those only when it runs compose). Host
commands (`apply`, `provision`, `secrets push`) go through `_check`, so a missing source stops
them before the host.

**Rotation and ordering.** Secrets are not units: no `Requires=`. The gate that exists (`apply`
step 2, `diff`, `provision`) makes sure a secret exists before the unit starts; `secrets push
--restart` restarts the units whose file names it, and until then the running container keeps the
old value (tested, files and environment alike). Nothing new.

**Services with both.** Fine (tested): `environment:` credentials stay `type=env`, compose secrets
are mounts; a project moves one credential at a time, as the Migration section says, and a
credential used both ways is one Podman secret. The app helper (`<NAME>_FILE` else `<NAME>`) works on
both runtimes because on a quadlet host the `<NAME>_FILE` variable is a non-secret `Environment=`.

**Must not change.** A project with no `secrets:` renders **byte-identical** (a golden test over
the existing fixtures, and the committed renders of the real projects stay green in `check`).
Existing `Secret=…,type=env` lines (including `backups.py` and `monitoring.py`) are untouched
until their own slices.

**What it still doesn't stop** is the same as on compose: root on the host reads `/run/secrets`
through the container's pid and `podman secret inspect --showsecret` as the account. It stops
`/proc/<pid>/environ` and `exec env`, which is what the incident collected.

### Build plan

One PR each, in this order; dk first, the project side after (slices 6 to 9 of #149 then work on
both runtimes):

| # | Slice | What changes in dk | Test that proves it | Maintainer hand-test (Fedora CoreOS) |
|---|---|---|---|---|
| Q1 | Render compose secrets as mounts | `quadlets.py` accepts top-level and service `secrets:`, maps them as above, refuses `file:`/`external`/value-defined/undefined sources; the render gets the env and credential names; the manifest's `secrets` lists the credential | unit tests on a fixture compose: short and long form, two services sharing one, env plus mount for one credential, optional off, each refusal with its message; the golden test (no `secrets:` → byte-identical); `podman_run_args` carries the mounts to one-offs; `restarts_for` finds units by a mount line | throwaway droplet (`host create`), a two-secret compose: `secrets push`, `apply`, in the container `ls -ln /run/secrets`, `/proc/1/environ` has no value, rotate with `--restart` |
| Q2 | `check` and `secrets push` | `declared_secret_problems` in `_check`; a clear `secrets push` message for an optional credential that is present and empty | unit: unset refused, credential accepted, empty `info.yaml` definition accepted, file refused; CLI test for `dk <env> check` | `dk <env> check` on a project with a deliberately missing source |
| Q3 | Zabbix PSK as a file (quadlet) | `monitoring.py` (built): the PSK a system secret mounted at a path, `ZBX_TLSPSKFILE`, owner/mode for uid 1997; the identity stays an env line | render tests: no PSK in the env lines, the manifest's `system_secrets` has it | `apply` with monitoring on: the agent is up and the server shows it available |
| Q4 | restic (quadlet), **built** | password and repository as files; the S3 keys as an AWS credentials file, which is built from two credentials, so `secrets push` needs a *derived* secret (open question 5) | render tests per unit; credentials-file format test | `files backup`, `files snapshots`, `files restore` on a throwaway host |
| Q5 | pgBackRest (quadlet), **built** | `backups.py` `db_lines`: the two S3 secrets as files, with the Bero entrypoint's conf (slice 6 of #149), non-secret `PGBACKREST_*` stay env | render tests; no secret in the db unit's env lines | archive-push, `db backup`, `db info`, `db restore` on the throwaway host |

Q1 and Q2 are the gate for the Bero staging test of slice 6/7/8 and for the prod cutover (question 1);
Q3 to Q5 are the same work as slices 3, 4 and the pgBackRest one on compose hosts, and can follow
or interleave. Hand-tests need a Fedora CoreOS host: Q1 on a throwaway droplet, the rest on that
droplet or Bero staging.

### Questions for the maintainer

1. **Does the prod move to Fedora CoreOS wait for Q1 and Q2?** Recommendation: yes, and for the Bero
   slices that move `POSTGRES_PASSWORD` and `DJANGO_SECRET_KEY` to files (7 and 8). Cutting over first
   and changing the compose file and secrets afterwards means two migrations of the same host, and
   prod on compose would be ahead of prod on Fedora CoreOS. Q1 and Q2 are two small PRs. It does not
   need to wait for Q3 to Q5 (dk-owned, exposed on compose prod today too). Cost: the cutover moves
   later.
2. **File mode and owner defaults.** Recommendation: none (root, 0444, as compose); the long form
   (`uid`, `gid`, `mode`) is the project's opt-in; dk sets them for its own secrets. Cost: any
   process in that container can read the file, as on compose.
3. **Optional secrets.** Recommendation: the existing convention (absent from `credentials.yaml`,
   defined empty in `info.yaml` `env:`); no new setting. Cost: a quadlet env can't say "present
   but empty" as a compose env can.
4. **`file:` sources.** Recommendation: refuse on a rendered host. Cost: a project that uses `file:`
   for a non-secret file needs a config mount instead.
5. **Derived secrets** (restic's AWS credentials file is two credentials in an INI): **decided at Q4:
   `secrets push` composes it** (see Q4 status: why, how, rotation).
6. **Who hand-tests**, and where: recommendation, a throwaway droplet for Q1 (cheap, destroyed
   after) rather than Bero staging, which stays for the Bero slices.

## Migration

No flag day. The helper accepts `<NAME>` or `<NAME>_FILE` (failing if both are set), so a project can
move one secret and one service at a time. #149 names the database password and the app secret key
as the first ones; in this order by what a leak costs: the pgBackRest write key (new anyway),
`POSTGRES_PASSWORD` and `DJANGO_SECRET_KEY`, the DB passwords, the OAuth, SMTP and VAPID keys,
the Zabbix PSK, restic. Each step recreates the affected containers on the next `up`. The helper
ships in the base images first; compose changes follow, project by project.

## Cost

More compose per credential (a `secrets:` entry, a service line, a `_FILE` variable); a shim in
every image we build; a rotated secret still recreates its containers; and a check that has to be
rewritten. In return, a credential isn't printed by `docker inspect` and the same compose file works
with `.env`, files, or another orchestrator.

## Verify before building

Status after the 2026-12-02 spike (local `docker compose`, dummy values; Docker 29.8.2, Compose 5.6.0):

1. Compose version: environment-sourced secrets work on 5.6.0 (tested); the release notes put the
   feature in v2.6.1. **Not tested** on an old release, and not checked what the existing hosts have.
2. Each consumer reads its file without exporting it: **Postgres done** (stock image, nothing left in
   the environment), **Zabbix agent done** (`ZBX_TLSPSKFILE`), **restic done**, **Django's helper and
   the two common libraries done** (above). **Not tested**: a real Django settings module, a worker,
   Metabase, Caddy, the Bero `01-init.sh`.
3. `up --dry-run` refuses for an unset source: **done**, with the empty-value gap noted above.
4. A secret's value isn't in `docker inspect` or `docker compose config`: **done** (locally). In logs, and
   end to end on a real stack: **not tested**.
5. `podman inspect` for `type=env` Podman secrets: **done** (masked, but the value is in
   `/proc/<pid>/environ`; see [Quadlet hosts](#quadlet-hosts-fedora-coreos)).

## Open questions

1. **Scope of the first step**: pgBackRest only, or the pgBackRest write key plus the two highest-value
   credentials (`POSTGRES_PASSWORD`, `DJANGO_SECRET_KEY`) in the same change to the Bero base?
   Recommendation: pgBackRest alone first (it is new work and dk-owned), then `POSTGRES_PASSWORD`
   (a one-line change, no app code), then `DJANGO_SECRET_KEY` with the helper. Together they make
   one Bero release that is harder to hand-test and roll back; apart, each costs a Bero release.
2. **Where the helper lives**: one settings module in the Bero base that projects import, or copied
   into each project?
   Recommendation: one module in the Bero base (about twenty lines, tested here), projects import it;
   copies drift. It costs the projects that aren't on Bero a copy.
3. **Services we don't build** (Metabase, Caddy): accept the exposure until upstream reads files, or
   put a small reader in front of them (a wrapper that exports, with the weaker guarantee above)?
   Recommendation: accept it and record it as an open exposure; not tested whether either reads files.
   A wrapper hides it from `docker inspect` only, and costs a custom image per service.
4. **Who edits the project repos and the Bero base** (the entrypoint, `compose.yaml`, settings, the
   helper)? Agents here don't edit consumer projects, so every slice after dk's own needs an owner and
   a hand-test. Recommendation: the maintainer for the Bero base (one place, then a version bump),
   each project's owner for its own settings and `db` image.

## Slice 9: optional secrets (`x-dk-optional`)

Bero's slice 9 (draft bero PR #2061) declares five compose secrets that most envs do not have a value
for: `django_db_password`, `metabase_db_password`, `smtp_pass`, `google_client_secret`, `vapid_private_key`
(source variables `DJANGO_DB_PASSWORD`, `METABASE_DB_PASSWORD`, `SMTP_PASS`, `GOOGLE_CLIENT_SECRET`,
`VAPID_PRIVATE_KEY`). Until now dk refused an env that had no credential for a declared secret
(`dk <env> up`, `check`, `secrets push`, `host create`), so every such env needed five empty lines in
`info.yaml env:`. The two required ones (`POSTGRES_PASSWORD`, `DJANGO_SECRET_KEY`) must keep being refused.

**The marker.** The base marks a secret optional with a compose extension key on the secret itself:

```yaml
secrets:
  smtp_pass:
    environment: SMTP_PASS
    x-dk-optional: true      # the boolean true; nothing looser counts
```

Chosen over a list in `tooling.yaml` because the knowledge stays next to the declaration (adding a secret
means writing one place, and a project cannot list a secret that does not exist or forget to list one it
added), and it needs no new tooling setting. Compose accepts `x-` keys on a secret.

What dk does with it:

| | marked, credential present (non-empty) | marked, no credential | not marked, no credential |
| --- | --- | --- | --- |
| compose `up` (and every compose run from a dk context) | secret file with the value | dk defines `SMTP_PASS` empty in the env it runs compose with: an empty secret file, app reads empty as "off" | refused (`up` preflight, `check`) |
| quadlet render, `secrets push`, `host create` | `Secret=…,type=mount` as for any compose secret (`uid`/`gid`/`mode` passed through) | no mount, no Podman secret, not in the manifest | refused (the render says the source is neither a credential nor defined empty) |

- A value the operator exports in their shell is not shadowed by the empty default; a credential is not either.
- An empty credential value on **compose** means off (compose mounts an empty file). On a **quadlet** host
  an empty value is not "off": Podman cannot hold an empty secret, and the render only knows credential
  names (it does not decrypt). Remove the key from `credentials.yaml`, re-render, commit; the message from
  `secrets push` says so. A value in `info.yaml env:` for a credential-shaped source is still refused (it is committed).
- `docker compose config --format json` drops `x-` keys once it interpolates (`--no-interpolate` keeps
  them), so `resolve_compose` puts the marker back on the resolved secrets from the declared config (one extra
  `docker compose config` call, only for a file that has secrets). Code: `catalpa_tooling/optional_secrets.py`.

**The Bero side (text for the maintainer; dk does not edit the Bero repo).** In the base `compose.yaml`,
add `x-dk-optional: true` under each of the five top-level secrets `django_db_password`,
`metabase_db_password`, `smtp_pass`, `google_client_secret`, `vapid_private_key`, and leave
`postgres_password` and `django_secret_key` without it. The five empty lines in project `.env` files are then
unnecessary (harmless if present: an empty value in `info.yaml env:` still means off, and in `.env` it is
just a defined empty variable). The app side already has to treat an empty or missing file as "off".

**Other notes checked for slice 9, no code needed.**

- Quadlet mode of the DB role-password secrets: dk renders a `Secret=<name>,type=mount,target=…` line and
  appends `uid=`, `gid=`, `mode=` only when the compose long form sets them (tests:
  `test_db_role_password_mount_passes_uid_gid_and_adds_no_mode`, `test_long_form_options_and_relative_target`).
  With no `mode`, Podman's default applies (0444 on a real Fedora CoreOS host, seen for `postgres_password`),
  so `django_db_password` and `metabase_db_password` come out world-readable inside the container unless the
  base sets `mode: 0400` (or 0440 with a `gid`). The Bero init script reads them as `postgres`, so a long-form
  entry with `uid: "999"`, `gid: "999"`, `mode: "0400"` works and is passed through. dk applies a default mode
  only to the pgBackRest S3 pair (0400). Not run on a real host for the two role secrets.
- Not run on a real host: the optional marker on compose (`up` with all five unset) and on Fedora CoreOS
  (render, `secrets push`, `host create`). Tested with unit tests and real `docker compose config`.

**Hand-tested on 2026-12-07** (Bero 2e9f914d, this marker at 67f0fa3): a compose host built at slice 8 with only the required secrets moved to slice 9 with `dk <env>` and was not refused; a fresh Fedora CoreOS host rendered nothing for `smtp_pass`, `google_client_secret` and `vapid_private_key`, and mounted `django_db_password` and `metabase_db_password` only because the credentials had them. Full results: "Final hand-test of slices 6 to 9" in [M8_SECRETS_AS_FILES.md](https://github.com/catalpainternational/catalpa-workspace-tooling/blob/v2.0.0/docs/M8_SECRETS_AS_FILES.md). Two things the hand-test found: a credential that changes from empty to a value does not recreate a running container (`up --force-recreate`), and on a fresh compose host `db` restart-loops until a stanza exists, so create it before `migrate`. This supersedes "not run on a real host" above for the marker.
