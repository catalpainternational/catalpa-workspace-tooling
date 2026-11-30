# Sensitive values off `Config.Env` on compose hosts (design draft)

Status: draft for review, nothing built. The goal is that no credential on a compose host shows in
`docker inspect`. It starts from [PGBACKREST_ENV.md](PGBACKREST_ENV.md), which needs the pattern,
and applies to every project, since all of them put credentials in `environment:`.

## Problem

Whatever is in a service's `environment:` is in the container's `Config.Env`, which
`docker inspect` prints to anyone with docker access (root and the `docker` group). Compose hosts
do this for every credential. In tvi's Bero base (`bero/docker/compose.yaml` and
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
| Secret's source variable **unset** | `docker compose up` refuses (`required by secret … is not set`); `docker compose config -q` doesn't |
| Secret's source variable set but **empty** | container starts; the secret isn't mounted (no `/run/secrets`) |

Not tested: the Compose version on our Ubuntu hosts, and the oldest version that supports the
`environment:` source.

## Design

**Secrets are Compose secrets; the service reads a file.** Each credential is declared under
top-level `secrets:` (source: an environment variable, or a file) and listed on the services that
need it. The service gets a non-secret `<NAME>_FILE=/run/secrets/<name>`. This is the convention
the official Postgres image already follows for `POSTGRES_PASSWORD_FILE` (I'm fairly sure; to
confirm), so it also fits other tooling a partner may bring.

**One shim per image reads the files.** The image's entrypoint, before anything else, sets
`<NAME>` from the file for every `<NAME>_FILE` that is set, and fails if both are set. Django,
`migrate`, the workers and the Postgres wrapper (which already is a project-owned entrypoint) get
it from the Bero base. The value is then in the process environment (visible to root through
`/proc`) but not in `Config.Env`, and `docker exec <c> env` doesn't show it. Images we don't build
(Metabase, Caddy) need their own support or a one-line `entrypoint:` override; I haven't checked
whether Metabase supports `_FILE`, or Caddy's `{file./run/secrets/x}`.

A value an entrypoint exports is **not** inherited by `docker exec`, which starts from the container's
configured environment. Where a tool is started by `exec` (pgBackRest in the backup units),
the secret has to be a file the tool reads itself: [PGBACKREST_ENV.md](PGBACKREST_ENV.md) writes it
into `conf.d` at start.

**Required and optional.** A required credential keeps the project's principle that plain compose
refuses without it: an unset source variable stops `up` (tested). An optional one
(`GOOGLE_CLIENT_SECRET`, `SMTP_PASS`) needs its variable *defined*, empty when the feature is off:
it isn't mounted, the shim finds no file, and the feature stays off. dk supplies the empty value;
a partner lists them in `.env` (a `.env.example` goes with the project).

**dk's part.** dk already puts the decrypted credentials in the process environment it runs compose
with. That stays: they are now the *source variables* of the secrets, not container variables.
Two things change: it must define every declared secret source (empty when off), and `check`'s
rule ("resolve without this credential and expect compose to refuse", `required_secret_problems`) no
longer works, because `config` doesn't refuse for a missing secret source (tested); the probe has
to become `up --dry-run` or a check of the resolved `secrets:` instead.

**Zabbix and restic on rendered compose hosts (M7, catalpa-workspace-tooling#260 and #261).** The agent's `--env-file` puts the PSK
in `Config.Env`. The agent image takes a PSK file (`ZBX_TLSPSKFILE`; to confirm), so the pushed
`zabbix-agent2.secret.env` could become a pushed `zabbix-agent2.psk` mounted read-only, with only the
non-secret identity in the env file. Restic reads `RESTIC_PASSWORD_FILE` and `RESTIC_REPOSITORY_FILE`
(documented, to confirm) but the S3 keys are variables, so the units would need a shared
credentials file for them; the container is transient, so I'd do it last.

**Partner.** Plain Docker secrets: leave the sources in `.env`, or point each secret at a file
with an override. Nothing in it needs dk.

## Migration

No flag day. The shim accepts `<NAME>` or `<NAME>_FILE`, so a project can move one secret and one
service at a time, in this order by what a leak costs: the pgBackRest write key (new anyway),
`POSTGRES_PASSWORD` and `DJANGO_SECRET_KEY`, the DB passwords, the OAuth, SMTP and VAPID keys,
the Zabbix PSK, restic. Each step recreates the affected containers on the next `up`. The
shim ships in the base images first; compose changes follow, project by project.

## Cost

More compose per credential (a `secrets:` entry, a service line, a `_FILE` variable); a shim in
every image we build; a rotated secret still recreates its containers; and a check that has to be
rewritten. In return, a credential isn't printed by `docker inspect` and the same compose file works
with `.env`, files, or another orchestrator.

## Verify before building

1. Compose version on each host type, and the first version with `environment:`-sourced secrets.
2. The shim with Django, Postgres (init scripts included), a worker, Metabase and Caddy.
3. `up --dry-run` (or another probe) refuses for a missing secret source, for `check`.
4. A secret's value isn't in `docker inspect`, `docker compose config` (dk already refuses
   the compose verbs), or logs, end to end on one real stack.
5. Whether `podman inspect` hides `type=env` Podman secrets on the quadlet side.

## Open questions

1. **Scope of the first step**: pgBackRest only, or the pgBackRest write key plus the two highest-value
   credentials (`POSTGRES_PASSWORD`, `DJANGO_SECRET_KEY`) in the same change to the Bero base?
2. **Where the shim lives**: copied into each project's images, or one shared file in the Bero base
   that other projects include?
3. **Image-less services** (Metabase, Caddy): override `entrypoint:` in compose, or rely on upstream
   `_FILE` support where it exists?
