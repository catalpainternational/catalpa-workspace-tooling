- **An app that ships its own units runs as a copy on a shared server** (docs/MULTI_ENV_HOST.md):
  `app_copy:` in info.yaml, then `dk <env> deploy`, `refresh-data`, `ps` and
  `logs`. The copy can follow the
  images under a registry tag through the app's own units.
- A shared server's `host.yaml` can give each account its own `ssh_authorized_keys`, and accept a
  certificate authority's certificates (`ssh_user_ca`, `ssh_ca_principals`). Login keys are now
  root's files, so an account can't add one.
- A shared server's `host.yaml` takes `swap_gib`: compressed memory, then a swap file of that size.
