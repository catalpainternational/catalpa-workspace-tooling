# Handing a project over: what works without dk

For a project whose repository goes to someone who keeps some, all or none of our tooling. This
describes what is true in 2.0. The designs behind the gaps are linked at the end.

## Plain `docker compose`, no dk

The compose file runs the stack without dk. It refuses to start without the required secrets and
says which ones are missing (`${KEY:?KEY must be set}`), so you supply them, in the shell or a `.env`.
What dk adds on top comes from `docker/envs/<env>/info.yaml`: the env's origins, the image registry
and tag, the compose project name. dk feeds those to compose; without dk you set the same variables
yourself. There is no export command for them yet.

The credentials are in `credentials.yaml`, encrypted with SOPS for our keys. A new owner re-encrypts
them to their own, or keeps the values elsewhere.

## Host files, with or without dk

An env with `render: true` has its host files committed under `docker/envs/<env>/generated/compose/`:

| Part | Where it comes from | Without dk |
|---|---|---|
| Backup units, timers and scripts | `backups:` and `ops.systemd_units` | `sh install.sh` on the host |
| Zabbix agent (unit, userparameters, env keys) | `monitoring: zabbix` | `sh install.sh`; the env file is replaced whole, so a key only the host has is removed |
| Storage directories | `storage.volumes` | `sh install.sh` makes missing path-only directories |
| Secret files (`*.secret.env`, the Zabbix `zabbix-agent2.psk`, and restic's `restic-secrets/` directory) | `credentials.yaml` | create each from its `secrets/*.example`, with the owner and mode it says (the PSK file: `chown 0:1995`, `chmod 0640`; restic's files: root, 0600) |

Every part is a separate set of files, so a partner can keep monitoring and drop backups by deleting
`monitoring:` and rendering again, or by not installing those files. `README.md` in the render
directory lists every file, its destination and mode. `DESTDIR=/some/dir sh install.sh` installs under a
directory instead, to look first. The files hold no secrets.

## What still needs dk

- **pgBackRest, the database backup.** Its repository settings and WAL archiving are written by dk,
  into Docker volumes the database mounts, each time the stack is deployed. The rendered units run
  the backups, not that configuration, so without dk the database has to be configured by hand or its
  backups have nothing to run against. Restic (media) has no such dependency.
- **Writing the secret files from the encrypted credentials** (`dk <env> secrets push`). By hand, from the
  examples.
- **Removing files a later render drops** (`dk <env> apply`); `install.sh` only adds and updates.
- **Creating the host** (`host create`: droplet, volumes, DNS), which is DigitalOcean-specific.

### restic's secret files

restic's credentials are **files, never environment variables** (#149, slice 4). Without dk, create a
root-only directory on the host and four files in it (the backup script mounts the directory read-only into
the restic container, at `/run/secrets`):

```sh
install -d -m 0700 -o root -g root /etc/<project>/restic-secrets      # the path is RESTIC_SECRETS_DIR in env/restic-files-backup.env
# then, as root, each file mode 0600 (the render's secrets/<name>.example shows the shape):
#   restic_repository   the repository URL, e.g. s3:sgp1.digitaloceanspaces.com/bucket/path  (the value alone)
#   restic_password     the repository password (the value alone; a trailing newline is fine, a comment is not)
#   aws_credentials     S3 repositories only:  [default] / aws_access_key_id = ... / aws_secret_access_key = ...
#                       (+ aws_session_token = ... for temporary credentials)
#   region.env          one line, AWS_DEFAULT_REGION=sgp1 (not secret; only if the repository needs a region)
```

A repository that is not S3 (`rest:`, `sftp:`, a local path) has no `aws_credentials`. The files must
exist before the backup timer runs: the script stops with "…is missing or empty" otherwise. Rotating a key is
rewriting `aws_credentials`; the next run reads it.

## What the files do not do

The pgBackRest stanza (and the Zabbix agent's TLS identity, which is not secret) still travel in `*.secret.env` files that become
container environment, which anyone with docker access, or an infostealer reading process environments, can read
(#149). restic's secrets and the Zabbix PSK no longer do; pgBackRest is the remaining compose slice.

## How the render behaves

`render: true` is opt-in per env, in `info.yaml`. These rules came out of the design of the rendered
compose host (M7), whose full text is in [the 2.0.0 tag](https://github.com/catalpainternational/catalpa-workspace-tooling/blob/v2.0.0/docs/M7_COMPOSE_RENDER.md):

- **`apply` installs only committed files**, so `check` and `diff` never see a secret value; the values
  go in separately with `dk <env> secrets push`.
- **The Zabbix env file is replaced whole**, not merged, because a key only the host had was invisible
  to `diff`. A project that needs another `ZBX_*` setting puts it under `env:` in `info.yaml`.
- **A feature the render drops takes its files with it**, including the pushed `*.secret.env`; they are
  rebuilt from the credentials if the feature returns.
- **`apply` never touches app containers.** It restarts the Zabbix agent unit and changed timers, and
  lists them in `--dry-run`.
- **A stale render:** a bare `dk <env>` warns and deploys; `apply` and `secrets push` refuse.
- **No `--adopt` mode:** `diff` shows what the first `apply` replaces, with secrets redacted.

## Designs behind the gaps

- [PGBACKREST_ENV.md](PGBACKREST_ENV.md): pgBackRest configured by environment variables and a secret
  file, so the database no longer depends on dk for it.
- [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md): credentials as files the application reads (#149).
