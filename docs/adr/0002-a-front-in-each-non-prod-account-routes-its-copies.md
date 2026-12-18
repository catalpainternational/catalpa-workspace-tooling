# 2. A front in each non-prod account routes its copies

Date: 2026-12-04
Status: Accepted 2026-12-03 (Josh, vk-2511, question 1 of vk-2515: "as you recommend"). Not
on dev-2.0 or main yet. On Forgejo, as of 4 Dec: the front, its network, its fixed Caddyfile
and the edge's check route on feat/provision-once (built on catalpa-workspace-tooling#292's
commits); a deploy writing a copy's file on feat/shared-renderer (vk-2524); containerwharf's
matching front on containerwharf feat/accounts-monitor-and-edge. Staging's switch at the
front (decision 5) is decided but not built
Relates to: containerwharf ADR-0032 (decisions 1, 2 and 6) at containerwharf main a837b7f;
`docs/design/NONPROD_ACCOUNTS.md` (Forgejo docs/nonprod-accounts)

## Context

containerwharf ADR-0032 gives each project one non-prod account, which holds all its
non-production copies (staging, release candidates, developers' copies) as named copies, and
one wildcard name, such as `*.staging.partisipa.example.org`. The account list is made once,
at first boot, and never changed on a running server (Josh, 3 Dec).

Something has to send each copy's name to that copy. dk's edge has its routes fixed at first
boot, with Caddy's admin API off, so it cannot learn about a copy made later. The joint note
by cw and cwt (`docs/design/NONPROD_ACCOUNTS.md`, sections 2, 4, 6 and 8) compared routing
each copy at the edge with a front inside the account.

## Decision

1. **The edge sends a non-prod account's whole wildcard to the account's port 0**, and
   never changes after first boot.
2. **A front inside the account sends each name on to its copy.** It is a Caddy container
   named `front`, made at first boot like the account. It sits on the account's Podman
   network `front`; each copy's proxy joins that network as `<set>-<copy>`, and the front
   dials it by name on port 80. A copy publishes no port.
3. **A deploy adds a copy by writing one file**,
   `~/.config/front/copies/<project>-<copy>.caddy`, and reloading the front (`podman exec
   front caddy reload`). Removing a copy deletes the file. The front's own `Caddyfile` is
   written at first boot and not changed by deploys. A name with no file gets 404.
4. **The front answers the edge's certificate check.** Before it asks Let's Encrypt for a
   copy's certificate, the edge asks its own port 0 (`/ask?domain=<name>`), whose route
   passes the question to the account's front as `GET /.well-known/dk-ask` with the name as
   Host. The front says yes only for a copy that has a file. Made-up names get no
   certificate, which keeps Let's Encrypt requests few (containerwharf ADR-0032, decision
   6).
5. **The front is staging's switch point.** Staging's two colours are two copies; switching
   moves the front's route for `staging.<domain>`, never the edge's. (Decided; not built
   yet: dk's staging blue/green is still the three-account one in `fcos/bluegreen.py`.)

## Consequences

- Making or removing a copy changes nothing outside its account, so it needs no login to
  `core` or the edge and no new server.
- Each non-prod account spends its port 0 on the front. An `allow` (a read from another
  account, such as Metabase) can take ports 1-9 only. containerwharf refuses an `allow` on
  port 0; dk has no `allow` yet and must refuse it there when it gets one.
- A visitor's request passes one more proxy (edge, front, copy's proxy). The visitor's address
  is still the leftmost entry of `X-Forwarded-For` (measured on a VM, vk-2524).
- A wildcard covers one label, so a copy with several names uses flat names, such as
  `admin-rc-36.staging.<domain>` (Josh, 4 Dec, vk-2524).
- If the front is down, every copy in that account is down. Production's `site` account,
  which containerwharf ADR-0032 calls production's front, is a different thing and is not
  affected.
- Recorded here rather than in containerwharf because the front is made by dk's first-boot
  code, which containerwharf's matches; containerwharf is to link to this ADR at a commit.
