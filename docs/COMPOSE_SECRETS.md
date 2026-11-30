# Sensitive values off `Config.Env` on compose hosts (design draft)

Status: draft for review, nothing built. Tracks catalpa-workspace-tooling#149 (pass secrets to
containers as files, not environment variables). The goal is that no credential on a compose host
can be read from a container's environment: not from `docker inspect`, and not from
`/proc/<pid>/environ`. It starts from [PGBACKREST_ENV.md](PGBACKREST_ENV.md), which needs the pattern,
and applies to every project, since all of them put credentials in `environment:`.

## Problem

Whatever is in a service's `environment:` is in the container's `Config.Env`, which
`docker inspect` prints to anyone with docker access (root and the `docker` group), and in the
`/proc/<pid>/environ` of every process that inherits it. #149 records why this matters: the
2026-10-26 staging compromise ran an infostealer that collected process environments (I haven't
read the incident write-up). Compose hosts do this for every credential. In tvi's Bero base (`bero/docker/compose.yaml` and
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

Not tested: the Compose version on our Ubuntu hosts, and the oldest version that supports the
`environment:` source.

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
  the catch; each needs checking. This lives in the Bero base and in each project's settings.
- **Postgres**: the official image supports `POSTGRES_PASSWORD_FILE` (I'm fairly sure). To confirm:
  whether the password is left in the server process's environment after initialisation.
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
secret source (tested); the probe has to become `up --dry-run` or a check of the resolved
`secrets:` instead.

**Zabbix and restic on rendered compose hosts (M7, catalpa-workspace-tooling#260 and #261).** The
agent's `--env-file` puts the PSK in its `Config.Env` and process environment. The agent image takes
a PSK file (`ZBX_TLSPSKFILE`; to confirm), so the pushed `zabbix-agent2.secret.env` could become a
pushed `zabbix-agent2.psk` mounted read-only, with only the non-secret identity in the env file.
Restic reads `RESTIC_PASSWORD_FILE` and `RESTIC_REPOSITORY_FILE` (documented, to confirm) but the
S3 keys are variables, so the units would need a shared credentials file for them; the container is
transient, so I'd do it last.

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

1. Compose version on each host type, and the first version with `environment:`-sourced secrets.
2. Each consumer reads its file without exporting it: Django (and the libraries it uses), Postgres
   (init scripts included, and the server process's environment afterwards), a worker, Metabase,
   Caddy. Check `/proc/<pid>/environ` for each, not only `docker inspect`.
3. `up --dry-run` (or another probe) refuses for a missing secret source, for `check`.
4. A secret's value isn't in `docker inspect`, `docker compose config` (dk already refuses
   the compose verbs), or logs, end to end on one real stack.
5. Whether `podman inspect` hides `type=env` Podman secrets on the quadlet side.

## Open questions

1. **Scope of the first step**: pgBackRest only, or the pgBackRest write key plus the two highest-value
   credentials (`POSTGRES_PASSWORD`, `DJANGO_SECRET_KEY`) in the same change to the Bero base?
2. **Where the helper lives**: one settings module in the Bero base that projects import, or copied
   into each project?
3. **Services we don't build** (Metabase, Caddy): accept the exposure until upstream reads files, or
   put a small reader in front of them (a wrapper that exports, with the weaker guarantee above)?
