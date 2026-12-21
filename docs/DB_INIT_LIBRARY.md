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
  space or a quote is quoted correctly. Names must be non-empty and at most 63 bytes (Postgres would silently
  truncate longer ones); role names must not start with `pg_`.
- **Idempotent.** Re-running any function is safe. `create_role` re-applies the password every time, on purpose: run
  again after a restore or a rotation, it sets the role to the current secret.
- **Failure exits** (it does not `return`: the functions are meant to stop an init script) with a message
  `catalpa-db: <function>: <what>` on stderr and a code: **64** usage (bad flag, empty or invalid name, no password
  source), **65** secret problem (missing, unreadable, empty, CR, BOM, several lines, two sources), **66** database
  problem (psql refused, role/database/extension not there, owner mismatch). 64 and 65 mean the same as in
  `pgbackrest-secret-conf`; its 66 is "could not write the output", here it is "the database said no". Do not call a
  function inside `$(...)` or an `if`: the exit would only end the subshell.
- **Init-time failure aborts the init**, and so the container, with a non-zero exit (tested): no half-initialised
  database that looks healthy.
- **Secrets** (below).

## Functions

`catalpa_create_role NAME [--login|--nologin] [--createdb] [--member-of ROLE]... (--secret-file PATH | --password-env VAR | --no-password)`
: Creates the role if absent (LOGIN unless `--nologin`), then applies the flags given (flags not given are left
  alone on an existing role), then the password. One password source is required; a role that deliberately has none says
  `--no-password` (a login role with no source exits 64, which replaces the old `zabbix` default password).
  `--secret-file` plus `--password-env` exits 65. There is no flag for SUPERUSER. `--password-env` is for projects that
  still pass the password as a variable: it stays visible in the container's `/proc/<pid>/environ` (the library prints
  a warning and adds no copy). It goes away in contract 2.

`catalpa_set_password ROLE (--secret-file PATH | --password-env VAR)`
: The password part alone, for a running cluster (after a restore or a rotation). 66 if the role does not exist.

`catalpa_create_database NAME OWNER [--extensions a,b,c]`
: The owner role must exist (66). Creates the database if absent. An existing database with another owner is refused (66,
  names both, nothing changed). Each extension is checked for availability **before anything is created** (66 naming it;
  the plain image has no PostGIS), then created with `CREATE EXTENSION IF NOT EXISTS` as the superuser, so the extension
  objects belong to `postgres`. `template1` is never touched, and there is no encoding or template flag in version 1.

`catalpa_grant_app_all DB ROLE`
: Everything on the database and the `public` schema, plus default privileges on tables and sequences that the
  superuser creates later (the restore-as-postgres case). Same effect as the statements `dk` runs after a restore.

`catalpa_grant_readonly DB --owner OWNER --to ROLE [--if-role-exists]`
: `CONNECT`, `USAGE` on `public`, `SELECT` on the existing tables, views and materialised views, and default `SELECT`
  for objects OWNER creates later (`ALTER DEFAULT PRIVILEGES FOR ROLE OWNER`, run as the superuser, so it needs neither
  OWNER's login nor a `pg_hba` rule). Objects created by anyone else are not covered. A missing reader exits 66, or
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
socket. It is never in a shell variable that the library keeps, never exported, never in a psql `-v` argument. Each
psql session starts with `SET log_statement = 'none'`, `log_min_duration_statement = -1` and
`log_min_error_statement = panic`, so the `ALTER ROLE ... PASSWORD` statement is not logged even when the server logs
every statement, and an error does not echo it. The stock entrypoint exports the superuser password
(`PGPASSWORD`, `POSTGRES_PASSWORD`) to init scripts; the psql the library starts, and what psql runs, gets neither.

## What is tested, and what is not

`images/db/tests/test-init-lib.sh` (CI: PG 17 and 18, amd64 and arm64) runs 148 checks on a throwaway container:
every function; each refusal and its exit code; passwords containing `' " $ \`, a space and a backtick (and a scram login
with each over TCP); re-runs; the three examples against golden `describe` files; an init-time failure; root and
`--user postgres`.

The three secret checks each have a **planted** run that must see a deliberately placed sentinel, to show the check can
fail: the environment and argv sampler (a process that contains the sentinel is found), and the log check (a statement
carrying it is found). They were also proven against deliberately broken libraries (a leaked environment variable, a
secret on a psql command line, the log guards removed): each broke exactly the check it should.

**Sampling is not proof.** The environment and argv checks sample `/proc` quickly while the library runs; a process
that lives for less than a sampling interval could be missed. A process environment can only be read by the same OS
user (the container has no `CAP_SYS_PTRACE`), so the test runs one sampler per user.

Not verified: the PostGIS flavour (it does not exist yet; `--extensions postgis` is refused on the plain image and
tested only as that refusal); Podman or FCOS; a project's real init (the examples are modelled on the projects, not
run against them: each project should diff `describe` on throwaway volumes before adopting, see the plan); any
non-socket connection (`PSQL_HOST` in Bero's script is not supported); Alpine (the library is bash on Debian);
`log_statement` set in `postgresql.conf` is tested via a conf.d drop-in only; behaviour when the server has
`password_encryption = md5`.
