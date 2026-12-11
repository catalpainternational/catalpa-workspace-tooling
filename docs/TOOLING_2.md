# Tooling 2.0: one set of env commands for every runtime

Working plan for the `dev-2.0` branch. It starts from the Fedora CoreOS exploration (#182, #201),
which added a second way to run a stack: rootless Podman quadlets (`runtime: quadlet`) beside
Docker Compose on Ubuntu. 2.0 makes the env commands the same whatever an env runs on. Each
command works differently underneath, according to the env's `info.yaml`.

## Goal

`dk <env> …` means the same thing for a compose env on Ubuntu, a quadlet env on Fedora CoreOS,
and whatever comes next (for example quadlets on a minimal Debian). Where a command can't apply
to a runtime, dk refuses it with a hint saying what to use instead.

## The commands, grouped by what they act on

| Kind | Commands | 2.0 |
|---|---|---|
| The running app | `ps`, `logs`, `exec`, `manage`, `start`/`stop`/`restart`, `db …`, `files …`, `fetch`, `transfer`, `secrets`, `info` | Same verbs and options on every runtime. Done for quadlet in #201 |
| Bringing the host up to date | bare `dk <env>` | Every runtime: compose `up -d`; quadlet: check the render is current, apply it, pull, restart what changed |
| Rendered host files | `render`, `check`, `diff`, `apply` | Plain env verbs, not under `fcos` |
| The host's life | `host create`, `provision`, `ignition`, `destroy`; today also `storage ensure`, `ensure_volumes`, `host logging`, `zabbix install`, `db init`, `*/install-systemd` | Chosen by bootstrap and provider, not runtime |
| Escape hatches | `compose …`, `docker …` | Explicit only: no implicit compose passthrough |

## Decisions

1. **A bare `dk <env>` brings the env up to date.** It's the command people use. On compose it
   stays `up -d`. On quadlet it's today's refusal; in 2.0 it checks that the committed render is
   current, applies it, pulls the images and restarts what changed. That also gives quadlet
   envs a way to deploy a new image under the same tag.
2. **No implicit compose passthrough.** `dk <env> up -d`, `dk <env> config`, etc. stop reaching
   compose; they're refused with a hint (`dk <env> compose up -d`). This frees `dk <env> <verb>`
   to be dk's own verbs. dk has few users, and most of them use a bare `dk <env>`.
3. **`render`/`check`/`diff`/`apply` are plain env verbs.** They're about a rendered host, not
   Fedora CoreOS. `dk <env> fcos …` stays for a while as a deprecated alias.
   `fcos ignition`/`provision` move under `host`, and `fcos secrets push` under `secrets`.
4. **Three settings, not one.** `runtime` (compose | quadlet) chooses how containers run.
   *Bootstrap* (how a host is born and configured: cloud-init, Ignition) and *provider* (where:
   DigitalOcean, none) are separate. Today `fcos` stands for all three. Quadlets on Debian would be
   `runtime: quadlet` with a cloud-init bootstrap, reusing the whole quadlet backend.
5. **One implementation per operation, written over a backend's primitives.** `db restore`,
   `transfer`, `fetch` and the post-restore hooks exist twice today (compose's and
   `fcos/dbdump.py`, `fcos/transfer.py`, `fcos/fetch.py`). They differ only in a few primitives:
   - run a command in a service, with stdin;
   - copy a file into a service;
   - stop and start the writers;
   - the media directory and its owner;
   - push secrets;
   - what to restart after a change.

   A `ComposeBackend` (extracted from today's code) and the `QuadletBackend` implement those, and
   each operation is written once.
6. **Options are dk's.** Verbs take dk's own options and map them per backend. They no longer
   pass compose's flags through unchanged.
7. **Shared secrets live once, in the project's `credentials.yaml`.** `docker/credentials.yaml`
   holds what every env shares (first, the registry bot's login), with its own `.sops.yaml`
   recipients. An env's file overrides it. Rendered hosts read it now; compose envs with M7.

## Milestones

Each one lands on `dev-2.0` with tests, and the project test branches move with it.

| # | What | Size |
|---|---|---|
| M0 | `dev-2.0` = `main` + `feat/182-fcos-render` | done |
| M1 | A bare `dk <env>` on quadlet: check render → apply → pull → restart changed units | done |
| M2 | `render`/`check`/`diff`/`apply` as env verbs; `host ignition`/`host provision`; `secrets push`; `fcos …` deprecated alias | done |
| M2b | `host destroy` (#69): the exact inverse of creating a host. DNS records pointing at it, the droplet, its volumes, `docker_host` and the known_hosts entry, guarded by `allow_destroy` in `info.yaml` | done |
| M3 | Implicit compose passthrough refused with a hint; `compose …` explicit | done |
| M3b | `db backup` defaults to `incr`, as pgBackRest does (it takes a full one when the repository has none); `full`/`incr`/`diff` still accepted. Both runtimes share the parser, so compose envs get it too | done |
| M3c | Project-level `docker/credentials.yaml` (`dk secrets`; an env's file overrides it), and the registry bot's login kept there (stored on the host only for `auto_update` envs; the others log in for each pull): `host provision` logs in from it, `host login` after rotating the token | done |
| M6 | `runtime` / bootstrap / provider split in `info.yaml`; `host create` by bootstrap × provider (with Josh's `host create` work). For a quadlet env, `dk <env> host create` replaces the raw `doctl` steps of a rendered host's provisioning: compile the Ignition, create the data volume (or reuse the one `host destroy --keep-volumes` kept) in the project from `tooling.yaml`, create the droplet with the volume attached and the Ignition as user data, point the DNS records, then `host provision` (with `--no-start` for a restore). After M6, creating, rebuilding and destroying a host need no `doctl` by hand; `doctl` stays for looking around | done. `host create` and `storage.data_volume` (shared with compose). The bootstrap/provider split: decided against for now (see Decided) |
| M4 | Test branches in catalpa-site, swlt_ws2, catalpa_bero and partisipa pinned to a 2.0 beta, each with a checklist | swlt (compose), catalpa_bero staging and catalpa-site staging (rendered) verified on live hosts; catalpa_bero and catalpa-site prod on 2.0 over compose. Partisipa's `chore/dk-dev-2.0` branch (partisipa-import#3556, ready for review) ran on two test servers, Fedora CoreOS and Ubuntu 24.04, at a 2 December `dev-2.0` commit; nothing on a real server yet (partisipa-import#3568). M5 hand-tested on catalpa-site (compose dev and prod, rendered staging) through editable installs; swlt_ws2 ran the b4 checklist (below). Betas `v2.0.0b1`, `b2`, `b3`, `b4`, `b5`, `b6` (2026-11), `b7` (2026-12-08) |
| M5 | Backend primitives: `ComposeBackend` extracted, operations rewritten once (restore, transfer, fetch, hooks) | done (PRs #221–#225, 2026-11-25/26): one `StackBackend` over compose and quadlet (`backend_for`); `fetch db`/`fetch media`, post-restore hooks as one-shot containers, dump-archive restore, `transfer`, and `db`/`files`/`restore` through one dispatcher (`stack_commands.py`). Hand-tested on catalpa-site (compose dev and prod, quadlet staging) and, for the Metabase dump restore on quadlet (`db restore --dumps`, both hook sets, 2026-11-27), on catalpa_bero's rendered staging. On catalpa_bero's rendered staging (2026-11-30, `v2.0.0b5`) also hand-tested: the pgBackRest restore from prod's backups (`db restore`, twice, once recovering from an empty database; app, Metabase and dashboards came back), `--dry-run` (prints the script, returns before ssh), the refusal of a non-dump file before anything is touched, and the failure path of a corrupt dump with a valid header (app left stopped). That last test showed the database is dropped and recreated empty before `pg_restore` fails (#243: pre-check with `pg_restore --list`). Not hand-tested: the quadlet local-dump fallback (no `--dumps`, no `restore_from`), and a restore that succeeds but whose app fails to restart (unit tests only). In `v2.0.0b4` |
| M5b | Restore-only envs (#204): `restore_from:` in `info.yaml`, per-env read keys created by dk, read and write as two roles, quadlet read mode | `restore_from`, `secrets read-key` and quadlet read mode: done, ahead of M4 (a test host from prod's backups helps test the other projects). Still to do, when a project asks for it: read and write in one env, for a staging that restores prod and also backs itself up (staging content usually isn't backed up; the restored cluster would need a fresh stanza of its own); and on compose, with M5 |
| M7 | Compose hosts rendered too: env files, timers and monitoring config as committed files, applied by `apply`, replacing `db init`, `install-systemd`, `zabbix install`, `storage ensure` | large; all slices before the 2.0.0 merge ([M7_COMPOSE_RENDER.md](M7_COMPOSE_RENDER.md)). Built and merged to `dev-2.0` (slices 1 to 5): `render`/`check`/`diff`/`apply`/`secrets push` for backups, Zabbix and storage, `install.sh` for hosts without dk. Hand-tested on two throwaway hosts and offline against swlt_ws2 and catalpa-site; not yet in a tagged beta |
| M8 | Secrets as files, not environment variables (#149; [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md), [PGBACKREST_ENV.md](PGBACKREST_ENV.md)), gated into 2.0.0. dk's own surfaces first: pgBackRest settings as `PGBACKREST_*` plus a secret file (replaces the conf volumes), the Zabbix PSK as a file, restic's password, repository and S3 keys as files, and `check`'s missing-secret probe; then the project side (the Bero base's `db` entrypoint and a Django settings helper, `POSTGRES_PASSWORD_FILE`, `DJANGO_SECRET_KEY`). The spike (2026-12-02) confirmed the mechanisms on a local stack; the build plan is on #149 | medium; spike done; **slice 1 (pgBackRest env, #275) and slice 5 (`check` probe, #276, #277) merged**; slices 2 to 4 and the Bero slices 6 to 10 not started; the quadlet side is M8q. Status, decisions and how to continue: [M8_SECRETS_AS_FILES.md](M8_SECRETS_AS_FILES.md) |
| M8q | Quadlet (Fedora CoreOS) hosts get compose `secrets:` (#149, option A): each becomes a Podman secret mounted as a file (`Secret=<name>,type=mount,target=/run/secrets/<name>`), so one compose file and one app helper work on both runtimes; today the render rejects `secrets:` and every credential is `type=env`, which `/proc/<pid>/environ` shows. Slices Q1 render, Q2 `check`/`secrets push`, then dk's own secrets as files on quadlet (Q3 Zabbix PSK, Q4 restic, Q5 pgBackRest). Q1 and Q2 land before the Bero slices are tested on staging and before prod's move to Fedora CoreOS. Spike 2026-12-02 on Fedora CoreOS 44 / Podman 6.1.4; plan and questions in [COMPOSE_SECRETS.md](COMPOSE_SECRETS.md#quadlet-hosts-fedora-coreos) | small to medium; spike done; **Q1 (render) and Q2 (`check`, `secrets push` message) built and hand-tested on a real droplet** (see the comment on #283); **Q3 (Zabbix PSK as a mounted file, `ZBX_TLSPSKFILE`) and Q4 (restic: password and repository as files, S3 keys as one composed AWS credentials secret) built and hand-tested together on a real droplet** (see the comments on #284 and #286); **Q5 (pgBackRest's S3 key and secret as mounted files for a project that declares them as compose secrets; others unchanged) built, not hand-tested: needs the Bero entrypoint (slice 6)** |

M6 came straight after M3, ahead of its number, so that `host create` replaced the raw `doctl`
steps of the catalpa-site fcos walkthroughs before the other projects' test branches (M4) needed
hosts of their own.

M1–M3 are what users notice. M5 is what makes a third runtime cheap. M7 gives Ubuntu hosts the
same reviewable, diffable desired state as quadlet hosts. It's the biggest change and can follow
2.0.

## Test projects

Each test branch follows [UPGRADING_2.md](UPGRADING_2.md), which is also what every other
project does when it moves to 2.0.

Before `dev-2.0` merges, each of these gets a branch pinned to a 2.0 beta tag and is run through its
checklist. A change is tried in a project through an editable install of its branch before it
lands on `dev-2.0`:

| Project | Why | Branch, pin | State (2026-11-24; swlt_ws2 2026-11-26) |
|---|---|---|---|
| swlt_ws2 | Newest pin, extra env names (`content`, `qad`); a fixture in the tests. The reference for old compose hosts | `dev-0.18` (PR #1825, merged); `v2.0.0b1`; a `v2.0.0b4` bump is on a local branch, not merged | Local checks, a staging deploy of a beta app tag, qad deployed with `backups: [db, files]`: passed. The b4 checklist (2026-11-26): passed on dev, full and qad, including `dk push` without credentials (#211) and `${KEY?…}` in compose (#212). The private volume on compose: `files backup`/`restore` kept ownership and modes exactly and `fetch media`/`transfer` carry only the first `ops.restic.data_volumes` volume (#185); a compose result doesn't settle the quadlet edge question (#230). The papercuts it found are in #233 |
| catalpa_bero | Oldest common pin (as jid, ncd and tvi): the upgrade path from far behind. First prod on Fedora CoreOS | `main` at `v2.0.0b4` (PR #100), with staging as a rendered host (`runtime: quadlet`) | Staging rebuilt as a rendered host: `host create` restored prod's database and media, HTTPS on three origins, HTTP→HTTPS. On `v2.0.0b4` (2026-11-27): `check` matches the committed render, and the Metabase dump restore passed on staging (app and Metabase dumps, one app stop, both hook sets as one-shot units, Metabase restarted, dashboards and app up). On `v2.0.0b5` (2026-11-30) the pgBackRest restore from prod's backups and the `db restore` failure paths ran on staging (M5 row). Its `staging` image tag has no CI build, so it is pushed by hand until catalpa_bero#103. Prod: 2.0 on Ubuntu over compose, deployed 2026-11-24. Cutover rehearsal (2026-11-30, `v2.0.0b5` plus #247): a throwaway env on a copy of prod's backup buckets, rebuilt twice. A host built from nothing: 4 min. The pre-built path (`host create --no-start`, final backups, `restore` on the stopped host, start): restore 34 s, start 64 s, backup chain continued on a new timeline, app, admin and Metabase up. It found #245 (restic host filter, fixed in #247), #246 (DNS only for `site_origin`/`redirect_origins`) and #248 (`host create` always moves DNS). Runbook: [CUTOVER_COMPOSE_TO_FCOS.md](CUTOVER_COMPOSE_TO_FCOS.md), with what is not yet rehearsed (the real old host, live names, rollback). Next: a week of backups, the bucket consolidation (`docs/DEPLOYMENT.md`), then the cutover |
| catalpa-site | Compose prod on DigitalOcean and a rendered staging in one repo | `main` (PR #1013) at `v2.0.0b2`; `feat/fcos` (staging) | Staging rebuilt as a rendered host (`host create`, restored from prod), the `fcos` test env removed. On staging: Zabbix turned on with `apply` (`v2.0.0b2`), `auto_update` with `auto_update_at` and pull-first (#213; 71 s down for a run that replaced all three images, project-side causes in catalpa-site #1014/#1015). Prod: 2.0 over compose, deployed 2026-11-24 |
| partisipa | Branch `develop`. Its only dk envs are `dev` and `full`, with no deployed env yet: the local commands, then a first deployed env set up from scratch (a candidate for a rendered host) | `develop` at v1.7.0 | Branch `chore/dk-dev-2.0` (partisipa-import#3556, ready for review), tried on two test servers; no real server yet (partisipa-import#3568). A rendered host needs the database passwords out of `DATABASE_URL` / `MB_DB_CONNECTION_URI` first |

`host destroy` (#69) is M2b, ahead of the larger milestones, because these test hosts get
destroyed and rebuilt repeatedly, and by hand that leaves DNS records, volumes and known_hosts
entries behind.

Checklist per project: bare `dk <env>` and `dk <env> ps`/`logs`/`exec`/`manage` on staging; `fetch
db`/`fetch media`; `transfer staging dev`; `db info`/`backup`/`restore --dry-run`; `files
snapshots`; `worktree create` and `dk dev` locally; every refused command gives a useful hint.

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
