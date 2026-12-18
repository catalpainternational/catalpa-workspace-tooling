# 3. One unit renderer, in tooling, for production and copies

Date: 2026-12-04
Status: Accepted 2026-12-03 (Josh, vk-2511, question 2 of vk-2515: "as you recommend"); to
be done before dk 2.0. Not on dev-2.0 or main yet: Forgejo feat/shared-renderer (vk-2524),
stacked on feat/app-slots-127 and feat/provision-once, as of 4 Dec
Relates to: ADR-0002; containerwharf ADR-0019 and ADR-0023 (containerwharf's renderer,
before the move); `docs/design/NONPROD_ACCOUNTS.md`, section 1

## Context

Two renderers turned an app into Podman units: dk's, which renders production with its
safeguards (an ID block per container group, data on the data disk, credentials as files),
and containerwharf's `compose_units.py`, which renders many copies of one project as
template units, one instance per copy, and builds images. containerwharf's had run for nine
projects (vk-2491, from notes).

A non-prod account holds several copies (ADR-0002), which dk's plain unit names could not do:
two envs in one account collide. Keeping both renderers would mean every Podman fix made
twice, and the two drifting. containerwharf depends on tooling, so dk cannot call
containerwharf's renderer without a cycle.

## Decision

1. **There is one renderer, in catalpa-workspace-tooling** (`catalpa_tooling.compose_units`).
   containerwharf's was moved here unchanged, then given what dk's servers need.
2. **dk renders production and copies through it,** and containerwharf calls it for its
   copies.
3. **It carries both sides' rules:** dk's production safeguards, and containerwharf's
   copies, builds and units version.
4. **Production runs one instance of the same template units,** named after its env, so
   production and every copy are named the same way:
   `<project>-<service>@<env>.service`, with the env escaped as systemd escapes it.
5. **Copies of one project reuse the same ID blocks,** so an account's room for blocks is not
   used up by copies.
6. **It is done before dk 2.0.** The rule that kept catalpa-workspace-tooling#292 a draft
   until a dk 2.0 tag was lifted on 4 Dec (Josh, vk-2524), so this chain can land.

## Consequences

- A server already running dk's old plain names moves to the new names only when asked
  (`apply --switch-names`): units are renamed, each Podman volume is copied to its new name
  (the old one is kept, to go back to), timers keep their names, and a switch cut off part
  way is finished by running it again.
- An opt-in test (`QUADLET_DRYRUN=1`) runs both tools' units through Podman 5.7's and 6.1's
  Quadlet, so a Podman change can be checked once; it is not part of the normal test run.
- A change to the renderer is now a tooling release that containerwharf must pick up; until
  containerwharf calls it (containerwharf Forgejo refactor/compose-units-from-tooling),
  containerwharf main still renders with its own copy.
