# Sensitive values off `Config.Env` on compose hosts (design draft)

Status: draft for review, nothing built. The "to confirm" items were run as a spike on 2026-12-02
(results below; what could not be tested is marked). Tracks catalpa-workspace-tooling#149 (pass secrets to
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
secrets; I didn't test whether it shows `type=env` secrets).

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

Not tested: Metabase and Caddy reading files; `podman inspect` for `type=env` secrets (the quadlet
side); a secret's value in logs; any of it on a real host.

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
  password is in no process's environment (tested, above). No shim needed. The Bero base's own
  `01-init.sh` (which creates the app and Metabase roles from `DJANGO_DB_PASSWORD` and
  `METABASE_DB_PASSWORD`) is project-side and wasn't tested: it must read files too.
- **pgBackRest**: a config file written into the container at start from the secret files
  ([PGBACKREST_ENV.md](PGBACKREST_ENV.md)), so it never enters an environment.
- **Metabase, Caddy and other images we don't build**: unverified whether they read `_FILE`
  (Metabase) or a file placeholder (Caddy's `{file./run/secrets/x}`). Until they do, their
  credentials stay in the environment, and it is recorded as an open exposure rather than hidden
  by a shim.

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
today. `required_secret_problems` lives in `fcos/render.py`, where rendered hosts use it too.

**Zabbix and restic on rendered compose hosts (M7, catalpa-workspace-tooling#260 and #261).** The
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

**Partner.** Plain Docker secrets: leave the sources in `.env`, or point each secret at a file
with an override. Nothing in it needs dk.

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
5. `podman inspect` for `type=env` Podman secrets: **not tested**.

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
