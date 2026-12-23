- **Several envs on one server, each in its own Linux account** (docs/MULTI_ENV_HOST.md,
  docs/SHARED_HOST.md).
  - A server is described by a `host.yaml` in a folder of its own, shared by every project
    with an env on it.
  - `dk host <folder> render|check|ignition` builds it, every account from its first boot
    only, with a shared TLS edge and a loopback firewall between envs.
  - An env says `host: <folder>` and takes its account, ID range and port from its slot. A
    plain-HTTP test registry listed under `insecure_registries` is pulled without a login.
  - Proved on a VM with two projects side by side
    (docs/examples/shared-host/EVIDENCE.md) (#292).
