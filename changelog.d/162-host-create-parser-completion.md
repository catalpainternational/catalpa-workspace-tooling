- `dk <env> host create` is now a real subcommand: `dk <env> host create -h` and `dk <env> host -h` list its options
  (each says whether it is for compose hosts or rendered `runtime: quadlet` hosts), and shell completion offers
  `--ssh-key`, `--size`, `--region`, `--no-dns` and the rest. `--dry-run` works before or after `create`; the old
  `host create -- --size …` spelling still works (#162).
  Note: an option `host create` doesn't know now fails up front (exit 2, `dk: error: unrecognized arguments`), and
  abbreviations resolve in the combined option list, so `--no` and `--s` are ambiguous; use the full name.
