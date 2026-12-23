# Local dev HTTPS proxy (`local_proxy` in `info.yaml`)

For local Docker environments (no `docker_host`), tooling enables a **machine-wide** Caddy reverse proxy that maps real HTTPS hostnames under `*.localdev.temp.build` to each stack's **Caddy front** on port 80 over a **shared Docker network** (`catalpa-local-proxy-net`). DNS for `*.localdev.temp.build → 127.0.0.1` is org-wide; Caddy uses an **internal CA** (`tls internal`) — trust it once per machine with `dk <env> trust-caddy-cert` or `dk proxy trust`.

**Related docs**

- [README_LAN_ACCESS.md](README_LAN_ACCESS.md) — reach these dev URLs from phones/tablets on the same Wi-Fi via sslip.io magic DNS

## How it works

On `dk <env> up`, tooling creates/joins the shared network, writes a generated compose override (attaches the stack **Caddy** service with a project-unique alias and `ports: !reset []`), ensures `catalpa-local-proxy` is running, and registers route(s) via Caddy's admin API (`127.0.0.1:2019`). On `dk <env> down`, that env's route(s) are removed (the shared proxy keeps running for other projects). Manage the proxy directly: `dk proxy up|down|status|trust|ca`.

**Requires Docker Compose 2.24+** for `ports: !reset []` in the generated override.

Every stack must expose **Caddy on container port 80** as the sole front door (`stack.services.proxy`, usually `caddy`). Dev backends (Vite/webpack, Django runserver) stay internal; stack Caddy routes to them.

## CA trust

The CA root is **persisted on the host** at `${XDG_CONFIG_HOME:-~/.config}/catalpa/local-proxy` (bind-mounted at `/data`) and named **`Catalpa Local Dev Root (<machine>)`** in the OS trust store — where `<machine>` is derived from the host's short hostname (override with the `CATALPA_LOCAL_DEV_MACHINE` env var). Each machine self-generates its **own** root key, so the name identifies whose CA it is and trusting one developer's CA does **not** transfer to another's. It is minted **once per machine** and survives `docker volume prune`, proxy re-creation, and reboots — trust once and forget it.

To reset it (forces a one-time re-trust), remove that directory and recreate the proxy:

```bash
rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/catalpa/local-proxy"
dk proxy down && dk proxy up && dk proxy trust
```

## Configuration

The proxy is **on by default** for local Docker envs. Opt out:

```yaml
local_proxy:
  enabled: false
```

### Minimal onboarding

Hostnames follow `{project-slug}-{env}.localdev.temp.build` from `tooling.yaml` `project.name` (underscores → hyphens). Compose project names default to `{stack.compose_project_default}_{env}`.

```yaml
# docker/envs/dev/info.yaml
compose_file: compose.dev.yaml
env:
  CADDY_SITE_ADDRESS: http://ambulancia-dev.localdev.temp.build
```

Tooling derives `site_origin`, registers `{compose_project}_dev-caddy:80`, and injects Caddy/Django env vars on `dk up`.

Explicit primary hostname (optional):

```yaml
site_origin: https://myapp-dev.localdev.temp.build
env:
  CADDY_SITE_ADDRESS: http://myapp-dev.localdev.temp.build
```

### Extra hostnames (admin, stats/Metabase)

```yaml
local_proxy:
  roles: [stats]   # registers stats.{primary-host} → same caddy:80
env:
  CADDY_METABASE_SITE_ADDRESS: http://stats.myapp-full.localdev.temp.build
```

Role labels: `admin`, `stats` (prefix subdomains on the primary hostname).

### LAN (opt-in)

```yaml
local_proxy:
  lan_access: true
```

See [README_LAN_ACCESS.md](README_LAN_ACCESS.md).

### `*.localhost` alias for the Claude desktop browser pane (opt-in)

The Claude desktop app's built-in browser pane blocks subrequests to names that merely resolve to
loopback (such as `*.localdev.temp.build`) but allows `localhost` and any `*.localhost` name. To open a
stack there, add an alias:

```yaml
local_proxy:
  localhost_alias: true
```

Each canonical host gets a sibling: `myapp-dev.localdev.temp.build` also answers on
`myapp-dev.localhost`, and `admin.myapp-dev.localdev.temp.build` on `admin.myapp-dev.localhost`. A
worktree's alias follows its own origin (`myapp-dev-<slug>.localhost`). `dk <env>` prints the URLs and
`dk <env> down` removes the routes. No host port is published and the shared proxy is not recreated.

How it works, and its limits:

- Only hosts under the dev `site_origin_base` (default `localdev.temp.build`) get an alias, because the
  prefix carries the project and env and so cannot collide with another stack's. A host on another
  domain, an IP or a single label gets none. If two hosts of one stack map to the same alias, the first
  wins. The hosts are the resolved origins (worktree origins included) plus `DJANGO_ORIGIN` /
  `DK_PROXY_EXTRA_HOSTS` / `DJANGO_EXTRA_ORIGINS`; routes, env, Caddy lists and the printout all use that one list.
- Unlike the LAN routes, the alias route does **not** rewrite `Host`: the stack sees
  `myapp-dev.localhost` as its Host, so a redirect or link Django builds from the request stays on a name
  the pane allows (whether a consumer builds from `Host` or `X-Forwarded-Host` is consumer-dependent;
  bero sets `USE_X_FORWARDED_HOST = True`). To make that work, `dk` appends the alias to the stack's own
  Caddy site lists (`CADDY_SITE_ADDRESS`, `CADDY_DJANGO_SITE_ADDRESS`, `CADDY_METABASE_SITE_ADDRESS`,
  `CADDY_DJANGO_SITE_HOSTS`, including values pinned in `info.yaml`) and to the settings that gate Host
  and Origin: `DOMAIN` (`https://` origins), plus the generic `DJANGO_EXTRA_ALLOWED_HOSTS` (bare hosts)
  and `DJANGO_EXTRA_CSRF_ORIGINS` (`https://` origins; CSRF and CORS, the browser sends
  `Origin: https://…localhost` on a POST), and their `BERO_*` twins `BERO_EXTRA_ALLOWED_HOSTS` and
  `BERO_EXTRA_ORIGINS` for consumers still on the old names. The alias is never put in a proxy-routing
  key (`DK_PROXY_EXTRA_HOSTS`), because the proxy would register that as a base route.
- Still canonical: `SITE_ORIGIN`, `BERO_ORIGIN`, `WAGTAILADMIN_BASE_URL` and anything built from them:
  absolute links in API payloads and e-mails, Wagtail admin links, and (in bero) `LOGIN_REDIRECT_URL` /
  `LOGOUT_REDIRECT_URL`, so after a login on the alias bero redirects to the canonical name, which the
  pane blocks. Wagtail matches its `Site` on the Host it sees, so with an alias Host it falls back to the
  default `Site` unless one exists for the alias. Cookies are per hostname (host-only in bero's dev setup),
  so you sign in again on the alias.
- Trust the proxy CA in the pane first (`dk proxy ca`).
- Not verified yet with seeded data: login, Wagtail site matching, absolute links, WebAuthn (#335).

### Extra-host keys (#383)

| Key | Holds | Written by `dk` | Read by |
| --- | --- | --- | --- |
| `DJANGO_EXTRA_ALLOWED_HOSTS` | bare hostnames | role hosts, legacy host-port LAN, alias, worktree overlay | the consumer (`ALLOWED_HOSTS`) |
| `DJANGO_EXTRA_CSRF_ORIGINS` | origins with scheme | same sites | the consumer (CSRF and CORS origins) |
| `DK_PROXY_EXTRA_HOSTS` | hosts or origins | role hosts, legacy host-port LAN, worktree overlay | `dk` only: proxy routes and Caddy host lists |
| `DJANGO_EXTRA_ORIGINS` | hosts or origins | **never** | `dk` routes it when `info.yaml` pins it (like `DK_PROXY_EXTRA_HOSTS`); a pinned value also reaches the container as an ordinary env var |
| `BERO_EXTRA_ALLOWED_HOSTS`, `BERO_EXTRA_ORIGINS` | as the `DJANGO_*` twins | alongside them | consumers not yet moved |

`DJANGO_EXTRA_ORIGINS` used to be written with bare role hostnames, which a consumer reading it as CSRF
origins rejects at startup (`4_0.E001`, `corsheaders.E013`). Consumers read the two `DJANGO_EXTRA_*` names
above. The `BERO_*` names are the dual-read window and go in a later release (#383). The name

## Status

`dk proxy status` shows whether the proxy is running and lists live sites, for example:

```
catalpa-local-proxy: running (abc123def456)
admin: http://127.0.0.1:2019
live sites:
  myapp:
    dev:
      local:
        myapp-dev.localdev.temp.build -> myapp_dev-caddy:80
    full:
      local:
        myapp-full.localdev.temp.build -> myapp_full-caddy:80
        stats.myapp-full.localdev.temp.build -> myapp_full-caddy:80
      lan:
        myapp-full.192-168-1-42.sslip.io -> myapp_full-caddy:80
```

LAN magic-DNS routes are grouped under the same project/env as the canonical hostname, in a separate `lan:` section; `*.localhost` aliases are listed under `localhost alias:`.

## Project requirements

- **Stack Caddy** on container port **80** (`stack.services.proxy`).
- **`CADDY_*_SITE_ADDRESS`** env vars as plain **`http://…`** (machine proxy terminates TLS).
- Frontend dev config must allow `.localdev.temp.build` hosts (e.g. Vite `server.allowedHosts`).
- Staging/prod are unchanged — the override applies only on local Docker hosts without `docker_host`.

## Deployed envs (staging/prod) — `https://` addresses

For remote envs (`docker_host: ssh://…`, local proxy off), tooling injects the same
`CADDY_*_SITE_ADDRESS` vars but as **`https://` origins** so the stack Caddy provisions its
own certificates and serves HTTPS directly (no machine proxy in front):

- `CADDY_SITE_ADDRESS` ← primary `site_origin`.
- `CADDY_DJANGO_SITE_ADDRESS` ← only when `DJANGO_ORIGIN` is declared in `info.yaml` `env:`.
  Nothing is derived here: a deployed stack that does not declare an admin host gets no
  admin site block.
- `CADDY_METABASE_SITE_ADDRESS` ← only when Metabase is routed: explicit `METABASE_ORIGIN` /
  `METABASE_SITE_ORIGIN`, or a declared `stats` role.

All values use `setdefault`, so anything set explicitly in `info.yaml` `env:` wins.
