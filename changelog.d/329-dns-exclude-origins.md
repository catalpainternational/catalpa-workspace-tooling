- `dns_exclude_origins: [name, …]` in `info.yaml` keeps the exact named hosts out of DigitalOcean DNS (sync, verify, destroy)
  while the rest of the DO integration and the public-DNS check still apply. Default: nothing excluded (#329).
