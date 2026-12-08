# 4. Copies take flat names, and a name switch restarts backups

Date: 2026-12-04
Status: Accepted 2026-12-04 (Josh, vk-2524: "as coord recommends", decisions 1 and 2). Not on
dev-2.0 or main yet: Forgejo feat/shared-renderer (vk-2524), as of 4 Dec
Relates to: ADR-0002, ADR-0003; containerwharf ADR-0032, decision 6

## Context

**Names.** A non-prod account has one wildcard name, such as `*.staging.bero.test`
(containerwharf ADR-0032), and a wildcard covers one label. A copy with several names (bero
has its site, `admin`, `stats` and `www`) would want nested names such as
`admin.rc-36.staging.bero.test`, which the wildcard does not cover. A VM proof on 3 Dec
(vk-2524, with internal TLS; Let's Encrypt not yet tried) showed the rest of the copies
design working, and left this question open. The other choice was a list of wildcards per
account in `host.yaml`: more certificates and more settings.

**Backups after a switch.** Moving a running server to the renderer's new unit names
(ADR-0003, `apply --switch-names`) restarts its units under their new names. A switch that
died after writing the new unit files but before its final record, and was then run again,
found nothing left to change: the timers' files and their enable links were already in
place, so nothing started them, and the backup timers stayed stopped until the next reboot.

## Decision

1. **Copies take flat names:** one label per name under the account's wildcard, so bero's
   admin site for copy `rc-36` is `admin-rc-36.staging.bero.test`. A nested name is refused,
   and the refusal gives the flat name to use instead.
2. **A list of wildcards per account is kept for later,** decided per project, only if a
   project's staging must keep nested names.
3. **Every name switch ends by starting the whole stack under its new names, backup timers
   included,** with a test that fails if the timers are left out. Starting a unit that is
   already running does nothing, so a re-run is safe.

## Consequences

- Each account keeps one wildcard name; each copy name gets its own certificate on demand
  (ADR-0002).
- A project that needs nested names for its copies asks for a list of wildcards for that
  project, as its own decision.
- A switch cut off part way and run again brings the server back with its backups running,
  without a reboot.
