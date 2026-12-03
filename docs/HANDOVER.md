# Handing a project over: what works without dk

For a project whose repository goes to someone who keeps some, all or none of our tooling. This
describes what is true today. Designs that would change it are linked at the end; nothing in
them is built.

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
| Secret files (`*.secret.env`, and the Zabbix `zabbix-agent2.psk`) | `credentials.yaml` | create each from its `secrets/*.example`, with the owner and mode it says (the PSK file: `chown 0:1995`, `chmod 0640`) |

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

## What the files do not do

The secret files put credentials into the environment of the backup scripts and the Zabbix agent
container, which anyone with docker access, or an infostealer reading process environments, can
read (#149). Moving every compose credential to files is planned, not done.

## Designs behind the gaps

- `PGBACKREST_ENV.md`: pgBackRest configured by environment variables and a secret file, so the
  database no longer depends on dk for it.
- `COMPOSE_SECRETS.md`: credentials as files the application reads, for #149.
- [`M7_COMPOSE_RENDER.md`](M7_COMPOSE_RENDER.md): the rendered compose host this builds on.
