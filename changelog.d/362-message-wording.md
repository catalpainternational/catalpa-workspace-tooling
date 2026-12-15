- `dk <env> host create` wording: the `--no` ambiguity error no longer lists the hidden `--no-wait`; the
  notes about names outside DigitalOcean DNS say "skipping DigitalOcean DNS check" (the public DNS check
  still runs); a dry run no longer ends with "DNS sync complete"; and the dry-run firewall plan is one rule
  per line instead of one very long line (#362)
