- **A blue/green site on a shared server** (docs/SHARED_HOST.md). It runs in three accounts
  (`site`, `blue`, `green`) at a version each, from the units the project ships.
  `dk <env> deploy` puts the idle colour live, `rollback` goes back one deploy with its
  database, and `colours` says which is live. Proved on a VM (docs/examples/shared-host/EVIDENCE.md).
