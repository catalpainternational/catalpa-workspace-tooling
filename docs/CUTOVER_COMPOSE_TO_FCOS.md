# Moving a prod from compose to Fedora CoreOS

A runbook for a prod that runs on an Ubuntu host over compose and moves to a rendered host
(`runtime: quadlet`, [FCOS.md](FCOS.md)). Written from a rehearsal on 2026-11-30 (`v2.0.0b5`
plus the fix in #247) of catalpa_bero's prod: a throwaway env on a copy of prod's backup
buckets. Every step says whether it was **rehearsed** or **not yet**. Times are measured, on a
155 MB database and 2.6 GiB of media; yours scale with the data.

The real cutover then ran on 2026-12-09 (catalpa_bero's prod, `v2.0.0b7`): about **12 minutes of
downtime**, every check passed, and the old host was left stopped as the rollback. What it added is
in "The real cutover" below. Steps still marked **not yet** were not covered by either run.

## The real cutover (catalpa_bero prod, 2026-12-09)

Same shape as the day below, with these differences. Each one was found on the day.

- **The pre-built host must not run its backup timers.** The pgBackRest backup unit had
  `Requires=db.service`, so on a `--no-start` host the timer started `db` before the cutover. That
  replayed WAL and forked a timeline (#330). The recovery was a **full** final backup on the old
  host and `dk <env> restore -- --target-timeline=current`; the new `db` then came up on the next
  timeline. Since #330 the unit only orders after `db` (no `Requires=`), so a timer can no longer
  start it: on a host built with `--no-start` the backups fail (`podman exec` finds no running
  `db`) until `host provision` starts the stack. Hosts rendered before that fix keep the old unit
  until they are re-rendered and updated; check the host's timers and `db` state just before the
  window, and stop `db` if it ran.
- **`docker_host` is the new IP by hand.** `host --write` refuses a rendered host, and `restore`,
  `start` and `manage` have no `--host`, so until the DNS flip `docker_host` must be the new droplet's
  address (#248). Before the host exists, put a placeholder IP in it
  (`ssh://deploy@203.0.113.5/run/user/1001/podman/podman.sock`): `host create` replaces the IP with the
  droplet's, also under `--no-dns` (a trailing `# comment` and the socket path stay); it prints
  whether it did, and if it says `docker_host` was not changed, set the IP yourself (#358). Run the
  old host's commands from a checkout of the old `main`, the new host's from the cutover branch.
- **Restore the media by snapshot id.** `files restore`'s `latest` takes the newest snapshot of the
  env's own host name and skipped a `dk files backup` one, which restic records under the container
  id (#245). Take the id from `dk <env> files snapshots` and run `files restore <id>`.
- **Roles need fixing after the restore.** Role passwords are set only when a cluster is initialised,
  so a restored cluster has them blank. Run `ALTER ROLE` for the app and Metabase roles, create the
  `zabbix` role with `pg_monitor` if the cluster has none, then the project's cross-database grants.
  The post-restore follow-ups (Django, vapid, Metabase) come after that; restart Metabase last.
  Run the vapid follow-up with `--dry-run` first and never with `--all`: it deletes only rows whose
  application id differs, so at an unchanged origin it deletes nothing and nobody re-subscribes.
- **`start migrate django` does not run `collectstatic`.** Run `dk <env> start collectstatic` (#331).
- **Start Caddy only after the DNS flip and the TTL** (300 s here), so Let's Encrypt succeeds first time.
  The flip is `dk <env> --dry-run host --sync-dns` (the global `--dry-run` comes first), then without it.
- **The old host's SSH key clashes with the name once it points elsewhere.** Reach it by address with
  `-o HostKeyAlias=<name> root@<old ip>`.
- **Zabbix** stayed off for the window and was turned on afterwards with `monitoring: zabbix`,
  `render`, `secrets push` of the PSK and identity, and `apply` (it restarts only the changed units).

## What moves, and how

- **Database**: nothing is copied by hand. The new host restores from the repository compose
  prod writes to (`backups: [db]`, pgBackRest) and **continues that chain**: its WAL goes on a
  new timeline in the same repository, and its first incremental builds on the old full backup.
  *Rehearsed.*
- **Media**: restored from the restic repository (`backups: [files]`). The first backup from
  the new host reads every file once (restic has no parent snapshot for its fixed hostname) and
  stores almost nothing new: 17 s for 2.6 GiB. *Rehearsed.*
- **Secrets**: the env's `credentials.yaml`, pushed as Podman secrets by `host provision`.
- **Images**: the same tag prod runs now. The host pulls; it never builds.

## Rules the rehearsal showed

1. **Never give a rehearsal write keys on prod's repository.** Two clusters archiving into one
   stanza corrupts it. Rehearse on a copy of the buckets (`s3cmd sync` between buckets copies
   server-side; 2.4 GB took 10 minutes), with a key scoped to the copy.
2. **The old prod must stop archiving before the new host starts.** The new host takes over the
   stanza. Compose prod is stopped (`dk <env> stop`) after the final backups and before the new
   host starts. *Not rehearsed with a real old host.*
3. **DNS moves last.** `host create` repoints the env's records the moment it creates the
   droplet, even with `--no-start` (#248). Pre-build with `host create --no-start --no-dns`: no
   record moves. Do it under **its own env name**, not the one that still runs the live compose
   stack: give that env an IP `docker_host` and it follows the new droplet, so `dk <env> restore`
   and the other commands reach the new host, while compose prod's commands (final backups,
   stop, rollback) keep going through their own env. A hostname `docker_host` stays where it is
   (and then `restore` would reach whatever that name points at). The flip is
   `dk <env> host --sync-dns` (it lists what it changes first). *Not yet rehearsed* (the
   rehearsal used temporary origins).
4. **Every name needs a record.** dk manages records only for `site_origin`,
   `redirect_origins` and `dns_origins` (list the other names there, #246), which `--sync-dns` then flips together.
5. **Caddy asks for certificates when it starts.** A name that doesn't resolve to the host yet
   fails the challenge and Caddy backs off for a long time. After the DNS change,
   `dk <env> restart caddy`; the certificates arrived within about a minute. *Rehearsed*, on
   temporary names; the three live names' latency is not measured.
6. **`latest` media restore** on a repository a compose host wrote falls back to the path
   (#245 / #247). Before that fix, `host create` fails after building the host; the workaround
   is `dk <env> restore --snapshot <id>`.

## Before the day

- A week of healthy backups on compose prod (`db info`, `files snapshots`, `check`), and the
  bucket consolidation if it is planned (project docs), done **before** this, so the host move
  doesn't also change where backups live.
- The new env's `info.yaml` and `credentials.yaml`: `runtime: quadlet`, `backups: [db, files]`
  (not `restore_from`: that is read mode, which can't continue the chain, #204), its own write
  keys equal to prod's current ones, the same stanza and passwords, the prod image tag.
  *Rehearsed* with a separate env name; which name carries the live host (prod itself, or a
  new env that replaces it) is a decision for the project. Keep the way back: the compose
  `docker_host` stays reachable until the rollback window ends.
- Lower the TTL of every live name (here 300 s) a day ahead.
- **Pre-build the host a day ahead**: `dk <env> host create --no-start --no-dns`, so no live
  record moves (the rehearsal used temporary origins instead, before `--no-dns` existed). It makes the volume, droplet, firewall and secrets, and restores the
  database and media from the repository, then leaves the app and `db` not running: **4 min**
  (3m58s). *Rehearsed*, with temporary origins. Pre-building under the live origins with
  `--no-dns` is *not yet rehearsed*. `--no-start` only skips the final start: units that start at
  first boot with nothing to wait for (a hand-test saw `redis` running; no secrets, no one-shots)
  may already be running, and the backup timers are enabled. If the cutover needs the host quiet,
  run `dk <env> stop` and check.
- Reboot the new host once so it is on the current OS image (the custom image can lag the staged
  update); `dk <env> host` shows it.
- Read the new env's `check` and `host` output: nothing failed, the volume is mounted.

## The day

1. Announce; stop writes on compose prod (stop the app, keep `db` up).
2. **Final backups on compose prod**: `dk <env> db backup` (incr), `dk <env> files backup`.
   Media: **19 s** for 2.6 GiB. The database incremental waited about 4 minutes for a
   checkpoint on the rehearsal host. Set `PGBR_START_FAST=y` in the env (README_PGBACKREST.md,
   tuning) before the day, so pgBackRest forces its checkpoint and the freeze isn't spent
   waiting (#250). It is written into the backup configuration, so it reaches compose prod at
   a deploy that rewrites it (the next `dk <env>` that materialises the configs), not by
   itself: do that ahead of the day, and read the configuration on the host to be sure. It
   applies to every backup from then on, the nightly ones too. The one-off form
   (`db backup --start-fast`) isn't implemented. *Not yet rehearsed.*
3. Stop compose prod entirely: nothing archives after this (rule 2).
4. **Restore the delta onto the stopped new host**: `dk <env> restore` (confirm the env name).
   The database picks the newest backup and replays WAL; media takes the final snapshot:
   **34 s** (media 17 s). *Rehearsed.*
5. **Start**: `dk <env> host provision`. `db` is healthy once WAL replay ends, then the app:
   **1 min 4 s**. *Rehearsed.*
6. **Flip DNS** for every live name with `dk <env> host --sync-dns` (rule 4), then `dk <env> restart caddy` (rule 5). *Not yet
   with live names.*
7. Check: the app and its media, the admin origin, Metabase with a dashboard showing data,
   `dk <env> db check` (archives WAL on the new timeline), `dk <env> db backup`,
   `dk <env> files backup`, the post-restore hooks the project needs (the rehearsal ran none).
   *Rehearsed*, on temporary names.
8. Switch backups and monitoring on for the new host if the render didn't (timers,
   Zabbix).

Measured downtime on the rehearsal, excluding the database's final backup and the DNS flip:
about **2 minutes** (final media backup 19 s, restore 34 s, start 64 s), plus the checkpoint
wait, the flip, and the certificates.

## Rollback

- **Before the flip**: compose prod was only stopped. Start it again (`dk <env> start` on the
  compose env) and delete the new host's records if any moved. Nothing else changed.
- **After the flip**: writes made on the new host exist only there. Going back means flipping
  DNS back and accepting the loss of everything since the flip, or moving data the other way
  (`dk transfer` / a dump) first. State the **point of no return** before starting (suggested:
  the first write on the new host, i.e. the flip), and keep compose prod stopped but intact
  for the agreed window.
- The new host archived on a new timeline in the shared repository. If prod goes back to
  compose, compose's `db` can't archive into a stanza that moved on: restore it from the
  repository first (`dk <env> db restore` on compose) or give it a new stanza. *Not rehearsed.*

## Not covered by the rehearsal

The real cutover covered the first three of these; the rest stand.

- The real old host: stopping it, its archiving, its rollback.
- The live names: DNS flip, certificate latency, and TTL behaviour.
- A pre-build under the live origins with `--no-dns` (the rehearsal used temporary origins).
- A restore that succeeds but whose app fails to restart (unit tests only).
- Restoring with the project's post-restore hooks (they weren't enabled for the rehearsal env,
  as prod isn't in their list).

## Cleaning up the rehearsal

`dk <env> host destroy` (removes the droplet, volume and records, never the backups); delete
the copied buckets and the scoped Spaces key; remove the wildcard record added by hand.
