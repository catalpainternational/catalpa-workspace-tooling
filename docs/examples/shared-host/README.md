# Example: Nextgen and Partisipa on one server

- `shared-1/`: the server (`host.yaml`, and `generated/` from `dk host shared-1 render`). It
  has an account for each project's staging env.
- `nextgen/`: the env in account `deploy`. Its `generated/` isn't kept here; `dk staging
  render` in it writes it. Partisipa's project isn't here: its account shows what a second
  project adds to `host.yaml`.

`nextgen/` is a stand-in with made-up data. The SSH key in `host.yaml` and `.sops.yaml` is a
throwaway made for the VM. [EVIDENCE.md](EVIDENCE.md) is a run on a local VM;
[../../SHARED_HOST.md](../../SHARED_HOST.md) explains each file.
