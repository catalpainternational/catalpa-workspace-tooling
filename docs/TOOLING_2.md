# Tooling 2.0: one set of env commands for every runtime

The design of tooling 2.0, released as `v2.0.0`. It starts from the Fedora CoreOS exploration (#182,
#201), which added a second way to run a stack: rootless Podman quadlets (`runtime: quadlet`) beside
Docker Compose on Ubuntu. 2.0 made the env commands the same whatever an env runs on. Each command
works differently underneath, according to the env's `info.yaml`. What a project changes to move is in
[UPGRADING_2.md](UPGRADING_2.md); what changed, release by release, is in the
[changelog](../CHANGELOG.md).

## Goal

`dk <env> …` means the same thing for a compose env on Ubuntu, a quadlet env on Fedora CoreOS,
and whatever comes next (for example quadlets on a minimal Debian). Where a command can't apply
to a runtime, dk refuses it with a hint saying what to use instead.

## The commands, grouped by what they act on

| Kind | Commands | In 2.0 |
|---|---|---|
| The running app | `ps`, `logs`, `exec`, `manage`, `start`/`stop`/`restart`, `db …`, `files …`, `fetch`, `transfer`, `secrets`, `info` | Same verbs and options on every runtime |
| Bringing the host up to date | bare `dk <env>` | Every runtime: compose `up -d`; quadlet: check the render is current, apply it, pull, restart what changed |
| Rendered host files | `render`, `check`, `diff`, `apply` | Plain env verbs, not under `fcos` |
| The host's life | `host create`, `provision`, `ignition`, `destroy`. On a `render: true` compose env, `storage ensure`, `zabbix install`, `db init` and `install-systemd` became rendered files applied by `apply` | Chosen by how the host is set up (`runtime`), not by command |
| Escape hatches | `compose …`, `docker …` | Explicit only: no implicit compose passthrough |

## Decisions

1. **A bare `dk <env>` brings the env up to date.** It's the command people use. On compose it
   stays `up -d`. On quadlet it checks that the committed render is
   current, applies it, pulls the images and restarts what changed. That also gives quadlet
   envs a way to deploy a new image under the same tag.
2. **No implicit compose passthrough.** `dk <env> up -d`, `dk <env> config`, etc. stop reaching
   compose; they're refused with a hint (`dk <env> compose up -d`). This frees `dk <env> <verb>`
   to be dk's own verbs. dk has few users, and most of them use a bare `dk <env>`.
3. **`render`/`check`/`diff`/`apply` are plain env verbs.** They're about a rendered host, not
   Fedora CoreOS. `dk <env> fcos …` remains as a deprecated alias.
   `fcos ignition`/`provision` move under `host`, and `fcos secrets push` under `secrets`.
4. **Three settings, not one.** `runtime` (compose | quadlet) chooses how containers run.
   *Bootstrap* (how a host is born and configured: cloud-init, Ignition) and *provider* (where:
   DigitalOcean, none) are separate. The `fcos:` block still holds host settings, but `runtime` alone decides how a host is set up (see Decided). Quadlets on Debian would be
   `runtime: quadlet` with a cloud-init bootstrap, reusing the whole quadlet backend.
5. **One implementation per operation, written over a backend's primitives.** `db restore`,
   `transfer`, `fetch` and the post-restore hooks existed twice (compose's and
   `fcos/dbdump.py`, `fcos/transfer.py`, `fcos/fetch.py`). They differ only in a few primitives:
   - run a command in a service, with stdin;
   - copy a file into a service;
   - stop and start the writers;
   - the media directory and its owner;
   - push secrets;
   - what to restart after a change.

   A `ComposeBackend` (extracted from the old code) and the `QuadletBackend` implement those, and
   each operation is written once.
6. **Options are dk's.** Verbs take dk's own options and map them per backend. They no longer
   pass compose's flags through unchanged.
7. **Shared secrets live once, in the project's `credentials.yaml`.** `docker/credentials.yaml`
   holds what every env shares (first, the registry bot's login), with its own `.sops.yaml`
   recipients. An env's file overrides it. Rendered hosts and rendered compose envs (M7) read it.

## Milestone names

Code comments and the changelog cite the milestones the work was split into. All of them shipped in
2.0.0; the changelog's `2.0.0b1` to `2.0.0b7` sections say what each one did.

| # | What |
|---|---|
| M1 | A bare `dk <env>` on quadlet: check the render, apply, pull, restart what changed |
| M2, M2b | `render`/`check`/`diff`/`apply` as env verbs; `host ignition`/`provision`; `host destroy` (#69) |
| M3, M3b, M3c | Implicit compose passthrough refused; `db backup` defaults to `incr`; a project-level `docker/credentials.yaml` |
| M4 | The test projects (catalpa_bero, catalpa-site, swlt_ws2, Partisipa) run on 2.0 betas before the release |
| M5, M5b | One `StackBackend` over compose and quadlet, each operation written once; restore-only envs (#204) |
| M6 | `runtime` decides how a host is set up; `host create` builds a rendered host on DigitalOcean |
| M7 | Compose hosts rendered too (`render: true`): see [HANDOVER.md](HANDOVER.md) |
| M8, M8q | Secrets as files, not environment variables (#149): see [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md) and [PGBACKREST_ENV.md](PGBACKREST_ENV.md) |

## Decided

- **What switches an env's backups on: `info.yaml`, not the credentials.** `backups: [db, files]`
  (this env backs itself up) and `restore_from: <env>` (this env restores that env's backups),
  on both runtimes. Credentials keep their read/write names and must match the settings:
  credentials without their setting stop dk, so an upgraded prod env can't quietly stop backing
  up. A render no longer depends on which credentials exist, so `render` → `host provision` →
  `db configure stanza-create` runs in one order on every env. Every project's 2.0 branch adds
  `backups:` to its backed-up envs and `restore_from` to the envs with read credentials.
- **`runtime` decides how a host is set up; no `bootstrap:` or `provider:` settings (M6).**
  `quadlet` is Fedora CoreOS with Ignition, `compose` is Ubuntu with cloud-init, and every host is
  on DigitalOcean. Separate keys would only matter with a second provider or a second way to set up
  a host, and no project needs either, so they'd be settings nobody sets. dk refuses both keys
  rather than ignoring them, refuses an `fcos:` block without `runtime: quadlet`, and quadlet
  `host create` refuses an image slug (tooling.yaml's `digitalocean.image` is Ubuntu's, for compose
  envs). Split them when a second provider or bootstrap arrives: the options are in #206.

## Open questions

- **Restored media and the edge's access to it** (#230). After `files restore`, a quadlet env runs
  `chmod -R o+rX` on every restored volume the edge (Caddy) also mounts. Caddy runs in its own ID
  range, and a compose host's app can write `2750`/`640` (catalpa-site's prod), readable there only
  because its Caddy is root. That fits public media. A project whose edge mounts a volume with a
  private part (files Django serves only after a permission check) would get that part readable
  to every ID range on the host, though Caddy still serves only what it routes. Volumes the edge
  doesn't mount are untouched. No current project has such a volume, so this is a documented
  limit and nothing is built until one does; #230 has the options (leaning towards an
  `edge_private` exclude list in `info.yaml`).

## Not changing

Local dev (`dk dev`, `worktree`, `proxy`) stays compose. Top-level commands (`build`, `push`,
`transfer`, `fetch`, `cut-release`) keep their names.
