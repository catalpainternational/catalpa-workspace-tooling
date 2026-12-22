# The db image init library

Part of the catalpa db image ([`images/db/`](../images/db/README.md), contract in
[DB_IMAGE_CONTRACT.md](DB_IMAGE_CONTRACT.md)); issue [#391](https://github.com/catalpainternational/catalpa-workspace-tooling/issues/391).
Library version **1** (`CATALPA_DB_INIT_LIB=1`, label `io.catalpa.db.init-lib=1`, `catalpa-db --version` prints `1`).

Every project's `01-init.sh` creates roles, databases, extensions and grants, and each does it a little differently
(some paste values into SQL, one defaults the `zabbix` password). The library is the common part. The image runs
no init by itself: a project puts its own script in `/docker-entrypoint-initdb.d/` and calls the functions.

```bash
#!/usr/bin/env bash
set -euo pipefail
. /usr/local/lib/catalpa-db/init.sh

catalpa_create_role "$APP_USER" --login --secret-file /run/secrets/app_password
catalpa_create_database "$APP_DB" "$APP_USER" --extensions pg_trgm
catalpa_grant_app_all "$APP_DB" "$APP_USER"
```

`chmod +x` the script (the stock entrypoint runs an executable file as a child and *sources* a non-executable one).
Three complete examples are in [`images/db/examples/`](../images/db/examples/): an owner model with a reporting
database (`owner-model.sh`), a grant-ALL app database (`grant-all.sh`), and app + reporting + monitoring with
cross-database reads (`cross-db.sh`). The same functions run from a shell: `docker exec db catalpa-db create-role ...`
(dash for underscore, no `catalpa_` prefix). Both work as root (`docker exec` default) and in a container started
with `user: postgres`.

## Conventions

- **Socket only, as the superuser.** psql connects over the unix socket as `${POSTGRES_USER:-postgres}`. (A restore
  script run with `docker exec` therefore needs the socket to accept the superuser: the image's `pg_hba.conf` does.)
- **No value is pasted into SQL.** Names reach SQL as psql variables (`:"x"` identifier, `:'x'` literal), so a name with a
  space, a quote or an `=` is handled correctly (the database name is passed to psql as a quoted `dbname=...`
  connection string). Names must be non-empty and at most 63 **bytes** (Postgres would silently truncate longer
  ones); role names must not start with `pg_`.
- **Idempotent.** Re-running any function is safe. `create_role` re-applies the password every time, on purpose: run
  again after a restore or a rotation, it sets the role to the current secret.
- **Failure exits** (it does not `return`: the functions are meant to stop an init script) with a message
  `catalpa-db: <function>: <what>` on stderr and a code: **64** usage (bad flag, empty or invalid name, no password
  source, a `--password-env` name the library cannot read), **65** secret problem (missing, not a regular file,
  unreadable, empty, CR, BOM, several lines, two sources), **66** database problem (psql refused, role/database/extension
  not there, owner mismatch). 64 and 65 mean the same as in `pgbackrest-secret-conf`; its 66 is "could not write the
  output", here it is "the database said no". The exit ends the calling script even when the call sits in an `if` or
  after `||` (a function cannot be "tried"), and under `set -e` as well; do not call one inside `$(...)`, where it
  would only end the subshell. The exception is `table_exists`, meant for `if`: it **returns** 1 for "no" and exits
  only on a real error (66).
- **A failed init-time call aborts the init, and so the container, with a non-zero exit** (tested). It does **not**
  make the problem go away on the next start: the data directory already exists, so the stock entrypoint prints
  "Skipping initialization" and the database comes up, without the roles or databases the init did not get to (tested).
  After a failed first start, **remove the volume** (`docker compose down -v` for that project's db volume), fix the
  cause and start again. Do not rely on a restart policy to retry the init.
- **Secrets** (below).

## Functions

`catalpa_create_role NAME [--login|--nologin] [--createdb] [--member-of ROLE]... (--secret-file PATH | --password-env VAR | --no-password)`
: Creates the role if absent (LOGIN unless `--nologin`), then applies the flags given (flags not given are left
  alone on an existing role), then the password. One password source is required; a role that deliberately has none says
  `--no-password` (a login role with no source exits 64, which replaces the old `zabbix` default password).
  `--no-password` on a role that already exists **keeps its old password**; it does not clear it.
  `--secret-file` plus `--password-env` exits 65. There is no flag for SUPERUSER, and `--member-of` refuses a
  superuser role (64: membership would let the new role `SET ROLE` to it) or a missing role (66); both are checked
  **before** anything is created, so a refused call leaves no role behind. `--password-env` is for projects that
  still pass the password as a variable: it stays visible in the container's `/proc/<pid>/environ` (the library prints
  a warning and adds no copy). It goes away in contract 2. `PGPASSWORD`, `POSTGRES_PASSWORD`, `PGHOST`, `PGHOSTADDR`,
  `PGSERVICE` and `PGPASSFILE` are refused as sources (64): the library removes them from psql's environment, so the
  value would arrive empty. A `--secret-file` must be a regular file (a symlink to one, as in `/run/secrets`, is fine;
  `/dev/stdin` or `<(...)` is refused with 65).

`catalpa_set_password ROLE (--secret-file PATH | --password-env VAR)`
: The password part alone, for a running cluster (after a restore or a rotation). 66 if the role does not exist.

`catalpa_create_database NAME OWNER [--extensions a,b,c]`
: The owner role must exist (66). Creates the database if absent. An existing database with another owner is refused (66,
  names both, nothing changed). Each extension is checked for availability **before anything is created** (66 naming it;
  the plain image has no PostGIS), then created with `CREATE EXTENSION IF NOT EXISTS` as the superuser, so the extension
  objects belong to `postgres`. `template1` is never touched, and there is no encoding or template flag in version 1.

`catalpa_grant_app_all DB ROLE`
: Everything on the database and the `public` schema, on the tables and sequences that exist now, and (default
  privileges) on those the superuser creates later (the restore-as-postgres case). Same effect as the statements `dk`
  runs after a restore.

`catalpa_grant_readonly DB --owner OWNER --to ROLE [--if-role-exists]`
: `CONNECT`, `USAGE` on `public`, `SELECT` on the existing tables, views and materialised views, and default `SELECT`
  for objects OWNER creates later (`ALTER DEFAULT PRIVILEGES FOR ROLE OWNER`, run as the superuser, so it needs neither
  OWNER's login nor a `pg_hba` rule). Objects that someone else creates later are not covered (those that already exist are). A missing reader exits 66, or
  with `--if-role-exists` prints `skipping: ...` and returns 0.

`catalpa_psql DB` and `catalpa_table_exists DB TABLE`
: The escape hatch for what stays project code: SQL on stdin as the superuser with the same log guards, and a yes/no
  (exit 0/1, 66 if the database cannot be queried) for a table in `public`.

`catalpa_check_secret_file PATH LABEL`
: Checks a secret file (exists, readable by the current user, not empty, no CR, no BOM, one line) and returns nothing.
  The path may hold only `A-Za-z0-9_./-` (it goes into a psql backtick command).

`catalpa_describe`
: A sorted, read-only summary: roles (flags and memberships, never a password or hash), databases (owner, encoding,
  collation, ACL), and per database its extensions, schemas, default ACLs and relations with their ACLs. Diff two of
  them to compare an old init with a new one on throwaway volumes. The tests compare it with golden files.

## How secrets stay out of environments, argv and logs

The value goes file → `cat` (argv holds only the path) → psql's own memory (`\set pw` with a backtick command) → the
socket. No shell variable keeps it, it is never exported, never in a psql `-v` argument. Each psql session starts
with `SET log_statement = 'none'`, `log_min_duration_statement = -1`, `log_min_duration_sample = -1`,
`log_statement_sample_rate = 0`, `log_transaction_sample_rate = 0`, `log_min_error_statement = panic` and
`pg_stat_statements.track_utility = off`, so the `ALTER ROLE ... PASSWORD` statement is not logged (whichever way the
server logs: every statement, durations, sampled), an error does not echo it, and `pg_stat_statements` does not keep
it. Before the `ALTER ROLE` the library refuses to send an empty value (it would clear the password): the check
fails the statement stream with `empty password value`, which surfaces as exit 66 (psql cannot choose its own exit
code); the normal checks already catch empty files and variables with 65, so this is a backstop. The stock entrypoint exports the superuser password
(`PGPASSWORD`, `POSTGRES_PASSWORD`) to init scripts; the psql the library starts, and what psql runs, gets neither.

## What is tested, and what is not

`images/db/tests/test-init-lib.sh` (CI: PG 17 and 18, amd64 and arm64) runs 216 checks on a throwaway container:
every function; each refusal and its exit code; passwords containing `' " $ \`, a space and a backtick (and a scram login
with each over TCP); re-runs; the three examples against golden `describe` files; an init-time failure; root and
`--user postgres`.

The secret checks each have a **planted** run that must see a deliberately placed sentinel, to show the check can
fail: the environment and argv samplers (each of the two samplers must find its own planted process), a second copy of
a `--password-env` variable in one process, the log check (a statement carrying it is found), and
`pg_stat_statements` (a statement carrying it in a comment is found). They were also proven against deliberately
broken libraries (a leaked environment variable, a secret on a psql command line, the sampled-log guards removed,
`track_utility` left on): each broke the checks it should.

**Sampling is not proof.** The environment and argv checks sample `/proc` quickly while the library runs; a process
that lives for less than a sampling interval could be missed. A process environment can only be read by the same OS
user (the container has no `CAP_SYS_PTRACE`), so the test runs one sampler per user.

Not verified: the PostGIS flavour (it does not exist yet; `--extensions postgis` is refused on the plain image and
tested only as that refusal); Podman or FCOS; a project's real init (the examples are modelled on the projects, not
run against them: each project should diff `describe` on throwaway volumes before adopting, see the plan); any
non-socket connection (`PSQL_HOST` in Bero's script is not supported); Alpine (the library is bash on Debian);
`log_statement` and the sampling settings are tested via a conf.d drop-in only; behaviour when the server has
`password_encryption = md5`; other extensions or tools that record statements (an `auto_explain`, a pooler, a log
shipper reading the container output are not the library's to guard).
